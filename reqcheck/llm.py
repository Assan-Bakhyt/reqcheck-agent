"""Клиент LLM: один на все шаги.

Что он делает:
- ходит в любой OpenAI-совместимый API (OpenRouter, Gemini, Ollama);
- просит строгий JSON и проверяет ответ Pydantic-схемой;
- при невалидном ответе переспрашивает модель (до 2 раз), при 5xx ждёт и повторяет;
- при 429 (лимит запросов, частый на бесплатных ключах) ставит общую паузу для всех потоков и ждёт
  столько, сколько просит провайдер (Retry-After), иначе с растущей задержкой;
- кэширует удачные ответы на диск: повторный прогон даёт тот же результат и не стоит денег;
- считает вызовы и токены по шагам;
- ведёт журнал: каждый запрос к модели (кто спросил, что ушло, что вернулось) пишется рядом с отчётом
  в файл .llm.json.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import threading
import time
from pathlib import Path
from typing import Type, TypeVar

from pydantic import BaseModel, ValidationError

from .config import Settings

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


class LLMFatal(LLMError):
    """Ошибка, при которой продолжать прогон бессмысленно: нет ключа, модель не найдена, нет баланса."""


def parse_json(raw: str):
    """Достаёт JSON из ответа модели, даже если он обёрнут в ```json или окружён текстом."""
    if raw is None:
        raise ValueError("пустой ответ модели")
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        raise ValueError("в ответе нет JSON")
    start = min(starts)
    end = max(text.rfind("}"), text.rfind("]"))
    if end <= start:
        raise ValueError("JSON в ответе оборван")
    return json.loads(text[start:end + 1])


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.by_step: dict[str, dict] = {}
        self.examples: dict[str, dict] = {}
        self.transcript = Transcript()

    EMPTY = {"calls": 0, "cached": 0, "prompt_tokens": 0, "completion_tokens": 0, "retries": 0, "failed": 0}

    def add(self, step: str, cached: bool, prompt_tokens: int = 0, completion_tokens: int = 0, retries: int = 0):
        with self.lock:
            s = self.by_step.setdefault(step, dict(self.EMPTY))
            s["calls"] += 1
            s["cached"] += int(cached)
            s["prompt_tokens"] += prompt_tokens
            s["completion_tokens"] += completion_tokens
            s["retries"] += retries

    def fail(self, step: str, prompt_tokens: int = 0, completion_tokens: int = 0, retries: int = 0):
        """Вызов, который так и не дал ответа: тоже считаем, чтобы в отчёте было видно сбои."""
        with self.lock:
            s = self.by_step.setdefault(step, dict(self.EMPTY))
            s["failed"] += 1
            s["prompt_tokens"] += prompt_tokens
            s["completion_tokens"] += completion_tokens
            s["retries"] += retries

    def example(self, step: str, system: str, user: str, answer: str):
        with self.lock:
            if step not in self.examples:
                cut = lambda s, n: s if len(s) <= n else s[:n] + f"\n... (обрезано, всего {len(s)} символов)"
                self.examples[step] = {"system": cut(system, 6000), "user": cut(user, 6000),
                                       "answer": cut(answer, 6000)}

    def step(self, step: str) -> dict:
        with self.lock:
            return dict(self.by_step.get(step, self.EMPTY))

    def total(self) -> dict:
        with self.lock:
            t = dict(self.EMPTY)
            for s in self.by_step.values():
                for k in t:
                    t[k] += s.get(k, 0)
            return t


# кто в агенте отправляет запрос на каждом шаге (для журнала)
STEP_AGENT = {
    "segment": "Аналитик-нарезчик",
    "single": "Рецензент требований",
    "set": "Проверка набора",
    "critic": "Модератор ревью (критик)",
    "questions": "Аналитик по работе с заказчиком",
}


class Transcript:
    """Журнал всех запросов к модели. Каждая запись это маленький чат: system, user, ответ, переспросы."""

    def __init__(self):
        self.lock = threading.Lock()
        self.items: list[dict] = []

    def open(self, step: str, label: str, model: str, messages: list[dict], max_tokens: int, params: dict,
             agent: str = "") -> dict:
        rec = {
            "n": 0, "step": step, "label": label, "agent": agent or STEP_AGENT.get(step, step), "model": model,
            "t": time.strftime("%H:%M:%S"), "started": time.time(), "ms": None, "status": "running",
            "cached": False, "messages": [dict(m) for m in messages], "events": [],
            "prompt_tokens": 0, "completion_tokens": 0, "max_tokens": max_tokens, "params": params,
            "error": None,
        }
        with self.lock:
            rec["n"] = len(self.items) + 1
            self.items.append(rec)
        return rec

    def push(self, rec: dict, role: str, content: str):
        with self.lock:
            rec["messages"].append({"role": role, "content": content})

    def event(self, rec: dict | None, text: str):
        if rec is None:
            return
        with self.lock:
            # at: после какого сообщения случилось событие (чтобы показать его в чате на своём месте)
            rec["events"].append({"t": time.strftime("%H:%M:%S"), "text": text, "at": len(rec["messages"])})

    def close(self, rec: dict, status: str, pt: int = 0, ct: int = 0, error: str | None = None,
              cached: bool = False):
        with self.lock:
            rec["status"] = status
            rec["cached"] = cached
            rec["prompt_tokens"] += pt
            rec["completion_tokens"] += ct
            rec["error"] = error
            rec["ms"] = int((time.time() - rec["started"]) * 1000)

    @staticmethod
    def _brief(rec: dict) -> dict:
        answer = next((m["content"] for m in reversed(rec["messages"]) if m["role"] == "assistant"), "")
        return {k: rec[k] for k in ("n", "step", "label", "agent", "model", "t", "ms", "status", "cached",
                                    "prompt_tokens", "completion_tokens", "error")} | {
            "turns": len(rec["messages"]), "events": len(rec["events"]),
            "preview": answer[:140].replace("\n", " "),
            "ms": rec["ms"] if rec["ms"] is not None else int((time.time() - rec["started"]) * 1000)}

    def list(self) -> list[dict]:
        with self.lock:
            return [self._brief(r) for r in self.items]

    def get(self, n: int) -> dict | None:
        with self.lock:
            if 1 <= n <= len(self.items):
                r = self.items[n - 1]
                return json.loads(json.dumps(r, ensure_ascii=False))
        return None

    def dump(self) -> list[dict]:
        with self.lock:
            return json.loads(json.dumps(self.items, ensure_ascii=False))


class LLMClient:
    """Настоящая модель через OpenAI-совместимый API."""

    is_demo = False

    def __init__(self, settings: Settings, stats: Stats | None = None):
        from openai import OpenAI  # импорт здесь, чтобы демо-режим работал без сети

        if not settings.api_key:
            raise LLMFatal("Нет ключа LLM_API_KEY. Впишите его в файл .env (см. README).")
        self.s = settings
        self.stats = stats or Stats()
        self.json_mode = settings.json_mode
        # параметр reasoning понимает OpenRouter; другим провайдерам его не шлём
        r = settings.reasoning
        self.reasoning = r if (r and r != "off" and "openrouter" in settings.base_url.lower()) else None
        self._cool_lock = threading.Lock()
        self._cool_until = 0.0  # общая пауза после 429: до этого момента новые запросы не уходят
        self.client = OpenAI(
            base_url=settings.base_url,
            api_key=settings.api_key,
            timeout=settings.timeout,
            max_retries=0,
            default_headers={"HTTP-Referer": "https://github.com/", "X-Title": "ReqCheck Agent"},
        )
        self.seed = settings.seed
        self.cache_dir: Path = settings.cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def model_name(self) -> str:
        return self.s.model

    # --- кэш ---
    def _key(self, messages: list[dict], max_tokens: int) -> str:
        blob = json.dumps({"m": self.s.model, "t": self.s.temperature, "mx": max_tokens, "r": self.reasoning,
                           "msg": messages},
                          ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def _cache_get(self, key: str) -> str | None:
        p = self.cache_dir / f"{key}.json"
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))["raw"]
            except Exception:
                return None
        return None

    def _cache_put(self, key: str, raw: str):
        p = self.cache_dir / f"{key}.json"
        p.write_text(json.dumps({"model": self.s.model, "raw": raw}, ensure_ascii=False), encoding="utf-8")

    @property
    def params(self) -> dict:
        return {"temperature": self.s.temperature, "seed": self.seed, "reasoning": self.reasoning or "off",
                "json_mode": self.json_mode}

    # --- лимиты провайдера ---
    def _wait_cooldown(self) -> None:
        while True:
            with self._cool_lock:
                left = self._cool_until - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, 5))

    def _cool_down(self, seconds: float) -> None:
        with self._cool_lock:
            self._cool_until = max(self._cool_until, time.monotonic() + seconds)

    @staticmethod
    def _err_text(e) -> str:
        """Текст ошибки вместе с телом ответа. Gemini присылает тело списком, и SDK кладёт в str(e)
        только «Error code: 400»: без тела агент не узнает, что именно не понравилось провайдеру."""
        body = ""
        try:
            body = e.response.text or ""
        except Exception:
            pass
        return f"{e} {body}".lower()

    @classmethod
    def _retry_after(cls, e) -> float | None:
        try:
            v = e.response.headers.get("retry-after")
            if v:
                return float(v)
        except Exception:
            pass
        # Gemini пишет паузу в теле: "retryDelay": "30s"
        m = re.search(r'"retrydelay":\s*"(\d+(?:\.\d+)?)s"', cls._err_text(e))
        return float(m.group(1)) if m else None

    # --- вызов ---
    def _call(self, messages: list[dict], max_tokens: int, rec: dict | None = None) -> tuple[str, int, int]:
        """Один ответ модели. Обрезанный ответ (finish_reason=length) повторяем с вдвое большим лимитом:
        у «думающих» моделей рассуждения съедают лимит, и на сам ответ места не остаётся."""
        from openai import APIStatusError, APIConnectionError, APITimeoutError, BadRequestError

        tr = self.stats.transcript
        limit = max_tokens
        pt_total = ct_total = 0
        last_err: Exception | None = None
        attempt = 0
        rate_limited = 0
        while attempt < 4:
            attempt += 1
            self._wait_cooldown()
            kwargs = dict(model=self.s.model, messages=messages, temperature=self.s.temperature, max_tokens=limit)
            if self.seed is not None:
                kwargs["seed"] = self.seed
            if self.json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            if self.reasoning:
                kwargs["extra_body"] = {"reasoning": {"effort": self.reasoning, "exclude": True}}
            try:
                resp = self.client.chat.completions.create(**kwargs)
                if not resp.choices:
                    raise LLMError("модель вернула пустой список ответов")
                choice = resp.choices[0]
                content = choice.message.content or ""
                usage = getattr(resp, "usage", None)
                pt_total += getattr(usage, "prompt_tokens", 0) or 0
                ct_total += getattr(usage, "completion_tokens", 0) or 0
                finish = getattr(choice, "finish_reason", None)
                if finish == "length":
                    # ответ обрезан: если JSON всё же целый, берём его, иначе удваиваем лимит
                    try:
                        parse_json(content)
                        return content, pt_total, ct_total
                    except Exception:
                        last_err = LLMError(f"ответ обрезан на лимите {limit} токенов")
                        tr.event(rec, f"ответ обрезан на лимите {limit} токенов, повторяю с лимитом "
                                      f"{min(limit * 2, 32000)}")
                        limit = min(limit * 2, 32000)
                        continue
                if not content.strip():
                    last_err = LLMError("модель вернула пустой текст")
                    tr.event(rec, "модель вернула пустой текст, повторяю")
                    limit = min(int(limit * 1.5), 32000)
                    time.sleep(1.5)
                    continue
                return content, pt_total, ct_total
            except BadRequestError as e:
                # смотрим на то, что ушло именно в этом запросе: параллельный поток мог уже снять флаг
                msg = self._err_text(e)
                if "extra_body" in kwargs and "reasoning" in msg:
                    self.reasoning = None  # модель не принимает настройку рассуждений
                    tr.event(rec, "провайдер не принял параметр reasoning, отключаю")
                    continue
                if "seed" in kwargs and "seed" in msg:
                    self.seed = None
                    tr.event(rec, "провайдер не принял параметр seed, отключаю")
                    continue
                # не просто «json»: Gemini начинает любую ошибку параметра с «Invalid JSON payload received»
                if "response_format" in kwargs and any(k in msg for k in ("response_format", "json_object",
                                                                          "json mode", "json_mode")):
                    self.json_mode = False  # провайдер не понимает JSON-режим: просим JSON только словами
                    tr.event(rec, "провайдер не понимает JSON-режим, прошу JSON словами")
                    continue
                detail = re.sub(r"\s+", " ", getattr(getattr(e, "response", None), "text", "") or "")[:300]
                raise LLMError(f"Запрос отклонён провайдером: {e}" + (f" ({detail})" if detail else "")) from e
            except APIStatusError as e:
                last_err = e
                if e.status_code in (401, 403):
                    raise LLMFatal(f"Ключ не подошёл ({e.status_code}). Проверьте LLM_API_KEY и LLM_BASE_URL.") from e
                if e.status_code == 404:
                    raise LLMFatal(f"Модель «{self.s.model}» не найдена у провайдера. Проверьте LLM_MODEL.") from e
                if e.status_code == 402:
                    raise LLMFatal("У провайдера закончился баланс (402).") from e
                if e.status_code == 429:
                    msg = self._err_text(e)
                    if any(k in msg for k in ("per day", "perday", "per-day", "daily")):
                        raise LLMFatal("Исчерпан дневной лимит запросов у провайдера (429). Возьмите другой "
                                       "ключ или модель, либо повторите завтра: готовые ответы в кэше не "
                                       "пропадут.") from e
                    rate_limited += 1
                    if rate_limited <= 8:
                        attempt -= 1  # ожидание лимита не тратит обычные попытки
                    wait = self._retry_after(e) or min(60.0, 5.0 * 2 ** (rate_limited - 1))
                    wait = min(wait, 90.0) + random.uniform(0, 2)
                    self._cool_down(wait)
                    tr.event(rec, f"лимит запросов (429), жду {wait:.0f} с и повторяю")
                    continue
                tr.event(rec, f"ошибка провайдера {e.status_code}, жду и повторяю")
                time.sleep(2)
            except (APIConnectionError, APITimeoutError, LLMError) as e:
                last_err = e
                tr.event(rec, f"сбой связи: {type(e).__name__}, повторяю")
                time.sleep(2)
        err = LLMError(f"Модель не ответила после нескольких попыток: {last_err}")
        err.tokens = (pt_total, ct_total)
        raise err

    def ask_json(self, step: str, system: str, user: str, schema: Type[T], max_tokens: int = 4000,
                 label: str = "", agent: str = "") -> T:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        key = self._key(messages, max_tokens)
        tr = self.stats.transcript
        rec = tr.open(step, label, self.s.model, messages, max_tokens, self.params, agent)
        raw = self._cache_get(key)
        cached = raw is not None
        if cached:
            tr.event(rec, "ответ взят из кэша на диске (такой же запрос уже был)")
        retries = 0
        pt = ct = 0
        last_error = ""
        convo = list(messages)
        for attempt in range(3):
            if raw is None:
                try:
                    raw, p, c = self._call(convo, max_tokens, rec)
                except LLMFatal as e:
                    tr.close(rec, "error", pt, ct, str(e))
                    raise
                except LLMError as e:
                    p, c = getattr(e, "tokens", (0, 0))
                    self.stats.fail(step, pt + p, ct + c, retries)
                    tr.close(rec, "error", p, c, str(e))
                    raise
                pt += p
                ct += c
            tr.push(rec, "assistant", raw)
            try:
                data = parse_json(raw)
                if isinstance(data, list):
                    # модель вернула голый список: заворачиваем в первое поле схемы
                    first = next(iter(schema.model_fields))
                    data = {first: data}
                obj = schema.model_validate(data)
                if not cached or attempt > 0:
                    self._cache_put(key, raw)
                self.stats.add(step, cached and attempt == 0, pt, ct, retries)
                self.stats.example(step, system, user, raw)
                tr.close(rec, "cached" if cached and attempt == 0 else "ok", pt, ct, cached=cached and attempt == 0)
                return obj
            except (ValueError, ValidationError, json.JSONDecodeError) as e:
                last_error = str(e)[:800]
                retries += 1
                cached = False
                fix_msg = ("Ответ не прошёл проверку схемы: " + last_error +
                           "\nВерни только один корректный JSON-объект строго по описанной схеме, без пояснений.")
                tr.push(rec, "user", fix_msg)
                tr.event(rec, "ответ не прошёл проверку схемы, переспрашиваю")
                convo = convo + [{"role": "assistant", "content": raw[:6000]}, {"role": "user", "content": fix_msg}]
                raw = None
        self.stats.fail(step, pt, ct, retries)
        tr.close(rec, "invalid", pt, ct, f"модель трижды вернула невалидный JSON: {last_error}")
        raise LLMError(f"[{step}] модель трижды вернула невалидный JSON: {last_error}")
