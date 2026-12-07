"""Claude / api `--output-format stream-json` -> events (the `ev` filter in bin/cw) and the last `result` line."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from cwcrew.contract import Event, parse_result
from cwcrew.streams import (
    ARG_MAX,
    NOTE_MAX,
    LineParser,
    Summary,
    first_truthy,
    integer,
    items,
    number,
    obj,
    opt_int,
    opt_str,
    string,
    tostring,
    truthy,
)

if TYPE_CHECKING:
    from cwcrew.contract import Number
    from cwcrew.streams import Clock, Obj

DENIED_RE: Final = re.compile(r"permission|denied|not allowed", re.IGNORECASE)
_ARG_KEYS: Final = ("file_path", "path", "command", "pattern", "query", "url")
_MID_LEN: Final = 8


class ClaudeStream:
    def __init__(self, clock: Clock) -> None:
        super().__init__()
        self._clock = clock
        self._lines = LineParser()
        self._result: str | None = None
        self._cost: Number | None = None

    def feed(self, line: str) -> list[Event]:
        o = self._lines.parse(line)
        if o is None:
            return []
        kind = o.get("type")
        if kind == "system" and o.get("subtype") == "init":
            return [Event(kind="init", t=self._clock(), sid=string(o.get("session_id")))]
        if kind == "assistant":
            return self._assistant(obj(o.get("message")))
        if kind == "user":
            return self._user(obj(o.get("message")))
        if kind == "result":
            self._result = line
            self._cost = number(o.get("total_cost_usd"))
            return [self._result_event(o)]
        return []

    def finish(self) -> Summary:
        run = None if self._result is None else parse_result(self._result)
        return Summary(run=run, cost=self._cost, bad_lines=self._lines.bad)

    def _assistant(self, message: Obj) -> list[Event]:
        usage = obj(message.get("usage"))
        ctx = sum(
            integer(usage.get(k)) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        )
        mid = string(message.get("id"))[-_MID_LEN:]
        out: list[Event] = []
        for raw in items(message.get("content")):
            block = obj(raw)
            kind = block.get("type")
            if kind == "tool_use":
                inp = obj(block.get("input"))
                arg = tostring(first_truthy(*(inp.get(k) for k in _ARG_KEYS)) or "")[:ARG_MAX]
                note = tostring(inp.get("description") or "")[:NOTE_MAX]
                out.append(
                    Event(
                        kind="tool",
                        t=self._clock(),
                        tool=string(block.get("name")),
                        arg=arg,
                        note=note or None,
                        ctx=ctx,
                        mid=mid,
                    )
                )
            elif kind in ("thinking", "text"):
                out.append(Event(kind="think" if kind == "thinking" else "text", t=self._clock(), ctx=ctx, mid=mid))
        return out

    def _user(self, message: Obj) -> list[Event]:
        out: list[Event] = []
        for raw in items(message.get("content")):
            block = obj(raw)
            if block.get("type") != "tool_result":
                continue
            if not truthy(block.get("is_error")):
                kind = "ok"
            else:
                kind = "denied" if DENIED_RE.search(tostring(block.get("content"))) else "error"
            out.append(Event(kind=kind, t=self._clock()))
        return out

    def _result_event(self, o: Obj) -> Event:
        usage = obj(o.get("usage"))
        windows = [
            w for m in obj(o.get("modelUsage")).values() if (w := opt_int(obj(m).get("contextWindow"))) is not None
        ]
        return Event(
            kind="result",
            t=self._clock(),
            ok=not truthy(o.get("is_error")),
            sub=string(o.get("subtype")),
            sid=opt_str(o.get("session_id")),
            turns=opt_int(o.get("num_turns")),
            denied=len(items(o.get("permission_denials"))),
            out=opt_int(usage.get("output_tokens")),
            cost=number(o.get("total_cost_usd")),
            cin=opt_int(usage.get("cache_read_input_tokens")),
            nin=integer(usage.get("input_tokens")) + integer(usage.get("cache_creation_input_tokens")),
            win=max(windows) if windows else None,
        )
