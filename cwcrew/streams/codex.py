"""Codex `exec --json` JSONL -> events (`cxev` in bin/cw) and the Claude-shaped result (the `jq -Rsc` after it)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from cwcrew.classify import CODEX_CONTEXT_RE, CODEX_LIMIT_RE, NOMODEL_RE
from cwcrew.contract import Event, ModelUsage, RunResult, Usage
from cwcrew.streams import (
    ARG_MAX,
    NOTE_MAX,
    LineParser,
    Summary,
    integer,
    is_list,
    items,
    json_value,
    loads,
    obj,
    opt_int,
    string,
    tostring,
    truthy,
)

if TYPE_CHECKING:
    from cwcrew.contract import Extras
    from cwcrew.profiles import Price
    from cwcrew.streams import Clock, Obj

DENIED_RE: Final = re.compile(r"Operation not permitted|Permission denied", re.IGNORECASE)
_WORK_RE: Final = re.compile(r"command_execution|file_change|web_search")
_SPACES: Final = re.compile(r"\s+")
_MARKUP: Final = re.compile(r"[*_`#]")
_SHELL_PREFIXES: Final = ("/bin/zsh -lc ", "/bin/bash -lc ")


def _ltrim(text: str, prefix: str) -> str:
    return text.removeprefix(prefix)


def _command_note(command: str) -> str:
    text = _SPACES.sub(" ", command)
    for prefix in _SHELL_PREFIXES:
        text = _ltrim(text, prefix)
    return text[:NOTE_MAX]


def _reasoning_note(item: Obj) -> str | None:
    raw = item.get("text")
    if not truthy(raw):
        raw = item.get("summary")
    if is_list(raw):
        text = " ".join(string(o.get("text")) if (o := obj(x)) and "text" in o else tostring(x) for x in items(raw))
    else:
        text = tostring(raw) if truthy(raw) else ""
    text = _SPACES.sub(" ", _MARKUP.sub("", text)).removeprefix(" ")[:NOTE_MAX]
    return text or None


class CodexStream:
    def __init__(
        self, clock: Clock, *, model: str, win: int = 0, schema: bool = False, rates: Price | None = None
    ) -> None:
        super().__init__()
        self._clock = clock
        self._model = model
        self._win = win
        self._schema = schema
        self._lines = LineParser()
        self._sid: str | None = None
        self._rates = rates
        self._cost: float | None = None
        self._done: Obj | None = None
        self._text = ""
        self._err = ""
        self._work = 0

    def feed(self, line: str) -> list[Event]:
        o = self._lines.parse(line)
        if o is None:
            return []
        kind = o.get("type")
        if kind == "thread.started":
            return [self._init(string(o.get("thread_id")))]
        if kind in ("item.started", "item.completed"):
            item = obj(o.get("item"))
            return self._started(item) if kind == "item.started" else self._completed(item)
        if kind == "turn.completed":
            return [self._turn_completed(obj(o.get("usage")))]
        if kind in ("turn.failed", "error"):
            return self._failed(o, is_turn=kind == "turn.failed")
        return []

    def _failed(self, o: Obj, *, is_turn: bool) -> list[Event]:
        self._err = string(obj(o.get("error")).get("message")) or string(o.get("message"))
        return [Event(kind="result", t=self._clock(), ok=False, sub="failed")] if is_turn else []

    def _init(self, sid: str) -> Event:
        if self._sid is None:
            self._sid = sid
        return Event(kind="init", t=self._clock(), sid=sid, win=self._win)

    def _turn_completed(self, usage: Obj) -> Event:
        self._done = usage
        valid_usage = all(
            type(usage.get(k)) is int and integer(usage[k]) >= 0
            for k in ("input_tokens", "cached_input_tokens", "output_tokens")
        ) and integer(usage["input_tokens"]) >= integer(usage["cached_input_tokens"])
        cached = opt_int(usage.get("cached_input_tokens"))
        if valid_usage and self._rates and not usage.get("cache_write_input_tokens"):
            fresh, read, output = self._rates
            self._cost = (
                (integer(usage["input_tokens"]) - (cached or 0)) * fresh
                + (cached or 0) * read
                + integer(usage["output_tokens"]) * output
            ) / 100_000_000
        return Event(
            cost=self._cost,
            kind="result",
            t=self._clock(),
            ok=True,
            sub="success",
            cin=cached,
            nin=integer(usage.get("input_tokens")) - (cached or 0),
            out=opt_int(usage.get("output_tokens")),
        )

    def finish(self) -> Summary:
        done = self._done is not None
        usage = self._done or {}
        cached = integer(usage.get("cached_input_tokens"))
        if done:
            subtype = "empty_response" if self._text == "" else "success"
        elif CODEX_LIMIT_RE.search(self._err):
            subtype = "usage_limit"
        elif CODEX_CONTEXT_RE.search(self._err):
            subtype = "context_limit"
        elif NOMODEL_RE.search(self._err):
            subtype = "model_unavailable"
        else:
            subtype = "failed"
        extra: Extras = ()
        if self._schema:
            parsed = loads(self._text)
            extra = (("structured_output", json_value(parsed) if truthy(parsed) else None),)
        if self._cost is not None:
            extra = (*extra, ("total_cost_usd", self._cost))
        run = RunResult(
            subtype=subtype,
            is_error=not done or self._text == "",
            result=self._text or self._err,
            session_id=self._sid or "",
            num_turns=1 + self._work,
            usage=Usage(
                input_tokens=integer(usage.get("input_tokens")) - cached,
                cache_read_input_tokens=cached,
                output_tokens=integer(usage.get("output_tokens")),
            ),
            model_usage=(ModelUsage(model=self._model),),
            extra=extra,
        )
        return Summary(run=run, bad_lines=self._lines.bad)

    def _started(self, item: Obj) -> list[Event]:
        kind = item.get("type")
        if kind == "command_execution":
            command = tostring(item.get("command"))
            event = Event(
                kind="tool", t=self._clock(), tool="Bash", arg=command[:ARG_MAX], note=_command_note(command) or None
            )
        elif kind == "file_change":
            changes = items(item.get("changes"))
            path = obj(changes[0]).get("path") if changes else None
            event = Event(kind="tool", t=self._clock(), tool="Edit", arg=tostring(path or "")[:ARG_MAX])
        elif kind == "web_search":
            event = Event(
                kind="tool", t=self._clock(), tool="WebSearch", arg=tostring(item.get("query") or "")[:ARG_MAX]
            )
        else:
            return []
        return [event]

    def _completed(self, item: Obj) -> list[Event]:
        kind = item.get("type")
        if _WORK_RE.search(string(kind)):
            self._work += 1
        if kind == "command_execution":
            if item.get("exit_code") == 0:
                name = "ok"
            else:
                name = "denied" if DENIED_RE.search(string(item.get("aggregated_output"))) else "error"
            return [Event(kind=name, t=self._clock())]
        if kind == "file_change":
            return [Event(kind="error" if item.get("status") == "failed" else "ok", t=self._clock())]
        if kind == "web_search":
            return [Event(kind="ok", t=self._clock())]
        if kind == "reasoning":
            return [Event(kind="think", t=self._clock(), note=_reasoning_note(item))]
        if kind == "agent_message":
            self._text = string(item.get("text"))
            return [Event(kind="text", t=self._clock())]
        return []
