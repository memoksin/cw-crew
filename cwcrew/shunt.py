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
USAGE = "usage: cwshunt FILE < question | cwshunt --hook < PreToolUse event"
PROMPT = (
    "Answer the question about the file below. Be short and exact; cite line numbers. "
    "If the file does not hold the answer, say so.\n\nFILE: {path}\n<file>\n{body}</file>\n\nQUESTION: {question}\n"
)


# --- hook ----------------------------------------------------------------------------------------------------------


def count_lines(path: Path, cap: int) -> int:
    """Newlines, counted up to cap; 0 for a binary (NUL byte), missing or unreadable file."""
    n = 0
    try:
        with path.open("rb") as f:
            while chunk := f.read(CHUNK):
                if b"\0" in chunk:
                    return 0
                n += chunk.count(b"\n")
                if n >= cap:
                    return n
    except OSError:
        return 0
    return n


def bash_files(command: str, readers: Sequence[str]) -> list[str]:
    """Files a plain reader (cat, head ...) prints whole; a pipe or redirect sends the output elsewhere."""
    if "|" in command or ">" in command:
        return []
    files: list[str] = []
    for seg in SEGMENT.split(command):
        try:
            words = shlex.split(seg)
        except ValueError:
            continue
        if words and Path(words[0]).name in readers:
            files += [w for w in words[1:] if not w.startswith("-")]
    return files


def message(path: str, lines: int, cap: int) -> str:
    return (
        f"{path} has {lines}+ lines (cw-crew shunt: whole reads of {cap}+ lines go to a cheap reader). "
        f"Ask one narrow question: cwshunt {shlex.quote(path)} <<< 'question about this file'. "
        "To edit, Read only the section you need with offset/limit. Off: CW_SHUNT=0 before the session starts."
    )


def targets(event: Mapping[str, object], readers: Sequence[str]) -> list[str]:
    """Files the call would print whole."""
    raw = event.get("tool_input")
    if not isinstance(raw, dict):
        return []
    inp = cast("dict[str, object]", raw)
    tool = event.get("tool_name")
    if tool == "Read" and all(inp.get(k) is None for k in ("offset", "limit", "pages")):
        return [str(inp.get("file_path") or "")]
    if tool == "Bash":
        return bash_files(str(inp.get("command") or ""), readers)
    return []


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
    for p in filter(None, targets(event, cfg.shunt_readers)):
        n = count_lines(cwd / Path(p).expanduser(), cfg.shunt_min_lines)
        if n >= cfg.shunt_min_lines:
            return message(p, n, cfg.shunt_min_lines)
    return None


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
