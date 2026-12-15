from __future__ import annotations

import re
from dataclasses import fields
from typing import TYPE_CHECKING

import pytest

from cwcrew import cli
from cwcrew import help as help_
from cwcrew.config import ENV_PREFIX, Config, field_names
from cwcrew.fleet import cw

if TYPE_CHECKING:
    from pathlib import Path

WIDTH = 80
MIN_LINES, USAGE_RC = 3, 2

# options each command's parser accepts (cw's come from its OPTSTRING)
OPTIONS = {
    "cw": [f"-{c}" for c in cw.OPTSTRING if c != ":"] + ["--dry-run", "--json"],
    "cw doctor": ["--json"],
    "cwgo": ["-d", "-A"],
    "cwwait": [],
    "cwls": [],
    "cwopen": ["-x", "-q"],
    "cwwt": ["create", "path", "diff", "apply", "rm", "list", "--numstat", "--binary", "-K"],
    "cwkill": [],
    "cwmark": ["ok", "bad"],
    "cwstats": ["--days", "--export"],
    "cwcodex": [],
    "cwboard": [],
}


def argv_of(name: str) -> list[str]:
    return ["cw", "doctor", "-h"] if name == "cw doctor" else [name, "-h"]


@pytest.mark.parametrize("name", list(OPTIONS))
@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_command_help_exits_0_and_names_every_option(
    name: str, flag: str, capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CW_FLEET", str(tmp_path / "nofleet"))  # -h must not run the command
    argv = argv_of(name)
    argv[-1] = flag
    assert cli.main(argv) == 0
    text = capsys.readouterr().out
    assert text.startswith("usage: ")
    assert "exit codes" in text
    assert "see: cw help" in text
    for opt in OPTIONS[name]:
        assert opt in text, opt
    assert all(len(ln) <= WIDTH for ln in text.splitlines())


def test_every_registered_command_has_help() -> None:
    assert set(cli.COMMANDS) <= set(help_.COMMANDS)


def test_cw_role_help_is_not_a_run(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["cw", "coder", "-h"]) == 0
    assert "-M TIER" in capsys.readouterr().out


def test_cwls_help_does_not_print_the_table(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = (tmp_path / "w.err").write_text("[cw coder sonnet rc=0 1s log=x.err]\n")
    monkeypatch.setenv("CW_FLEET", str(tmp_path))
    assert cli.main(["cwls", "-h"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: cwls")
    assert "w " not in out.splitlines()[0]


def test_help_index_lists_topics(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["cw", "help"]) == 0
    out = capsys.readouterr().out
    for t in help_.TOPICS:
        assert f"  {t} " in out


@pytest.mark.parametrize("topic", list(help_.TOPICS))
def test_every_topic_renders(topic: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["cw", "help", topic]) == 0
    text = capsys.readouterr().out
    assert len(text.splitlines()) > MIN_LINES
    assert "/Users/" not in text
    assert all(len(ln) <= WIDTH for ln in text.splitlines())


def test_expected_topics() -> None:
    expected = {"roles", "options", "providers", "config", "files", "exit-codes", "safety", "fleet", "doctor"}
    assert expected <= set(help_.TOPICS)


def test_unknown_topic_is_rc_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["help", "nope"]) == USAGE_RC
    assert "no topic" in capsys.readouterr().out


def test_options_topic_names_every_cw_flag() -> None:
    text = help_.topic_text("options")
    for c in cw.OPTSTRING:
        if c != ":":
            assert f"-{c}" in text
    assert "--dry-run" in text
    assert "--json" in text


def test_config_topic_covers_every_config_field() -> None:
    text = help_.topic_text("config")
    assert set(help_.MEANING) == set(field_names(Config))
    for name in field_names(Config):
        assert f"{ENV_PREFIX + name.upper()} ({name})" in text
    assert {f.name for f in fields(Config)} - set(field_names(Config)) == {
        "priority_set",
        "project_paid",
        "lead_session",
        "profiles",
        "daily_budget",
    }


def test_config_topic_shows_defaults() -> None:
    text = help_.topic_text("config")
    assert re.search(r"CW_MAX_TURNS \(max_turns\)  default 80\n", text)
    assert "CW_MODE (mode)  default strict" in text
    assert "CW_API_KEY (api_key)  default unset" in text


def test_exit_codes_cover_every_command() -> None:
    text = help_.topic_text("exit-codes")
    for name in ("cw scout", "cwgo", "cwwait", "cwwt", "cwkill", "cwls", "cwopen", "cwmark", "cwstats", "cwcodex"):
        assert name in text


def test_unknown_command_suggests_and_lists(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["cwkil"]) == USAGE_RC
    err = capsys.readouterr().err
    assert "unknown command cwkil" in err
    assert "Did you mean cwkill?" in err
    assert "cwcodex" in err
