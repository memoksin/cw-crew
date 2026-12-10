from __future__ import annotations

from typing import TYPE_CHECKING

from cwcrew import cli

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest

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
