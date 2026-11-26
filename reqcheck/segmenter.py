"""Шаг 2. Нарезка: ИИ выписывает требования на карточки, код ставит номера и проверяет цитаты."""
from __future__ import annotations

import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

from .prompts_loader import prompt
from .schemas import Document, Requirement, SegmentResult
from .textmatch import find_quote, key

PREFIX = {
    "бизнес-цель": "ЦЕЛЬ", "функциональное": "ФТ", "нефункциональное": "НФТ", "данные": "ДАН",
    "интеграция": "ИНТ", "интерфейс": "UI", "архитектура": "АРХ", "процесс": "ПРЦ",
    "тестирование": "ТЕСТ", "критерий приёмки": "ПК", "критерий приемки": "ПК", "API": "API", "api": "API",
}
CHUNK_CHARS = 3000  # фрагменты режем по заголовкам и нарезаем параллельно: так в разы быстрее


def _chunks(doc: Document) -> list[tuple[str, str]]:
    """Документ режем по заголовкам на фрагменты примерно по CHUNK_CHARS символов.
    Возвращает пары (раздел, где начинается фрагмент; текст фрагмента)."""
    rows = doc.numbered().split("\n")
    parts: list[list[str]] = []
    cur: list[str] = []
    size = 0
    for row in rows:
        is_heading = re.match(r"^L\d+ \| #{1,4}\s", row)
        if is_heading and size >= CHUNK_CHARS:
            parts.append(cur)
            cur, size = [], 0
        cur.append(row)
        size += len(row) + 1
    if cur:
        # совсем маленький хвост приклеиваем к предыдущему фрагменту
        if parts and size < CHUNK_CHARS * 0.3:
            parts[-1].extend(cur)
        else:
            parts.append(cur)
    out = []
    for part in parts:
        m = re.match(r"^L(\d+) \|", part[0])
        line = doc.line(int(m.group(1))) if m else None
        out.append((line.section if line else "", "\n".join(part)))
    return out


def segment(doc: Document, llm, progress=None, workers: int = 8) -> list[Requirement]:
    system = prompt("segment")
    chunks = _chunks(doc)
    done = 0

    def run(i: int, section: str, chunk: str):
        where = f"\nФрагмент начинается внутри раздела: {section}" if section else ""
        user = f"Документ: {doc.title}\nФрагмент {i} из {len(chunks)}{where}\n\n{chunk}"
        return llm.ask_json("segment", system, user, SegmentResult, max_tokens=12000,
                            label=f"фрагмент {i}/{len(chunks)}").requirements

    results: dict[int, list[Requirement]] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(chunks)))) as pool:
        futures = {pool.submit(run, i, sec, ch): i for i, (sec, ch) in enumerate(chunks, 1)}
        for fut in as_completed(futures):
            results[futures[fut]] = fut.result()
            done += 1
            if progress:
                progress(done, len(chunks))
    raw: list[Requirement] = [r for i in sorted(results) for r in results[i]]
    return postprocess(raw, doc)


def postprocess(reqs: list[Requirement], doc: Document) -> list[Requirement]:
    seen = set()
    clean: list[Requirement] = []
    for r in reqs:
        if not r.quote.strip():
            continue
        m = find_quote(r.quote, doc, hint=r.line or None)
        if m:
            r.line = m.line
            r.quote = m.text
            r.quote_verified = True
        else:
            r.quote_verified = False
        ln = doc.line(r.line)
        r.section = ln.section if ln else ""
        k = (r.line, key(r.quote))
        if k in seen:
            continue
        seen.add(k)
        clean.append(r)

    clean.sort(key=lambda r: (r.line or 10 ** 6))
    counters: dict[str, int] = defaultdict(int)
    for i, r in enumerate(clean, 1):
        r.id = f"REQ-{i:02d}"
        if r.doc_id:
            r.assigned_id = None
        else:
            prefix = None
            if r.assigned_id and "-" in r.assigned_id:
                prefix = r.assigned_id.rsplit("-", 1)[0].strip().upper() or None
            prefix = prefix or PREFIX.get(r.type, "ТР")
            counters[prefix] += 1
            r.assigned_id = f"{prefix}-{counters[prefix]}"
    return clean
