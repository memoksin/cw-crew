"""Run another cw-crew command as a child: `python -m cwcrew <cmd>` (Windows has no shebangs; no `$0` re-exec)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"


def argv(cmd: str, *args: str) -> list[str]:
    return [sys.executable, "-m", "cwcrew", cmd, *args]


def env(base: Mapping[str, str]) -> dict[str, str]:
    """base with the package root on PYTHONPATH, so the child finds cwcrew from any work dir."""
    current = base.get("PYTHONPATH", "")
    parts = current.split(os.pathsep) if current else []
    if str(ROOT) not in parts:
        parts.insert(0, str(ROOT))
    return {**base, "PYTHONPATH": os.pathsep.join(parts)}
