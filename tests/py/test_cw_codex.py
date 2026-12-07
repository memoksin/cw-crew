"""cw Codex tiers: catalog, limits, deny lists, fallbacks (port of tests/cw.sh, Codex section)."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, cast

import pytest

from tests.py.harness import OK, USAGE, Result, write, write_launcher

if TYPE_CHECKING:
    from pathlib import Path

    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")
HOME_DENY = (".ssh", ".aws", ".azure", ".config/gcloud", ".gnupg", ".netrc", ".config/gh")
GLOB_DENY = (
    "**/.env",
    "**/.env.*",
    "**/*.pem",
    "**/*.key",
    "**/*.p8",
    "**/*.p12",
    "**/*.pfx",
    "**/*.crt",
    "**/*.cer",
    "**/*.der",
    "**/*.jks",
    "**/*.keystore",
    "**/local.properties",
)
THINK = "**Checking the listing** of the repo for the long summary that goes past sixty characters"
Json = dict[str, object]
WINDOW, FIVE_LEFT, WEEK_LEFT, CATALOG_RUNS, NOTE_MAX = 950_000, 80, 97, 3, 60
LEGACY = "the legacy CW_CODEX tier path (own fallback, 90% threshold); py has one priority mode"
TMP = "/tmp"  # noqa: S108 - a path string the sandbox grants, never opened


def codex_env(**extra: str) -> dict[str, str]:
    return {"CW_CODEX": "1", "CW_CODEX_TTL": "0", **extra}


def sol(env: Env, *args: str, stdin: str = "go", **extra: str) -> Result:
    return env.run("cw", "coder", "-M", "sol", *args, stdin=stdin, env=codex_env(**extra))


def cxargs(env: Env) -> str:
    return env.read("cxargs")


def catalog_calls(env: Env) -> int:
    return len(env.read("catalog-calls").splitlines())


def newest(env: Env, role: str, ext: str) -> Path:
    runs = sorted(env.logs.glob(f"*-{role}-*.{ext}"), key=lambda p: p.stat().st_mtime)
    assert runs, f"no {role} .{ext} file"
    return runs[-1]


def events(env: Env, role: str = "coder") -> list[Json]:
    text = newest(env, role, "events").read_text(encoding="utf-8")
    return [cast("Json", json.loads(line)) for line in text.splitlines() if line.strip()]


def get(obj: object, *path: str) -> object:
    for key in path:
        assert isinstance(obj, dict), f"{key}: not an object"
        obj = cast("Json", obj).get(key)
    return obj


def settings(env: Env) -> Json:
    lines = [a for a in env.args() if a.startswith('{"language"')]
    assert lines, "claude got no settings JSON"
    return cast("Json", json.loads(lines[0]))


def string_list(obj: object) -> list[str]:
    assert isinstance(obj, list)
    return [str(x) for x in cast("list[object]", obj)]


def assert_default_denies(env: Env) -> None:
    text, home = cxargs(env), env.vars["HOME"]
    assert text
    for p in HOME_DENY:
        assert f'"{home}/{p}"="deny"' in text
    for g in GLOB_DENY:
        assert f'"{g}"="deny"' in text
    assert f'"{home}/.codex"="deny"' not in text


def test_sol_runs_codex_with_report_and_meta_line(env: Env) -> None:
    r = sol(env, stdin="do it")
    assert r.rc == OK
    assert "DONE cx" in r.out
    pat = r"^\[cw coder codex/gpt-6\.10-sol .*rc=0 success sid=cx-1 turns=2 new_in=40 cache_r=60 out=7"
    assert re.search(pat, r.err, re.MULTILINE)
    assert env.args() == []


def test_codex_coder_lean_flags_workspace_sandbox_task_on_stdin(env: Env) -> None:
    _ = sol(env, stdin="do it")
    text = cxargs(env)
    for want in (
        "agents.enabled=false",
        "--ignore-user-config",
        'permissions.cw.extends=":workspace"',
        'web_search="disabled"',
    ):
        assert want in text
    assert "do it" in env.read("cxprompt")


def test_codex_denies_common_credentials_and_workspace_secrets(env: Env) -> None:
    _ = sol(env)
    assert_default_denies(env)


def test_codex_meta_has_quota_and_session_marker(env: Env) -> None:
    _ = sol(env)
    meta = json.loads(newest(env, "coder", "meta").read_text(encoding="utf-8"))
    assert get(meta, "model") == "codex/gpt-6.10-sol"
    assert get(meta, "quota", "five") == FIVE_LEFT
    assert get(meta, "quota", "week") == WEEK_LEFT
    assert get(meta, "quota", "bucket") == "Codex"
    assert (env.logs / "dirs" / "cx-1.codex").read_text(encoding="utf-8").strip() == "gpt-6.10-sol"


def test_codex_events_reach_the_pane_format(env: Env) -> None:
    _ = sol(env)
    evs = events(env)
    tools = [e for e in evs if e.get("e") == "tool"]
    assert tools
    assert all(e.get("tool") == "Bash" and e.get("note") == "ls" for e in tools)
    assert evs[0].get("e") == "init"
    assert evs[0].get("win") == WINDOW


def test_catalog_cache_is_reused_by_default(env: Env) -> None:
    _ = sol(env)
    _ = env.run("cw", "coder", "-M", "sol", stdin="go", env={"CW_CODEX": "1", "FAKE_CATALOG": "fail"})
    assert "gpt-6.10-sol" in cxargs(env)
    assert catalog_calls(env) == 1


def test_expired_catalog_failure_uses_sol_fallback_not_stale_catalog(env: Env) -> None:
    _ = sol(env)
    assert "gpt-6.10-sol" in cxargs(env)
    _ = sol(env, CW_CODEX_MODELS_TTL="0", FAKE_CATALOG="fail")
    assert "gpt-6.2-sol" in cxargs(env)
    assert "gpt-6.10-sol" not in cxargs(env)


def test_invalid_catalog_uses_astra_fallback(env: Env) -> None:
    _ = env.run(
        "cw",
        "coder",
        "-M",
        "astra",
        stdin="go",
        env=codex_env(CW_CODEX_MODELS_TTL="0", FAKE_CATALOG="invalid"),
    )
    assert "gpt-6.2-astra" in cxargs(env)
    assert catalog_calls(env) == 1


def test_catalog_failure_uses_luna_fallback(env: Env) -> None:
    _ = env.run("cw", "scout", "-M", "luna", stdin="go", env=codex_env(CW_CODEX_MODELS_TTL="0", FAKE_CATALOG="fail"))
    assert "gpt-6-luna" in cxargs(env)
    assert catalog_calls(env) == 1


def test_model_pins_override_catalog_selection(env: Env) -> None:
    _ = sol(env, CW_CODEX_MODELS_TTL="0", CW_CODEX_SOL="pinned-sol")
    assert "pinned-sol" in cxargs(env)
    assert "gpt-6.10-sol" not in cxargs(env)


def test_ttl_zero_refreshes_the_catalog_after_a_failure(env: Env) -> None:
    _ = sol(env, CW_CODEX_MODELS_TTL="0")
    _ = sol(env, CW_CODEX_MODELS_TTL="0", FAKE_CATALOG="fail")
    assert "gpt-6.2-sol" in cxargs(env)
    _ = sol(env, CW_CODEX_MODELS_TTL="0")
    assert "gpt-6.10-sol" in cxargs(env)
    assert catalog_calls(env) == CATALOG_RUNS


def test_bare_array_catalog_resolves_versions_and_windows(env: Env) -> None:
    _ = sol(env)
    cache = env.logs / "dirs" / ".codex-models"
    models = cast("Json", json.loads(cache.read_text(encoding="utf-8")))["models"]
    write(cache, json.dumps(models))
    _ = sol(env, FAKE_CATALOG="fail", CW_CODEX_TTL="60")
    assert "gpt-6.10-sol" in cxargs(env)
    assert events(env)[0].get("win") == WINDOW
    assert catalog_calls(env) == 1


def test_reasoning_summary_becomes_a_note_of_at_most_60_chars(env: Env) -> None:
    _ = sol(env, FAKE_THINK=THINK)
    notes = [str(e.get("note")) for e in events(env) if e.get("e") == "think"]
    assert notes
    assert notes[0].startswith("Checking the listing")
    assert len(notes[0]) <= NOTE_MAX


def test_codex_session_resumes_on_codex_with_its_model(env: Env) -> None:
    _ = sol(env)
    r = env.run("cw", "coder", "-r", "cx-1", stdin="go on", env=codex_env())
    assert r.rc == OK
    lines = cxargs(env).splitlines()
    assert "resume" in lines
    assert "cx-1" in lines
    assert "gpt-6.10-sol" in cxargs(env)


def test_resume_without_a_limits_reading_is_not_a_plan_change(env: Env) -> None:
    _ = sol(env)
    assert catalog_calls(env) == 1
    r = env.run("cw", "coder", "-r", "cx-1", stdin="go on", env={"CW_CODEX": "1"})
    assert r.rc == OK
    assert "resume" in cxargs(env).splitlines()
    assert catalog_calls(env) == 1


@pytest.mark.cmd("cwcodex")
def test_cwcodex_prints_the_limits_as_one_json_line(env: Env) -> None:
    r = env.run("cwcodex", env={"FAKE_USED": "20", "FAKE_PLAN": "pro"})
    assert r.rc == OK
    assert json.loads(r.out) == {"five": 20, "week": 3, "plan": "pro"}


@pytest.mark.cmd("cwcodex")
def test_cwcodex_error_reply_exits_non_zero(env: Env) -> None:
    r = env.run("cwcodex", env={"FAKE_USED": "error"})
    assert r.rc not in (OK, USAGE)
    assert r.out == ""


def test_codex_scout_defaults_to_luna_read_only_and_web_flag_turns_web_on(env: Env) -> None:
    deny = {
        "CW_CODEX_DENY": f"{env.root}/private:{env.vars['HOME']}/.ssh",
        "CW_CODEX_DENY_GLOBS": "**/secret.json:**/.env",
    }
    _ = env.run("cw", "scout", "-w", stdin="x", env=codex_env(**deny))
    text = cxargs(env)
    assert "gpt-6-luna" in text
    assert 'permissions.cw.extends=":read-only"' in text
    assert 'web_search="live"' in text


def test_codex_env_denies_add_to_defaults_without_duplicate_keys(env: Env) -> None:
    deny = {
        "CW_CODEX_DENY": f"{env.root}/private:{env.vars['HOME']}/.ssh",
        "CW_CODEX_DENY_GLOBS": "**/secret.json:**/.env",
    }
    _ = env.run("cw", "scout", "-w", stdin="x", env=codex_env(**deny))
    assert_default_denies(env)
    text = cxargs(env)
    assert f'"{env.root}/private"="deny"' in text
    assert '"**/secret.json"="deny"' in text
    assert text.count(f'"{env.vars["HOME"]}/.ssh"="deny"') == 1
    assert text.count('"**/.env"="deny"') == 1


def test_cw_deny_and_codex_only_deny_reach_the_codex_config(env: Env) -> None:
    extra = {
        "CW_DENY": f"{env.root}/shared",
        "CW_DENY_GLOBS": "**/shared.json",
        "CW_CODEX_ONLY_DENY": f"{env.root}/cxonly",
    }
    _ = env.run("cw", "scout", stdin="x", env=codex_env(**extra))
    assert_default_denies(env)
    text = cxargs(env)
    assert f'"{env.root}/shared"="deny"' in text
    assert '"**/shared.json"="deny"' in text
    assert f'"{env.root}/cxonly"="deny"' in text


def test_claude_settings_deny_ssh_and_cw_deny_paths_even_with_a(env: Env) -> None:
    extra = {
        "CW_DENY": f"{env.root}/shared",
        "CW_DENY_GLOBS": "**/shared.json",
        "CW_CODEX_DENY": f"{env.root}/cxold",
        "CW_CODEX_ONLY_DENY": f"{env.root}/cxonly",
    }
    _ = env.run("cw", "coder", "-a", "Read(~/.ssh/config)", stdin="x", env=extra)
    deny = string_list(get(settings(env), "permissions", "deny"))
    for want in (
        "Read(~/.ssh/**)",
        "Write(~/.ssh/**)",
        f"Read(/{env.root}/shared/**)",
        "Read(**/.env)",
        "Read(**/shared.json)",
    ):
        assert want in deny
    joined = "\n".join(env.args())
    assert "cxonly" not in joined
    assert "cxold" not in joined


def test_claude_sandbox_denies_reads_and_grants_excluded_commands(env: Env) -> None:
    sbx = env.root / "sbx"
    (sbx / "a" / "node_modules").mkdir(parents=True)
    for f in ("fake.secret", "a/fake.secret", "a/node_modules/fake.secret", "ok.txt"):
        write(sbx / f, "")
    extra = {
        "CW_DENY": f"{env.root}/shared",
        "CW_DENY_GLOBS": "**/fake.secret",
        "CW_CODEX_ONLY_DENY": f"{env.root}/cxonly",
    }
    _ = env.run("cw", "coder", "-C", str(sbx), "-a", "Bash(curl -s https://x.test)", stdin="x", env=extra)
    box = get(settings(env), "sandbox")
    home = env.vars["HOME"]
    assert get(box, "enabled") is True
    assert get(box, "autoAllowBashIfSandboxed") is True
    assert get(box, "allowUnsandboxedCommands") is False
    read = string_list(get(box, "filesystem", "denyRead"))
    assert f"{home}/.ssh" in read
    assert f"{env.root}/shared" in read
    assert any(p.endswith("sbx/fake.secret") for p in read)
    assert any(p.endswith("a/fake.secret") for p in read)
    assert not any(re.search("node_modules|ok.txt|cxonly", p) for p in read)
    write_ok = string_list(get(box, "filesystem", "allowWrite"))
    assert TMP in write_ok
    assert f"{home}/Library/Caches" in write_ok
    excluded = string_list(get(box, "excludedCommands"))
    assert excluded[0] == "curl -s https://x.test"
    assert "swift test *" in excluded
    assert "PERMISSION: Bash(<exact command>)" in "\n".join(env.args())


def test_a_keeps_the_run_on_claude(env: Env) -> None:
    _ = env.run("cw", "coder", "-a", "Bash(ls)", stdin="x", env=codex_env())
    assert "sonnet" in env.args()
    assert cxargs(env) == ""


def test_a_keeps_ask_rules_that_only_share_a_bare_prefix(env: Env) -> None:
    _ = env.run("cw", "coder", "-a", "Bash(kill-port.sh 3000)", "-a", "Bash(shasum x)", stdin="x")
    ask = string_list(get(settings(env), "permissions", "ask"))
    assert "Bash(kill *)" in ask
    assert "Bash(sh)" in ask


def test_a_kill_123_drops_the_kill_ask_rule(env: Env) -> None:
    _ = env.run("cw", "coder", "-a", "Bash(kill 123)", stdin="x")
    ask = string_list(get(settings(env), "permissions", "ask"))
    assert ask
    assert "Bash(kill *)" not in ask


@pytest.mark.bash_only(LEGACY)
def test_codex_tiers_off_sol_falls_back_to_sonnet(env: Env) -> None:
    r = env.run("cw", "coder", "-M", "sol", stdin="x", env={"CW_CODEX": "0"})
    assert "sonnet" in env.args()
    assert "codex tiers are off" in r.err


@pytest.mark.bash_only(LEGACY)
def test_limit_at_codex_max_scout_falls_back_to_haiku(env: Env) -> None:
    r = env.run("cw", "scout", stdin="x", env=codex_env(FAKE_USED="95"))
    assert "haiku" in env.args()
    assert "Codex limit at 95% used" in r.err


@pytest.mark.bash_only(LEGACY)
def test_limit_mid_run_without_changes_reruns_on_claude(env: Env) -> None:
    r = sol(env, stdin="x", FAKE_CX="limit")
    assert "sonnet" in env.args()
    assert "rerunning on Claude" in r.err
    assert r.rc == OK


@pytest.mark.bash_only(LEGACY)
def test_model_the_plan_rejects_without_changes_reruns_on_claude(env: Env) -> None:
    r = sol(env, stdin="x", FAKE_CX="nomodel")
    assert "sonnet" in env.args()
    assert "codex stopped (model_unavailable), no file changes; rerunning on Claude" in r.err
    assert r.rc == OK


def test_limit_mid_run_with_changes_stops_for_the_lead(env: Env) -> None:
    r = sol(env, stdin="x", FAKE_CX="edit")
    assert env.args() == []
    assert r.rc != OK
    assert "usage_limit" in r.err
    assert (env.repo / "a.txt").read_text(encoding="utf-8").endswith("x\n")


def test_s_on_codex_passes_the_output_schema(env: Env) -> None:
    schema = env.root / "o.json"
    write(schema, '{"type":"object"}')
    r = env.run("cw", "scout", "-S", str(schema), stdin="x", env=codex_env(FAKE_TXT='{\\"ok\\":true}'))
    assert "--output-schema" in cxargs(env)
    assert "schema=pass" in r.err


def test_codex_coder_in_a_uv_project_syncs_first_without_sync_in_the_sandbox(env: Env) -> None:
    proj = env.root / "py"
    proj.mkdir()
    write(proj / "uv.lock", "")
    script = env.root / "uv_fake.py"
    write(
        script,
        "import os, sys\nopen(os.path.join(os.environ['FAKE'], 'uvargs'), 'w').write(' '.join(sys.argv[1:]) + '\\n')\n",
    )
    write_launcher(env.bin, "uv", script)
    _ = sol(env, "-C", str(proj), stdin="x")
    assert "sync --frozen" in env.read("uvargs")
    assert env.read("cxuv").strip() == "1"
