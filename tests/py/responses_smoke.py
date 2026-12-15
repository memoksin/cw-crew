"""Opt-in installed Codex integration. Run uv run pytest tests/py/responses_smoke.py."""

from __future__ import annotations

import http.server
import json
import os
import threading
from typing import TYPE_CHECKING

import pytest

from cwcrew import platform, profiles, runner
from cwcrew.providers import codex
from cwcrew.streams.codex import CodexStream

if TYPE_CHECKING:
    from pathlib import Path

TOKEN = "dummy-local-test"  # noqa: S105


class Endpoint(http.server.BaseHTTPRequestHandler):
    mode = ""
    authenticated = False
    release = threading.Event()

    def do_POST(self) -> None:
        _ = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        type(self).authenticated = (
            self.path == "/v1/responses" and self.headers.get("Authorization") == f"Bearer {TOKEN}"
        )
        if self.mode == "cancel":
            _ = self.release.wait(timeout=10)
            return
        if self.mode.isdigit():
            self.send_response(int(self.mode))
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            _ = self.wfile.write(json.dumps({"error": {"message": TOKEN}}).encode())
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.event("response.created", response={"id": "resp_1"})
        self.event(
            "response.output_item.done",
            item={
                "type": "message",
                "id": "m1",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "DONE smoke"}],
            },
        )
        if self.mode != "partial":
            usage = {
                "input_tokens": 10,
                "input_tokens_details": {"cached_tokens": 2},
                "output_tokens": 4,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 14,
            }
            self.event("response.completed", response={"id": "resp_1", "usage": usage})

    def event(self, kind: str, **fields: object) -> None:
        data = json.dumps({"type": kind, **fields})
        _ = self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())


def invoke(tmp_path: Path, port: int, mode: str) -> tuple[int, str]:
    prompt = tmp_path / "sp"
    _ = prompt.write_text("Only reply DONE", encoding="utf-8")
    profile = profiles.Profile(
        "local", "responses", f"http://127.0.0.1:{port}/v1", "env:TEST", {}, (), {}, allow_fallback=False
    )
    args = codex.argv(
        slug="gpt-5",
        effort="medium",
        sp_file=prompt,
        web=False,
        coder=False,
        fs_config=codex.filesystem_config([], [], ()),
        schema="",
        resume="",
        network=False,
        sandboxed=True,
    )
    args[-1:-1] = profile.flags()
    child = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "CODEX_HOME": str(tmp_path), profiles.KEY_VAR: TOKEN}
    stream = CodexStream(runner.now_ms, model="local/gpt-5", rates=(100, 10, 200))
    job = runner.Job(args, tmp_path, child, "local test", 3 if mode == "cancel" else 20, redact=TOKEN)
    done = runner.run(job, tmp_path / "worker", stream)
    result = stream.finish().run
    assert result is not None
    assert TOKEN not in result.result
    assert all(TOKEN not in f.read_text(encoding="utf-8") for f in tmp_path.glob("worker.*"))
    if mode == "success":
        assert result.result == "DONE smoke"
        assert dict(result.extra)["total_cost_usd"] == pytest.approx(0.0000162)
    return done.rc, result.subtype


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("success", "success"),
        ("401", "failed"),
        ("404", "failed"),
        ("429", "usage_limit"),
        ("partial", "failed"),
        ("cancel", "failed"),
    ],
)
def test_local_responses(tmp_path: Path, mode: str, expected: str) -> None:
    handler = type("LocalEndpoint", (Endpoint,), {"mode": mode, "release": threading.Event()})
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            rc, subtype = invoke(tmp_path, server.server_port, mode)
        finally:
            handler.release.set()
            server.shutdown()
    assert handler.authenticated
    assert subtype == expected
    if mode == "cancel":
        assert rc == platform.TIMEOUT_RC
    else:
        assert (rc == 0) == (mode == "success")
