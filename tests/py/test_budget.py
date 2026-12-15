import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from cwcrew import budget

_CAP = 100
_RACE = """
import sys
from pathlib import Path
from cwcrew.budget import BudgetError, Ledger

ledger = Ledger(Path(sys.argv[1]), 100, 'UTC')
print('ready', flush=True)
sys.stdin.readline()
try:
    ledger.reserve(80)
except BudgetError as exc:
    print(exc)
else:
    print('reserved')
"""


def test_simultaneous_reservations(tmp_path: Path) -> None:
    command = [sys.executable, "-c", _RACE, str(tmp_path)]
    with (
        subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as first,  # noqa: S603
        subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as second,  # noqa: S603
    ):
        for child in (first, second):
            assert child.stdout is not None
            assert child.stdout.readline().strip() == "ready"
        for child in (first, second):
            assert child.stdin is not None
            _ = child.stdin.write("\n")
            child.stdin.flush()
        outcomes = [child.communicate(timeout=10)[0].strip() for child in (first, second)]
        assert first.returncode == second.returncode == 0

    assert sorted(outcomes) == ["Insufficient daily budget", "reserved"]
    assert budget.Ledger(tmp_path, _CAP, "UTC").remaining() == _CAP - 80


def test_abrupt_exit_keeps_reservation(tmp_path: Path) -> None:
    child = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-c",
            (
                "import os, sys; from pathlib import Path; from cwcrew.budget import Ledger; "
                "Ledger(Path(sys.argv[1]), 100, 'UTC').reserve(80); os._exit(7)"
            ),
            str(tmp_path),
        ],
        check=False,
        timeout=10,
    )
    exit_status = 7
    assert child.returncode == exit_status
    restarted = budget.Ledger(tmp_path, _CAP, "UTC")
    assert restarted.remaining() == _CAP - 80
    with pytest.raises(budget.BudgetError, match="Insufficient"):
        _ = restarted.reserve(21)


def test_rollover_uses_local_midnight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before_midnight = datetime(2026, 12, 16, 4, 59, tzinfo=UTC)
    now = before_midnight

    def local_now(tz: ZoneInfo) -> datetime:
        return now.astimezone(tz)

    monkeypatch.setattr(budget, "datetime", Mock(now=local_now))
    ledger = budget.Ledger(tmp_path, _CAP, "America/New_York")
    unknown = ledger.reserve(60)
    ledger.settle(unknown, None)
    pending = ledger.reserve(40)
    assert ledger.remaining() == 0
    with pytest.raises(budget.BudgetError, match="settled"):
        ledger.settle(unknown, 0)

    now = before_midnight + timedelta(minutes=1)
    restarted = budget.Ledger(tmp_path, _CAP, "America/New_York")
    assert restarted.remaining() == _CAP
    _ = restarted.reserve(_CAP)
    ledger.settle(pending, 0)
    assert restarted.remaining() == 0


def test_remaining_does_not_write(tmp_path: Path) -> None:
    directory = tmp_path / "missing"
    ledger = budget.Ledger(directory, _CAP, "UTC")
    assert ledger.remaining() == _CAP
    assert not directory.exists()

    _ = ledger.reserve(40)
    files_before = {path.name: (path.stat().st_mtime_ns, path.read_bytes()) for path in directory.iterdir()}
    assert ledger.remaining() == _CAP - 40
    assert {path.name: (path.stat().st_mtime_ns, path.read_bytes()) for path in directory.iterdir()} == files_before


def test_overage_counts_in_full(tmp_path: Path) -> None:
    ledger = budget.Ledger(tmp_path, _CAP, "UTC")
    first = ledger.reserve(40)
    second = ledger.reserve(60)
    ledger.settle(first, 80)
    assert ledger.remaining() == 0
    ledger.settle(second, 0)
    assert ledger.remaining() == _CAP - 80


@pytest.mark.parametrize("cents", [-1, True, 1.5, "1", 2**63])
def test_invalid_cents(tmp_path: Path, cents: int) -> None:
    with pytest.raises(budget.BudgetError, match="integer"):
        _ = budget.Ledger(tmp_path, cents, "UTC")
    ledger = budget.Ledger(tmp_path, _CAP, "UTC")
    with pytest.raises(budget.BudgetError, match="integer"):
        _ = ledger.reserve(cents)
    token = ledger.reserve(_CAP)
    with pytest.raises(budget.BudgetError, match="integer"):
        ledger.settle(token, cents)
    assert ledger.remaining() == 0
    ledger.settle(token, 0)
    assert ledger.remaining() == _CAP


def test_invalid_timezone_and_tokens(tmp_path: Path) -> None:
    with pytest.raises(budget.BudgetError, match="timezone"):
        _ = budget.Ledger(tmp_path, _CAP, "Invalid/Timezone")
    ledger = budget.Ledger(tmp_path, _CAP, "UTC")
    token = ledger.reserve(_CAP)
    with pytest.raises(budget.BudgetError, match="Invalid"):
        ledger.settle("", 0)
    with pytest.raises(budget.BudgetError, match="Unknown"):
        ledger.settle("0" * 32, 0)
    assert ledger.remaining() == 0
    ledger.settle(token, 0)
    with pytest.raises(budget.BudgetError, match="settled"):
        ledger.settle(token, _CAP)


def test_corrupt_database_fails_closed(tmp_path: Path) -> None:
    ledger = budget.Ledger(tmp_path, _CAP, "UTC")
    token = ledger.reserve(_CAP)
    (database,) = tmp_path.iterdir()
    _ = database.write_bytes(b"not a database")

    with pytest.raises(budget.BudgetError, match="ledger"):
        _ = ledger.remaining()
    with pytest.raises(budget.BudgetError, match="ledger"):
        _ = ledger.reserve(1)
    with pytest.raises(budget.BudgetError, match="ledger"):
        ledger.settle(token, 0)
