from __future__ import annotations

from functools import lru_cache

from .config import PKG


@lru_cache(maxsize=None)
def prompt(name: str) -> str:
    return (PKG / "prompts" / f"{name}.md").read_text(encoding="utf-8")
