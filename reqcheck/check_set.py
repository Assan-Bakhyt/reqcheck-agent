"""Шаг 5. ИИ проверяет набор требований целиком. Запускается ПОСЛЕ шага 4 и видит его находки.

Пять узких тематических проверок, каждая отдельным запросом к модели, параллельно. Проверки не повторяют
то, что уже нашли линтер и рецензенты шага 4, а ищут противоречия и пробелы МЕЖДУ пунктами.
Дубли между проверками потом склеивает критик (шаг 6).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from .llm import LLMError, LLMFatal
from .prompts_loader import prompt
from .schemas import Document, Finding, Requirement, SetResult

PIPELINE_CHECKS = {
    "противоречия": "Противоречия между пунктами: разные значения, правила или условия для одного и того же; "
                    "правила-ограничения (например, «не больше одного») против правил, которые разрешают повтор; "
                    "примеры и ожидаемые результаты критериев приёмки против функциональных требований; описание "
                    "метода API против его HTTP-метода, кодов ответа и примеров; разные типы или единицы одного и "
                    "того же поля в разных местах.",
    "пропуски": "Полнота набора: чего не хватает, чтобы разработать и протестировать. Не описано поведение в "
                "граничных и ошибочных случаях, при выключенной функции, при изменении настроек, при возвратах и "
                "отменах; нет нефункциональных требований (доступность, нагрузка, безопасность, логирование); "
                "нет нужных методов API или полей данных; пустые разделы; нет схемы отката.",
    "термины": "Терминология и единицы: одно и то же названо по-разному, одно слово используется для разных "
               "вещей, термин не определён, единицы измерения не согласованы.",
    "согласованность частей": "Согласованность частей документа между собой: основная спецификация против "
                              "дочерней (например, API), архитектура против sequence-диаграммы, требований к "
                              "данным, интеграции и UI. Что объявлено в одной части, но отсутствует или "
                              "описано иначе в другой. Отдельно сверь логику и проверки API с условиями "
                              "функциональных требований: кто может выполнять действие, для каких объектов и с "
                              "какими ограничениями. Если условие из функциональных требований API не проверяет, "
                              "это пропуск.",
    "приёмка и трассируемость": "Критерии приёмки против требований. Пройди КАЖДЫЙ критерий приёмки как тест: "
                                "возьми его исходные данные, примени к ним правила функциональных требований шаг "
                                "за шагом и сравни свой итог с ожидаемым результатом критерия. Если итог другой, "
                                "это противоречие (критичная). Затем: какие требования не покрыты критериями "
                                "приёмки, у каких критериев не хватает предусловий. Трассируемость (есть ли "
                                "идентификаторы), ранжирование по важности (IEEE 830).",
}

def _cards_table(cards: list[Requirement]) -> str:
    return "\n".join(f"{c.id} | {c.label()} | {c.type} | L{c.line} | «{c.quote}»" for c in cards)


def _known(findings: list[Finding]) -> str:
    rows = [f"- {f.fid} | {', '.join(f.req_ids) or 'документ'} | {f.criterion} | {f.problem[:150]}"
            for f in findings]
    return "\n".join(rows[:160]) or "пока ничего"


def check_set(doc: Document, cards: list[Requirement], known: list[Finding], llm,
              workers: int = 6, progress=None) -> tuple[list[dict], list[Finding]]:
    common = prompt("set_common")
    tasks = PIPELINE_CHECKS
    base_user = (f"ДОКУМЕНТ: {doc.title}\n\n{doc.numbered()}\n\n=====\nСПИСОК ТРЕБОВАНИЙ "
                 f"(номер | номер в документе | тип | строка | цитата):\n{_cards_table(cards)}\n\n"
                 f"=====\nУЖЕ НАЙДЕНО линтером и рецензентами шага 4 (не повторяй, но можешь использовать как "
                 f"подсказку для проблем между пунктами):\n{_known(known)}")
    valid = {c.id for c in cards}
    done = 0

    def run(name: str, focus: str):
        system = common.replace("{focus}", focus)
        return name, llm.ask_json("set", system, base_user + f"\n\n=====\nПРОВЕРКА: {name}", SetResult,
                                  max_tokens=8000, label=name)

    per_task: list[dict] = []
    findings: list[Finding] = []
    with ThreadPoolExecutor(max_workers=min(workers, len(tasks))) as pool:
        futures = [pool.submit(run, n, f) for n, f in tasks.items()]
        results = {}
        for fut, name in zip(futures, tasks):
            try:
                _, res = fut.result()
                results[name] = (res, None)
            except LLMFatal:
                raise
            except LLMError as e:
                results[name] = (None, str(e))
            done += 1
            if progress:
                progress(done, len(tasks))

    n = 0
    for name in tasks:
        res, err = results[name]
        fids = []
        if res:
            for d in res.findings:
                req_ids = [r for r in d.req_ids if r in valid]
                n += 1
                f = Finding(fid=f"S-{n:02d}", source=f"шаг 5: {name}", req_ids=req_ids,
                            criterion=d.type or name, severity=d.severity, quotes=d.quotes,
                            problem=d.problem, fix=d.fix)
                findings.append(f)
                fids.append(f.fid)
        per_task.append({"check": name, "kind": "проверка",
                         "focus": tasks[name], "finding_fids": fids, "error": err})
    return per_task, findings
