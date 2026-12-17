"""A tool can outlive its provider while retaining a copy of stdout."""

from __future__ import annotations

import socket
import sys
from typing import TYPE_CHECKING

import pytest

from cwcrew import platform, runner
from cwcrew.streams.claude import ClaudeStream
from tests.py.harness import OK, write, write_launcher

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tests.py.harness import Env

PROVIDER = """
import os
import socket
import subprocess
import sys

_ = sys.stdin.read()
if "child" in sys.argv:
    # EOF on the private stdin pipe means the provider has exited.
    with socket.create_connection(("127.0.0.1", int(os.environ["TOOL_PORT"])), timeout=10) as sock:
        print("child holds stdout", flush=True)
        try:
            sock.recv(1)
        except TimeoutError:
            sock.sendall(b"!")
            print("late output", flush=True)
else:
    tool = subprocess.Popen([sys.executable, __file__, "child"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if os.environ.get("SEND_RESULT"):
        print('{"type":"result","subtype":"success","result":"DONE"}', flush=True)
    os._exit(0)
"""


@pytest.fixture
def provider(env: Env) -> Iterator[str]:
    script = env.root / "provider.py"
    write(script, PROVIDER)
    write_launcher(env.bin, "claude", script)
    with socket.create_server(("127.0.0.1", 0)) as server:
        env.vars["TOOL_PORT"] = str(server.getsockname()[1])
        yield str(script)
        server.settimeout(2)
        child, _ = server.accept()
        with child:
            child.settimeout(2)
            # Windows cannot taskkill an exited leader. Release its pipe holder here.
            if sys.platform == "win32":
                child.close()
            else:
                assert child.recv(1) == b""


@pytest.mark.usefixtures("provider")
def test_timeout_when_exited_provider_left_stdout_open(env: Env) -> None:
    result = env.run("cw", "scout", "-t", "1", stdin="test", timeout=10)
    assert result.rc == platform.TIMEOUT_RC, result.err
    assert next(env.logs.glob("*.done")).read_text().strip() == str(platform.TIMEOUT_RC)
    assert not list((env.logs / "live").glob("*"))
    output = next(env.logs.glob("*-scout-*.jsonl")).read_text()
    assert "child holds stdout" in output
    assert "late output" not in output


def test_grace_preserves_result_after_provider_exit(env: Env, provider: str) -> None:
    env.vars["SEND_RESULT"] = "1"
    job = runner.Job([sys.executable, provider], env.repo, env.vars, "", 10, exit_grace=1)
    stream = ClaudeStream(runner.now_ms)
    done = runner.run(job, env.root / "worker", stream)
    assert done.rc == OK
    assert done.result_line
    assert "DONE" in done.result_line
    output = (env.root / "worker.jsonl").read_text()
    assert "child holds stdout" in output
    assert "late output" not in output
    assert "leftover" in (env.root / "worker.err").read_text()
