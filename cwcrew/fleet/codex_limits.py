"""cwcodex: Codex plan limits as one JSON line {five, week, plan}, no model call (port of bin/cwcodex)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from typing import IO, TYPE_CHECKING

from cwcrew import contract, platform
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence

TIMEOUT_SECONDS = 15.0
NO_ANSWER = 4
NO_ANSWER_MSG = (
    "cwcodex: codex gave no limits reply. Sign in with `codex login`, then rerun `cwcodex`; see: cw help providers"
)
REQUESTS = (
    '{"id":1,"method":"initialize","params":{"clientInfo":{"name":"cw","title":"cw","version":"0"}}}\n'
    '{"method":"initialized"}\n{"id":2,"method":"account/rateLimits/read","params":{}}\n'
)
_ANSWER = re.compile(r'"id":2\b')


def read_answer(stream: IO[str], box: list[str], done: threading.Event) -> None:
    for line in stream:
        if _ANSWER.search(line):
            box.append(line)
            break
    done.set()


def ask_app_server() -> str | None:
    """The app-server's reply to the rate-limits request, or None on timeout / early exit."""
    proc = platform.spawn(
        ["codex", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
    assert proc.stdin is not None  # noqa: S101 - spawned with PIPE
    assert proc.stdout is not None  # noqa: S101 - spawned with PIPE
    box: list[str] = []
    done = threading.Event()
    reader = threading.Thread(target=read_answer, args=(proc.stdout, box, done), daemon=True)
    reader.start()
    try:
        # stdin stays open until the answer is read: app-server exits on EOF before it replies.
        _ = proc.stdin.write(REQUESTS)
        proc.stdin.flush()
        _ = done.wait(TIMEOUT_SECONDS)
    except OSError:
        pass  # app-server died before taking the requests: no answer
    finally:
        _ = platform.kill_tree(proc.pid)
        _ = proc.wait()
    return box[0] if box else None


def main(argv: Sequence[str]) -> int:
    _ = argv
    if shutil.which("codex") is None:
        err(
            "cwcodex: needs codex on PATH. Install the codex CLI and sign in, check `command -v codex`; see: cw help "
            "providers"
        )
        return 2
    reply = ask_app_server()
    if reply is None:
        err(NO_ANSWER_MSG)
        return NO_ANSWER
    try:
        limits = contract.parse_rate_limits_reply(reply)
    except contract.ContractError:
        err(NO_ANSWER_MSG)
        return NO_ANSWER
    if limits is None:
        err(NO_ANSWER_MSG)
        return NO_ANSWER
    out(json.dumps({"five": limits.five, "week": limits.week, "plan": limits.plan}, separators=(",", ":")) + "\n")
    return 0
