"""The api provider: Claude on an Anthropic API key (CW_API_KEY or the macOS Keychain), paused once credit runs out."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import TYPE_CHECKING

from cwcrew import classify, platform
from cwcrew.routing import ApiReading

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from cwcrew.config import Config

SPENT = ".api-spent"
RETRY_SECONDS = 3600  # a provider marked spent is tried again after this long
PROBE_MODEL = "claude-haiku-5-5"
PROBE_TIMEOUT = 10


def key(cfg: Config) -> str:
    return cfg.api_key or platform.keychain_secret(cfg.api_keychain)


def spent_until(mark: Path, now: float, probe: Callable[[], bool | None] | None) -> float | None:
    """Cooldown any metered provider can share: the mark holds for RETRY_SECONDS; after that one cheap
    probe decides (True = has credit, False = still spent and the mark is renewed, None = unknown) instead
    of a real task failing first."""
    age = platform.age_seconds(mark)
    if age is None:
        return None
    if age < RETRY_SECONDS:
        return now - age + RETRY_SECONDS
    ok = probe() if probe is not None else None
    if ok is False:
        mark.touch()
        return now + RETRY_SECONDS
    if ok:
        mark.unlink(missing_ok=True)
    return None


def probe_credit(api_key: str) -> bool | None:
    """A 1-token request; a credit/billing 400 means spent. Same endpoint the worker's claude uses."""
    base = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
    body = {"model": PROBE_MODEL, "max_tokens": 1, "messages": [{"role": "user", "content": "."}]}
    req = urllib.request.Request(  # noqa: S310 - https by default; a base URL override is the user's own
        f"{base}/v1/messages",
        data=json.dumps(body).encode(),
        headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT):  # noqa: S310
            return True
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        return False if classify.API_LIMIT_RE.search(text) else None
    except (OSError, ValueError):
        return None


def reading(logdir: Path, api_key: str, now: float, *, probe: bool = True) -> ApiReading:
    """routing compares `now < spent_until`. No probe (dry run, no key): an expired mark just lapses."""
    check = (lambda: probe_credit(api_key)) if probe and api_key else None
    return ApiReading(key_present=bool(api_key), spent_until=spent_until(logdir / "dirs" / SPENT, now, check))


def mark_spent(logdir: Path) -> None:
    (logdir / "dirs" / SPENT).touch()
