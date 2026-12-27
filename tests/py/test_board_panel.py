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


@pytest.mark.parametrize("claude", [True, False])
def test_crew_panel_is_offered_once_per_thread(env: Env, *, claude: bool) -> None:
    lead = {"CLAUDE_CODE_SESSION_ID": "lead" if claude else "inherited"}
    call = req(2, "tools/call", name="crew_panel", _meta={} if claude else {"threadId": "lead"})
    messages = [req(1, "tools/list"), call, {**call, "id": 3}]
    listed, first, again = talk(env, messages, lead, ("--claude",) if claude else ())
    names = [t["name"] for t in cast("list[Json]", result(listed)["tools"])]
    assert names.count("crew_panel") == 1
    opened = cast("Json", result(first)["structuredContent"])
    assert opened["ok"]
    assert result(again)["structuredContent"] == opened
    assert opened["target"] == {"kind": "environment-port", "port": opened["port"], "path": opened["path"]}


def test_crew_panel_serves_the_board_and_only_its_own_thread(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(env)
    write(env.logs / "20260101-100300-coder-5.meta", meta("stranger", int(time.time()), os.getpid(), "other"))
    monkeypatch.setenv("CW_LOG_DIR", str(env.logs))
    monkeypatch.setattr(board, "_PANEL", {})

    def panel(thread: str) -> Json:
        params: Json = {"name": "crew_panel", "_meta": {"threadId": thread}}
        return cast("Json", board.call_tool(params, {})["structuredContent"])

    opened = panel("lead")
    other = panel("other")
    assert panel("lead") == opened
    assert opened["port"] != other["port"]
    assert opened["path"] != other["path"]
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
    assert cast("Json", result(reply)["structuredContent"])["thread"] == "lead"
    run = "20260101-100300-coder-5"
    ask = env.logs / f"{run}.ask"
    write(ask, "QUESTION: still open?")
    close = req(2, "tools/call", name="crew_close_ask", arguments={"run": run}, _meta={"threadId": "other"})
    denied = cast("Json", json.loads(fetch(home + "rpc", json.dumps(close).encode())))
    assert cast("Json", result(denied)["structuredContent"])["ok"] is False
    assert ask.exists()
    for path, body, status in (
        (cast("str", other["path"]), None, 404),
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


def test_crew_panel_needs_a_thread(env: Env) -> None:
    calls = [
        req(1, "tools/call", name="crew_panel", arguments={"threadId": "lead"}),
        req(2, "tools/call", name="crew_panel", _meta={"threadId": "../bad"}),
    ]
    for reply in talk(env, calls, {"CLAUDE_CODE_SESSION_ID": "inherited", "CODEX_THREAD_ID": "inherited"}):
        assert cast("Json", result(reply)["structuredContent"])["ok"] is False
    (missing,) = talk(env, calls[:1], {"CLAUDE_CODE_SESSION_ID": ""}, ("--claude",))
    assert cast("Json", result(missing)["structuredContent"])["ok"] is False
