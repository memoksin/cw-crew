"""cw scout/coder: role setup, tiers, resume and option errors (port of tests/cw.sh, roles section)."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, USAGE, write

if TYPE_CHECKING:
    from pathlib import Path

    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")


def newest_meta_path(env: Env) -> Path:
    metas = sorted(env.logs.glob("*-coder-*.meta"), key=lambda p: p.stat().st_mtime)
    assert metas
    return metas[-1]


def newest_meta(env: Env) -> dict[str, object]:
    return json.loads(newest_meta_path(env).read_text(encoding="utf-8"))


def test_scout_unchanged_haiku_low_read_only_40_turns(env: Env) -> None:
    r = env.run("cw", "scout", stdin="x")
    assert r.rc == OK
    args = env.args()
    for want in ("haiku", "low", "Read,Bash", "40"):
        assert want in args
    assert "<diff" not in env.prompt()


def test_coder_defaults_opus_medium_edits(env: Env) -> None:
    r = env.run("cw", "coder", stdin="x")
    assert r.rc == OK
    args = env.args()
    for want in ("opus", "medium", "Read,Edit,Write,Bash"):
        assert want in args


def test_explicit_sonnet_wins_over_the_strong_default(env: Env) -> None:
    assert env.run("cw", "coder", stdin="x").rc == OK
    assert "opus" in env.args()
    _ = env.run("cw", "coder", "-M", "sonnet", stdin="x")
    assert "sonnet" in env.args()
    assert "opus" not in env.args()


def test_a_coder_model_set_by_the_user_is_the_default(env: Env) -> None:
    assert env.run("cw", "coder", stdin="x").rc == OK
    assert "opus" in env.args()
    _ = env.run("cw", "coder", stdin="x", env={"CW_CODER_MODEL": "my-model"})
    assert "my-model" in env.args()
    assert "opus" not in env.args()


def test_tier_opus_picks_the_opus_alias(env: Env) -> None:
    _ = env.run("cw", "scout", "-M", "opus", stdin="x")
    assert "opus" in env.args()
    assert "haiku" not in env.args()


def test_resume_keeps_newest_model_with_explicit_effort(env: Env) -> None:
    _ = env.run("cw", "coder", "-M", "opus", stdin="x")
    _ = env.run("cw", "coder", "-r", "sid-1", "-e", "high", stdin="x")
    args = env.args()
    assert "--resume" in args
    assert "opus" in args
    assert "high" in args


def test_explicit_tier_wins_over_the_resumed_model(env: Env) -> None:
    _ = env.run("cw", "coder", "-M", "opus", stdin="x")
    _ = env.run("cw", "coder", "-r", "sid-1", "-M", "sonnet", stdin="x")
    args = env.args()
    assert "--resume" in args
    assert "sonnet" in args
    assert "opus" not in args


def test_auto_continue_keeps_opus_and_all_add_dirs(env: Env) -> None:
    r = env.run(
        "cw", "coder", "-M", "opus", "-D", str(env.root), "-D", str(env.repo), stdin="x", env={"FAKE_TURNS": "1"}
    )
    assert r.rc == OK
    assert "auto-continuing sid=sid-1" in r.err
    args = env.args()
    assert "opus" in args
    assert "--resume" in args
    assert args.count("--add-dir") == len({env.root, env.repo})
    assert str(env.root) in args
    assert str(env.repo) in args


def test_auto_continue_keeps_worktree_and_tier(env: Env) -> None:
    r = env.run("cw", "coder", "-W", "wtc", "-M", "opus", stdin="x", env={"FAKE_TURNS": "1"})
    assert r.rc == OK
    assert "auto-continuing" in r.err
    assert any(line.startswith("[cw WT wtc ") for line in r.err.splitlines())
    assert newest_meta(env)["wt"] == "wtc"
    args = env.args()
    assert "opus" in args
    assert "--resume" in args


def test_escalate_keeps_tier_and_bumps_effort(env: Env) -> None:
    r = env.run("cw", "coder", "-X", "-e", "low", "-M", "opus", "-T", "false", stdin="x")
    assert "escalating effort low→medium" in r.err
    args = env.args()
    assert "opus" in args
    assert "--resume" in args
    assert "medium" in args


def test_resume_finds_an_archived_run_and_reuses_its_model(env: Env) -> None:
    _ = env.run("cw", "coder", "-M", "opus", stdin="x")
    meta = newest_meta_path(env)
    js = meta.with_suffix(".json")
    archive = env.logs.parent / "logs-archive"
    archive.mkdir(exist_ok=True)
    write(archive / js.name, js.read_text(encoding="utf-8").replace('"session_id":"sid-1"', '"session_id":"sid-arch"'))
    write(archive / meta.name, meta.read_text(encoding="utf-8"))
    for f in (*env.logs.glob("*.json"), *env.logs.glob("*.meta")):
        f.unlink()
    r = env.run("cw", "coder", "-r", "sid-arch", stdin="x")
    assert r.rc == OK
    args = env.args()
    assert "opus" in args
    assert args[args.index("--resume") + 1] == "sid-arch"


def test_no_result_records_newest_init_sid_in_timeout_meta(env: Env) -> None:
    r = env.run("cw", "coder", "-C", str(env.root), stdin="x", env={"FAKE_STOP": "142"})
    assert r.rc == 142  # noqa: PLR2004 - the fake's exit code
    assert re.search(r"^\[cw coder .* rc=142 sid=sid-stop [0-9]+s log=.*\.err\]$", r.err, re.MULTILINE)
    assert (env.logs / "dirs" / "sid-stop").read_text(encoding="utf-8").strip() == str(env.root)


def test_no_json_message_goes_to_stderr_with_the_timeout_hint(env: Env) -> None:
    r = env.run("cw", "coder", "-C", str(env.root), stdin="x", env={"FAKE_STOP": "142"})
    assert r.out == ""
    assert "cw: worker produced no JSON (rc=142" in r.err
    assert "raise -t or CW_TIMEOUT" in r.err


def test_timeout_flag_must_be_a_positive_integer(env: Env) -> None:
    r = env.run("cw", "coder", "-t", "10m", stdin="x")
    assert r.rc == USAGE
    assert (
        "cw: -t takes seconds, got '10m'. Use a positive whole number, e.g. -t 600; see: cw help options"
        in r.err.splitlines()
    )


def test_tier_flag_names_the_flag_and_valid_tiers(env: Env) -> None:
    r = env.run("cw", "coder", "-M", "flash", stdin="x")
    assert r.rc == USAGE
    assert re.search(r"cw: -M takes .*haiku", r.err)
    assert env.args() == []


def test_effort_flag_names_the_flag_and_valid_levels(env: Env) -> None:
    r = env.run("cw", "coder", "-e", "turbo", stdin="x")
    assert r.rc == USAGE
    assert "cw: -e takes auto|low|medium|high" in r.err


def test_no_provider_left_prints_every_skipped_reason(env: Env) -> None:
    env.hide("codex")
    r = env.run("cw", "coder", stdin="x", env={"CW_PRIORITY": "codex:api", "CW_API_KEY": ""})
    assert r.rc == USAGE
    assert "skipped codex: " in r.err
    assert "no API key" in r.err


def test_accept_flag_marks_the_run_meta(env: Env) -> None:
    _ = env.run("cw", "coder", "-T", "true", stdin="x")
    assert newest_meta(env)["accept"] is True


def test_unknown_tier_flash_rejects_without_a_model_call(env: Env) -> None:
    r = env.run("cw", "coder", "-M", "flash", stdin="x")
    assert r.rc == USAGE
    assert "cw: -M takes " in r.err
    assert env.args() == []


def effort_of(env: Env) -> str:
    args = env.args()
    return args[args.index("--effort") + 1]


def test_role_efforts_default_to_low_low_medium(env: Env) -> None:
    got: list[str] = []
    for role in ("scout", "reviewer", "coder"):
        if role == "reviewer":
            write(env.repo / "a.txt", "changed\n")
        assert env.run("cw", role, stdin="x").rc == OK
        got.append(effort_of(env))
    assert got == ["low", "low", "medium"]


def test_role_effort_settings_set_each_role_default(env: Env) -> None:
    efforts = {"CW_SCOUT_EFFORT": "medium", "CW_REVIEWER_EFFORT": "medium", "CW_CODER_EFFORT": "high"}
    write(env.repo / "a.txt", "changed\n")
    got: list[str] = []
    for role in ("scout", "reviewer", "coder"):
        assert env.run("cw", role, stdin="x", env=efforts).rc == OK
        got.append(effort_of(env))
    assert got == ["medium", "medium", "high"]


def test_effort_flag_wins_over_the_role_setting(env: Env) -> None:
    write(env.repo / "a.txt", "changed\n")
    assert env.run("cw", "reviewer", "-e", "high", stdin="x", env={"CW_REVIEWER_EFFORT": "medium"}).rc == OK
    assert effort_of(env) == "high"


def test_resume_keeps_its_effort_over_the_role_setting(env: Env) -> None:
    assert env.run("cw", "coder", "-e", "low", stdin="x").rc == OK
    assert env.run("cw", "coder", "-r", "sid-1", stdin="x", env={"CW_CODER_EFFORT": "high"}).rc == OK
    assert "--resume" in env.args()
    assert effort_of(env) == "low"


def test_bad_role_effort_setting_is_a_config_error(env: Env) -> None:
    r = env.run("cw", "scout", stdin="x", env={"CW_SCOUT_EFFORT": "fast"})
    assert r.rc == USAGE
    assert "CW_SCOUT_EFFORT" in r.err
    assert env.args() == []
