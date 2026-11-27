"""Демо-режим: фейковый «ИИ» на простых эвристиках, без сети и без ключа.

Нужен только чтобы посмотреть интерфейс и проверить, что конвейер работает.
Отчёт в демо-режиме помечается и НЕ годится для сдачи: там нет настоящей проверки.
"""
from __future__ import annotations

import json
import random
import re
import time

from .llm import Stats
from .schemas import (CRITERIA_NAMES, CriticResult, MergeResult, QuestionsResult, RevisionResult, SegmentResult, SetResult,
                      SingleCheck)

TYPE_BY_HEAD = [
    ("нефункцион", "нефункциональное"), ("функцион", "функциональное"), ("данн", "данные"),
    ("интеграц", "интеграция"), ("прием", "критерий приёмки"), ("приём", "критерий приёмки"),
    ("тестир", "тестирование"), ("цел", "бизнес-цель"), ("архитект", "архитектура"), ("ui", "интерфейс"),
    ("дизайн", "интерфейс"), ("bpmn", "процесс"), ("sequence", "процесс"), ("схем", "процесс"),
]
SKIP_HEADS = ("ревью", "согласующ", "общие сведения", "общие параметры", "статусы", "ответ")
VAGUE = {"получает": ("проверяемое", "Доставка зависит от устройства пользователя, система её не контролирует."),
         "мгновенно": ("проверяемое", "Нет измеримого порога времени."),
         "быстро": ("проверяемое", "Нет измеримого порога времени."),
         "в момент": ("однозначное", "Непонятно, какая задержка допустима."),
         "заполня": ("полное", "Раздел не заполнен, вместо требований заглушка."),
         "и т.д": ("однозначное", "Перечень не закрыт: «и т.д.» оставляет место для толкований.")}


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[А-ЯA-Z])", text.strip())
    return [p.strip() for p in parts if len(p.strip()) > 8]


class DemoLLM:
    is_demo = True
    model_name = "demo (эвристики без ИИ)"

    def __init__(self, stats: Stats | None = None, delay: tuple[float, float] = (0.15, 0.45)):
        self.stats = stats or Stats()
        self.delay = delay
        self.rng = random.Random(42)

    def ask_json(self, step, system, user, schema, max_tokens=4000, label="", agent=""):
        rec = self.stats.transcript.open(step, label, self.model_name,
                                         [{"role": "system", "content": system}, {"role": "user", "content": user}],
                                         max_tokens, {"temperature": 0, "demo": True}, agent)
        time.sleep(self.rng.uniform(*self.delay))
        if schema is SegmentResult:
            obj = self._segment(user)
        elif schema is SingleCheck:
            obj = self._single(user)
        elif schema is RevisionResult:
            obj = self._revise(user)
        elif schema is SetResult:
            obj = self._set(user)
        elif schema is CriticResult:
            obj = self._critic(user)
        elif schema is QuestionsResult:
            obj = self._questions(user)
        elif schema is MergeResult:
            obj = MergeResult()
        else:
            obj = schema()
        answer = json.dumps(obj.model_dump(), ensure_ascii=False, indent=1)
        self.stats.add(step, False, 0, 0, 0)
        self.stats.example(step, system, user, answer)
        self.stats.transcript.push(rec, "assistant", answer)
        self.stats.transcript.close(rec, "ok", len(system + user) // 4, len(answer) // 4)
        return obj

    # --- шаг 2 ---
    def _segment(self, user: str) -> SegmentResult:
        reqs, heads, api, fence = [], [], False, False
        rows = [r for r in user.split("\n") if re.match(r"^L\d+ \| ", r)]
        parsed = [(int(r.split(" | ", 1)[0][1:]), r.split(" | ", 1)[1]) for r in rows]
        for idx, (n, text) in enumerate(parsed):
            if text.strip().startswith("```"):
                fence = not fence
                continue
            if fence:
                continue
            h = re.match(r"^(#+)\s+(.*)", text)
            if h:
                level, name = len(h.group(1)), h.group(2).lower()
                heads = [x for x in heads if x[0] < level] + [(level, name)]
                if level == 2:
                    api = "api" in name or "rest" in name
                continue
            head = " ".join(x[1] for x in heads)
            if not any(x[0] >= 2 for x in heads) or any(s in head for s in SKIP_HEADS):
                continue
            typ = "API" if api else next((t for k, t in TYPE_BY_HEAD if k in heads[-1][1]), "функциональное") \
                if heads else "функциональное"
            s = text.strip()
            if s.startswith("|"):
                nxt = parsed[idx + 1][1].strip() if idx + 1 < len(parsed) else ""
                if re.match(r"^\|[\s:|-]+\|?$", s) or re.match(r"^\|[\s:|-]+\|?$", nxt) or "**" in s:
                    continue
                cells = [c.strip() for c in s.strip("|").split("|")]
                if not any(cells):
                    continue
                reqs.append({"type": typ, "line": n, "quote": " | ".join(cells), "summary": cells[0][:60]})
                continue
            m = re.match(r"^[*-]\s+\*\*([A-ZА-Я]{1,4}-\d+(?:\.\d+)*)\.?\*\*\s*(.*)", s)
            if m:
                sents = _sentences(m.group(2))
                for i, sent in enumerate(sents, 1):
                    reqs.append({"doc_id": m.group(1), "part": f"{i}/{len(sents)}" if len(sents) > 1 else None,
                                 "type": typ, "line": n, "quote": sent, "summary": sent[:60]})
                continue
            s2 = re.sub(r"^(\d+\.|[*-])\s+", "", s)
            if len(s2) > 15:
                for sent in _sentences(s2) or [s2]:
                    reqs.append({"type": typ, "line": n, "quote": sent, "summary": sent[:60]})
        return SegmentResult.model_validate({"requirements": reqs})

    # --- шаг 4 ---
    def _single(self, user: str) -> SingleCheck:
        rid = (re.search(r"^id: (\S+)", user, re.M) or [None, ""])[1]
        quote = (re.search(r"^цитата: «(.*)»$", user, re.M) or [None, ""])[1]
        hints = re.findall(r"^- «(.+?)»:", user.split("ПОДСКАЗКИ ЛИНТЕРА:")[-1], re.M)
        crit = {c: True for c in CRITERIA_NAMES}
        findings = []
        low = quote.lower()
        for word, (c, problem) in VAGUE.items():
            if word in low:
                i = low.index(word)
                start = max(0, low.rfind(" ", 0, max(0, i - 12)) + 1)
                frag = quote[start:i + len(word) + 12].strip()
                crit[c] = False
                findings.append({"criterion": c, "severity": "высокая", "quote": frag,
                                 "problem": "[демо] " + problem, "fix": "[демо] Задать измеримое условие."})
        resolved = [{"word": h, "is_defect": h in ("быстро", "удобно", "и т.д", "примерно", "около"),
                     "why": "[демо] эвристика"} for h in hints]
        return SingleCheck.model_validate({"req_id": rid, "criteria": crit, "hints_resolved": resolved,
                                           "findings": findings})

    # --- шаг 5 ---
    def _set(self, user: str) -> SetResult:
        check = (re.search(r"(?:ПРОВЕРКА|ЭКСПЕРТ): (.+)$", user, re.M) or [None, ""])[1].strip()
        cards = re.findall(r"^(REQ-\d+) \| (.+?) \| (.+?) \| L(\d+) \| «(.*)»$", user, re.M)
        out = []
        if check in ("противоречия", "Ведущий бизнес-аналитик"):
            a = next((c for c in cards if "дате совершения" in c[4]), None)
            b = next((c for c in cards if "Провести" in c[4] and "феврал" in c[4].lower()), None)
            if a and b:
                out.append({"type": "противоречие", "req_ids": [a[0], b[0]], "severity": "критичная",
                            "quotes": ["по дате совершения покупки", "Февральский счётчик вырос"],
                            "problem": "[демо] Месяц по дате совершения покупки, а критерий приёмки ждёт рост "
                                       "февральского счётчика для покупки 31 января.",
                            "fix": "[демо] Выбрать одну дату и привести к ней оба пункта."})
        if check in ("приёмка и трассируемость", "QA-инженер"):
            func = [c for c in cards if c[2] == "функциональное"]
            acc = [c for c in cards if c[2].startswith("критерий")]
            if func and len(acc) < len(func):
                out.append({"type": "пропуск", "req_ids": [c[0] for c in func[:4]], "severity": "высокая",
                            "quotes": [" ".join(func[-1][4].split()[:5])],
                            "problem": f"[демо] Функциональных требований {len(func)}, критериев приёмки "
                                       f"{len(acc)}: часть требований не покрыта приёмкой.",
                            "fix": "[демо] Добавить критерии приёмки на каждое функциональное требование."})
        return SetResult.model_validate({"findings": out})

    # --- шаг 6 ---
    def _critic(self, user: str) -> CriticResult:
        rows = re.findall(r"^([LRS]-\d+) \| (.+?) \| (.+?) \| стр\. .+? \| (.+?) \| (.+?) \| цитаты: (.+?) \| ", user, re.M)
        groups: dict[tuple, list[str]] = {}
        sev: dict[tuple, str] = {}
        for fid, src, reqs, crit, s, quotes in rows:
            first = re.findall(r"«(.+?)»", quotes)
            k = (reqs, first[0].lower() if first else fid)
            groups.setdefault(k, []).append(fid)
            sev.setdefault(k, s)
        return CriticResult.model_validate({"groups": [{"fids": v, "keep": True, "severity": sev[k], "title": ""}
                                                       for k, v in groups.items()]})

    # --- шаг 7 ---
    def _questions(self, user: str) -> QuestionsResult:
        rows = re.findall(r"^(Д-\d+) \| (.+?) \| (.+?) \| требования: (.+?) \|", user, re.M)
        qs = [{"kind": "дефект", "topic": "Дефект", "to": [d], "req_ids": [r.strip() for r in reqs.split(",")][:3],
               "severity": s, "text": f"[демо] {t.rstrip('.')}: как правильно?",
               "options": ["[демо] Исправить как предлагает агент", "[демо] Оставить как есть"],
               "why": "[демо] без ответа разработка и тест разойдутся"}
              for d, s, t, reqs in rows if s in ("критичная", "высокая")][:8]
        gaps = re.findall(r"^- (.+?): (.+)$", user.split("КАНДИДАТЫ В ПРОБЕЛЫ")[-1], re.M)
        qs += [{"kind": "пробел", "topic": topic, "severity": "средняя", "text": "[демо] " + q,
                "options": ["[демо] Вариант А", "[демо] Вариант Б"], "why": "[демо] документ об этом молчит"}
               for topic, q in gaps[:5]]
        return QuestionsResult.model_validate({"questions": qs})

    # --- правки по ответам ---
    def _revise(self, user: str) -> RevisionResult:
        qa = re.findall(r"^(В\d+) \| замечания: (.*?) \| требования: (.*?)\n  Вопрос: (.*)\n  Ответ автора: (.*)$",
                        user, re.M)
        items = []
        for qid, to, reqs, q, a in qa:
            req = next((r.strip() for r in reqs.split(",") if r.strip().startswith("REQ-")), "")
            items.append({"req_id": req, "section": "" if req else "Критерии приёмки",
                          "after": f"[демо] Требование переписано по ответу «{a}».",
                          "closes": [t.strip() for t in to.split(",") if t.strip().startswith("Д-")],
                          "questions": [qid], "note": "[демо] правка по ответу автора"})
        return RevisionResult.model_validate({"items": items})
