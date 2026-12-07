from __future__ import annotations

import pytest

from cwcrew.fleet import kill


@pytest.mark.parametrize("text", ["1", "42", "007"])
def test_is_pid_accepts_digits(text: str) -> None:
    assert kill.is_pid(text)


@pytest.mark.parametrize("text", ["", "-1", "1a", "1 2", "\u0661", "$$"])
def test_is_pid_rejects_the_rest(text: str) -> None:
    assert not kill.is_pid(text)


@pytest.mark.parametrize(
    ("command", "want"),
    [
        ("/usr/bin/python /x/bin/cw coder task", True),
        ("bash /x/cw scout", True),
        ("/x/cw reviewer", True),
        ("/x/cw other", False),
        ("/x/cwkill 5", False),
        ("cw coder", False),
        ("/usr/bin/python3 -m cwcrew cw coder -t 60", True),
        ("python -m cwcrew cwkill 5", False),
        ("python -m cwcrew cwgo w coder", False),
        (None, False),
    ],
)
def test_is_worker_command(command: str | None, want: bool) -> None:  # noqa: FBT001
    assert kill.is_worker_command(command) is want


def test_allowed_by_prefix_is_a_whole_prefix_match() -> None:
    assert kill.allowed_by_prefix("sleep 316", ["sleep 316"])
    assert kill.allowed_by_prefix("sleep 316", ["x", "sle"])
    assert not kill.allowed_by_prefix("sleep 316", ["sXYZ", "xleep"])
    assert not kill.allowed_by_prefix("sleep 316", ["leep"])
    assert not kill.allowed_by_prefix("sleep", ["sleep 316"])
    assert not kill.allowed_by_prefix("sleep", [""])
    assert not kill.allowed_by_prefix("sleep", [])
