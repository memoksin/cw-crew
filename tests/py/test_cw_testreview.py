"""cw coder -L runs a test review of the locked tests first; cw reviewer reviews -f files when there is no diff."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import FAIL, OK, USAGE, write

if TYPE_CHECKING:
    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")
BLOCK = "DONE review: 1 blocker, 0 suggest\nBLOCKER [Important] tests/t1.txt:1 - checks nothing; assert the result"


def setup(env: Env) -> None:
    (env.repo / "tests").mkdir()
    write(env.repo / "tests" / "t1.txt", "t1\n")
    write(env.repo / "tests" / "t2.txt", "t2\n")


def reviews(env: Env) -> int:
    d = env.logs / "test-reviews"
    return len(list(d.iterdir())) if d.is_dir() else 0


def test_blocked_test_review_stops_the_coder_before_it_starts(env: Env) -> None:
    setup(env)
    r = env.run("cw", "coder", "-L", "tests", stdin="build f", env={"FAKE_RESULT": BLOCK})
    assert r.rc == FAIL
    assert "checks nothing" in r.out
    assert "the locked tests did not pass the test review" in r.err
    assert len(env.calls()) == 1  # the reviewer only
    args = env.args()
    assert "Read,Bash" in args
    assert "Read,Edit,Write,Bash" not in args
    assert "build f" in env.prompt()  # the coder's task is the review's context
    assert reviews(env) == 0


def test_clean_test_review_lets_the_coder_run_once_per_content(env: Env) -> None:
    setup(env)
    r = env.run("cw", "coder", "-L", "tests", stdin="build f")
    assert r.rc == OK
    assert len(env.calls()) == 2  # noqa: PLR2004 - review, then the coder
    assert "Read,Edit,Write,Bash" in env.args()
    assert reviews(env) == 1
    assert env.run("cw", "coder", "-L", "tests", stdin="build f").rc == OK
    assert len(env.calls()) == 3  # noqa: PLR2004 - same tests: no second review
    write(env.repo / "tests" / "t1.txt", "t1 changed\n")
    assert env.run("cw", "coder", "-L", "tests", stdin="build f").rc == OK
    assert len(env.calls()) == 5  # noqa: PLR2004 - changed tests: reviewed again


def test_resume_switch_and_dry_run_skip_the_test_review(env: Env) -> None:
    setup(env)
    assert env.run("cw", "coder", "-L", "tests", stdin="x", env={"CW_TEST_REVIEW": "0"}).rc == OK
    assert len(env.calls()) == 1
    assert env.run("cw", "coder", "-r", "sid-1", "-L", "tests", stdin="x").rc == OK
    assert len(env.calls()) == 2  # noqa: PLR2004 - a resume keeps the lock it started with
    assert env.run("cw", "coder", "-n", "-L", "tests", stdin="x").rc == OK
    assert len(env.calls()) == 2  # noqa: PLR2004
    assert reviews(env) == 0


def test_reviewer_with_no_diff_reviews_the_inlined_files(env: Env) -> None:
    _ = (env.repo / "lf.txt").write_bytes(b"one\ntwo\n")  # LF on every OS: the harness writes CRLF on Windows
    env.git("add", "lf.txt")
    env.git("commit", "-qm", "lf")
    r = env.run("cw", "reviewer", "-f", "lf.txt", stdin="x")
    assert r.rc == OK
    assert len(env.calls()) == 1
    assert "one\ntwo" in env.prompt()


def test_bad_reviewer_effort_stops_the_locked_coder_before_any_call(env: Env) -> None:
    setup(env)
    r = env.run("cw", "coder", "-L", "tests", stdin="x", env={"CW_REVIEWER_EFFORT": "fast"})
    assert r.rc == USAGE
    assert "CW_REVIEWER_EFFORT" in r.err
    assert env.calls() == []


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_followup_inlines_only_the_fix_and_releases_the_push_gate(env: Env, provider: str) -> None:
    def review(report: str) -> int:
        fake = {"CW_PRIORITY": provider, "FAKE_RESULT": report, "FAKE_TXT": json.dumps(report)[1:-1]}
        return env.run("cwtestreview", "-B", "base", env=fake).rc

    env.git("branch", "base")
    env.git("branch", "--set-upstream-to=base", "main")
    setup(env)
    env.git("add", "tests")
    env.git("commit", "-qm", "add tests")
    assert review(BLOCK) == FAIL
    key = "prompt" if provider == "claude" else "cxprompt"
    assert "+++ b/tests/t2.txt" in env.read(key)
    write(env.repo / "tests" / "t1.txt", "assert f() == 1\n")
    env.git("commit", "-am", "assert result")
    event = json.dumps({"cwd": str(env.repo), "tool_input": {"command": "git push"}})
    assert "deny" in env.run("cwtestreview", "--hook", stdin=event).out
    assert review("DONE review: clean\nPRIOR tests/t1.txt:1 - fixed") == OK
    prompt = env.read(key)
    assert "checks nothing" in prompt
    assert "+assert f() == 1" in prompt
    assert "+++ b/tests/t2.txt" not in prompt
    hook = env.run("cwtestreview", "--hook", stdin=event)
    assert hook.rc == OK
    assert hook.out == ""
