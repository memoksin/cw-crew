"""Shunt: the lead's whole-file read of a big file goes to a cheap reader instead of the lead's context.

`cwshunt --hook` is the PreToolUse hook: it denies the read and names `cwshunt FILE`. Spotify measured that a
delegation rule in CLAUDE.md was skipped; only a hook made it stick.
`cwshunt FILE < question` answers with a local model; a CW_LOCAL_SKIP reason, a busy machine or a failed local run
send the question to a level-1 cw scout instead.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from cwcrew import config, platform, selfcall
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

SEGMENT = re.compile(r"&&|\|\||;|\n")
COMMIT_MESSAGE = re.compile(r"""\bgit\s+commit\s+(?:-m|--message)\s+(?:'[^']*'|"[^"$`]*")""")
THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
CHUNK = 1 << 16
WIDE_LINE = 150  # bytes per line: a file with few but very long lines costs as much as a long one
MAX_SCAN = 1 << 26  # the hook must stay fast on a huge file
WRAPPERS = ("command", "builtin", "nohup", "time")
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
USAGE = "usage: cwshunt FILE < question | cwshunt --hook < PreToolUse event"
PROMPT = (
    "Answer the question about the file below. Be short and exact; cite line numbers. "
    "If the file does not hold the answer, say so.\n\nFILE: {path}\n<file>\n{body}</file>\n\nQUESTION: {question}\n"
)


# --- hook ----------------------------------------------------------------------------------------------------------


def size(path: Path, cap: int, max_bytes: int) -> tuple[int, int]:
    """(lines, bytes), counted until either limit; (0, 0) for a binary (NUL byte), missing or unreadable file."""
    lines = total = 0
    try:
        with path.open("rb") as f:
            while chunk := f.read(CHUNK):
                if b"\0" in chunk:
                    return 0, 0
                lines += chunk.count(b"\n")
                total += len(chunk)
                if lines >= cap or total >= max_bytes:
                    break
    except OSError:
        return 0, 0
    return lines, total


@dataclass(frozen=True, slots=True)
class Span:
    """The part of a file a call prints: from line `first`, at most `count` lines (None = to the end)."""

    path: str
    first: int = 1
    count: int | None = None
    from_end: bool = False

    @property
    def whole(self) -> bool:
        return self.first <= 1 and self.count is None

    def lines(self, total: int) -> int:
        left = total if self.from_end else max(total - self.first + 1, 0)
        return left if self.count is None else min(left, self.count)


def _number(text: str) -> int | None:
    return int(text) if text.isdecimal() else None


def _head_tail(tool: str, args: Sequence[str]) -> list[Span]:
    first, count, from_end = 1, 10, tool == "tail"
    files: list[str] = []
    rest = iter(args)
    for a in rest:
        value = ""
        if a in ("-n", "--lines"):
            value = next(rest, "")
        elif a.startswith(("-c", "--bytes")):
            return []  # a byte count is already a narrow read
        elif a.startswith("--lines="):
            value = a.removeprefix("--lines=")
        elif re.fullmatch(r"-n?\d+|-n\+\d+", a):
            value = a.removeprefix("-").removeprefix("n")
        elif not a.startswith("-"):
            files.append(a)
        if tool == "tail" and value.startswith("+"):
            return [
                Span(f, first=_number(value[1:]) or 1) for f in [*files, *(x for x in rest if not x.startswith("-"))]
            ]
        count = _number(value) or count
    return [Span(f, first, count, from_end) for f in files]


def _ranged(args: Sequence[str]) -> list[Span]:
    """cat, less, bat ...: whole files, but bat's -r A:B prints a range."""
    first, count = 1, None
    files: list[str] = []
    rest = iter(args)
    for a in rest:
        value = next(rest, "") if a in ("-r", "--line-range") else ""
        if a.startswith("--line-range="):
            value = a.removeprefix("--line-range=")
        if m := re.fullmatch(r"(\d*):(\d*)", value):
            first = int(m[1] or 1)
            count = int(m[2]) - first + 1 if m[2] else None
        elif not value and not a.startswith("-"):
            files.append(a)
    return [Span(f, first, count) for f in files]


def _sed(args: Sequence[str]) -> list[Span]:
    """`sed -n A,Bp` prints a range, plain sed the whole file; other -n scripts are searches and pass."""
    scripts: list[str] = []
    words: list[str] = []
    quiet = False
    rest = iter(args)
    for a in rest:
        if a in ("-e", "--expression"):
            scripts.append(next(rest, ""))
        elif a.startswith(("-i", "--in-place", "-f", "--file")):
            return []
        elif a.startswith("-"):
            quiet = quiet or a in ("-n", "--quiet", "--silent") or bool(re.fullmatch(r"-[nEr]*n[nEr]*", a))
        else:
            words.append(a)
    if not scripts:
        scripts, words = words[:1], words[1:]
    if not quiet:
        return [Span(f) for f in words]
    total, end, first = 0, False, 0
    for script in scripts:
        m = re.fullmatch(r"(\d+)(?:,(\d+|\$))?p", script.strip())
        if not m:
            return []
        first = min(first or int(m[1]), int(m[1]))
        end = end or m[2] == "$"
        total += 1 if m[2] is None or m[2] == "$" else int(m[2]) - int(m[1]) + 1
    return [Span(f, first, None if end else total) for f in words]


def bash_files(command: str, readers: Sequence[str]) -> list[Span]:
    """What plain readers (cat, head ...) print; a pipe or redirect sends the output elsewhere."""
    if "|" in command or ">" in command:
        return []
    spans: list[Span] = []
    for seg in SEGMENT.split(command):
        try:
            words = shlex.split(seg)
        except ValueError:
            continue
        while words and (words[0] in WRAPPERS or ASSIGNMENT.match(words[0])):
            words = words[1:]
        if not words or Path(words[0]).name not in readers:
            continue
        tool, args = Path(words[0]).name, words[1:]
        spans += _head_tail(tool, args) if tool in ("head", "tail") else _sed(args) if tool == "sed" else _ranged(args)
    return spans


def message(path: str, amount: str, cap: int) -> str:
    return (
        f"{path}: this call prints {amount} (cw-crew shunt: reads of {cap}+ lines go to a cheap reader). "
        f"Ask one narrow question: cwshunt {shlex.quote(path)} <<< 'question about this file'. "
        f"To edit, Read only the section you need with offset and a limit under {cap}. "
        "Off: CW_SHUNT=0 before the session starts."
    )


def targets(event: Mapping[str, object], readers: Sequence[str]) -> list[Span]:
    """The file parts the call would print."""
    raw = event.get("tool_input")
    if not isinstance(raw, dict):
        return []
    inp = cast("dict[str, object]", raw)
    tool = event.get("tool_name")
    if tool == "Read" and inp.get("pages") is None:
        first, count = inp.get("offset"), inp.get("limit")
        return [
            Span(
                str(inp.get("file_path") or ""),
                first if isinstance(first, int) else 1,
                count if isinstance(count, int) else None,
            )
        ]
    if tool == "Bash":
        return bash_files(str(inp.get("command") or ""), readers)
    return []


def too_big(spans: Sequence[Span], cwd: Path, cap: int) -> str | None:
    """The deny reason for the first span that prints cap+ lines, or a whole file of very long lines."""
    for span in spans:
        if not span.path:
            continue
        # a later start needs the lines before it counted too
        max_bytes = cap * WIDE_LINE if span.whole else MAX_SCAN
        total, data = size(cwd / Path(span.path).expanduser(), cap + span.first - 1, max_bytes)
        n = span.lines(total)
        if n >= cap:
            return message(span.path, f"{n}+ lines", cap)
        if span.whole and data >= cap * WIDE_LINE:
            return message(span.path, f"{data // 1000}+ KB", cap)
    return None


def decide(event: Mapping[str, object], env: Mapping[str, str], home: Path | None = None) -> str | None:
    """The deny reason, or None when the call may run. Raises ConfigError on a bad setting."""
    raw = event.get("tool_input")
    if isinstance(raw, dict):
        inp = cast("dict[str, object]", raw)
        tool = event.get("tool_name")
        command = str(inp.get("command", ""))
        if tool == "Bash" and config.SETTINGS_REFERENCE.search(COMMIT_MESSAGE.sub("", command)):
            return config.PRIVATE_SETTINGS
        if tool in ("Read", "Grep"):
            path = Path(str(inp.get("file_path") or inp.get("path") or ""))
            if config.is_settings_file(Path(str(event.get("cwd") or ".")) / path):
                return config.PRIVATE_SETTINGS
    if env.get("CW_WORKER"):
        return None  # workers must read files; denying them would send the read in a loop
    cwd = Path(str(event.get("cwd") or "."))
    cfg = config.current(env, cwd, home)
    if not cfg.shunt:
        return None
    return too_big(targets(event, cfg.shunt_readers), cwd, cfg.shunt_min_lines)


def hook() -> int:
    try:
        event: object = json.loads(sys.stdin.read())
        reason = decide(cast("dict[str, object]", event), os.environ) if isinstance(event, dict) else None
    except ValueError as e:  # bad JSON or ConfigError
        # exit 1 is a non-blocking hook error; exit 2 would block every Read and Bash call
        err(f"cwshunt: {e}")
        return 1
    if reason:
        decision = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
        out(json.dumps({"hookSpecificOutput": decision}))
    return 0


# --- routing -------------------------------------------------------------------------------------------------------


def skip_reason(cmd: str) -> str:
    """First stdout line of the user's CW_LOCAL_SKIP command (e.g. a game check); '' = go local."""
    if not cmd.strip():
        return ""
    try:
        r = platform.run(platform.split_command(cmd), capture_output=True, text=True, timeout=10, check=False)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        err(f"cwshunt: CW_LOCAL_SKIP did not run ({e}); judging by load alone")
        return ""
    return (r.stdout.strip().splitlines() or [""])[0]


def too_busy(load1: float, cores: int, pressure: int, max_pct: int) -> str | None:
    """Pressure is macOS kern.memorystatus_vm_pressure_level: 1 normal, 2 warn, 4 critical."""
    if pressure >= 2:  # noqa: PLR2004 - the kernel's warn level
        return f"memory pressure level {pressure}"
    if load1 * 100 >= max_pct * cores:
        return f"load {load1:.1f} on {cores} cores"
    return None


def busy(cfg: config.Config) -> str | None:
    if sys.platform == "win32":  # pragma: no cover - no load average on Windows
        return None
    try:
        load1 = os.getloadavg()[0]
    except OSError:
        return None
    pressure = 1
    if sys.platform == "darwin":
        try:
            r = platform.run(
                ["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True, text=True, check=False
            )
            pressure = int(r.stdout.strip() or 1)
        except (OSError, ValueError):
            pressure = 1  # unknown pressure: judge by load alone
    return too_busy(load1, os.cpu_count() or 1, pressure, cfg.local_max_load)


def run_local(cmd: str, prompt: str, timeout: int) -> tuple[str | None, str]:
    """(answer, '') or (None, why it failed). Offline: the local run never downloads a model."""
    env = {**os.environ, "HF_HUB_OFFLINE": "1"}
    pipe = subprocess.PIPE
    try:
        # own process group: a timeout stops the model too, not only a wrapper such as uvx
        proc = platform.spawn(
            platform.split_command(cmd), env=env, stdin=pipe, stdout=pipe, stderr=pipe, errors="replace"
        )
    except OSError as e:
        return None, f"local model did not start: {e}"
    try:
        stdout, stderr = proc.communicate(prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        _ = platform.kill_tree(proc.pid)
        _ = proc.communicate()
        return None, f"local model timed out after {timeout}s"
    if proc.returncode != 0:
        lines = [ln.strip() for ln in stderr.splitlines() if ln.strip() and not ln.startswith("hint:")]
        tail = lines[-1] if lines else ""  # uv ends with hints; the cause is the last line before them
        return None, f"local model failed rc={proc.returncode}: {tail}"
    answer = THINK.sub("", stdout).strip()
    return (answer, "") if answer else (None, "local model gave an empty answer")


def run_scout(path: str, question: str) -> int:
    return platform.run(
        selfcall.argv("cw", "scout", "-f", path), input=question, text=True, env=selfcall.env(os.environ), check=False
    ).returncode


def ask(path: str, question: str, cfg: config.Config) -> int:
    if config.is_settings_file(Path(path)):
        err(config.PRIVATE_SETTINGS)
        return 2
    if not cfg.local_cmd.strip():
        return run_scout(path, question)  # no local model set: the scout is the plan, not a fallback
    why = skip_reason(cfg.local_skip) or busy(cfg) or ""
    if not why:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            err(f"cwshunt: cannot read {path}: {e}")
            return 2
        body = "".join(f"{i}\t{ln}" for i, ln in enumerate(text.splitlines(keepends=True), 1))
        t0 = time.monotonic()
        answer, why = run_local(
            cfg.local_cmd, PROMPT.format(path=path, body=body, question=question), cfg.local_timeout
        )
        if answer is not None:
            out(answer + "\n")
            err(f"[cwshunt local secs={time.monotonic() - t0:.0f}]")
            return 0
    out(f"[cwshunt] {why}; answer from a cw scout:\n")
    return run_scout(path, question)


def main(argv: Sequence[str]) -> int:
    if list(argv) == ["--hook"]:
        return hook()
    if len(argv) != 1 or argv[0].startswith("-"):
        err(USAGE)
        return 2
    question = sys.stdin.read().strip()
    if not question:
        err(f"cwshunt: no question on stdin. {USAGE}")
        return 2
    return ask(argv[0], question, config.current())
