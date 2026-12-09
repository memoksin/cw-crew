"""cwkill gate: descendants of the calling cw process, CW_KILL_ALLOW prefixes, refusals (port of tests/cwkill.sh)."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, run_orphaned, wait_for, write

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from tests.py.harness import Env

pytestmark = [
    pytest.mark.cmd("cwkill"),
    pytest.mark.skipif(sys.platform == "win32", reason="fake worker tree is built from sleep/sh/bash"),
]
REFUSED = 3

# Fake worker: its command line is "<python> .../cw coder x". It starts a child and a grandchild sleep,
# then runs $CMD as its own child.
WORKER = """\
import os
import subprocess
import sys
import time

t = os.environ["T"]


def put(name, value):
    with open(os.path.join(t, name), "w") as f:
        f.write(str(value) + "\\n")


def pid_of(name):
    with open(os.path.join(t, name)) as f:
        return int(f.read())


put("cw.pid", os.getpid())
desc = subprocess.Popen(["sleep", "311"])
put("desc.pid", desc.pid)
grand_sh = subprocess.Popen(["sh", "-c", 'sleep 312 & echo $! > "$T/grand.pid"; wait'])
marker = os.path.join(t, "grand.pid")
for _ in range(100):
    if os.path.exists(marker) and os.path.getsize(marker) > 0:
        break
    time.sleep(0.1)
rc = subprocess.call(["bash", "-c", os.environ["CMD"]])
put("rc", rc)
desc.kill()
grand_sh.kill()
try:
    os.kill(pid_of("grand.pid"), 9)
except OSError:
    pass
sys.exit(0)
"""


@dataclass(frozen=True)
class Worker:
    rc: int
    out: str
    cw: int
    desc: int
    grand: int


@pytest.fixture
def sleepers() -> Iterator[Callable[[int], subprocess.Popen[bytes]]]:
    procs: list[subprocess.Popen[bytes]] = []
    sleep = shutil.which("sleep")
    assert sleep is not None

    def spawn(seconds: int) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(["sleep", str(seconds)], executable=sleep)  # noqa: S603, S607 - executable is the resolved path; argv[0] "sleep" as a shell shows it
        procs.append(proc)
        return proc

    yield spawn
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        _ = proc.wait()


def alive(proc: subprocess.Popen[bytes]) -> bool:
    return proc.poll() is None


def run_worker(env: Env, snippet: str, allow: str | None = None) -> Worker:
    """Run `cwkill <snippet>` as a child of the fake cw worker; snippet is shell text (may use $T, $$)."""
    t = env.root / "worker"
    t.mkdir(exist_ok=True)
    script = t / "cw"
    write(script, WORKER)
    cmd = f"{shlex.join(env.argv('cwkill', ()))} {snippet}"
    extra = {"T": str(t), "CMD": cmd}
    if allow is not None:
        extra["CW_KILL_ALLOW"] = allow
    done = subprocess.run(  # noqa: S603 - python plus a script this test wrote
        [sys.executable, str(script), "coder", "x"],
        env={**env.vars, **extra},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr

    def pid(name: str) -> int:
        return int((t / name).read_text(encoding="utf-8"))

    return Worker(int(pid("rc")), done.stdout + done.stderr, pid("cw.pid"), pid("desc.pid"), pid("grand.pid"))


def test_kills_a_child_and_a_grandchild_of_the_cw_process(env: Env) -> None:
    r = run_worker(env, "$(cat $T/desc.pid) $(cat $T/grand.pid)")
    assert r.rc == OK
    assert len(re.findall("stopped", r.out)) == len({r.desc, r.grand})
    assert f"cwkill: stopped {r.desc}" in r.out
    assert f"cwkill: stopped {r.grand}" in r.out


def test_refuses_an_unrelated_process(env: Env, sleepers: Callable[[int], subprocess.Popen[bytes]]) -> None:
    other = sleepers(313)
    r = run_worker(env, str(other.pid))
    assert r.rc == REFUSED
    assert "refused" in r.out
    assert alive(other)


def test_refuses_the_cw_process_itself(env: Env) -> None:
    r = run_worker(env, "$(cat $T/cw.pid)")
    assert r.rc == REFUSED
    assert "worker itself" in r.out


def test_refuses_its_own_shell(env: Env) -> None:
    r = run_worker(env, "$$")
    assert r.rc == REFUSED
    assert "worker itself" in r.out


def test_refuses_outside_a_cw_worker(env: Env, sleepers: Callable[[int], subprocess.Popen[bytes]]) -> None:
    other = sleepers(313)
    r = run_orphaned(env, env.argv("cwkill", (str(other.pid),)))
    assert r.rc == REFUSED
    assert "not running under a cw worker" in r.err
    assert alive(other)


def test_refuses_pid_1(env: Env) -> None:
    r = run_worker(env, "1")
    assert r.rc == REFUSED
    assert "cwkill: 1: refused" in r.out


def test_allow_prefix_sharing_only_the_first_letter_does_not_match(
    env: Env, sleepers: Callable[[int], subprocess.Popen[bytes]]
) -> None:
    other = sleepers(315)
    r = run_worker(env, str(other.pid), allow="sXYZ:xleep")
    assert r.rc == REFUSED
    assert "refused" in r.out
    assert alive(other)


def test_kill_allow_prefix_allows_a_matching_command(
    env: Env, sleepers: Callable[[int], subprocess.Popen[bytes]]
) -> None:
    other = sleepers(316)
    r = run_worker(env, str(other.pid), allow="sleep 316")
    assert r.rc == OK
    assert f"cwkill: stopped {other.pid}" in r.out
    wait_for(lambda: not alive(other), what="the allowed process to stop")
