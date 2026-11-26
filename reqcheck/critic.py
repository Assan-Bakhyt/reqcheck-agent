"""Шаг 6. Критик: в отчёт идёт только то, что подтверждено цитатой.

1. Код: ищет каждую цитату в документе (точно или похоже), чинит неточные, выкидывает выдуманные.
2. ИИ, пачками по ~24 замечания (соседние по документу вместе): склеивает дубли, отсеивает ошибочные
   и придирки, выравнивает критичность, согласует исправления. Если пачка не прошла, она делится
   пополам и отправляется ещё раз; код-запасной вариант только для того, что не прошло дважды.
3. ИИ, второй проход по заголовкам групп: склеивает дубли, которые попали в разные пачки.
Если ИИ не ответил, работает запасной вариант на коде, и это видно в отчёте.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from rapidfuzz import fuzz

from .llm import LLMError, LLMFatal
from .prompts_loader import prompt
from .schemas import SEV_ORDER, CriticResult, Document, FinalFinding, Finding, MergeResult, Requirement
from .textmatch import find_quote, key

BATCH = 24

CATEGORY_RULES = [
    ("противоречивые", ("противореч", "согласован", "несоглас")),
    ("непроверяемые", ("проверяем", "измерим")),
    ("неполные", ("полн", "пропуск", "пуст", "не заполн")),
    ("неоднозначные", ("однознач", "термин", "двусмысл")),
    ("трассируемость и оформление", ("трассир", "шаблон", "ранжир", "оформл", "версия")),
]


def category(criteria: list[str], problem: str) -> str:
    crit = " ".join(criteria).lower()
    for name, keys in CATEGORY_RULES:
        if any(k in crit for k in keys):
            return name
    text = problem.lower()
    for name, keys in CATEGORY_RULES:
        if any(k in text for k in keys):
            return name
    return "прочие"


def _uniq_quotes(quotes: list[str]) -> list[str]:
    seen, out = set(), []
    for q in quotes:
        k = key(q).rstrip(" .,;:")
        if k and k not in seen:
            seen.add(k)
            out.append(q)
    return out


def verify_quotes(findings: list[Finding], doc: Document, cards: list[Requirement]) -> tuple[list[Finding], list[dict], list[dict]]:
    by_id = {c.id: c for c in cards}
    kept, dropped, log = [], [], []
    for f in findings:
        f.req_ids = [r for r in dict.fromkeys(f.req_ids) if r in by_id]
        hint = by_id[f.req_ids[0]].line if f.req_ids else (f.lines[0] if f.lines else None)
        good_quotes, lines = [], list(f.lines)
        for q in f.quotes:
            m = find_quote(q, doc, hint=hint)
            if m:
                good_quotes.append(m.text)
                lines.append(m.line)
                log.append({"fid": f.fid, "quote": q, "found": True, "line": m.line, "score": round(m.score),
                            "fixed_to": m.text if m.score < 100 else None})
            else:
                log.append({"fid": f.fid, "quote": q, "found": False, "line": None, "score": None,
                            "fixed_to": None})
        lines += [by_id[r].line for r in f.req_ids]
        f.lines = sorted(set(x for x in lines if x))
        is_rule = f.source == "линтер"
        if f.quotes and not good_quotes and not is_rule:
            dropped.append({"fid": f.fid, "source": f.source, "problem": f.problem,
                            "reason": "Цитата не найдена в документе: похоже, модель её выдумала."})
            continue
        if not f.quotes and not f.req_ids and not is_rule:
            dropped.append({"fid": f.fid, "source": f.source, "problem": f.problem,
                            "reason": "Нет ни цитаты, ни ссылки на требование: не к чему привязать."})
            continue
        f.quotes = _uniq_quotes(good_quotes) if f.quotes else []
        kept.append(f)
    return kept, dropped, log


def _fallback_groups(findings: list[Finding]) -> list[dict]:
    """Запасная склейка без ИИ: одинаковые требования и похожий текст или цитата."""
    groups: list[list[Finding]] = []
    for f in findings:
        for g in groups:
            h = g[0]
            same_reqs = sorted(h.req_ids) == sorted(f.req_ids) and h.req_ids
            if same_reqs and (fuzz.token_set_ratio(h.problem, f.problem) > 70 or
                              (h.quotes and f.quotes and fuzz.ratio(key(h.quotes[0]), key(f.quotes[0])) > 85)):
                g.append(f)
                break
        else:
            groups.append([f])
    return [{"fids": [x.fid for x in g], "keep": True,
             "severity": min((x.severity for x in g), key=lambda s: SEV_ORDER.get(s, 2)),
             "title": "", "reason": "", "fix": ""} for g in groups]


def _title(f: Finding) -> str:
    """Запасной заголовок: первая фраза проблемы, если она короткая, иначе первые слова с многоточием."""
    text = re.sub(r"^\[демо\]\s*", "", f.problem.replace("\n", " ")).strip()
    first = re.split(r"(?<=[.:;])\s", text, maxsplit=1)[0].rstrip(".:;")
    words = first.split()
    if 2 <= len(words) <= 12:
        return first
    words = text.split()
    return " ".join(words[:10]).rstrip(",.:;") + ("…" if len(words) > 10 else "")


def _rows(fs: list[Finding]) -> str:
    return "\n".join(
        f"{f.fid} | {f.source} | {', '.join(f.req_ids) or 'документ'} | стр. {', '.join(map(str, f.lines[:4])) or '-'} | "
        f"{f.criterion} | {f.severity} | цитаты: {' / '.join('«' + q + '»' for q in f.quotes) or 'нет'} | "
        f"{f.problem} | исправление: {f.fix or '-'}"
        for f in fs)


def _normalize(groups: list[dict], valid: list[str]) -> list[dict]:
    """Каждый fid ровно в одной группе; потерянные модель fid становятся отдельными группами."""
    seen: set[str] = set()
    out = []
    vs = set(valid)
    for g in groups:
        fids = [x for x in g.get("fids", []) if x in vs and x not in seen]
        if not fids:
            continue
        seen.update(fids)
        g["fids"] = fids
        out.append(g)
    for fid in valid:
        if fid not in seen:
            out.append({"fids": [fid], "keep": True, "severity": "", "title": "", "reason": "", "fix": ""})
    return out


def critic(findings: list[Finding], doc: Document, cards: list[Requirement], llm, workers: int = 4) -> dict:
    kept, dropped, quote_log = verify_quotes(findings, doc, cards)
    by_fid = {f.fid: f for f in kept}
    warnings: list[str] = []
    doc_text = f"ДОКУМЕНТ: {doc.title}\n\n{doc.numbered()}\n\n=====\n"

    # --- 1. пачки соседних по документу замечаний ---
    ordered = sorted(kept, key=lambda f: (f.lines[0] if f.lines else 10 ** 6, f.fid))
    batches = [ordered[i:i + BATCH] for i in range(0, len(ordered), BATCH)]
    head = ("ЗАМЕЧАНИЯ (fid | кто нашёл | требования | строки | критерий | критичность | цитаты | проблема | "
            "исправление):\n")

    def ask(batch: list[Finding], label: str) -> list[dict]:
        res = llm.ask_json("critic", prompt("critic"), doc_text + head + _rows(batch), CriticResult,
                           max_tokens=8000, label=label)
        return _normalize([g.model_dump() for g in res.groups], [f.fid for f in batch])

    def run(i: int, batch: list[Finding]) -> tuple[list[dict], int, list[str]]:
        """Пачка целиком; если модель не справилась, делим пополам и пробуем ещё раз.
        Код-запасной вариант только для той половины, которая не прошла и во второй раз."""
        label = f"пачка {i}/{len(batches)}"
        try:
            return ask(batch, label), 1, []
        except LLMFatal:
            raise
        except LLMError as e:
            if len(batch) < 4:
                return _fallback_groups(batch), 0, [f"Критик: {len(batch)} замечаний разобраны упрощённо, "
                                                    f"без ИИ ({e})."]
        out, ok, warns = [], 0, []
        half = len(batch) // 2
        for j, part in enumerate((batch[:half], batch[half:]), 1):
            try:
                out += ask(part, f"{label}, половина {j}")
                ok += 1
            except LLMFatal:
                raise
            except LLMError as e2:
                out += _fallback_groups(part)
                warns.append(f"Критик: {len(part)} замечаний разобраны упрощённо, без ИИ ({e2}).")
        return out, ok, warns

    llm_batches = 0
    groups: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(batches) or 1))) as pool:
        futures = [pool.submit(run, i, b) for i, b in enumerate(batches, 1)]
        for fut in futures:
            gs, ok, warns = fut.result()
            llm_batches += ok
            warnings += warns
            groups += gs

    # --- 2. склейка дублей между пачками по заголовкам ---
    for g in groups:
        members = [by_fid[x] for x in g["fids"]]
        g["_title"] = (g.get("title") or "").strip() or members[0].title or _title(members[0])
    live = [g for g in groups if g.get("keep", True) or any(by_fid[x].source == "линтер" for x in g["fids"])]
    merged_any = False
    if len(batches) > 1 and len(live) > 1:
        rows = []
        for i, g in enumerate(live):
            ms = [by_fid[x] for x in g["fids"]]
            reqs = ", ".join(dict.fromkeys(r for m in ms for r in m.req_ids)) or "документ"
            lines = sorted({x for m in ms for x in m.lines})[:6]
            rows.append(f"G{i} | {reqs} | стр. {', '.join(map(str, lines)) or '-'} | "
                        f"{g.get('severity') or ms[0].severity} | {g['_title']} | {ms[0].problem[:160]}")
        try:
            res = llm.ask_json("critic", prompt("critic_merge"), doc_text + "ГРУППЫ:\n" + "\n".join(rows),
                               MergeResult, max_tokens=6000, label="склейка между пачками")
            used: set[int] = set()
            for m in res.merges:
                idx = [int(x[1:]) for x in m.ids if re.fullmatch(r"G\d+", x) and int(x[1:]) < len(live)]
                idx = [i for i in dict.fromkeys(idx) if i not in used]
                if len(idx) < 2:
                    continue
                used.update(idx)
                base = live[idx[0]]
                for i in idx[1:]:
                    base["fids"] += live[i]["fids"]
                    live[i]["fids"] = []
                if m.severity:
                    base["severity"] = m.severity
                if m.title:
                    base["_title"] = m.title
                if m.fix:
                    base["fix"] = m.fix
                merged_any = True
            groups = [g for g in groups if g["fids"]]
        except LLMFatal:
            raise
        except LLMError as e:
            warnings.append(f"Критик: склейка дублей между частями не выполнена ({e}).")

    # --- 3. итоговые замечания ---
    confirmed_raw, rejected = [], []
    for g in groups:
        members = [by_fid[x] for x in g["fids"]]
        has_rule = any(m.source == "линтер" for m in members)
        if not g.get("keep", True) and not has_rule:
            for m in members:
                rejected.append({"fid": m.fid, "source": m.source, "problem": m.problem,
                                 "reason": "Критик отсеял: " + (g.get("reason") or "без пояснения")})
            continue
        lead = sorted(members, key=lambda m: (SEV_ORDER.get(m.severity, 2), m.source == "линтер"))[0]
        sev = g.get("severity") or lead.severity
        rule_sev = min((m.severity for m in members if m.source == "линтер"), key=lambda s: SEV_ORDER[s],
                       default=None)
        if rule_sev and SEV_ORDER.get(sev, 2) > SEV_ORDER[rule_sev]:
            sev = rule_sev  # находку правила ИИ не может понизить
        req_ids = list(dict.fromkeys(r for m in members for r in m.req_ids))
        from_set = any(m.source.startswith("шаг 5") for m in members)
        kind = "правило" if all(m.source == "линтер" for m in members) else (
            "набор" if from_set and len(req_ids) != 1 else "одно требование")
        fix = (g.get("fix") or "").strip() or next(
            (m.fix for m in sorted(members, key=lambda m: (m.source == "линтер", SEV_ORDER.get(m.severity, 2)))
             if m.fix), "")
        criteria = list(dict.fromkeys(m.criterion for m in members if m.criterion))
        confirmed_raw.append({
            "title": g["_title"], "kind": kind, "criterion": lead.criterion, "criteria": criteria,
            "severity": sev, "req_ids": req_ids,
            "quotes": _uniq_quotes([q for m in members for q in m.quotes])[:4],
            "lines": sorted(set(x for m in members for x in m.lines)),
            "problem": lead.problem, "fix": fix,
            "sources": list(dict.fromkeys(m.source for m in members)),
            "from_fids": [m.fid for m in members],
        })

    def order(d):
        contradiction = category(d["criteria"], d["problem"]) == "противоречивые"
        return (SEV_ORDER.get(d["severity"], 2), 0 if contradiction else 1, 0 if d["kind"] == "набор" else 1,
                d["lines"][0] if d["lines"] else 10 ** 6)

    confirmed_raw.sort(key=order)
    final: list[FinalFinding] = []
    for i, d in enumerate(confirmed_raw, 1):
        ff = FinalFinding(id=f"Д-{i:02d}", category="", **d)
        ff.category = category(ff.criteria, ff.problem)
        final.append(ff)

    merges = [{"into": f.id, "fids": f.from_fids} for f in final if len(f.from_fids) > 1]
    return {"confirmed": final, "dropped": dropped + rejected, "quote_log": quote_log, "merges": merges,
            "llm_used": llm_batches > 0, "llm_batches": llm_batches, "batches": len(batches),
            "cross_merge": merged_any, "warnings": warnings, "input_count": len(findings)}
