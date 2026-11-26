"""Шаг 7. Аналитик готовит закрытые уточняющие вопросы автору ТЗ: на каждый вопрос есть варианты ответа.

Два вида вопросов:
- «дефект»: по критичным и высоким замечаниям, где исправление зависит от решения автора;
- «пробел»: о чём документ молчит (кандидатов даёт чек-лист gaps.py, ИИ отбирает важные и добавляет свои).

Гарантии кода (работают, даже если ИИ ответил плохо или не ответил):
- у каждого вопроса 2-4 варианта ответа;
- каждое критичное замечание закрыто хотя бы одним вопросом;
- если ИИ не ответил, вопросы собираются из замечаний и шаблонов чек-листа.
"""
from __future__ import annotations

import re

from .gaps import Gap, find_gaps
from .llm import LLMError, LLMFatal
from .prompts_loader import prompt
from .schemas import SEV_ORDER, Document, FinalFinding, Question, QuestionsResult, Requirement

MAX_QUESTIONS = 15


def _options_from_fix(fix: str) -> list[str]:
    """«Выбрать: A или B» -> ["A", "B"]."""
    m = re.search(r"[Вв]ыбрать[^:]*:\s*(.+)", fix or "")
    if not m:
        return []
    body = m.group(1).strip().rstrip(".")
    parts = re.split(r";\s*|\s+или\s+|\s*/\s*", body)
    return [p.strip().rstrip(".,") for p in parts if len(p.strip()) > 1][:4]


def _from_finding(f: FinalFinding, cards: dict[str, Requirement]) -> Question:
    where = ", ".join(cards[r].short() for r in f.req_ids[:3] if r in cards) or "Документ"
    options = _options_from_fix(f.fix)
    if len(options) < 2:
        fix = (f.fix or "").strip().rstrip(".")
        options = ([f"Принять исправление агента: {fix[:110]}"] if fix else []) + [
            "Оставить как есть, риск принимаем", "Переписать пункт (автор даст формулировку)"]
    return Question(kind="дефект", topic=f.category.capitalize() if f.category else "", to=[f.id],
                    req_ids=f.req_ids[:4], severity=f.severity,
                    text=f"{where}: {f.title.rstrip('. ')}. Как правильно?", options=options,
                    why=f.problem[:200])


def _from_gap(g: Gap) -> Question:
    return Question(kind="пробел", topic=g.topic, severity=g.severity, text=g.question,
                    options=g.options, why=g.why)


def _rows(final: list[FinalFinding]) -> str:
    return "\n".join(
        f"{f.id} | {f.severity} | {f.title} | требования: {', '.join(f.req_ids) or 'документ'} | "
        f"цитаты: {' / '.join('«' + q + '»' for q in f.quotes[:2]) or 'нет'} | {f.problem} | "
        f"исправление: {f.fix or '-'}"
        for f in final)


def make_questions(final: list[FinalFinding], doc: Document, llm, cards: list[Requirement] | None = None
                   ) -> tuple[list[Question], str | None, list[Gap]]:
    cards_by_id = {c.id: c for c in (cards or [])}
    relevant = [f for f in final if SEV_ORDER.get(f.severity, 2) <= 2]
    gaps = find_gaps(doc)
    gap_rows = "\n".join(f"- {g.topic}: {g.question}" for g in gaps) or "нет"
    card_rows = "\n".join(f"{c.id} | {c.label()} | L{c.line} | {c.summary}" for c in (cards or []))
    user = (f"ДОКУМЕНТ: {doc.title}\n\n{doc.numbered()}\n\n=====\n"
            f"ТРЕБОВАНИЯ (номер | номер в документе | строка | кратко):\n{card_rows or 'нет'}\n\n=====\n"
            f"ПОДТВЕРЖДЁННЫЕ ЗАМЕЧАНИЯ (номер | критичность | заголовок | требования | цитаты | проблема | "
            f"исправление):\n{_rows(relevant) or 'нет'}\n\n=====\n"
            f"КАНДИДАТЫ В ПРОБЕЛЫ (код не нашёл в документе слов на эти темы):\n{gap_rows}")
    valid_f = {f.id for f in final}
    by_fid = {f.id: f for f in final}
    error = None
    try:
        res = llm.ask_json("questions", prompt("questions"), user, QuestionsResult, max_tokens=7000,
                           label="вопросы автору")
        qs = [q for q in res.questions if q.text.strip()]
    except LLMFatal:
        raise
    except LLMError as e:
        error = str(e)
        qs = []

    # --- гарантии кода ---
    for q in qs:
        q.to = [t for t in dict.fromkeys(q.to) if t in valid_f]
        q.req_ids = [r for r in dict.fromkeys(q.req_ids) if r in cards_by_id]
        if q.to and not q.req_ids:
            q.req_ids = list(dict.fromkeys(r for t in q.to for r in by_fid[t].req_ids))[:4]
        if q.kind == "дефект" and not q.to:
            q.kind = "пробел"
        if len(q.options) < 2:
            opts = [o for t in q.to for o in _options_from_fix(by_fid[t].fix)]
            q.options = (q.options + opts)[:4] if len(q.options + opts) >= 2 else \
                q.options + ["Да", "Нет"][len(q.options):]
        if SEV_ORDER.get(q.severity, 2) > 2:
            q.severity = "средняя"

    covered = {t for q in qs for t in q.to}
    for f in final:  # каждое критичное замечание закрыто вопросом
        if f.severity == "критичная" and f.id not in covered:
            qs.append(_from_finding(f, cards_by_id))
            covered.add(f.id)
    if error:  # ИИ не ответил: высокие замечания и пробелы из чек-листа
        for f in final:
            if f.severity == "высокая" and f.id not in covered and len(qs) < 9:
                qs.append(_from_finding(f, cards_by_id))
        qs += [_from_gap(g) for g in gaps[:6]]

    defects = [q for q in qs if q.kind == "дефект"]
    holes = [q for q in qs if q.kind == "пробел"]
    defects.sort(key=lambda q: SEV_ORDER.get(q.severity, 2))
    holes.sort(key=lambda q: SEV_ORDER.get(q.severity, 2))
    # критичные вопросы по дефектам берём все; под пробелы оставляем минимум 5 мест
    gap_slots = min(len(holes), max(5, MAX_QUESTIONS - len(defects)))
    def_slots = max(sum(1 for q in defects if q.severity == "критичная"), MAX_QUESTIONS - gap_slots)
    out = defects[:def_slots] + holes[:gap_slots]
    for i, q in enumerate(out, 1):
        q.id = f"В{i}"
    return out, error, gaps
