"""Поиск цитат в документе: точный и нечёткий. Основа защиты от выдуманных цитат.

Сравниваем без учёта регистра, вида кавычек и тире, но в отчёт отдаём настоящий текст документа.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from .schemas import Document

# замены «символ на символ»: длина строки не меняется, поэтому позиции совпадают с оригиналом
_FOLD = str.maketrans({"«": '"', "»": '"', "“": '"', "”": '"', "„": '"', "’": "'", "‘": "'",
                       "—": "-", "–": "-", " ": " ", "ё": "е", "Ё": "Е"})


def lite(s: str) -> str:
    """Убирает markdown и лишние пробелы, символы текста не трогает."""
    s = re.sub(r"[*_`]+", "", s or "")
    s = re.sub(r"\s*\|\s*", " | ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip(" |")


def fold(s: str) -> str:
    return s.translate(_FOLD).lower()


def key(s: str) -> str:
    return fold(lite(s))


soft = lite  # совместимость


def _strip_ellipsis(q: str) -> str:
    q = re.sub(r"^(\.\.\.|…)\s*", "", q)
    return re.sub(r"\s*(\.\.\.|…)$", "", q)


@dataclass
class Match:
    line: int
    text: str
    score: float


def _order(doc: Document, hint: int | None) -> list:
    lines = [ln for ln in doc.lines if ln.text.strip()]
    if hint:
        lines.sort(key=lambda ln: abs(ln.n - hint))
    return lines


def find_quote(quote: str, doc: Document, hint: int | None = None, threshold: float = 88) -> Match | None:
    q = _strip_ellipsis(lite(quote))
    if len(q) < 3:
        return None
    kq = fold(q)
    lines = _order(doc, hint)

    # 1. точное совпадение: вырезаем настоящий текст из строки
    for ln in lines:
        lt = lite(ln.text)
        i = fold(lt).find(kq)
        if i != -1:
            return Match(ln.n, lt[i:i + len(kq)], 100.0)

    # 2. цитата с пропуском «...» внутри: все куски в одной строке
    pieces = [p.strip() for p in re.split(r"\.\.\.|…", q) if len(p.strip()) >= 4]
    if len(pieces) > 1:
        for ln in lines:
            k = key(ln.text)
            if all(fold(p) in k for p in pieces):
                return Match(ln.n, q, 99.0)

    # 3. цитата на стыке двух строк
    for ln in lines:
        nxt = doc.line(ln.n + 1)
        if nxt and nxt.text.strip():
            lt = lite(ln.text + " " + nxt.text)
            i = fold(lt).find(kq)
            if i != -1:
                return Match(ln.n, lt[i:i + len(kq)], 98.0)

    # 4. нечёткое совпадение: модель чуть исказила цитату, берём настоящий текст
    best: Match | None = None
    for ln in lines:
        lt = lite(ln.text)
        if not lt:
            continue
        res = fuzz.partial_ratio_alignment(q, lt, processor=fold)
        if res is None or res.score < threshold:
            continue
        a, b = res.dest_start, res.dest_end
        while a > 0 and lt[a - 1].isalnum():  # не резать слова пополам
            a -= 1
        while b < len(lt) and lt[b].isalnum():
            b += 1
        real = lt[a:b].strip()
        if len(real) >= max(3, int(len(q) * 0.6)) and (best is None or res.score > best.score):
            best = Match(ln.n, real, float(res.score))
    return best
