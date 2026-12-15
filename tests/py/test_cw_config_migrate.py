"""cw config migrate: move CW_* settings from ~/.claude/settings.json `env` into ~/.config/cw-crew/cw.json.

Case table (settings.json env -> result), class:
- CW_PRIORITY, CW_DENY (path list), CW_KILL_ALLOW, legacy CW_CODEX_DENY, removed CW_ENTRYPOINT, OTHER ->
  cw.json gets priority/deny/codex_only_deny, CW_ENTRYPOINT dropped, env-only CW_KILL_ALLOW, OTHER and other
  top-level settings kept, a backup of the old file next to it, stdout names keys but no values   normal
- an env value beats the same key already in cw.json (env won before the move); other keys kept  normal
- the env block becomes empty -> the "env" key is removed                                         edge
- a secret (CW_API_KEY) is moved but never printed                                                edge
- unknown CW_FOO (not a setting) stays in settings.json and is named                              edge
- --dry-run prints the plan and changes nothing                                                   edge
- no CW_* or no settings.json -> rc 0, nothing written, no backup                                 edge
- an invalid value (CW_MAX_TURNS=abc) -> rc 2, nothing written                                    error
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, USAGE

if TYPE_CHECKING:
    from tests.py.harness import Env, Result

pytestmark = pytest.mark.cmd("cw")
SEP = os.pathsep
HIDDEN = "never-print-this-value"


def claude_dir(env: Env) -> Path:
    d = Path(env.vars["HOME"]) / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    return d


def settings_path(env: Env) -> Path:
    return claude_dir(env) / "settings.json"


def cw_path(env: Env) -> Path:
    return Path(env.vars["HOME"]) / ".config" / "cw-crew" / "cw.json"


def put(path: Path, obj: object) -> str:
    text = json.dumps(obj, indent=2)
    _ = path.write_text(text, encoding="utf-8")
    return text


def doc(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def backups(env: Env) -> list[Path]:
    return [p for p in claude_dir(env).iterdir() if p.name.startswith("settings.json") and p.name != "settings.json"]


def migrate(env: Env, *args: str) -> Result:
    return env.run("cw", "config", "migrate", *args)


def test_moves_settings_maps_legacy_names_and_keeps_the_rest(env: Env) -> None:
    original = put(
        settings_path(env),
        {
            "model": "opus",
            "env": {
                "CW_PRIORITY": "codex:claude",
                "CW_DENY": f"/a{SEP}/b",
                "CW_KILL_ALLOW": "/Apps/X",
                "CW_CODEX_DENY": "/c",
                "CW_ENTRYPOINT": "x",
                "OTHER": "keep",
            },
        },
    )
    r = migrate(env)
    assert r.rc == OK, r.err
    assert doc(cw_path(env)) == {
        "priority": ["codex", "claude"],
        "deny": ["/a", "/b"],
        "codex_only_deny": ["/c"],
    }
    # env-only keys stay: cw reads CW_KILL_ALLOW / CW_TEST_REVIEW from the environment alone
    assert doc(settings_path(env)) == {"model": "opus", "env": {"CW_KILL_ALLOW": "/Apps/X", "OTHER": "keep"}}
    [backup] = backups(env)
    assert backup.read_text(encoding="utf-8") == original
    for name in ("CW_PRIORITY", "CW_DENY", "CW_ENTRYPOINT", "CW_KILL_ALLOW"):
        assert name in r.out
    assert "/Apps/X" not in r.out + r.err


@pytest.mark.parametrize("legacy", [False, True])
def test_env_value_beats_the_same_cw_json_key(env: Env, *, legacy: bool) -> None:
    path = claude_dir(env) / "cw.json" if legacy else cw_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = put(path, {"priority": ["claude"], "mode": "lean"})
    before = path.read_bytes()
    _ = put(settings_path(env), {"env": {"CW_PRIORITY": "api:claude"}})
    assert migrate(env).rc == OK
    assert doc(cw_path(env)) == {"priority": ["api", "claude"], "mode": "lean"}
    if legacy:
        assert path.read_bytes() == before
    assert doc(settings_path(env)) == {}


def test_secret_is_moved_but_never_printed(env: Env) -> None:
    _ = put(settings_path(env), {"env": {"CW_API_KEY": HIDDEN}})
    r = migrate(env)
    assert r.rc == OK
    assert doc(cw_path(env)) == {"api_key": HIDDEN}
    assert HIDDEN not in r.out + r.err
    assert "CW_API_KEY" in r.out


def test_unknown_cw_var_stays_and_is_named(env: Env) -> None:
    _ = put(settings_path(env), {"env": {"CW_FOO": "1", "CW_MODE": "lean"}})
    r = migrate(env)
    assert r.rc == OK
    assert doc(settings_path(env)) == {"env": {"CW_FOO": "1"}}
    assert doc(cw_path(env)) == {"mode": "lean"}
    assert "CW_FOO" in r.out + r.err


@pytest.mark.parametrize(
    ("value", "flags", "expected"),
    [({"CW_MODE": "strict"}, ("--dry-run",), OK), ({"OTHER": "1"}, (), OK), ({"CW_MAX_TURNS": "abc"}, (), USAGE)],
)
def test_no_write_preserves_both_settings_files(
    env: Env, value: dict[str, str], flags: tuple[str, ...], expected: int
) -> None:
    _ = put(settings_path(env), {"env": value})
    current, legacy = cw_path(env), claude_dir(env) / "cw.json"
    current.parent.mkdir(parents=True, exist_ok=True)
    _ = put(current, {"mode": "lean"})
    _ = put(legacy, {"priority": ["claude"]})
    before = current.read_bytes(), legacy.read_bytes()
    assert migrate(env, *flags).rc == expected
    assert (current.read_bytes(), legacy.read_bytes()) == before
    assert backups(env) == []
    _ = put(settings_path(env), {"env": {"CW_PRIORITY": "api:claude"}})
    assert migrate(env).rc == OK
    assert doc(current) == {"mode": "lean", "priority": ["api", "claude"]}
    assert legacy.read_bytes() == before[1]


def test_dry_run_changes_nothing(env: Env) -> None:
    original = put(settings_path(env), {"env": {"CW_PRIORITY": "claude"}})
    r = migrate(env, "--dry-run")
    assert r.rc == OK
    assert "CW_PRIORITY" in r.out
    assert settings_path(env).read_text(encoding="utf-8") == original
    assert not cw_path(env).exists()
    assert not (claude_dir(env) / "cw.json").exists()
    assert backups(env) == []


@pytest.mark.parametrize("settings", [None, {"env": {"OTHER": "1"}}, {"model": "opus"}])
def test_nothing_to_move(env: Env, settings: object) -> None:
    original = None if settings is None else put(settings_path(env), settings)
    r = migrate(env)
    assert r.rc == OK
    assert not cw_path(env).exists()
    assert not (claude_dir(env) / "cw.json").exists()
    assert backups(env) == []
    if original is not None:
        assert settings_path(env).read_text(encoding="utf-8") == original


def test_invalid_value_changes_nothing(env: Env) -> None:
    original = put(settings_path(env), {"env": {"CW_MAX_TURNS": "abc", "CW_MODE": "lean"}})
    r = migrate(env)
    assert r.rc == USAGE
    assert "CW_MAX_TURNS" in r.err
    assert settings_path(env).read_text(encoding="utf-8") == original
    assert not cw_path(env).exists()
    assert not (claude_dir(env) / "cw.json").exists()
    assert backups(env) == []
