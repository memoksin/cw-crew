"""cwstats: local telemetry report over cw's run logs. `cwstats [--days N] [--export]`."""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypeAlias, cast

from cwcrew import config, contract
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

Number: TypeAlias = contract.Number
Json: TypeAlias = "str | int | float | list[Json] | dict[str, Json] | None"

USAGE: Final = "usage: cwstats [--days N] [--export]"
DAY: Final = 86400
ESCALATION_WINDOW: Final = 21600
MIN_TASK_LEN: Final = 12
TASK_KEY_LEN: Final = 60
TIMEOUT_RC: Final = 142
PERCENT_STEP: Final = 1000
MS_PER_MIN: Final = 60000
CHEAP: Final = 0.01
EFFORT_RANKS: Final = {"low": 1, "medium": 2, "high": 3, "xhigh": 4, "max": 5}
# (pattern, rank), first match wins; 0 = unranked.
MODEL_RANKS: Final = (
    (re.compile(r"haiku|luna"), 1),
    (re.compile(r"claude-sonnet-4-6"), 2),
    (re.compile(r"claude-opus-4-6"), 3),
    (re.compile(r"sonnet|sol"), 4),
    (re.compile(r"opus|astra"), 5),
)
HEADER_1: Final = "ROLE       MODEL                         EFFORT  RUNS  OK%   MTURNS TMO  ASK  ACCEPT    RIGHT  ESC%  ~TURNS ~COST   ~MINS"  # noqa: E501
HEADER_2: Final = "LABEL          RUNS  OK%   RIGHT  ESC%  ~TURNS ~COST"


@dataclass(frozen=True, slots=True)
class Run:
    base: str
    meta: contract.StatsMeta
    result: contract.StatsResult | None
    done_rc: int | None
    has_ask: bool
    right: bool | None
    events: contract.StatsEvents | None

    @property
    def ok(self) -> bool:
        r = self.result
        return r is not None and not r.is_error and r.subtype == "success"

    @property
    def turns(self) -> Number:
        return self.result.num_turns if self.result else 0

    @property
    def cost(self) -> Number | None:
        return self.result.cost if self.result else None

    @property
    def session_id(self) -> str:
        return self.result.session_id if self.result else ""

    @property
    def accepted_runs(self) -> bool:
        return self.events is not None and self.events.accept_total > 0

    @property
    def minutes(self) -> float | None:
        dur = self.result.duration_ms if self.result else None
        if dur is not None and dur > 0:
            ms: Number = dur
        elif self.events is not None and self.events.last_t > 0 and self.meta.start > 0:
            ms = self.events.last_t - self.meta.start * 1000
        else:
            return None
        return ms / MS_PER_MIN if ms > 0 else None


@dataclass(frozen=True, slots=True)
class Row:
    label: str
    role: str
    model: str
    effort: str
    runs: int
    ok: int
    max_turns: int
    timeout: int
    ask: int
    accept_pass: int
    accept_total: int
    right: int
    marked: int
    escalated: int
    med_turns: Number | None
    med_cost: Number | None
    med_mins: Number | None


# --- pure helpers ---------------------------------------------------------------------------------------------------


def round_half_up(x: Number) -> int:
    """jq `round`: halves go away from zero."""
    return math.floor(x + 0.5) if x >= 0 else -math.floor(-x + 0.5)


def tidy(x: Number) -> Number:
    """jq prints 3.0 as 3."""
    return int(x) if isinstance(x, float) and x.is_integer() else x


def effort_rank(effort: str) -> int:
    return EFFORT_RANKS.get(effort, 0)


def model_rank(model: str) -> int:
    for pattern, rank in MODEL_RANKS:
        if pattern.search(model):
            return rank
    return 0


def norm_task(task: str) -> str:
    lowered = "".join(c.lower() if "A" <= c <= "Z" else c for c in task)
    one = re.sub(r"\s+", " ", lowered)
    one = one.removeprefix(" ").removesuffix(" ")
    return one[:TASK_KEY_LEN]


def median(values: Sequence[Number]) -> Number | None:
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    return tidy(s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


def pct(n: int, d: int) -> Number:
    return 0 if d == 0 else tidy(round_half_up(n * PERCENT_STEP / d) / 10)


def num_str(x: Number) -> str:
    return str(tidy(x))


def fmt_cost(cost: Number | None) -> str:
    if cost is None:
        return ""
    if cost < CHEAP:
        return "<$0.01"
    s = num_str(round_half_up(cost * 100) / 100)
    if "." not in s:
        s += ".00"
    elif re.search(r"\.[0-9]$", s):
        s += "0"
    return "$" + s


def fmt_mins(mins: Number | None) -> str:
    return "" if mins is None else f"{round_half_up(mins)}m"


def pad(value: object, n: int) -> str:
    return str(value).ljust(n)[:n]


def rpad(value: object, n: int) -> str:
    return str(value).rjust(n)[-n:]


def escalated_bases(runs: Sequence[Run]) -> frozenset[str]:
    """Runs that were followed by a stronger retry: same task in one session, or a `-e` resume of their session."""
    found: set[str] = set()
    groups: dict[str, list[Run]] = {}
    for r in runs:
        if r.meta.session and len(r.meta.task) >= MIN_TASK_LEN:
            groups.setdefault(r.meta.session, []).append(r)
    for grp in groups.values():
        if len(grp) < 2:  # noqa: PLR2004
            continue
        for a in grp:
            key = norm_task(a.meta.task)
            if any(
                b.meta.start > a.meta.start
                and b.meta.start - a.meta.start <= ESCALATION_WINDOW
                and norm_task(b.meta.task) == key
                and (
                    effort_rank(b.meta.effort) > effort_rank(a.meta.effort)
                    or (model_rank(a.meta.model) > 0 and model_rank(b.meta.model) > model_rank(a.meta.model))
                )
                for b in grp
            ):
                found.add(a.base)
    for b in runs:
        if b.meta.resume and b.meta.effort_src == "flag":
            found.update(
                a.base
                for a in runs
                if a.session_id == b.meta.resume and effort_rank(b.meta.effort) > effort_rank(a.meta.effort)
            )
    return frozenset(found)


def _medians(grp: Sequence[Run]) -> tuple[Number | None, Number | None, Number | None]:
    turns = median([r.turns for r in grp if r.turns > 0])
    cost = median([c for r in grp if (c := r.cost) is not None])
    mins = median([m for r in grp if (m := r.minutes) is not None])
    return turns, cost, mins


def _row(label: str, grp: Sequence[Run], esc: frozenset[str]) -> Row:
    first = grp[0].meta if grp else None
    turns, cost, mins = _medians(grp)
    return Row(
        label=label,
        role=first.role if first else "",
        model=first.model if first else "",
        effort=first.effort if first else "",
        runs=len(grp),
        ok=sum(r.ok for r in grp),
        max_turns=sum(r.result is not None and r.result.subtype == "error_max_turns" for r in grp),
        timeout=sum(r.done_rc == TIMEOUT_RC for r in grp),
        ask=sum(r.has_ask for r in grp),
        accept_pass=sum(
            r.accepted_runs and r.events is not None and r.events.accept_ok == r.events.accept_total for r in grp
        ),
        accept_total=sum(r.accepted_runs for r in grp),
        right=sum(r.right is True for r in grp),
        marked=sum(r.right is not None for r in grp),
        escalated=sum(r.base in esc for r in grp),
        med_turns=turns,
        med_cost=cost,
        med_mins=mins,
    )


def by_role_model_effort(runs: Sequence[Run], esc: frozenset[str]) -> list[Row]:
    groups: dict[str, list[Run]] = {}
    for r in sorted(runs, key=lambda x: f"{x.meta.role}|{x.meta.model}|{x.meta.effort}"):
        groups.setdefault(f"{r.meta.role}|{r.meta.model}|{r.meta.effort}", []).append(r)
    rows = [_row("", g, esc) for g in groups.values()]
    return sorted(rows, key=lambda x: x.role + x.model + x.effort)


def jev_effort(runs: Sequence[Run], esc: frozenset[str]) -> list[Row]:
    jev = [r for r in runs if r.meta.effort_src == "jev"]
    picks: tuple[tuple[str, Callable[[Run], bool]], ...] = (
        ("sure high", lambda r: r.meta.effort == "high"),
        ("stepped down", lambda r: r.meta.effort_jev == "high" and r.meta.effort == "medium"),
        ("medium", lambda r: r.meta.effort == "medium" and r.meta.effort_jev != "high"),
        ("low", lambda r: r.meta.effort == "low"),
    )
    return [_row(label, [r for r in jev if keep(r)], esc) for label, keep in picks]


# --- rendering ------------------------------------------------------------------------------------------------------


def _ratio(row: Row) -> str:
    return "" if row.marked == 0 else f"{row.right}/{row.marked}"


def _turns(row: Row) -> str:
    return "" if row.med_turns is None else str(round_half_up(row.med_turns))


def render_text(t1: Sequence[Row], t2: Sequence[Row], days: int) -> str:
    lines1 = [
        pad(r.role, 10)
        + pad(r.model, 30)
        + pad(r.effort, 8)
        + rpad(r.runs, 5)
        + " "
        + rpad(pct(r.ok, r.runs), 5)
        + " "
        + rpad(r.max_turns, 6)
        + " "
        + rpad(r.timeout, 4)
        + " "
        + rpad(r.ask, 4)
        + " "
        + pad(f"{r.accept_pass}/{r.accept_total}", 9)
        + " "
        + pad(_ratio(r), 6)
        + " "
        + rpad(pct(r.escalated, r.runs), 5)
        + " "
        + rpad(_turns(r), 6)
        + " "
        + rpad(fmt_cost(r.med_cost), 7)
        + " "
        + rpad(fmt_mins(r.med_mins), 5)
        for r in t1
    ]
    lines2 = [
        pad(r.label, 15)
        + rpad(r.runs, 5)
        + " "
        + rpad(pct(r.ok, r.runs), 5)
        + " "
        + pad(_ratio(r), 6)
        + " "
        + rpad(pct(r.escalated, r.runs), 5)
        + " "
        + rpad(_turns(r), 6)
        + " "
        + rpad(fmt_cost(r.med_cost), 7)
        for r in t2
    ]
    return (
        f"By role / model / effort  (last {days} days)\n{HEADER_1}\n"
        + "\n".join(lines1)
        + f"\n\nJev effort\n{HEADER_2}\n"
        + "\n".join(lines2)
        + "\n"
    )


def render_export(t1: Sequence[Row], t2: Sequence[Row], days: int, version: str) -> str:
    def first(r: Row) -> dict[str, Json]:
        return {
            "role": r.role,
            "model": r.model,
            "effort": r.effort,
            "runs": r.runs,
            "ok_pct": pct(r.ok, r.runs),
            "max_turns": r.max_turns,
            "timeout": r.timeout,
            "ask": r.ask,
            "accept_pass": r.accept_pass,
            "accept_total": r.accept_total,
            "right": r.right,
            "marked": r.marked,
            "escalated_pct": pct(r.escalated, r.runs),
            "med_turns": r.med_turns,
            "med_cost": r.med_cost,
            "med_mins": r.med_mins,
        }

    def second(r: Row) -> dict[str, Json]:
        return {
            "label": r.label,
            "runs": r.runs,
            "ok_pct": pct(r.ok, r.runs),
            "right": r.right,
            "marked": r.marked,
            "escalated_pct": pct(r.escalated, r.runs),
            "med_turns": r.med_turns,
            "med_cost": r.med_cost,
        }

    doc: dict[str, Json] = {
        "schema": 1,
        "cw_version": version,
        "days": days,
        "tables": {
            "by_role_model_effort": [first(r) for r in t1],
            "jev_effort": [second(r) for r in t2],
        },
    }
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


# --- reading the logs -----------------------------------------------------------------------------------------------


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _scan(logdir: Path) -> dict[str, tuple[Path, frozenset[str]]]:
    """run base -> (directory of its files, extensions seen in both dirs). The archive is read first, the log wins."""
    found: dict[str, tuple[Path, set[str]]] = {}
    for d in (Path(f"{logdir}-archive"), logdir):
        if not d.is_dir():
            continue
        for entry in d.iterdir():
            parts = contract.split_run_file(entry.name)
            if parts is not None:
                base, ext = parts
                found[base] = (d, found.get(base, (d, set()))[1] | {ext})
    return {b: (d, frozenset(e)) for b, (d, e) in found.items()}


def _load_run(base: str, d: Path, exts: frozenset[str], cutoff: Number) -> Run | None:
    if "meta" not in exts:
        return None
    meta_text = _read(d / f"{base}.meta")
    if meta_text is None:
        return None
    try:
        meta = contract.parse_stats_meta(meta_text)
    except contract.ContractError:
        return None
    if meta.start < cutoff:
        return None
    result = None
    if "json" in exts and (text := _read(d / f"{base}.json")) is not None:
        try:
            result = contract.parse_stats_result(text)
        except contract.ContractError:
            result = None
    done_rc = None
    if "done" in exts and (text := _read(d / f"{base}.done")) is not None:
        done_rc = contract.parse_stats_done(text)
    right = None
    if "verdict" in exts and (text := _read(d / f"{base}.verdict")) is not None:
        right = contract.parse_stats_verdict(text)
    events = None
    if "events" in exts and (text := _read(d / f"{base}.events")) is not None:
        events = contract.parse_stats_events(text)
    return Run(base, meta, result, done_rc, "ask" in exts, right, events)


def load_runs(logdir: Path, cutoff: Number) -> list[Run]:
    scanned = _scan(logdir)
    runs = (_load_run(b, *scanned[b], cutoff) for b in sorted(scanned))
    return [r for r in runs if r is not None]


def plugin_version() -> str:
    path = Path(__file__).resolve().parents[2] / ".claude-plugin" / "plugin.json"
    text = _read(path)
    if text is None:
        return ""
    try:
        doc = cast("object", json.loads(text))
    except ValueError:
        return ""
    version = cast("dict[str, object]", doc).get("version") if isinstance(doc, dict) else None
    return version if isinstance(version, str) else ""


def _parse_args(argv: Sequence[str]) -> tuple[int, bool] | None:
    days, export = 14, False
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--export":
            export = True
        elif arg == "--days" and args:
            try:
                days = int(args.pop(0))
            except ValueError:
                return None
        else:
            return None
    return days, export


def main(argv: Sequence[str]) -> int:
    parsed = _parse_args(argv)
    if parsed is None:
        err(USAGE)
        return 2
    days, export = parsed
    logdir = config.log_dir(config.current_for("CW_FLEET", "CW_LOG_DIR", "CW_WAIT_REPORT"))
    if not logdir.is_dir():
        err(f"cwstats: cannot open {logdir}: not a directory")
        return 1
    runs = load_runs(logdir, int(time.time()) - days * DAY)
    esc = escalated_bases(runs)
    t1, t2 = by_role_model_effort(runs, esc), jev_effort(runs, esc)
    out(render_export(t1, t2, days, plugin_version()) if export else render_text(t1, t2, days))
    return 0
