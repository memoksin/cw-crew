from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from cwcrew import contract as c
from cwcrew.fleet import mark, stats

if TYPE_CHECKING:
    from pathlib import Path

# ruff: noqa: PLR2004


def run(base: str, **over: object) -> stats.Run:
    fields: dict[str, object] = {
        "role": "coder",
        "model": "sonnet",
        "session": "s",
        "resume": "",
        "task": "Same task for the test",
        "start": 1000,
        "effort": "medium",
        "effort_src": "",
        "effort_jev": "",
    }
    fields.update(over)
    return stats.Run(base, c.StatsMeta(**fields), None, None, has_ask=False, right=None, events=None)  # type: ignore[arg-type]


@pytest.mark.parametrize(("x", "want"), [(0.5, 1), (1.5, 2), (2.4, 2), (-0.5, -1)])
def test_round_half_away(x: float, want: int) -> None:
    assert stats.round_half_up(x) == want


@pytest.mark.parametrize(
    ("cost", "want"),
    [(None, ""), (0.001, "<$0.01"), (0.42, "$0.42"), (2.1, "$2.10"), (5, "$5.00"), (5.0, "$5.00"), (12.345, "$12.35")],
)
def test_fmt_cost(cost: float | None, want: str) -> None:
    assert stats.fmt_cost(cost) == want


def test_median_and_pct() -> None:
    assert stats.median([]) is None
    assert stats.median([3, 1, 2]) == 2
    assert stats.median([1, 2]) == 1.5
    assert stats.median([2, 4]) == 3
    assert isinstance(stats.median([2.0]), int)
    assert (stats.pct(0, 0), stats.pct(1, 3), stats.pct(4, 5)) == (0, 33.3, 80)


def test_pad_and_rpad_truncate() -> None:
    assert stats.pad("abc", 5) == "abc  "
    assert stats.pad("abcdef", 3) == "abc"
    assert stats.rpad("abcdef", 3) == "def"
    assert stats.rpad(7, 3) == "  7"


def test_norm_task_collapses_space_and_keeps_non_ascii_case() -> None:
    assert stats.norm_task("  Fix  THE\tBug ") == "fix the bug"
    assert stats.norm_task("É") == "É"
    assert len(stats.norm_task("x" * 100)) == 60


def test_model_and_effort_rank() -> None:
    assert [
        stats.model_rank(m) for m in ("haiku", "claude-sonnet-4-6", "claude-opus-4-6", "sonnet", "opus", "gpt")
    ] == [
        1,
        2,
        3,
        4,
        5,
        0,
    ]
    assert stats.effort_rank("max") == 5
    assert stats.effort_rank("") == 0


def test_escalation_by_task_needs_a_session_and_a_long_task() -> None:
    a, b = run("a"), run("b", start=1100, effort="high")
    assert stats.escalated_bases([a, b]) == {"a"}
    assert stats.escalated_bases([run("a", session=""), run("b", session="", start=1100, effort="high")]) == set()
    short = {"task": "short"}
    assert stats.escalated_bases([run("a", **short), run("b", start=1100, effort="high", **short)]) == set()
    assert stats.escalated_bases([a, run("b", start=1000 + 21601, effort="high")]) == set()


def test_split_run_file_ignores_next_runs_and_other_extensions() -> None:
    assert c.split_run_file("20261029-100000-coder-1001.meta") == ("20261029-100000-coder-1001", "meta")
    assert c.split_run_file("20261029-100000-coder-1001-next.meta") is None
    assert c.split_run_file("20261029-100000-coder-1001.hb") is None


def test_lenient_parsers() -> None:
    assert c.parse_stats_meta('{"start": 5}').start == 5
    with pytest.raises(c.ContractError):
        _ = c.parse_stats_meta("[1]")
    assert c.parse_stats_result("{}") is None
    got = c.parse_stats_result('{"subtype":"success","total_cost_usd":0.5,"num_turns":3}')
    assert got is not None
    assert (got.cost, got.duration_ms, got.num_turns, got.is_error) == (0.5, None, 3, False)
    assert (c.parse_stats_done("142\n"), c.parse_stats_done(""), c.parse_stats_done("x")) == (142, None, None)
    ev = c.parse_stats_events('{"e":"accept_end","t":9,"ok":true}\nnot json\n{"e":"accept_end","t":3,"ok":false}\n')
    assert (ev.last_t, ev.accept_ok, ev.accept_total) == (9, 1, 2)
    assert c.parse_stats_verdict("") is None
    assert c.parse_stats_verdict('{"ok":false}') is False
    assert c.parse_stats_verdict('{"ok":true}') is True


def test_mark_helpers_find_bases(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    _ = (logs / "r.meta").write_text("", encoding="utf-8")
    assert mark.base_from_path(str(logs), "r") == f"{logs}/r"
    assert mark.base_from_path(str(logs), "r.json") == f"{logs}/r"
    assert mark.base_from_path(str(logs), "zzz") is None
