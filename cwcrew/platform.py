from __future__ import annotations

import contextlib
import ctypes
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

if sys.platform == "win32":  # pragma: no cover - Windows-only stdlib module
    import msvcrt

Stream = int | IO[bytes] | IO[str] | None

_MSYS_DRIVE = re.compile(r"^/([A-Za-z])(?:/(.*))?$")
_POLL = 0.02


class PlatformError(RuntimeError):
    """An OS tool (ps, taskkill, PowerShell) failed in a way that is not 'no such process'."""


# Untyped view of subprocess.run: its overloads cannot resolve through **kw.
_subprocess_run: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run


def exe(name: str, env: Mapping[str, str] | None = None) -> str:
    """argv[0] resolved on PATH (env's, else ours), so every OS picks the same file.

    CreateProcess would look in System32 and the cwd before PATH and find only .exe (npm installs .cmd).
    Raises FileNotFoundError like subprocess does when nothing matches.
    """
    if any(sep and sep in name for sep in (os.sep, os.altsep)):
        return name
    found = shutil.which(name, path=(os.environ if env is None else env).get("PATH", os.defpath))
    if found is None:
        raise FileNotFoundError(2, f"{name}: not found on PATH")
    return found


def split_command(cmd: str) -> list[str]:
    """argv from a command-line setting: POSIX shell quoting; on Windows "..." quoting with backslashes kept."""
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        return [w[1:-1] if len(w) > 1 and w[0] == w[-1] == '"' else w for w in shlex.split(cmd, posix=False)]
    return shlex.split(cmd)


def run(argv: Sequence[str], **kw: Any) -> subprocess.CompletedProcess[Any]:  # noqa: ANN401
    """subprocess.run with argv[0] resolved by exe() and UTF-8 text. The only run in cwcrew (test_portability)."""
    if kw.get("text"):
        kw.setdefault("encoding", "utf-8")
    return _subprocess_run([exe(argv[0], kw.get("env")), *argv[1:]], **kw)


def popen(argv: Sequence[str], **kw: Any) -> subprocess.Popen[Any]:  # noqa: ANN401
    """subprocess.Popen with argv[0] resolved by exe() and UTF-8 text."""
    if kw.get("text"):
        kw.setdefault("encoding", "utf-8")
    return subprocess.Popen([exe(argv[0], kw.get("env")), *argv[1:]], **kw)  # noqa: S603


def spawn(  # noqa: PLR0913
    argv: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    stdin: Stream = None,
    stdout: Stream = None,
    stderr: Stream = None,
    errors: str = "strict",
) -> subprocess.Popen[str]:
    """Start argv as the leader of its own process group (POSIX session / Windows process group)."""
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        return popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            text=True,
            encoding="utf-8",
            errors=errors,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    return popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        text=True,
        encoding="utf-8",
        errors=errors,
        start_new_session=True,
    )


def _group_alive(pgid: int) -> bool:
    assert sys.platform != "win32"  # noqa: S101 - POSIX path of kill_tree
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # macOS: a group holding only zombies answers EPERM
        return False
    return True


def _reap(pid: int, leader: subprocess.Popen[str] | None) -> None:
    """Collect pid if it is our own exited child, so a zombie leader does not keep its group 'alive'."""
    assert sys.platform != "win32"  # noqa: S101 - POSIX path of kill_tree
    if leader is not None:
        _ = leader.poll()
        return
    with contextlib.suppress(ChildProcessError):
        _ = os.waitpid(pid, os.WNOHANG)


def taskkill_outcome(pid: int, rc: int, stderr: str, *, alive: bool) -> bool:
    """`taskkill /T` result: False if pid was not there, True once it is gone.

    A child that exits while the tree is walked makes taskkill fail ("no running instance") though the
    kill worked; only a pid that is still alive after a failure is an error.
    """
    if rc == 128:  # noqa: PLR2004 - taskkill: process not found
        return False
    if rc != 0 and alive:
        msg = f"taskkill {pid} failed: {stderr.strip()}"
        raise PlatformError(msg)
    return True


def kill_tree(pid: int, *, grace: float = 5.0, leader: subprocess.Popen[str] | None = None) -> bool:
    """Stop pid and everything it started. POSIX: TERM to the group, KILL after grace. False if nothing was there."""
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        if leader is not None and leader.poll() is not None:
            return False
        done = run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
        return taskkill_outcome(pid, done.returncode, done.stderr, alive=_win_is_alive(pid))
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    except PermissionError:  # macOS: a group holding only zombies answers EPERM
        _reap(pid, leader)
        return False
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        _reap(pid, leader)
        if not _group_alive(pid):
            return True
        time.sleep(_POLL)
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)
    _reap(pid, leader)
    return True


def _ps_row(pid: int) -> tuple[int, str] | None:
    """(parent pid, command line) of pid, or None when no such process."""
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        script = (
            f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; "
            'if ($p) { "$($p.ParentProcessId) $($p.CommandLine)" }'
        )
        done = run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        done = run(
            ["ps", "-o", "ppid=,command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
    line = done.stdout.strip()
    if not line:
        if done.returncode > 1:
            msg = f"process lookup for {pid} failed: {done.stderr.strip()}"
            raise PlatformError(msg)
        return None
    head, _, command = line.partition(" ")
    return int(head), command.strip()


def parent_pid(pid: int) -> int | None:
    row = _ps_row(pid)
    return None if row is None else row[0]


def command_of(pid: int) -> str | None:
    row = _ps_row(pid)
    return None if row is None else row[1]


def ancestors(pid: int) -> list[int]:
    """Parent, grandparent, ... of pid, stopping before pid 1 (or 0) and at any repeat."""
    chain: list[int] = []
    seen = {pid}
    current = parent_pid(pid)
    while current is not None and current > 1 and current not in seen:
        chain.append(current)
        seen.add(current)
        current = parent_pid(current)
    return chain


def kill(pid: int) -> bool:
    """Ask one process to stop (TERM; taskkill on Windows). False if it is already gone."""
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        done = run(
            ["taskkill", "/F", "/PID", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode == 128:  # noqa: PLR2004 - taskkill: process not found
            return False
        if done.returncode != 0:
            msg = f"taskkill {pid} failed: {done.stderr.strip()}"
            raise PlatformError(msg)
        return True
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    except PermissionError as e:
        msg = f"kill {pid}: {e.strerror}"
        raise PlatformError(msg) from e
    return True


def is_alive(pid: int) -> bool:
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        return _win_is_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _win_is_alive(pid: int) -> bool:  # pragma: no cover - exercised on Windows CI
    if sys.platform != "win32":
        return False

    query_limited, still_active = 0x1000, 259
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(query_limited, False, pid)  # noqa: FBT003
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == still_active
    finally:
        _ = kernel32.CloseHandle(handle)


def is_null_device(fd: int) -> bool:
    """fd writes into /dev/null (NUL on Windows): a character device that is not a terminal."""
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        char_device, handle = 2, msvcrt.get_osfhandle(fd)
        kernel32 = ctypes.windll.kernel32
        mode = ctypes.c_ulong()
        # isatty() is True for NUL on Windows; a console answers GetConsoleMode, NUL does not.
        return kernel32.GetFileType(handle) == char_device and not kernel32.GetConsoleMode(handle, ctypes.byref(mode))
    return stat.S_ISCHR(os.fstat(fd).st_mode) and not os.isatty(fd)


def age_seconds(path: Path) -> float | None:
    """Seconds since path was last modified; None if it does not exist."""
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except FileNotFoundError:
        return None


def is_fresh(path: Path, seconds: float) -> bool:
    """bin/cw `fresh`: path exists and is younger than seconds."""
    age = age_seconds(path)
    return age is not None and age < seconds


def atomic_write(path: Path, text: str) -> None:
    """Write text (UTF-8, no newline translation) so readers see the old or the new file, never half."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            _ = f.write(text.encode("utf-8"))
        _ = Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def append_line(path: Path, line: str) -> None:
    """Append one line with a single write() on an O_APPEND fd: concurrent writers never interleave."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        _ = os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def msys_to_windows(p: str) -> str:
    """`/c/x/y` -> `C:\\x\\y`. Anything that is not an MSYS drive path is returned unchanged."""
    m = _MSYS_DRIVE.match(p)
    if m is None:
        return p
    rest = (m.group(2) or "").replace("/", "\\")
    return f"{m.group(1).upper()}:\\{rest}"


def to_native_path(p: str) -> str:
    return msys_to_windows(p) if sys.platform == "win32" else p


def has_sandbox_exec() -> bool:
    """agy runs only inside macOS sandbox-exec."""
    return sys.platform == "darwin" and shutil.which("sandbox-exec") is not None


def keychain_secret(service: str) -> str:
    """macOS Keychain generic password (`CW_*_KEYCHAIN`); "" elsewhere, when unset or not found."""
    if not service or sys.platform != "darwin":
        return ""
    security = shutil.which("security")
    if security is None:
        return ""
    done = run(
        [security, "find-generic-password", "-s", service, "-w"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.rstrip("\n") if done.returncode == 0 else ""


def signal_exit_code(returncode: int) -> int:
    """A shell's view of a wait status: death by signal N is 128+N."""
    return 128 - returncode if returncode < 0 else returncode


TIMEOUT_RC = 142  # bin/cw's tlimit: a run stopped by its time limit exits like SIGALRM (128 + 14)
NOT_FOUND_RC = 127


def run_limited(  # noqa: PLR0913
    argv: list[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    stdin: Stream = subprocess.DEVNULL,
    stdout: Stream = None,
    stderr: Stream = None,
) -> int:
    """Run argv in its own group; after timeout seconds stop the whole tree and return TIMEOUT_RC."""
    try:
        proc = spawn(argv, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr, errors="replace")
    except OSError:
        return NOT_FOUND_RC
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _ = kill_tree(proc.pid)
        _ = proc.wait()
        return TIMEOUT_RC
    return signal_exit_code(rc)
