"""Шаг 3. Линтер: правила без ИИ.

Точные правила (SURE) сразу дают замечание. Подозрительные слова (MAYBE) дают подсказку для шага 4:
ИИ сам решит, дефект это или нет. Линтер ничего не удаляет и не меняет.
"""
from __future__ import annotations

import re
from collections import defaultdict

from .schemas import Document, Finding, Hint, Requirement
from .textmatch import soft

# (код, регулярка, что не так, критерий, критичность, как исправить)
SURE_RULES = [
    ("PLACEHOLDER", r"заполня\w*\s+(позже|позднее|тестировщик\w*|аналитик\w*|разработчик\w*)",
     "Раздел не заполнен: вместо требований стоит заглушка.", "полное", "высокая",
     "Заполнить раздел до передачи документа в разработку."),
    ("PLACEHOLDER", r"\b(TBD|TODO|TBA)\b",
     "В тексте осталась заглушка TBD/TODO.", "полное", "высокая", "Заменить заглушку конкретным значением."),
    ("PLACEHOLDER", r"уточн\w*\s+(позже|позднее|дополнительно|в процессе)",
     "Решение отложено «на потом»: требование неполное.", "полное", "высокая",
     "Зафиксировать решение в документе."),
    ("NO_VERSION", r"верси\w*[^\n]{0,60}не\s+заполн",
     "Не указаны версия и дата документа.", "по шаблону", "средняя",
     "Указать номер версии и дату, вести историю изменений."),
    ("EMPTY_VALUE", r"(\|\s*[—–-]\s*\|)|(:\s*[—–]\s*(\||$))",
     "Значение в таблице не заполнено (стоит прочерк).", "полное", "средняя",
     "Заполнить значение или явно написать «не применяется» с причиной."),
]
UNCHECKED_RE = r"Да\s*/\s*Нет"

WEAK_WORDS = [
    "быстро", "мгновенно", "моментально", "удобно", "удобный", "понятно", "интуитивно", "эффективно",
    "оптимально", "достаточно", "при необходимости", "по возможности", "и т.д", "и т. д", "и т.п", "и т. п",
    "и тому подобное", "примерно", "около", "приблизительно", "максимум", "минимум", "как правило", "обычно",
    "своевременно", "корректно", "надёжно", "надежно", "гибко", "некоторые", "различные", "соответствующ",
    "и/или", "современн", "в момент", "и прочее", "если потребуется",
]
UNITS = [("тиын", r"тенге|₸")]

RULES_FOR_UI = {
    "Точно ошибка (сразу замечание)": [
        "заглушки: «заполняются позже / тестировщиками», TBD, TODO",
        "«Да / Нет» без отметок в чек-листе",
        "прочерк вместо значения в таблице",
        "не заполнены версия и дата",
        "пустой раздел или пустая таблица",
        "GET для операции, которая что-то меняет",
        "код ответа в заголовке не совпадает с описанием",
    ],
    "Подозрение (подсказка для ИИ)": [", ".join(f"«{w}»" for w in WEAK_WORDS[:18]) + " ...",
                                       "разные единицы в одном месте: тиыны и тенге"],
}


def _cards_on(line: int, cards: list[Requirement]) -> list[str]:
    return [c.id for c in cards if c.line == line]


def _clean(text: str) -> str:
    return soft(re.sub(r"^#+\s*", "", text))


def lint(doc: Document, cards: list[Requirement]) -> tuple[list[Finding], list[Hint]]:
    findings: list[Finding] = []
    hints: list[Hint] = []

    # --- точные правила по всему тексту ---
    grouped: dict[str, dict] = {}
    for ln in doc.lines:
        for code, rx, problem, crit, sev, fix in SURE_RULES:
            m = re.search(rx, ln.text, re.IGNORECASE)
            if not m:
                continue
            quote = soft(m.group(0)).strip(" |:")
            if code != "PLACEHOLDER" or len(quote) < 4:
                quote = _clean(ln.text)[:120]
            g = grouped.setdefault(code + problem, {"code": code, "problem": problem, "crit": crit, "sev": sev,
                                                    "fix": fix, "lines": [], "quotes": [], "reqs": []})
            g["lines"].append(ln.n)
            if quote not in g["quotes"]:
                g["quotes"].append(quote)
            g["reqs"] += [r for r in _cards_on(ln.n, cards) if r not in g["reqs"]]

    unchecked = [ln for ln in doc.lines if re.search(UNCHECKED_RE, ln.text)]
    if len(unchecked) >= 2:
        grouped["UNCHECKED"] = {"code": "UNCHECKED", "crit": "по шаблону", "sev": "средняя",
                                "problem": f"Чек-лист ревью оставлен шаблоном: в {len(unchecked)} строках «Да / Нет» "
                                           f"не проставлены отметки. Ревью требований не проводилось.",
                                "fix": "Провести ревью и проставить отметки в чек-листе.",
                                "lines": [ln.n for ln in unchecked], "quotes": [_clean(unchecked[0].text)[:120]],
                                "reqs": []}

    # --- пустые разделы и пустые таблицы ---
    heads = [(ln.n, len(re.match(r"^(#+)", ln.text).group(1)), ln) for ln in doc.lines
             if re.match(r"^#{1,6}\s", ln.text)]
    for i, (n, level, ln) in enumerate(heads):
        nxt_n = heads[i + 1][0] if i + 1 < len(heads) else len(doc.lines) + 1
        nxt_level = heads[i + 1][1] if i + 1 < len(heads) else 0
        body = [doc.line(k) for k in range(n + 1, nxt_n) if doc.line(k) and doc.line(k).text.strip()]
        if not body and (nxt_level <= level):
            title = _clean(ln.text)
            grouped["EMPTY_SECTION" + title] = {"code": "EMPTY_SECTION", "crit": "полное", "sev": "средняя",
                                                "problem": f"Раздел «{title}» пуст.",
                                                "fix": "Заполнить раздел или удалить его с пояснением.",
                                                "lines": [n], "quotes": [title], "reqs": []}
        rows = [b for b in body if b.text.strip().startswith("|")]
        empty_rows = [b for b in rows if re.match(r"^\|(\s*\|)+\s*$", b.text.strip())]
        data_rows = [b for b in rows if not re.match(r"^\|[\s:|-]+\|?$", b.text.strip())]
        if empty_rows and len(empty_rows) >= len(data_rows) - 1:
            title = _clean(ln.text)
            grouped["EMPTY_TABLE" + title] = {"code": "EMPTY_TABLE", "crit": "по шаблону", "sev": "средняя",
                                              "problem": f"Таблица в разделе «{title}» не заполнена.",
                                              "fix": "Заполнить таблицу (ответственные, согласования).",
                                              "lines": [n] + [b.n for b in empty_rows], "quotes": [title],
                                              "reqs": []}

    # --- GET для изменяющей операции ---
    get_lines = [ln for ln in doc.lines if re.search(r"(REST type|метод|method)[^|]*\|\s*\**\s*GET\b", ln.text, re.I)]
    mut = [(ln, m) for ln in doc.lines
           for m in [re.search(r"/[\w/]*?(save|create|update|delete|remove|add|set)\w*", ln.text, re.I)] if m]
    if get_lines and mut:
        ln, m = mut[0]
        grouped["GET"] = {"code": "HTTP_GET_MUTATION", "crit": "корректное", "sev": "высокая",
                          "problem": "Операция, которая меняет данные, описана методом GET. GET не должен менять "
                                     "состояние: запрос могут повторить браузер, прокси или кэш, а параметры "
                                     "попадают в логи.",
                          "fix": "Использовать POST или PUT, параметры передавать в теле запроса.",
                          "lines": [get_lines[0].n, ln.n], "quotes": [m.group(0)],
                          "reqs": _cards_on(get_lines[0].n, cards) + _cards_on(ln.n, cards)}

    # --- код ответа в заголовке не совпадает с описанием ---
    cur_code = None
    for ln in doc.lines:
        h = re.match(r"^#{2,6}\s*\**\s*(\d{3})\b", ln.text)
        if h:
            cur_code = h.group(1)
            if cur_code == "200" and re.search(r"created", ln.text, re.I):
                grouped["CREATED200"] = {"code": "STATUS_MISMATCH", "crit": "корректное", "sev": "средняя",
                                         "problem": "Статус 200 подписан как «Created», но Created это код 201: заголовок противоречит коду.",
                                         "fix": "Указать один код: 200 OK или 201 Created.",
                                         "lines": [ln.n], "quotes": [_clean(ln.text)[:80]],
                                         "reqs": _cards_on(ln.n, cards)}
            continue
        m = re.search(r"возвраща\w*\s+(\d{3})", ln.text)
        if cur_code and m and m.group(1) != cur_code:
            grouped["STATUS" + str(ln.n)] = {"code": "STATUS_MISMATCH", "crit": "корректное", "sev": "высокая",
                                             "problem": f"В разделе статуса {cur_code} сказано, что возвращается "
                                                        f"{m.group(1)}: заголовок противоречит описанию, непонятно, какой код вернёт сервис.",
                                             "fix": "Привести заголовок, описание и список статусов к одному коду.",
                                             "lines": [ln.n], "quotes": [soft(m.group(0))],
                                             "reqs": _cards_on(ln.n, cards)}

    titles = {"PLACEHOLDER": "Заглушка вместо требований", "NO_VERSION": "Нет версии и даты документа",
              "EMPTY_VALUE": "Пустые значения в таблицах", "UNCHECKED": "Чек-лист ревью не заполнен",
              "EMPTY_SECTION": "Пустой раздел", "EMPTY_TABLE": "Пустая таблица",
              "HTTP_GET_MUTATION": "Изменение данных через GET", "STATUS_MISMATCH": "Коды ответа не совпадают"}
    for g in grouped.values():
        findings.append(Finding(source="линтер", req_ids=g["reqs"], criterion=g["crit"], severity=g["sev"],
                                quotes=g["quotes"][:3], lines=sorted(set(g["lines"]))[:12],
                                problem=g["problem"], fix=g["fix"], title=titles.get(g["code"], "")))

    # --- трассируемость: сколько требований без номера ---
    no_id = [c for c in cards if not c.doc_id]
    if cards and len(no_id) > 3 and len(no_id) / len(cards) > 0.3:
        findings.append(Finding(
            source="линтер", req_ids=[c.id for c in no_id[:10]], criterion="трассируемость", severity="средняя",
            quotes=[], lines=sorted({c.line for c in no_id})[:12],
            title="Требования без идентификаторов",
            problem=f"{len(no_id)} из {len(cards)} требований не имеют номера в документе "
                    f"(нефункциональные, данные, интеграция, критерии приёмки, API). На них нельзя сослаться, "
                    f"трассировка к тестам невозможна.",
            fix="Пронумеровать все требования единой схемой (например, НФТ-1, ДАН-1, ПК-1)."))

    # --- ранжирование по важности (IEEE 830, п. 4.3.5) ---
    full = "\n".join(ln.text for ln in doc.lines)
    if cards and not re.search(r"приоритет|priority|важност|MoSCoW|\bmust\b|\bshould\b|обязательн\w* к реализации",
                               full, re.IGNORECASE):
        findings.append(Finding(
            source="линтер", req_ids=[], criterion="ранжирование", severity="низкая", quotes=[], lines=[],
            title="Нет приоритетов требований",
            problem="Требования не ранжированы по важности или стабильности: нигде не указан приоритет. "
                    "При нехватке времени непонятно, что делать первым.",
            fix="Указать приоритет каждому требованию (например, MoSCoW: must / should / could)."))

    # --- подсказки по цитатам карточек ---
    for c in cards:
        low = c.quote.lower()
        for w in WEAK_WORDS:
            if w in low:
                hints.append(Hint(req_id=c.id, word=w, line=c.line,
                                  note="Размытое слово: проверь, задано ли измеримое значение"))
        for a, b in UNITS:
            if a in low and re.search(b, low):
                hints.append(Hint(req_id=c.id, word=f"{a} / {b}", line=c.line,
                                  note="Разные единицы измерения в одном требовании"))
    by_req = defaultdict(set)
    uniq = []
    for h in hints:
        if h.word not in by_req[h.req_id]:
            by_req[h.req_id].add(h.word)
            uniq.append(h)

    for i, f in enumerate(findings, 1):
        f.fid = f"L-{i:02d}"
    return findings, uniq
