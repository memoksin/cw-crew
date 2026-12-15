"""Daily reservations survive restart and share a cap."""

import subprocess
import sys
from pathlib import Path

import pytest

from cwcrew import budget


def test_shared_allowance(tmp_path: Path) -> None:
    ledger = budget.Ledger(tmp_path, 100, "UTC")
    token = subprocess.check_output(  # noqa: S603
        [
            sys.executable,
            "-c",
            (
                "from cwcrew.budget import Ledger;from pathlib import Path;import sys;"
                "print(Ledger(Path(sys.argv[1]),100,'UTC').reserve(80))"
            ),
            str(tmp_path),
        ],
        text=True,
    ).strip()
    restarted = budget.Ledger(tmp_path, 100, "UTC")
    assert restarted.remaining() == 20  # noqa: PLR2004
    with pytest.raises(budget.BudgetError):
        _ = restarted.reserve(21)
    ledger.settle(token, 9)
    assert restarted.remaining() == 91  # noqa: PLR2004
