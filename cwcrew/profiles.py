"""Trusted, key-backed Codex profiles. No credential values in routing data."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import cast
from urllib.parse import urlsplit

from cwcrew import platform

REQUIRED = frozenset({"tools", "stream", "sandbox"})
CAPS = REQUIRED | {"usage", "resume", "schema", "web"}
KEY_VAR = "CW_RESPONSES_KEY"
Price = tuple[int, int, int]


@dataclass(frozen=True)
class Profile:
    name: str
    protocol: str
    base_url: str
    key_ref: str
    models: dict[str, str]
    capabilities: tuple[str, ...]
    prices: dict[str, Price]
    allow_fallback: bool
    chat_bridge: bool = False
    max_output_tokens: int | None = None

    @property
    def value(self) -> str:
        return self.name

    def secret(self) -> str:
        kind, ref = self.key_ref.split(":", 1)
        return os.environ.get(ref, "") if kind == "env" else platform.keychain_secret(ref)

    def flags(self) -> list[str]:
        settings = {
            "model_provider": "cwprofile",
            "model_providers.cwprofile.name": self.name,
            "model_providers.cwprofile.base_url": self.base_url,
            "model_providers.cwprofile.wire_api": self.protocol,
            "model_providers.cwprofile.env_key": KEY_VAR,
            "model_providers.cwprofile.request_max_retries": 0,
            "model_providers.cwprofile.stream_max_retries": 0,
            "shell_environment_policy.exclude": [KEY_VAR],
        }
        return [arg for k, v in settings.items() for arg in ("-c", f"{k}={json.dumps(v)}")]


def object_fields(raw: object) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise TypeError
    return cast("dict[str, object]", raw)


def _string(raw: object) -> str:
    if not isinstance(raw, str) or not raw.isprintable() or not raw:
        raise ValueError
    return raw


def _endpoint(raw: object) -> str:
    url = _string(raw).rstrip("/")
    parts = urlsplit(url)
    local = parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1")
    if not (local or parts.scheme == "https") or not parts.hostname or parts.username is not None:
        raise ValueError
    if parts.query or parts.fragment or "\\" in url or " " in url:
        raise ValueError
    return url


def _price(raw: object) -> Price:
    if not isinstance(raw, list) or len(cast("list[object]", raw)) != 3:  # noqa: PLR2004
        raise ValueError
    if any(type(x) is not int or x < 0 for x in cast("list[object]", raw)):
        raise ValueError
    return cast("Price", tuple(cast("list[int]", raw)))


def parse(raw: object, reserved: tuple[str, ...]) -> dict[str, Profile]:
    result: dict[str, Profile] = {}
    for name, value in object_fields(raw).items():
        if not re.fullmatch("[a-z][a-z0-9_-]{0,47}", name) or name in reserved:
            raise ValueError
        result[name] = _profile(name, object_fields(value))
    return result


def _profile(name: str, data: dict[str, object]) -> Profile:
    if data.keys() - {
        "driver",
        "protocol",
        "base_url",
        "key_ref",
        "models",
        "capabilities",
        "prices",
        "allow_fallback",
        "chat_bridge",
        "max_output_tokens",
    }:
        raise ValueError
    protocol = _string(data.get("protocol"))
    if data.get("driver") != "codex" or protocol not in ("responses", "chat_completions"):
        raise ValueError
    bridge = data.get("chat_bridge", False)
    if not isinstance(bridge, bool) or (bridge and protocol != "chat_completions"):
        raise ValueError
    cap = data.get("max_output_tokens")
    if "max_output_tokens" in data and (not bridge or type(cap) is not int or cap < 1):
        raise ValueError
    ref = _string(data.get("key_ref"))
    if not re.fullmatch(r"env:[A-Z_][A-Z0-9_]*|keychain:[A-Za-z0-9_.-]+", ref):
        raise ValueError
    models = {k: _string(v) for k, v in object_fields(data.get("models")).items()}
    if (
        not models
        or models.keys() - {"1", "2", "3"}
        or any(not re.fullmatch(r"[\w][\w./:-]*", m) for m in models.values())
    ):
        raise ValueError
    caps = data.get("capabilities")
    fallback = data.get("allow_fallback", False)
    if not isinstance(caps, list) or not isinstance(fallback, bool):
        raise TypeError
    features = tuple(_string(c) for c in cast("list[object]", caps))
    if set(features) - CAPS:
        raise ValueError
    prices = {k: _price(v) for k, v in object_fields(data.get("prices", {})).items()}
    return Profile(
        name,
        protocol,
        _endpoint(data.get("base_url")),
        ref,
        models,
        features,
        prices,
        fallback,
        bridge,
        cast("int | None", cap),
    )
