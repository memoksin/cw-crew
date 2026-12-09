from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from cwcrew import config
from cwcrew.config import fleet_dir
from cwcrew.fleet import go

if TYPE_CHECKING:
    from pathlib import Path


def test_parse_args_flags_name_args_files() -> None:
    o = go.parse_args(["-d", "-A", "l1", "coder", "-W", "l1", "--", "a.md", "b.md"])
    assert (o.detach, o.auto, o.name) == (True, True, "l1")
    assert o.args == ("coder", "-W", "l1")
    assert o.files == ("a.md", "b.md")


@pytest.mark.parametrize("argv", [[], ["x"], ["-d", "x"], ["bad/name", "coder"], ["a b", "coder"]])
def test_parse_args_rejects(argv: list[str]) -> None:
    with pytest.raises(go.GoError):
        _ = go.parse_args(argv)


def test_option_value_last_wins_and_missing_is_empty() -> None:
    assert go.option_value(["coder", "-W", "a", "-W", "b"], "-W") == "b"
    assert go.option_value(["coder", "-W"], "-W") == ""
    assert go.option_value(["coder"], "-T") == ""


def test_numstat_counts_lines_files_and_paths_binary_as_zero() -> None:
    s = go.parse_numstat("3\t1\ta.txt\n-\t-\timg.png\n0\t5\tdir/b c.txt")
    assert (s.lines, s.files) == (9, 3)
    assert s.paths == ("a.txt", "img.png", "dir/b c.txt")


def test_numstat_empty() -> None:
    assert go.parse_numstat("") == go.Numstat(0, 0, ())


@pytest.mark.parametrize(
    ("numstat", "heavy"),
    [
        ("1\t1\ta.txt", False),
        ("100\t50\ta.txt", True),
        ("1\t0\ta\n1\t0\tb\n1\t0\tc\n1\t0\td", True),
        ("1\t0\tsrc/auth/x.py", True),
        ("1\t0\t.env", True),
    ],
)
def test_is_heavy(numstat: str, heavy: bool) -> None:  # noqa: FBT001
    cfg = config.load({}, None, None)
    assert go.is_heavy(go.parse_numstat(numstat), cfg.apply_lines, cfg.apply_files, cfg.apply_risky) is heavy


@pytest.mark.parametrize(
    ("first", "done"),
    [("DONE", True), ("DONE: x", True), ("DONE review: clean", True), ("DONEX", False), ("UNDONE", False), ("", False)],
)
def test_report_is_done(first: str, done: bool) -> None:  # noqa: FBT001
    assert go.report_is_done(first) is done


@pytest.mark.parametrize(
    ("line", "clean"),
    [("DONE review: clean", True), ("review: 0 blocker, 2 suggest", True), ("review: 10 blocker", False), ("", False)],
)
def test_review_is_clean(line: str, clean: bool) -> None:  # noqa: FBT001
    assert go.review_is_clean(line) is clean


def test_accept_output_ok_default_rule() -> None:
    rule = config.load({}, None, None).accept_fail_re
    assert go.accept_output_ok("ok\n  FAIL test\n", rule) is False
    assert go.accept_output_ok("SCRIPT ERROR: x\n", rule) is False
    assert go.accept_output_ok("FAIL: 0\n", rule) is True
    assert go.accept_output_ok("all good\n", rule) is True


def test_accept_output_ok_empty_rule_disables_and_bad_rule_fails() -> None:
    assert go.accept_output_ok("FAIL x\n", "") is True
    assert go.accept_output_ok("x\n", "(") is False


def test_tail_lines_and_exit_code() -> None:
    assert go.tail_lines("\n".join(map(str, range(30))) + "\n", 3) == "27\n28\n29"
    assert go.tail_lines("", 3) == ""
    assert go.exit_code(-15) == 128 + 15
    assert go.exit_code(3) == 3  # noqa: PLR2004


def test_current_for_ignores_unrelated_bad_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CW_PRIORITY", "nonesuch")
    monkeypatch.setenv("CW_FLEET", "/f")
    assert config.current_for(*go.SETTINGS).fleet == "/f"


def test_last_coder_line_decides_even_when_it_does_not_parse(tmp_path: Path) -> None:
    err = tmp_path / "w.err"
    _ = err.write_text("[cw coder m rc=0 success accept=pass]\n[cw coder ODD rc=1]\n", encoding="utf-8")
    assert go.meta_state(err) == (False, "[cw coder ODD rc=1]")


def test_auto_without_role_is_a_usage_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    assert go.main(["-A", "n", "--", "spec.md"]) == 2  # noqa: PLR2004


def test_open_request_hint(tmp_path: Path) -> None:
    f = tmp_path / "q.err"
    _ = f.write_text("[cw coder claude rc=1 sid=s1 1s log=/x/q.err]\n[cw ASK sid=s1 q=why]\n", encoding="utf-8")
    hint = go.open_request_hint("q", f)
    assert "cwgo q.fix coder -r s1 <<<" in hint
    assert "cwopen -x q" in hint
    _ = f.write_text("", encoding="utf-8")
    assert "cwgo q.fix coder -r <sid> <<<" in go.open_request_hint("q", f)


def test_reserve_slot_skips_used_names(tmp_path: Path) -> None:
    assert go.reserve_slot(tmp_path, "w")[0] == "w"
    assert go.reserve_slot(tmp_path, "w")[0] == "w.2"
    _ = (tmp_path / "w.3.err").write_text("", encoding="utf-8")
    assert go.reserve_slot(tmp_path, "w")[0] == "w.4"


def test_fleet_dir_env_wins_else_repo_name(tmp_path: Path) -> None:
    assert fleet_dir(config.load({"CW_FLEET": "/x"}, None, None)) == type(tmp_path)("/x")
    plain = tmp_path / "proj"
    plain.mkdir()
    got = fleet_dir(config.load({}, None, None), cwd=plain, home=tmp_path / "h")
    assert got == tmp_path / "h" / ".claude" / "cw-runs" / "fleet" / "proj"


def test_show_reads_the_report_of_a_dotted_name(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _ = (tmp_path / "api.out").write_text("coder report\n", encoding="utf-8")
    _ = (tmp_path / "api.rv.out").write_text("review report\n", encoding="utf-8")
    _ = (tmp_path / "api.rv.err").write_text("[cw reviewer x]\n", encoding="utf-8")
    go.show(tmp_path / "api.rv.err", 6000)
    shown = capsys.readouterr().out
    assert "=== FINISHED: api.rv" in shown
    assert "review report" in shown
    assert "coder report" not in shown
