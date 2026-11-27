"""Шаг 8. Отчёт: код раскладывает результаты по шаблонам Jinja2. ИИ здесь не нужен."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import PKG
from .schemas import CRITERIA_NAMES, SEV_ORDER, SEVERITIES, Document, FinalFinding, Question, Requirement

CRIT_SHORT = ["Нб", "Ум", "Од", "Пл", "Ед", "Вп", "Пв", "Кр", "Шб"]  # столбцы матрицы, по CRITERIA_NAMES

SET_CRITERIA = [
    ("Полнота", "ISO 29148 5.2.6, IEEE 830 4.3.3", ("неполные",), ()),
    ("Согласованность", "ISO 29148 5.2.6, IEEE 830 4.3.4", ("противоречивые",), ()),
    ("Однозначность и понятность", "ISO 29148 5.2.6, IEEE 830 4.3.2", ("неоднозначные",), ()),
    ("Проверяемость", "ISO 29148 5.2.6, IEEE 830 4.3.6", ("непроверяемые",), ()),
    ("Трассируемость", "IEEE 830 4.3.8", (), ("трассир",)),
    ("Ранжирование по важности", "IEEE 830 4.3.5", (), ("ранжир",)),
    ("Оформление и версионность", "ISO 29148 5.2.5 (conforming)", (), ("шаблон", "верси")),
]


SET_TYPE_TO_CRIT = [("противореч", "корректное"), ("несоглас", "корректное"), ("термин", "однозначное"),
                    ("покрыти", "проверяемое"), ("приёмк", "проверяемое"), ("пропуск", "полное"),
                    ("пробел", "полное")]


def _to_criterion(name: str) -> str:
    """Тип замечания к набору («противоречие», «пропуск») переводим в критерий ISO для матрицы."""
    n = (name or "").lower()
    if n in CRITERIA_NAMES:
        return n
    return next((c for k, c in SET_TYPE_TO_CRIT if k in n), n)


def _is_set_level(f: FinalFinding) -> bool:
    crit = " ".join(f.criteria or [f.criterion]).lower()
    return f.kind == "набор" or not f.req_ids or "трассир" in crit or "ранжир" in crit


def build_report(out_md: str | Path, passport: dict, doc: Document, cards: list[Requirement],
                 per_card: list[dict], final: list[FinalFinding], questions: list[Question],
                 dropped: list[dict], per_task: list[dict]) -> dict:
    out_md = Path(out_md)
    out_md.parent.mkdir(parents=True, exist_ok=True)

    sev_count = Counter(f.severity for f in final)
    cat_count = Counter(f.category for f in final)
    results = {r["req_id"]: r for r in per_card}
    # каждое замечание печатается один раз: под первым требованием; под остальными только ссылка
    primary: dict[str, list[FinalFinding]] = {c.id: [] for c in cards}
    refs: dict[str, list[FinalFinding]] = {c.id: [] for c in cards}
    set_refs: dict[str, list[FinalFinding]] = {c.id: [] for c in cards}
    for f in final:
        if _is_set_level(f):
            for r in f.req_ids:  # замечание к набору тоже видно в строке каждого своего требования
                set_refs.setdefault(r, []).append(f)
            continue
        for i, r in enumerate(f.req_ids):
            (primary if i == 0 else refs).setdefault(r, []).append(f)

    rows = []
    for c in cards:
        own, other = primary.get(c.id, []), refs.get(c.id, [])
        fs = own + other + set_refs.get(c.id, [])
        worst = min((f.severity for f in fs), key=lambda s: SEV_ORDER[s]) if fs else None
        # матрица строится только по подтверждённым замечаниям: всё, что в ней отмечено, доказано цитатой
        failed: dict[str, str] = {}
        for f in fs:
            for cr in map(_to_criterion, f.criteria or [f.criterion]):
                if cr in CRITERIA_NAMES and (cr not in failed or SEV_ORDER[f.severity] < SEV_ORDER[failed[cr]]):
                    failed[cr] = f.severity
        rows.append({"card": c, "findings": fs, "own": own, "refs": other, "worst": worst,
                     "failed": [n for n in CRITERIA_NAMES if n in failed], "marks": failed,
                     "error": results.get(c.id, {}).get("error")})

    set_findings = [f for f in final if _is_set_level(f)]
    set_criteria = []
    for name, ref, cats, keys in SET_CRITERIA:
        hits = [f for f in final if f.category in cats or
                any(k in " ".join(f.criteria or [f.criterion]).lower() for k in keys)]
        set_level = [f for f in hits if _is_set_level(f)]
        set_criteria.append({"name": name, "ref": ref, "ok": not hits, "ids": [f.id for f in hits],
                             "count": len(hits), "set_count": len(set_level)})

    critical_kinds = {}
    for cat in ("противоречивые", "непроверяемые", "неполные"):
        critical_kinds[cat] = [f for f in final if f.category == cat and SEV_ORDER[f.severity] <= 1]

    n_crit, n_high = sev_count.get("критичная", 0), sev_count.get("высокая", 0)
    if n_crit:
        verdict = {"level": "no", "label": "Начинать разработку и тестирование нельзя",
                   "reason": f"Критичных дефектов: {n_crit}. По ним разработчики и тестировщики не смогут "
                             f"однозначно понять, что делать и как проверять. Сначала исправьте их и ответьте "
                             f"на критичные вопросы ниже."}
    elif n_high:
        verdict = {"level": "conditional", "label": "Начинать можно после исправления замечаний высокой критичности",
                   "reason": f"Критичных дефектов нет. Замечаний высокой критичности: {n_high}, они приведут к "
                             f"разному пониманию требований у разработки и тестирования."}
    else:
        verdict = {"level": "yes", "label": "Можно начинать разработку и тестирование",
                   "reason": "Критичных и высоких замечаний нет. Оставшиеся можно уточнить по ходу."}
    priorities = [f for f in final if SEV_ORDER[f.severity] <= 1][:7]
    major = [f for f in final if f.severity != "низкая"]
    minor = [f for f in final if f.severity == "низкая"]
    q_defect = [q for q in questions if q.kind == "дефект"]
    q_gap = [q for q in questions if q.kind == "пробел"]

    summary = {
        "requirements": len(cards), "with_doc_id": sum(1 for c in cards if c.doc_id),
        "findings": len(final), "by_severity": {s: sev_count.get(s, 0) for s in SEVERITIES},
        "by_category": dict(cat_count), "questions": len(questions), "dropped": len(dropped),
        "reqs_with_issues": sum(1 for r in rows if r["findings"]),
        "unchecked": sum(1 for r in rows if r["error"]),
        "questions_defect": len(q_defect), "questions_gap": len(q_gap),
    }
    # готовность: требование готово к разработке, если на нём нет критичных и высоких замечаний
    checked = [r for r in rows if not r["error"]]
    ready = [r for r in checked if not r["worst"] or SEV_ORDER[r["worst"]] > 1]
    summary["ready"] = len(ready)
    summary["ready_pct"] = round(100 * len(ready) / len(checked)) if checked else 0
    summary["criteria_stats"] = [
        {"name": n, "short": CRIT_SHORT[i],
         "violated": sum(1 for r in checked if n in r["marks"]),
         "ok_pct": round(100 * sum(1 for r in checked if n not in r["marks"]) / len(checked)) if checked else 0}
        for i, n in enumerate(CRITERIA_NAMES)]

    ctx = {"p": passport, "doc": doc, "cards": cards, "rows": rows, "final": final,
           "major_single": [f for f in major if not _is_set_level(f)],
           "major_set": [f for f in major if _is_set_level(f)], "minor": minor,
           "q_defect": q_defect, "q_gap": q_gap, "CRIT_SHORT": CRIT_SHORT,
           "cards_by_id": {c.id: c for c in cards},
           "set_findings": set_findings, "set_criteria": set_criteria, "critical_kinds": critical_kinds,
           "questions": questions, "dropped": dropped, "per_task": per_task, "verdict": verdict,
           "priorities": priorities, "summary": summary, "SEVERITIES": SEVERITIES, "CRITERIA": CRITERIA_NAMES,
           "fmap": {f.id: f for f in final}}

    env = Environment(loader=FileSystemLoader(str(PKG / "templates")),
                      autoescape=select_autoescape(enabled_extensions=("html",), default_for_string=False),
                      trim_blocks=True, lstrip_blocks=True)
    env.filters["lines"] = lambda ls: ", ".join(str(x) for x in ls[:6]) + (f" и ещё {len(ls) - 6}" if len(ls) > 6 else "")
    env.filters["mdcell"] = lambda s: str(s or "").replace("|", "\\|").replace("\n", " ")
    env.filters["sent"] = lambda t: (t or "").rstrip(" .") + ("" if (t or "").rstrip(" .").endswith(("…", "?", "!")) else ".")
    env.filters["short"] = lambda s, n=140: (s if len(s or "") <= n else s[:n].rsplit(" ", 1)[0] + "...")
    norm = lambda t: re.sub(r"[\W_]+", " ", (t or "").lower()).strip()
    env.tests["dup_title"] = lambda f: norm(f.problem) == norm(f.title)

    md = env.get_template("report.md.j2").render(**ctx)
    html = env.get_template("report.html.j2").render(**ctx)
    out_html = out_md.with_suffix(".html")
    out_json = out_md.with_suffix(".json")
    out_md.write_text(md, encoding="utf-8")
    out_html.write_text(html, encoding="utf-8")
    out_json.write_text(json.dumps({
        "passport": passport, "verdict": verdict, "summary": summary,
        "requirements": [c.model_dump() for c in cards],
        "per_requirement": [{k: v for k, v in r.items()} for r in per_card],
        "findings": [f.model_dump() for f in final], "questions": [q.model_dump() for q in questions],
        "dropped": dropped,
    }, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return {"verdict": verdict, "summary": summary,
            "paths": {"md": str(out_md), "html": str(out_html), "json": str(out_json)}}
