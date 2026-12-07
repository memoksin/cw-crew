"""Parse and serialize every file format cw writes (docs/contract.md). Pure: text in, dataclasses out."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Final, NoReturn, TypeAlias, TypeVar, cast

JsonValue: TypeAlias = "str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None"
Extras: TypeAlias = tuple[tuple[str, JsonValue], ...]
Number: TypeAlias = int | float

FORMAT_VERSION: Final = 1
DEFAULT_TMO: Final = 3600
MAX_RC: Final = 255


class ContractError(ValueError):
    """A line or file does not match its format; `line` is the offending text."""

    def __init__(self, message: str, line: str) -> None:
        super().__init__(f"{message}: {line!r}")
        self.message = message
        self.line = line


class Role(StrEnum):
    SCOUT = "scout"
    CODER = "coder"
    REVIEWER = "reviewer"


class Provider(StrEnum):
    CLAUDE = "claude"
    API = "api"
    CODEX = "codex"
    AGY = "agy"


class EffortSrc(StrEnum):
    DEFAULT = "default"
    FLAG = "flag"
    RESUME = "resume"
    JEV = "jev"


class AskKind(StrEnum):
    QUESTION = "QUESTION"
    PERMISSION = "PERMISSION"


_E = TypeVar("_E", bound=StrEnum)
_MISSING: Final = object()


def _fail(message: str, line: str, cause: BaseException | None = None) -> NoReturn:
    raise ContractError(message, line) from cause


def _reject_constant(name: str) -> NoReturn:
    msg = f"{name} is not JSON"
    raise ValueError(msg)


def _dumps(obj: dict[str, JsonValue]) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


class _Obj:
    """A JSON object being consumed key by key; what is left over becomes `Extras`."""

    def __init__(self, raw: dict[str, object], line: str) -> None:
        super().__init__()
        self._raw = dict(raw)
        self.line = line

    def fail(self, message: str) -> NoReturn:
        _fail(message, self.line)

    def _take(self, key: str) -> object:
        return self._raw.pop(key, _MISSING)

    def _bad(self, key: str, want: str) -> NoReturn:
        self.fail(f"field {key!r} must be {want}")

    def str_(self, key: str, default: str | None = None) -> str:
        v = self._take(key)
        if v is _MISSING and default is not None:
            return default
        if not isinstance(v, str):
            self._bad(key, "a string")
        return v

    def opt_str(self, key: str) -> str | None:
        v = self._take(key)
        if v is _MISSING or v is None:
            return None
        if not isinstance(v, str):
            self._bad(key, "a string")
        return v

    def int_(self, key: str, default: int | None = None) -> int:
        v = self._take(key)
        if v is _MISSING and default is not None:
            return default
        if not isinstance(v, int) or isinstance(v, bool):
            self._bad(key, "an integer")
        return v

    def opt_int(self, key: str) -> int | None:
        v = self._take(key)
        if v is _MISSING or v is None:
            return None
        if not isinstance(v, int) or isinstance(v, bool):
            self._bad(key, "an integer or null")
        return v

    def opt_num(self, key: str) -> Number | None:
        v = self._take(key)
        if v is _MISSING or v is None:
            return None
        if not isinstance(v, int | float) or isinstance(v, bool):
            self._bad(key, "a number or null")
        return v

    def num(self, key: str) -> Number:
        v = self.opt_num(key)
        if v is None:
            self._bad(key, "a number")
        return v

    def bool_(self, key: str, default: bool | None = None) -> bool:  # noqa: FBT001
        v = self._take(key)
        if v is _MISSING and default is not None:
            return default
        if not isinstance(v, bool):
            self._bad(key, "a boolean")
        return v

    def opt_bool(self, key: str) -> bool | None:
        v = self._take(key)
        if v is _MISSING or v is None:
            return None
        if not isinstance(v, bool):
            self._bad(key, "a boolean or null")
        return v

    def enum(self, key: str, cls: type[_E], default: _E | None = None) -> _E:
        v = self._take(key)
        if v is _MISSING and default is not None:
            return default
        try:
            return cls(v)
        except ValueError:
            self._bad(key, f"one of {[m.value for m in cls]}")

    def json(self, key: str) -> JsonValue:
        v = self._take(key)
        if v is _MISSING:
            self._bad(key, "present")
        return cast("JsonValue", v)

    def opt_json(self, key: str) -> JsonValue:
        v = self._take(key)
        return None if v is _MISSING else cast("JsonValue", v)

    def opt_obj(self, key: str) -> _Obj | None:
        v = self._take(key)
        if v is _MISSING or v is None:
            return None
        if not isinstance(v, dict):
            self._bad(key, "an object")
        return _Obj(cast("dict[str, object]", v), self.line)

    def rest(self) -> Extras:
        return tuple((k, cast("JsonValue", v)) for k, v in self._raw.items())


def _parse_object(text: str) -> _Obj:
    line = text.strip()
    try:
        raw = cast("object", json.loads(line, parse_constant=_reject_constant))
    except ValueError as e:
        _fail(f"not json ({e})", line, cause=e)
    if not isinstance(raw, dict):
        _fail("not a JSON object", line)
    return _Obj(cast("dict[str, object]", raw), line)


def _merge(base: dict[str, JsonValue], extra: Extras, known: tuple[str, ...], line: str) -> dict[str, JsonValue]:
    for k, v in extra:
        if k in known:
            _fail(f"unknown-field name {k!r} collides with a known field", line)
        base[k] = v
    return base


def _put(d: dict[str, JsonValue], key: str, value: JsonValue) -> None:
    if value is not None:
        d[key] = value


# --- .meta ----------------------------------------------------------------------------------------------------------

META_KEYS: Final = (
    "name",
    "role",
    "model",
    "provider",
    "session",
    "resume",
    "task",
    "start",
    "tmo",
    "web",
    "pid",
    "effort",
    "effort_src",
    "effort_p",
    "effort_jev",
    "maxt",
    "branch",
    "wt",
    "cont",
    "contract",
    "quota",
    "accept",
    "acc_tmo",
    "v",
)
QUOTA_KEYS: Final = ("home", "bucket", "five", "week")


@dataclass(frozen=True, slots=True)
class Quota:
    """Percent REMAINING (unlike CodexLimits, which is percent used). None = no reading."""

    home: str
    bucket: str
    five: int | None
    week: int | None
    extra: Extras = ()


@dataclass(frozen=True, slots=True)
class Meta:
    """`RUN.meta`. Times in seconds. Only role/model/provider/start are required on parse; the rest default."""

    role: Role
    model: str
    provider: Provider
    start: int
    name: str = ""
    session: str = ""
    resume: str = ""
    task: str = ""
    tmo: int = DEFAULT_TMO
    web: bool = False
    pid: int = 0
    effort: str = ""
    effort_src: EffortSrc = EffortSrc.DEFAULT
    effort_p: str = ""
    effort_jev: str = ""
    maxt: int = 0
    branch: str = ""
    wt: str = ""
    cont: bool = False
    contract: int = 2
    quota: Quota | None = None
    accept: bool = False
    acc_tmo: int | None = None
    v: int | None = None
    extra: Extras = ()


def parse_meta(text: str) -> Meta:
    o = _parse_object(text)
    q = o.opt_obj("quota")
    quota = (
        None
        if q is None
        else Quota(
            home=q.str_("home"), bucket=q.str_("bucket"), five=q.opt_int("five"), week=q.opt_int("week"), extra=q.rest()
        )
    )
    return Meta(
        name=o.str_("name", ""),
        role=o.enum("role", Role),
        model=o.str_("model"),
        provider=o.enum("provider", Provider),
        session=o.str_("session", ""),
        resume=o.str_("resume", ""),
        task=o.str_("task", ""),
        start=o.int_("start"),
        tmo=o.int_("tmo", DEFAULT_TMO),
        web=o.bool_("web", default=False),
        pid=o.int_("pid", 0),
        effort=o.str_("effort", ""),
        effort_src=o.enum("effort_src", EffortSrc, EffortSrc.DEFAULT),
        effort_p=o.str_("effort_p", ""),
        effort_jev=o.str_("effort_jev", ""),
        maxt=o.int_("maxt", 0),
        branch=o.str_("branch", ""),
        wt=o.str_("wt", ""),
        cont=o.bool_("cont", default=False),
        contract=o.int_("contract", 2),
        quota=quota,
        accept=o.bool_("accept", default=False),
        acc_tmo=o.opt_int("acc_tmo"),
        v=o.opt_int("v"),
        extra=o.rest(),
    )


def serialize_meta(m: Meta) -> str:
    d: dict[str, JsonValue] = {
        "name": m.name,
        "role": m.role.value,
        "model": m.model,
        "provider": m.provider.value,
        "session": m.session,
        "resume": m.resume,
        "task": m.task,
        "start": m.start,
        "tmo": m.tmo,
        "web": m.web,
        "pid": m.pid,
        "effort": m.effort,
        "effort_src": m.effort_src.value,
        "effort_p": m.effort_p,
        "effort_jev": m.effort_jev,
        "maxt": m.maxt,
        "branch": m.branch,
        "wt": m.wt,
        "cont": m.cont,
        "contract": m.contract,
    }
    if m.quota is not None:
        q = m.quota
        d["quota"] = _merge(
            {"home": q.home, "bucket": q.bucket, "five": q.five, "week": q.week}, q.extra, QUOTA_KEYS, q.home
        )
    if m.accept:
        d["accept"] = True
    _put(d, "acc_tmo", m.acc_tmo)
    _put(d, "v", m.v)
    return _dumps(_merge(d, m.extra, META_KEYS, m.name)) + "\n"


def stamp_meta(m: Meta) -> Meta:
    """Same meta with the format version set (`v` is appended after every other field, so readers ignore it)."""
    return replace(m, v=FORMAT_VERSION)


# --- .events --------------------------------------------------------------------------------------------------------

EVENT_KEYS: Final = (
    "e",
    "t",
    "ok",
    "sub",
    "sid",
    "tool",
    "arg",
    "note",
    "ctx",
    "mid",
    "turns",
    "denied",
    "out",
    "cost",
    "cin",
    "nin",
    "win",
    "add",
    "del",
    "files",
    "rc",
)
_REQUIRED: Final = {
    "init": ("sid",),
    "tool": ("tool", "arg"),
    "result": ("ok", "sub"),
    "diff": ("add", "del_", "files"),
    "accept_end": ("ok", "rc"),
}


@dataclass(frozen=True, slots=True)
class Event:
    """One `.events` line. `kind` is `e`; `t` is ms. Fields per kind: see docs/contract.md. `del_` is JSON `del`."""

    kind: str
    t: int
    ok: bool | None = None
    sub: str | None = None
    sid: str | None = None
    tool: str | None = None
    arg: str | None = None
    note: str | None = None
    ctx: int | None = None
    mid: str | None = None
    turns: int | None = None
    denied: int | None = None
    out: int | None = None
    cost: Number | None = None
    cin: int | None = None
    nin: int | None = None
    win: int | None = None
    add: int | None = None
    del_: int | None = None
    files: int | None = None
    rc: int | None = None
    extra: Extras = ()


def _check_event(ev: Event, line: str) -> None:
    missing = [k.rstrip("_") for k in _REQUIRED.get(ev.kind, ()) if getattr(ev, k) is None]
    if missing:
        _fail(f"event {ev.kind!r} lacks {missing}", line)


def parse_event(line: str) -> Event:
    o = _parse_object(line)
    ev = Event(
        kind=o.str_("e"),
        t=o.int_("t"),
        ok=o.opt_bool("ok"),
        sub=o.opt_str("sub"),
        sid=o.opt_str("sid"),
        tool=o.opt_str("tool"),
        arg=o.opt_str("arg"),
        note=o.opt_str("note"),
        ctx=o.opt_int("ctx"),
        mid=o.opt_str("mid"),
        turns=o.opt_int("turns"),
        denied=o.opt_int("denied"),
        out=o.opt_int("out"),
        cost=o.opt_num("cost"),
        cin=o.opt_int("cin"),
        nin=o.opt_int("nin"),
        win=o.opt_int("win"),
        add=o.opt_int("add"),
        del_=o.opt_int("del"),
        files=o.opt_int("files"),
        rc=o.opt_int("rc"),
        extra=o.rest(),
    )
    _check_event(ev, o.line)
    return ev


def serialize_event(ev: Event) -> str:
    _check_event(ev, ev.kind)
    d: dict[str, JsonValue] = {"e": ev.kind}
    for key, value in (
        ("ok", ev.ok),
        ("sub", ev.sub),
        ("sid", ev.sid),
        ("tool", ev.tool),
        ("arg", ev.arg),
        ("note", ev.note),
        ("ctx", ev.ctx),
        ("mid", ev.mid),
        ("turns", ev.turns),
        ("denied", ev.denied),
        ("out", ev.out),
        ("cost", ev.cost),
        ("cin", ev.cin),
        ("nin", ev.nin),
        ("win", ev.win),
        ("add", ev.add),
        ("del", ev.del_),
        ("files", ev.files),
        ("rc", ev.rc),
    ):
        _put(d, key, value)
    d["t"] = ev.t
    return _dumps(_merge(d, ev.extra, EVENT_KEYS, ev.kind))


def parse_events(text: str) -> tuple[Event, ...]:
    """Blank lines are skipped; a last line without `\\n` that is cut-off JSON is skipped (writer mid-line)."""
    lines = text.split("\n")
    last = len(lines) - 1
    out: list[Event] = []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        if i == last:  # no trailing newline: the writer may still be on this line
            try:
                _ = json.loads(line)
            except ValueError:
                continue
        out.append(parse_event(line))
    return tuple(out)


def serialize_events(evs: tuple[Event, ...]) -> str:
    return "".join(serialize_event(e) + "\n" for e in evs)


# --- .ask / .done / markers / one-line files ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Ask:
    kind: AskKind
    text: str

    @property
    def tool(self) -> str | None:
        """`Bash` of `Bash(npm test) -- why`; None for a question."""
        if self.kind is not AskKind.PERMISSION or "(" not in self.text:
            return None
        return self.text.partition("(")[0]


_ASK_PREFIX: Final = {AskKind.QUESTION: "QUESTION:", AskKind.PERMISSION: "PERMISSION:"}


def parse_ask(text: str) -> Ask:
    """The writer stores a bare question and `PERMISSION: ...`; a `QUESTION: ` prefix is tolerated."""
    body = text.removesuffix("\n")
    if "\n" in body:
        _fail("an .ask file is one line", body)
    kind = AskKind.QUESTION
    for k, prefix in _ASK_PREFIX.items():
        if body.startswith(prefix):
            kind = k
            body = body.removeprefix(prefix).lstrip()
            break
    if not body.strip():
        _fail("empty ask", text)
    return Ask(kind=kind, text=body)


def serialize_ask(a: Ask) -> str:
    if not a.text.strip() or "\n" in a.text:
        _fail("ask text must be one non-empty line", a.text)
    if a.kind is AskKind.PERMISSION:
        return f"PERMISSION: {a.text}\n"
    if a.text.startswith(tuple(_ASK_PREFIX.values())):
        _fail("a question must not start with a kind prefix", a.text)
    return f"{a.text}\n"


@dataclass(frozen=True, slots=True)
class Done:
    """`.done`: cw's rc after schema adjustment (not the process exit code), 0..255."""

    rc: int


def parse_done(text: str) -> Done:
    body = text.strip()
    if not re.fullmatch(r"\d+", body) or int(body) > MAX_RC:
        _fail(f"a .done file holds an integer 0..{MAX_RC}", text)
    return Done(rc=int(body))


def serialize_done(d: Done) -> str:
    if not 0 <= d.rc <= MAX_RC:
        _fail(f"rc out of range 0..{MAX_RC}", str(d.rc))
    return f"{d.rc}\n"


@dataclass(frozen=True, slots=True)
class Marker:
    """An empty file whose mtime is the data: `.hb`, `live/RUN`, `.api-spent`, `.archived`, `NAME.seen`."""


def parse_marker(text: str) -> Marker:
    if text:
        _fail("a marker file is empty", text)
    return Marker()


def serialize_marker(_m: Marker) -> str:
    return ""


@dataclass(frozen=True, slots=True)
class OneLine:
    """`dirs/<sid>` (work dir), `dirs/<sid>.codex` (model slug), `dirs/<sid>.agy` (agy home), `.codex-models.plan`."""

    value: str


def parse_one_line(text: str) -> OneLine:
    body = text.removesuffix("\n")
    if not body or "\n" in body:
        _fail("expected exactly one non-empty line", text)
    return OneLine(value=body)


def serialize_one_line(o: OneLine) -> str:
    if not o.value or "\n" in o.value:
        _fail("expected exactly one non-empty line", o.value)
    return f"{o.value}\n"


@dataclass(frozen=True, slots=True)
class Lead:
    """`dirs/lead-<session>`: ms epoch the pane wrote (no newline); only its mtime is read."""

    epoch_ms: int


def parse_lead(text: str) -> Lead:
    body = text.strip()
    if not re.fullmatch(r"\d+", body):
        _fail("expected an ms epoch", text)
    return Lead(epoch_ms=int(body))


def serialize_lead(lead: Lead) -> str:
    return str(lead.epoch_ms)


@dataclass(frozen=True, slots=True)
class Pid:
    """`NAME.pid`, `NAME.rv.pid`: integer + newline."""

    pid: int


def parse_pid(text: str) -> Pid:
    body = text.strip()
    if not re.fullmatch(r"\d+", body):
        _fail("expected a pid", text)
    return Pid(pid=int(body))


def serialize_pid(p: Pid) -> str:
    return f"{p.pid}\n"


@dataclass(frozen=True, slots=True)
class TextFile:
    """Free text kept as is: `.accept`, `NAME.task`, `NAME.out`, `NAME.rv.out`."""

    text: str


def parse_text(text: str) -> TextFile:
    return TextFile(text=text)


def serialize_text(t: TextFile) -> str:
    return t.text


@dataclass(frozen=True, slots=True)
class Verdict:
    """`.verdict` (cwmark). Only `ok` is read by cwstats."""

    ok: bool
    note: str = ""
    t: int = 0
    extra: Extras = ()


def parse_verdict(text: str) -> Verdict:
    o = _parse_object(text)
    return Verdict(ok=o.bool_("ok"), note=o.str_("note", ""), t=o.int_("t", 0), extra=o.rest())


def serialize_verdict(v: Verdict) -> str:
    return _dumps(_merge({"ok": v.ok, "note": v.note, "t": v.t}, v.extra, ("ok", "note", "t"), v.note)) + "\n"


# --- dirs/ JSON and TSV state ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CodexLimits:
    """`dirs/.codex-limits`: percent USED (meta quota and `.agy-usage` are percent remaining). May be decimal."""

    five: Number
    week: Number | None
    plan: str
    extra: Extras = ()

    def five_remaining(self) -> int:
        return 100 - int(self.five)  # cw truncates with ${used%.*}

    def week_remaining(self) -> int | None:
        return None if self.week is None else 100 - int(self.week)


def parse_codex_limits(text: str) -> CodexLimits:
    o = _parse_object(text)
    return CodexLimits(five=o.num("five"), week=o.opt_num("week"), plan=o.str_("plan"), extra=o.rest())


def serialize_codex_limits(lim: CodexLimits) -> str:
    d: dict[str, JsonValue] = {"five": lim.five, "week": lim.week, "plan": lim.plan}
    return _dumps(_merge(d, lim.extra, ("five", "week", "plan"), lim.plan)) + "\n"


CODEX_MODEL_KEYS: Final = ("slug", "visibility", "context_window", "effective_context_window_percent")


@dataclass(frozen=True, slots=True)
class CodexModel:
    slug: str
    visibility: str | None = None
    context_window: int | None = None
    effective_context_window_percent: int | None = None
    extra: Extras = ()


@dataclass(frozen=True, slots=True)
class CodexModels:
    """`dirs/.codex-models`: `codex debug models` output, a bare array or `{"models":[...]}` (`wrapped`)."""

    models: tuple[CodexModel, ...]
    wrapped: bool = True
    extra: Extras = ()


def _parse_codex_model(raw: object, line: str) -> CodexModel:
    if not isinstance(raw, dict):
        _fail("a model entry must be an object", line)
    o = _Obj(cast("dict[str, object]", raw), line)
    return CodexModel(
        slug=o.str_("slug"),
        visibility=o.opt_str("visibility"),
        context_window=o.opt_int("context_window"),
        effective_context_window_percent=o.opt_int("effective_context_window_percent"),
        extra=o.rest(),
    )


def parse_codex_models(text: str) -> CodexModels:
    line = text.strip()
    try:
        raw = cast("object", json.loads(line, parse_constant=_reject_constant))
    except ValueError as e:
        _fail(f"not json ({e})", line, cause=e)
    if isinstance(raw, list):
        return CodexModels(models=tuple(_parse_codex_model(m, line) for m in cast("list[object]", raw)), wrapped=False)
    if not isinstance(raw, dict):
        _fail("expected an array or an object with `models`", line)
    o = _Obj(cast("dict[str, object]", raw), line)
    models = o.json("models")
    if not isinstance(models, list):
        _fail("`models` must be an array", line)
    return CodexModels(models=tuple(_parse_codex_model(m, line) for m in models), wrapped=True, extra=o.rest())


def serialize_codex_models(m: CodexModels) -> str:
    items: list[JsonValue] = []
    for x in m.models:
        d: dict[str, JsonValue] = {"slug": x.slug}
        _put(d, "visibility", x.visibility)
        _put(d, "context_window", x.context_window)
        _put(d, "effective_context_window_percent", x.effective_context_window_percent)
        items.append(_merge(d, x.extra, CODEX_MODEL_KEYS, x.slug))
    if not m.wrapped:
        if m.extra:
            _fail("a bare model array cannot carry extra fields", str(m.extra))
        return _dumps_any(items) + "\n"
    return _dumps(_merge({"models": items}, m.extra, ("models",), "models")) + "\n"


def _dumps_any(v: JsonValue) -> str:
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True, slots=True)
class AgyUsageRow:
    """`bucket<TAB>label<TAB>NN%<TAB>reset`: `remaining` is percent REMAINING; `reset` (ISO) is unread."""

    bucket: str
    label: str
    remaining: int
    reset: str | None = None


@dataclass(frozen=True, slots=True)
class AgyUsage:
    rows: tuple[AgyUsageRow, ...]


_PERCENT: Final = re.compile(r"(\d+)%")
_AGY_MIN_COLS: Final = 3
_AGY_MAX_COLS: Final = 4


def parse_agy_usage(text: str) -> AgyUsage:
    rows: list[AgyUsageRow] = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        cols = line.split("\t")
        if not _AGY_MIN_COLS <= len(cols) <= _AGY_MAX_COLS:
            _fail("expected 3 or 4 tab-separated columns", line)
        m = _PERCENT.fullmatch(cols[2])
        if m is None:
            _fail("column 3 must be NN%", line)
        rows.append(
            AgyUsageRow(
                bucket=cols[0], label=cols[1], remaining=int(m[1]), reset=cols[3] if len(cols) > _AGY_MIN_COLS else None
            )
        )
    return AgyUsage(rows=tuple(rows))


def serialize_agy_usage(u: AgyUsage) -> str:
    out: list[str] = []
    for r in u.rows:
        cols = [r.bucket, r.label, f"{r.remaining}%"]
        if r.reset is not None:
            cols.append(r.reset)
        line = "\t".join(cols)
        if "\n" in line or "\t" in r.bucket + r.label or (r.reset is not None and "\t" in r.reset):
            _fail("a TSV field holds a tab or newline", line)
        out.append(line + "\n")
    return "".join(out)


# --- .json (result, Claude shape) -----------------------------------------------------------------------------------

RESULT_KEYS: Final = (
    "type",
    "subtype",
    "is_error",
    "result",
    "session_id",
    "num_turns",
    "usage",
    "modelUsage",
    "permission_denials",
)


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    output_tokens: int = 0
    extra: Extras = ()


@dataclass(frozen=True, slots=True)
class ModelUsage:
    model: str
    context_window: int | None = None
    extra: Extras = ()


@dataclass(frozen=True, slots=True)
class Denial:
    tool_name: str
    tool_input: JsonValue = None
    extra: Extras = ()


@dataclass(frozen=True, slots=True)
class RunResult:
    """`RUN.json`. Key order differs per provider, so only the typed core is guaranteed; the rest is `extra`."""

    subtype: str = ""
    is_error: bool = False
    result: str = ""
    session_id: str = ""
    num_turns: int = 0
    usage: Usage = Usage()
    model_usage: tuple[ModelUsage, ...] = ()
    permission_denials: tuple[Denial, ...] = ()
    extra: Extras = ()


def _parse_usage(u: _Obj | None) -> Usage:
    if u is None:
        return Usage()
    return Usage(
        input_tokens=u.int_("input_tokens", 0),
        cache_creation_input_tokens=u.int_("cache_creation_input_tokens", 0),
        cache_read_input_tokens=u.int_("cache_read_input_tokens", 0),
        output_tokens=u.int_("output_tokens", 0),
        extra=u.rest(),
    )


def _parse_model_usage(o: _Obj | None) -> tuple[ModelUsage, ...]:
    if o is None:
        return ()
    out: list[ModelUsage] = []
    for model in list(o.rest()):
        inner = o.opt_obj(model[0])
        if inner is None:
            o.fail(f"modelUsage[{model[0]!r}] must be an object")
        out.append(ModelUsage(model=model[0], context_window=inner.opt_int("contextWindow"), extra=inner.rest()))
    return tuple(out)


def _parse_denials(raw: JsonValue, line: str) -> tuple[Denial, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        _fail("permission_denials must be an array", line)
    out: list[Denial] = []
    for item in raw:
        if not isinstance(item, dict):
            _fail("a permission denial must be an object", line)
        d = _Obj(cast("dict[str, object]", item), line)
        out.append(Denial(tool_name=d.str_("tool_name"), tool_input=d.json("tool_input"), extra=d.rest()))
    return tuple(out)


def parse_result(text: str) -> RunResult:
    o = _parse_object(text)
    if o.str_("type") != "result":
        o.fail('expected "type":"result"')
    subtype = o.str_("subtype", "")
    is_error = o.bool_("is_error", default=False)
    result = o.str_("result", "")
    session_id = o.str_("session_id", "")
    num_turns = o.int_("num_turns", 0)
    usage = _parse_usage(o.opt_obj("usage"))
    model_usage = _parse_model_usage(o.opt_obj("modelUsage"))
    denials = _parse_denials(o.opt_json("permission_denials"), o.line)
    return RunResult(
        subtype=subtype,
        is_error=is_error,
        result=result,
        session_id=session_id,
        num_turns=num_turns,
        usage=usage,
        model_usage=model_usage,
        permission_denials=denials,
        extra=o.rest(),
    )


def serialize_result(r: RunResult) -> str:
    u = r.usage
    usage = _merge(
        {
            "input_tokens": u.input_tokens,
            "cache_creation_input_tokens": u.cache_creation_input_tokens,
            "cache_read_input_tokens": u.cache_read_input_tokens,
            "output_tokens": u.output_tokens,
        },
        u.extra,
        ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"),
        r.session_id,
    )
    models: dict[str, JsonValue] = {}
    for m in r.model_usage:
        inner = _merge({}, m.extra, ("contextWindow",), m.model)
        _put(inner, "contextWindow", m.context_window)
        models[m.model] = inner
    denials: list[JsonValue] = [
        _merge(
            {"tool_name": d.tool_name, "tool_input": d.tool_input}, d.extra, ("tool_name", "tool_input"), d.tool_name
        )
        for d in r.permission_denials
    ]
    d: dict[str, JsonValue] = {
        "type": "result",
        "subtype": r.subtype,
        "is_error": r.is_error,
        "result": r.result,
        "session_id": r.session_id,
        "num_turns": r.num_turns,
        "usage": usage,
        "modelUsage": models,
        "permission_denials": denials,
    }
    return _dumps(_merge(d, r.extra, RESULT_KEYS, r.session_id)) + "\n"


def _loose_int(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _loose_obj(v: object) -> dict[str, object]:
    return cast("dict[str, object]", v) if isinstance(v, dict) else {}


def parse_result_loose(text: str) -> RunResult | None:
    """`RUN.json` read the way cw's jq reads it: wrong-typed fields become defaults; None if it is not an object."""
    try:
        o = _load_object(text)
    except ContractError:
        return None
    if o.get("type") != "result":
        return None
    try:
        return parse_result(text)
    except ContractError:
        pass  # a field of the wrong type: fall back to field-by-field defaults below
    u = _loose_obj(o.get("usage"))
    raw_denials = o.get("permission_denials")
    denials = cast("list[object]", raw_denials) if isinstance(raw_denials, list) else []
    return RunResult(
        subtype=_text(o.get("subtype")),
        is_error=o.get("is_error") is True,
        result=_text(o.get("result")),
        session_id=_text(o.get("session_id")),
        num_turns=_loose_int(o.get("num_turns")),
        usage=Usage(
            input_tokens=_loose_int(u.get("input_tokens")),
            cache_creation_input_tokens=_loose_int(u.get("cache_creation_input_tokens")),
            cache_read_input_tokens=_loose_int(u.get("cache_read_input_tokens")),
            output_tokens=_loose_int(u.get("output_tokens")),
        ),
        model_usage=tuple(ModelUsage(model=k) for k in _loose_obj(o.get("modelUsage"))),
        permission_denials=tuple(
            Denial(tool_name=_text(d.get("tool_name")), tool_input=cast("JsonValue", d.get("tool_input")))
            for d in map(_loose_obj, denials)
        ),
    )


def result_object(text: str) -> dict[str, object] | None:
    """`RUN.json` as a plain object (what classify reads); None when empty, `null` or not an object."""
    try:
        return _load_object(text)
    except ContractError:
        return None


def _jq_text(v: object) -> str:
    """jq string interpolation / `-r` output of a value."""
    if isinstance(v, str):
        return v
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def result_report(text: str) -> str:
    """The report cw prints: `.result // "(no result: <subtype>)"` of RUN.json (raises ContractError if no object)."""
    o = _load_object(text)
    r = o.get("result")
    if r is None or r is False:
        return f"(no result: {_jq_text(o.get('subtype'))})"
    return _jq_text(r)


PROVIDER_LIMIT_TEXT: Final = "Provider limit reached"


def provider_limit_result(existing: RunResult | None, *, session_id: str, model: str, subtype: str) -> RunResult:
    """The `.json` cw leaves when a provider runs dry: the run's own result (or a stub) forced to an error."""
    base = existing or RunResult(result=PROVIDER_LIMIT_TEXT, session_id=session_id)
    return replace(
        base,
        is_error=True,
        subtype=subtype,
        model_usage=base.model_usage or (ModelUsage(model=model),),
    )


# --- .ask from a report ---------------------------------------------------------------------------------------------

_ASK_LINE: Final = {
    kind: re.compile(rf"^[ \t\n\v\f\r*_>`-]*{word}:[ \t\n\v\f\r*]*(.*)$")
    for kind, word in ((AskKind.QUESTION, "QUESTION"), (AskKind.PERMISSION, "PERMISSION"))
}
_NOT_AN_ASK: Final = re.compile(r"none|none[.,: ].*|n/a.*|-|", re.DOTALL)


def _last_ask(report: str, kind: AskKind) -> str:
    found = [m[1] for line in report.split("\n") if (m := _ASK_LINE[kind].match(line))]
    text = found[-1] if found else ""
    return "" if _NOT_AN_ASK.fullmatch(text.lower()) else text


def ask_from_report(report: str) -> Ask | None:
    """The report's last `QUESTION:` / `PERMISSION:` line (PERMISSION wins); None for none, n/a, `-` or empty."""
    perm = _last_ask(report, AskKind.PERMISSION)
    if perm:
        return Ask(kind=AskKind.PERMISSION, text=perm)
    question = _last_ask(report, AskKind.QUESTION)
    return Ask(kind=AskKind.QUESTION, text=question) if question else None


# --- stderr lines of cw ([cw ...] lines, also fleet NAME.err) -------------------------------------------------------

_ROLES: Final = "scout|coder|reviewer"
_FULL: Final = re.compile(
    rf"\[cw ({_ROLES}) (\S+) effort=(\w+)\((default|flag|resume|jev)\) rc=(\d+) (\S+) sid=(\S*) turns=(\S+) "
    r"new_in=(\d+) cache_r=(\d+) out=(\d+) denied=(\d+) (\d+)s"
    r"(?: accept=(pass|FAIL\(rc=\d+\)|FAIL\(output\)))?(?: schema=(pass|FAIL))? log=(.+\.json)\]"
)
_SHORT: Final = re.compile(rf"\[cw ({_ROLES}) (\S+) rc=(\d+)(?: sid=(\S+))? (\d+)s log=(.+\.err)\]")
_WT: Final = re.compile(r"\[cw WT (\S+) dir=(.+)  merge: cwwt diff\|apply\|rm (\S+)\]")
_ASK: Final = re.compile(r"\[cw ASK sid=(\S*) q=(.*)\]")
_PERM: Final = re.compile(r"\[cw PERM sid=(\S*) req=(.*)\]")
_DENIED: Final = re.compile(r"\[cw DENIED (\S+) (.*)\]")
_TURN_LIMIT: Final = re.compile(r"cw: turn limit hit after (\d+)s, auto-continuing sid=(\S+) \((\d+) left\)")


@dataclass(frozen=True, slots=True)
class Accept:
    """`accept=pass`, `accept=FAIL(rc=N)` (rc set) or `accept=FAIL(output)` (rc None)."""

    passed: bool
    rc: int | None = None


@dataclass(frozen=True, slots=True)
class MetaLine:
    """Normal-end line. `model` is the resolved id (the meta `.model` is an alias); `log` is the `.json` path."""

    role: Role
    model: str
    effort: str
    effort_src: EffortSrc
    rc: int
    sub: str
    sid: str
    turns: str
    new_in: int
    cache_r: int
    out: int
    denied: int
    seconds: int
    log: str
    accept: Accept | None = None
    schema: bool | None = None


@dataclass(frozen=True, slots=True)
class MetaLineShort:
    """No-JSON line (worker died / timeout): `model` is the meta alias, `log` is the `.err` path."""

    role: Role
    model: str
    rc: int
    sid: str | None
    seconds: int
    log: str


@dataclass(frozen=True, slots=True)
class WorktreeLine:
    name: str
    dir: str


@dataclass(frozen=True, slots=True)
class AskLine:
    sid: str
    q: str


@dataclass(frozen=True, slots=True)
class PermLine:
    sid: str
    req: str


@dataclass(frozen=True, slots=True)
class DeniedLine:
    tool: str
    tool_input: str


@dataclass(frozen=True, slots=True)
class TurnLimitNote:
    seconds: int
    sid: str
    left: int


@dataclass(frozen=True, slots=True)
class Note:
    """Any other line: free `cw: ...` text nobody parses."""

    text: str


ErrLine: TypeAlias = MetaLine | MetaLineShort | WorktreeLine | AskLine | PermLine | DeniedLine | TurnLimitNote | Note


def _parse_accept(s: str) -> Accept:
    if s == "pass":
        return Accept(passed=True)
    m = re.fullmatch(r"FAIL\(rc=(\d+)\)", s)
    return Accept(passed=False, rc=int(m[1]) if m else None)


def parse_err_line(line: str) -> ErrLine:
    if line.startswith("[cw "):
        return _parse_cw_line(line)
    m = _TURN_LIMIT.fullmatch(line)
    if m:
        return TurnLimitNote(seconds=int(m[1]), sid=m[2], left=int(m[3]))
    return Note(text=line)


def _parse_cw_line(line: str) -> ErrLine:
    if m := _FULL.fullmatch(line):
        return MetaLine(
            role=Role(m[1]),
            model=m[2],
            effort=m[3],
            effort_src=EffortSrc(m[4]),
            rc=int(m[5]),
            sub=m[6],
            sid=m[7],
            turns=m[8],
            new_in=int(m[9]),
            cache_r=int(m[10]),
            out=int(m[11]),
            denied=int(m[12]),
            seconds=int(m[13]),
            accept=_parse_accept(m[14]) if m[14] else None,
            schema=None if m[15] is None else m[15] == "pass",
            log=m[16],
        )
    if m := _SHORT.fullmatch(line):
        return MetaLineShort(role=Role(m[1]), model=m[2], rc=int(m[3]), sid=m[4], seconds=int(m[5]), log=m[6])
    if (m := _WT.fullmatch(line)) and m[1] == m[3]:
        return WorktreeLine(name=m[1], dir=m[2])
    if m := _ASK.fullmatch(line):
        return AskLine(sid=m[1], q=m[2])
    if m := _PERM.fullmatch(line):
        return PermLine(sid=m[1], req=m[2])
    if m := _DENIED.fullmatch(line):
        return DeniedLine(tool=m[1], tool_input=m[2])
    _fail("not a known [cw ...] line", line)


def _accept_text(a: Accept) -> str:
    if a.passed:
        return "pass"
    return "FAIL(output)" if a.rc is None else f"FAIL(rc={a.rc})"


def _single_line(line: str, what: str) -> str:
    if "\n" in line:
        _fail(f"{what} must be one line", line)
    return line


def _token(value: str, what: str) -> str:
    if re.search(r"\s", value):
        _fail(f"{what} must not hold whitespace", value)
    return value


def serialize_err_line(line: ErrLine) -> str:  # noqa: C901
    match line:
        case MetaLine():
            acc = "" if line.accept is None else f" accept={_accept_text(line.accept)}"
            sch = "" if line.schema is None else f" schema={'pass' if line.schema else 'FAIL'}"
            text = (
                f"[cw {line.role.value} {_token(line.model, 'model')} effort={line.effort}({line.effort_src.value})"
                f" rc={line.rc} {_token(line.sub, 'sub')} sid={_token(line.sid, 'sid')}"
                f" turns={_token(line.turns, 'turns')}"
                f" new_in={line.new_in} cache_r={line.cache_r} out={line.out} denied={line.denied}"
                f" {line.seconds}s{acc}{sch} log={line.log}]"
            )
        case MetaLineShort():
            sid = "" if line.sid is None else f" sid={_token(line.sid, 'sid')}"
            text = (
                f"[cw {line.role.value} {_token(line.model, 'model')} rc={line.rc}{sid} {line.seconds}s log={line.log}]"
            )
        case WorktreeLine():
            text = f"[cw WT {_token(line.name, 'name')} dir={line.dir}  merge: cwwt diff|apply|rm {line.name}]"
        case AskLine():
            text = f"[cw ASK sid={_token(line.sid, 'sid')} q={line.q}]"
        case PermLine():
            text = f"[cw PERM sid={_token(line.sid, 'sid')} req={line.req}]"
        case DeniedLine():
            text = f"[cw DENIED {_token(line.tool, 'tool')} {line.tool_input}]"
        case TurnLimitNote():
            sid = _token(line.sid, "sid")
            text = f"cw: turn limit hit after {line.seconds}s, auto-continuing sid={sid} ({line.left} left)"
        case Note():
            if not line.text.strip() or line.text.startswith("[cw ") or _TURN_LIMIT.fullmatch(line.text):
                _fail("not a free-text note", line.text)
            text = line.text
    _ = _single_line(text, "a cw line")
    if parse_err_line(text) != line:
        _fail("value does not survive its own serialization", text)
    return text


def parse_err(text: str) -> tuple[ErrLine, ...]:
    """Every non-blank line; `[cw ...]` lines that match no format raise, other lines are `Note`s."""
    return tuple(parse_err_line(ln) for ln in text.split("\n") if ln.strip())


def serialize_err(lines: tuple[ErrLine, ...]) -> str:
    return "".join(serialize_err_line(ln) + "\n" for ln in lines)


def parse_cw_copy(text: str) -> tuple[str, ...]:
    """`<repo>/.cw-copy`: one path per line, `#` starts a comment, trailing blanks and empty lines dropped."""
    paths: list[str] = []
    for raw in text.splitlines():
        entry = raw.partition("#")[0].rstrip()
        if entry:
            paths.append(entry)
    return tuple(paths)


# --- lenient readers for cwstats ------------------------------------------------------------------------------------
# cwstats reads every run it finds, including hand-made or older ones: a missing field is "", 0 or None, and a line
# that is not JSON is skipped. Only a file that is not a JSON object at all raises ContractError.

RUN_FILE: Final = re.compile(r"(\d{8}-\d{6}-\w+-\d+)\.(meta|json|done|ask|events|verdict)", re.ASCII)
_MIN_BODY: Final = 2


def split_run_file(name: str) -> tuple[str, str] | None:
    """`RUN.ext` -> (RUN, ext) for the run files cwstats counts; None for anything else (`-next` runs included)."""
    m = RUN_FILE.fullmatch(name)
    return None if m is None else (m.group(1), m.group(2))


def _truthy(v: object) -> bool:
    return bool(v) and v != "0"


def _number(v: object, default: Number) -> Number:
    return v if isinstance(v, int | float) and not isinstance(v, bool) else default


def _opt_number(v: object) -> Number | None:
    return v if isinstance(v, int | float) and not isinstance(v, bool) else None


def _text(v: object) -> str:
    return v if isinstance(v, str) else ""


def _load_object(text: str) -> dict[str, object]:
    line = text.strip()
    try:
        raw = cast("object", json.loads(line, parse_constant=_reject_constant))
    except ValueError as e:
        _fail(f"not json ({e})", line, cause=e)
    if not isinstance(raw, dict):
        _fail("not a JSON object", line)
    return cast("dict[str, object]", raw)


@dataclass(frozen=True, slots=True)
class StatsMeta:
    role: str
    model: str
    session: str
    resume: str
    task: str
    start: Number
    effort: str
    effort_src: str
    effort_jev: str


def parse_stats_meta(text: str) -> StatsMeta:
    o = _load_object(text)
    return StatsMeta(
        role=_text(o.get("role")),
        model=_text(o.get("model")),
        session=_text(o.get("session")),
        resume=_text(o.get("resume")),
        task=_text(o.get("task")),
        start=_number(o.get("start"), 0),
        effort=_text(o.get("effort")),
        effort_src=_text(o.get("effort_src")),
        effort_jev=_text(o.get("effort_jev")),
    )


@dataclass(frozen=True, slots=True)
class StatsResult:
    subtype: str
    is_error: bool
    num_turns: Number
    cost: Number | None
    duration_ms: Number | None
    session_id: str


def parse_stats_result(text: str) -> StatsResult | None:
    """`.json` for cwstats; None when the file is empty (the run produced no result)."""
    if len(text) <= _MIN_BODY:
        return None
    o = _load_object(text)
    return StatsResult(
        subtype=_text(o.get("subtype")),
        is_error=_truthy(o.get("is_error")),
        num_turns=_number(o.get("num_turns"), 0),
        cost=_opt_number(o.get("total_cost_usd")),
        duration_ms=_opt_number(o.get("duration_ms")),
        session_id=_text(o.get("session_id")),
    )


def parse_stats_done(text: str) -> int | None:
    """`.done` for cwstats: the leading digits of the first line, None when there are none (empty file included)."""
    m = re.match(r"\d+", text.split("\n", 1)[0])
    return None if m is None else int(m.group())


@dataclass(frozen=True, slots=True)
class StatsEvents:
    last_t: Number
    accept_ok: int
    accept_total: int


def parse_stats_events(text: str) -> StatsEvents:
    last_t: Number = 0
    ok = total = 0
    for line in text.split("\n"):
        try:
            o = _load_object(line)
        except ContractError:
            continue
        last_t = max(last_t, _number(o.get("t"), 0))
        if o.get("e") == "accept_end":
            total += 1
            ok += _truthy(o.get("ok"))
    return StatsEvents(last_t=last_t, accept_ok=ok, accept_total=total)


def parse_stats_verdict(text: str) -> bool | None:
    """`.verdict` for cwstats: None = not marked (empty or not an object), else whether the lead marked it right."""
    if len(text) <= _MIN_BODY:
        return None
    try:
        o = _load_object(text)
    except ContractError:
        return None
    return _truthy(o.get("ok"))


# --- lenient readers of fleet NAME.err --------------------------------------------------------------------------------
# The fleet tools grep these files; real ones hold `[cw ...]` lines the strict parser above rejects, so they read by
# the same patterns the bash tools used and never raise.

_RESULT_START: Final = re.compile(rf"\[cw (?:{_ROLES}) ")
_REQUEST_START: Final = re.compile(r"\[cw (?:ASK|PERM) ")
_ROLE_OF: Final = re.compile(rf"\[cw ({_ROLES}) ")
_LINE_SID: Final = re.compile(r".* sid=([^ ]+) ")
_INFO: Final = re.compile(r".* (sid=[^ ]+) (turns=[0-9]+).* ([0-9]+s)( accept=[^ ]+)? log=.*")
_LOG_BASE: Final = re.compile(r".* log=(.+)\.json\]$")


def _lines(text: str) -> list[str]:
    return text.split("\n")


def is_result_line(line: str) -> bool:
    """A worker's end line (full or no-JSON form): `[cw <role> `."""
    return _RESULT_START.match(line) is not None


def last_result_line(text: str) -> str | None:
    found = [ln for ln in _lines(text) if is_result_line(ln)]
    return found[-1] if found else None


def last_request_line(text: str) -> str | None:
    """The last `[cw ASK ` / `[cw PERM ` line."""
    found = [ln for ln in _lines(text) if _REQUEST_START.match(ln)]
    return found[-1] if found else None


def has_line_starting(text: str, prefix: str) -> bool:
    return any(ln.startswith(prefix) for ln in _lines(text))


def last_role(text: str) -> str | None:
    roles = [m[1] for ln in _lines(text) if (m := _ROLE_OF.match(ln))]
    return roles[-1] if roles else None


def line_sid(line: str) -> str:
    """The last ` sid=X ` of the line; "" when it has none (an empty `sid=` counts as none)."""
    m = _LINE_SID.match(line)
    return m[1] if m else ""


def has_rc(line: str, rc: int) -> bool:
    return f" rc={rc} " in line


def result_info(line: str) -> str:
    """`<N>s turns=<T> sid=<S>[ accept=<A>]` as cwls shows it; "" when the line is not in the full form."""
    m = _INFO.fullmatch(line)
    return f"{m[3]} {m[2]} {m[1]}{m[4] or ''}" if m else ""


def log_base(line: str) -> str | None:
    """The run's log path without `.json` (`.ask` and `.meta` sit beside it); None if the line has no such log."""
    m = _LOG_BASE.match(line)
    return m[1] if m else None


def meta_resume(text: str) -> str:
    """`.meta` `resume` (the session a run continued); "" when absent. Other fields are not checked."""
    return _parse_object(text).str_("resume", "")


def parse_rate_limits_reply(text: str) -> CodexLimits | None:
    """`codex app-server` reply to `account/rateLimits/read`; None when it carries no five-hour reading (an error)."""
    result = _parse_object(text).opt_obj("result")
    limits = result.opt_obj("rateLimits") if result else None
    if limits is None:
        return None
    primary, secondary = limits.opt_obj("primary"), limits.opt_obj("secondary")
    five = primary.opt_num("usedPercent") if primary else None
    if five is None:
        return None
    week = secondary.opt_num("usedPercent") if secondary else None
    return CodexLimits(five=five, week=week, plan=limits.opt_str("planType") or "")
