"""Black-box harness: runs a cw-crew command (the Python port, `python -m cwcrew`) against fake providers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parents[2]
FAKES = Path(__file__).resolve().parent / "fakes"
# Exit codes cw-crew commands share.
OK, FAIL, USAGE, QUESTION, PERMISSION = 0, 1, 2, 3, 4

# Caller settings that would change cw's choices; every test starts without them.
SCRUB = (
    "CW_",
    "CLAUDE_CODE_ENTRYPOINT",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "GIT_CONFIG_",
    "CODEX_SANDBOX",  # a Codex worker running these tests must not trip the in-sandbox refusal
    "CLAUDE_CODE_SESSION_ID",  # the lead's session would pick a session cw.json layer
    "CODEX_THREAD_ID",
)


def wait_for(cond: Callable[[], bool], timeout: float = 10, what: str = "condition") -> None:
    """Poll an external process's effect until it holds; the only waiting tests may do (no bare sleeps)."""
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            msg = f"timed out after {timeout}s waiting for {what}"
            raise AssertionError(msg)
        time.sleep(0.05)  # noqa: TID251 - bounded poll of another process, not a fixed delay


@dataclass(frozen=True)
class Result:
    rc: int
    out: str
    err: str


# Runs argv once the go-file exists, from a process whose parent has already exited (reparented to init).
_ORPHAN = """\
import json, os, subprocess, sys, time
d = sys.argv[1]
while not os.path.exists(os.path.join(d, "go")):
    time.sleep(0.05)
done = subprocess.run(json.loads(sys.argv[2]), capture_output=True, text=True, encoding="utf-8")
with open(os.path.join(d, "res.json"), "w", encoding="utf-8") as f:
    json.dump([done.returncode, done.stdout, done.stderr], f)
"""


def run_orphaned(env: Env, argv: list[str], timeout: float = 60) -> Result:
    """Run argv with no cw process among its ancestors, even when pytest itself runs under cw.

    A launcher starts the runner and exits first, so the runner's chain no longer reaches this process.
    """
    d = env.root / "orphan"
    d.mkdir(exist_ok=True)
    script = d / "runner.py"
    write(script, _ORPHAN)
    launcher = f"import subprocess, sys; subprocess.Popen([sys.executable, {str(script)!r}, {str(d)!r}, sys.argv[1]])"
    done = subprocess.run(  # noqa: S603 - python plus a script this harness wrote
        [sys.executable, "-c", launcher, json.dumps(argv)],
        cwd=env.repo,
        env=env.vars,
        timeout=timeout,
        check=False,
    )
    assert done.returncode == 0
    write(d / "go", "")
    res = d / "res.json"
    wait_for(res.exists, timeout, "the orphaned command to finish")
    rc, out, err = json.loads(res.read_text(encoding="utf-8"))
    return Result(rc, out, err)


def write_launcher(bin_dir: Path, name: str, script: Path) -> None:
    """Put `name` on PATH as a launcher for a Python fake (sh and .cmd, so both shells find it)."""
    py = sys.executable
    sh = bin_dir / name
    write(sh, f'#!/bin/sh\nexec "{py}" "{script}" "$@"\n')
    sh.chmod(0o755)
    write(bin_dir / f"{name}.cmd", f'@"{py}" "{script}" %*\r\n')


def write(path: Path, text: str) -> None:
    _ = path.write_text(text, encoding="utf-8")


def append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as f:
        _ = f.write(text)


@dataclass
class Env:
    """One isolated world: a git repo, a log dir, fakes on PATH, a scrubbed environment."""

    root: Path
    vars: dict[str, str] = field(default_factory=dict[str, str])
    last: Result | None = None  # the newest run(), so a helper's assert can show why a fake never ran

    @property
    def fake(self) -> Path:
        return self.root

    @property
    def bin(self) -> Path:
        return self.root / "bin"

    @property
    def repo(self) -> Path:
        return self.root / "repo"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @classmethod
    def create(cls, root: Path) -> Env:
        env = cls(root=root)
        env.bin.mkdir(parents=True)
        for fake in sorted(FAKES.glob("*.py")):
            write_launcher(env.bin, fake.stem, fake)
        base = {k: v for k, v in os.environ.items() if not k.startswith(SCRUB)}
        base.update(
            PATH=f"{env.bin}{os.pathsep}{base.get('PATH', '')}",
            FAKE=str(env.fake),
            # the machine user's ~/.claude/cw.json must not change what a test sees
            HOME=str(root / "home"),
            USERPROFILE=str(root / "home"),
            CW_LOG_DIR=str(env.logs),
            CW_WT_ROOT=str(root / "wt"),
            CW_CODEX="0",
            ANTHROPIC_BASE_URL="http://127.0.0.1:9",  # the api credit probe is refused locally, never the network
            PYTHONPATH=str(ROOT),
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@t",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@t",
            # Detached git auto-maintenance leaves .git/objects/maintenance.lock; snapshots race it.
            GIT_CONFIG_COUNT="2",
            GIT_CONFIG_KEY_0="maintenance.auto",
            GIT_CONFIG_VALUE_0="false",
            GIT_CONFIG_KEY_1="gc.auto",
            GIT_CONFIG_VALUE_1="0",
        )
        env.vars = base
        env.repo.mkdir()
        env.git("init", "-q", "-b", "main")
        write(env.repo / "a.txt", "one\ntwo\n")
        env.git("add", "a.txt")
        env.git("commit", "-qm", "init")
        return env

    def git(self, *args: str, cwd: Path | None = None) -> None:
        _ = self.git_out(*args, cwd=cwd)

    def git_out(self, *args: str, cwd: Path | None = None) -> str:
        git = shutil.which("git")
        assert git is not None
        done = subprocess.run(  # noqa: S603 - fixed git binary, test-controlled args
            [git, *args], cwd=cwd or self.repo, env=self.vars, capture_output=True, text=True, check=True
        )
        return done.stdout

    def argv(self, cmd: str, args: tuple[str, ...]) -> list[str]:
        return [sys.executable, "-m", "cwcrew", cmd, *args]

    def run(
        self,
        cmd: str,
        *args: str,
        stdin: str = "",
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        timeout: float = 60,
    ) -> Result:
        done = subprocess.run(  # noqa: S603 - argv built from fixed paths
            self.argv(cmd, args),
            input=stdin,
            cwd=cwd or self.repo,
            env={**self.vars, **(env or {})},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
        self.last = Result(done.returncode, done.stdout, done.stderr)
        return self.last

    def age(self, path: Path, seconds: float) -> None:
        """Make a cache file `seconds` old, so a TTL constant counts it as expired."""
        then = time.time() - seconds
        os.utime(path, (then, then))

    def hide(self, binary: str) -> None:
        """Take a fake off PATH, for tests about a provider that is not installed."""
        for launcher in (self.bin / binary, self.bin / f"{binary}.cmd"):
            launcher.unlink(missing_ok=True)

    def read(self, name: str) -> str:
        path = self.fake / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def args(self) -> list[str]:
        """Args the fake claude got on its last call ([] when it never ran)."""
        return self.read("args").splitlines()

    def prompt(self) -> str:
        return self.read("prompt")

    def calls(self) -> list[str]:
        return self.read("calls").splitlines()
