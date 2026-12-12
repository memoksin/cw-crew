"""cw config: read and change cw.json settings from the CLI, including a per-session layer.

Case table (command -> result), class:
- set priority api:claude -> user ~/.claude/cw.json {"priority": ["api", "claude"]}, rc 0           normal
- set --project mode lean -> <repo>/.claude/cw.json                                                normal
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
    return Path(env.vars["HOME"]) / ".claude" / "cw.json"


def project_json(env: Env) -> Path:
    return env.repo / ".claude" / "cw.json"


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
    assert order(env) == "api:claude"


def test_set_project_and_keep_other_keys(env: Env) -> None:
    put(project_json(env), json.dumps({"max_turns": 40}))
    assert cfg(env, "set", "--project", "mode", "lean").rc == OK
    assert doc(project_json(env)) == {"max_turns": 40, "mode": "lean"}
    assert not user_json(env).exists()


def test_set_nested_sandbox_keys(env: Env) -> None:
    assert cfg(env, "set", "sandbox.network", "true").rc == OK
    assert cfg(env, "set", "sandbox.codex.network", "false").rc == OK
    assert doc(user_json(env)) == {"sandbox": {"network": True, "codex": {"network": False}}}


def test_session_layer_is_private_to_its_session_and_beats_env(env: Env) -> None:
    assert cfg(env, "set", "--session", "priority", "api:claude", CLAUDE_CODE_SESSION_ID="s1").rc == OK
    assert not user_json(env).exists()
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
def test_bad_values_change_nothing(env: Env, key: str, value: str) -> None:
    put(user_json(env), json.dumps({"mode": "lean"}))
    r = cfg(env, "set", key, value)
    assert r.rc == USAGE
    assert key.rsplit(".", maxsplit=1)[-1] in r.err
    assert doc(user_json(env)) == {"mode": "lean"}


def test_broken_file_is_not_overwritten(env: Env) -> None:
    put(user_json(env), "{broken")
    r = cfg(env, "set", "mode", "lean")
    assert r.rc == USAGE
    assert user_json(env).read_text(encoding="utf-8") == "{broken"


def test_session_sandbox_key_keeps_the_users_other_sandbox_keys(env: Env) -> None:
    assert cfg(env, "set", "sandbox.codex.network", "true").rc == OK
    assert cfg(env, "set", "--session", "sandbox.network", "true", CLAUDE_CODE_SESSION_ID="s1").rc == OK
    r = cfg(env, "get", "sandbox", CLAUDE_CODE_SESSION_ID="s1")
    assert r.rc == OK
    assert re.search(r'"network": ?true', r.out)
    assert re.search(r'"codex": ?\{"network": ?true\}', r.out)


def test_project_scope_refuses_sandbox(env: Env) -> None:
    r = cfg(env, "set", "--project", "sandbox.network", "true")
    assert r.rc == USAGE
    assert "sandbox" in r.err
    assert not project_json(env).exists()


def test_get_sandbox_at_its_default_prints_json(env: Env) -> None:
    r = cfg(env, "get", "sandbox")
    assert r.rc == OK
    assert r.out.strip() == "sandbox = {}  [default]"
