"""Failure class of a finished worker run (mirrors bin/cw `cw_class` and the per-provider dry rules).

Pure: no I/O. Structured fields come first, text only as a last resort; a run that
reports success is never a failure, so a successful run mentioning quota does not hop.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from cwcrew.failure import Failure

NOMODEL_RE: Final = re.compile(
    r"model\b.{0,80}\b(not (supported|available|found)|does not exist|unavailable)"
    r"|access to (the |this )?model|model_not_found|not_found_error|issue with the selected model",
    re.IGNORECASE,
)
CLAUDE_LIMIT_RE: Final = re.compile(r"usage limit|limit reached|rate limit", re.IGNORECASE)
API_LIMIT_RE: Final = re.compile(r"credit balance|billing", re.IGNORECASE)
CODEX_LIMIT_RE: Final = re.compile(r"usage limit|rate limit|quota|429 Too Many Requests", re.IGNORECASE)
CODEX_CONTEXT_RE: Final = re.compile(r"context (window|length)|too long|too large", re.IGNORECASE)
AGY_LIMIT_RE: Final = re.compile(r"RESOURCE_EXHAUSTED|quota|rate limit", re.IGNORECASE)

_MAX_TURNS_RE: Final = re.compile(r"^error_max_(turns|budget)")
_NOT_FOUND_RE: Final = re.compile(r"not_found", re.IGNORECASE)
_AUTH_STATUS_RE: Final = re.compile(r"^(401|403)$")
_AUTH_TYPE_RE: Final = re.compile(r"authentication|permission", re.IGNORECASE)
_REFUSAL_TYPE_RE: Final = re.compile(r"refusal", re.IGNORECASE)
_LIMIT_TYPE_RE: Final = re.compile(r"rate_limit|billing|quota", re.IGNORECASE)
_AUTH_TEXT_RE: Final = re.compile(
    r"invalid api key|authentication|unauthorized|forbidden|not logged in|please run /login|\b40[13]\b",
    re.IGNORECASE,
)
_REFUSAL_TEXT_RE: Final = re.compile(
    r"^(i )?(can.?t|cannot|won.?t) (help|assist|comply)|violates? (our|the) (usage )?polic|usage policy",
    re.IGNORECASE | re.MULTILINE,
)
_AUTH_STDERR_RE: Final = re.compile(
    r"invalid api key|authentication|unauthorized|forbidden|not logged in|\b40[13]\b", re.IGNORECASE
)

_PROVIDERS: Final = ("claude", "api", "codex", "agy")


class UnknownProviderError(ValueError):
    """The provider name is not one of claude, api, codex, agy."""


@dataclass(frozen=True, slots=True)
class Classification:
    """A failure class and a short human reason (for logs and meta lines)."""

    failure: Failure
    reason: str


def _s(value: object) -> str:
    """jq-style `// ""` then tostring: null and false read as absent."""
    if value is None or value is False:
        return ""
    return str(value)


def _get(obj: Mapping[str, object], key: str) -> object:
    return obj.get(key)


def _as_map(m: Mapping[object, object]) -> dict[str, object]:
    return {str(k): v for k, v in m.items()}


def _sub(obj: Mapping[str, object], key: str) -> Mapping[str, object]:
    inner = obj.get(key)
    return _as_map(inner) if isinstance(inner, Mapping) else {}  # pyright: ignore[reportUnknownArgumentType]


def _claude_shaped(res: Mapping[str, object], limit_re: re.Pattern[str]) -> Classification:  # noqa: PLR0911
    """cw_class on a result object: first matching rule wins."""
    if _get(res, "is_error") is not True:
        return Classification(Failure.NONE, "result is not an error")
    subtype = _s(_get(res, "subtype"))
    error = _sub(res, "error")
    text = _s(_get(res, "result"))
    status = _s(_get(res, "api_error_status") or _get(error, "status"))
    etype = _s(_get(error, "type") or _get(res, "api_error_type"))
    if _MAX_TURNS_RE.search(subtype):
        return Classification(Failure.TURNS, f"subtype {subtype}")
    if _NOT_FOUND_RE.search(etype) or NOMODEL_RE.search(text):
        return Classification(Failure.MODEL, "model not found or unavailable")
    if _AUTH_STATUS_RE.search(status) or _AUTH_TYPE_RE.search(etype):
        return Classification(Failure.AUTH, f"auth error {status or etype}")
    if _get(res, "stop_reason") == "refusal" or subtype == "refusal" or _REFUSAL_TYPE_RE.search(etype):
        return Classification(Failure.REFUSAL, "model refused")
    if status == "429" or _LIMIT_TYPE_RE.search(etype):
        return Classification(Failure.LIMIT, f"limit error {status or etype}")
    if limit_re.search(text):
        return Classification(Failure.LIMIT, "limit text in result")
    if _AUTH_TEXT_RE.search(text):
        return Classification(Failure.AUTH, "auth text in result")
    if _REFUSAL_TEXT_RE.search(text):
        return Classification(Failure.REFUSAL, "refusal text in result")
    return Classification(Failure.UNKNOWN, "unrecognised error result")


def _stderr_only(rc: int, stderr: str, limit_re: re.Pattern[str]) -> Classification:
    """No result line: stderr is all there is."""
    if limit_re.search(stderr):
        return Classification(Failure.LIMIT, "limit text on stderr")
    if NOMODEL_RE.search(stderr):
        return Classification(Failure.MODEL, "model error on stderr")
    if _AUTH_STDERR_RE.search(stderr):
        return Classification(Failure.AUTH, "auth text on stderr")
    if rc != 0:
        return Classification(Failure.UNKNOWN, f"rc={rc} without a result")
    return Classification(Failure.NONE, "rc=0 without a result")


def _codex_error(stdout: str) -> tuple[bool, str]:
    """(saw turn.completed, last turn.failed/error message) from Codex JSONL; non-JSON lines are skipped."""
    done = False
    msg = ""
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        event = _as_map(ev)  # pyright: ignore[reportUnknownArgumentType]
        kind = event.get("type")
        if kind == "turn.completed":
            done = True
        elif kind in ("turn.failed", "error"):
            msg = _s(_sub(event, "error").get("message") or event.get("message"))
    return done, msg


def _codex_text(msg: str) -> Classification:
    if CODEX_LIMIT_RE.search(msg):
        return Classification(Failure.LIMIT, "usage limit in codex error")
    if CODEX_CONTEXT_RE.search(msg):
        return Classification(Failure.LIMIT, "context limit in codex error")
    if NOMODEL_RE.search(msg):
        return Classification(Failure.MODEL, "model unavailable in codex error")
    return Classification(Failure.UNKNOWN, "codex failed")


def _codex(rc: int, res: Mapping[str, object] | None, stdout: str) -> Classification:  # noqa: PLR0911
    if res is None:
        done, msg = _codex_error(stdout)
        if done and rc == 0:
            return Classification(Failure.NONE, "turn completed")
        if msg:
            return _codex_text(msg)
        if rc == 0:
            return Classification(Failure.NONE, "rc=0 without a result")
        return Classification(Failure.UNKNOWN, f"rc={rc} without a result")
    subtype = _s(_get(res, "subtype"))
    if subtype == "usage_limit":
        return Classification(Failure.LIMIT, "subtype usage_limit")
    if subtype == "context_limit":
        return Classification(Failure.LIMIT, "subtype context_limit")
    if subtype == "model_unavailable":
        return Classification(Failure.MODEL, "subtype model_unavailable")
    if _get(res, "is_error") is not True:
        return Classification(Failure.NONE, "result is not an error")
    return Classification(Failure.UNKNOWN, f"codex subtype {subtype or 'none'}")


def _agy(rc: int, res: Mapping[str, object] | None, stderr: str) -> Classification:  # noqa: PLR0911
    subtype = _s(_get(res, "subtype")) if res is not None else ""
    if subtype == "usage_limit":
        return Classification(Failure.LIMIT, "subtype usage_limit")
    if subtype == "model_unavailable":
        return Classification(Failure.MODEL, "subtype model_unavailable")
    # A successful run is never dry, whatever stderr mentions.
    if rc == 0 and (res is None or _get(res, "is_error") is not True):
        return Classification(Failure.NONE, "agy run succeeded")
    if AGY_LIMIT_RE.search(stderr):
        return Classification(Failure.LIMIT, "limit text on stderr")
    if NOMODEL_RE.search(stderr):
        return Classification(Failure.MODEL, "model error on stderr")
    if res is not None:
        text = _s(_get(res, "result"))
        if AGY_LIMIT_RE.search(text):
            return Classification(Failure.LIMIT, "limit text in result")
        if NOMODEL_RE.search(text):
            return Classification(Failure.MODEL, "model error in result")
    return Classification(Failure.UNKNOWN, f"agy failed rc={rc}")


def classify(
    provider: str,
    rc: int,
    result_json: Mapping[str, object] | None,
    stderr_tail: str,
    stdout_tail: str,
) -> Classification:
    """Classify a finished run of `provider`; raises UnknownProviderError for other names."""
    if provider not in _PROVIDERS:
        msg = f"unknown provider {provider!r}; expected one of {', '.join(_PROVIDERS)}"
        raise UnknownProviderError(msg)
    if provider == "codex":
        return _codex(rc, result_json, stdout_tail)
    if provider == "agy":
        return _agy(rc, result_json, stderr_tail)
    limit_re = API_LIMIT_RE if provider == "api" else CLAUDE_LIMIT_RE
    if result_json is None:
        return _stderr_only(rc, stderr_tail, limit_re)
    return _claude_shaped(result_json, limit_re)
