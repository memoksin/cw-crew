"""cw agy provider: fake agy inside a fake sandbox-exec that records its profile (port of tests/cw.sh, agy section)."""

from __future__ import annotations

import json
import re
import sys
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, write

if TYPE_CHECKING:
    from pathlib import Path

    from tests.py.harness import Env, Result

pytestmark = [
    pytest.mark.cmd("cw"),
    pytest.mark.skipif(sys.platform != "darwin", reason="agy runs only inside sandbox-exec (macOS)"),
]
WEEK_LEFT, CONTRACT, AGENT_FILES = 80, 2, 2
AGY_FIRST = {"CW_PRIORITY": "agy:claude"}


def agents_dir(env: Env) -> Path:
    return env.root / "ahome" / ".gemini" / "antigravity-cli" / "agents"


def run_cw(env: Env, *args: str, extra: dict[str, str] | None = None, cwd: Path | None = None) -> Result:
    opts = {"CW_AGY_HOME": str(env.root / "ahome"), **AGY_FIRST, **(extra or {})}
    return env.run("cw", *args, stdin="x", env=opts, cwd=cwd)


def agy_args(env: Env) -> list[str]:
    args = env.read("agyargs").splitlines()
    assert "--dangerously-skip-permissions" not in args
    assert args[args.index("--mode") + 1] == "auto"
    return args


def test_scout_runs_hydrogen_in_the_box_with_quota_and_contract_2_in_meta(env: Env) -> None:
    r = run_cw(env, "scout")
    assert r.rc == OK
    assert r.out.strip() == "DONE agy"
    assert re.search(r"\[cw scout agy/gemini-4-hydrogen-low .* rc=0 success sid=c-1 turns=1", r.err)
    args = agy_args(env)
    assert "--agent" in args
    assert any(re.fullmatch(r"cw-scout-[0-9]*", a) for a in args)
    assert env.read("agyhome") == str(env.root / "ahome")
    metas = sorted(env.logs.glob("*.meta"), key=lambda p: p.stat().st_mtime)
    meta = json.loads(metas[-1].read_text(encoding="utf-8"))
    assert meta["quota"]["home"] == "agy"
    assert meta["quota"]["week"] == WEEK_LEFT
    assert meta["contract"] == CONTRACT


def test_scout_box_blocks_all_work_dir_writes_git_and_deny_list(env: Env) -> None:
    r = run_cw(env, "scout")
    assert r.rc == OK
    assert r.out.strip() == "DONE agy"
    pwd = str(env.repo.resolve())
    sb = env.read("sb")
    assert f'(require-not (subpath "{pwd}"))' not in sb
    assert f'(subpath "{pwd}/.git")' in sb
    assert '/.ssh")' in sb
    assert "env" in sb


def test_scout_agent_is_read_only(env: Env) -> None:
    r = run_cw(env, "scout")
    assert r.rc == OK
    files = list(agents_dir(env).glob("cw-scout-*.md"))
    assert files
    assert any("tools: [read_file, run_command]" in f.read_text(encoding="utf-8").splitlines() for f in files)


def test_agent_file_name_is_unique_per_prompt(env: Env) -> None:
    repo2 = env.root / "repo2"
    repo2.mkdir()
    env.git("init", "-q", cwd=repo2)
    write(repo2 / "AGENTS.md", "rules two\n")
    first = run_cw(env, "scout")
    second = run_cw(env, "scout", cwd=repo2)
    assert (first.rc, second.rc) == (OK, OK)
    assert len(list(agents_dir(env).glob("cw-scout-*.md"))) == AGENT_FILES


def test_coder_may_write_its_work_dir_git_push_denied_by_rule(env: Env) -> None:
    r = run_cw(env, "coder")
    assert r.rc == OK
    assert "agy/gemini-4-hydrogen-medium" in r.err
    pwd = str(env.repo.resolve())
    assert f'(require-not (subpath "{pwd}"))' in env.read("sb")
    assert any("command(git push)" in a for a in agy_args(env))


def test_level_3_skips_agy(env: Env) -> None:
    r = run_cw(env, "coder", "-M", "opus")
    assert r.rc == OK
    assert "provider=claude (skipped agy: agy (Gemini Hydrogen) is level 2)" in r.err
    assert "opus" in env.args()


def test_strong_default_keeps_agy_when_it_is_first(env: Env) -> None:
    assert run_cw(env, "coder", extra={"CW_PRIORITY": "claude"}).rc == OK
    assert "opus" in env.args()
    r = run_cw(env, "coder")
    assert r.rc == OK
    assert "agy/gemini-4-hydrogen" in r.err
    assert "skipped agy" not in r.err


def test_reviewer_skips_agy(env: Env) -> None:
    write(env.repo / "a.txt", "one\nTHREE\n")
    r = run_cw(env, "reviewer")
    assert r.rc == OK
    assert "skipped agy: agy runs scouts and coders only" in r.err


def test_low_gemini_quota_skips_agy(env: Env) -> None:
    r = run_cw(env, "scout", extra={"FAKE_AGY_LEFT": "1"})
    assert r.rc == OK
    assert "skipped agy: Gemini quota at 90% (5h) / 1% (week) left" in r.err
    assert env.read("agyargs") == ""


def test_quota_out_mid_run_reruns_fresh_on_the_next_provider(env: Env) -> None:
    r = run_cw(env, "scout", extra={"FAKE_AGY_LIMIT": "1"})
    assert r.rc == OK
    assert "agy stopped (usage_limit), no file changes; trying next provider" in r.err
    assert "--resume" not in env.args()
    assert env.calls()


def test_model_the_account_cannot_use_reruns_on_the_next_provider(env: Env) -> None:
    r = run_cw(env, "scout", extra={"FAKE_AGY_NOMODEL": "1"})
    assert r.rc == OK
    assert "agy stopped (model_unavailable), no file changes; trying next provider" in r.err
    assert env.calls()


def test_successful_run_mentioning_quota_on_stderr_does_not_hop(env: Env) -> None:
    r = run_cw(env, "scout", extra={"FAKE_AGY_QUOTA_OK": "1"})
    assert r.rc == OK
    assert "agy stopped" not in r.err
    assert re.search(r"\[cw scout agy/.* rc=0 success", r.err)
    assert r.out.strip() == "DONE agy"
