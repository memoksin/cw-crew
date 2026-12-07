"""The api provider: Claude on an Anthropic API key (CW_API_KEY or the macOS Keychain), paused once credit runs out."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cwcrew import platform
from cwcrew.routing import ApiReading

if TYPE_CHECKING:
    from pathlib import Path

    from cwcrew.config import Config

SPENT = ".api-spent"


def key(cfg: Config) -> str:
    return cfg.api_key or platform.keychain_secret(cfg.api_keychain)


def reading(cfg: Config, logdir: Path, api_key: str, now: float) -> ApiReading:
    """routing compares `now < spent_until`: the credit counts as spent for CW_API_RETRY seconds after the mark."""
    age = platform.age_seconds(logdir / "dirs" / SPENT)
    spent_until = None if age is None else now - age + cfg.api_retry
    return ApiReading(key_present=bool(api_key), spent_until=spent_until)


def mark_spent(logdir: Path) -> None:
    (logdir / "dirs" / SPENT).touch()
