from __future__ import annotations

from enum import StrEnum


class Failure(StrEnum):
    """Why a worker run ended badly; decides retry, provider hop or stop."""

    NONE = "none"
    TURNS = "turns"
    LIMIT = "limit"
    MODEL = "model"
    AUTH = "auth"
    REFUSAL = "refusal"
    UNKNOWN = "unknown"
