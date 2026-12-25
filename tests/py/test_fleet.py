"""Fleet commands cwgo, cwls, cwwait, cwopen (port of tests/cwgo.sh and the fleet part of tests/cw.sh)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from cwcrew import platform
from cwcrew.fleet import go
from tests.py.harness import FAIL, FAKES, OK, USAGE, append, write, write_launcher

if TYPE_CHECKING:
    from pathlib import Path

    from tests.py.harness import Env, Result

TWO = "one\ntwo\n"
BIG = go.APPLY_LINES + 1  # extra changed lines that make a diff need a clean review


def fleet(env: Env) -> Path:
    return env.root / "fleet"


def setup(env: Env) -> Path:
    """Swap in the coder/reviewer fake claude, point the fleet at the sandbox; returns the task file."""
    write_launcher(env.bin, "claude", FAKES / "fleet" / "claude.py")
    env.vars["CW_FLEET"] = str(fleet(env))
    task = env.root / "task.md"
    write(task, "Add a line.\n")
    return task


def both(r: Result) -> str:
    return r.out + r.err


def lines(text: str) -> list[str]:
    return text.splitlines()


def auto(env: Env, task: Path, accept: str, extra: dict[str, str] | None = None) -> tuple[Result, str]:
    r = env.run("cwgo", "-A", "w", "coder", "-W", "w", "-T", accept, "--", str(task), env=extra)
    return r, both(r)


def ask_question(env: Env, task: Path) -> Result:
    return env.run("cwgo", "q", "coder", "-P", "claude", "--", str(task), env={"REPORT": "QUESTION: which file?"})


@pytest.mark.cmd("cwgo")
def test_concurrent_launches_keep_separate_tasks_and_reports(env: Env) -> None:
    _ = setup(env)
    race = env.root / "race"
    race.mkdir()
    out = env.root / "race-fleet"
    procs: list[subprocess.Popen[str]] = []
    for name in ("first", "second"):
        spec = env.root / f"{name}.md"
        write(spec, f"{name}\n")
        procs.append(
            subprocess.Popen(  # noqa: S603 - argv built from fixed paths
                env.argv("cwgo", ("race", "coder", "-P", "claude", "--", str(spec))),
                cwd=race,
                env={**env.vars, "CW_FLEET": str(out)},
                stdout=subprocess.PIPE,
                text=True,
            )
        )
    reports = [p.communicate(timeout=60)[0] for p in procs]
    tasks = {(out / f"{n}.task").read_text(encoding="utf-8") for n in ("race", "race.2")}
    assert tasks == {"first\n", "second\n"}
    finished = sorted(line for r in reports for line in lines(r) if line.startswith("=== FINISHED: "))
    assert finished == ["=== FINISHED: race", "=== FINISHED: race.2"]


@pytest.mark.cmd("cwgo")
def test_auto_apply_without_acceptance_exits_2(env: Env) -> None:
    task = setup(env)
    r = env.run("cwgo", "-A", "w", "coder", "-W", "w", "--", str(task))
    assert r.rc == USAGE
    assert "needs role coder" in r.err
    assert not fleet(env).exists()


@pytest.mark.cmd("cwgo")
def test_auto_apply_with_scout_exits_2(env: Env) -> None:
    task = setup(env)
    r = env.run("cwgo", "-A", "w", "scout", "-W", "w", "-T", "true", "--", str(task))
    assert r.rc == USAGE
    assert "needs role coder" in r.err
    assert not fleet(env).exists()


@pytest.mark.cmd("cwgo")
def test_light_diff_applies_and_skips_review(env: Env) -> None:
    task = setup(env)
    _, out = auto(env, task, "grep -q three a.txt")
    assert env.read("worker.live").strip() == "live"
    assert re.search(r"^=== APPLIED w:.*review=skipped \(light\)", out, re.MULTILINE)
    assert "three" in (env.repo / "a.txt").read_text(encoding="utf-8")
    assert (env.repo / "new.txt").is_file()
    assert not (env.root / "wt" / "w").exists()
    assert not (env.root / "rv.called").exists()
    assert env.git_out("rev-list", "--count", "HEAD").strip() == "1"


@pytest.mark.cmd("cwgo")
def test_undone_report_is_not_applied_and_worktree_kept(env: Env) -> None:
    task = setup(env)
    _, out = auto(env, task, "true", {"REPORT": "UNDONE: incomplete"})
    assert "=== NOT APPLIED w: report is not DONE" in lines(out)
    assert (env.repo / "a.txt").read_text(encoding="utf-8") == TWO
    assert not (env.repo / "new.txt").exists()
    assert (env.root / "wt" / "w").is_dir()


@pytest.mark.cmd("cwgo")
def test_main_tree_acceptance_failure_reverts(env: Env) -> None:
    task = setup(env)
    _, out = auto(env, task, "if [ -d .git ]; then echo boom; exit 1; fi")
    assert re.search(r"^=== APPLY REVERTED w:", out, re.MULTILINE)
    assert "boom" in out
    assert (env.repo / "a.txt").read_text(encoding="utf-8") == TWO
    assert not (env.repo / "new.txt").exists()
    assert (env.root / "wt" / "w").is_dir()


@pytest.mark.cmd("cwgo")
def test_rollback_failure_is_reported_and_keeps_patch_worktree_and_releases_lock(env: Env) -> None:
    task = setup(env)
    r, out = auto(env, task, "if [ -d .git ]; then echo changed > a.txt; echo boom; exit 1; fi")
    assert r.rc != OK
    assert "=== ROLLBACK FAILED w:" in out
    assert str(fleet(env) / "w.patch") in out
    assert "boom" in out
    assert "=== APPLY REVERTED" not in out
    assert (fleet(env) / "w.patch").stat().st_size > 0
    assert (env.root / "wt" / "w").is_dir()
    assert not (fleet(env) / ".apply.lock").exists()


@pytest.mark.cmd("cwgo")
def test_open_request_hint_has_exact_resume_and_close_commands(env: Env) -> None:
    out = both(ask_question(env, setup(env)))
    assert "cwgo q.fix coder -r sid-1 <<<" in out
    assert "cwopen -x q" in out
    assert "ROLE" not in out


@pytest.mark.cmd("cwopen")
def test_cwopen_open_line_has_resume_and_close_commands(env: Env) -> None:
    _ = ask_question(env, setup(env))
    r = env.run("cwopen")
    assert r.rc == OK
    assert any(line.startswith("OPEN q:") for line in lines(r.out))
    assert "cwgo q.fix coder -r sid-1" in r.out
    assert "cwopen -x q" in r.out


@pytest.mark.cmd("cwopen")
def test_cwopen_archived_ask_is_still_open(env: Env) -> None:
    _ = ask_question(env, setup(env))
    ask = next(iter(env.logs.glob("*.ask")))
    archive = env.root / "logs-archive"
    archive.mkdir(exist_ok=True)
    _ = shutil.move(ask, archive / ask.name)
    r = env.run("cwopen")
    assert r.rc == OK
    assert any(line.startswith("OPEN q:") for line in lines(r.out))


@pytest.mark.cmd("cwopen")
def test_cwopen_ask_in_neither_place_is_closed(env: Env) -> None:
    _ = ask_question(env, setup(env))
    next(iter(env.logs.glob("*.ask"))).unlink()
    assert (fleet(env) / "q.err").is_file()
    r = env.run("cwopen")
    assert r.rc == FAIL
    assert r.out == ""


@pytest.mark.cmd("cwwait")
def test_cwwait_idle_mentions_cwls(env: Env) -> None:
    empty = env.root / "empty"
    empty.mkdir()
    r = env.run("cwwait", env={"CW_FLEET": str(empty)})
    assert r.rc == FAIL
    assert "(cwls lists reported runs)" in both(r)


@pytest.mark.cmd("cwwait")
def test_cwwait_takes_a_worker_name_and_refuses_an_unknown_one(env: Env) -> None:
    fleet = env.root / "fleet-name"
    fleet.mkdir()
    write(fleet / "w2.err", f"[cw scout claude rc=0 success sid=s2 turns=1 1s log={env.root}/x.err]\n")
    named = env.run("cwwait", "w2", env={"CW_FLEET": str(fleet)})
    assert named.rc == OK
    assert any(line.startswith("[cw scout ") for line in lines(named.out))
    unknown = env.run("cwwait", "nope", env={"CW_FLEET": str(fleet)})
    assert unknown.rc == USAGE
    assert "no such worker file" in both(unknown)


@pytest.mark.cmd("cwwait")
def test_cwwait_refusal_mentions_run_in_background(env: Env) -> None:
    empty = env.root / "empty"
    empty.mkdir()
    done = subprocess.run(  # noqa: S603 - argv from the harness, stdout is /dev/null on purpose
        env.argv("cwwait", ()),
        cwd=env.repo,
        env={**env.vars, "CW_FLEET": str(empty)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == USAGE
    assert "in the background without redirecting stdout" in done.stderr


@pytest.mark.cmd("cwls")
def test_cwls_shows_reported(env: Env) -> None:
    _ = ask_question(env, setup(env))
    r = env.run("cwls")
    assert r.rc == OK
    assert "·reported" in r.out


@pytest.mark.cmd("cwgo")
def test_death_shows_rc_and_err_path_and_attempts_no_apply(env: Env) -> None:
    task = setup(env)
    r = env.run(
        "cwgo",
        "-A",
        "d",
        "coder",
        "-W",
        "d",
        "-T",
        "true",
        "--",
        str(task),
        env={"CW_CODER_MODEL": "", "CW_PRIORITY": "nonesuch"},
    )
    out = both(r)
    want = rf"^=== DIED without a result: d \(rc=\d+, log: {re.escape(str(fleet(env) / 'd.err'))}\)"
    assert re.search(want, out, re.MULTILINE)
    assert "NOT APPLIED" not in out


@pytest.mark.cmd("cwgo")
def test_heavy_diff_with_clean_review_is_applied(env: Env) -> None:
    task = setup(env)
    _, out = auto(env, task, "true", {"RV": "DONE review: clean", "BIG_LINES": str(BIG)})
    assert (env.root / "rv.called").exists()
    assert re.search(r"^=== APPLIED w:.*review=clean", out, re.MULTILINE)
    assert "three" in (env.repo / "a.txt").read_text(encoding="utf-8")
    assert env.read("rv.live").strip() == "live"
    assert not (fleet(env) / "w.rv.err").exists()
    listing = env.run("cwls")
    assert ".rv" not in listing.out
    assert listing.out.startswith("w ")


@pytest.mark.cmd("cwgo")
def test_heavy_diff_with_blocker_is_not_applied(env: Env) -> None:
    task = setup(env)
    _, out = auto(env, task, "true", {"RV": "DONE review: 1 blocker", "BIG_LINES": str(BIG)})
    assert "=== NOT APPLIED w: review found blockers" in lines(out)
    assert (env.repo / "a.txt").read_text(encoding="utf-8") == TWO
    assert (env.root / "wt" / "w").is_dir()


@pytest.mark.cmd("cwgo")
def test_ten_blockers_is_not_clean(env: Env) -> None:
    task = setup(env)
    _, out = auto(env, task, "true", {"RV": "DONE review: 10 blocker, 0 suggest", "BIG_LINES": str(BIG)})
    assert "=== NOT APPLIED w: review found blockers" in lines(out)


@pytest.mark.cmd("cwls")
def test_cwls_shows_a_finished_reviewer_as_done(env: Env) -> None:
    env.vars["CW_FLEET"] = str(fleet(env))
    created = env.run("cwwt", "create", "w1")
    wt = created.out.strip()
    assert wt
    write(env.root / "wt" / "w1" / "d.txt", "from worker\n")
    r = env.run("cwgo", "rv", "reviewer", "-W", "w1", stdin="x")
    assert r.rc == OK
    listing = env.run("cwls")
    assert re.search(r"^rv +done ", listing.out, re.MULTILINE)


@pytest.mark.cmd("cwwait")
def test_cwwait_waits_past_wt_line_for_role_line_and_open_requests(env: Env) -> None:
    wt_fleet = env.root / "fleet-wt"
    wt_fleet.mkdir()
    err = wt_fleet / "w1.err"
    write(err, "[cw WT w1 dir=/tmp/w1  merge: cwwt diff|apply|rm w1]\n")
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
    write(wt_fleet / "w1.pid", f"{sleeper.pid}\n")
    late = f"[cw coder claude rc=0 success sid=sid-wt turns=1 1s log={env.root}/x.err]\n[cw ASK sid=sid-wt q=hi]\n"
    timer = threading.Timer(1.0, append, args=(err, late))
    timer.start()
    try:
        r = env.run("cwwait", env={"CW_FLEET": str(wt_fleet)})
    finally:
        timer.cancel()
        sleeper.kill()
        _ = sleeper.wait()
    assert any(line.startswith("[cw coder ") for line in lines(r.out))
    assert any(line.startswith("OPEN w1:") for line in lines(r.out))


@pytest.mark.cmd("cwopen")
def test_cwopen_empty_sid_is_not_answered_by_non_resumed_runs(env: Env) -> None:
    open_fleet = env.root / "fleet-open"
    open_fleet.mkdir()
    err = open_fleet / "qempty.err"
    write(
        err,
        f"[cw coder claude rc=1 error_during_execution turns=1 1s log={env.root}/no.err]\n[cw ASK sid= q=why]\n",
    )
    old = 1_577_836_800
    os.utime(err, (old, old))
    env.logs.mkdir()
    write(env.logs / "9999-coder-x.meta", '{"ts":"2026-01-01T00:00:00Z","resume":""}\n')
    answered = env.run("cwopen", "-q", "", str(err))
    assert answered.rc == FAIL
    listing = env.run("cwls", env={"CW_FLEET": str(open_fleet)})
    assert re.search(r"^qempty +QUESTION +", listing.out, re.MULTILINE)


@pytest.mark.cmd("cwwait")
def test_named_wait_dead_worker_reported_once_after_restart(env: Env) -> None:
    env.vars["CW_FLEET"] = str(fleet(env))
    fleet(env).mkdir()
    write(fleet(env) / "gone.err", "stopped early")
    write(fleet(env) / "gone.pid", "0\n")
    named = env.run("cwwait", "gone", timeout=4)
    assert named.rc == OK
    assert "DIED without a result: gone" in named.out
    assert env.run("cwwait").rc == FAIL


@pytest.mark.cmd("cwgo")
def test_apply_keeps_worker_edit_during_acceptance(env: Env) -> None:
    task = setup(env)
    result, output = auto(env, task, 'if [ -d .git ]; then echo late >> "$CW_WT_ROOT/w/a.txt"; fi')
    assert result.rc == OK
    assert "=== APPLIED w:" in output
    assert (env.repo / "a.txt").read_text(encoding="utf-8") == TWO + "three\n"
    assert (env.root / "wt/w/a.txt").read_text(encoding="utf-8").endswith("late\n")
    assert "worktree kept" in output


@pytest.mark.cmd("cwgo")
@pytest.mark.parametrize("fail_at", [1, 2], ids=["snapshot", "recheck"])
def test_apply_keeps_worktree_when_binary_diff_fails(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fail_at: int
) -> None:
    task = setup(env)
    monkeypatch.chdir(env.repo)
    run = platform.run
    patches: list[bytes] = []

    def fail_diff(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        done = run(argv, **kwargs)
        if argv[-1] == "--binary":
            assert done.returncode == OK
            patches.append(done.stdout)
            if len(patches) == fail_at:
                return subprocess.CompletedProcess(argv, FAIL, stdout=done.stdout)
        return done

    monkeypatch.setattr(platform, "run", fail_diff)
    with patch.dict(os.environ, env.vars, clear=True):
        assert go.main(["-A", "w", "coder", "-W", "w", "-T", "true", "--", str(task)]) == OK
    output = capsys.readouterr().out
    assert len(patches) == fail_at
    assert patches[0]
    assert patches[-1] == patches[0]
    assert (env.root / "wt/w/a.txt").read_text(encoding="utf-8") == TWO + "three\n"
    if fail_at == 1:
        assert "NOT APPLIED" in output
        assert (env.repo / "a.txt").read_text(encoding="utf-8") == TWO
    else:
        assert "=== APPLIED w:" in output
        assert "worktree kept" in output
        assert (env.repo / "a.txt").read_text(encoding="utf-8") == TWO + "three\n"


@pytest.mark.cmd("cw")
def test_missing_result_is_failure_in_fleet(env: Env) -> None:
    env.vars["CW_FLEET"] = str(fleet(env))
    result = env.run("cwgo", "empty", "scout", "-P", "claude", stdin="hello", env={"FAKE_STOP": "0"})
    assert "rc=1 " in result.out
    assert "timeout" not in (fleet(env) / "empty.err").read_text(encoding="utf-8")
    assert "FAILED" in env.run("cwls").out
    assert next(env.logs.glob("*.done")).read_text(encoding="utf-8").strip() == "1"
