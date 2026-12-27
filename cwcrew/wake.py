"""Detached worker notifications. PostToolUse adds context while the lead works. Stop is the last chance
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
from cwcrew.fleet.ls import fleet_result, worker_alive
from cwcrew.fleet.open import answered, archive_of, read_text, resumes, slot_owner
from cwcrew.fleet.wait import POLL_SECONDS
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

INFO_MAX = 300
STALE_S = 2 * 3600  # older unreported runs are left to cwwait/cwls: they predate this lead
DETACHED = re.compile(r"""\bcwgo(?:\.cmd)?["']?\s+(?:-A\s+)?-d(?:\s|$)""")
STARTED = re.compile(r"started ([A-Za-z0-9._-]+) \(pid ([0-9]+)\) in ")
WATCH_SECONDS = 3600


def claim(marker: Path) -> bool:
    """Only one concurrent hook can claim a notice."""
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        return False
    return True


def question_notice(err_file: Path, line: str, log_dir: Path, session: str) -> str:
    log = contract.log_base(line)
    sid, role = contract.line_sid(line), contract.last_role(line)
    if log is None or not config.safe_session_id(sid) or role is None:
        return ""
    run = Path(log).name
    active, archived = (d / f"{run}.ask" for d in (log_dir, archive_of(log_dir)))
    if active.with_suffix(".closed").exists() or archived.with_suffix(".closed").exists():
        return ""
    ask_file = active if active.is_file() else archived
    try:
        ask = contract.parse_ask(read_text(ask_file))
    except contract.ContractError:
        return ""
    if ask.kind is not contract.AskKind.QUESTION or answered(sid, err_file, resumes(log_dir, session)):
        return ""
    if not claim(err_file.with_suffix(".question-notified")):
        return ""
    name = err_file.stem
    return (
        f"Worker {name} asks (QUESTION): {ask.text}\n"
        "Answer from the task spec, code or context if clear. Otherwise ask the user, then wait for their answer. "
        f'Resume the same worker with `cwgo -d {name}.fix {role} -r {sid} <<< "ANSWER: ..."`.'
    )


def watch(event: Mapping[str, object], fleet: Path, session: str, log_dir: Path) -> str | None:
    """Follow only slots announced by this command. A single hook can return context once."""
    # Codex may wrap stdout in a tool result. Never use an output-supplied directory.
    pending = dict(STARTED.findall(json.dumps(event.get("tool_response"))))
    deadline = time.monotonic() + WATCH_SECONDS
    while pending and time.monotonic() < deadline:
        for name, pid in list(pending.items()):
            f = fleet / f"{name}.err"
            if read_text(f.with_suffix(".pid")).strip() != pid or any(
                f.with_suffix(suffix).exists() for suffix in (".seen", ".woke", ".post-notified")
            ):
                del pending[name]
                continue
            text = read_text(f)
            line = fleet_result(f.with_suffix(""), text)
            owner = slot_owner(f, text)
            if owner in ("", session) and line is None and worker_alive(f.with_suffix("")):
                continue
            if line is None:
                text = read_text(f)
                line = fleet_result(f.with_suffix(""), text)
                owner = slot_owner(f, text)
            if line is not None and owner == session and claim(f.with_suffix(".post-notified")):
                return question_notice(f, line, log_dir, session) or (
                    f"cw worker {name} finished. If still unreported, collect reports with cwwait."
                )
            del pending[name]
        if pending:
            time.sleep(POLL_SECONDS)
    return None


def finished(fleet: Path, session: str, log_dir: Path) -> list[tuple[str, str, str]]:
    """Claim Stop notices for finished, unreported workers of this lead."""
    done: list[tuple[str, str, str]] = []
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
        line = fleet_result(f.with_suffix(""), text)
        if line is None and worker_alive(base):
            continue
        if line is None:  # the worker may have written its result between the read and the liveness check
            text = read_text(f)
            line = fleet_result(f.with_suffix(""), text)
        # Stop also recovers early failures from the owner written by cwgo before launch.
        if slot_owner(f, text) != session or not claim(f.with_suffix(".woke")):
            continue
        question = question_notice(f, line, log_dir, session) if line is not None else ""
        if line is None:
            last = text.removesuffix("\n").split("\n")[-1] if text else ""
            line = f"DIED without a result: {last}"
        done.append((base.name, line[:INFO_MAX], question))
    return done


def decide(event: Mapping[str, object], env: Mapping[str, str], *, claude: bool = False) -> dict[str, object]:
    post = event.get("hook_event_name") == "PostToolUse"
    if post:
        raw = event.get("tool_input")
        command = cast("dict[str, object]", raw).get("command") if isinstance(raw, dict) else None
        if event.get("tool_name") != "Bash" or not isinstance(command, str) or not DETACHED.search(command):
            return {}
    elif event.get("hook_event_name", "Stop") != "Stop" or event.get("stop_hook_active"):
        return {}
    cwd = Path(str(event.get("cwd") or ".")).resolve()
    sid = event.get("session_id")
    if (
        env.get("CW_WORKER")
        or event.get("agent_id")
        or not isinstance(sid, str)
        or not config.safe_session_id(sid)
        or env.get("CLAUDE_CODE_SESSION_ID" if claude else "CODEX_THREAD_ID") not in (None, "", sid)
    ):
        return {}
    # Hook processes can inherit a different lead's shell environment.
    host = {**env, "CLAUDE_CODE_SESSION_ID": sid if claude else "", "CODEX_THREAD_ID": "" if claude else sid}
    cfg = config.current_for("CW_FLEET", "CW_LOG_DIR", env=host, cwd=cwd)
    fleet = cwd / config.fleet_dir(cfg, cwd)
    if not fleet.is_dir():
        return {}
    log_dir = cwd / config.log_dir(cfg)
    if post:
        message = watch(event, fleet, cfg.lead_session, log_dir)
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": message}} if message else {}
    return stop_response(fleet, cfg.lead_session, log_dir)


def stop_response(fleet: Path, session: str, log_dir: Path) -> dict[str, object]:
    done = finished(fleet, session, log_dir)
    if not done:
        return {}
    names = ", ".join(n for n, _l, _m in done)
    lines = "\n".join(f"- {n}: {ln}" for n, ln, _m in done)
    questions = "".join(f"\n{q}\n" for _, _, q in done if q)
    reason = (
        f"cw worker(s) finished: {names}.\n{lines}\n"
        "Read the reports now with `cwwait` (it prints each finished report and open "
        "questions, and marks them seen), then verify and continue."
        f"{questions}"
    )
    return {"decision": "block", "reason": reason}


def hook(*, claude: bool) -> int:
    try:
        raw: object = json.loads(sys.stdin.read())
        response = decide(cast("dict[str, object]", raw), os.environ, claude=claude) if isinstance(raw, dict) else {}
    except (ValueError, OSError) as e:  # bad JSON, ConfigError/ContractError (ValueError), unwritable marker
        err(f"cwwake: {e}; not blocking")
        response = {}
    out(json.dumps(response))
    return 0


def main(argv: Sequence[str]) -> int:
    if list(argv) in (["--hook"], ["--hook", "--claude"]):
        return hook(claude="--claude" in argv)
    err("usage: cwwake --hook [--claude] < PostToolUse or Stop event")
    return 2
