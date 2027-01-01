"""cw has one routing mode: the priority order from CW_PRIORITY, a cw.json `priority`, or CW_CODEX=1 (codex:claude)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, write

if TYPE_CHECKING:
    from tests.py.harness import Env

pytestmark = [
    pytest.mark.cmd("cw"),
]
SOL = "gpt-6.10-sol"
ASTRA = "gpt-6.2-astra"
LUNA = "gpt-6-luna"


def project_priority(env: Env, order: list[str]) -> None:
    (env.repo / ".claude").mkdir()
    write(env.repo / ".claude" / "cw.json", json.dumps({"priority": order}))


def test_cw_json_priority_switches_routing_on_like_the_env_var(env: Env) -> None:
    project_priority(env, ["codex", "claude"])
    r = env.run("cw", "coder", stdin="x")
    assert r.rc == OK
    assert ASTRA in env.read("cxargs")
    assert env.args() == []
    assert "cw: provider=codex" in r.err.splitlines()


def test_env_priority_beats_cw_json_priority(env: Env) -> None:
    project_priority(env, ["codex", "claude"])
    r = env.run("cw", "coder", stdin="x", env={"CW_PRIORITY": "claude"})
    assert r.rc == OK
    assert "opus" in env.args()
    assert env.read("cxargs") == ""
    assert "cw: provider=claude" in r.err.splitlines()


def test_cw_json_priority_scrubs_the_worker_key_like_the_env_var(env: Env) -> None:
    project_priority(env, ["claude"])
    r = env.run("cw", "coder", stdin="x", env={"ANTHROPIC_API_KEY": "inherited"})
    assert r.rc == OK
    assert env.read("key") == ""


def test_default_order_is_claude_without_a_provider_line(env: Env) -> None:
    r = env.run("cw", "coder", stdin="x")
    assert r.rc == OK
    assert "opus" in env.args()
    assert "cw: provider=" not in r.err


def test_codex_tiers_off_dash_m_sol_runs_level_2_on_claude(env: Env) -> None:
    r = env.run("cw", "coder", "-M", "sol", stdin="x", env={"CW_CODEX": "0"})
    assert r.rc == OK
    assert "sonnet" in env.args()
    assert env.read("cxargs") == ""
    assert "codex tiers are off" not in r.err


def test_codex_shorthand_defaults_scout_to_luna_and_coder_to_astra(env: Env) -> None:
    _ = env.run("cw", "scout", stdin="x", env={"CW_CODEX": "1"})
    assert LUNA in env.read("cxargs")
    _ = env.run("cw", "coder", stdin="x", env={"CW_CODEX": "1"})
    assert ASTRA in env.read("cxargs")


def test_codex_stays_in_use_below_100_percent(env: Env) -> None:
    r = env.run("cw", "scout", stdin="x", env={"CW_CODEX": "1", "FAKE_USED": "95"})
    assert r.rc == OK
    assert LUNA in env.read("cxargs")
    assert env.args() == []


def test_codex_max_setting_moves_the_threshold(env: Env) -> None:
    r = env.run("cw", "scout", stdin="x", env={"CW_CODEX": "1", "CW_CODEX_MAX": "90", "FAKE_USED": "95"})
    assert r.rc == OK
    assert "haiku" in env.args()
    assert env.read("cxargs") == ""


def test_codex_at_100_percent_falls_to_claude(env: Env) -> None:
    _ = env.run("cw", "scout", stdin="x", env={"CW_CODEX": "1", "FAKE_USED": "100"})
    assert "haiku" in env.args()


@pytest.mark.parametrize("mode", ["limit", "nomodel"])
def test_codex_dry_mid_run_without_changes_hops_to_claude(env: Env, mode: str) -> None:
    r = env.run("cw", "coder", "-M", "sol", stdin="x", env={"CW_CODEX": "1", "FAKE_CX": mode})
    assert r.rc == OK
    assert "sonnet" in env.args()
    assert "no file changes; trying next provider" in r.err
    assert "rerunning on Claude" not in r.err


@pytest.mark.parametrize("priority", ["", "api:claude:codex"])
def test_codex_worker_without_claude(env: Env, priority: str) -> None:
    env.hide("claude")
    del env.vars["CW_CODEX"]
    path = str(env.bin)
    if os.name == "nt":
        path += os.pathsep + str(Path(os.environ["SYSTEMROOT"]) / "System32")
        assert shutil.which("taskkill", path=path)
    assert shutil.which("claude", path=path) is None
    extra = {"PATH": path, "CODEX_THREAD_ID": "thread", "CW_PRIORITY": priority}
    if priority:
        extra.update(CW_API_KEY="fake-key")
    r = env.run("cw", "scout", stdin="x", env=extra)
    assert r.rc == OK, r.err
    assert LUNA in env.read("cxargs")
    if priority:
        assert "skipped api: claude not on PATH" in r.err
        assert "skipped claude: claude not on PATH" in r.err
