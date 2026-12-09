"""cwkill on every OS (Windows too): the worker tree is built from Python only, no sleep/sh/bash."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, run_orphaned, wait_for, write

if TYPE_CHECKING:
    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cwkill")
REFUSED = 3

# Fake worker, command line "<python> .../cw coder x": starts a child, then runs cwkill on the child and on $OTHER.
WORKER = """\
import json, os, subprocess, sys
t = os.environ["T"]
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
kill = json.loads(os.environ["KILL"])
res = {"child": child.pid}
for name, pid in (("own", child.pid), ("other", int(os.environ["OTHER"]))):
    done = subprocess.run([*kill, str(pid)], capture_output=True, text=True)
    res[name] = [done.returncode, done.stdout + done.stderr]
with open(os.path.join(t, "res.json"), "w") as f:
    json.dump(res, f)
child.kill()
"""


def test_kills_its_own_child_and_refuses_an_unrelated_process(env: Env) -> None:
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    try:
        t = env.root / "worker"
        t.mkdir()
        write(t / "cw", WORKER)
        extra = {"T": str(t), "KILL": json.dumps(env.argv("cwkill", ())), "OTHER": str(other.pid)}
        done = subprocess.run(  # noqa: S603 - python plus a script this test wrote
            [sys.executable, str(t / "cw"), "coder", "x"],
            env={**env.vars, **extra},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        res = json.loads((t / "res.json").read_text(encoding="utf-8"))
        own_rc, own_out = res["own"]
        assert own_rc == OK, own_out
        assert f"cwkill: stopped {res['child']}" in own_out
        other_rc, other_out = res["other"]
        assert other_rc == REFUSED, other_out
        assert "refused" in other_out
        assert other.poll() is None
    finally:
        other.kill()
        _ = other.wait()


def test_outside_a_worker_refuses(env: Env) -> None:
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    try:
        r = run_orphaned(env, env.argv("cwkill", (str(other.pid),)))
        assert r.rc == REFUSED
        assert "not running under a cw worker" in r.err
        wait_for(lambda: other.poll() is None, what="the unrelated process still running")
    finally:
        other.kill()
        _ = other.wait()
