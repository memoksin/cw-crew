"""cwkill PID...: the only way a cw worker may stop a process (port of bin/cwkill).

Allowed: a descendant of this worker's own cw process, or a process whose command starts with one of the
prefixes in CW_KILL_ALLOW. Everything else is refused (exit 3).
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING

from cwcrew import config, platform
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence

OK, FAIL, USAGE, REFUSED = 0, 1, 2, 3
# bin/cw (any path separator, quoted when the path has spaces), or the Python port
_WORKER = re.compile(r'(?:[/\\]cw"?|-m cwcrew cw) (?:coder|scout|reviewer)')
_SHOWN = 80


def is_worker_command(command: str | None) -> bool:
    """True for a cw worker process: `.../cw coder|scout|reviewer ...` or `python -m cwcrew cw coder ...`."""
    return command is not None and _WORKER.search(command) is not None


def is_pid(text: str) -> bool:
    return text != "" and text.isascii() and text.isdigit()


def allowed_by_prefix(command: str, prefixes: Sequence[str]) -> bool:
    """Whole-prefix match: the command starts with a non-empty prefix."""
    return any(p != "" and command.startswith(p) for p in prefixes)


def find_root(chain: Sequence[int]) -> int | None:
    """Nearest ancestor (chain is nearest first) that runs the cw script."""
    for pid in chain:
        if is_worker_command(platform.command_of(pid)):
            return pid
    return None


def main(argv: Sequence[str]) -> int:  # noqa: C901 - one verdict per PID, as in bash
    if not argv:
        err("usage: cwkill PID... (PIDs of processes your worker started); see: cw help safety")
        return USAGE
    me = os.getpid()
    chain = platform.ancestors(me)
    root = find_root(chain)
    if root is None:
        err(
            "cwkill: not running under a cw worker; refused. Run it from inside a cw worker, or stop the process "
            "yourself; see: cw help safety"
        )
        return REFUSED
    # Only the environment may widen the allow list: a repo's cw.json must not.
    prefixes = config.load({"CW_KILL_ALLOW": os.environ.get("CW_KILL_ALLOW", "")}, None, None).kill_allow
    own = {me, *chain}
    rc = OK
    for raw in argv:
        if not is_pid(raw):
            err(f"cwkill: {raw}: not a PID. Pass numeric PIDs, e.g. cwkill 12345; see: cw help safety")
            rc = USAGE
            continue
        pid = int(raw)
        if pid <= 1:
            err(
                f"cwkill: {raw}: refused (PID 1 or lower). Pass the PID of a process your worker started; see: cw "
                "help safety"
            )
            rc = REFUSED
            continue
        if pid in own:
            err(
                f"cwkill: {raw} is this worker itself; refused. Kill only child processes it started; see: cw help "
                "safety"
            )
            rc = REFUSED
            continue
        command = platform.command_of(pid)
        if command is None:
            err(f"cwkill: {raw}: no such process. It already ended; check the PID with `ps`")
            rc = FAIL
            continue
        ok = root in platform.ancestors(pid) or allowed_by_prefix(command, prefixes)
        if not ok:
            err(
                f"cwkill: {raw} ({command[:_SHOWN]}) was not started by this worker; refused. "
                "Ask with PERMISSION if it must stop, or add its command prefix to CW_KILL_ALLOW; see: cw help safety"
            )
            rc = REFUSED
            continue
        try:
            stopped = platform.kill(pid)
        except platform.PlatformError as e:
            err(f"cwkill: {raw}: {e}")
            rc = FAIL
            continue
        if stopped:
            out(f"cwkill: stopped {raw}\n")
        else:
            err(f"cwkill: {raw}: no such process")
            rc = FAIL
    return rc
