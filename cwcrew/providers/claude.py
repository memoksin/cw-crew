"""Claude (and api) worker: permission rules, Claude Code's sandbox settings, the `claude -p` command line."""

from __future__ import annotations

import fnmatch
import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from cwcrew.contract import JsonValue

_RULE: Final = re.compile(r"^(?P<t>[A-Za-z]+)\((?P<p>.*)\)$", re.DOTALL)
_PRUNE: Final = ("node_modules", ".git")
FIND_DEPTH: Final = 6
# failIfUnavailable: no sandbox (native Windows, Linux without bubblewrap) stops the worker instead of
# running Bash unsandboxed; Claude Code's default is to run unsandboxed.
SANDBOX_BASE: Final = {
    "enabled": True,
    "failIfUnavailable": True,
    "autoAllowBashIfSandboxed": True,
    "allowUnsandboxedCommands": False,
}


def sandbox_base(*, enabled: bool, network: bool) -> dict[str, JsonValue]:
    """The box switches. Network off: strictAllowlist blocks every host. On: no allowlist, and no TLS termination
    (the proxy's certificate breaks HTTPS). Off: Claude Code's sandbox disabled (failIfUnavailable only counts on)."""
    if not enabled:
        return {**SANDBOX_BASE, "enabled": False}
    net: dict[str, JsonValue] = {"tlsTerminate": {"enabled": False}} if network else {"strictAllowlist": True}
    return {**SANDBOX_BASE, "network": net}


def _covers(rule: str, grant: str) -> bool:
    """True when an approved call `grant` falls under ask `rule` (same tool; prefix rule or exact match)."""
    r, g = _RULE.match(rule), _RULE.match(grant)
    if r is None or g is None or r["t"] != g["t"]:
        return False
    pattern, call = r["p"], g["p"]
    if pattern.endswith("*"):
        pre = pattern.removesuffix("*").removesuffix(" ")
        return call == pre or call.startswith(pre + " ")
    return call == pattern


def filter_ask(ask: Sequence[str], granted: Sequence[str]) -> tuple[str, ...]:
    """An ask rule beats an allow rule, so drop the ask rules a granted call falls under."""
    return tuple(r for r in ask if not any(_covers(r, g) for g in granted))


def _strip_slash(p: str) -> str:
    return p.removesuffix("/")


_DRIVE = re.compile(r"^([A-Za-z]):[\\/]?(.*)$")


def rule_path(p: str) -> str:
    """A path as Claude Code matches it: Windows `C:\\a\\b` becomes POSIX `/c/a/b`; others stay as they are."""
    m = _DRIVE.match(p)
    return f"/{m.group(1).lower()}/{m.group(2).replace(chr(92), '/')}" if m else p


def deny_rules(paths: Sequence[str], globs: Sequence[str], home: str, *, coder: bool) -> list[str]:
    """Read (and for a coder Edit/Write) rules for the deny list; `~/...` under home, `//abs` elsewhere."""
    targets: list[str] = []
    home = _strip_slash(rule_path(home))
    for p in (_strip_slash(rule_path(p)) for p in paths if p):
        r = "~" + p.removeprefix(home) if p.startswith(home + "/") else "/" + p
        targets += [r, r + "/**"]
    targets += [g for g in globs if g]
    tools = ("Read", "Edit", "Write") if coder else ("Read",)
    return sorted({f"{t}({x})" for x in targets for t in tools})


def _walk(d: Path, depth: int, names: Sequence[str]) -> Iterator[str]:
    try:
        entries = list(os.scandir(d))
    except OSError:
        return
    for e in entries:
        if e.name in _PRUNE:
            continue
        if e.is_dir(follow_symlinks=False):
            if depth + 1 < FIND_DEPTH:
                yield from _walk(Path(e.path), depth + 1, names)
        elif e.is_file(follow_symlinks=False) and any(fnmatch.fnmatchcase(e.name, n) for n in names):
            yield e.path


def secret_files(workdir: Path, globs: Sequence[str]) -> list[str]:
    """Files under workdir (6 levels, node_modules and .git skipped) matching a `**/<name>` glob."""
    names = [g.removeprefix("**/") for g in globs if g.startswith("**/") and "/" not in g.removeprefix("**/")]
    return list(_walk(workdir, 0, names)) if names else []


def sandbox_settings(  # noqa: PLR0913
    deny_read: Sequence[str],
    found: Sequence[str],
    write: Sequence[str],
    granted: Sequence[str],
    exclude: Sequence[str],
    *,
    enabled: bool = True,
    network: bool = False,
) -> dict[str, JsonValue]:
    """Claude Code's OS sandbox for Bash: deny list unreadable, writes only in the work dir + temp/caches."""
    read: list[JsonValue] = [*sorted({_strip_slash(p) for p in (*deny_read, *found) if p})]
    allow: list[JsonValue] = [*sorted({_strip_slash(p) for p in write if p})]
    excluded: list[JsonValue] = [g[5:-1] for g in granted if g.startswith("Bash(") and g.endswith(")")]
    excluded += [x for x in exclude if x]
    return {
        **sandbox_base(enabled=enabled, network=network),
        "filesystem": {"denyRead": read, "allowWrite": allow},
        "excludedCommands": excluded,
    }


def settings(ask: Sequence[str], deny: Sequence[str], sandbox: dict[str, JsonValue]) -> str:
    doc: dict[str, JsonValue] = {
        "language": "English",
        "permissions": {"ask": list(ask), "deny": list(deny)},
        "sandbox": sandbox,
    }
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False)


def argv(*, settings_file: Path, model: str, sp_file: Path, tools: str, extra: Sequence[str]) -> list[str]:
    """--safe-mode drops CLAUDE.md, skills, plugins, hooks, MCP; --system-prompt-file replaces the default prompt.

    Settings and prompt go as files: npm installs claude.cmd on Windows, and cmd.exe caps a command line at
    8191 chars and re-parses quotes, while project rules alone may be 16 KB.
    """
    return [
        "claude",
        "-p",
        "--safe-mode",
        "--settings",
        str(settings_file),
        "--model",
        model,
        "--output-format",
        "stream-json",
        "--verbose",
        "--system-prompt-file",
        str(sp_file),
        "--tools",
        tools,
        *extra,
    ]
