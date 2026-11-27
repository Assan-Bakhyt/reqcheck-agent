"""Ответы автора -> черновик исправленных требований (было / стало).

Это второй круг уточнения: агент задал закрытые вопросы (шаг 7), автор выбрал ответы в интерфейсе,
и редактор переписывает затронутые требования с учётом ответов. «Было» берётся кодом из документа
дословно, «стало» пишет модель только по ответам автора.
"""
from __future__ import annotations

from pathlib import Path

from .prompts_loader import prompt
from .schemas import Document, FinalFinding, Question, Requirement, RevisedItem, RevisionResult


def revise(doc: Document, cards: list[Requirement], final: list[FinalFinding], questions: list[Question],
           answers: dict[str, str], llm) -> list[RevisedItem]:
    answered = [q for q in questions if (answers.get(q.id) or "").strip()]
    if not answered:
        return []
    by_id = {c.id: c for c in cards}
    fids = {t for q in answered for t in q.to}
    related = [f for f in final if f.id in fids or any(r in {x for q in answered for x in q.req_ids}
                                                        for r in f.req_ids)]
    card_rows = "\n".join(f"{c.id} | {c.label()} | L{c.line} | «{c.quote}»" for c in cards)
    f_rows = "\n".join(f"{f.id} | {f.severity} | {f.title} | требования: {', '.join(f.req_ids) or 'документ'} | "
                       f"{f.problem} | исправление агента: {f.fix or '-'}" for f in related) or "нет"
    qa_rows = "\n".join(f"{q.id} | замечания: {', '.join(q.to) or '-'} | требования: {', '.join(q.req_ids) or '-'}\n"
                        f"  Вопрос: {q.text}\n  Ответ автора: {answers[q.id].strip()}" for q in answered)
    user = (f"ДОКУМЕНТ: {doc.title}\n\n{doc.numbered()}\n\n=====\nТРЕБОВАНИЯ (номер | в документе | строка | цитата):\n"
            f"{card_rows}\n\n=====\nСВЯЗАННЫЕ ЗАМЕЧАНИЯ:\n{f_rows}\n\n=====\nВОПРОСЫ И ОТВЕТЫ АВТОРА:\n{qa_rows}")
    res = llm.ask_json("revise", prompt("revise"), user, RevisionResult, max_tokens=8000,
                       label=f"правки по {len(answered)} ответам")
    valid_f = {f.id for f in final}
    valid_q = {q.id for q in questions}
    out = []
    for it in res.items[:15]:
        if not it.after.strip():
            continue
        if it.req_id and it.req_id not in by_id:
            it.req_id = ""
        if it.req_id:
            it.before = by_id[it.req_id].quote  # «было» всегда дословно из документа
        it.closes = [x for x in it.closes if x in valid_f]
        it.questions = [x for x in it.questions if x in valid_q]
        out.append(it)
    return out


def to_markdown(doc: Document, items: list[RevisedItem], cards: list[Requirement], answers: dict[str, str],
                questions: list[Question]) -> str:
    by_id = {c.id: c for c in cards}
    lines = [f"# Исправленные требования: {doc.title}", "",
             "Черновик правок по ответам автора на уточняющие вопросы агента ReqCheck. «Было» взято из документа "
             "дословно, «стало» предлагает агент только на основе ответов.", "", "## Ответы автора", ""]
    for q in questions:
        if (answers.get(q.id) or "").strip():
            lines += [f"- **{q.id}.** {q.text}", f"  Ответ: {answers[q.id].strip()}"]
    lines += ["", "## Правки", ""]
    for i, it in enumerate(items, 1):
        where = f"{it.req_id} ({by_id[it.req_id].label()}), стр. {by_id[it.req_id].line}" if it.req_id \
            else f"новое требование, раздел «{it.section or 'уточнить'}»"
        lines += [f"### {i}. {where}", ""]
        if it.before:
            lines += [f"**Было:** {it.before}", ""]
        lines += [f"**Стало:** {it.after}", ""]
        meta = []
        if it.closes:
            meta.append("закрывает " + ", ".join(it.closes))
        if it.questions:
            meta.append("по ответам " + ", ".join(it.questions))
        if meta:
            lines += [f"_{'; '.join(meta)}._", ""]
        if it.note:
            lines += [it.note, ""]
    return "\n".join(lines)


def save(path: str | Path, text: str) -> Path:
    path = Path(path)
    path.write_text(text, encoding="utf-8")
    return path
