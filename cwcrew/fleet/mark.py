"""cwmark: the lead's correctness verdict on a worker run, for cwstats. `cwmark NAME|SID|LOGBASE ok|bad ["note"]`."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

from cwcrew import config, contract
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence

USAGE: Final = 'usage: cwmark NAME|SID|LOGBASE ok|bad ["note"]'
MIN_ARGS, MAX_ARGS = 2, 3
LOG_LINE: Final = re.compile(r".* log=(.+)\.json\]")


def has_run(base: str) -> bool:
    return Path(f"{base}.meta").is_file() or Path(f"{base}.json").is_file()


def fleet_dir(cfg: config.Config, cwd: Path, home: Path) -> Path:
    if cfg.fleet:
        return Path(cfg.fleet)
    root = config.project_root(cwd) or cwd
    return home / ".claude" / "cw-runs" / "fleet" / root.name


def base_from_fleet(fleet: Path, name: str, logdir: str) -> str | None:
    """The run named by the last `log=` path in the fleet worker's `.err`, wherever it now lives."""
    try:
        text = (fleet / f"{name}.err").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = [ln for ln in text.splitlines() if "log=" in ln]
    m = LOG_LINE.fullmatch(lines[-1]) if lines else None
    if m is None:
        return None
    path = m.group(1)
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


def main(argv: Sequence[str]) -> int:
    if not MIN_ARGS <= len(argv) <= MAX_ARGS:
        err(USAGE)
        return 2
    target, verdict = argv[0], argv[1]
    note = argv[2] if len(argv) > MIN_ARGS else ""
    if verdict not in ("ok", "bad"):
        err("cwmark: verdict must be 'ok' or 'bad'")
        return 2
    cfg = config.current_for("CW_FLEET", "CW_LOG_DIR", "CW_WAIT_REPORT")
    logdir = str(config.log_dir(cfg))
    fleet = fleet_dir(cfg, Path.cwd(), Path.home())
    base = find_base(fleet, logdir, target)
    if base is None:
        err(f"cwmark: run '{target}' not found")
        return 2
    body = contract.serialize_verdict(contract.Verdict(ok=verdict == "ok", note=note, t=int(time.time())))
    try:
        _ = Path(f"{base}.verdict").write_text(body, encoding="utf-8", newline="")
    except OSError:
        err(f"cwmark: could not write '{base}.verdict'")
        return 1
    out(f"cwmark: {Path(base).name} {verdict}\n")
    return 0
