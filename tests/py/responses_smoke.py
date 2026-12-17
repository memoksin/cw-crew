"""Opt-in installed Codex integration. Run uv run pytest tests/py/responses_smoke.py."""

from __future__ import annotations

import http.server
import json
import os
import threading
from typing import TYPE_CHECKING

import pytest

from cwcrew import platform, profiles, runner
from cwcrew.providers import chat, codex
from cwcrew.streams.codex import CodexStream

if TYPE_CHECKING:
    from pathlib import Path

TOKEN = "dummy-local-test"  # noqa: S105


class Endpoint(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # type: ignore[reportImplicitOverride]  # noqa: A002, ARG002
        return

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


def invoke(tmp_path: Path, port: int, mode: str, target: tuple[profiles.Profile, str] | None = None) -> tuple[int, str]:
    prompt = tmp_path / "sp"
    _ = prompt.write_text("Only reply DONE", encoding="utf-8")
    profile = profiles.Profile(
        "local", "responses", f"http://127.0.0.1:{port}/v1", "env:TEST", {}, (), {}, allow_fallback=False
    )
    profile, credential = target or (profile, TOKEN)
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
    child = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "CODEX_HOME": str(tmp_path),
        profiles.KEY_VAR: credential,
    }
    stream = CodexStream(runner.now_ms, model="local/gpt-5", rates=(100, 10, 200))
    job = runner.Job(args, tmp_path, child, "local test", 3 if mode == "cancel" else 20, redact=credential)
    done = runner.run(job, tmp_path / "worker", stream)
    result = stream.finish().run
    assert result is not None
    assert TOKEN not in result.result
    assert all(TOKEN not in f.read_text(encoding="utf-8") for f in tmp_path.glob("worker.*"))
    if mode == "tool":
        assert result.result == "DONE smoke"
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


class ChatEndpoint(Endpoint):
    tools_seen = False
    payload: dict[str, object] | None = None

    def do_POST(self) -> None:  # type: ignore[reportImplicitOverride]
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).payload = request
        type(self).authenticated = (
            self.path == "/v1/chat/completions"
            and self.headers.get("Authorization") == f"Bearer {TOKEN}"
            and request["model"] == "gpt-5"
            and bool(request["messages"])
            and bool(request["tools"])
        )
        if self.mode == "cancel":
            _ = self.release.wait(timeout=10)
            return
        self.send_response(int(self.mode) if self.mode.isdigit() else 200)
        self.end_headers()
        reply: dict[str, object] = {
            "choices": [{"message": {"content": "DONE smoke"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 2}, "completion_tokens": 4},
        }
        if self.mode == "length":
            reply["choices"] = [{"message": {"content": TOKEN}, "finish_reason": "length"}]
        if self.mode == "tool":
            if request["messages"][-1]["role"] == "tool":
                result = request["messages"][-1]
                type(self).tools_seen = (
                    result["tool_call_id"] == "call_test"
                    and result["content"].partition("Output:")[2].strip() == "42"
                    and "exited with code 0" in result["content"]
                )
                if not self.tools_seen:
                    reply["choices"] = [{"finish_reason": "error"}]
            elif not any(m.get("tool_calls") for m in request["messages"]):
                assert "exec_command" in {tool["function"]["name"] for tool in request["tools"]}
                fn = {"name": "exec_command", "arguments": '{"cmd":"echo $((19 + 23))"}'}
                call = {"id": "call_test", "type": "function", "function": fn}
                reply["choices"] = [{"message": {"tool_calls": [call]}, "finish_reason": "tool_calls"}]
        _ = self.wfile.write(json.dumps({"error": TOKEN} if self.mode.isdigit() else reply).encode())


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("length", "failed"),
        ("502", "failed"),
        ("tool", "success"),
        ("success", "success"),
        ("401", "failed"),
        ("429", "usage_limit"),
        ("cancel", "failed"),
    ],
)
def test_local_chat(tmp_path: Path, mode: str, expected: str, capsys: pytest.CaptureFixture[str]) -> None:
    handler = type("LocalChat", (ChatEndpoint,), {"mode": mode, "release": threading.Event()})
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/v1"
        profile = profiles.Profile(
            "local", "chat_completions", url, "env:TEST", {}, (), {}, allow_fallback=False, chat_bridge=True
        )
        try:
            with chat.bridge(profile, TOKEN, "gpt-5", 10) as target:
                rc, subtype = invoke(tmp_path, server.server_port, mode, target)
        finally:
            handler.release.set()
            server.shutdown()
    assert handler.authenticated
    assert subtype == expected
    if mode.isdigit() or mode == "length":
        code = "finish_length" if mode == "length" else f"upstream_http_{mode}"
        assert capsys.readouterr().err == f"cw: chat_error={code}\n"
        if mode != "429":
            assert f"chat_error={code}" in (tmp_path / "worker.jsonl").read_text(encoding="utf-8")
    if mode == "tool":
        assert handler.tools_seen
    assert rc == platform.TIMEOUT_RC if mode == "cancel" else (rc == 0) == (expected == "success")
