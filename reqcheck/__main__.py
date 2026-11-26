"""Запуск одной командой:

    python -m reqcheck <файл требований> <файл отчёта> [--mode pipeline|hybrid] [--model ID] [--demo]

Пример:
    python -m reqcheck docs/requirements.pdf reports/report.md
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import get_settings


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="python -m reqcheck",
                                 description="Агент проверки требований: читает документ и пишет отчёт.")
    ap.add_argument("input", help="путь к файлу требований (.pdf, .docx, .md, .txt)")
    ap.add_argument("output", help="путь к файлу отчёта (.md). Рядом появятся .html и .json")
    ap.add_argument("--mode", choices=["pipeline", "hybrid"], default="pipeline",
                    help="проверка набора: pipeline (5 тематических проверок) или hybrid (4 роли-эксперта)")
    ap.add_argument("--model", default=None, help="ID модели (по умолчанию LLM_MODEL из .env)")
    ap.add_argument("--demo", action="store_true", help="демо без ИИ и без ключа (не для сдачи)")
    args = ap.parse_args(argv)

    from .demo_llm import DemoLLM
    from .llm import LLMClient, LLMError
    from .pipeline import new_job, run_pipeline

    settings = get_settings(args.model)
    out = Path(args.output)
    if out.suffix.lower() != ".md":
        out = out.with_suffix(".md")
    try:
        llm = DemoLLM() if args.demo else LLMClient(settings)
    except LLMError as e:
        print(f"ОШИБКА: {e}")
        return 2

    print(f"ReqCheck: {args.input} -> {out}")
    print(f"Модель: {llm.model_name}" + ("" if llm.is_demo else f" ({settings.provider})") +
          f", режим: {args.mode}")
    job = new_job(Path(args.input).name, str(out), args.mode, llm.model_name, llm.is_demo)
    run_pipeline(job, args.input, llm, settings, printer=print)
    if job.status != "done":
        return 1
    v = job.result["verdict"]
    s = job.result["summary"]
    print()
    print(f"ИТОГ: {v['label']}")
    print(f"Требований: {s['requirements']}, нарушений: {s['findings']} "
          f"(критичных {s['by_severity']['критичная']}, высоких {s['by_severity']['высокая']})")
    for k, p in job.result["files"].items():
        print(f"  {k}: {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
