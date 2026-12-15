from __future__ import annotations

import os
from typing import TYPE_CHECKING

from cwcrew import config
from cwcrew.fleet import ls, wait
from cwcrew.fleet import open as fopen

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def put(path: Path, text: str) -> None:
    _ = path.write_text(text, encoding="utf-8")


RESULT = (
    "[cw coder m effort=high(default) rc=0 success sid=s1 turns=3 new_in=1 cache_r=2 out=3 denied=0 12s log={log}.json]"
)


def test_fleet_dir_env_wins_then_repo_name_under_home(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "src"
    sub.mkdir()
    home = tmp_path / "home"
    assert config.fleet_dir(config.load({}, None, None), cwd=sub, home=home) == home / ".claude/cw-runs/fleet/proj"
    plain = tmp_path / "plain"
    plain.mkdir()
    assert config.fleet_dir(config.load({}, None, None), cwd=plain, home=home).name == "plain"
    assert config.fleet_dir(config.load({"CW_FLEET": "/f"}, None, None), cwd=sub, home=home) == config.Path("/f")


def test_answered_needs_a_resume_after_the_ask(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    put((logs / "a.meta"), '{"resume":"s1"}\n')
    put((logs / "b.meta"), "garbage\n")
    put((logs / "c.meta"), '{"resume":""}\n')
    found = fopen.resumes(logs)
    assert [s for s, _ in found] == ["s1"]
    errf = tmp_path / "x.err"
    put(errf, "")
    os.utime(errf, ns=(1, 1))
    assert fopen.answered("s1", errf, found)
    assert fopen.answered("s1", None, found)
    assert not fopen.answered("", errf, found)
    assert not fopen.answered("other", errf, found)
    os.utime(errf, (4_000_000_000, 4_000_000_000))
    assert not fopen.answered("s1", errf, found)


def test_closed_means_ask_gone_from_log_and_archive(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    errf = tmp_path / "q.err"
    put(errf, RESULT.format(log=logs / "r1") + "\n")
    assert fopen.closed(errf, logs)
    put((logs / "r1.ask"), "q")
    assert not fopen.closed(errf, logs)
    archive = fopen.archive_of(logs)
    archive.mkdir()
    _ = (logs / "r1.ask").replace(archive / "r1.ask")
    assert not fopen.closed(errf, logs)
    assert not fopen.closed(tmp_path / "missing.err", logs)


def test_close_requests_renames_the_ask(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    logs, fleet = tmp_path / "logs", tmp_path / "fleet"
    logs.mkdir()
    fleet.mkdir()
    put((fleet / "q.err"), RESULT.format(log=logs / "r1") + "\n")
    put((logs / "r1.ask"), "q")
    assert fopen.close_requests(fleet, logs, ["q", "ghost"]) == 1
    assert (logs / "r1.closed").is_file()
    assert not (logs / "r1.ask").exists()
    captured = capsys.readouterr()
    assert "cwopen: closed q" in captured.out
    assert "cwopen: no finished worker ghost" in captured.err
    assert fopen.close_requests(fleet, logs, ["q"]) == 0
    assert "cwopen: q has no open request" in capsys.readouterr().out


def test_report_tail_keeps_the_last_bytes(tmp_path: Path) -> None:
    f = tmp_path / "w.out"
    put(f, "0123456789")
    assert wait.report_tail(f, 4) == "6789"
    assert wait.report_tail(f, 99) == "0123456789"


def test_sweep_reports_a_worker_that_finishes_between_read_and_liveness_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    errf = tmp_path / "w.err"
    put(errf, "cw: starting\n")

    def finishes_now(_base: Path) -> bool:
        put(errf, RESULT.format(log=tmp_path / "r") + "\n")
        return False

    monkeypatch.setattr(wait, "worker_alive", finishes_now)
    assert wait.sweep(tmp_path, 6000) == (True, 0)
    shown = capsys.readouterr().out
    assert "=== FINISHED: w" in shown
    assert "DIED" not in shown
    assert (tmp_path / "w.seen").exists()


def test_sweep_marks_a_dead_worker_without_result_as_died(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    put((tmp_path / "d.err"), "\n".join(f"l{i}" for i in range(8)) + "\n")
    assert wait.sweep(tmp_path, 6000) == (True, 0)
    assert capsys.readouterr().out == "=== DIED without a result: d\nl3\nl4\nl5\nl6\nl7\n"
    assert wait.sweep(tmp_path, 6000) == (False, 0)


def test_cwls_state_words(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    base = RESULT.format(log=logs / "r")

    def state(line: str, extra: str = "") -> str:
        errf = tmp_path / "w.err"
        put(errf, line + "\n" + extra)
        return ls.describe(errf, [], logs)[0]

    assert state(base) == "done"
    assert state(base.replace("rc=0", "rc=142")) == "TIMEOUT"
    assert state(base.replace("success", "error_max_turns")) == "MAX_TURNS"
    assert state(base.replace("rc=0", "rc=1")) == "FAILED"
    assert state(base.replace("12s log", "12s accept=FAIL(output) log")) == "done,ACCEPT_FAIL"
    assert state(base, "[cw ASK sid=s1 q=x]\n") == "QUESTION(answered)"  # no .ask file: closed
    put((logs / "r.ask"), "q")
    assert state(base, "[cw PERM sid=s1 req=x]\n") == "PERMISSION"


def test_live_test_review_is_not_the_coder_result(tmp_path: Path) -> None:
    log = tmp_path / "coder.err"
    put(log, "[cw reviewer m rc=0 sid=test 1s log=review.json]\n")
    put(tmp_path / "coder.pid", str(os.getpid()))
    assert ls.describe(log, [], tmp_path)[0] == "running"
    assert wait.sweep(tmp_path, 100) == (False, 1)
