"""Board reply and metrics contract."""

import subprocess

from cwcrew import board, contract


def test_board_answer_controls() -> None:
    _ = subprocess.run(["node", "tests/board-reply.mjs"], check=True)  # noqa: S607


def test_missing_metrics_are_distinct_from_zero() -> None:
    assert board.metrics("", ()) == "Effort — · Context — · Cost — · Tests — · Lines —"
    events = (
        contract.Event("init", 1, win=100),
        contract.Event("result", 2, ctx=30, cost=0),
        contract.Event("accept_end", 3, ok=False),
        contract.Event("diff", 4, add=0, del_=3),
    )
    assert board.metrics("high", events) == "Effort high · Context 30% · Cost $0.0000 · Tests failed · Lines +0/-3"
