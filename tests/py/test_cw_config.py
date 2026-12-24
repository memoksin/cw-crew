"""cw config: read and change cw.json settings from the CLI, including a per-session layer.

Case table (command -> result), class:
- set priority api:claude -> user ~/.config/cw-crew/cw.json {"priority": ["api", "claude"]}, rc 0           normal
- set --project mode lean -> <repo>/.cw-crew/cw.json                                                normal
- set keeps the other keys of the file                                                              normal
- set sandbox.network true / sandbox.codex.network false -> nested objects, JSON literals           normal
- set --session with CLAUDE_CODE_SESSION_ID (or CODEX_THREAD_ID) -> only that session sees it,
  and it beats env CW_PRIORITY                                                                      normal
- get priority -> effective value and the layer it came from                                       normal
- get sandbox with nothing set -> {}  [default], not the internal object                            edge
- unset priority -> key gone, default back                                                          normal
- set --session with no session id -> rc 2, nothing written                                         error
- session id with path characters -> rc 2, nothing written                                          error
- bad value / unknown key -> rc 2, file unchanged                                                   error
- broken cw.json -> rc 2, file not overwritten                                                      error
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, USAGE, write

if TYPE_CHECKING:
    from tests.py.harness import Env, Result

pytestmark = pytest.mark.cmd("cw")


def user_json(env: Env) -> Path:
    return Path(env.vars["HOME"]) / ".config" / "cw-crew" / "cw.json"


def project_json(env: Env) -> Path:
    return env.repo / ".cw-crew" / "cw.json"


def put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write(path, text)


def doc(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def order(env: Env, **extra: str) -> str:
    r = env.run("cw", "coder", "-M", "sonnet", "-n", stdin="x", env=extra)
    assert r.rc == OK, r.err
    m = re.search(r"^order:\s+(\S+)$", r.out, re.MULTILINE)
    assert m, r.out
    return m[1]


def cfg(env: Env, *args: str, **extra: str) -> Result:
    return env.run("cw", "config", *args, env=extra)


def test_set_writes_the_user_file(env: Env) -> None:
    assert cfg(env, "set", "priority", "api:claude").rc == OK
    assert doc(user_json(env)) == {"priority": ["api", "claude"]}
    assert not (Path(env.vars["HOME"]) / ".claude" / "cw.json").exists()
    assert order(env) == "api:claude"


def test_set_project_and_keep_other_keys(env: Env) -> None:
    put(project_json(env), json.dumps({"max_turns": 40}))
    assert cfg(env, "set", "--project", "mode", "lean").rc == OK
    assert doc(project_json(env)) == {"max_turns": 40, "mode": "lean"}
    assert not user_json(env).exists()
    assert not (Path(env.vars["HOME"]) / ".claude" / "cw.json").exists()
    assert not (env.repo / ".claude" / "cw.json").exists()


def test_set_nested_sandbox_keys(env: Env) -> None:
    assert cfg(env, "set", "sandbox.network", "true").rc == OK
    assert cfg(env, "set", "sandbox.codex.network", "false").rc == OK
    assert doc(user_json(env)) == {"sandbox": {"network": True, "codex": {"network": False}}}


def test_session_layer_is_private_to_its_session_and_beats_env(env: Env) -> None:
    assert cfg(env, "set", "--session", "priority", "api:claude", CLAUDE_CODE_SESSION_ID="s1").rc == OK
    assert not user_json(env).exists()
    assert not (Path(env.vars["HOME"]) / ".claude" / "cw.json").exists()
    assert not project_json(env).exists()
    assert not (env.repo / ".claude" / "cw.json").exists()
    assert order(env, CLAUDE_CODE_SESSION_ID="s1", CW_PRIORITY="claude") == "api:claude"
    assert order(env, CLAUDE_CODE_SESSION_ID="s2", CW_PRIORITY="claude") == "claude"
    assert order(env, CW_PRIORITY="claude") == "claude"


def test_codex_thread_id_is_a_session_too(env: Env) -> None:
    assert cfg(env, "set", "--session", "priority", "api:claude", CODEX_THREAD_ID="t1").rc == OK
    assert order(env, CODEX_THREAD_ID="t1") == "api:claude"


def test_get_names_value_and_layer(env: Env) -> None:
    assert cfg(env, "set", "--session", "priority", "api:claude", CLAUDE_CODE_SESSION_ID="s1").rc == OK
    r = cfg(env, "get", "priority", CLAUDE_CODE_SESSION_ID="s1")
    assert r.rc == OK
    assert "api:claude" in r.out
    assert "session" in r.out


def test_unset_brings_the_default_back(env: Env) -> None:
    assert cfg(env, "set", "priority", "api:claude").rc == OK
    assert cfg(env, "unset", "priority").rc == OK
    assert doc(user_json(env)) == {}
    assert order(env) == "claude"


def test_session_without_an_id_is_refused(env: Env) -> None:
    r = cfg(env, "set", "--session", "priority", "api")
    assert r.rc == USAGE
    assert "session" in r.err
    assert not (env.logs / "sessions").exists()


def test_session_id_with_path_characters_is_refused(env: Env) -> None:
    r = cfg(env, "set", "--session", "priority", "api", CLAUDE_CODE_SESSION_ID="../../x")
    assert r.rc == USAGE
    assert not list(env.root.rglob("x.json"))


@pytest.mark.parametrize(
    ("key", "value"),
    [("priority", "gemini"), ("max_turns", "many"), ("no_such_key", "1"), ("sandbox.netwrok", "true")],
)
@pytest.mark.parametrize("legacy", [False, True])
def test_bad_values_change_nothing(env: Env, key: str, value: str, *, legacy: bool) -> None:
    path = Path(env.vars["HOME"]) / ".claude" / "cw.json" if legacy else user_json(env)
    put(path, json.dumps({"mode": "lean"}))
    r = cfg(env, "set", key, value)
    assert r.rc == USAGE
    assert key.rsplit(".", maxsplit=1)[-1] in r.err
    assert doc(path) == {"mode": "lean"}
    if legacy:
        assert not user_json(env).exists()


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("scope", ["user", "project"])
def test_broken_file_is_not_overwritten(env: Env, scope: str, *, legacy: bool) -> None:
    old = (Path(env.vars["HOME"]) if scope == "user" else env.repo) / ".claude" / "cw.json"
    current = user_json(env) if scope == "user" else project_json(env)
    put(old, "{broken" if legacy else "{}")
    if not legacy:
        put(current, "{broken")
    r = cfg(env, "set", f"--{scope}", "mode", "lean")
    assert r.rc == USAGE
    assert "not valid JSON" in r.err
    assert old.read_bytes() == (b"{broken" if legacy else b"{}")
    if legacy:
        assert not current.exists()
    else:
        assert current.read_bytes() == b"{broken"


def test_session_sandbox_key_keeps_the_users_other_sandbox_keys(env: Env) -> None:
    assert cfg(env, "set", "sandbox.codex.network", "true").rc == OK
    assert cfg(env, "set", "--session", "sandbox.network", "true", CLAUDE_CODE_SESSION_ID="s1").rc == OK
    r = cfg(env, "get", "sandbox", CLAUDE_CODE_SESSION_ID="s1")
    assert r.rc == OK
    assert re.search(r'"network": ?true', r.out)
    assert re.search(r'"codex": ?\{"network": ?true\}', r.out)


def test_worker_settings_are_read_only(env: Env) -> None:
    assert cfg(env, "get", "mode", CW_WORKER="1").rc == OK
    assert cfg(env, "set", "mode", "lean", CW_WORKER="1").rc == USAGE
    assert not user_json(env).exists()


def test_project_scope_refuses_sandbox(env: Env) -> None:
    r = cfg(env, "set", "--project", "sandbox.network", "true")
    assert r.rc == USAGE
    assert "sandbox" in r.err
    assert not project_json(env).exists()
    assert not (env.repo / ".claude" / "cw.json").exists()


def test_get_sandbox_at_its_default_prints_json(env: Env) -> None:
    r = cfg(env, "get", "sandbox")
    assert r.rc == OK
    assert r.out.strip() == "sandbox = {}  [default]"


def configured_order(env: Env, **extra: str) -> str:
    r = cfg(env, "get", "priority", **extra)
    assert r.rc == OK, r.err
    return r.out.split()[2]


def test_host_default_and_explicit_order(env: Env) -> None:
    del env.vars["CW_CODEX"]
    assert configured_order(env, CODEX_THREAD_ID="t") == "codex"
    assert configured_order(env, CLAUDE_CODE_SESSION_ID="s") == "claude"
    assert configured_order(env, CLAUDE_CODE_SESSION_ID="s", CODEX_THREAD_ID="t") == "claude"
    assert configured_order(env, CODEX_THREAD_ID="t", CW_CODEX="0") == "claude"
    assert configured_order(env, CODEX_THREAD_ID="t", CW_CODEX="1") == "codex:claude"
    assert configured_order(env, CODEX_THREAD_ID="t", CW_PRIORITY="api") == "api"
    put(user_json(env), '{"codex":false}')
    assert configured_order(env, CODEX_THREAD_ID="t") == "claude"
    assert cfg(env, "set", "priority", "claude:api").rc == OK
    assert configured_order(env, CODEX_THREAD_ID="t") == "claude:api"


@pytest.mark.parametrize("scope", ["user", "project"])
def test_first_edit_preserves_legacy_settings(env: Env, scope: str) -> None:
    user = scope == "user"
    old = (Path(env.vars["HOME"]) if user else env.repo) / ".claude" / "cw.json"
    new = user_json(env) if user else project_json(env)
    put(old, '{"priority":["api"],"mode":"lean"}')
    assert configured_order(env) == "api"
    assert not new.exists()
    assert cfg(env, "unset", f"--{scope}", "priority").rc == OK
    assert doc(new) == {"mode": "lean"}
    assert doc(old)["priority"] == ["api"]
    assert configured_order(env) == "claude"


def test_key_is_masked_in_set_and_get(env: Env) -> None:
    marker = "private-test-value"
    for args in (("set", "api_key", marker), ("get", "api_key"), ("get",)):
        result = cfg(env, *args)
        assert result.rc == OK
        assert marker not in result.out + result.err
        assert "***" in result.out


def test_role_order_uses_config_commands_and_dry_run(env: Env) -> None:
    assert cfg(env, "set", "routing.coder", "api:claude").rc == OK
    assert cfg(env, "set", "--project", "routing.scout", "claude").rc == OK
    assert cfg(env, "get", "routing.coder").out.strip() == "routing.coder = api:claude  [user]"
    assert "scout" in cfg(env, "get", "routing").out
    assert order(env) == "api:claude"
    assert cfg(env, "set", "routing.scout", "bogus").rc == USAGE
    assert cfg(env, "unset", "routing.coder").rc == OK
    assert order(env) == "claude"


def test_role_order_drives_real_worker_selection_and_allows_forcing(env: Env) -> None:
    put(user_json(env), '{"priority":["claude"],"routing":{"scout":["codex"]}}')
    r = env.run("cw", "scout", stdin="read")
    assert r.rc == OK, r.err
    assert "provider=codex" in r.err
    forced = env.run("cw", "scout", "-P", "claude", stdin="read")
    assert forced.rc == OK, forced.err
    assert "provider=claude" in forced.err
    coder = env.run("cw", "coder", stdin="edit")
    assert coder.rc == OK
    assert "provider=claude" in coder.err


def test_settings_cannot_be_inlined_into_worker_tasks(env: Env) -> None:
    put(project_json(env), '{"api_key":"private-test-value"}')
    path = str(project_json(env))
    for cmd in (("cw", "scout", "-n", "-f", path), ("cwgo", "demo", "scout", "-n", "--", path)):
        result = env.run(*cmd, stdin="read")
        assert result.rc == USAGE
        assert "cw config get" in result.err
        assert "private-test-value" not in result.out + result.err


def test_review_does_not_send_raw_settings(env: Env) -> None:
    put(project_json(env), '{"api_key":"private-test-value"}')
    write(env.repo / "other.py", "changed = True\n")
    result = env.run("cw", "reviewer", stdin="Check this.")
    assert result.rc == OK, result.err
    assert "changed = True" in env.prompt()
    assert "private-test-value" not in env.prompt()
