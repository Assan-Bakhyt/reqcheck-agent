"""Настройки из .env и служебные пути."""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from . import __version__

ROOT = Path(__file__).resolve().parent.parent
PKG = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


DEFAULT_MODEL = "qwen/qwen3.8-flash"

# Готовые модели для выпадающего списка в интерфейсе (цены OpenRouter за 1 млн токенов: вход / выход).
MODEL_PRESETS = [
    {"id": "qwen/qwen3.8-flash", "name": "Qwen3.8 Flash", "note": "быстрая, по умолчанию", "price": "$0.15 / $0.47"},
    {"id": "qwen/qwen3.8-omni-flash", "name": "Qwen3.8 Omni Flash", "note": "та же цена, мультимодальная",
     "price": "$0.15 / $0.47"},
    {"id": "deepseek/deepseek-v4-pro-0813", "name": "DeepSeek V4 Pro", "note": "сильнее, медленнее",
     "price": "$0.11 / $4.44"},
    {"id": "qwen/qwen3.8-max-0902", "name": "Qwen3.8 Max", "note": "самая сильная, дорогая", "price": "$2 / $6"},
    {"id": "deepseek/deepseek-v4.1-flash-1017", "name": "DeepSeek V4.1 Flash", "note": "самая дешёвая",
     "price": "$0.04 / $0.50"},
]


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


@dataclass
class Settings:
    base_url: str
    api_key: str
    model: str
    temperature: float
    max_workers: int
    timeout: int
    json_mode: bool
    reasoning: str
    seed: int | None
    port: int
    cache_dir: Path

    @property
    def has_key(self) -> bool:
        return bool(self.api_key)

    @property
    def provider(self) -> str:
        url = self.base_url.lower()
        if "openrouter" in url:
            return "OpenRouter"
        if "googleapis" in url:
            return "Google AI Studio"
        if "localhost" in url or "127.0.0.1" in url:
            return "локальная модель"
        return url.split("//")[-1].split("/")[0]


def get_settings(model_override: str | None = None) -> Settings:
    load_dotenv(ROOT / ".env", override=True)
    return Settings(
        base_url=_env("LLM_BASE_URL", "https://openrouter.ai/api/v1"),
        api_key=_env("LLM_API_KEY", _env("OPENROUTER_API_KEY")),
        model=(model_override or "").strip() or _env("LLM_MODEL", DEFAULT_MODEL),
        temperature=float(_env("LLM_TEMPERATURE", "0")),
        max_workers=max(1, int(_env("LLM_MAX_WORKERS", "12"))),
        timeout=int(_env("LLM_TIMEOUT", "120")),
        json_mode=_env("LLM_JSON_MODE", "1") not in ("0", "false", "no"),
        reasoning=_env("LLM_REASONING", "low").lower(),
        seed=int(_env("LLM_SEED", "7")) if _env("LLM_SEED", "7").lstrip("-").isdigit() else None,
        port=int(_env("PORT", "8000")),
        cache_dir=ROOT / ".cache" / "llm",
    )


def agent_version() -> str:
    """Версия агента для паспорта прогона: тег/коммит git, если есть."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        if not commit:
            raise RuntimeError
        tag = subprocess.run(
            ["git", "describe", "--tags", "--exact-match"], cwd=ROOT,
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        label = f"v{__version__}, коммит {commit}"
        if tag:
            label = f"{tag}, коммит {commit}"
        if dirty:
            label += " (есть незакоммиченные изменения)"
        return label
    except Exception:
        return f"v{__version__} (без git)"
