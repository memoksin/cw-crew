"""One worker run: spawn the provider, feed its stream, write `.jsonl`/`.events`/`.err`, time it out, keep it alive.

Rules from bin/cw: a run that hits its time limit exits TIMEOUT_RC (142); the API key never reaches the run files;
`claude -p` that does not exit EXIT_GRACE seconds after its result has its leftover tree stopped.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from cwcrew import contract, platform

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import FrameType

    from cwcrew.streams import Stream

HEARTBEAT: Final = 30.0
EXIT_GRACE: Final = 20  # seconds claude -p gets to exit after its result
SPAWN_FAILED: Final = 2
REDACTED: Final = "[api-key]"
# Nested launches inherit the parent session's vars and can hang or refuse to start.
SCRUB: Final = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_THREAD_ID",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_EXECPATH",
    "CLAUDE_PID",
    "CLAUDE_EFFORT",
)


def now_ms() -> int:
    return int(time.time() * 1000)


def _git(workdir: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str] | None:
    try:
        return platform.run(
            ["git", "-C", str(workdir), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )
    except OSError:
        return None


def git_out(workdir: Path, *args: str) -> str:
    """Stdout of a git call without its trailing newlines; "" when git fails."""
    done = _git(workdir, *args)
    return done.stdout.rstrip("\n") if done is not None and done.returncode == 0 else ""


def tree_snapshot(workdir: Path) -> str:
    """Tree object of the work dir (tracked + untracked, no ignored) via a throwaway index; "" outside git."""
    probe = _git(workdir, "rev-parse", "-q", "--git-dir")
    if probe is None or probe.returncode != 0:
        return ""
    fd, idx = tempfile.mkstemp()
    os.close(fd)
    try:
        src = git_out(workdir, "rev-parse", "--path-format=absolute", "--git-path", "index")
        if src and Path(src).is_file():
            # copy2 keeps the index mtime: a fresh one hides same-second, same-size edits from git's racy check.
            _ = shutil.copy2(src, idx)
        else:
            Path(idx).unlink()
        env = {**os.environ, "GIT_INDEX_FILE": idx}
        _ = _git(workdir, "add", "-A", env=env)
        done = _git(workdir, "write-tree", env=env)
        return done.stdout.strip() if done is not None and done.returncode == 0 else ""
    finally:
        Path(idx).unlink(missing_ok=True)


def diff_event(workdir: Path, tree0: str, tree1: str) -> contract.Event | None:
    """Lines this run changed (untracked files included), for the crew pane; None when the tree did not change."""
    if not tree0 or not tree1 or tree0 == tree1:
        return None
    add = dele = files = 0
    for row in git_out(workdir, "diff", "--numstat", tree0, tree1).splitlines():
        cols = row.split("\t", 2)
        add += int(cols[0]) if cols[0].isdigit() else 0
        dele += int(cols[1]) if len(cols) > 1 and cols[1].isdigit() else 0
        files += 1
    return contract.Event(kind="diff", t=int(time.time()) * 1000, add=add, del_=dele, files=files)


def append_event(log: Path, ev: contract.Event) -> None:
    with Path(f"{log}.events").open("a", encoding="utf-8", newline="\n") as f:
        _ = f.write(contract.serialize_event(ev) + "\n")


def scrubbed_env(base: dict[str, str], extra_unset: tuple[str, ...] = ()) -> dict[str, str]:
    """The worker's env: no parent-session vars; no cmux claude shim on PATH (it drops ANTHROPIC_API_KEY)."""
    out = {k: v for k, v in base.items() if k not in SCRUB and k not in extra_unset}
    path = out.get("PATH", "")
    out["PATH"] = os.pathsep.join(p for p in path.split(os.pathsep) if "cmux-cli-shims" not in p)
    out["CW_WORKER"] = "1"  # the shunt hook lets workers read whole files
    return out


class Heartbeat:
    """Touches RUN.hb now and every 30 s until RUN.done exists or cw exits (the pane's 'still alive')."""

    def __init__(self, log: Path) -> None:
        super().__init__()
        self._hb = Path(f"{log}.hb")
        self._done = Path(f"{log}.done")
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _loop(self) -> None:
        while not self._done.exists():
            with contextlib.suppress(OSError):
                self._hb.touch()
            if self._stop.wait(HEARTBEAT):
                return


@dataclass(frozen=True)
class Job:
    """One provider process: what to start, where, and how its output is handled."""

    argv: list[str]
    cwd: Path
    env: dict[str, str]
    stdin: str | None
    timeout: int
    redact: str | tuple[str, ...] = ""
    exit_grace: int | None = None


@dataclass(frozen=True)
class Outcome:
    rc: int
    result_line: str | None


def _redact(line: str, key: str | tuple[str, ...]) -> str:
    if isinstance(key, tuple):
        for value in key:
            line = _redact(line, value)
        return line
    if not key:
        return line
    for literal in (json.dumps(key)[1:-1], json.dumps(key, ensure_ascii=False)[1:-1], key):
        line = line.replace(literal, REDACTED)
    return line


def _result_line(line: str) -> str | None:
    """Compact form of a `"type":"result"` stream line (what `jq -c 'select(.type=="result")'` keeps)."""
    try:
        value: object = json.loads(line)
    except ValueError:
        return None
    if not isinstance(value, dict) or value.get("type") != "result":  # pyright: ignore[reportUnknownMemberType]
        return None
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


class _Watch:
    """Bound both stdout and process exit, even if a descendant inherits the pipe."""

    def __init__(self, proc: subprocess.Popen[str], log: Path, job: Job) -> None:
        super().__init__()
        self.proc = proc
        self.log = log
        self.job = job
        self.deadline = time.monotonic() + job.timeout
        self.grace = False
        self.lines: queue.Queue[str | OSError | None] = queue.Queue(maxsize=64)
        self.stopped = threading.Event()

    def saw_result(self) -> None:
        if self.job.exit_grace is not None and not self.grace:
            deadline = time.monotonic() + self.job.exit_grace
            if deadline < self.deadline:
                self.grace = True
                self.deadline = deadline

    def _read(self) -> None:
        assert self.proc.stdout is not None  # noqa: S101 - spawned with PIPE
        try:
            with self.proc.stdout as pipe:
                for line in pipe:
                    if self.stopped.is_set():
                        return
                    self.lines.put(line)
        except OSError as exc:
            self.lines.put(exc)
        else:
            self.lines.put(None)

    def stop(self) -> None:
        self.stopped.set()
        # Release a producer blocked on a full queue when the consumer stops.
        with contextlib.suppress(queue.Empty):
            _ = self.lines.get_nowait()

    def output(self) -> Iterator[str]:
        threading.Thread(target=self._read, daemon=True).start()
        while True:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            line = self.lines.get(timeout=remaining)
            if line is None:
                return
            if isinstance(line, OSError):
                raise line
            yield line

    def wait(self) -> int:
        return self.proc.wait(timeout=max(0, self.deadline - time.monotonic()))

    def expire(self) -> int:
        # Keep the POSIX leader unreaped until its private group has been signalled.
        _ = platform.kill_tree(self.proc.pid, leader=self.proc)
        rc = self.proc.wait()
        if not self.grace:
            return platform.TIMEOUT_RC
        with Path(f"{self.log}.err").open("a", encoding="utf-8", newline="\n") as f:
            _ = f.write(f"cw: stopping leftover tool processes after {self.job.exit_grace}s: {self.proc.pid}\n")
        return rc


def _feed_stdin(proc: subprocess.Popen[str], text: str) -> None:
    assert proc.stdin is not None  # noqa: S101 - spawned with PIPE
    try:
        _ = proc.stdin.write(text)
        proc.stdin.close()
    except (BrokenPipeError, OSError):
        pass  # the worker does not read its stdin (or died): nothing to deliver


def _redact_errors(proc: subprocess.Popen[str], path: Path, key: str | tuple[str, ...]) -> None:
    if proc.stderr is not None:
        with proc.stderr, path.open("a", encoding="utf-8", newline="\n") as output:
            for line in proc.stderr:
                _ = output.write(_redact(line, key))


def _start_io(proc: subprocess.Popen[str], job: Job, log: Path) -> list[threading.Thread]:
    threads: list[threading.Thread] = []
    if job.redact:
        threads.append(
            threading.Thread(target=_redact_errors, args=(proc, Path(f"{log}.err"), job.redact), daemon=True)
        )
    if job.stdin is not None:
        threads.append(threading.Thread(target=_feed_stdin, args=(proc, job.stdin), daemon=True))
    for thread in threads:
        thread.start()
    return threads


def run(job: Job, log: Path, stream: Stream) -> Outcome:
    """Run job; raw stdout to RUN.jsonl (key redacted), events to RUN.events, stderr to RUN.err."""
    events = Path(f"{log}.events")
    with Path(f"{log}.err").open("w", encoding="utf-8", newline="\n") as err_file:
        try:
            proc = platform.spawn(
                job.argv,
                cwd=job.cwd,
                env=job.env,
                stdin=subprocess.PIPE if job.stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE if job.redact else err_file,
                errors="replace",
            )
        except OSError as e:  # no work dir or no binary: like bin/cw's failed `cd` in the run's subshell
            _ = err_file.write(f"cw: {e}\n")
            for ext in ("jsonl", "events"):
                Path(f"{log}.{ext}").touch()
            return Outcome(SPAWN_FAILED, None)
    threads = _start_io(proc, job, log)
    watch = _Watch(proc, log, job)
    previous = _forward_signals(proc)
    result_line: str | None = None
    try:
        with (
            Path(f"{log}.jsonl").open("w", encoding="utf-8", newline="\n") as raw,
            events.open("w", encoding="utf-8", newline="\n") as ev,
        ):
            for line in watch.output():
                text = _redact(line, job.redact)
                _ = raw.write(text)
                raw.flush()
                body = text.rstrip("\n")
                result_line = _result_line(body) or result_line
                for e in stream.feed(body):
                    _ = ev.write(contract.serialize_event(e) + "\n")
                    ev.flush()
                    if e.kind == "result":
                        watch.saw_result()
        rc = watch.wait()
    except (queue.Empty, subprocess.TimeoutExpired):
        rc = watch.expire()
    finally:
        watch.stop()
        _restore_signals(previous)
    for thread in threads:
        thread.join(timeout=1)
    return Outcome(platform.signal_exit_code(rc), result_line)


_SIGNALS: Final = (signal.SIGTERM, signal.SIGINT)


def _forward_signals(proc: subprocess.Popen[str]) -> list[tuple[signal.Signals, object]]:
    """cw stopped (cwkill, Ctrl-C) stops its worker's tree too: the worker runs in its own process group."""

    def stop(signum: int, _frame: FrameType | None) -> None:
        _ = platform.kill_tree(proc.pid)
        raise SystemExit(128 + signum)

    previous: list[tuple[signal.Signals, object]] = []
    if threading.current_thread() is not threading.main_thread():
        return previous
    previous.extend((s, signal.signal(s, stop)) for s in _SIGNALS)
    return previous


def _restore_signals(previous: list[tuple[signal.Signals, object]]) -> None:
    for s, h in previous:
        _ = signal.signal(s, h)  # pyright: ignore[reportArgumentType]
