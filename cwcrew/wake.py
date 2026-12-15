"""Codex worker notifications. PostToolUse adds context while the lead works. Stop is the last chance
to report uncollected results before a turn ends. Only cwwait consumes reports.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from cwcrew import config, contract
from cwcrew.fleet.ls import worker_alive
from cwcrew.fleet.open import read_text
from cwcrew.fleet.wait import POLL_SECONDS
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

INFO_MAX = 300
STALE_S = 2 * 3600  # older unreported runs are left to cwwait/cwls: they predate this lead
DETACHED = re.compile(r"""\bcwgo(?:\.cmd)?["']?\s+(?:-A\s+)?-d(?:\s|$)""")
STARTED = re.compile(r"started ([A-Za-z0-9._-]+) \(pid ([0-9]+)\) in ")
WATCH_SECONDS = 3600


def owner(line: str | None) -> str:
    log = contract.log_base(line) if line else None
    if log is None:
        return ""
    try:
        return contract.parse_meta(Path(f"{log}.meta").read_text(encoding="utf-8")).session
    except (OSError, contract.ContractError):
        return ""


def watch(event: Mapping[str, object], fleet: Path, sids: set[str]) -> str | None:
    """Follow only slots announced by this command. A single hook can return context once."""
    # Codex may wrap stdout in a tool result. Never use an output-supplied directory.
    pending = dict(STARTED.findall(json.dumps(event.get("tool_response"))))
    deadline = time.monotonic() + WATCH_SECONDS
    while pending and time.monotonic() < deadline:
        for name, pid in list(pending.items()):
            base = fleet / name
            if read_text(fleet / f"{name}.pid").strip() != pid:
                del pending[name]
                continue
            if (fleet / f"{name}.seen").exists() or (fleet / f"{name}.woke").exists():
                del pending[name]
                continue
            line = contract.last_result_line(read_text(fleet / f"{name}.err"))
            if line is None:
                if worker_alive(base):
                    continue
                line = contract.last_result_line(read_text(fleet / f"{name}.err"))
            if owner(line) in sids:
                return f"cw worker {name} finished. If still unreported, collect reports with cwwait."
            del pending[name]
        if pending:
            time.sleep(POLL_SECONDS)
    return None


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
        # Stop also recovers early failures with no run metadata.
        if (sid := owner(line)) and sids and sid not in sids:
            continue
        if line is None:
            last = text.removesuffix("\n").split("\n")[-1] if text else ""
            line = f"DIED without a result: {last}"
        done.append((base.name, line[:INFO_MAX], Path(f"{base}.woke")))
    return done


def decide(event: Mapping[str, object], env: Mapping[str, str]) -> dict[str, object]:
    post = event.get("hook_event_name") == "PostToolUse"
    if post:
        raw = event.get("tool_input")
        command = cast("dict[str, object]", raw).get("command") if isinstance(raw, dict) else None
        if event.get("tool_name") != "Bash" or not isinstance(command, str) or not DETACHED.search(command):
            return {}
    elif event.get("hook_event_name", "Stop") != "Stop" or event.get("stop_hook_active"):
        return {}
    cfg = config.current_for("CW_FLEET", "CW_LOG_DIR")
    fleet = config.fleet_dir(cfg, Path(str(event.get("cwd") or ".")))
    if not fleet.is_dir():
        return {}
    sids = {s for s in (str(event.get("session_id") or ""), env.get("CODEX_THREAD_ID", "")) if s}
    if post:
        message = watch(event, fleet, sids) if sids else None
        if not message:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": message}}
    return stop_response(fleet, sids)


def stop_response(fleet: Path, sids: set[str]) -> dict[str, object]:
    done = finished(fleet, sids)
    if not done:
        return {}
    for _name, _line, marker in done:
        _ = marker.write_text("", encoding="utf-8", newline="\n")
    names = ", ".join(n for n, _l, _m in done)
    lines = "\n".join(f"- {n}: {ln}" for n, ln, _m in done)
    reason = (
        f"cw worker(s) finished: {names}.\n{lines}\n"
        "Read the reports now with `cwwait` (outside the Codex sandbox; it prints each finished report and open "
        "questions, and marks them seen), then verify and continue."
    )
    return {"decision": "block", "reason": reason}


def hook() -> int:
    try:
        raw: object = json.loads(sys.stdin.read())
        response = decide(cast("dict[str, object]", raw), os.environ) if isinstance(raw, dict) else {}
    except (ValueError, OSError) as e:  # bad JSON, ConfigError/ContractError (ValueError), unwritable marker
        err(f"cwwake: {e}; not blocking")
        response = {}
    out(json.dumps(response))
    return 0


def main(argv: Sequence[str]) -> int:
    if list(argv) == ["--hook"]:
        return hook()
    err("usage: cwwake --hook < PostToolUse or Stop event")
    return 2
