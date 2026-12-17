"""A tool can outlive its provider while retaining a copy of stdout."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from cwcrew import platform, runner
from cwcrew.streams.claude import ClaudeStream
from tests.py.harness import OK, write, write_launcher

if TYPE_CHECKING:
    from tests.py.harness import Env

PROVIDER = """
import subprocess
import sys

_ = sys.stdin.read()
child = "import threading; threading.Event().wait(4); print('late output')"
tool = subprocess.Popen([sys.executable, "-c", child], stderr=subprocess.DEVNULL)
"""


def test_timeout_when_exited_provider_left_stdout_open(env: Env) -> None:
    script = env.root / "provider.py"
    write(script, PROVIDER)
    write_launcher(env.bin, "claude", script)
    result = env.run("cw", "scout", "-t", "1", stdin="test", timeout=10)
    assert result.rc == platform.TIMEOUT_RC, result.err
    assert next(env.logs.glob("*.done")).read_text().strip() == str(platform.TIMEOUT_RC)
    assert not list((env.logs / "live").glob("*"))
    assert "late output" not in next(env.logs.glob("*.jsonl")).read_text()


def test_grace_preserves_result_after_provider_exit(env: Env) -> None:
    script = env.root / "provider.py"
    write(script, PROVIDER + """print('{"type":"result","subtype":"success","result":"DONE"}', flush=True)""")
    job = runner.Job([sys.executable, str(script)], env.repo, env.vars, "", 10, exit_grace=1)
    stream = ClaudeStream(runner.now_ms)
    done = runner.run(job, env.root / "worker", stream)
    assert done.rc == OK
    assert done.result_line
    assert "DONE" in done.result_line
    assert "late output" not in (env.root / "worker.jsonl").read_text()
    assert "leftover" in (env.root / "worker.err").read_text()
