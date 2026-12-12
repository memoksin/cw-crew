"""The resolved `sandbox` box reaches every provider the same way.

Case table (setting -> what the worker gets), class:
- default -> Claude: network.strictAllowlist (no host allowed; today's hole closed); Codex: no network key,
  shared write list (temp + caches) as "write"; both prompts say the network is off             normal
- {"network": true} -> Claude: no strictAllowlist, tlsTerminate off (HTTPS works); Codex:
  permissions.cw.network.enabled=true; prompts stop claiming the network is off                  normal
- {"enabled": false} -> Claude: sandbox.enabled false; Codex: :danger-full-access, no profile;
  prompts make no sandbox claim                                                                  edge
- per-provider lists stay with their provider (claude write, codex deny)                         normal
- {"agy": {"network": false}} -> agy skipped (it needs the network for its model), claude runs   edge
- {"agy": {"enabled": false}} -> agy runs without sandbox-exec                                   edge
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from tests.py.harness import OK

if TYPE_CHECKING:
    from tests.py.harness import Env, Result

pytestmark = pytest.mark.cmd("cw")

Json = dict[str, object]
NETWORK_OFF = re.compile(r"network[^.]*(is off|blocked)")
SANDBOX_CLAIM = re.compile(r"\bOS sandbox\b")  # not a bare "sandbox": temp dir names carry the test name


def box_env(sandbox: object, **extra: str) -> dict[str, str]:
    return {"CW_SANDBOX": json.dumps(sandbox), **extra}


def claude_run(env: Env, sandbox: object = None) -> Result:
    extra = {} if sandbox is None else box_env(sandbox)
    return env.run("cw", "coder", "-M", "sonnet", stdin="go", env=extra)


def codex_run(env: Env, sandbox: object = None) -> Result:
    extra = {"CW_CODEX": "1", **({} if sandbox is None else box_env(sandbox))}
    return env.run("cw", "coder", "-M", "sol", stdin="go", env=extra)


def claude_box(env: Env) -> Json:
    lines = [a for a in env.args() if a.startswith('{"language"')]
    assert lines, f"claude got no settings JSON; last run: {env.last}"
    return cast("Json", cast("Json", json.loads(lines[0]))["sandbox"])


def claude_prompt(env: Env) -> str:
    args = env.args()
    return Path(args[args.index("--system-prompt-file") + 1]).read_text(encoding="utf-8")


def cxargs(env: Env) -> str:
    return env.read("cxargs")


def codex_prompt(env: Env) -> str:
    m = re.search(r'model_instructions_file="([^"]+)"', cxargs(env))
    assert m, cxargs(env)
    return Path(m[1]).read_text(encoding="utf-8")


def home(env: Env) -> str:
    return env.vars["HOME"]


# --- Claude ---------------------------------------------------------------------------------------------------------


def test_claude_default_blocks_every_host(env: Env) -> None:
    assert claude_run(env).rc == OK
    box = claude_box(env)
    assert box["enabled"] is True
    assert cast("Json", box["network"])["strictAllowlist"] is True
    assert NETWORK_OFF.search(claude_prompt(env))


def test_claude_network_on_allows_hosts_and_https(env: Env) -> None:
    assert claude_run(env, {"network": True}).rc == OK
    net = cast("Json", claude_box(env).get("network", {}))
    assert net.get("strictAllowlist") is not True
    assert net["tlsTerminate"] == {"enabled": False}
    assert not NETWORK_OFF.search(claude_prompt(env))


def test_claude_sandbox_off(env: Env) -> None:
    assert claude_run(env, {"enabled": False}).rc == OK
    assert claude_box(env)["enabled"] is False
    assert not SANDBOX_CLAIM.search(claude_prompt(env))


def test_claude_gets_only_its_own_extra_lists(env: Env) -> None:
    assert claude_run(env, {"claude": {"write": ["/extra/claude"]}, "codex": {"write": ["/extra/codex"]}}).rc == OK
    write = cast("list[str]", cast("Json", claude_box(env)["filesystem"])["allowWrite"])
    assert "/extra/claude" in write
    assert "/extra/codex" not in write


# --- Codex ----------------------------------------------------------------------------------------------------------


def test_codex_default_has_claudes_write_list_and_no_network(env: Env) -> None:
    assert codex_run(env).rc == OK
    text = cxargs(env)
    assert 'permissions.cw.extends=":workspace"' in text
    assert f'"{home(env)}/Library/Caches"="write"' in text
    assert '"/tmp"="write"' in text
    assert "network.enabled=true" not in text
    assert NETWORK_OFF.search(codex_prompt(env))


def test_codex_network_on(env: Env) -> None:
    assert codex_run(env, {"network": True}).rc == OK
    assert "permissions.cw.network.enabled=true" in cxargs(env)
    assert not NETWORK_OFF.search(codex_prompt(env))


def test_codex_sandbox_off_uses_full_access(env: Env) -> None:
    assert codex_run(env, {"enabled": False}).rc == OK
    text = cxargs(env)
    assert 'default_permissions=":danger-full-access"' in text
    assert "permissions.cw.extends" not in text
    assert not SANDBOX_CLAIM.search(codex_prompt(env))


def test_codex_gets_only_its_own_extra_lists(env: Env) -> None:
    assert (
        codex_run(env, {"codex": {"deny": ["/only/codex"], "write": ["/w/codex"]}, "claude": {"write": ["/w/cl"]}}).rc
        == OK
    )
    text = cxargs(env)
    assert '"/only/codex"="deny"' in text
    assert '"/w/codex"="write"' in text
    assert "/w/cl" not in text


# --- agy ------------------------------------------------------------------------------------------------------------

agy_only = pytest.mark.skipif(sys.platform != "darwin", reason="agy runs only inside sandbox-exec (macOS)")


def agy_env(env: Env, sandbox: object) -> dict[str, str]:
    return {"CW_AGY_HOME": str(env.root / "ahome"), "CW_PRIORITY": "agy:claude", **box_env(sandbox)}


@agy_only
def test_agy_without_network_is_skipped_for_the_next_provider(env: Env) -> None:
    r = env.run("cw", "coder", "-M", "sonnet", "-n", stdin="x", env=agy_env(env, {"agy": {"network": False}}))
    assert r.rc == OK
    assert re.search(r"^provider:\s+claude$", r.out, re.MULTILINE)
    skipped = next(line for line in r.out.splitlines() if line.startswith("skipped:"))
    assert "agy" in skipped
    assert "network" in skipped


@agy_only
def test_agy_sandbox_off_runs_without_sandbox_exec(env: Env) -> None:
    r = env.run("cw", "scout", "-M", "sonnet", stdin="x", env=agy_env(env, {"agy": {"enabled": False}}))
    assert r.rc == OK
    assert r.out.strip() == "DONE agy"
    assert env.read("sb") == ""  # the fake sandbox-exec never ran


@pytest.mark.parametrize(
    ("sandbox", "line"), [(None, "on, network off"), ({"network": True}, "on, network on"), ({"enabled": False}, "off")]
)
def test_dry_run_shows_the_box(env: Env, sandbox: object, line: str) -> None:
    extra = {} if sandbox is None else box_env(sandbox)
    r = env.run("cw", "coder", "-M", "sonnet", "-n", stdin="x", env=extra)
    assert r.rc == OK
    assert re.search(rf"^sandbox:\s+{line}$", r.out, re.MULTILINE), r.out
