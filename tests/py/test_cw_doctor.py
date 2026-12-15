"""cw doctor: one line per check, exit code from FAIL, --json for agents."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import FAIL, USAGE, write

if TYPE_CHECKING:
    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")
SECRET = "doctor-secret-not-for-output"  # noqa: S105 - fake key


def by_name(env: Env, *args: str, **extra: str) -> tuple[int, dict[str, dict[str, str]]]:
    r = env.run("cw", "doctor", "--json", *args, env=extra)
    doc = json.loads(r.out)
    assert doc["ok"] is (r.rc == 0)
    return r.rc, {c["name"]: c for c in doc["checks"]}


def test_lines_and_exit_code(env: Env) -> None:
    r = env.run("cw", "doctor", env={"CW_PRIORITY": "claude"})
    lines = r.out.splitlines()
    assert all(ln.split()[0] in {"OK", "WARN", "FAIL"} for ln in lines)
    names = {ln.split(":")[0].split(maxsplit=1)[1] for ln in lines}
    assert {"python", "claude", "git", "sandbox", "config", "log dir", "priority", "provider claude"} <= names
    assert r.rc == (FAIL if any(ln.startswith("FAIL") for ln in lines) else 0)


def test_json_is_one_object(env: Env) -> None:
    r = env.run("cw", "doctor", "--json", env={"CW_PRIORITY": "claude"})
    assert r.out.count("\n") == 1
    assert set(json.loads(r.out)) == {"ok", "checks"}


def test_config_error_fails(env: Env) -> None:
    r = env.run("cw", "doctor", env={"CW_PRIORITY": "nope"})
    assert r.rc == FAIL
    assert any(ln.startswith("FAIL") and "config" in ln and "nope" in ln for ln in r.out.splitlines())


def test_bad_cw_json_fails(env: Env) -> None:
    (env.repo / ".claude").mkdir()
    write(env.repo / ".claude" / "cw.json", "{oops")
    rc, checks = by_name(env)
    assert rc == FAIL
    assert checks["config"]["level"] == "FAIL"


def test_api_without_key_fails(env: Env) -> None:
    rc, checks = by_name(env, CW_PRIORITY="api:claude")
    assert rc == FAIL
    assert checks["api key"]["level"] == "FAIL"
    assert checks["provider api"]["level"] == "WARN"


def test_api_key_never_printed(env: Env) -> None:
    r = env.run("cw", "doctor", env={"CW_PRIORITY": "api:claude", "CW_API_KEY": SECRET})
    assert SECRET not in r.out + r.err
    assert any(ln.startswith("OK") and "api key" in ln for ln in r.out.splitlines())


def test_missing_codex_warns_not_fails(env: Env) -> None:
    env.hide("codex")
    _, checks = by_name(env, CW_PRIORITY="codex:claude")
    assert checks["provider codex"]["level"] == "WARN"
    assert checks["provider claude"]["level"] == "OK"


def test_unwritable_log_dir_fails(env: Env) -> None:
    blocker = env.root / "file"
    write(blocker, "x")
    rc, checks = by_name(env, CW_PRIORITY="claude", CW_LOG_DIR=str(blocker / "logs"))
    assert rc == FAIL
    assert checks["log dir"]["level"] == "FAIL"


def test_usage(env: Env) -> None:
    assert env.run("cw", "doctor", "--bogus").rc == USAGE


def test_codex_only_doctor_skips_claude_requirements(env: Env) -> None:
    _, checks = by_name(env, CW_PRIORITY="codex")
    assert "claude" not in checks
    assert "sandbox" not in checks
    assert checks["provider codex"]["level"] == "OK"


def test_doctor_checks_role_routes(env: Env) -> None:
    _, checks = by_name(env, CW_PRIORITY="claude", CW_ROUTING='{"scout":["codex"]}')
    assert checks["routing.scout"]["detail"] == "codex"
    assert checks["provider codex"]["level"] == "OK"
