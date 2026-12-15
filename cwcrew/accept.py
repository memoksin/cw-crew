"""Acceptance after a clean finish (-T), effort escalation (-X), and the turn-limit auto-continue rule."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from cwcrew import contract, platform
from cwcrew.out import err

if TYPE_CHECKING:
    from collections.abc import Sequence

NEXT_EFFORT: Final = {"low": "medium", "medium": "high"}
TAIL: Final = 20
ACCEPT_TMO: Final = 1800  # seconds an acceptance command (-T) may run


def output_ok(output: str, fail_re: str, who: str = "cw") -> bool:
    """False when any output line matches fail_re (a runner that exits 0 on failure); empty fail_re disables it."""
    if not fail_re:
        return True
    try:
        rx = re.compile(fail_re)
    except re.error as e:
        err(
            f"{who}: bad CW_ACCEPT_FAIL_RE: {e}. Fix the regex (Python syntax) or unset it; the run counts as "
            "accept=FAIL; see: cw help config"
        )
        return False
    return not any(rx.search(ln) for ln in output.splitlines(keepends=True))


@dataclass(frozen=True)
class Verdict:
    rc: int
    why: str  # "rc=N" or "output"

    @property
    def passed(self) -> bool:
        return self.rc == 0

    @property
    def meta(self) -> str:
        """The meta line field: ` accept=pass` or ` accept=FAIL(rc=N|output)`."""
        return " accept=pass" if self.passed else f" accept=FAIL({self.why})"


def run(  # noqa: PLR0913
    command: str, workdir: Path, out_file: Path, *, timeout: int, fail_re: str, env: dict[str, str] | None = None
) -> Verdict:
    """`bash -c command` in the worker's dir, stdout+stderr to out_file; rc 142 on timeout."""
    bash = shutil.which("bash") or "bash"
    with out_file.open("w", encoding="utf-8", newline="\n") as f:
        rc = platform.run_limited(
            [bash, "-c", command], timeout=timeout, cwd=workdir, env=env, stdout=f, stderr=subprocess.STDOUT
        )
    if rc == 0 and not output_ok(out_file.read_text(encoding="utf-8", errors="replace"), fail_re):
        return Verdict(1, "output")
    return Verdict(rc, f"rc={rc}")


def hash_files(paths: Sequence[Path]) -> dict[str, str]:
    """sha256 of every file under the paths (a dir locks all files below it): {absolute path: hex digest}."""
    found: dict[str, str] = {}
    for root in paths:
        files = sorted(f for f in root.rglob("*") if f.is_file()) if root.is_dir() else [root]
        for f in files:
            found[str(f)] = hashlib.sha256(f.read_bytes()).hexdigest()
    return found


def changed_files(baseline: dict[str, str]) -> list[str]:
    """Baseline files that are now edited or gone; files added since are not looked at."""
    bad: list[str] = []
    for name, digest in baseline.items():
        try:
            now = hashlib.sha256(Path(name).read_bytes()).hexdigest()
        except OSError:
            now = ""
        if now != digest:
            bad.append(name)
    return bad


def tail(path: Path, n: int = TAIL) -> str:
    """`tail -n` of a file, without the final newline."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    except FileNotFoundError:
        return ""
    if lines and lines[-1] == "":
        _ = lines.pop()
    return "\n".join(lines[-n:])


def next_effort(effort: str) -> str:
    """One level up (low>medium>high); "" when already high or above."""
    return NEXT_EFFORT.get(effort, "")


def made_progress(events: Sequence[contract.Event]) -> bool:
    """Auto-continue only a segment whose tool calls mostly worked: errors * 2 < (ok + error)."""
    errors = sum(1 for e in events if e.kind == "error")
    done = sum(1 for e in events if e.kind in ("ok", "error"))
    return errors * 2 < done
