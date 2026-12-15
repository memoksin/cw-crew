"""cwwait: block until a fleet worker finishes, print its report (port of bin/cwwait)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from cwcrew import config, contract, platform
from cwcrew.fleet.ls import fleet_result, worker_alive
from cwcrew.fleet.open import open_requests, read_text, visible
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence

POLL_SECONDS = 1.0
DIED_TAIL = 5
WAIT_REPORT = 6000  # report bytes shown
REFUSAL = (
    "cwwait: stdout is /dev/null; refusing (reports would be lost). Run `cwwait` in the background without "
    "redirecting stdout; see: cw help fleet"
)


def stdout_is_discarded() -> bool:
    """A character device that is not a terminal (/dev/null): reports written there would be marked seen and lost."""
    try:
        return platform.is_null_device(sys.stdout.fileno())
    except (OSError, ValueError):  # no real stdout (captured): nothing is discarded
        return False


def report_tail(path: Path, limit: int) -> str:
    with path.open("rb") as f:
        size = f.seek(0, os.SEEK_END)
        _ = f.seek(max(0, size - limit))
        return f.read().decode("utf-8", errors="replace")


def show(name: str, text: str, out_file: Path, limit: int) -> None:
    """Print one finished worker from the .err text already read (a consistent snapshot)."""
    lines = text.split("\n")
    out(f"=== FINISHED: {name}\n")
    for ln in (
        *(ln for ln in lines if ln.startswith("[cw ")),
        *(ln for ln in lines if ln.startswith("cw: turn limit")),
    ):
        out(ln + "\n")
    if out_file.is_file():
        out("--- report\n")
        out(report_tail(out_file, limit))
        out("\n")


def wait_files(files: Sequence[str], limit: int, fleet: Path) -> int:
    while True:
        for name in files:
            text = read_text(Path(name))
            if fleet_result(Path(name).with_suffix(""), text) is not None:
                path = Path(name)
                show(path.name.removesuffix(".err"), text, Path(str(path).removesuffix(".err") + ".out"), limit)
                # An explicit log outside the fleet is a read-only input.
                if path.parent.resolve() == fleet.resolve():
                    path.with_suffix(".seen").touch()
                return 0
        time.sleep(POLL_SECONDS)


def sweep(fleet: Path, limit: int, session: str = "") -> tuple[bool, int]:
    """One pass over the unreported workers: (reported any, still running)."""
    reported, running = False, 0
    for f in sorted(fleet.glob("*.err")):
        if not visible(f, session):
            continue
        base = str(f).removesuffix(".err")
        name = Path(base).name
        seen = Path(f"{base}.seen")
        if seen.exists():
            continue
        text = read_text(f)
        if fleet_result(Path(base), text) is None and worker_alive(Path(base)):
            running += 1
            continue
        if contract.last_result_line(text) is None:
            text = read_text(f)  # the worker may have written its result between the read and the liveness check
        if contract.last_result_line(text) is not None:
            show(name, text, Path(f"{base}.out"), limit)
        else:
            out(f"=== DIED without a result: {name}\n")
            out("".join(ln + "\n" for ln in text.removesuffix("\n").split("\n")[-DIED_TAIL:]) if text else "")
        seen.touch()
        reported = True
    return reported, running


def main(argv: Sequence[str]) -> int:
    if stdout_is_discarded():
        err(REFUSAL)
        return 2
    cfg = config.current_for("CW_FLEET", "CW_LOG_DIR")
    fleet = config.fleet_dir(cfg)
    if argv:
        paths = [Path(a) if a.endswith(".err") else fleet / f"{a}.err" for a in argv]
        missing = [
            str(p)
            for a, p in zip(argv, paths, strict=True)
            if not p.is_file() or not visible(p, cfg.lead_session) or (not a.endswith(".err") and p.parent != fleet)
        ]
        if missing:
            err(f"cwwait: no such worker file: {', '.join(missing)}. Pass a fleet NAME or NAME.err; see: cwls")
            return 2
        return wait_files([str(p) for p in paths], WAIT_REPORT, fleet)
    if not fleet.is_dir():
        err(
            f"cwwait: no fleet at {fleet}. Start a worker with `cwgo NAME ROLE`, or point CW_FLEET at the right dir; "
            "see: cw help fleet"
        )
        return 2
    log_dir = config.log_dir(cfg)
    while True:
        reported, running = sweep(fleet, WAIT_REPORT, cfg.lead_session)
        if reported:
            out(f"(still running: {running})\n")
            pending = open_requests(fleet, log_dir, cfg.lead_session)
            if pending:
                out("\n=== OPEN QUESTIONS / PERMISSIONS — answer before anything else:\n")
                out("\n".join(pending) + "\n")
            return 0
        if running == 0:
            out(f"fleet idle: nothing running, nothing unreported (cwls lists reported runs) ({fleet})\n")
            return 1
        time.sleep(POLL_SECONDS)
