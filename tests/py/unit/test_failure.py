from __future__ import annotations

from cwcrew.failure import Failure


def test_values_are_the_names_bash_prints() -> None:
    assert [f.value for f in Failure] == ["none", "turns", "limit", "model", "auth", "refusal", "unknown"]
