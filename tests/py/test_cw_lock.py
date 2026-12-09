"""cw -L (test lock), CW_ACCEPT default -T, CW_MODE."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, write

if TYPE_CHECKING:
    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")
USAGE_RC = 2


def setup(env: Env) -> None:
    (env.repo / "tests").mkdir(exist_ok=True)
    write(env.repo / "tests" / "t1.txt", "t1\n")
    write(env.repo / "tests" / "t2.txt", "t2\n")


def test_lock_untouched_passes_and_task_names_it(env: Env) -> None:
    setup(env)
    r = env.run("cw", "coder", "-L", "tests", stdin="x")
    assert r.rc == OK
    assert "accept=pass" in r.err
    assert "tests the lead wrote; make them pass, do not edit them" in env.prompt()


def test_lock_edit_fails(env: Env) -> None:
    setup(env)
    r = env.run("cw", "coder", "-L", "tests", stdin="x", env={"FAKE_SH": "echo more >> tests/t1.txt"})
    assert "accept=FAIL(locked)" in r.err
    assert "--- acceptance FAILED (locked): tests/t1.txt" in r.out


def test_lock_delete_fails(env: Env) -> None:
    setup(env)
    r = env.run("cw", "coder", "-L", "tests/t2.txt", stdin="x", env={"FAKE_SH": "rm tests/t2.txt"})
    assert "accept=FAIL(locked)" in r.err
    assert "(locked): tests/t2.txt" in r.out


def test_lock_new_file_in_dir_passes(env: Env) -> None:
    setup(env)
    r = env.run("cw", "coder", "-L", "tests", stdin="x", env={"FAKE_SH": "echo n > tests/new.txt"})
    assert "accept=pass" in r.err


def test_lock_failure_skips_acceptance(env: Env) -> None:
    setup(env)
    ran = env.root / "ran"
    r = env.run(
        "cw", "coder", "-L", "tests", "-T", f"touch '{ran}'", stdin="x", env={"FAKE_SH": "echo x >> tests/t1.txt"}
    )
    assert "accept=FAIL(locked)" in r.err
    assert not ran.exists()


def test_lock_missing_path_is_usage_error(env: Env) -> None:
    r = env.run("cw", "coder", "-L", "nope", stdin="x")
    assert r.rc == USAGE_RC
    assert "no such path to lock: nope" in r.err


def test_lock_ignored_for_scout(env: Env) -> None:
    setup(env)
    r = env.run("cw", "scout", "-L", "tests", stdin="x")
    assert r.rc == OK
    assert "-L is ignored" in r.err
    assert "do not edit them" not in env.prompt()


def test_resume_uses_saved_baseline(env: Env) -> None:
    setup(env)
    r = env.run("cw", "coder", "-L", "tests", stdin="x")
    assert "accept=pass" in r.err
    assert (env.logs / "dirs" / "sid-1.lock").is_file()
    write(env.repo / "tests" / "t1.txt", "edited between runs\n")
    r = env.run("cw", "coder", "-r", "sid-1", "-L", "tests", stdin="x")
    assert "accept=FAIL(locked)" in r.err
    # without a saved baseline the edited file would be the new baseline
    (env.logs / "dirs" / "sid-1.lock").unlink()
    r = env.run("cw", "coder", "-r", "sid-1", "-L", "tests", stdin="x")
    assert "accept=pass" in r.err


def test_escalation_forwards_lock_and_names_files(env: Env) -> None:
    setup(env)
    ok = env.root / "esc-ok"
    acc = f"if [ -e '{ok}' ]; then exit 0; else touch '{ok}'; echo 'FAIL boom'; exit 1; fi"
    r = env.run("cw", "coder", "-X", "-L", "tests", "-T", acc, stdin="x")
    assert r.rc == OK
    assert "escalating" in r.err
    assert "Locked, do not edit: tests/t1.txt, tests/t2.txt" in env.prompt()


def test_accept_env_default(env: Env) -> None:
    r = env.run("cw", "coder", stdin="x", env={"CW_ACCEPT": "exit 1"})
    assert "accept=FAIL(rc=1)" in r.err
    r = env.run("cw", "coder", "-T", "true", stdin="x", env={"CW_ACCEPT": "exit 1"})
    assert "accept=pass" in r.err
    r = env.run("cw", "scout", stdin="x", env={"CW_ACCEPT": "exit 1"})
    assert "accept=" not in r.err


def test_mode_values(env: Env) -> None:
    assert env.run("cw", "scout", stdin="x", env={"CW_MODE": "lean"}).rc == OK
    r = env.run("cw", "scout", stdin="x", env={"CW_MODE": "wild"})
    assert r.rc == USAGE_RC
    assert "CW_MODE" in r.err
