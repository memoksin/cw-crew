"""cwwake --hook: the Codex Stop hook that wakes the lead when a worker it started has finished.

Codex has no background-task notification, so the lead would have to poll with `cwwait`. When the lead is about to stop
and a worker of this session ended unreported, answer {"decision":"block","reason":...}: the reason becomes the next
prompt. It never blocks twice for one worker (NAME.woke), never inside a Stop continuation (stop_hook_active), never
while workers merely run, and any error exits 0 with {} (a hook bug must not trap the lead).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from cwcrew import config, contract
from cwcrew.fleet.ls import worker_alive
from cwcrew.fleet.open import read_text
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

INFO_MAX = 300
STALE_S = 2 * 3600  # older unreported runs are left to cwwait/cwls: they predate this lead


def owned(line: str | None, sids: set[str]) -> bool:
    """The worker's .meta `session` is one of the lead's ids. No session recorded (or no log): the fleet dir, which is
    per repo and was found from the hook's cwd, is the only evidence, so the worker counts."""
    log = contract.log_base(line) if line else None
    if log is None:
        return True
    try:
        sid = contract.parse_meta(Path(f"{log}.meta").read_text(encoding="utf-8")).session
    except (OSError, contract.ContractError):
        return True
    return not sid or not sids or sid in sids


def finished(fleet: Path, sids: set[str]) -> list[tuple[str, str, Path]]:
    """Finished unreported workers of this lead as (name, status line, woke marker); running ones are skipped."""
    done: list[tuple[str, str, Path]] = []
    now = time.time()
    for f in sorted(fleet.glob("*.err")):
        base = Path(str(f).removesuffix(".err"))
        try:
            if now - f.stat().st_mtime > STALE_S:
                continue
        except OSError:
            continue
        if Path(f"{base}.seen").exists() or Path(f"{base}.woke").exists():
            continue
        text = read_text(f)
        line = contract.last_result_line(text)
        if line is None and worker_alive(base):
            continue
        if line is None:  # the worker may have written its result between the read and the liveness check
            text = read_text(f)
            line = contract.last_result_line(text)
        if not owned(line, sids):
            continue
        if line is None:
            last = text.removesuffix("\n").split("\n")[-1] if text else ""
            line = f"DIED without a result: {last}"
        done.append((base.name, line[:INFO_MAX], Path(f"{base}.woke")))
    return done


def decide(event: Mapping[str, object], env: Mapping[str, str]) -> str | None:
    """The block reason, or None when the lead may stop. Marks the reported workers."""
    if event.get("stop_hook_active"):
        return None
    cfg = config.current_for("CW_FLEET", "CW_LOG_DIR")
    fleet = config.fleet_dir(cfg, Path(str(event.get("cwd") or ".")))
    if not fleet.is_dir():
        return None
    sids = {s for s in (str(event.get("session_id") or ""), env.get("CODEX_THREAD_ID", "")) if s}
    done = finished(fleet, sids)
    if not done:
        return None
    for _name, _line, marker in done:
        _ = marker.write_text("", encoding="utf-8", newline="\n")
    names = ", ".join(n for n, _l, _m in done)
    lines = "\n".join(f"- {n}: {ln}" for n, ln, _m in done)
    return (
        f"cw worker(s) finished: {names}.\n{lines}\n"
        "Read the reports now with `cwwait` (outside the Codex sandbox; it prints each finished report and open "
        "questions, and marks them seen), then verify and continue."
    )


def hook() -> int:
    try:
        raw: object = json.loads(sys.stdin.read())
        reason = decide(cast("dict[str, object]", raw), os.environ) if isinstance(raw, dict) else None
    except (ValueError, OSError) as e:  # bad JSON, ConfigError/ContractError (ValueError), unwritable marker
        err(f"cwwake: {e}; not blocking")
        out("{}")
        return 0
    out(json.dumps({"decision": "block", "reason": reason}) if reason else "{}")
    return 0


def main(argv: Sequence[str]) -> int:
    if list(argv) == ["--hook"]:
        return hook()
    err("usage: cwwake --hook < Stop event")
    return 2
