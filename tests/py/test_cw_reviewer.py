"""cw reviewer: diff inlining, tools, model and prior findings (port of tests/cw.sh, reviewer section)."""

from __future__ import annotations

import json
import os
import time
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, USAGE, append, write

if TYPE_CHECKING:
    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")
DAY = 86_400


def dirty(env: Env) -> None:
    write(env.repo / "a.txt", "one\nTWO\n")
    write(env.repo / "b.txt", "new\n")


def test_clean_tree_exits_2_without_starting_claude(env: Env) -> None:
    r = env.run("cw", "reviewer", stdin="x")
    assert r.rc == USAGE
    assert "nothing to review" in r.err
    assert env.args() == []


def test_run_files_older_than_2_days_move_to_the_archive(env: Env) -> None:
    env.logs.mkdir()
    old, new = env.logs / "old.meta", env.logs / "new.meta"
    old.touch()
    new.touch()
    past = time.time() - 3 * DAY
    os.utime(old, (past, past))
    _ = env.run("cw", "reviewer", stdin="x")
    assert (env.logs.parent / "logs-archive" / "old.meta").is_file()
    assert not old.exists()
    assert new.is_file()


def test_reviewer_refuses_web(env: Env) -> None:
    dirty(env)
    r = env.run("cw", "reviewer", "-w", stdin="x")
    assert r.rc == USAGE
    assert "cw: reviewer has no web" in r.err


def test_reviewer_inlines_spec_task_and_diff(env: Env) -> None:
    dirty(env)
    spec = env.root / "spec.md"
    write(spec, "Spec: keep two lines.\n")
    r = env.run("cw", "reviewer", "-f", str(spec), stdin="Check the rename.")
    assert r.rc == OK
    assert r.out.strip() == "DONE review: clean"
    assert any(line.startswith("[cw reviewer ") and " rc=0 " in line for line in r.err.splitlines())
    prompt = env.prompt()
    assert "+TWO" in prompt.splitlines()
    assert '<diff of="uncommitted changes">' in prompt
    assert "+++ b/b.txt" in prompt.splitlines()
    assert "Spec: keep two lines." in prompt
    assert "Check the rename." in prompt


def test_reviewer_defaults_read_only_sonnet_low_20_turns(env: Env) -> None:
    dirty(env)
    _ = env.run("cw", "reviewer", stdin="x")
    args = env.args()
    for want in ("sonnet", "low", "Read,Bash", "dontAsk", "20"):
        assert want in args
    joined = "\n".join(args)
    for tool in ("Edit", "Write", "WebFetch", "WebSearch"):
        assert f"{tool}," not in joined
        assert f",{tool}" not in joined


def test_reviewer_run_leaves_no_live_marker_and_records_meta(env: Env) -> None:
    dirty(env)
    _ = env.run("cw", "reviewer", stdin="x")
    live = env.logs / "live"
    assert live.is_dir()
    assert list(live.iterdir()) == []
    metas = list(env.logs.glob("*-reviewer-*.meta"))
    assert metas
    assert json.loads(metas[0].read_text(encoding="utf-8"))["role"] == "reviewer"
    assert (env.repo / "a.txt").read_text(encoding="utf-8") == "one\nTWO\n"
    assert (env.repo / "b.txt").is_file()


def test_reviewer_system_prompt_sets_labels_and_line_format(env: Env) -> None:
    dirty(env)
    _ = env.run("cw", "reviewer", stdin="x")
    joined = "\n".join(env.args())
    for want in (
        "Important, Nit or Pre-existing",
        "at most 3 Nits",
        "read its callers",
        "BLOCKER [Important] path:line",
        "DONE review: N blocker, M suggest",
    ):
        assert want in joined


def test_prior_findings_inlined(env: Env) -> None:
    dirty(env)
    p1, p2 = env.root / "prior1.md", env.root / "prior2.md"
    write(p1, "BLOCKER [Important] a.txt:2 - PRIORMARK\n")
    write(p2, "SUGGEST [Nit] b.txt:1 - PRIORTWO\n")
    _ = env.run("cw", "reviewer", "-p", str(p1), "-p", str(p2), stdin="x")
    prompt = env.prompt()
    assert any(line.startswith("<prior-findings") for line in prompt.splitlines())
    assert "PRIORMARK" in prompt
    assert "PRIORTWO" in prompt
    assert "answer each prior finding" in "\n".join(env.args())
    assert "20" in env.args()


def test_prior_findings_only_for_reviewer_and_must_exist(env: Env) -> None:
    dirty(env)
    p1 = env.root / "prior1.md"
    write(p1, "x\n")
    r = env.run("cw", "scout", "-p", str(p1), stdin="x")
    assert (r.rc, "cw: -p is for reviewer" in r.err) == (USAGE, True)
    r = env.run("cw", "reviewer", "-p", str(env.root / "none.md"), stdin="x")
    assert (r.rc, "cw: no such file:" in r.err) == (USAGE, True)


def test_reviewer_model_override_and_default_task(env: Env) -> None:
    dirty(env)
    _ = env.run("cw", "reviewer", env={"CW_REVIEWER_MODEL": "claude-haiku-5-5"})
    assert "claude-haiku-5-5" in env.args()
    assert "Review the diff below." in env.prompt()


def test_priority_level_2_reviewer_keeps_reviewer_model(env: Env) -> None:
    dirty(env)
    _ = env.run(
        "cw",
        "reviewer",
        "-M",
        "sonnet",
        stdin="x",
        env={"CW_PRIORITY": "claude", "CW_REVIEWER_MODEL": "rev-model", "CW_CODER_MODEL": "cod-model"},
    )
    assert "rev-model" in env.args()
    assert "cod-model" not in env.args()


def test_branch_review_shows_only_branch_changes(env: Env) -> None:
    env.git("checkout", "-qb", "feat")
    append(env.repo / "a.txt", "three\n")
    env.git("commit", "-qam", "feat")
    env.git("checkout", "-q", "main")
    write(env.repo / "c.txt", "main only\n")
    env.git("add", "c.txt")
    env.git("commit", "-qm", "main")
    env.git("checkout", "-q", "feat")
    _ = env.run("cw", "reviewer", "-B", "main", stdin="x")
    prompt = env.prompt()
    assert "+three" in prompt.splitlines()
    assert "main only" not in prompt
    assert "changes since main" in prompt


def test_worktree_review_never_creates_a_worktree(env: Env) -> None:
    r = env.run("cw", "reviewer", "-W", "nope", stdin="x")
    assert r.rc == USAGE
    assert "no worktree nope to review" in r.err
    assert not (env.root / "wt" / "nope").exists()
