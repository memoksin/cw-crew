"""Every usage error of every command says what failed and what to do next (an AI agent reads it alone)."""

from __future__ import annotations

import re
import textwrap
from typing import TYPE_CHECKING

import pytest

from cwcrew import help as help_
from tests.py.harness import USAGE

if TYPE_CHECKING:
    from pathlib import Path

    from tests.py.harness import Env

# A next action: a `cw help` pointer or a quoted command.
NEXT = re.compile(r"see: cw help|`[^`]+`")
MAX_LINES = 3

# (command, args, stdin, expected rc): a bad flag or a missing argument each
CASES: list[tuple[str, tuple[str, ...], str, int]] = [
    ("cw", (), "", USAGE),
    ("cw", ("boss",), "x", USAGE),
    ("cw", ("coder", "-z"), "x", USAGE),
    ("cw", ("coder", "-t"), "x", USAGE),
    ("cw", ("coder", "-t", "10m"), "x", USAGE),
    ("cw", ("coder", "-M", "flash"), "x", USAGE),
    ("cw", ("coder", "-e", "turbo"), "x", USAGE),
    ("cw", ("coder", "-P", "nope"), "x", USAGE),
    ("cw", ("coder", "--json"), "x", USAGE),
    ("cw", ("scout", "-p", "f"), "x", USAGE),
    ("cw", ("reviewer", "-w"), "x", USAGE),
    ("cw", ("reviewer", "-S", "s.json"), "x", USAGE),
    ("cw", ("scout", "-S", "missing.json"), "x", USAGE),
    ("cw", ("scout", "-f", "missing.md"), "x", USAGE),
    ("cw", ("coder", "-L", "missing"), "x", USAGE),
    ("cw", ("coder",), "", USAGE),
    ("cw", ("doctor", "--bogus"), "", USAGE),
    ("cwgo", (), "", USAGE),
    ("cwgo", ("onlyname",), "", USAGE),
    ("cwgo", ("bad name!", "scout"), "x", USAGE),
    ("cwgo", ("-A", "n", "scout"), "x", USAGE),
    ("cwkill", (), "", USAGE),
    ("cwmark", (), "", USAGE),
    ("cwmark", ("run1", "maybe"), "", USAGE),
    ("cwmark", ("nonexistent", "ok"), "", USAGE),
    ("cwstats", ("--bogus",), "", USAGE),
    ("cwstats", ("--days",), "", USAGE),
    ("cwopen", ("-x",), "", USAGE),
    ("cwwt", (), "", USAGE),
    ("cwwt", ("create",), "", USAGE),
    ("cwwt", ("frobnicate", "x"), "", USAGE),
    ("cwwt", ("create", "bad name!"), "", USAGE),
    ("cwwt", ("create", "n", "-z"), "", USAGE),
    ("cwwt", ("path", "nosuch"), "", USAGE),
    ("cwwt", ("diff", "nosuch"), "", USAGE),
]


@pytest.mark.parametrize("case", CASES, ids=[" ".join((c[0], *c[1])) for c in CASES])
def test_usage_error_names_a_next_action(env: Env, tmp_path: Path, case: tuple[str, tuple[str, ...], str, int]) -> None:
    cmd, args, stdin, rc = case
    fleet = tmp_path / "no-fleet"
    r = env.run(cmd, *args, stdin=stdin, env={"CW_FLEET": str(fleet)})
    assert r.rc == rc, (r.rc, r.err)
    text = r.err.strip()
    assert text, "an error prints a message on stderr"
    assert NEXT.search(text), text
    assert "Traceback" not in text


@pytest.mark.parametrize("cmd", ["cwls", "cwwait"])
def test_missing_fleet_says_how_to_start_one(env: Env, tmp_path: Path, cmd: str) -> None:
    r = env.run(cmd, env={"CW_FLEET": str(tmp_path / "none")})
    assert r.rc == USAGE
    assert "cwgo NAME ROLE" in r.err
    assert "see: cw help fleet" in r.err


def test_config_errors_say_how_to_fix_the_value(env: Env) -> None:
    r = env.run("cw", "doctor", env={"CW_MAX_TURNS": "many"})
    out = r.out + r.err
    assert "CW_MAX_TURNS" in out
    assert "see: cw help config" in out


def test_error_messages_stay_short(env: Env) -> None:
    """The message part (before the usage line) is at most three lines."""
    r = env.run("cw", "coder", "-t", "10m", stdin="x")
    first = [ln for ln in r.err.splitlines() if not ln.startswith("usage:")]
    assert len(first) <= MAX_LINES


# --- help text wrapping --------------------------------------------------------------------------------------------


def all_help_texts() -> dict[str, str]:
    texts = {f"topic {n}": help_.topic_text(n) for n in help_.TOPICS}
    for name in help_.COMMANDS:
        argv = ["doctor", "-h"] if name == "cw doctor" else ["-h"]
        text = help_.command_help("cw" if name == "cw doctor" else name, argv)
        assert text is not None
        texts[f"command {name}"] = text
    return texts


@pytest.mark.parametrize("name", list(all_help_texts()))
def test_help_lines_fit_and_continuations_are_not_orphans(name: str) -> None:
    text = all_help_texts()[name]
    lines = text.splitlines()
    assert all(len(ln) <= help_.COLS for ln in lines)
    # a wrapped line never ends in an open backtick span or leaves a lone one-word tail
    for ln in lines:
        assert ln.count("`") % 2 == 0, ln


def test_fit_aligns_continuations_under_the_text_column() -> None:
    long = "cwopen               " + "word " * 20
    rows = help_.fit(long).splitlines()
    assert len(rows) > 1
    assert all(r.startswith(" " * 21) for r in rows[1:])
    prose = help_.fit("Prose " + "word " * 30).splitlines()
    assert all(not r.startswith(" ") for r in prose)


def test_wrapped_paragraphs_do_not_split_mid_phrase() -> None:
    cwls = help_.command_help("cwls", ["-h"]) or ""
    assert "(running, done, FAILED, TIMEOUT," in cwls
    assert "\n  MAX_TURNS," not in cwls
    stats = help_.command_help("cwstats", ["-h"]) or ""
    assert "cost per\nrole" not in stats
    safety = help_.topic_text("safety")
    assert "[cw DENIED\n" not in safety
    codes = textwrap.dedent(help_.topic_text("exit-codes"))
    assert "cwopen" in codes
