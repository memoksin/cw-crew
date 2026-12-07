from __future__ import annotations

from cwcrew.config import ENV_PREFIX, Config, field_names


def env_names() -> frozenset[str]:
    """Every env var the Config reads; the README settings table must list exactly these."""
    return frozenset(ENV_PREFIX + n.upper() for n in field_names(Config))
