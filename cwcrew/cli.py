from __future__ import annotations

import io
import sys
from typing import TYPE_CHECKING

from cwcrew import config
from cwcrew.fleet import codex_limits, cw, go, kill, ls, mark, stats, wait, wt
from cwcrew.fleet import open as open_
from cwcrew.out import err

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

# Ported commands register here in Phase 3: name -> entry taking argv (without the command name).
COMMANDS: dict[str, Callable[[Sequence[str]], int]] = {
    "cw": cw.main,
    "cwkill": kill.main,
    "cwmark": mark.main,
    "cwstats": stats.main,
    "cwwt": wt.main,
    "cwcodex": codex_limits.main,
    "cwls": ls.main,
    "cwopen": open_.main,
    "cwwait": wait.main,
    "cwgo": go.main,
}


def main(argv: Sequence[str]) -> int:
    # Windows pipes default to the ANSI code page and CRLF; the contract (task text, [cw ...] lines) is UTF-8 + LF.
    for stream, newline in ((sys.stdin, None), (sys.stdout, "\n"), (sys.stderr, "\n")):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", newline=newline)
    if not argv:
        err(f"usage: python -m cwcrew <command> [args...]; commands: {', '.join(sorted(COMMANDS))}")
        return 2
    name, rest = argv[0], argv[1:]
    entry = COMMANDS.get(name)
    if entry is None:
        err(f"cwcrew: {name} is not ported yet")
        return 2
    try:
        return entry(rest)
    except config.ConfigError as e:
        err(f"{name}: {e}")
        return 2
