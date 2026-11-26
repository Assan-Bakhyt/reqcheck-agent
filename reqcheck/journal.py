"""Журнал запросов к ИИ в Markdown: чтобы скачать и спокойно разобрать, что агент спрашивал и что получал."""
from __future__ import annotations

STEP_TITLE = {"segment": "Шаг 2. Нарезка", "single": "Шаг 4. Каждое отдельно", "set": "Шаг 5. Всё вместе",
              "critic": "Шаг 6. Критик", "questions": "Шаг 7. Вопросы"}
ROLE = {"system": "Инструкция агента (system)", "user": "Агент -> модель (user)",
        "assistant": "Модель -> агент (assistant)"}
STATUS = {"ok": "ответ принят", "cached": "из кэша", "error": "сбой", "invalid": "невалидный ответ",
          "running": "в работе"}


def _fence(text: str) -> str:
    ticks = "````" if "```" in text else "```"
    return f"{ticks}\n{text}\n{ticks}"


def to_markdown(items: list[dict], title: str = "", full: bool = True) -> str:
    out = [f"# Журнал запросов к ИИ{': ' + title if title else ''}", ""]
    total_pt = sum(i.get("prompt_tokens", 0) for i in items)
    total_ct = sum(i.get("completion_tokens", 0) for i in items)
    out += [f"Запросов: {len(items)}. Токенов: {total_pt} на вход, {total_ct} на выход.", ""]
    seen_system: dict[str, int] = {}
    for it in items:
        head = (f"## #{it['n']} · {STEP_TITLE.get(it['step'], it['step'])} · {it.get('label') or ''} · "
                f"{STATUS.get(it['status'], it['status'])}")
        out += [head, "",
                f"- Отправитель: {it.get('agent')} (шаг агента) -> модель `{it.get('model')}`",
                f"- Время: {it.get('t')}, {round((it.get('ms') or 0) / 1000, 1)} с; токены: "
                f"{it.get('prompt_tokens', 0)} / {it.get('completion_tokens', 0)}; "
                f"параметры: {it.get('params')}"]
        for ev in it.get("events", []):
            out.append(f"- {ev['t']}: {ev['text']}")
        if it.get("error"):
            out.append(f"- Ошибка: {it['error']}")
        out.append("")
        for m in it.get("messages", []):
            content = m["content"]
            if m["role"] == "system" and not full:
                if content in seen_system:
                    out += [f"**{ROLE['system']}**: такая же, как в запросе #{seen_system[content]}.", ""]
                    continue
                seen_system[content] = it["n"]
            out += [f"**{ROLE.get(m['role'], m['role'])}**", "", _fence(content), ""]
    return "\n".join(out)
