"""crew_panel: the board page on loopback, for T3 Code's side browser."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, cast

import pytest

from cwcrew import board
from tests.py.harness import write
from tests.py.test_board import Json, meta, req, result, seed, talk

if TYPE_CHECKING:
    from tests.py.harness import Env


def test_crew_panel_is_only_offered_to_claude_hosts(env: Env) -> None:
    lead = {"CLAUDE_CODE_SESSION_ID": "lead"}
    for argv, offered in (((), False), (("--claude",), True)):
        listed, called = talk(env, [req(1, "tools/list"), req(2, "tools/call", name="crew_panel")], lead, argv)
        names = {t["name"] for t in cast("list[Json]", result(listed)["tools"])}
        assert ("crew_panel" in names) is offered
        assert ("result" in called) is offered


def test_crew_panel_serves_the_board_and_only_its_own_thread(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(env)
    write(env.logs / "20260101-100300-coder-5.meta", meta("stranger", int(time.time()), os.getpid(), "other"))
    monkeypatch.setenv("CW_LOG_DIR", str(env.logs))
    monkeypatch.setattr(board, "_PANEL", {})
    lead = {board.CLAUDE_SESSION: "lead"}
    opened = cast("Json", board.panel_result(lead)["structuredContent"])
    assert board.panel_result(lead)["structuredContent"] == opened
    root = f"http://127.0.0.1:{opened['port']}"

    def fetch(path: str, body: bytes | None = None) -> str:
        with urllib.request.urlopen(root + path, body, timeout=10) as r:  # noqa: S310 - loopback
            return cast("bytes", r.read()).decode()

    home = cast("str", opened["path"])
    assert "Crew board" in fetch(home)
    call = req(1, "tools/call", name="crew_status", arguments={}, _meta={"threadId": "other"})
    reply = cast("Json", json.loads(fetch(home + "rpc", json.dumps(call).encode())))
    shown = cast("list[Json]", cast("Json", result(reply)["structuredContent"])["workers"])
    assert {w["name"] for w in shown} == {"runner", "asker", "finisher"}
    for path, body, status in (
        ("/", None, 404),
        ("/wrong/", None, 404),
        ("/wrong/rpc", b"{}", 404),
        (home + "rpc", b"not json", 400),
        (home + "rpc", b"[]", 400),
    ):
        with pytest.raises(urllib.error.HTTPError) as e:
            _ = fetch(path, body)
        assert e.value.code == status
        e.value.close()


def test_crew_panel_needs_a_thread() -> None:
    refused = cast("Json", board.panel_result({board.CLAUDE_SESSION: ""})["structuredContent"])
    assert refused["ok"] is False
