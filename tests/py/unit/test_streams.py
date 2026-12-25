from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cwcrew import contract as c
from cwcrew.streams.agy import AgyStream
from cwcrew.streams.claude import ClaudeStream
from cwcrew.streams.codex import CodexStream
from tests.py.harness import SCRUB

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from cwcrew.streams import Summary

# ruff: noqa: PLR2004

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "contract" / "fixtures"
FAKES = ROOT / "tests" / "py" / "fakes"


def fx(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def clock() -> Callable[[], int]:
    counter = itertools.count(1000)
    return lambda: next(counter)


def dumps(obj: object) -> str:
    return json.dumps(obj, separators=(",", ":"))


def feed_all(stream: ClaudeStream | CodexStream | AgyStream, lines: Iterable[str]) -> list[c.Event]:
    out: list[c.Event] = []
    for line in lines:
        out.extend(stream.feed(line))
    return out


def zero_t(events: Iterable[c.Event]) -> list[c.Event]:
    return [replace(e, t=0) for e in events]


def fixture_events(name: str, count: int) -> list[c.Event]:
    return zero_t(c.parse_events(fx(name))[:count])


def run_fake(name: str, tmp_path: Path, **env: str) -> list[str]:
    fake = tmp_path / "fake"
    fake.mkdir(exist_ok=True)
    base = {key: value for key, value in os.environ.items() if not key.startswith(SCRUB)}
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(FAKES / f"{name}.py"), *(["exec"] if name == "codex" else [])],
        input="task",
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={**base, "PYTHONPATH": str(ROOT), "FAKE": str(fake), **env},
    )
    return proc.stdout.splitlines()


def run_of(s: Summary) -> c.RunResult:
    assert s.run is not None
    return s.run


# --- claude ---------------------------------------------------------------------------------------------------------

CLAUDE_LINES = [
    dumps({"type": "system", "subtype": "init", "session_id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"}),
    dumps(
        {
            "type": "assistant",
            "message": {
                "id": "msg_01XXXXXXAb12Cd34",
                "usage": {"input_tokens": 2000, "cache_read_input_tokens": 10000},
                "content": [
                    {"type": "thinking", "thinking": "hm"},
                    {"type": "tool_use", "name": "Read", "input": {"file_path": "/work/repo/src/main.py"}},
                ],
            },
        }
    ),
    dumps({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": False, "content": "x"}]}}),
    dumps(
        {
            "type": "assistant",
            "message": {
                "id": "msg_01XXXXXXEf56Gh78",
                "usage": {"input_tokens": 1000, "cache_read_input_tokens": 12000, "cache_creation_input_tokens": 1000},
                "content": [
                    {"type": "text", "text": "ok"},
                    {
                        "type": "tool_use",
                        "name": "Bash",
                        "input": {"command": "ls /work/repo", "description": "List files"},
                    },
                ],
            },
        }
    ),
    dumps(
        {
            "type": "user",
            "message": {"content": [{"type": "tool_result", "is_error": True, "content": "Permission denied"}]},
        }
    ),
    dumps(
        {
            "type": "assistant",
            "message": {
                "id": "msg_01XXXXXXIj90Kl12",
                "usage": {"input_tokens": 15000},
                "content": [{"type": "tool_use", "name": "Edit", "input": {"path": "/work/repo/src/main.py"}}],
            },
        }
    ),
    dumps({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "boom"}]}}),
    fx("result.claude.json").strip(),
]


def test_claude_golden_events_and_result() -> None:
    s = ClaudeStream(clock())
    events = feed_all(s, CLAUDE_LINES)
    assert zero_t(events) == fixture_events("events.claude.jsonl", 10)
    summary = s.finish()
    assert summary.run == c.parse_result(fx("result.claude.json"))
    assert summary.cost == 0.0421
    assert summary.bad_lines == 0


def test_claude_event_times_come_from_the_clock() -> None:
    s = ClaudeStream(clock())
    events = feed_all(s, CLAUDE_LINES)
    assert [e.t for e in events] == list(range(1000, 1000 + len(events)))


def test_claude_fake_run(tmp_path: Path) -> None:
    s = ClaudeStream(clock())
    events = feed_all(s, run_fake("claude", tmp_path))
    assert [e.kind for e in events] == ["init", "result"]
    summary = s.finish()
    run = run_of(summary)
    assert (run.subtype, run.is_error, run.result, run.session_id, run.num_turns) == (
        "success",
        False,
        "DONE review: clean",
        "sid-1",
        1,
    )
    assert run.usage.input_tokens == 1
    assert summary.cost == 0.01
    assert events[1].denied == 0


def test_claude_fake_garbage_is_counted(tmp_path: Path) -> None:
    s = ClaudeStream(clock())
    events = feed_all(s, run_fake("claude", tmp_path, FAKE_RAW="not json {"))
    assert [e.kind for e in events] == ["init"]
    summary = s.finish()
    assert summary.run is None
    assert summary.bad_lines == 1
    assert summary.cost is None


def test_claude_last_result_wins_and_blank_lines_are_free() -> None:
    s = ClaudeStream(clock())
    first = {"type": "result", "subtype": "error_max_turns", "is_error": True, "result": "a", "session_id": "s1"}
    second = {"type": "result", "subtype": "success", "result": "b", "session_id": "s2"}
    _ = feed_all(s, [dumps(first), "", "   ", dumps(second)])
    summary = s.finish()
    assert run_of(summary).result == "b"
    assert summary.bad_lines == 0


def test_claude_result_event_defaults() -> None:
    s = ClaudeStream(clock())
    (ev,) = s.feed(dumps({"type": "result", "subtype": "success"}))
    assert (ev.ok, ev.sub, ev.denied, ev.out, ev.nin) == (True, "success", 0, None, 0)
    assert ev.sid is None
    assert ev.win is None


def test_claude_result_event_window_is_the_largest() -> None:
    s = ClaudeStream(clock())
    line = {
        "type": "result",
        "subtype": "success",
        "modelUsage": {"a": {"contextWindow": 200000}, "b": {"contextWindow": 1000000}, "c": {}},
    }
    (ev,) = s.feed(dumps(line))
    assert ev.win == 1000000


def test_claude_denied_vs_error_uses_text_of_non_string_content() -> None:
    s = ClaudeStream(clock())
    block = [{"type": "text", "text": "Not Allowed here"}]
    line = {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": block}]}}
    (ev,) = s.feed(dumps(line))
    assert ev.kind == "denied"


def test_claude_ignores_what_jq_ignores() -> None:
    s = ClaudeStream(clock())
    lines = [
        dumps({"type": "system", "subtype": "other"}),
        dumps({"type": "assistant", "message": {"content": "just a string"}}),
        dumps({"type": "assistant", "message": {"content": [{"type": "redacted"}]}}),
        dumps({"type": "user", "message": {"content": [{"type": "text"}]}}),
        dumps({"type": "user", "message": {"content": "x"}}),
        dumps({"type": "rate_limit_event"}),
    ]
    assert feed_all(s, lines) == []
    assert s.finish().bad_lines == 0


def test_claude_tool_arg_fallbacks_and_limits() -> None:
    s = ClaudeStream(clock())
    long = "x" * 300
    tools = [
        {"type": "tool_use", "name": "Grep", "input": {"pattern": "p"}},
        {"type": "tool_use", "name": "WebFetch", "input": {"url": "u", "description": "d" * 100}},
        {"type": "tool_use", "name": "Search", "input": {"query": 5}},
        {"type": "tool_use", "name": "Bare"},
        {"type": "tool_use", "name": "Long", "input": {"command": long}},
    ]
    line = {"type": "assistant", "message": {"content": tools}}
    evs = s.feed(dumps(line))
    assert [e.arg for e in evs] == ["p", "u", "5", "", "x" * 120]
    assert evs[1].note == "d" * 60
    assert evs[0].note is None
    assert [e.ctx for e in evs] == [0] * 5
    assert evs[0].mid == ""


def test_claude_malformed_result_raises_on_finish() -> None:
    s = ClaudeStream(clock())
    _ = s.feed(dumps({"type": "result", "usage": 5}))
    with pytest.raises(c.ContractError):
        _ = s.finish()


# --- codex ----------------------------------------------------------------------------------------------------------

CODEX_LINES = [
    dumps({"type": "thread.started", "thread_id": "01900000-0000-7000-8000-000000000001"}),
    dumps({"type": "item.completed", "item": {"type": "reasoning", "text": "**Planning**   the\nchange"}}),
    dumps(
        {
            "type": "item.started",
            "item": {"type": "command_execution", "command": "/bin/bash -lc 'rg -n foo src'"},
        }
    ),
    dumps({"type": "item.completed", "item": {"type": "command_execution", "exit_code": 0}}),
    dumps({"type": "item.started", "item": {"type": "file_change", "changes": [{"path": "src/main.py"}]}}),
    dumps({"type": "item.completed", "item": {"type": "file_change", "status": "failed"}}),
    dumps({"type": "item.started", "item": {"type": "web_search", "query": "example query"}}),
    dumps({"type": "item.completed", "item": {"type": "web_search"}}),
    dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "DONE\nChanged src/main.py."}}),
    dumps(
        {"type": "turn.completed", "usage": {"input_tokens": 23000, "cached_input_tokens": 20000, "output_tokens": 400}}
    ),
]


def codex(*, schema: bool = False) -> CodexStream:
    return CodexStream(clock(), model="codex/gpt-6.2-sol", win=258000, schema=schema)


def test_codex_golden_events_and_result() -> None:
    s = codex()
    events = feed_all(s, CODEX_LINES)
    assert zero_t(events) == fixture_events("events.codex.jsonl", 10)
    summary = s.finish()
    assert summary.run == c.parse_result(fx("result.codex.json"))
    assert summary.cost is None


def test_codex_fake_run(tmp_path: Path) -> None:
    s = CodexStream(clock(), model="m")
    events = feed_all(s, run_fake("codex", tmp_path, FAKE_THINK="plan"))
    assert [e.kind for e in events] == ["init", "think", "tool", "ok", "text", "result"]
    run = run_of(s.finish())
    assert (run.subtype, run.result, run.session_id, run.num_turns) == ("success", "DONE cx", "cx-1", 2)
    assert (run.usage.input_tokens, run.usage.cache_read_input_tokens, run.usage.output_tokens) == (40, 60, 7)
    assert events[-1].cin == 60
    assert events[-1].nin == 40


@pytest.mark.parametrize(
    ("mode", "subtype"),
    [("limit", "usage_limit"), ("nomodel", "model_unavailable")],
)
def test_codex_fake_failures(tmp_path: Path, mode: str, subtype: str) -> None:
    s = CodexStream(clock(), model="m")
    events = feed_all(s, run_fake("codex", tmp_path, FAKE_CX=mode))
    assert events[-1].ok is False
    assert events[-1].sub == "failed"
    run = run_of(s.finish())
    assert (run.subtype, run.is_error) == (subtype, True)
    assert run.result != ""


def failed(message: str) -> list[str]:
    return [dumps({"type": "turn.failed", "error": {"message": message}})]


@pytest.mark.parametrize(
    ("message", "subtype"),
    [
        ("Context window exceeded", "context_limit"),
        ("input too long", "context_limit"),
        ("daily quota", "usage_limit"),
        ("something else", "failed"),
        ("", "failed"),
    ],
)
def test_codex_failure_subtypes(message: str, subtype: str) -> None:
    s = codex()
    _ = feed_all(s, failed(message))
    assert run_of(s.finish()).subtype == subtype


def test_codex_error_events_alone_are_not_fatal() -> None:
    s = codex()
    lines = [
        dumps({"type": "error", "message": "retrying"}),
        CODEX_LINES[8],
        CODEX_LINES[9],
    ]
    _ = feed_all(s, lines)
    run = run_of(s.finish())
    assert (run.subtype, run.is_error) == ("success", False)


def test_codex_error_message_prefers_error_dot_message_and_last_wins() -> None:
    s = codex()
    lines = [
        dumps({"type": "error", "message": "first"}),
        dumps({"type": "turn.failed", "error": {"message": "second"}}),
    ]
    _ = feed_all(s, lines)
    assert run_of(s.finish()).result == "second"


def test_codex_empty_response_when_completed_without_text() -> None:
    s = codex()
    _ = feed_all(s, [CODEX_LINES[9]])
    run = run_of(s.finish())
    assert (run.subtype, run.is_error, run.result) == ("empty_response", True, "")


def test_codex_no_input_still_summarises() -> None:
    run = run_of(codex().finish())
    assert (run.subtype, run.is_error, run.session_id, run.num_turns) == ("failed", True, "", 1)
    assert run.usage == c.Usage()


def test_codex_structured_output() -> None:
    s = codex(schema=True)
    _ = feed_all(s, [dumps({"type": "item.completed", "item": {"type": "agent_message", "text": '{"a":1}'}})])
    assert dict(run_of(s.finish()).extra)["structured_output"] == {"a": 1}
    t = codex(schema=True)
    _ = feed_all(t, [CODEX_LINES[8]])
    assert dict(run_of(t.finish()).extra)["structured_output"] is None


def test_codex_item_variants() -> None:
    s = codex()
    lines = [
        dumps({"type": "item.started", "item": {"type": "command_execution", "command": "/bin/zsh -lc  a   b"}}),
        dumps(
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "exit_code": 1, "aggregated_output": "Permission denied"},
            }
        ),
        dumps({"type": "item.completed", "item": {"type": "command_execution", "exit_code": 1}}),
        dumps({"type": "item.started", "item": {"type": "file_change"}}),
        dumps({"type": "item.completed", "item": {"type": "file_change", "status": "completed"}}),
        dumps({"type": "item.started", "item": {"type": "web_search"}}),
        dumps({"type": "item.started", "item": {"type": "reasoning"}}),
        dumps({"type": "item.completed", "item": {"type": "reasoning", "summary": ["a", {"text": "b"}, 3]}}),
        dumps({"type": "item.completed", "item": {"type": "reasoning"}}),
        dumps({"type": "item.completed", "item": {"type": "reasoning", "text": "#_`*"}}),
        dumps({"type": "thread.started", "thread_id": "second"}),
    ]
    evs = feed_all(s, lines)
    assert [(e.kind, e.arg, e.note) for e in evs] == [
        ("tool", "/bin/zsh -lc  a   b", "a b"),
        ("denied", None, None),
        ("error", None, None),
        ("tool", "", None),
        ("ok", None, None),
        ("tool", "", None),
        ("think", None, "a b 3"),
        ("think", None, None),
        ("think", None, None),
        ("init", None, None),
    ]
    assert run_of(s.finish()).session_id == "second"


def test_codex_first_thread_id_is_the_session() -> None:
    s = codex()
    _ = feed_all(
        s,
        [dumps({"type": "thread.started", "thread_id": "one"}), dumps({"type": "thread.started", "thread_id": "two"})],
    )
    assert run_of(s.finish()).session_id == "one"


def test_codex_turn_count_counts_work_items() -> None:
    s = codex()
    done = [
        dumps({"type": "item.completed", "item": {"type": t}})
        for t in ("command_execution", "file_change", "web_search", "reasoning", "agent_message")
    ]
    _ = feed_all(s, done)
    assert run_of(s.finish()).num_turns == 4


# --- agy ------------------------------------------------------------------------------------------------------------

AGY_RESPONSE = {
    "conversation_id": "22222222-3333-4444-8555-666666666666",
    "status": "SUCCESS",
    "response": "DONE agy",
    "num_turns": 1,
    "usage": {"input_tokens": 4000, "output_tokens": 300, "cache_read_tokens": 5000},
}


def agy_step(step_type: str, state: str, **extra: object) -> str:
    return dumps({"event": "step_update", "step_update": {"step_type": step_type, "state": state, **extra}})


AGY_LINES = [
    dumps({"event": "init", "conversation_id": "22222222-3333-4444-8555-666666666666"}),
    agy_step(
        "tool", "ACTIVE", tool_name="run_command", tool_info={"parameters": {"n": 1, "CommandLine": "ls /work/repo"}}
    ),
    agy_step("tool", "DONE", tool_name="run_command"),
    agy_step("tool", "ACTIVE", tool_name="read_file", tool_info={"parameters": {"Path": "/work/repo/README.md"}}),
    agy_step("tool", "ERROR", error="permission denied"),
    agy_step("agent_response", "DONE"),
    agy_step("agent_response", "DONE", usage={"input_tokens": 4000, "cache_read_tokens": 5000}),
    dumps({"event": "result", "result": AGY_RESPONSE}),
]


def agy() -> AgyStream:
    return AgyStream(clock(), model="agy/gemini")


def test_agy_golden_events() -> None:
    s = agy()
    events = zero_t(feed_all(s, AGY_LINES))
    golden = fixture_events("events.agy.jsonl", 7)
    # The fixture shows turns=2 next to a single `text`; a real stream with two responses has two. Same as bin/cw.
    golden.insert(5, c.Event(kind="text", t=0, ctx=0))
    assert events == golden


def test_agy_result_shape() -> None:
    s = agy()
    _ = feed_all(s, AGY_LINES)
    summary = s.finish()
    assert summary.cost is None
    assert run_of(summary) == c.RunResult(
        subtype="success",
        is_error=False,
        result="DONE agy",
        session_id="22222222-3333-4444-8555-666666666666",
        num_turns=2,
        usage=c.Usage(input_tokens=4000, output_tokens=300, cache_read_input_tokens=5000),
        model_usage=(c.ModelUsage(model="agy/gemini"),),
    )


def test_agy_fake_run(tmp_path: Path) -> None:
    s = agy()
    events = feed_all(s, run_fake("agy", tmp_path))
    assert [e.kind for e in events] == ["init", "tool", "ok", "text", "result"]
    assert events[1].arg == "/r/a.txt"
    assert events[-1].turns == 1
    assert (events[-1].cin, events[-1].nin, events[-1].out) == (3, 5, 2)
    run = run_of(s.finish())
    assert (run.subtype, run.session_id, run.num_turns, run.result) == ("success", "c-1", 1, "DONE agy")


def test_agy_fake_no_result(tmp_path: Path) -> None:
    s = agy()
    events = feed_all(s, run_fake("agy", tmp_path, FAKE_AGY_LIMIT="1"))
    assert [e.kind for e in events] == ["init"]
    assert s.finish().run is None


def result_line(**kw: object) -> str:
    return dumps({"event": "result", "result": {**AGY_RESPONSE, **kw}})


@pytest.mark.parametrize(
    ("kw", "stderr", "subtype", "is_error"),
    [
        ({}, "", "success", False),
        ({"response": ""}, "", "empty_response", True),
        ({"status": "FAILED"}, "", "failed", True),
        ({"status": "FAILED"}, "RESOURCE_EXHAUSTED: quota", "usage_limit", True),
        ({"status": "FAILED"}, "Error: model x not found", "model_unavailable", True),
        ({"status": "FAILED", "response": "quota exceeded"}, "", "usage_limit", True),
        ({"status": "FAILED", "response": "the model x does not exist"}, "", "model_unavailable", True),
        ({"status": "SUCCESS"}, "RESOURCE_EXHAUSTED", "success", False),
    ],
)
def test_agy_subtypes(kw: dict[str, object], stderr: str, subtype: str, is_error: bool) -> None:  # noqa: FBT001
    s = agy()
    _ = s.feed(result_line(**kw))
    run = run_of(s.finish(stderr))
    assert (run.subtype, run.is_error) == (subtype, is_error)


def test_agy_result_event_ok_and_denials() -> None:
    s = agy()
    denied = [{"action": "rm", "display_name": "Remove"}, {"action": "git"}]
    (ev,) = s.feed(result_line(denied_actions=denied, status="FAILED"))
    assert (ev.ok, ev.sub, ev.denied) == (False, "failed", 2)
    run = run_of(s.finish())
    assert run.permission_denials == (
        c.Denial(tool_name="rm", tool_input={"display": "Remove"}),
        c.Denial(tool_name="git", tool_input={"display": None}),
    )
    (ev2,) = agy().feed(result_line(response=""))
    assert ev2.ok is False


def test_agy_tool_states_and_variants() -> None:
    s = agy()
    lines = [
        agy_step("tool", "ACTIVE", tool_name="t", tool_info={"parameters": {"a": 1}}),
        agy_step("tool", "ACTIVE", tool_info={}),
        agy_step("tool", "ERROR", error="boom"),
        agy_step("tool", "ERROR", tool_info={"x": "Not Permitted"}),
        agy_step("tool", "ERROR"),
        agy_step("tool", "PENDING"),
        agy_step("agent_response", "ACTIVE"),
        agy_step("other", "DONE"),
        dumps({"event": "other"}),
        dumps({"event": "step_update"}),
    ]
    evs = feed_all(s, lines)
    assert [(e.kind, e.tool, e.arg) for e in evs] == [
        ("tool", "t", ""),
        ("tool", "", ""),
        ("error", None, None),
        ("denied", None, None),
        ("error", None, None),
    ]


# --- shared ---------------------------------------------------------------------------------------------------------

STREAMS: list[Callable[[], ClaudeStream | CodexStream | AgyStream]] = [
    lambda: ClaudeStream(clock()),
    lambda: CodexStream(clock(), model="m"),
    lambda: AgyStream(clock(), model="m"),
]


@pytest.mark.parametrize("make", STREAMS)
def test_bad_lines_are_skipped_and_counted(make: Callable[[], ClaudeStream | CodexStream | AgyStream]) -> None:
    s = make()
    assert feed_all(s, ["not json", "[1]", "5", '"s"', "null", "{", "", " "]) == []
    assert s.finish().bad_lines == 6


@pytest.mark.parametrize("make", STREAMS)
def test_empty_stream_has_no_bad_lines(make: Callable[[], ClaudeStream | CodexStream | AgyStream]) -> None:
    assert make().finish().bad_lines == 0


JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False, allow_infinity=False) | st.text(),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=6), inner, max_size=4),
    max_leaves=12,
)
KEYS = st.sampled_from(
    ["type", "event", "message", "content", "item", "step_update", "result", "usage", "error", "state", "step_type"]
)
SHAPED = st.dictionaries(KEYS, JSON, max_size=5)


@pytest.mark.parametrize("make", STREAMS)
@given(lines=st.lists(st.text() | JSON.map(dumps) | SHAPED.map(dumps), max_size=8))
def test_feed_is_total_and_events_serialize(
    make: Callable[[], ClaudeStream | CodexStream | AgyStream], lines: list[str]
) -> None:
    s = make()
    for line in lines:
        for ev in s.feed(line):
            assert c.parse_event(c.serialize_event(ev)) == ev
            assert ev.arg is None or len(ev.arg) <= 120
            assert ev.note is None or len(ev.note) <= 60
    try:
        summary = s.finish()
    except c.ContractError:
        return
    assert summary.bad_lines >= 0
    if summary.run is not None:
        assert c.parse_result(c.serialize_result(summary.run)) == summary.run


@given(texts=st.lists(st.text(max_size=20), max_size=6))
def test_times_never_go_back(texts: list[str]) -> None:
    s = ClaudeStream(clock())
    lines = [dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}) for t in texts]
    ts = [e.t for e in feed_all(s, lines)]
    assert ts == sorted(ts)
    assert len(ts) == len(texts)


@pytest.mark.parametrize("make", STREAMS)
def test_non_finite_json_constants_are_bad_lines(make: Callable[[], ClaudeStream | CodexStream | AgyStream]) -> None:
    s = make()
    assert feed_all(s, ['{"total_cost_usd": NaN}', '{"type": Infinity}']) == []
    assert s.finish().bad_lines == 2


def test_claude_non_finite_cost_is_dropped() -> None:
    s = ClaudeStream(clock())
    (ev,) = s.feed('{"type":"result","subtype":"success","total_cost_usd":1e999}')
    assert ev.cost is None
    assert s.finish().cost is None


def test_codex_unknown_item_and_event_types_are_ignored() -> None:
    s = codex()
    lines = [
        dumps({"type": "item.completed", "item": {"type": "mcp_tool_call"}}),
        dumps({"type": "turn.started"}),
    ]
    assert feed_all(s, lines) == []
