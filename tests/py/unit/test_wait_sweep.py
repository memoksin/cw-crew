"""cwwait polls `sweep` every second: reported (.seen) workers must cost no file reads."""

from pathlib import Path

import pytest

from cwcrew.fleet import open as fleet_open
from cwcrew.fleet import wait

SESSION = "lead-1"
SEEN = 25


def test_sweep_skips_seen_workers_before_reading_their_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(SEEN):
        base = tmp_path / f"w{i}"
        _ = base.with_suffix(".err").write_text("[cw coder rc=0]\n", encoding="utf-8")
        _ = base.with_suffix(".owner").write_text(SESSION, encoding="utf-8")
        _ = base.with_suffix(".seen").write_text("", encoding="utf-8")
    reads: list[Path] = []
    real = fleet_open.read_text

    def counting(path: Path) -> str:
        reads.append(path)
        return real(path)

    monkeypatch.setattr(fleet_open, "read_text", counting)

    assert wait.sweep(tmp_path, 100, SESSION) == (False, 0)
    assert reads == []
