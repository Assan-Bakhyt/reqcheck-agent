"""Смоук-тест настоящего LLM-клиента без интернета и без ключа.

Поднимает фейковый OpenAI-совместимый сервер, который отвечает как модель (на эвристиках демо-режима)
и специально ломается так же, как настоящие модели:
- не понимает response_format (400);
- один раз отдаёт битый JSON;
- оборачивает ответ в ```json;
- «думает» дольше лимита: пустой ответ с finish_reason=length, пока лимит не поднимут;
- не понимает параметр seed (400);
- на одну карточку не отвечает вовсе (сбой должен попасть в предупреждения отчёта);
- на первую пачку критика трижды отвечает мусором (критик должен поделить пачку пополам и справиться).
Агент должен всё это пережить и собрать отчёт. Критик режется на пачки по 5, чтобы проверить склейку между пачками.
Проверяется и журнал запросов: каждый вызов модели записан с сообщениями и событиями.

Запуск:  python tests/smoke_fake_api.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from reqcheck.demo_llm import DemoLLM  # noqa: E402

PORT = 8799
fake = FastAPI()
demo = DemoLLM(delay=(0, 0))
calls = {"n": 0, "broken_sent": False, "length_hits": 0, "reasoning_seen": False, "merge_calls": 0,
         "seed_rejected": 0, "split_target": None}


@fake.post("/v1/chat/completions")
async def completions(req: Request):
    body = await req.json()
    calls["n"] += 1
    if "response_format" in body:
        return JSONResponse({"error": {"message": "response_format is not supported by this model"}}, status_code=400)
    if "seed" in body:
        calls["seed_rejected"] += 1
        return JSONResponse({"error": {"message": "Unsupported parameter: seed"}}, status_code=400)
    if "reasoning" in body:
        calls["reasoning_seen"] = True
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "НАБОР требований" in system and body.get("max_tokens", 0) < 12000:
        calls["length_hits"] += 1  # рассуждения съели лимит: пустой ответ
        return _resp(body, "", "length", user)
    if "ОДНО требование" in system and "id: REQ-05\n" in user:
        return _resp(body, "", "stop", user)  # эта карточка никогда не получит ответа
    if "разобраны по частям" in system:
        calls["merge_calls"] += 1
        content = json.dumps({"merges": [{"ids": ["G0", "G1"], "severity": "высокая", "title": "Склейка между пачками"}]},
                             ensure_ascii=False)
        return _resp(body, content, "stop", user)
    if "навести порядок" in system and len(re.findall(r"^[LRS]-\d+ \|", user, re.M)) == 5:
        if calls["split_target"] in (None, user):
            calls["split_target"] = user  # первая полная пачка критика: всегда мусор
            return _resp(body, "не могу", "stop", user)
    if "нарезать документ" in system:
        obj = demo._segment(user)
    elif "ОДНО требование" in system:
        obj = demo._single(user)
    elif "НАБОР требований" in system:
        obj = demo._set(user)
    elif "навести порядок" in system:
        obj = demo._critic(user)
    else:
        obj = demo._questions(user)
    content = "```json\n" + json.dumps(obj.model_dump(), ensure_ascii=False) + "\n```\nГотово."
    if "ОДНО требование" in system and not calls["broken_sent"]:
        calls["broken_sent"] = True
        content = '{"req_id": "REQ-01", "criteria": {'  # битый JSON: клиент должен переспросить
    return _resp(body, content, "stop", user)


def _resp(body, content, finish, user):
    return {"id": "x", "object": "chat.completion", "created": int(time.time()), "model": body["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": len(user) // 4, "completion_tokens": max(1, len(content) // 4),
                      "total_tokens": (len(user) + len(content)) // 4}}


def main() -> int:
    server = uvicorn.Server(uvicorn.Config(fake, host="127.0.0.1", port=PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    time.sleep(1.5)

    tmp = Path(tempfile.mkdtemp())
    os.environ.update({"LLM_BASE_URL": f"http://127.0.0.1:{PORT}/v1", "LLM_API_KEY": "test-key",
                       "LLM_MODEL": "fake/model", "LLM_JSON_MODE": "1"})
    from reqcheck import config, critic
    from reqcheck.llm import LLMClient
    from reqcheck.pipeline import new_job, run_pipeline

    critic.BATCH = 5  # маленькие пачки: проверяем склейку между пачками

    config.load_dotenv = lambda *a, **k: None  # не перетирать тестовые переменные файлом .env
    settings = config.get_settings()
    settings.cache_dir = tmp / "cache"
    llm = LLMClient(settings)
    llm.reasoning = "low"  # как у OpenRouter: проверяем, что параметр уходит в запрос
    out = tmp / "report.md"
    job = new_job("requirements.md", str(out), "hybrid", llm.model_name, False)
    run_pipeline(job, ROOT / "samples" / "requirements.md", llm, settings, printer=print)

    ok = job.status == "done" and out.exists() and out.with_suffix(".html").exists()
    total = llm.stats.total()
    print(f"\nвызовов к фейковому API: {calls['n']}, по шагам: {total}")
    print("JSON-режим выключен после 400:", llm.json_mode is False)
    print("повторов после битого JSON:", total["retries"])
    print("обрезанных ответов (length), пережито:", calls["length_hits"], "| reasoning передан:", calls["reasoning_seen"])
    print("сбоев учтено:", total["failed"], "| проход склейки критика:", calls["merge_calls"])
    warns = (job.result or {}).get("warnings", [])
    print("предупреждения в отчёте:", warns)
    crit_out = [s for s in job.steps if s.key == "critic"][0].output
    print("критик: пачек", crit_out.get("batches"), "разобрано ИИ", crit_out.get("llm_batches"),
          "склейка между пачками:", crit_out.get("cross_merge"))

    # второй прогон должен целиком пойти из кэша
    llm2 = LLMClient(settings)
    llm2.reasoning = "low"
    before = calls["n"]
    job2 = new_job("requirements.md", str(tmp / "report2.md"), "hybrid", llm2.model_name, False)
    run_pipeline(job2, ROOT / "samples" / "requirements.md", llm2, settings)
    print("второй прогон, новых запросов к API:", calls["n"] - before, "| из кэша:", llm2.stats.total()["cached"])

    tr = llm.stats.transcript.dump()
    halves = [t for t in tr if "половина" in (t["label"] or "")]
    q_out = [s for s in job.steps if s.key == "questions"][0].output
    qs = q_out.get("questions", [])
    crit_ids = {f["id"] for f in crit_out["confirmed"] if f["severity"] == "критичная"}
    covered = {t for q in qs for t in q["to"]}
    print("журнал: записей", len(tr), "| с событиями", sum(1 for t in tr if t["events"]),
          "| половинок пачек критика", len(halves), "| seed отклонён раз:", calls["seed_rejected"])
    print("вопросы:", len(qs), "| пробелов", sum(1 for q in qs if q["kind"] == "пробел"),
          "| у всех 2+ вариантов:", all(len(q["options"]) >= 2 for q in qs),
          "| критичные закрыты:", crit_ids <= covered)
    ok = (ok and total["retries"] >= 1 and llm.json_mode is False and job2.status == "done"
          and calls["length_hits"] >= 1 and calls["reasoning_seen"] and total["failed"] >= 1
          and any("Шаг 4" in w for w in warns) and crit_out.get("cross_merge") is True
          and len(tr) == total["calls"] + total["failed"] and len(halves) == 2 and llm.seed is None
          and all(len(q["options"]) >= 2 for q in qs) and crit_ids <= covered
          and any(q["kind"] == "пробел" for q in qs)
          and all(t["status"] in ("ok", "cached", "error", "invalid") for t in tr)
          and Path(job.result["files"]["llm"]).exists())
    print("\nИТОГ СМОУК-ТЕСТА:", "OK" if ok else "FAIL")
    shutil.rmtree(tmp, ignore_errors=True)
    server.should_exit = True
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
