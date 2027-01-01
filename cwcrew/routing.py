from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Final

from cwcrew.failure import Failure
from cwcrew.profiles import Profile


class RoutingError(ValueError):
    """A request or priority list that cannot be routed at all."""


class Provider(StrEnum):
    AGY = "agy"
    CODEX = "codex"
    API = "api"
    CLAUDE = "claude"


Candidate = Provider | Profile


class Role(StrEnum):
    SCOUT = "scout"
    CODER = "coder"
    REVIEWER = "reviewer"


class SessionKind(StrEnum):
    NONE = "none"
    CLAUDE = "claude"
    CODEX = "codex"
    AGY = "agy"


_CODEX_FAMILY = {1: "luna", 2: "sol", 3: "astra"}
_CODEX_FALLBACK = {"luna": "gpt-6-luna", "sol": "gpt-6.2-sol", "astra": "gpt-6.3-astra"}
_LAST_LEVEL = 3
HANDOFF: Final = "Hand the tree to a fresh worker: rerun in the same dir with -P claude (or another provider)."
_FAIL_NEXT = {
    Failure.AUTH: "Sign in again (`claude` login, or check CW_API_KEY with `cw doctor`), then rerun with -r SID.",
    Failure.REFUSAL: "Reword the task so it asks for allowed work, then rerun.",
    Failure.UNKNOWN: "Read the run log named in the meta line (log=...), fix the cause, then rerun with -r SID.",
}
_DRY = {Failure.LIMIT: "usage_limit", Failure.MODEL: "model_unavailable"}


def parse_priority(text: str) -> tuple[Provider, ...]:
    """Parse `agy:codex:api:claude` (CW_PRIORITY); same errors as bin/cw."""
    if not text:
        msg = "empty provider list"
        raise RoutingError(msg)
    names = text.split(":")
    if names[-1] == "":
        msg = "empty provider name"
        raise RoutingError(msg)
    found: list[Provider] = []
    for name in names:
        try:
            found.append(Provider(name))
        except ValueError:
            msg = f"unknown provider: {name}"
            raise RoutingError(msg) from None
    return tuple(found)


@dataclass(frozen=True)
class Request:
    role: Role
    level: int
    priority: tuple[Candidate, ...]
    grants: bool = False
    schema: bool = False
    forced: Candidate | None = None
    resume_id: str = ""
    resume_kind: SessionKind = SessionKind.NONE
    resume_model: str = ""
    pinned: Profile | None = None
    web: bool = False
    skip: tuple[Candidate, ...] = ()
    floor: int = 0  # no -M given: a provider without `level` may run down to this level before it is skipped

    @property
    def levels(self) -> tuple[int, ...]:
        """The levels one provider may run this request at, strongest first."""
        return tuple(range(self.level, (self.floor or self.level) - 1, -1))

    def __post_init__(self) -> None:
        if not 1 <= self.level <= _LAST_LEVEL:
            msg = f"level must be 1-3, got {self.level}"
            raise RoutingError(msg)
        if not 0 <= self.floor <= self.level:
            msg = f"floor must be 0-{self.level}, got {self.floor}"
            raise RoutingError(msg)
        if not self.priority and self.forced is None:
            msg = "empty provider list"
            raise RoutingError(msg)


@dataclass(frozen=True)
class CodexLimits:
    five: float
    week: float
    plan: str = ""


@dataclass(frozen=True)
class CodexModelInfo:
    slug: str
    listed: bool


@dataclass(frozen=True)
class CodexReading:
    installed: bool
    limits: CodexLimits | None = None
    catalog: tuple[CodexModelInfo, ...] | None = None
    pins: tuple[tuple[str, str], ...] = ()
    max_used: float = 100


@dataclass(frozen=True)
class AgyReading:
    installed: bool
    sandbox_exec: bool
    network: bool = True  # the box leaves agy its network (its model traffic shares the box)
    five_left: float | None = None
    week_left: float | None = None
    min_left: float = 2
    model: str = "gemini-4-hydrogen"


@dataclass(frozen=True)
class ApiReading:
    key_present: bool
    spent_until: float | None = None


@dataclass(frozen=True)
class ClaudeModels:
    scout: str = "haiku"
    coder: str = "sonnet"
    reviewer: str = "sonnet"


@dataclass(frozen=True)
class Readings:
    codex: CodexReading = field(default_factory=lambda: CodexReading(installed=False))
    agy: AgyReading = field(default_factory=lambda: AgyReading(installed=False, sandbox_exec=False))
    api: ApiReading = field(default_factory=lambda: ApiReading(key_present=False))
    claude: ClaudeModels = field(default_factory=ClaudeModels)
    now: float = 0
    claude_installed: bool = True
    blocked: dict[str, str] = field(default_factory=dict[str, str])
    need_price: bool = False  # an API budget is set: a profile model without a price cannot run


@dataclass(frozen=True)
class Skip:
    provider: Candidate
    reason: str


def _skipped_text(skipped: tuple[Skip, ...]) -> str:
    return "; ".join(f"skipped {s.provider.value}: {s.reason}" for s in skipped)


@dataclass(frozen=True)
class Decision:
    provider: Candidate
    model: str
    skipped: tuple[Skip, ...]
    request: Request
    readings: Readings
    level: int = 0  # the level it runs at, one of request.levels

    def describe(self) -> str:
        """The `provider=...` line bin/cw prints to stderr."""
        extra = f" ({_skipped_text(self.skipped)})" if self.skipped else ""
        return f"provider={self.provider.value}{extra}"


@dataclass(frozen=True)
class NoProvider:
    skipped: tuple[Skip, ...]
    note: str = ""

    @property
    def message(self) -> str:
        return _skipped_text(self.skipped) or self.note or "no provider left"


@dataclass(frozen=True)
class Stop:
    failure: Failure
    message: str


def _num(x: float) -> str:
    return str(int(x)) if x == int(x) else str(x)


def role_model(role: Role, level: int, models: ClaudeModels) -> str:
    if level == 1:
        return models.scout
    if level == _LAST_LEVEL:
        return "opus"
    return models.reviewer if role is Role.REVIEWER else models.coder


def _codex_model(family: str, codex: CodexReading, *, with_fallback: bool) -> str:
    pin = dict(codex.pins).get(family, "")
    if pin:
        return pin
    pattern = re.compile(rf"^gpt-(\d+(?:\.\d+)*)-{family}$")
    best: tuple[tuple[int, ...], str] | None = None
    for m in codex.catalog or ():
        hit = pattern.match(m.slug) if m.listed else None
        if hit:
            key = tuple(int(n) for n in hit.group(1).split("."))
            if best is None or key >= best[0]:
                best = (key, m.slug)
    if best:
        return best[1]
    return _CODEX_FALLBACK[family] if with_fallback else ""


def _first(checks: tuple[tuple[bool, str], ...]) -> str:
    return next((reason for hit, reason in checks if hit), "")


def _codex_limit_why(r: Request, c: CodexReading, limits: CodexLimits) -> str:
    used = max(limits.five, limits.week)
    family = _CODEX_FAMILY[r.level]
    no_model = not r.resume_id and c.catalog is not None and not _codex_model(family, c, with_fallback=False)
    return _first(
        (
            (int(used) >= c.max_used, f"Codex limit at {_num(used)}% used"),
            (no_model, f"no Codex {family} model on this plan ({limits.plan or 'unknown'})"),
        )
    )


def codex_precheck(r: Request, *, installed: bool) -> str:
    """Why codex cannot run before any limit reading; "" means the probe is worth its cost."""
    return _first(
        (
            (r.grants, "-a grants need a Claude tier"),
            (not installed, "codex not on PATH"),
            (
                bool(r.resume_id) and r.resume_kind is not SessionKind.CODEX,
                f"session {r.resume_id} is not a Codex session",
            ),
        )
    )


def _codex_why(r: Request, rd: Readings) -> str:
    c = rd.codex
    early = codex_precheck(r, installed=c.installed) or _first(
        ((c.limits is None, "no Codex limit reading (signed in? codex login)"),)
    )
    if early or c.limits is None:
        return early
    return _codex_limit_why(r, c, c.limits)


def _agy_quota_why(a: AgyReading) -> str:
    five = 100 if a.five_left is None else a.five_left
    week = 100 if a.week_left is None else a.week_left
    f5 = "?" if a.five_left is None else _num(a.five_left)
    fw = "?" if a.week_left is None else _num(a.week_left)
    return _first(
        (
            (a.five_left is None and a.week_left is None, "no agy quota reading (signed in? run agy once)"),
            (five < a.min_left or week < a.min_left, f"Gemini quota at {f5}% (5h) / {fw}% (week) left"),
        )
    )


def agy_precheck(r: Request, *, installed: bool, sandbox_exec: bool, network: bool = True) -> str:
    """Why agy cannot run before any quota reading; "" means the probe is worth its cost."""
    return _first(
        (
            (r.role is Role.REVIEWER, "agy runs scouts and coders only"),
            (r.level == _LAST_LEVEL, "agy (Gemini Hydrogen) is level 2"),
            (r.grants, "-a grants need a Claude tier"),
            (r.schema, "-S needs another provider"),
            (not sandbox_exec, "agy runs only inside sandbox-exec (macOS)"),
            (not network, "agy needs the network for its model: the sandbox setting turns it off for agy"),
            (not installed, "agy not on PATH"),
            (
                bool(r.resume_id) and r.resume_kind is not SessionKind.AGY,
                f"session {r.resume_id} is not an agy session",
            ),
        )
    )


def _agy_why(r: Request, rd: Readings) -> str:
    a = rd.agy
    return agy_precheck(r, installed=a.installed, sandbox_exec=a.sandbox_exec, network=a.network) or _agy_quota_why(a)


def _api_why(rd: Readings) -> str:
    if not rd.api.key_present:
        return "no API key"
    if rd.api.spent_until is not None and rd.now < rd.api.spent_until:
        return "API credit spent"
    return ""


def _profile_why(p: Profile, r: Request, rd: Readings) -> str:
    model = r.resume_model or p.models.get(str(r.level), "")
    return _first(((not model, "no model for level"), (rd.need_price and model not in p.prices, "unknown model price")))


def _why(p: Candidate, r: Request, rd: Readings) -> str:  # noqa: PLR0911
    if p.value in rd.blocked:
        return rd.blocked[p.value]
    if isinstance(p, Profile):
        return _profile_why(p, r, rd)
    if p in (Provider.CLAUDE, Provider.API) and not rd.claude_installed:
        return "claude not on PATH"
    match p:
        case Provider.CODEX:
            return _codex_why(r, rd)
        case Provider.AGY:
            return _agy_why(r, rd)
        case Provider.API:
            return _api_why(rd)
        case Provider.CLAUDE:
            return ""


def _model(p: Candidate, r: Request, rd: Readings) -> str:
    if isinstance(p, Profile):
        return f"{p.name}/{r.resume_model or p.models[str(r.level)]}"
    match p:
        case Provider.CODEX:
            slug = r.resume_model if r.resume_id else _codex_model(_CODEX_FAMILY[r.level], rd.codex, with_fallback=True)
            return f"codex/{slug}"
        case Provider.AGY:
            return f"agy/{rd.agy.model}"
        case Provider.API | Provider.CLAUDE:
            return role_model(r.role, r.level, rd.claude)


def _pin_note(request: Request) -> str:
    """Why a Codex/agy session cannot run where -P forces it; "" when it can."""
    if request.resume_kind not in (SessionKind.CODEX, SessionKind.AGY):
        return ""
    pinned = request.pinned or (Provider.CODEX if request.resume_kind is SessionKind.CODEX else Provider.AGY)
    if request.forced in (None, pinned):
        return ""
    what = "a Codex" if pinned is Provider.CODEX else "an agy"
    return f"{what} session cannot resume on {request.forced.value}: rerun it fresh"


def candidates(request: Request) -> tuple[Candidate, ...]:
    """The providers choose() will try, in order: priority (or -P, or the resumed session's own), after CW_SKIP."""
    if _pin_note(request):
        return ()
    choices = (request.forced,) if request.forced else request.priority
    if request.resume_kind is SessionKind.CODEX:
        choices = (request.pinned or Provider.CODEX,)
    elif request.resume_kind is SessionKind.AGY:
        choices = (Provider.AGY,)
    last = request.skip[-1] if request.skip else None
    start = choices.index(last) + 1 if last in choices else 0
    return tuple(p for p in choices[start:] if p not in request.skip)


def choose(request: Request, readings: Readings) -> Decision | NoProvider:
    """Pick the first usable provider; every provider passed over comes back with its reason."""
    note = _pin_note(request)
    if note:
        return NoProvider((), note)
    skipped: list[Skip] = []
    for p in candidates(request):
        why = ""
        for level in request.levels:
            at = replace(request, level=level, floor=0)
            why = _why(p, at, readings)
            if not why:
                return Decision(p, _model(p, at, readings), tuple(skipped), request, readings, level)
        skipped.append(Skip(p, why))
    return NoProvider(tuple(skipped))


def hop_request(decision: Decision, session_id: str) -> Request:
    """The request a provider hop re-routes with: this provider skipped, a Claude session resumed."""
    p, r = decision.provider, decision.request
    skip = (*r.skip, p)
    if isinstance(p, Profile) or p in (Provider.CODEX, Provider.AGY):
        return replace(r, resume_id="", resume_kind=SessionKind.NONE, resume_model="", skip=skip)
    kind = SessionKind.CLAUDE if session_id else SessionKind.NONE
    return replace(r, resume_id=session_id, resume_kind=kind, resume_model="", skip=skip)


def _stop_message(decision: Decision, failure: Failure, *, tree_changed: bool) -> str:
    p, r = decision.provider, decision.request
    if isinstance(p, Profile) or p in (Provider.CODEX, Provider.AGY):
        if failure in _DRY and not r.resume_id and tree_changed and r.role is Role.CODER:
            return f"{p.value} stopped ({_DRY[failure]}) with file changes; not rerunning. {HANDOFF}"
        return ""
    if failure is Failure.MODEL:
        return (
            f"{p} cannot use model {decision.model}; check the CW_*_MODEL settings; not falling back. Set "
            "CW_SCOUT_MODEL / CW_CODER_MODEL / CW_REVIEWER_MODEL to a model this account can use, "
            "or force another provider with -P; see: cw help config"
        )
    if failure in (Failure.AUTH, Failure.REFUSAL, Failure.UNKNOWN):
        return f"{p} failed ({failure.value}); not falling back. {_FAIL_NEXT[failure]}"
    return ""


def _hops(decision: Decision, failure: Failure, *, tree_changed: bool) -> bool:
    p, r = decision.provider, decision.request
    if isinstance(p, Profile) or p in (Provider.CODEX, Provider.AGY):
        return failure in _DRY and not r.resume_id and not (tree_changed and r.role is Role.CODER)
    return failure is Failure.LIMIT


def next_after(
    decision: Decision, failure: Failure, *, session_id: str = "", tree_changed: bool = False
) -> Decision | Stop:
    """Hop after a failed run: codex/agy restart fresh (and only on an unchanged coder tree); claude/api resume."""
    if not _hops(decision, failure, tree_changed=tree_changed):
        return Stop(failure, _stop_message(decision, failure, tree_changed=tree_changed))
    nxt = hop_request(decision, session_id)
    out = choose(nxt, decision.readings)
    return Stop(failure, out.message) if isinstance(out, NoProvider) else out
