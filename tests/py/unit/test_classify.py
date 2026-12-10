from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cwcrew.classify import (
    AGY_LIMIT_RE,
    API_LIMIT_RE,
    CLAUDE_LIMIT_RE,
    CODEX_CONTEXT_RE,
    CODEX_LIMIT_RE,
    NOMODEL_RE,
    Classification,
    UnknownProviderError,
    classify,
)
from cwcrew.failure import Failure

if TYPE_CHECKING:
    import re
    from collections.abc import Mapping


def err(**kw: object) -> dict[str, object]:
    return {"type": "result", "is_error": True, **kw}


def run(
    provider: str,
    rc: int = 1,
    result: Mapping[str, object] | None = None,
    stderr: str = "",
    stdout: str = "",
) -> Failure:
    return classify(provider, rc, result, stderr, stdout).failure


def test_unknown_provider_raises() -> None:
    with pytest.raises(UnknownProviderError, match="bogus"):
        _ = classify("bogus", 0, None, "", "")


def test_classification_is_frozen_and_has_reason() -> None:
    c = classify("claude", 0, {"is_error": False}, "", "")
    assert c == Classification(Failure.NONE, c.reason)
    assert c.reason
    with pytest.raises(AttributeError):
        c.reason = "x"  # type: ignore[misc]


@pytest.mark.parametrize("provider", ["claude", "api"])
@pytest.mark.parametrize(
    ("result", "want"),
    [
        ({"is_error": False, "result": "usage limit"}, Failure.NONE),
        (err(subtype="error_max_turns"), Failure.TURNS),
        (err(subtype="error_max_budget_usd"), Failure.TURNS),
        (err(result="There's an issue with the selected model (x)."), Failure.MODEL),
        (err(error={"type": "not_found_error"}), Failure.MODEL),
        (err(api_error_status=401), Failure.AUTH),
        (err(error={"status": 403}), Failure.AUTH),
        (err(error={"type": "authentication_error"}), Failure.AUTH),
        (err(stop_reason="refusal"), Failure.REFUSAL),
        (err(subtype="refusal"), Failure.REFUSAL),
        (err(api_error_status=429), Failure.LIMIT),
        (err(api_error_type="rate_limit_error"), Failure.LIMIT),
        (err(error={"type": "billing_error"}), Failure.LIMIT),
        (err(result="Invalid API key"), Failure.AUTH),
        (err(api_error_status=401, result="Invalid authentication credentials; rate limit docs"), Failure.AUTH),
        (err(result="I can't help with that"), Failure.REFUSAL),
        (err(result="this violates our usage policy"), Failure.REFUSAL),
        (err(result="boom"), Failure.UNKNOWN),
        (err(), Failure.UNKNOWN),
        (err(result=None), Failure.UNKNOWN),
    ],
)
def test_claude_api_structured(provider: str, result: dict[str, object], want: Failure) -> None:
    assert run(provider, 1, result) is want


def test_claude_and_api_differ_on_limit_text() -> None:
    assert run("claude", 1, err(result="Claude usage limit reached")) is Failure.LIMIT
    assert run("api", 1, err(result="Claude usage limit reached")) is Failure.UNKNOWN
    assert run("api", 1, err(result="Credit balance is too low: usage limit reached")) is Failure.LIMIT
    assert run("claude", 1, err(result="Credit balance is too low")) is Failure.UNKNOWN
    assert run("api", 1, err(result="billing problem")) is Failure.LIMIT


def test_claude_model_beats_limit_text() -> None:
    assert run("claude", 1, err(result="model gpt-x not found, rate limit")) is Failure.MODEL


@pytest.mark.parametrize("provider", ["claude", "api"])
@pytest.mark.parametrize(
    ("stderr", "rc", "want"),
    [
        ("model foo does not exist", 1, Failure.MODEL),
        ("401 Unauthorized", 1, Failure.AUTH),
        ("something", 1, Failure.UNKNOWN),
        ("something", 0, Failure.NONE),
        ("", 0, Failure.NONE),
    ],
)
def test_claude_api_without_result_uses_stderr(provider: str, stderr: str, rc: int, want: Failure) -> None:
    assert run(provider, rc, None, stderr) is want


def test_billing_stderr_is_limit_for_api_only() -> None:
    assert run("api", 1, None, "billing: Credit balance is too low") is Failure.LIMIT
    assert run("claude", 1, None, "billing: Credit balance is too low") is Failure.UNKNOWN


def test_claude_stderr_limit() -> None:
    assert run("claude", 1, None, "Claude usage limit reached") is Failure.LIMIT


@pytest.mark.parametrize(
    ("result", "want"),
    [
        ({"is_error": True, "subtype": "usage_limit"}, Failure.LIMIT),
        ({"is_error": True, "subtype": "context_limit"}, Failure.LIMIT),
        ({"is_error": True, "subtype": "model_unavailable"}, Failure.MODEL),
        ({"is_error": True, "subtype": "failed"}, Failure.UNKNOWN),
        ({"is_error": True, "subtype": "empty_response"}, Failure.UNKNOWN),
        ({"is_error": False, "subtype": "success"}, Failure.NONE),
    ],
)
def test_codex_subtypes(result: dict[str, object], want: Failure) -> None:
    assert run("codex", 1, result) is want


def codex_jsonl(*events: dict[str, object]) -> str:
    return "\n".join(json.dumps(e) for e in events)


def test_codex_without_result_reads_stdout_jsonl() -> None:
    limit = codex_jsonl({"type": "turn.failed", "error": {"message": "You have hit your usage limit"}})
    assert run("codex", 1, None, "", limit) is Failure.LIMIT
    nomodel = codex_jsonl(
        {"type": "error", "message": "The 'gpt-6.10-sol' model is not supported when using Codex"},
        {"type": "turn.failed", "error": {"message": "The 'gpt-6.10-sol' model is not supported when using Codex"}},
    )
    assert run("codex", 1, None, "", nomodel) is Failure.MODEL
    ctx = codex_jsonl({"type": "turn.failed", "error": {"message": "context window exceeded"}})
    assert run("codex", 1, None, "", ctx) is Failure.LIMIT
    other = codex_jsonl({"type": "turn.failed", "error": {"message": "boom"}}) + "\nnot json"
    assert run("codex", 1, None, "", other) is Failure.UNKNOWN
    done = codex_jsonl({"type": "turn.completed"})
    assert run("codex", 0, None, "", done) is Failure.NONE
    assert run("codex", 1, None, "", "") is Failure.UNKNOWN
    assert run("codex", 0, None, "", "") is Failure.NONE


def agy_json(status: str = "SUCCESS", **kw: object) -> dict[str, object]:
    return {"type": "result", "is_error": status != "SUCCESS", "subtype": status.lower(), **kw}


@pytest.mark.parametrize(
    ("result", "stderr", "rc", "want"),
    [
        (agy_json(subtype="usage_limit"), "", 1, Failure.LIMIT),
        (agy_json(subtype="model_unavailable"), "", 1, Failure.MODEL),
        (None, "RESOURCE_EXHAUSTED: quota", 1, Failure.LIMIT),
        (None, "Error: model gemini-4-hydrogen-low not found", 1, Failure.MODEL),
        (agy_json("FAILED"), "RESOURCE_EXHAUSTED: quota", 1, Failure.LIMIT),
        (agy_json("FAILED"), "Error: model x not found", 1, Failure.MODEL),
        (agy_json("FAILED"), "", 1, Failure.UNKNOWN),
        (None, "", 1, Failure.UNKNOWN),
        # agy success is never dry, whatever stderr says
        (agy_json(result="ok"), "note: quota resets daily", 0, Failure.NONE),
        (None, "quota", 0, Failure.NONE),
        (agy_json(subtype="empty_response", is_error=True), "quota", 0, Failure.LIMIT),
        (agy_json(subtype="empty_response", is_error=True), "", 0, Failure.UNKNOWN),
    ],
)
def test_agy(result: dict[str, object] | None, stderr: str, rc: int, want: Failure) -> None:
    assert run("agy", rc, result, stderr) is want


def test_agy_limit_in_result_text_without_stderr() -> None:
    r = agy_json("FAILED", result="RESOURCE_EXHAUSTED")
    assert run("agy", 1, r) is Failure.LIMIT


@pytest.mark.parametrize(
    ("pattern", "yes", "no"),
    [
        (
            NOMODEL_RE,
            ["model x not found", "issue with the selected model", "model_not_found", "access to the model"],
            ["no models", "a model"],
        ),
        (CLAUDE_LIMIT_RE, ["Usage limit", "limit reached", "Rate limit"], ["credit balance"]),
        (API_LIMIT_RE, ["Credit balance is too low", "billing"], ["rate limit"]),
        (CODEX_LIMIT_RE, ["usage limit", "rate limit", "quota"], ["billing"]),
        (CODEX_CONTEXT_RE, ["context window", "context length", "too long", "too large"], ["context"]),
        (AGY_LIMIT_RE, ["RESOURCE_EXHAUSTED", "quota", "Rate limit"], ["billing"]),
    ],
)
def test_patterns(pattern: re.Pattern[str], yes: list[str], no: list[str]) -> None:
    assert all(pattern.search(s) for s in yes)
    assert not any(pattern.search(s) for s in no)


text = st.text(max_size=80)
providers = st.sampled_from(["claude", "api", "codex", "agy"])


@given(providers, text, text, text)
def test_success_never_limit_or_model(provider: str, stderr: str, stdout: str, body: str) -> None:
    ok: dict[str, object] = {"type": "result", "is_error": False, "subtype": "success", "result": body}
    assert run(provider, 0, ok, stderr, stdout) is Failure.NONE


@given(
    providers,
    st.integers(0, 255),
    st.one_of(st.none(), st.dictionaries(st.text(max_size=8), st.none() | st.integers() | text, max_size=4)),
    text,
    text,
)
def test_total(provider: str, rc: int, result: Mapping[str, object] | None, stderr: str, stdout: str) -> None:
    c = classify(provider, rc, result, stderr, stdout)
    assert isinstance(c.failure, Failure)
    assert c.reason
