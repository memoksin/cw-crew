"""cw -n / --dry-run: route and plan, print, start nothing, write nothing."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, USAGE, write

if TYPE_CHECKING:
    from pathlib import Path

    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")


def snapshot(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


def test_dry_run_prints_the_plan_and_starts_nothing(env: Env) -> None:
    r = env.run("cw", "coder", "-n", "-t", "90", "-T", "make test", stdin="Do the thing", env={"CW_PRIORITY": "claude"})
    assert r.rc == OK
    for want in (
        "role:     coder",
        "provider: claude",
        "effort:   medium (default)",
        "timeout:  90s",
        "accept:   make test",
    ):
        assert want in r.out
    assert "turns:" in r.out
    assert "prompt:" in r.out
    assert env.args() == []
    assert env.calls() == []


def test_dry_run_writes_no_logs_markers_or_worktree(env: Env) -> None:
    before: set[str] = snapshot(env.logs) if env.logs.exists() else set()
    repo_before = snapshot(env.repo)
    r = env.run("cw", "coder", "--dry-run", "-W", "feat", stdin="x", env={"CW_PRIORITY": "claude"})
    assert r.rc == OK
    assert "worktree would be created" in r.out
    assert not (env.repo / ".crew" / "feat").exists()
    assert (snapshot(env.logs) if env.logs.exists() else set()) == before
    assert snapshot(env.repo) == repo_before
    assert env.args() == []


def test_dry_run_explains_skipped_providers(env: Env) -> None:
    r = env.run("cw", "scout", "-n", stdin="x", env={"CW_PRIORITY": "api:claude"})  # no API key
    assert r.rc == OK
    assert "provider: claude" in r.out
    assert "skipped:  api:" in r.out


def test_dry_run_never_asks_codex(env: Env) -> None:
    r = env.run("cw", "scout", "-n", stdin="x", env={"CW_PRIORITY": "codex:claude", "CW_CODEX_TTL": "0"})
    assert r.rc == OK
    assert env.read("cxargs") == ""
    assert not (env.logs / "dirs").exists() or not list((env.logs / "dirs").glob("codex*"))


def test_dry_run_auto_effort_is_the_role_default(env: Env) -> None:
    coder = env.run("cw", "coder", "-n", stdin="x", env={"CW_PRIORITY": "claude"})
    scout = env.run("cw", "scout", "-n", stdin="x", env={"CW_PRIORITY": "claude"})
    assert coder.rc == scout.rc == OK
    assert "effort:   medium (default)" in coder.out
    assert "effort:   low (default)" in scout.out


def test_json_is_the_last_stdout_line(env: Env) -> None:
    r = env.run("cw", "scout", "-n", "--json", "-e", "high", stdin="review", env={"CW_PRIORITY": "claude"})
    assert r.rc == OK
    data = json.loads(r.out.splitlines()[-1])
    assert data["role"] == "scout"
    assert data["provider"] == "claude"
    assert data["effort"] == "high"
    assert data["effort_source"] == "flag"
    assert data["prompt_tokens_est"] == (data["prompt_chars"] + 3) // 4
    assert data["worktree"] is None


def test_json_needs_dry_run(env: Env) -> None:
    r = env.run("cw", "scout", "--json", stdin="x")
    assert r.rc == USAGE
    assert env.args() == []


def test_cwgo_dry_run_makes_no_fleet_files(env: Env) -> None:
    spec = env.root / "spec.md"
    write(spec, "build it")
    fleet = env.root / "fleet"
    r = env.run("cwgo", "w", "scout", "-n", "--", str(spec), env={"CW_FLEET": str(fleet), "CW_PRIORITY": "claude"})
    assert r.rc == OK
    assert "cw dry run" in r.out
    assert not fleet.exists()
    assert env.args() == []
