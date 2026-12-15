"""cwls: one line per fleet worker (port of bin/cwls)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from cwcrew import config, contract, platform
from cwcrew.fleet.open import answered, closed, read_text, resumes, visible
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence

TIMEOUT_RC = 142
INFO_MAX = 80


def worker_alive(base: Path) -> bool:
    try:
        pid = contract.parse_pid(Path(f"{base}.pid").read_text(encoding="utf-8")).pid
    except (FileNotFoundError, contract.ContractError):
        return False
    return pid > 0 and platform.is_alive(pid)


def fleet_result(base: Path, text: str) -> str | None:
    line = contract.last_result_line(text)
    if line and line.startswith("[cw reviewer ") and worker_alive(base):
        return None
    return line


def finished_state(text: str, line: str, err_file: Path, resume_map: list[tuple[str, int]], log_dir: Path) -> str:
    if contract.has_rc(line, TIMEOUT_RC):
        state = "TIMEOUT"
    elif "error_max_turns" in line:
        state = "MAX_TURNS"
    elif contract.has_rc(line, 0):
        state = "done"
    else:
        state = "FAILED"
    if contract.has_line_starting(text, "[cw ASK"):
        state = "QUESTION"
    if contract.has_line_starting(text, "[cw PERM"):
        state = "PERMISSION"
    if state in ("QUESTION", "PERMISSION") and (
        answered(contract.line_sid(line), err_file, resume_map) or closed(err_file, log_dir)
    ):
        state += "(answered)"
    if "accept=FAIL" in line:
        state += ",ACCEPT_FAIL"
    return state


def describe(err_file: Path, resume_map: list[tuple[str, int]], log_dir: Path) -> tuple[str, str]:
    base = Path(str(err_file).removesuffix(".err"))
    text = read_text(err_file)
    line = fleet_result(base, text)
    if line is not None:
        return finished_state(text, line, err_file, resume_map, log_dir), contract.result_info(line)
    if worker_alive(base):
        info = f"{int(platform.age_seconds(Path(f'{base}.task')) or 0)}s"
        if contract.has_line_starting(text, "cw: turn limit"):
            info += " (auto-continued)"
        return "running", info
    last = text.removesuffix("\n").split("\n")[-1] if text else ""
    return "DIED", last[:INFO_MAX]


def main(argv: Sequence[str]) -> int:
    _ = argv
    cfg = config.current_for("CW_FLEET", "CW_LOG_DIR")
    fleet = config.fleet_dir(cfg)
    if not fleet.is_dir():
        err(
            f"cwls: no fleet at {fleet}. Start a worker with `cwgo NAME ROLE`, or point CW_FLEET at the right dir; "
            "see: cw help fleet"
        )
        return 2
    log_dir = config.log_dir(cfg)
    resume_map = resumes(log_dir, cfg.lead_session)
    for f in sorted(fleet.glob("*.err")):
        if not visible(f, cfg.lead_session):
            continue
        base = str(f).removesuffix(".err")
        state, info = describe(f, resume_map, log_dir)
        seen = " ·reported" if Path(f"{base}.seen").exists() else ""
        out(f"{f.name.removesuffix('.err'):<14} {state:<22} {info}{seen}\n")
    return 0
