"""cwboard: stdio MCP server for the Codex app. `crew_board` opens the board widget, `crew_status` lists the workers."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from cwcrew import config, contract, platform

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

Json = dict[str, object]

METHOD_NOT_FOUND, INVALID_PARAMS, NOT_FOUND = -32601, -32602, -32002

URI: Final = "ui://cw-crew/board.html"
MIME: Final = "text/html;profile=mcp-app"
HTML: Final = Path(__file__).resolve().parents[1] / "codex" / "board.html"
RECENT_S: Final = 2 * 3600
LAST_MAX: Final = 80
PROTOCOLS: Final = ("2025-06-18", "2026-01-26", "2025-03-26", "2024-11-05")
RES_META: Final = {"ui": {"prefersBorder": True}}
UI_META: Final = {"ui": {"resourceUri": URI}, "openai/outputTemplate": URI}
NO_ARGS: Final[Json] = {"type": "object", "properties": {}, "additionalProperties": False}
THREAD_ARG: Final[Json] = {
    "type": "object",
    "properties": {"thread": {"type": "string", "description": "lead thread id; the board passes it back"}},
    "additionalProperties": False,
}
TOOLS: Final[tuple[Json, ...]] = (
    {
        "name": "crew_board",
        "title": "Crew board",
        "description": "Open the live crew board: every cw worker with its state, last step and open questions.",
        "inputSchema": NO_ARGS,
        "annotations": {"readOnlyHint": True},
        "_meta": UI_META,
    },
    {
        "name": "crew_status",
        "title": "Crew status",
        "description": "List running cw workers and those finished in the last 2 hours (newest first).",
        "inputSchema": THREAD_ARG,
        "annotations": {"readOnlyHint": True},
    },
)


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def events_of(base: str) -> tuple[contract.Event, ...]:
    try:
        return contract.parse_events(read(Path(f"{base}.events")))
    except contract.ContractError:
        return ()


def last_step(events: Sequence[contract.Event]) -> str:
    for ev in reversed(events):
        if ev.kind == "tool":
            return f"{ev.tool or 'tool'} {ev.arg or ''}".strip()[:LAST_MAX]
        if ev.kind in ("think", "init"):
            return ev.kind
    return events[-1].kind if events else ""


def worker(meta_file: Path, now: float) -> Json | None:
    base = str(meta_file).removesuffix(".meta")
    try:
        meta = contract.parse_meta(read(meta_file))
    except contract.ContractError:
        return None
    done_file, ask_file = Path(f"{base}.done"), Path(f"{base}.ask")
    rc: int | None = None
    if done_file.exists():
        try:
            rc = contract.parse_done(read(done_file)).rc
        except contract.ContractError:
            rc = 1
    ask = None
    if ask_file.exists() and not Path(f"{base}.closed").exists():
        try:
            ask = contract.parse_ask(read(ask_file))
        except contract.ContractError:
            ask = None
    if ask is not None:
        state = "asking"
    elif rc is None:
        state = "running" if meta.pid <= 0 or platform.is_alive(meta.pid) else "failed"
    else:
        state = "ok" if rc == 0 else "failed"
    end = now
    if state != "running":
        marker = done_file if done_file.exists() else ask_file if ask else meta_file
        end = marker.stat().st_mtime
    events = events_of(base)
    name = meta.name or Path(base).name
    w: Json = {
        "run": Path(base).name,
        "name": name,
        "role": str(meta.role),
        "provider": str(meta.provider),
        "model": meta.model,
        "state": state,
        "rc": rc,
        "start": meta.start,
        "end": int(end),
        "elapsed": max(0, int(end - meta.start)),
        "last": last_step(events),
        "task": meta.task[:LAST_MAX],
        "session": meta.session,
        "ask": None,
        "resume": None,
    }
    if ask is not None:
        sid = next((e.sid for e in reversed(events) if e.sid), "")
        w["ask"] = {"kind": str(ask.kind), "text": ask.text}
        w["resume"] = f'cwgo {name}.fix {meta.role} -r {sid or "<sid>"} <<< "your answer"'
    return w


def workers(thread: str, now: float | None = None) -> list[Json]:
    """Running/asking workers and those done in the last RECENT_S, newest first; only `thread`'s when it is known."""
    now = time.time() if now is None else now
    logs = config.log_dir(config.current_for("CW_LOG_DIR"))
    found = [w for f in logs.glob("*.meta") if (w := worker(f, now)) is not None]
    shown = [w for w in found if w["state"] in ("running", "asking") or now - cast("int", w["end"]) <= RECENT_S]
    shown.sort(key=lambda w: cast("int", w["start"]), reverse=True)
    return [w for w in shown if w["session"] == thread] if thread else shown


def summary(ws: Sequence[Json]) -> str:
    if not ws:
        return "No cw workers in the last 2 hours."
    lines = [
        f"{w['name']} {w['role']} {w['provider']}/{w['model']} {w['state']} {w['elapsed']}s {w['last']}".rstrip()
        for w in ws
    ]
    lines += [f"ASK {w['name']}: {cast('Json', w['ask'])['text']} -> {w['resume']}" for w in ws if w["ask"]]
    return "\n".join(lines)


def status_result(thread: str) -> Json:
    ws = workers(thread)
    return {
        "content": [{"type": "text", "text": summary(ws)}],
        "structuredContent": {"workers": ws, "now": int(time.time()), "thread": thread},
    }


class RpcError(Exception):
    def __init__(self, code: int, text: str) -> None:
        super().__init__(text)
        self.code = code


def initialize(params: Json, _env: Mapping[str, str]) -> Json:
    asked = params.get("protocolVersion")
    return {
        "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
        "capabilities": {"tools": {}, "resources": {}},
        "serverInfo": {"name": "cw-crew-board", "version": "1"},
    }


def call_tool(params: Json, env: Mapping[str, str]) -> Json:
    if params.get("name") not in ("crew_board", "crew_status"):
        raise RpcError(INVALID_PARAMS, f"unknown tool: {params.get('name')}")
    return status_result(thread_of(params, env))


def thread_of(params: Json, env: Mapping[str, str]) -> str:
    """The lead's thread: the widget's `thread` argument, else Codex's per-call _meta.threadId (the server process
    itself has no CODEX_THREAD_ID), else the env."""
    args, meta = params.get("arguments"), params.get("_meta")
    for v in (
        cast("Json", args).get("thread") if isinstance(args, dict) else None,
        cast("Json", meta).get("threadId") if isinstance(meta, dict) else None,
    ):
        if isinstance(v, str) and v:
            return v
    return config.session_id(env) or ""


def read_resource(params: Json, _env: Mapping[str, str]) -> Json:
    if params.get("uri") != URI:
        raise RpcError(NOT_FOUND, f"unknown resource: {params.get('uri')}")
    return {"contents": [{"uri": URI, "mimeType": MIME, "text": read(HTML), "_meta": RES_META}]}


def list_resources(_params: Json, _env: Mapping[str, str]) -> Json:
    return {"resources": [{"uri": URI, "name": "Crew board", "mimeType": MIME, "_meta": RES_META}]}


METHODS: Final[dict[str, Callable[[Json, Mapping[str, str]], Json]]] = {
    "initialize": initialize,
    "ping": lambda _p, _e: {},
    "tools/list": lambda _p, _e: {"tools": list(TOOLS)},
    "tools/call": call_tool,
    "resources/list": list_resources,
    "resources/read": read_resource,
}


def unknown(method: str) -> Json:
    raise RpcError(METHOD_NOT_FOUND, f"method not found: {method}")


def handle(msg: Json, env: Mapping[str, str]) -> Json | None:
    """One JSON-RPC message -> its response; None for notifications."""
    method = msg.get("method")
    if "id" not in msg or not isinstance(method, str):
        return None
    raw = msg.get("params")
    params = cast("Json", raw) if isinstance(raw, dict) else {}
    fn = METHODS.get(method, lambda _p, _e: unknown(method))
    try:
        return {"jsonrpc": "2.0", "id": msg["id"], "result": fn(params, env)}
    except RpcError as e:
        return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": e.code, "message": str(e)}}


def send(reply: Json) -> None:
    _ = sys.stdout.write(json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n")
    _ = sys.stdout.flush()


def main(argv: Sequence[str]) -> int:
    _ = argv
    env = dict(os.environ)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        reply = handle(cast("Json", msg), env) if isinstance(msg, dict) else None
        if reply is not None:
            send(reply)
    return 0
