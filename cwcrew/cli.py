from __future__ import annotations

import difflib
import io
import os
import sys
from typing import TYPE_CHECKING

from cwcrew import board, config, shunt, testreview, wake
from cwcrew import help as help_
from cwcrew.fleet import codex_limits, cw, go, kill, ls, mark, stats, wait, wt
from cwcrew.fleet import open as open_
from cwcrew.out import err, out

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
    "cwshunt": shunt.main,
    "cwboard": board.main,
    "cwwake": wake.main,
    "cwtestreview": testreview.main,
}


def unknown_command(name: str) -> str:
    near = difflib.get_close_matches(name, COMMANDS, n=1)
    hint = f" Did you mean {near[0]}?" if near else ""
    return f"cwcrew: unknown command {name}.{hint} Commands: {', '.join(sorted(COMMANDS))}; see: cw help"


SANDBOX_OK = frozenset({"cwkill", "cwls", "cwopen", "cwstats"})
SANDBOX_FLAGS = frozenset({"-n", "--dry-run", "--hook"})


def codex_sandbox_refusal(name: str, rest: Sequence[str]) -> str | None:
    if not os.environ.get("CODEX_SANDBOX") or name in SANDBOX_OK or SANDBOX_FLAGS.intersection(rest):
        return None
    return (
        f"{name}: cannot run inside the Codex sandbox (no network, no write to the run log, no nested sandbox); "
        "rerun this command outside the sandbox (escalated permissions). Dry runs (-n) still work here."
    )


def main(argv: Sequence[str]) -> int:
    # Windows pipes default to the ANSI code page and CRLF; the contract (task text, [cw ...] lines) is UTF-8 + LF.
    for stream, newline in ((sys.stdin, None), (sys.stdout, "\n"), (sys.stderr, "\n")):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", newline=newline)
    if not argv:
        err(f"usage: python -m cwcrew <command> [args...]; commands: {', '.join(sorted(COMMANDS))}; see: cw help")
        return 2
    name, rest = argv[0], argv[1:]
    if name in ("help", *help_.HELP_FLAGS):
        return help_.help_main(rest)
    text = help_.command_help(name, rest)
    if text is not None:
        out(text)
        return 0
    entry = COMMANDS.get(name)
    refusal = unknown_command(name) if entry is None else codex_sandbox_refusal(name, rest)
    if entry is None or refusal is not None:
        err(refusal or "")
        return 2
    try:
        return entry(rest)
    except config.ConfigError as e:
        err(f"{name}: {e}")
        return 2
