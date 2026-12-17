"""One authenticated loopback translator per Codex worker. Only Codex executes tools."""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import secrets
import socket
import socketserver
import ssl
import threading
from dataclasses import replace
from http import HTTPStatus
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from cwcrew.out import err
from cwcrew.streams import is_dict, items, loads, obj, opt_int, string

if TYPE_CHECKING:
    from collections.abc import Generator

    from cwcrew.profiles import Profile
    from cwcrew.streams import Obj

MAX_BYTES = 16 * 1024 * 1024


class ChatError(Exception):
    def __init__(self, code: str, status: int = HTTPStatus.BAD_GATEWAY) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def messages(request: Obj) -> list[Obj]:
    result: list[Obj] = []
    if request.get("instructions"):
        result.append({"role": "system", "content": request["instructions"]})
    for raw in items(request["input"]):
        item = obj(raw)
        match item.get("type"):
            case "message":
                parts = items(item["content"])
                if not parts or any(
                    obj(p).get("type") not in ("input_text", "output_text") or not isinstance(obj(p).get("text"), str)
                    for p in parts
                ):
                    raise ValueError
                role = "system" if item["role"] == "developer" else item["role"]
                if role not in ("user", "assistant", "system"):
                    raise ValueError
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


def translate(request: Obj, model: str, cap: int | None = None) -> bytes:
    if not items(request["input"]) or not isinstance(request.get("tools", []), list):
        raise ValueError
    tools: list[Obj] = []
    for raw in items(request.get("tools")):
        tool = obj(raw)
        if tool.get("type") == "function":
            fn = {k: tool[k] for k in ("name", "description", "parameters") if k in tool}
            tools.append({"type": "function", "function": fn})
    data: Obj = {"model": model, "messages": messages(request), "parallel_tool_calls": False}
    if tools:
        data["tools"] = tools
    requested = request.get("max_output_tokens")
    if requested is not None:
        if type(requested) is not int or requested < 1:
            raise ValueError
        cap = min(cap, requested) if cap else requested
    if cap:
        data["max_tokens"] = cap
    return json.dumps(data).encode()


def _usage(reply: Obj) -> Obj:
    if reply.get("usage") is None:
        raise ChatError(code="usage_missing")
    usage = obj(reply["usage"])
    fresh = opt_int(usage.get("prompt_tokens"))
    output = opt_int(usage.get("completion_tokens"))
    details = usage.get("prompt_tokens_details")
    if details is not None and not is_dict(details):
        raise ChatError(code="usage_invalid")
    raw = obj(details).get("cached_tokens")
    cached = 0 if raw is None else opt_int(raw)
    if fresh is None or cached is None or output is None or not 0 <= cached <= fresh or output < 0:
        raise ChatError(code="usage_invalid")
    return {
        "input_tokens": fresh,
        "input_tokens_details": {"cached_tokens": cached},
        "output_tokens": output,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": fresh + output,
    }


def _message(reply: Obj) -> Obj:
    choices = items(reply.get("choices"))
    choice = obj(choices[0]) if len(choices) == 1 else {}
    if reply.get("error") is not None or choice.get("error") is not None:
        raise ChatError(code="upstream_error")
    if not choice:
        raise ChatError(code="response_shape")
    finish = choice.get("finish_reason")
    if finish not in ("stop", "tool_calls"):
        codes = {"length": "finish_length", "content_filter": "finish_filtered", "error": "finish_error"}
        raise ChatError(codes.get(string(finish), "finish_invalid"))
    message = obj(choice.get("message"))
    if finish == "tool_calls":
        if len(items(message.get("tool_calls"))) != 1:
            raise ChatError(code="response_shape")
    elif not string(message.get("content")) or message.get("tool_calls"):
        raise ChatError(code="response_shape")
    return message


def events(reply: Obj) -> bytes:
    message = _message(reply)
    counts = _usage(reply)
    rid = "resp_" + secrets.token_hex(12)
    rows: list[Obj] = [{"type": "response.created", "response": {"id": rid}}]
    if calls := items(message.get("tool_calls")):
        call = obj(calls[0])
        fn = obj(call.get("function"))
        if not (string(call.get("id")) and string(fn.get("name")) and string(fn.get("arguments"))):
            raise ChatError(code="response_shape")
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
    try:
        payload = translate(obj(loads(body.decode())), model, profile.max_output_tokens)
    except (ValueError, LookupError, TypeError, RecursionError):
        raise ChatError(code="client_payload", status=HTTPStatus.BAD_REQUEST) from None
    try:
        return _post(profile, key, payload, timeout)
    except TimeoutError:
        raise ChatError(code="timeout", status=HTTPStatus.GATEWAY_TIMEOUT) from None
    except socket.gaierror:
        raise ChatError(code="dns") from None
    except ssl.SSLCertVerificationError:
        raise ChatError(code="tls_verify") from None
    except ssl.SSLError:
        raise ChatError(code="tls") from None
    except (OSError, http.client.HTTPException, ValueError, OverflowError):
        raise ChatError(code="connection") from None


def _post(profile: Profile, key: str, payload: bytes, timeout: int) -> tuple[int, bytes]:
    url = urlsplit(profile.base_url)
    client = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    with contextlib.closing(client(url.netloc, timeout=timeout)) as conn:
        conn.request("POST", url.path + "/chat/completions", payload, headers)
        response = conn.getresponse()
        if response.status >= HTTPStatus.BAD_REQUEST:
            return response.status, b""
        if response.status != HTTPStatus.OK:
            raise ChatError(code=f"upstream_http_{response.status}")
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ChatError(code="response_size")
        try:
            reply = json.loads(data)
        except (ValueError, RecursionError):
            raise ChatError(code="response_json") from None
        return HTTPStatus.OK, events(obj(reply))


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
                size = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(size) if 0 < size <= MAX_BYTES else b""
                status, content = forward(profile, key, model, body, timeout)
                code = f"upstream_http_{status}"
            except ChatError as failure:
                status, code, content = failure.status, failure.code, b""
            except TimeoutError:
                status, code, content = HTTPStatus.GATEWAY_TIMEOUT, "timeout", b""
            except (OSError, ValueError):
                status, code, content = HTTPStatus.BAD_REQUEST, "client_payload", b""
            if not content:
                err(f"cw: chat_error={code}")
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream" if content else "application/json")
                self.end_headers()
                _ = self.wfile.write(content or json.dumps({"error": {"message": f"chat_error={code}"}}).encode())

    # HTTPServer performs a blocking reverse DNS lookup even for a numeric loopback address.
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = True
        local = replace(profile, protocol="responses", base_url=f"http://127.0.0.1:{server.socket.getsockname()[1]}/v1")
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            yield local, token
        finally:
            server.shutdown()
