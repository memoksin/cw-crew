"""cwboard: stdio MCP server of the crew board, for the Codex app and (--claude) Claude Code hosts like T3 Code.

`crew_board` opens the board widget, `crew_status` lists the workers. `crew_panel` serves the same page
on loopback for a host that has a side browser but no docked widget.
"""

from __future__ import annotations

import base64
import contextlib
import http.server
import json
import os
import re
import secrets
import socketserver
import sys
import threading
import time
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from cwcrew import budget, config, contract, platform
from cwcrew.fleet.kill import is_worker_command

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

Json = dict[str, object]

METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL, NOT_FOUND = -32601, -32602, -32603, -32002

URI: Final = "ui://cw-crew/board.html"
MIME: Final = "text/html;profile=mcp-app"
ROOT: Final = Path(__file__).resolve().parents[1]
HTML: Final = ROOT / "codex" / "board.html"
SPRITE_ROLES: Final = ("scout", "coder", "reviewer")
POSES: Final = frozenset(
    (
        "boot",
        "resumed",
        "think",
        "read",
        "write",
        "bash",
        "web",
        "test",
        "blocked",
        "error",
        "ask",
        "done",
        "failed",
        "sleep",
    )
)
RESUMED_MS: Final = 1600
BOOT_MS: Final = 1500
RECENT_S: Final = 2 * 3600
STALE_HB_S: Final = 90  # Same three missed beats as the Claude pane.
LAST_MAX: Final = 80
DETAIL_EVENTS: Final = 40
EVENT_MAX: Final = 200
REPORT_MAX: Final = 2000
JSON_MAX: Final = 4 * 1024 * 1024
CACHE_MAX: Final = 256
RUN_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
CLAUDE_SESSION: Final = "CLAUDE_CODE_SESSION_ID"
PROTOCOLS: Final = ("2025-06-18", "2026-01-26", "2025-03-26", "2024-11-05")
RES_META: Final = {"ui": {"prefersBorder": True}}
UI_META: Final = {"ui": {"resourceUri": URI}, "openai/outputTemplate": URI}
NO_ARGS: Final[Json] = {"type": "object", "properties": {}, "additionalProperties": False}
RUN_ARG: Final[Json] = {
    "type": "object",
    "properties": {"run": {"type": "string", "description": "the worker's `run` value from crew_status"}},
    "required": ["run"],
    "additionalProperties": False,
}
TOOLS: Final[tuple[Json, ...]] = (
    {
        "name": "crew_panel",
        "title": "Crew side panel",
        "description": (
            "In T3 Code, call once when the first cw worker starts, then pass target to preview_open "
            "with open=true and reuseExistingTab=false. The live board refreshes itself. "
            "Reuse that tab for later workers. Outside T3 Code use crew_board."
        ),
        "inputSchema": NO_ARGS,
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "crew_board",
        "title": "Crew board",
        "description": (
            "Open the live board of this thread's workers, last steps and open questions. "
            "Each call draws another board and the open one refreshes itself, so call this once per thread; "
            "again only when the user asks to reopen it. To check on workers, use crew_status."
        ),
        "inputSchema": NO_ARGS,
        "annotations": {"readOnlyHint": True},
        "_meta": UI_META,
    },
    {
        "name": "crew_status",
        "title": "Crew status",
        "description": "List running cw workers and those finished in the last 2 hours (newest first).",
        "inputSchema": NO_ARGS,
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "crew_detail",
        "title": "Worker detail",
        "description": "Last 40 steps, report tail and acceptance output. `run` comes from crew_status.",
        "inputSchema": RUN_ARG,
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "crew_kill",
        "title": "Stop worker",
        "description": "Stop one running cw worker (its own process only). Refused when it is not a live cw worker.",
        "inputSchema": RUN_ARG,
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False},
    },
    {
        "name": "crew_close_ask",
        "title": "Close ask",
        "description": "Lower the open QUESTION/PERMISSION hand of one worker (same as `cwopen -x`).",
        "inputSchema": RUN_ARG,
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    },
)
BODY_MAX: Final = 64 * 1024
TOOL_NAMES: Final = frozenset(str(t["name"]) for t in TOOLS)


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def read_tail(path: Path, size: int) -> str:
    """The last `size` bytes of a text file ("" when unreadable)."""
    try:
        with path.open("rb") as f:
            _ = f.seek(0, os.SEEK_END)
            _ = f.seek(max(0, f.tell() - size))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


# (size, mtime_ns) -> parsed events, per `.events` file: a poll re-parses only what changed.
_EVENTS: dict[str, tuple[tuple[int, int], tuple[contract.Event, ...]]] = {}


def events_of(base: str) -> tuple[contract.Event, ...]:
    path = Path(f"{base}.events")
    try:
        st = path.stat()
    except OSError:
        return ()
    sig = (st.st_size, st.st_mtime_ns)
    hit = _EVENTS.get(base)
    if hit is not None and hit[0] == sig:
        return hit[1]
    try:
        evs = contract.parse_events(read(path))
    except contract.ContractError:
        evs = ()
    if len(_EVENTS) >= CACHE_MAX:
        _EVENTS.clear()
    _EVENTS[base] = (sig, evs)
    return evs


def last_step(events: Sequence[contract.Event]) -> str:
    for ev in reversed(events):
        if ev.kind == "tool":
            return f"{ev.tool or 'tool'} {ev.arg or ''}".strip()[:LAST_MAX]
        if ev.kind in ("think", "init"):
            return ev.kind
    return events[-1].kind if events else ""


def mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def run_state(meta: contract.Meta, rc: int | None, *, asking: bool, stopped: bool) -> str:
    if asking:
        return "asking"
    state = (
        ("running" if meta.pid <= 0 or platform.is_alive(meta.pid) else "failed")
        if rc is None
        else ("ok" if rc == 0 else "failed")
    )
    return "stopped" if stopped and state in ("running", "failed") else state  # `crew_kill` leaves a `.stopped`


READ_CMD: Final = re.compile(
    r"\s*(rg|fd|eza|ls|wc|head|tail|cat|bat|grep|find|sed -n|git (log|show|diff|status|blame))\b"
)
ACCEPT_S: Final = 1830  # cw's default acceptance timeout plus slack


def tool_pose(tool: str, arg: str) -> str:
    """Pose of a tool call; same table as `kindOf` in hooks/scene.ts."""
    if tool in ("Read", "Grep", "Glob"):
        return "read"
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return "write"
    if tool in ("WebFetch", "WebSearch"):
        return "web"
    return "read" if READ_CMD.match(arg) else "bash"


class Trace:
    """What `runState` in hooks/scene.ts folds out of a run's events."""

    def __init__(self, events: Sequence[contract.Event]) -> None:
        super().__init__()
        self.last_tool = self.denied = self.error = self.result = self.accept = None
        self.accepted = False
        self.trail: list[str] = []
        self.pending = 0
        for ev in events:
            if ev.kind in ("think", "text"):
                self.pending = 0
            self.fold(ev)

    def settle(self, ev: contract.Event) -> None:
        self.pending = max(0, self.pending - 1)
        if ev.kind in ("denied", "error"):
            setattr(self, ev.kind, ev)

    def fold(self, ev: contract.Event) -> None:
        if ev.kind == "tool":
            self.last_tool = ev
            self.pending += 1
            self.trail.append(tool_pose(ev.tool or "", ev.arg or ""))
        elif ev.kind in ("denied", "error", "ok"):
            self.settle(ev)
        elif ev.kind == "result":
            self.result = ev
        elif ev.kind == "init":  # a resume replays the old result before its own init
            self.result, self.pending = None, 0
        elif ev.kind == "accept":
            self.accept = ev
        elif ev.kind == "accept_end":
            self.accept, self.accepted = None, True


def recent(ev: contract.Event | None, ms: int, window_ms: int) -> bool:
    return ev is not None and ms - ev.t < window_ms


def running_pose(meta: contract.Meta, events: Sequence[contract.Event], ms: int) -> tuple[str, int]:
    tr = Trace(events)
    last, start = (events[-1] if events else None), meta.start * 1000
    acc_ms = (meta.acc_tmo + 30 if meta.acc_tmo else ACCEPT_S) * 1000
    testing = tr.accept or (tr.result if tr.result and tr.result.ok and meta.accept and not tr.accepted else None)
    busy = tr.last_tool and (tr.pending > 0 or last is tr.last_tool or recent(tr.last_tool, ms, 1500))
    picks: list[tuple[bool, str, int]] = [
        (recent(testing, ms, acc_ms), "test", testing.t if testing else 0),
        (tr.result is not None, "think", tr.result.t if tr.result else 0),
        (bool(meta.resume) and ms - start < RESUMED_MS, "resumed", start),
        (ms - start < BOOT_MS, "boot", start),
        (recent(tr.denied, ms, 4000), "blocked", tr.denied.t if tr.denied else 0),
        (recent(tr.error, ms, 2500), "error", tr.error.t if tr.error else 0),
        (bool(busy), tr.trail[-1] if tr.trail else "bash", tr.last_tool.t if tr.last_tool else 0),
    ]
    for hit, pose, at in picks:
        if hit:
            return pose, at
    return "think", last.t if last else start


def pose_of(
    meta: contract.Meta, events: Sequence[contract.Event], state: str, end: float, now: float
) -> tuple[str, int]:
    """(pose, since ms) of the creature animation. Ported from `runState` in hooks/scene.ts; pose names are
    the frames/ poses. Finished runs follow the board state: the pane's `ask`/`done`/`failed`, `sleep` once stopped."""
    if state == "running":
        return running_pose(meta, events, int(now * 1000))
    return {"asking": "ask", "ok": "done", "stopped": "sleep"}.get(state, "failed"), int(end * 1000)


def metrics(effort: str, events: Sequence[contract.Event]) -> str:
    ctx = next((e.ctx for e in reversed(events) if e.ctx is not None), None)
    win = next((e.win for e in reversed(events) if e.win), None)
    cost = next((e.cost for e in reversed(events) if e.cost is not None), None)
    passed = next((e.ok for e in reversed(events) if e.kind == "accept_end"), None)
    diff = next((e for e in reversed(events) if e.kind == "diff"), None)
    context = f"{ctx / win:.0%}" if ctx is not None and win else "—"
    price = f"${cost:.4f}" if cost is not None else "—"
    tests = "—" if passed is None else "passed" if passed else "failed"
    lines = f"+{diff.add}/-{diff.del_}" if diff and None not in (diff.add, diff.del_) else "—"
    return f"Effort {effort or '—'} · Context {context} · Cost {price} · Tests {tests} · Lines {lines}"


def owned_meta(meta_file: Path, thread: str) -> contract.Meta | None:
    if not thread or meta_file.is_symlink() or not meta_file.is_file():
        return None
    try:
        meta = contract.parse_meta(read(meta_file))
    except contract.ContractError:
        return None
    return meta if meta.session == thread else None


def resume_command(events: Sequence[contract.Event], role: str, name: str, state: str) -> str | None:
    sid = next((e.sid for e in reversed(events) if e.sid), "")
    if not config.safe_session_id(sid) or sid.startswith("-"):
        return None
    if state == "asking" and config.safe_session_id(name) and not name.startswith("-"):
        return f'cwgo {name}.fix {role} -r {sid} <<< "ANSWER: ..."'
    return f"cw {role} -r {sid}" if state in ("ok", "failed", "asking") else None


def worker(meta_file: Path, now: float, thread: str) -> Json | None:
    base = str(meta_file).removesuffix(".meta")
    meta = owned_meta(meta_file, thread)
    if meta is None:
        return None
    done_file, ask_file = Path(f"{base}.done"), Path(f"{base}.ask")
    rc: int | None = None
    done_at = mtime(done_file)
    if done_at is None:
        heartbeat = mtime(Path(f"{base}.hb"))
        if heartbeat is not None and now - heartbeat > STALE_HB_S:
            return None
    else:
        try:
            rc = contract.parse_done(read(done_file)).rc
        except contract.ContractError:
            rc = 1
    ask = None
    ask_at = None if Path(f"{base}.closed").exists() else mtime(ask_file)
    if ask_at is not None:
        try:
            ask = contract.parse_ask(read(ask_file))
        except contract.ContractError:
            ask = None
    stopped_at = mtime(Path(f"{base}.stopped"))
    state = run_state(meta, rc, asking=ask is not None, stopped=stopped_at is not None)
    end = now
    if state != "running":
        at = stopped_at if state == "stopped" else done_at if done_at is not None else ask_at if ask else None
        end = at if at is not None else mtime(meta_file)
        if end is None:  # the run was archived while we looked: the next poll will not list it
            return None
    events = events_of(base)
    name = meta.name or Path(base).name
    pose, pose_at = pose_of(meta, events, state, end, now)
    w: Json = {
        "run": Path(base).name,
        "name": name,
        "role": str(meta.role),
        "provider": str(meta.provider),
        "model": meta.model,
        "state": state,
        "pose": pose,
        "poseAt": pose_at,
        "rc": rc,
        "start": meta.start,
        "end": int(end),
        "elapsed": max(0, int(end - meta.start)),
        "last": last_step(events),
        "metrics": metrics(meta.effort, events),
        "routing": next((ev.note for ev in events if ev.kind == "routing"), None),
        "task": meta.task[:LAST_MAX],
        "session": meta.session,
        "ask": None,
    }
    if ask is not None:
        w["ask"] = {"kind": str(ask.kind), "text": ask.text}
    w["resume"] = resume_command(events, meta.role, name, state)
    return w


def stale(base: Path, live: set[str], now: float) -> bool:
    """A finished run past the window, found by stats alone: its files need not be parsed."""
    if base.name in live or Path(f"{base}.ask").exists():
        return False
    at = mtime(Path(f"{base}.done")) or mtime(Path(f"{base}.meta"))
    return at is not None and now - at > RECENT_S


def board_config(thread: str) -> config.Config:
    return config.current_for("CW_LOG_DIR", "CW_CREATURES", env={**os.environ, CLAUDE_SESSION: thread})


def workers(thread: str, now: float | None = None) -> list[Json]:
    """Running/asking workers and those done in the last RECENT_S, newest first; only for this lead."""
    if not config.safe_session_id(thread):
        return []
    now = time.time() if now is None else now
    cfg = board_config(thread)
    logs = config.log_dir(cfg)
    live: set[str] = set()
    with contextlib.suppress(OSError):
        live = {f.name for f in (logs / "live").iterdir()}
    found: list[Json] = []
    for f in logs.glob("*.meta"):
        base = Path(str(f).removesuffix(".meta"))
        if stale(base, live, now):
            continue
        try:
            w = worker(f, now, thread)
        except OSError:  # a file vanished between the listing and the read: the next poll sees it whole
            continue
        if w is not None:
            found.append({**w, "creatures": cfg.creatures})
    shown = [w for w in found if w["state"] in ("running", "asking") or now - cast("int", w["end"]) <= RECENT_S]
    shown.sort(key=lambda w: cast("int", w["start"]), reverse=True)
    return shown


def summary(ws: Sequence[Json]) -> str:
    if not ws:
        return "No cw workers in the last 2 hours."
    lines = [
        f"{w['name']} {w['role']} {w['provider']}/{w['model']} {w['state']} {w['elapsed']}s {w['last']}".rstrip()
        for w in ws
    ]
    for w in ws:
        if w["ask"]:
            hint = f" -> {w['resume']}" if w["resume"] else ""
            lines.append(f"ASK {w['name']}: {cast('Json', w['ask'])['text']}{hint}")
    running = sum(w["state"] == "running" for w in ws)
    asking = sum(w["state"] == "asking" for w in ws)
    return "\n".join([f"{running} running · {asking} needs input", *lines])


def status_result(thread: str) -> Json:
    if not thread:
        return reply("Missing host thread ID.", {"workers": [], "thread": "", "budget": "", "now": int(time.time())})
    ws = workers(thread)
    ledger = board_config(thread).daily_budget
    balance = ""
    if ledger:
        try:
            balance = f"Local estimate · {ledger.remaining()} cents remaining today"
        except budget.BudgetError:
            balance = "Local budget unavailable"
    return {
        "content": [{"type": "text", "text": summary(ws) + ("\n" + balance if balance else "")}],
        "structuredContent": {"workers": ws, "budget": balance, "now": int(time.time()), "thread": thread},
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


class BadRunError(Exception):
    """The `run` argument is not a known run."""


def run_base(params: Json, thread: str) -> tuple[str, Path]:
    """(run, log base path) of the call's `run` argument. It is untrusted: only a plain name of an existing
    `.meta` in the log dir passes; it is never joined into a path before that check."""
    args = params.get("arguments")
    run = cast("Json", args).get("run") if isinstance(args, dict) else None
    if not isinstance(run, str) or RUN_NAME.fullmatch(run) is None or ".." in run:
        msg = "run must be a worker's run name from crew_status (letters, digits, . _ -)"
        raise BadRunError(msg)
    base = config.log_dir(board_config(thread)) / run
    if owned_meta(Path(f"{base}.meta"), thread) is None:
        msg = f"unknown run: {run}"
        raise BadRunError(msg)
    return run, base


def reply(text: str, structured: Json) -> Json:
    return {"content": [{"type": "text", "text": text}], "structuredContent": structured}


def refuse(message: str) -> Json:
    return reply(message, {"ok": False, "message": message})


def accept(message: str) -> Json:
    return reply(message, {"ok": True, "message": message})


def event_text(ev: contract.Event) -> str:
    if ev.kind == "tool":
        return f"{ev.tool or 'tool'} {ev.arg or ''}".strip()[:EVENT_MAX]
    if ev.kind == "result":
        return f"{'ok' if ev.ok else 'failed'} {ev.sub or ''}".strip()
    return (ev.note or ev.sub or "")[:EVENT_MAX]


def report_of(base: Path) -> str:
    """The tail of the worker's report: `.json` result, else the raw `.log`."""
    jf = Path(f"{base}.json")
    try:
        if jf.stat().st_size <= JSON_MAX:
            text = read(jf)
            value = cast("object", json.loads(text)) if text else None
            if isinstance(value, dict) and isinstance(res := cast("Json", value).get("result"), str):
                return res.strip()[-REPORT_MAX:]
    except (OSError, ValueError):
        pass
    return read_tail(Path(f"{base}.log"), REPORT_MAX).strip()[-REPORT_MAX:]


def detail_result(params: Json, thread: str) -> Json:
    run, base = run_base(params, thread)
    w = worker(Path(f"{base}.meta"), time.time(), thread)
    if w is None:
        return reply(f"run {run} is unreadable", {"ok": False, "message": f"run {run} is unreadable", "worker": None,
                                                  "events": [], "report": ""})  # fmt: skip
    evs = [{"kind": e.kind, "text": event_text(e)} for e in events_of(str(base))[-DETAIL_EVENTS:]]
    report = report_of(base)
    test = ""
    output = Path(f"{base}.accept")
    if w["rc"] is not None and not output.is_symlink():
        test = "\n".join(read_tail(output, REPORT_MAX * 4).rstrip().splitlines()[-20:])
    lines = [f"{w['name']} {w['role']} {w['provider']}/{w['model']} {w['state']} {w['elapsed']}s"]
    lines += [f"{e['kind']}: {e['text']}".rstrip(": ") for e in evs]
    if report:
        lines += ["", report]
    if test:
        lines += ["", "Acceptance output", test]
    return reply(
        "\n".join(lines), {"ok": True, "message": "", "worker": w, "events": evs, "report": report, "test": test}
    )


def kill_refusal(run: str, base: Path) -> tuple[int, str]:
    """(pid, "") of a worker that may be stopped, else (0, why not)."""
    try:
        meta = contract.parse_meta(read(Path(f"{base}.meta")))
    except contract.ContractError:
        return 0, f"{run}: unreadable .meta; nothing stopped"
    pid = meta.pid
    if Path(f"{base}.done").exists():
        return 0, f"{run} already finished; nothing to stop"
    if pid <= 1 or not platform.is_alive(pid):
        return 0, f"{run}: no live worker process (pid {pid}); nothing to stop"
    try:
        command = platform.command_of(pid)
    except OSError as e:  # no `ps`: without proof that it is a worker, nothing is stopped
        return 0, f"{run}: cannot inspect pid {pid} ({e}); refused"
    if not is_worker_command(command):
        return 0, f"{run}: pid {pid} is not a cw worker (stale or reused pid); refused"
    return pid, ""


def kill_result(params: Json, thread: str) -> Json:
    run, base = run_base(params, thread)
    pid, why = kill_refusal(run, base)
    if not pid:
        return refuse(why)
    try:
        stopped = platform.kill(pid)
    except platform.PlatformError as e:
        return refuse(f"{run}: could not stop pid {pid}: {e}")
    if not stopped:
        return refuse(f"{run}: process {pid} is gone; nothing to stop")
    platform.atomic_write(Path(f"{base}.stopped"), f"{int(time.time())}\n")  # the card reads this: state "stopped"
    return accept(f"stopped {run} (pid {pid})")


def close_ask_result(params: Json, thread: str) -> Json:
    run, base = run_base(params, thread)
    ask = Path(f"{base}.ask")
    try:
        _ = ask.replace(Path(f"{base}.closed"))
    except FileNotFoundError:
        return refuse(f"{run} has no open ask")
    return accept(f"closed the ask of {run}")


TOOL_FNS: Final[dict[str, Callable[[Json, str], Json]]] = {
    "crew_detail": detail_result,
    "crew_kill": kill_result,
    "crew_close_ask": close_ask_result,
}


def call_tool(params: Json, env: Mapping[str, str]) -> Json:
    name = params.get("name")
    if name not in TOOL_NAMES:
        raise RpcError(INVALID_PARAMS, f"unknown tool: {name}")
    # A server may serve several leads. Only the host binds a call to a thread.
    meta = params.get("_meta")
    sid = cast("Json", meta).get("threadId") if isinstance(meta, dict) else None
    if sid is None:
        sid = env.get(CLAUDE_SESSION)
    thread = sid if isinstance(sid, str) and config.safe_session_id(sid) else ""
    if name == "crew_panel":
        return panel_result(thread)
    fn = TOOL_FNS.get(str(name))
    if fn is None:
        return status_result(thread)
    try:
        return fn(params, thread)
    except BadRunError as e:
        none: Json = {"ok": False, "message": str(e)}
        return reply(str(e), {**none, "worker": None, "events": [], "report": ""} if name == "crew_detail" else none)


def sprites() -> str:
    """JSON {"layout": frames/sheet.json, "sheets": {role: data URL}}: one palette sheet of every animation frame per
    role. Without the layout or a role's sheet that role keeps no sprite."""
    try:
        layout = json.loads((ROOT / "frames" / "sheet.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return json.dumps({"layout": None, "sheets": {}})
    found: dict[str, str] = {}
    for role in SPRITE_ROLES:
        try:
            data = (ROOT / "frames" / f"sheet-{role}.png").read_bytes()
        except OSError:
            continue
        found[role] = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    return json.dumps({"layout": layout, "sheets": found}, separators=(",", ":"))


def page() -> str:
    return read(HTML).replace('"__CREW_SPRITES__"', sprites())


def panel_call(raw: bytes, thread: str) -> Json | None:
    try:
        value = cast("object", json.loads(raw))
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    msg = cast("Json", value)
    params = msg.get("params")
    kept = dict(cast("Json", params)) if isinstance(params, dict) else {}
    kept["_meta"] = {"threadId": thread}  # The browser cannot choose another lead.
    return handle({**msg, "params": kept}, {})


def panel_handler(token: str, thread: str) -> type[http.server.BaseHTTPRequestHandler]:
    """The board page at /<token>/ and its tool calls at /<token>/rpc. The token is the only key: other local
    processes and web pages can reach the port, and the page can stop workers."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # type: ignore[reportImplicitOverride]  # noqa: A002, ARG002
            return

        def allowed(self, path: str) -> bool:
            if secrets.compare_digest(self.path.encode(), f"/{token}/{path}".encode()):
                return True
            self.send_error(HTTPStatus.NOT_FOUND)
            return False

        def answer(self, kind: str, text: str) -> None:
            body = text.encode()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                _ = self.wfile.write(body)

        def do_GET(self) -> None:
            if self.allowed(""):
                self.answer("text/html; charset=utf-8", page())

        def do_POST(self) -> None:
            if not self.allowed("rpc"):
                return
            size = self.headers.get("Content-Length", "")
            raw = self.rfile.read(int(size)) if size.isdecimal() and int(size) <= BODY_MAX else b""
            reply = panel_call(raw, thread)
            if reply is None:
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            self.answer("application/json", json.dumps(reply, ensure_ascii=False))

    return Handler


_PANEL: dict[str, tuple[int, str]] = {}  # session -> (port, path): one server per lead, for the life of this process


def panel_result(session: str) -> Json:
    if not session:
        return refuse("Missing host thread ID.")
    if session not in _PANEL:
        token = secrets.token_urlsafe(24)
        # HTTPServer performs a blocking reverse DNS lookup even for a numeric loopback address.
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), panel_handler(token, session))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        _PANEL[session] = (cast("int", server.socket.getsockname()[1]), f"/{token}/")
    port, path = _PANEL[session]
    target = {"kind": "environment-port", "port": port, "path": path}
    text = f"In T3 Code call preview_open with open=true, reuseExistingTab=false and target {json.dumps(target)}"
    return reply(text, {"ok": True, "port": port, "path": path, "target": target})


def read_resource(params: Json, _env: Mapping[str, str]) -> Json:
    if params.get("uri") != URI:
        raise RpcError(NOT_FOUND, f"unknown resource: {params.get('uri')}")
    return {"contents": [{"uri": URI, "mimeType": MIME, "text": page(), "_meta": RES_META}]}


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
    except Exception as e:  # noqa: BLE001 - one bad call must not end the server loop
        return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": INTERNAL, "message": f"internal error: {e!r}"}}


def send(reply: Json) -> None:
    _ = sys.stdout.write(json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n")
    _ = sys.stdout.flush()


def main(argv: Sequence[str]) -> int:
    # Claude Code starts one server per session and names the session in env, not in _meta. Opt-in: a Codex
    # server started from a Claude shell inherits that variable too.
    env = {CLAUDE_SESSION: os.environ.get(CLAUDE_SESSION, "")} if "--claude" in argv else {}
    match argv:
        case ["--claude", "crew_kill" | "crew_close_ask" as name, run]:
            result = call_tool({"name": name, "arguments": {"run": run}}, env)
            action = cast("Json", result["structuredContent"])
            _ = sys.stdout.write(str(action["message"]) + "\n")
            return 0 if action["ok"] else 1
        case _:
            pass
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
