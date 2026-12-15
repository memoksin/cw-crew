"""Shared daily spending reservations in integer cents."""

from __future__ import annotations

import math
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, cast
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path
    from typing import Literal

_MAX_CENTS = 2**63 - 1  # SQLite INTEGER maximum
_CREATE = """
CREATE TABLE IF NOT EXISTS reservations (
    token TEXT PRIMARY KEY NOT NULL,
    day TEXT NOT NULL,
    cents INTEGER NOT NULL CHECK (typeof(cents) = 'integer' AND cents >= 0),
    settled INTEGER NOT NULL DEFAULT 0 CHECK (settled IN (0, 1))
)
"""


class BudgetError(RuntimeError):
    """A request was rejected or the budget could not be checked safely."""


def _validate_cents(cents: int, minimum: int) -> None:
    if type(cents) is not int or not minimum <= cents <= _MAX_CENTS:
        msg = f"Cents must be an integer between {minimum} and {_MAX_CENTS}"
        raise BudgetError(msg)


class Ledger:
    def __init__(self, directory: Path, daily_cents: int, timezone: str) -> None:
        super().__init__()
        _validate_cents(daily_cents, 1)
        try:
            self._timezone = UTC if timezone == "UTC" else ZoneInfo(timezone)
        except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
            msg = f"Invalid budget timezone: {timezone!r}"
            raise BudgetError(msg) from exc
        self._daily_cents = daily_cents
        self._path = directory.absolute() / "budget.sqlite3"

    @contextmanager
    def _connect(self, mode: Literal["ro", "rw", "rwc"]) -> Generator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(f"{self._path.as_uri()}?mode={mode}", uri=True)) as db, db:
                if mode != "ro":
                    # Serialize the balance check and insert across processes.
                    _ = db.execute("BEGIN IMMEDIATE")
                yield db
        except sqlite3.Error as exc:
            msg = f"Cannot use the budget ledger: {exc}"
            raise BudgetError(msg) from exc

    def _remaining(self, db: sqlite3.Connection, day: str) -> int:
        rows = db.execute("SELECT cents FROM reservations WHERE day = ?", (day,))
        spent = sum(cast("int", row[0]) for row in rows)
        return max(0, self._daily_cents - spent)

    def reserve(self, cents: int) -> str:
        _validate_cents(cents, 1)
        if cents > self._daily_cents:
            msg = "Insufficient daily budget"
            raise BudgetError(msg)
        token = uuid4().hex
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            msg = f"Cannot create the budget directory: {exc}"
            raise BudgetError(msg) from exc
        with self._connect("rwc") as db:
            _ = db.execute(_CREATE)
            _ = db.execute("CREATE INDEX IF NOT EXISTS reservations_day ON reservations (day)")
            day = datetime.now(self._timezone).date().isoformat()
            if cents > self._remaining(db, day):
                msg = "Insufficient daily budget"
                raise BudgetError(msg)
            _ = db.execute("INSERT INTO reservations (token, day, cents) VALUES (?, ?, ?)", (token, day, cents))
        return token

    def settle(self, token: str, actual_cents: int | None) -> None:
        if type(token) is not str or not re.fullmatch(r"[0-9a-f]{32}", token):
            msg = "Invalid budget reservation token"
            raise BudgetError(msg)
        if actual_cents is not None:
            _validate_cents(actual_cents, 0)
        with self._connect("rw") as db:
            result = db.execute(
                "UPDATE reservations SET cents = COALESCE(?, cents), settled = 1 WHERE token = ? AND settled = 0",
                (actual_cents, token),
            )
            if result.rowcount != 1:
                msg = "Unknown or already settled budget reservation"
                raise BudgetError(msg)

    def remaining(self) -> int:
        try:
            _ = self._path.stat()
        except FileNotFoundError:
            return self._daily_cents
        except OSError as exc:
            msg = f"Cannot locate the budget ledger: {exc}"
            raise BudgetError(msg) from exc
        with self._connect("ro") as db:
            day = datetime.now(self._timezone).date().isoformat()
            return self._remaining(db, day)


def to_cents(cost: object) -> int | None:
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not 0 <= cost < math.inf:
        return None
    return math.ceil(Decimal(str(cost)) * 100)
