"""Provider command lines, deny rules and sandbox profiles (bin/cw's jq/perl pieces as pure functions)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

import pytest

from cwcrew import config, contract, profiles, routing
from cwcrew.providers import CODER_ASK, HARD, agy, api, claude, codex, deny_globs, deny_paths, sandbox_write
from cwcrew.providers.probe import Prober

if TYPE_CHECKING:
    from collections.abc import Callable

WINDOW, NOW = 950_000, 1000.0
TMP = "/tmp"  # noqa: S108 - a sandbox grant string, never opened


@pytest.mark.parametrize(
    ("granted", "dropped", "kept"),
    [
        (("Bash(kill 123)",), "Bash(kill *)", "Bash(sh)"),
        (("Bash(kill-port.sh 3000)", "Bash(shasum x)"), None, "Bash(kill *)"),
        (("Bash(sh)",), "Bash(sh)", "Bash(kill *)"),
        (("Edit(~/.claude/x)",), None, "Edit(~/.claude/**)"),
        (("Bash(git checkout main)",), "Bash(git checkout *)", "Bash(git restore *)"),
        (("WebFetch",), None, "Bash(sh)"),
    ],
)
def test_filter_ask(granted: tuple[str, ...], dropped: str | None, kept: str) -> None:
    out = claude.filter_ask(CODER_ASK, granted)
    assert kept in out
    if dropped is not None:
        assert dropped not in out


def test_deny_rules_home_tilde_absolute_double_slash_and_coder_tools() -> None:
    rules = claude.deny_rules(["/h/.ssh/", "/x/y", ""], ["**/.env"], "/h", coder=True)
    for want in ("Read(~/.ssh)", "Write(~/.ssh/**)", "Read(//x/y/**)", "Edit(**/.env)"):
        assert want in rules
    assert rules == sorted(set(rules))
    assert all(r.startswith("Read(") for r in claude.deny_rules(["/x"], [], "/h", coder=False))


def test_secret_files_prunes_node_modules_and_git_and_stops_at_depth_6(tmp_path: Path) -> None:
    for rel in ("a.pem", "d/a.pem", "node_modules/a.pem", ".git/a.pem", "1/2/3/4/5/a.pem", "1/2/3/4/5/6/a.pem"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        _ = p.write_text("", encoding="utf-8")
    found = sorted(Path(f).relative_to(tmp_path).as_posix() for f in claude.secret_files(tmp_path, ["**/*.pem"]))
    assert found == ["1/2/3/4/5/a.pem", "a.pem", "d/a.pem"]
    assert claude.secret_files(tmp_path, ["src/*.pem"]) == []


def test_sandbox_settings_shape() -> None:
    box = claude.sandbox_settings(["/a/", "/a"], ["/w/x.pem"], [TMP, f"{TMP}/"], ["Bash(curl x)", "Read(y)"], ["z", ""])
    assert box["filesystem"] == {"denyRead": ["/a", "/w/x.pem"], "allowWrite": [TMP]}
    assert box["excludedCommands"] == ["curl x", "z"]
    assert (box["enabled"], box["allowUnsandboxedCommands"]) == (True, False)
    doc = json.loads(claude.settings(["Bash(sh)"], ["Read(x)"], box))
    assert list(doc) == ["language", "permissions", "sandbox"]
    assert "\n" not in claude.settings(CODER_ASK, [], box)


def test_default_lists_from_config() -> None:
    cfg = config.load({"CW_DENY": f"/s{os.pathsep}**/x", "CW_SANDBOX_WRITE": "/w"}, None, None)
    h = str(Path("/h"))  # "\\h" on Windows
    assert deny_paths(cfg, Path("/h"))[0] == f"{h}/.ssh"
    assert deny_paths(cfg, Path("/h"))[-1] == "/s"
    assert deny_globs(cfg)[-1] == "**/x"
    assert "**/x" not in deny_paths(cfg, Path("/h"))
    assert "/s" not in deny_globs(cfg)
    assert sandbox_write(cfg, Path("/h"), "") == (
        TMP,
        "/private/tmp",
        TMP,
        f"{h}/Library/Caches",
        f"{h}/.cache",
        f"{h}/Library/Developer",
        f"{h}/Library/Application Support/Godot",
        "/w",
    )


def test_codex_filesystem_config_dedupes() -> None:
    text = codex.filesystem_config(["/a", "/b", "/a", ""], ["**/.env", "**/.env"])
    assert text == 'permissions.cw.filesystem={"/a"="deny","/b"="deny",":workspace_roots"={"**/.env"="deny"}}'


def test_codex_window_and_argv() -> None:
    models = contract.parse_codex_models(
        '[{"slug":"s","context_window":1000001,"effective_context_window_percent":95},{"slug":"t"}]'
    )
    assert codex.window(models, "s") == WINDOW
    assert codex.window(models, "t") == 0
    assert codex.window(None, "s") == 0
    argv = codex.argv(
        slug="s", effort="low", sp_file=Path("/l.sp"), web=False, coder=True, fs_config="fs", schema="o.json",
        resume="cx-1",
    )  # fmt: skip
    assert argv[:4] == ["codex", "exec", "resume", "cx-1"]
    assert argv[-1] == "-"
    for want in ('model_reasoning_effort="low"', 'web_search="disabled"', 'permissions.cw.extends=":workspace"'):
        assert want in argv
    assert argv[argv.index("--output-schema") + 1] == "o.json"


def test_codex_to_routing_week_defaults_to_five() -> None:
    r = codex.to_routing(contract.CodexLimits(five=20, week=None, plan="plus"))
    assert (r.five, r.week, r.plan) == (20, 20, "plus")


CKSUMS = {b"abc": 1219131554, b"": 4294967295, b"hello world\n": 3733384285}  # printf ... | cksum


def test_cksum_matches_posix() -> None:
    for data, want in CKSUMS.items():
        assert agy.cksum(data) == want


@pytest.mark.skipif(sys.platform != "darwin", reason="sandbox-exec profiles are macOS-only")
def test_agy_sandbox_profile(tmp_path: Path) -> None:
    wd = str(tmp_path.resolve())
    prof = agy.sandbox_profile([wd, "", f"{wd}/"], ["/no/such/x/"], ["**/.env", "**/*.pem", "src/*.key"], wd)
    lines = prof.splitlines()
    assert lines[:2] == ["(version 1)", "(allow default)"]
    assert lines[2] == f'(deny file-write* (require-all (require-not (subpath "{wd}"))))'
    assert lines[3] == f'(deny file-write* (subpath "{wd}/.git"))'
    assert '(subpath "/no/such/x")' in lines[4]
    assert "\\\\.env$" in lines[4]
    assert "[^/]*\\\\.pem$" in lines[4]
    assert ".key" not in lines[4]


def test_agy_deny_settings() -> None:
    scout = cast("dict[str, dict[str, list[str]]]", json.loads(agy.deny_settings(coder=False)))
    assert scout["permissions"]["deny"] == sorted(
        ["command(bash -c)", "command(sh -c)", "command(zsh -c)", "command(eval)"]
    )
    coder = json.loads(agy.deny_settings(coder=True))["permissions"]["deny"]
    for want in ("command(git push)", "command(Remove-Item)", "command(kill)", "command(rm -rf)"):
        assert want in coder
    assert "command(sh)" not in coder
    assert len(HARD) > 0


def test_agy_agent_and_put(tmp_path: Path) -> None:
    name, text = agy.agent("coder", web=True, system_prompt="sp\n")
    assert name == f"cw-coder-web-{agy.cksum(b'sp' + bytes([10]))}"
    assert "tools: [read_file, write_file, edit_file, run_command, search_web]" in text.splitlines()
    assert text.endswith("# Instructions\nsp")
    agy.put_agent(tmp_path, name, text)
    path = tmp_path / f"{name}.md"
    first = path.stat().st_mtime_ns
    agy.put_agent(tmp_path, name, text)
    assert path.stat().st_mtime_ns == first
    assert path.read_text(encoding="utf-8") == text + "\n"


def test_agy_env_unsets_git_identity() -> None:
    env = agy.env({"GIT_AUTHOR_NAME": "a", "EMAIL": "e", "KEEP": "1"}, ah=Path("/ah"), bash="/bin/bash")
    assert "GIT_AUTHOR_NAME" not in env
    assert "EMAIL" not in env
    assert (env["KEEP"], env["HOME"], env["GIT_CONFIG_COUNT"]) == ("1", str(Path("/ah")), "3")


def test_api_reading_spent_window(tmp_path: Path) -> None:
    (tmp_path / "dirs").mkdir()
    assert api.reading(tmp_path, "k", NOW).spent_until is None
    api.mark_spent(tmp_path)
    r = api.reading(tmp_path, "", NOW)
    assert not r.key_present
    assert r.spent_until is not None
    assert r.spent_until > NOW


def test_deny_rules_turn_windows_paths_into_the_posix_form_claude_matches() -> None:
    home = r"C:\Users\u"
    rules = claude.deny_rules([home + "/.ssh", r"D:\data\secret", "/x"], [], home, coder=False)
    assert rules == sorted({"Read(~/.ssh)", "Read(~/.ssh/**)", "Read(//d/data/secret)", "Read(//d/data/secret/**)",
                            "Read(//x)", "Read(//x/**)"})  # fmt: skip
    assert claude.rule_path("/usr/x") == "/usr/x"


# What every provider denied before CW_DENY_GLOBS / CW_CODEX_DENY / CW_CODEX_DENY_GLOBS were merged into it.
OLD_PATHS = (".ssh", ".aws", ".azure", ".config/gcloud", ".gnupg", ".netrc", ".config/gh")
OLD_GLOBS = (
    "**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/*.p8", "**/*.p12", "**/*.pfx",
    "**/*.crt", "**/*.cer", "**/*.der", "**/*.jks", "**/*.keystore", "**/local.properties",
)  # fmt: skip


def test_default_deny_set_is_a_superset_of_the_old_per_provider_defaults() -> None:
    cfg = config.load({}, None, None)
    home = Path("/h")
    assert {f"{home}/{p}" for p in OLD_PATHS} <= set(deny_paths(cfg, home))
    assert set(OLD_GLOBS) <= set(deny_globs(cfg))


def test_cw_deny_entries_split_into_paths_and_globs_and_only_add() -> None:
    cfg = config.load({"CW_DENY": os.pathsep.join(["/s", "**/x.json"]), "CW_CODEX_ONLY_DENY": "/c"}, None, None)
    home = Path("/h")
    assert {f"{home}/{p}" for p in OLD_PATHS} | {"/s"} <= set(deny_paths(cfg, home))
    assert set(OLD_GLOBS) | {"**/x.json"} <= set(deny_globs(cfg))
    assert "/c" not in deny_paths(cfg, home)  # Codex-only stays out of the shared list
    assert "/c" in deny_paths(cfg, home, cfg.codex_only_deny)


def test_api_spent_until_probes_only_after_the_window(tmp_path: Path) -> None:
    mark = tmp_path / ".spent"
    calls: list[bool | None] = []

    def probe(*, ok: bool | None) -> Callable[[], bool | None]:
        return lambda: calls.append(ok) or ok

    def expire() -> None:
        old = mark.stat().st_mtime - api.RETRY_SECONDS - 1
        os.utime(mark, (old, old))

    assert api.spent_until(mark, NOW, probe(ok=False)) is None
    mark.touch()
    assert api.spent_until(mark, NOW, probe(ok=False)) is not None
    assert calls == []
    expire()
    assert api.spent_until(mark, NOW, probe(ok=None)) is None
    assert mark.exists()
    assert api.spent_until(mark, NOW, probe(ok=False)) == NOW + api.RETRY_SECONDS
    expire()
    assert api.spent_until(mark, NOW, probe(ok=True)) is None
    assert not mark.exists()
    assert calls == [None, False, True]


def test_config_files_are_private_to_the_launcher(tmp_path: Path) -> None:
    cfg = config.Config()
    paths = deny_paths(cfg, tmp_path)
    assert f"{tmp_path}/.config/cw-crew/cw.json" in paths
    assert f"{tmp_path}/.claude/cw.json" in paths
    assert "**/cw.json" in deny_globs(cfg)
    assert "Read(**/cw.json)" in claude.deny_rules(paths, deny_globs(cfg), str(tmp_path), coder=False)
    assert '"**/cw.json"="deny"' in codex.filesystem_config(paths, deny_globs(cfg))


def test_credit_clock_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mark = tmp_path / ".spent"
    mark.touch()
    start = mark.stat().st_mtime
    calls: list[float] = []

    def probe() -> bool:
        calls.append(now)
        return True

    now = start + 3599
    monkeypatch.setattr("cwcrew.platform.time.time", lambda: now)
    assert api.spent_until(mark, now, probe) == start + 3600
    assert not calls
    now += 1
    assert api.spent_until(mark, now, probe) is None
    assert calls == [now]
    assert not mark.exists()


def test_chat_retries_at_one_hour_without_anthropic_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = profiles.Profile(
        "chat",
        "chat_completions",
        "https://example.test/v1",
        "env:TEST",
        {"1": "model"},
        ("tools", "stream", "sandbox"),
        {},
        allow_fallback=False,
        chat_bridge=True,
    )
    request = routing.Request(routing.Role.SCOUT, 1, (profile,))
    mark = tmp_path / "dirs" / ".spent-chat"
    mark.parent.mkdir()
    mark.touch()
    start = mark.stat().st_mtime
    monkeypatch.setattr(codex, "installed", lambda: True)
    with patch("cwcrew.platform.time.time") as clock, patch.object(api, "probe_credit") as probe:
        clock.return_value = start + 3599
        blocked = Prober(config.Config(), tmp_path, tmp_path, codex_max=100).route(request)
        assert isinstance(blocked, routing.NoProvider)
        assert blocked.skipped[0].reason == "profile quota cooldown"
        clock.return_value = start + 3600
        ready = Prober(config.Config(), tmp_path, tmp_path, codex_max=100).route(request)
        assert isinstance(ready, routing.Decision)
        assert ready.provider == profile
        probe.assert_not_called()
