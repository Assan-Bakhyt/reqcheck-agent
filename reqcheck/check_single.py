"""Шаг 4. ИИ проверяет каждое требование отдельно по 9 критериям ISO 29148."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

from .llm import LLMError, LLMFatal
from .prompts_loader import prompt
from .schemas import CRITERIA_NAMES, Document, Finding, Hint, Requirement, SingleCheck


def _user(doc: Document, req: Requirement, hints: list[Hint]) -> str:
    # документ идёт первым: одинаковое начало запроса провайдер может закэшировать
    hint_txt = "\n".join(f"- «{h.word}»: {h.note}" for h in hints) or "нет"
    return (
        f"ДОКУМЕНТ ЦЕЛИКОМ (только для контекста): {doc.title}\n\n{doc.numbered()}\n\n"
        f"=====\nПРОВЕРЯЕМОЕ ТРЕБОВАНИЕ\n"
        f"id: {req.id}\n"
        f"номер в документе: {req.label()}\n"
        f"раздел: {req.section}\n"
        f"тип: {req.type}\n"
        f"строка: L{req.line}\n"
        f"цитата: «{req.quote}»\n\n"
        f"ПОДСКАЗКИ ЛИНТЕРА:\n{hint_txt}"
    )


def _crit_name(raw: str) -> str:
    """Название критерия из ответа модели приводим к одному из 9 (модель может написать по-своему)."""
    r = (raw or "").strip().lower()
    for name in CRITERIA_NAMES:
        if r == name or r.startswith(name[:6]):
            return name
    aliases = {"verifiable": "проверяемое", "unambiguous": "однозначное", "complete": "полное",
               "singular": "единичное", "feasible": "выполнимое", "correct": "корректное",
               "necessary": "необходимое", "appropriate": "уместное", "conforming": "по шаблону",
               "шаблон": "по шаблону", "непротиворечив": "корректное", "согласован": "корректное"}
    for k, v in aliases.items():
        if k in r:
            return v
    return raw or "корректное"


def check_each(doc: Document, cards: list[Requirement], hints: list[Hint], llm, workers: int = 6,
               progress=None) -> tuple[list[dict], list[Finding]]:
    system = prompt("single")
    results: dict[str, dict] = {}
    findings: list[Finding] = []
    done = 0

    def run(req: Requirement):
        my_hints = [h for h in hints if h.req_id == req.id]
        return req, my_hints, llm.ask_json("single", system, _user(doc, req, my_hints), SingleCheck,
                                           max_tokens=5000, label=f"{req.id} · {req.short()}" + (f" ({req.part})" if req.part else ""))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(run, c): c for c in cards}
        for fut in as_completed(futures):
            req = futures[fut]
            try:
                _, my_hints, res = fut.result()
                crit = {name: res.criteria.get(name) for name in CRITERIA_NAMES}
                fids = []
                for d in res.findings[:3]:
                    d.criterion = _crit_name(d.criterion)
                    if d.criterion in crit:
                        crit[d.criterion] = False  # критерий с замечанием всегда нарушен
                    f = Finding(source="шаг 4: каждое отдельно", req_ids=[req.id], criterion=d.criterion,
                                severity=d.severity, quotes=[d.quote] if d.quote else [], problem=d.problem,
                                fix=d.fix)
                    findings.append(f)
                    fids.append(f)
                results[req.id] = {"req_id": req.id, "criteria": crit,
                                   "hints": [h.word for h in my_hints],
                                   "hints_resolved": [h.model_dump() for h in res.hints_resolved],
                                   "_findings": fids, "error": None}
            except LLMFatal:
                raise
            except LLMError as e:
                results[req.id] = {"req_id": req.id, "criteria": {n: None for n in CRITERIA_NAMES},
                                   "hints": [], "hints_resolved": [], "_findings": [], "error": str(e)}
            done += 1
            if progress:
                progress(done, len(cards))

    # стабильные номера R-01... по порядку карточек
    order = [c.id for c in cards]
    ordered = [results[i] for i in order if i in results]
    n = 0
    findings_sorted: list[Finding] = []
    for r in ordered:
        ids = []
        for f in r.pop("_findings"):
            n += 1
            f.fid = f"R-{n:02d}"
            ids.append(f.fid)
            findings_sorted.append(f)
        r["finding_fids"] = ids
    return ordered, findings_sorted
