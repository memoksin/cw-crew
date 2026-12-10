"""cwopen: fleet workers whose QUESTION / PERMISSION is still unanswered (port of bin/cwopen)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from cwcrew import config, contract
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence

CLOSE_USAGE = "usage: cwopen -x NAME... (names from `cwopen`); see: cw help safety"
LINE_MAX = 400


def read_text(path: Path) -> str:
    """The file's text; "" when it does not exist (a worker may not have written it yet)."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def archive_of(log_dir: Path) -> Path:
    return Path(f"{log_dir}-archive")


def resumes(log_dir: Path) -> list[tuple[str, int]]:
    """(session, mtime_ns) of every `.meta` in log_dir that resumed one; non-JSON metas count for nothing."""
    found: list[tuple[str, int]] = []
    for meta in sorted(log_dir.glob("*.meta")):
        try:
            sid = contract.meta_resume(read_text(meta))
            mtime = meta.stat().st_mtime_ns
        except (contract.ContractError, FileNotFoundError):
            continue
        if sid:
            found.append((sid, mtime))
    return found


def answered(sid: str, since: Path | None, resume_map: list[tuple[str, int]]) -> bool:
    """Some run resumed `sid` after `since` was written (any time when since is None)."""
    if not sid:
        return False
    if since is None:
        return any(s == sid for s, _ in resume_map)
    try:
        floor = since.stat().st_mtime_ns
    except FileNotFoundError:
        floor = -1
    return any(s == sid and m > floor for s, m in resume_map)


def ask_of(err_file: Path) -> Path | None:
    """The run's `.ask` file, from the log= of the last worker line of its fleet `.err`."""
    last = contract.last_result_line(read_text(err_file))
    base = contract.log_base(last) if last else None
    return Path(f"{base}.ask") if base else None


def closed(err_file: Path, log_dir: Path) -> bool:
    ask = ask_of(err_file)
    return ask is not None and not ask.exists() and not (archive_of(log_dir) / ask.name).exists()


def open_requests(fleet: Path, log_dir: Path) -> list[str]:
    """One `OPEN ...` line per unanswered request in the fleet, in file-name order."""
    resume_map = resumes(log_dir)
    lines: list[str] = []
    for f in sorted(fleet.glob("*.err")):
        text = read_text(f)
        line = contract.last_request_line(text)
        if line is None:
            continue
        sid = contract.line_sid(line)
        if sid and answered(sid, f, resume_map):
            continue
        if closed(f, log_dir):
            continue
        name, role = f.name.removesuffix(".err"), contract.last_role(text) or "coder"
        lines.append(
            f'OPEN {name}: {line[:LINE_MAX]} -> resume: cwgo {name}.fix {role} -r {sid or "<sid>"} <<< "..." '
            f"| close: cwopen -x {name}"
        )
    return lines


def close_requests(fleet: Path, log_dir: Path, names: Sequence[str]) -> int:
    rc = 0
    for n in names:
        ask = ask_of(fleet / f"{n}.err")
        if ask is None:
            err(
                f"cwopen: no finished worker {n}. Names are listed by `cwls`; a running worker cannot be closed; "
                "see: cw help safety"
            )
            rc = 1
            continue
        if not ask.exists():
            ask = archive_of(log_dir) / ask.name
        if ask.exists():
            _ = ask.replace(Path(str(ask).removesuffix(".ask") + ".closed"))
            out(f"cwopen: closed {n}\n")
        else:
            out(f"cwopen: {n} has no open request\n")
    return rc


def main(argv: Sequence[str]) -> int:
    cfg = config.current_for("CW_FLEET", "CW_LOG_DIR")
    log_dir = config.log_dir(cfg)
    if argv[:1] == ["-q"]:
        sid = argv[1] if len(argv) > 1 else ""
        errf = Path(argv[2]) if len(argv) > 2 and argv[2] else None  # noqa: PLR2004
        if answered(sid, errf, resumes(log_dir)):
            return 0
        return 0 if errf is not None and closed(errf, log_dir) else 1
    fleet = config.fleet_dir(cfg)
    if argv[:1] == ["-x"]:
        if len(argv) < 2:  # noqa: PLR2004
            err(CLOSE_USAGE)
            return 2
        return close_requests(fleet, log_dir, argv[1:])
    if not fleet.is_dir():
        return 1
    lines = open_requests(fleet, log_dir)
    for line in lines:
        out(line + "\n")
    return 0 if lines else 1
