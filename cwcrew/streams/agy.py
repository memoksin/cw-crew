"""Agy `--output-format stream-json` -> events (the `agyev` filter in bin/cw) and a Claude-shaped result."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from cwcrew.classify import AGY_LIMIT_RE, NOMODEL_RE
from cwcrew.contract import Denial, Event, ModelUsage, RunResult, Usage
from cwcrew.streams import (
    ARG_MAX,
    LineParser,
    Summary,
    first_truthy,
    integer,
    is_dict,
    items,
    json_value,
    obj,
    opt_int,
    opt_str,
    string,
    tostring,
)

if TYPE_CHECKING:
    from cwcrew.streams import Clock, Obj

DENIED_RE: Final = re.compile(r"permission|denied|not permitted", re.IGNORECASE)
_RESPONSE_LIMIT_RE: Final = re.compile(r"RESOURCE_EXHAUSTED|quota", re.IGNORECASE)
_SUCCESS: Final = "SUCCESS"


def _first_string_param(params: object) -> str:
    values = list(obj(params).values()) if is_dict(params) else items(params)
    return next((v for v in values if isinstance(v, str)), "")[:ARG_MAX]


class AgyStream:
    def __init__(self, clock: Clock, *, model: str) -> None:
        super().__init__()
        self._clock = clock
        self._model = model
        self._lines = LineParser()
        self._result: Obj | None = None
        self._turns = 0

    def feed(self, line: str) -> list[Event]:
        o = self._lines.parse(line)
        if o is None:
            return []
        kind = o.get("event")
        if kind == "init":
            return [Event(kind="init", t=self._clock(), sid=string(o.get("conversation_id")))]
        if kind == "step_update":
            return self._step(obj(o.get("step_update")))
        if kind == "result" and isinstance(o.get("result"), dict):
            return [self._result_event(obj(o.get("result")))]
        return []

    def finish(self, stderr: str = "") -> Summary:
        r = self._result
        if r is None:
            return Summary(run=None, bad_lines=self._lines.bad)
        response = string(r.get("response"))
        usage = obj(r.get("usage"))
        if r.get("status") != _SUCCESS:
            if AGY_LIMIT_RE.search(stderr) or _RESPONSE_LIMIT_RE.search(response):
                subtype = "usage_limit"
            elif NOMODEL_RE.search(stderr) or NOMODEL_RE.search(response):
                subtype = "model_unavailable"
            else:
                subtype = string(r.get("status")).lower()
        else:
            subtype = "empty_response" if response == "" else "success"
        denials = tuple(
            Denial(
                tool_name=string(d.get("action")),
                tool_input={"display": json_value(d.get("display_name"))},
            )
            for d in map(obj, items(r.get("denied_actions")))
        )
        run = RunResult(
            subtype=subtype,
            is_error=r.get("status") != _SUCCESS or response == "",
            result=response,
            session_id=string(r.get("conversation_id")),
            num_turns=self._turns,
            usage=Usage(
                input_tokens=integer(usage.get("input_tokens")),
                cache_read_input_tokens=integer(usage.get("cache_read_tokens")),
                output_tokens=integer(usage.get("output_tokens")),
            ),
            model_usage=(ModelUsage(model=self._model),),
            permission_denials=denials,
        )
        return Summary(run=run, bad_lines=self._lines.bad)

    def _step(self, step: Obj) -> list[Event]:
        kind, state = step.get("step_type"), step.get("state")
        if kind == "tool":
            if state == "ACTIVE":
                info = obj(step.get("tool_info"))
                return [
                    Event(
                        kind="tool",
                        t=self._clock(),
                        tool=string(step.get("tool_name")),
                        arg=_first_string_param(info.get("parameters")),
                    )
                ]
            if state == "DONE":
                return [Event(kind="ok", t=self._clock())]
            if state == "ERROR":
                why = tostring(first_truthy(step.get("error"), step.get("tool_info")) or "")
                return [Event(kind="denied" if DENIED_RE.search(why) else "error", t=self._clock())]
            return []
        if kind == "agent_response" and state == "DONE":
            self._turns += 1
            usage = obj(step.get("usage"))
            ctx = integer(usage.get("input_tokens")) + integer(usage.get("cache_read_tokens"))
            return [Event(kind="text", t=self._clock(), ctx=ctx)]
        return []

    def _result_event(self, r: Obj) -> Event:
        self._result = r
        usage = obj(r.get("usage"))
        response = string(r.get("response"))
        status = opt_str(r.get("status"))
        return Event(
            kind="result",
            t=self._clock(),
            ok=status == _SUCCESS and response != "",
            sub=(status or "").lower(),
            sid=opt_str(r.get("conversation_id")),
            turns=self._turns,
            denied=len(items(r.get("denied_actions"))),
            out=opt_int(usage.get("output_tokens")),
            cin=opt_int(usage.get("cache_read_tokens")),
            nin=integer(usage.get("input_tokens")),
        )
