from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from cwcrew import cli

if TYPE_CHECKING:
    from collections.abc import Sequence

USAGE, ENTRY_RC = 2, 7


def test_no_command_prints_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == USAGE
    assert "usage:" in capsys.readouterr().err


def test_unknown_command_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["cwlz"]) == USAGE
    err = capsys.readouterr().err
    assert "unknown command cwlz" in err
    assert "Did you mean cwls?" in err
    assert "cwwait" in err


def test_registered_command_gets_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def entry(argv: Sequence[str]) -> int:
        seen.append(list(argv))
        return ENTRY_RC

    monkeypatch.setitem(cli.COMMANDS, "x", entry)
    assert cli.main(["x", "a", "b"]) == ENTRY_RC
    assert seen == [["a", "b"]]


SANDBOX_CASES: list[tuple[str, list[str], bool]] = [
    # (command, args, runs) - runs=False means refused before the entry is called
    ("cw", ["coder"], False),
    ("cwgo", ["a", "coder", "--", "spec.md"], False),
    ("cwwt", ["apply", "a"], False),
    ("cwcodex", [], False),
    ("cw", ["coder", "-n"], True),
    ("cw", ["coder", "--dry-run", "--json"], True),
    ("cwgo", ["a", "coder", "-n", "--", "spec.md"], True),
    ("cwshunt", ["--hook"], True),
    ("cwtestreview", ["--hook"], True),
    ("cwkill", ["123"], True),
    ("cwls", [], True),
    ("cwopen", [], True),
    ("cwstats", [], True),
]


@pytest.mark.parametrize(("name", "args", "runs"), SANDBOX_CASES)
def test_codex_sandbox_refuses_commands_that_need_the_outside(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str, args: list[str], *, runs: bool
) -> None:
    called: list[list[str]] = []

    def entry(argv: Sequence[str]) -> int:
        called.append(list(argv))
        return ENTRY_RC

    monkeypatch.setitem(cli.COMMANDS, name, entry)
    monkeypatch.setenv("CODEX_SANDBOX", "seatbelt")
    rc = cli.main([name, *args])
    if runs:
        assert (rc, called) == (ENTRY_RC, [args])
        return
    assert (rc, called) == (USAGE, [])
    err = capsys.readouterr().err
    assert err.startswith(f"{name}: ")
    assert "Codex sandbox" in err
    assert "outside" in err  # tells the lead how to fix it
    assert "-n" in err  # and what still works inside


@pytest.mark.parametrize("value", [None, ""])
def test_no_codex_sandbox_runs_everything(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    called: list[list[str]] = []

    def entry(argv: Sequence[str]) -> int:
        called.append(list(argv))
        return ENTRY_RC

    monkeypatch.setitem(cli.COMMANDS, "cw", entry)
    if value is None:
        monkeypatch.delenv("CODEX_SANDBOX", raising=False)
    else:
        monkeypatch.setenv("CODEX_SANDBOX", value)
    assert cli.main(["cw", "coder"]) == ENTRY_RC
    assert called == [["coder"]]
