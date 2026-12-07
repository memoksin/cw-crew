"""contract helpers cw needs: the ask in a report, lenient RUN.json reads, the provider-limit rewrite."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cwcrew import contract
from cwcrew.contract import Ask, AskKind, ModelUsage, RunResult

FIXTURES = Path(__file__).resolve().parents[3] / "contract" / "fixtures"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("report", "want"),
    [
        ("DONE\nQUESTION: which db?", Ask(AskKind.QUESTION, "which db?")),
        ("- **QUESTION:** pick one\nmore", Ask(AskKind.QUESTION, "pick one")),
        ("QUESTION: a\nQUESTION: b", Ask(AskKind.QUESTION, "b")),
        ("QUESTION: none.", None),
        ("QUESTION: None needed", None),
        ("QUESTION: n/a", None),
        ("QUESTION: -", None),
        ("QUESTION:", None),
        ("QUESTION: nonexistent table?", Ask(AskKind.QUESTION, "nonexistent table?")),
        ("PERMISSION: Bash(ls) -- why\nQUESTION: q", Ask(AskKind.PERMISSION, "Bash(ls) -- why")),
        ("PERMISSION: none needed\nQUESTION: q", Ask(AskKind.QUESTION, "q")),
        ("see QUESTION: inline", None),
        ("DONE", None),
    ],
)
def test_ask_from_report(report: str, want: Ask | None) -> None:
    assert contract.ask_from_report(report) == want


def test_ask_from_report_round_trips_the_permission_fixture() -> None:
    ask = contract.ask_from_report("PARTIAL\n" + fixture("ask.permission.txt"))
    assert ask is not None
    assert contract.serialize_ask(ask) == fixture("ask.permission.txt")


def test_parse_result_loose_reads_good_and_odd_results() -> None:
    good = contract.parse_result_loose(fixture("result.codex.json"))
    assert good == contract.parse_result(fixture("result.codex.json"))
    odd = contract.parse_result_loose('{"type":"result","num_turns":null,"usage":5,"result":"x","is_error":"yes"}')
    assert odd == RunResult(result="x")
    assert contract.parse_result_loose("") is None
    assert contract.parse_result_loose("null") is None
    assert contract.parse_result_loose('{"type":"assistant"}') is None


def test_provider_limit_result_stub_matches_the_fixture() -> None:
    made = contract.provider_limit_result(None, session_id="", model="codex/gpt-6.2-sol", subtype="usage_limit")
    want = contract.parse_result(fixture("result.provider-limit.json"))
    assert made == want


def test_provider_limit_result_keeps_the_runs_own_fields() -> None:
    run = replace_subtype(contract.parse_result(fixture("result.codex.json")))
    made = contract.provider_limit_result(run, session_id="other", model="m", subtype="context_limit")
    assert (made.is_error, made.subtype, made.session_id) == (True, "context_limit", run.session_id)
    assert made.model_usage == run.model_usage
    bare = contract.provider_limit_result(RunResult(result="r"), session_id="s", model="m", subtype="usage_limit")
    assert bare.model_usage == (ModelUsage(model="m"),)


def replace_subtype(r: RunResult) -> RunResult:
    return contract.parse_result(json.dumps({**json.loads(contract.serialize_result(r)), "subtype": "failed"}))


def test_result_report_and_object() -> None:
    assert contract.result_report('{"type":"result","result":"DONE"}') == "DONE"
    assert contract.result_report('{"type":"result","result":""}') == ""
    assert contract.result_report('{"type":"result","subtype":"error_max_turns"}') == "(no result: error_max_turns)"
    assert contract.result_report('{"type":"result"}') == "(no result: null)"
    with pytest.raises(contract.ContractError):
        _ = contract.result_report("")
    assert contract.result_object('{"a":1}') == {"a": 1}
    assert contract.result_object("null") is None
