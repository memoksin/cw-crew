"""One authenticated loopback translator per Codex worker. Only Codex executes tools."""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import secrets
import threading
from dataclasses import replace
from http import HTTPStatus
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from cwcrew.streams import items, loads, obj, opt_int, string

if TYPE_CHECKING:
    from collections.abc import Generator

    from cwcrew.profiles import Profile
    from cwcrew.streams import Obj

MAX_BYTES = 16 * 1024 * 1024


def messages(request: Obj) -> list[Obj]:
    result: list[Obj] = []
    if request.get("instructions"):
        result.append({"role": "system", "content": request["instructions"]})
    for raw in items(request["input"]):
        item = obj(raw)
        match item.get("type"):
            case "message":
                parts = items(item["content"])
                if not parts or any(obj(p).get("type") not in ("input_text", "output_text") for p in parts):
                    raise ValueError
                role = "system" if item["role"] == "developer" else item["role"]
                result.append({"role": role, "content": "\n".join(string(obj(p)["text"]) for p in parts)})
            case "function_call":
                fn = {"name": item["name"], "arguments": item["arguments"]}
                call = {"id": item["call_id"], "type": "function", "function": fn}
                result.append({"role": "assistant", "tool_calls": [call]})
            case "function_call_output":
                result.append({"role": "tool", "tool_call_id": item["call_id"], "content": item["output"]})
            case "reasoning":
                continue
            case _:
                raise ValueError
    return result


def translate(request: Obj, model: str) -> bytes:
    tools: list[Obj] = []
    for raw in items(request.get("tools")):
        tool = obj(raw)
        if tool.get("type") == "function":
            fn = {k: tool[k] for k in ("name", "description", "parameters") if k in tool}
            tools.append({"type": "function", "function": fn})
    data: Obj = {"model": model, "messages": messages(request), "parallel_tool_calls": False}
    if tools:
        data["tools"] = tools
    return json.dumps(data).encode()


def events(reply: Obj) -> bytes:
    choice = obj(items(reply["choices"])[0])
    message = obj(choice["message"])
    if choice.get("finish_reason") not in ("stop", "tool_calls"):
        raise ValueError
    usage = obj(reply["usage"])
    fresh = opt_int(usage["prompt_tokens"])
    output = opt_int(usage["completion_tokens"])
    cached = opt_int(obj(usage.get("prompt_tokens_details")).get("cached_tokens", 0))
    if fresh is None or cached is None or output is None or not 0 <= cached <= fresh or output < 0:
        raise ValueError
    counts = {
        "input_tokens": fresh,
        "input_tokens_details": {"cached_tokens": cached},
        "output_tokens": output,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": fresh + output,
    }
    rid = "resp_" + secrets.token_hex(12)
    rows: list[Obj] = [{"type": "response.created", "response": {"id": rid}}]
    if calls := items(message.get("tool_calls")):
        if len(calls) != 1:
            raise ValueError
        call = obj(calls[0])
        fn = obj(call["function"])
        item: Obj = {"type": "function_call", "call_id": call["id"], "name": fn["name"], "arguments": fn["arguments"]}
    else:
        item = {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": message["content"]}],
        }
    rows.append({"type": "response.output_item.done", "item": {**item, "id": "item_" + rid}})
    rows.append({"type": "response.completed", "response": {"id": rid, "usage": counts}})
    return "".join(f"event: {row['type']}\ndata: {json.dumps(row)}\n\n" for row in rows).encode()


def forward(profile: Profile, key: str, model: str, body: bytes, timeout: int) -> tuple[int, bytes]:
    payload = translate(obj(loads(body.decode())), model)
    url = urlsplit(profile.base_url)
    client = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    with contextlib.closing(client(url.netloc, timeout=timeout)) as conn:
        conn.request("POST", url.path + "/chat/completions", payload, headers)
        response = conn.getresponse()
        if response.status != HTTPStatus.OK:
            return response.status if response.status >= HTTPStatus.BAD_REQUEST else HTTPStatus.BAD_GATEWAY, b""
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError
        return HTTPStatus.OK, events(obj(loads(data.decode())))


@contextlib.contextmanager
def bridge(profile: Profile, key: str, model: str, timeout: int) -> Generator[tuple[Profile, str]]:
    token = secrets.token_hex(32)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # type: ignore[reportImplicitOverride]  # noqa: A002, ARG002
            return

        def do_POST(self) -> None:
            auth = self.headers.get("Authorization", "")
            if self.path != "/v1/responses" or not secrets.compare_digest(auth.encode(), f"Bearer {token}".encode()):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= MAX_BYTES:
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                status, content = forward(profile, key, model, self.rfile.read(size), timeout)
            except TimeoutError:
                status, content = HTTPStatus.GATEWAY_TIMEOUT, b""
            except (OSError, http.client.HTTPException, TypeError, LookupError, ValueError):
                status, content = HTTPStatus.BAD_GATEWAY, b""
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream" if content else "application/json")
            self.end_headers()
            _ = self.wfile.write(content or json.dumps({"error": {"message": f"Chat HTTP {status}"}}).encode())

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        local = replace(profile, protocol="responses", base_url=f"http://127.0.0.1:{server.server_port}/v1")
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            yield local, token
        finally:
            server.shutdown()
