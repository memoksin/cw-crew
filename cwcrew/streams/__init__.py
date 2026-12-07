"""Provider stdout lines -> contract events + a final summary. Pure: lines and a clock in, values out.

`feed(line)` returns the events one stdout line produced (so the runner can write them as they come);
`finish()` returns the `Summary`. Bad lines are skipped like jq `fromjson?` and counted in `Summary.bad_lines`.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol, TypeAlias, cast

if TYPE_CHECKING:
    from collections.abc import Callable

    from cwcrew.contract import Event, JsonValue, Number, RunResult

Obj: TypeAlias = "dict[str, object]"
Clock: TypeAlias = "Callable[[], int]"

ARG_MAX: Final = 120
NOTE_MAX: Final = 60


@dataclass(frozen=True, slots=True)
class Summary:
    """End of a run. `run`: the RUN.json shape, None if no result came. `cost`: USD, claude/api only."""

    run: RunResult | None
    cost: Number | None = None
    bad_lines: int = 0


class Stream(Protocol):
    def feed(self, line: str) -> list[Event]: ...

    def finish(self) -> Summary: ...


def _reject_constant(name: str) -> object:
    msg = f"{name} is not JSON"
    raise ValueError(msg)


def loads(text: str) -> object | None:
    """JSON text -> value, None if it is not strict JSON (NaN and friends are not)."""
    try:
        return cast("object", json.loads(text, parse_constant=_reject_constant))
    except (ValueError, RecursionError):
        return None


class LineParser:
    """Turns stdout lines into JSON objects; anything else is counted, blank lines are free."""

    def __init__(self) -> None:
        super().__init__()
        self.bad = 0

    def parse(self, line: str) -> Obj | None:
        if not line.strip():
            return None
        value = loads(line)
        if not isinstance(value, dict):
            self.bad += 1
            return None
        return cast("Obj", value)


def obj(v: object) -> Obj:
    return cast("Obj", v) if isinstance(v, dict) else {}


def is_dict(v: object) -> bool:
    return isinstance(v, dict)


def is_list(v: object) -> bool:
    return isinstance(v, list)


def items(v: object) -> list[object]:
    return cast("list[object]", v) if isinstance(v, list) else []


def string(v: object, default: str = "") -> str:
    return v if isinstance(v, str) else default


def opt_str(v: object) -> str | None:
    return v if isinstance(v, str) else None


def opt_int(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def integer(v: object) -> int:
    return opt_int(v) or 0


def number(v: object) -> Number | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return v if math.isfinite(v) else None


def truthy(v: object) -> bool:
    """jq truthiness: only null and false are falsy."""
    return v is not None and v is not False


def first_truthy(*values: object) -> object:
    """jq `a // b // c`."""
    return next((v for v in values if truthy(v)), None)


def tostring(v: object) -> str:
    """jq `tostring`: strings as they are, everything else compact JSON."""
    if isinstance(v, str):
        return v
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def json_value(v: object) -> JsonValue:
    return cast("JsonValue", v)
