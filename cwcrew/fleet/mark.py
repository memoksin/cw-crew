"""cwmark: the lead's correctness verdict on a worker run, for cwstats. `cwmark NAME|SID|LOGBASE ok|bad ["note"]`."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

from cwcrew import config, contract, platform
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence

USAGE: Final = 'usage: cwmark NAME|SID|LOGBASE ok|bad ["note"]; see: cw help fleet'
MIN_ARGS, MAX_ARGS = 2, 3


def has_run(base: str) -> bool:
    return Path(f"{base}.meta").is_file() or Path(f"{base}.json").is_file()


def base_from_fleet(fleet: Path, name: str, logdir: str) -> str | None:
    """The run named by the last `log=` path in the fleet worker's `.err`, wherever it now lives."""
    try:
        text = (fleet / f"{name}.err").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = [ln for ln in text.splitlines() if "log=" in ln]
    path = contract.log_base(lines[-1]) if lines else None
    if path is None:
        return None
    for cand in (path, f"{logdir}/{path}", f"{logdir}/{Path(path).name}"):
        if has_run(cand):
            return cand
    return None


def base_from_sid(logdir: str, sid: str) -> str | None:
    """The newest `.json` (by mtime) in the log dir or its archive whose session_id is `sid`."""
    pattern = re.compile(rf'"session_id"\s*:\s*"{re.escape(sid)}"')
    files: list[tuple[int, str]] = []
    for d in (Path(logdir), Path(f"{logdir}-archive")):
        if not d.is_dir():
            continue
        files.extend(
            (-p.stat().st_mtime_ns, str(p)) for p in d.glob("*.json") if p.is_file() and not p.name.startswith(".")
        )
    for _, path in sorted(files):
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if pattern.search(text):
            return path.removesuffix(".json")
    return None


def base_from_path(logdir: str, target: str) -> str | None:
    stem = target.rsplit(".", 1)[0] if "." in target else target
    for cand in (target, stem, f"{logdir}/{target}", f"{logdir}/{stem}"):
        if has_run(cand):
            return cand
    return None


def find_base(fleet: Path, logdir: str, target: str) -> str | None:
    return base_from_fleet(fleet, target, logdir) or base_from_sid(logdir, target) or base_from_path(logdir, target)


def in_ledger(logdir: Path, name: str) -> bool:
    """A run whose files were swept but whose stats line is still in the ledger."""
    try:
        text = (logdir / contract.LEDGER).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(
        isinstance(e, contract.LedgerRun) and e.run == name for e in map(contract.parse_ledger_line, text.splitlines())
    )


def main(argv: Sequence[str]) -> int:
    if not MIN_ARGS <= len(argv) <= MAX_ARGS:
        err(USAGE)
        return 2
    target, verdict = argv[0], argv[1]
    note = argv[2] if len(argv) > MIN_ARGS else ""
    if verdict not in ("ok", "bad"):
        err(f"cwmark: verdict must be 'ok' or 'bad', got '{verdict}'. Example: cwmark {target} ok; see: cw help fleet")
        return 2
    cfg = config.current_for("CW_FLEET", "CW_LOG_DIR")
    logdir = str(config.log_dir(cfg))
    fleet = config.fleet_dir(cfg)
    base = find_base(fleet, logdir, target)
    name = Path(base).name if base else Path(target).name.rsplit(".", 1)[0]
    if base is None and not in_ledger(Path(logdir), name):
        err(
            f"cwmark: run '{target}' not found. Pass a worker NAME from `cwls`, a session id, or a log base in "
            "$CW_LOG_DIR; see: cw help files"
        )
        return 2
    if base is not None:
        body = contract.serialize_verdict(contract.Verdict(ok=verdict == "ok", note=note, t=int(time.time())))
        try:
            _ = Path(f"{base}.verdict").write_text(body, encoding="utf-8", newline="")
        except OSError:
            err(
                f"cwmark: could not write '{base}.verdict'. Check that $CW_LOG_DIR is writable, then rerun the same "
                "cwmark"
            )
            return 1
    try:
        Path(logdir).mkdir(parents=True, exist_ok=True)
        platform.append_line(
            Path(logdir) / contract.LEDGER,
            contract.serialize_ledger_mark(contract.LedgerMark(name, verdict == "ok", note)),
        )
    except OSError:
        err(
            f"cwmark: could not append to '{contract.LEDGER}'. Check that $CW_LOG_DIR is writable, then rerun the "
            "same cwmark"
        )
        return 1
    out(f"cwmark: {name} {verdict}\n")
    return 0
