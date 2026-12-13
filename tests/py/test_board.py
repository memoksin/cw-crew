"""cwboard: the stdio MCP server drives over a pipe against a fake $CW_LOG_DIR built from contract fixtures."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from tests.py.harness import ROOT, write

if TYPE_CHECKING:
    from tests.py.harness import Env

FIX = ROOT / "contract" / "fixtures"
URI = "ui://cw-crew/board.html"
METHOD_NOT_FOUND = -32601
Json = dict[str, object]


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def meta(name: str, start: int, pid: int, session: str = "") -> str:
    obj = json.loads(fixture("meta.coder.json"))
    obj.update(name=name, start=start, pid=pid, session=session)
    return json.dumps(obj)


def seed(env: Env, session: str = "") -> None:
    now = int(time.time())
    pid = os.getpid()
    env.logs.mkdir(parents=True, exist_ok=True)
    write(env.logs / "20260101-100000-coder-1.meta", meta("runner", now - 90, pid, session))
    write(env.logs / "20260101-100000-coder-1.events", fixture("events.claude.jsonl"))
    write(env.logs / "20260101-100100-coder-2.meta", meta("asker", now - 60, pid))
    write(env.logs / "20260101-100100-coder-2.events", fixture("events.claude.jsonl"))
    write(env.logs / "20260101-100100-coder-2.ask", fixture("ask.question.txt"))
    write(env.logs / "20260101-100200-coder-3.meta", meta("finisher", now - 30, pid))
    write(env.logs / "20260101-100200-coder-3.done", fixture("done.txt"))
    write(env.logs / "20200101-100000-coder-4.meta", meta("ancient", now - 86400, pid))
    write(env.logs / "20200101-100000-coder-4.done", "0\n")
    old = now - 86000
    os.utime(env.logs / "20200101-100000-coder-4.done", (old, old))


def talk(env: Env, messages: list[Json], extra: dict[str, str] | None = None) -> list[Json]:
    stdin = "".join(json.dumps(m) + "\n" for m in messages)
    proc = subprocess.run(
        [sys.executable, "-m", "cwcrew", "cwboard"],
        input=stdin,
        capture_output=True,
        text=True,
        env={**env.vars, **(extra or {})},
        cwd=ROOT,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return [cast("Json", json.loads(ln)) for ln in proc.stdout.splitlines()]


def req(i: int, method: str, **params: object) -> Json:
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": params}


def result(r: Json) -> Json:
    return cast("Json", r["result"])


def workers(env: Env, extra: dict[str, str] | None = None) -> dict[str, Json]:
    replies = talk(env, [req(1, "tools/call", name="crew_status", arguments={})], extra)
    sc = cast("Json", result(replies[0])["structuredContent"])
    return {cast("str", w["name"]): w for w in cast("list[Json]", sc["workers"])}


def test_initialize_answers_the_clients_protocol_and_ignores_notifications(env: Env) -> None:
    replies = talk(
        env,
        [
            req(1, "initialize", protocolVersion="2026-01-26"),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            req(2, "ping"),
        ],
    )
    assert [r["id"] for r in replies] == [1, 2]
    assert result(replies[0])["protocolVersion"] == "2026-01-26"
    assert result(replies[1]) == {}


def test_unknown_method_is_a_jsonrpc_error(env: Env) -> None:
    (reply,) = talk(env, [req(7, "no/such")])
    assert cast("Json", reply["error"])["code"] == METHOD_NOT_FOUND


def test_tools_list_has_both_tools_and_the_ui_meta(env: Env) -> None:
    tools = {
        cast("str", t["name"]): t for t in cast("list[Json]", result(talk(env, [req(1, "tools/list")])[0])["tools"])
    }
    assert set(tools) == {"crew_board", "crew_status"}
    assert tools["crew_board"]["_meta"] == {"ui": {"resourceUri": URI}, "openai/outputTemplate": URI}


def test_resources_read_returns_the_board_html(env: Env) -> None:
    listed, read = talk(env, [req(1, "resources/list"), req(2, "resources/read", uri=URI)])
    assert cast("list[Json]", result(listed)["resources"])[0]["uri"] == URI
    (item,) = cast("list[Json]", result(read)["contents"])
    assert item["mimeType"] == "text/html;profile=mcp-app"
    assert item["_meta"] == {"ui": {"prefersBorder": True}}
    assert "<html" in cast("str", item["text"])
    assert "ui/initialize" in cast("str", item["text"])


def test_crew_status_reports_running_asking_and_done_workers(env: Env) -> None:
    seed(env)
    ws = workers(env)
    assert set(ws) == {"runner", "asker", "finisher"}  # the day-old one is out
    assert ws["runner"]["state"] == "running"
    assert ws["runner"]["last"] == "Edit /work/repo/src/main.py"
    assert ws["finisher"]["state"] == "ok"
    assert ws["asker"]["state"] == "asking"
    assert cast("Json", ws["asker"]["ask"])["text"] == "Should the default be 3 or 5?"
    resume = cast("str", ws["asker"]["resume"])
    assert resume.startswith("cwgo asker.fix coder -r ")
    assert "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee" in resume
    assert list(ws) == ["finisher", "asker", "runner"]  # newest first


def test_failed_run_and_crew_board_result_carry_the_status(env: Env) -> None:
    seed(env)
    write(env.logs / "20260101-100200-coder-3.done", "1\n")
    (reply,) = talk(env, [req(1, "tools/call", name="crew_board", arguments={})])
    sc = cast("Json", result(reply)["structuredContent"])
    states = {w["name"]: w["state"] for w in cast("list[Json]", sc["workers"])}
    assert states["finisher"] == "failed"
    assert "asker" in cast("str", cast("list[Json]", result(reply)["content"])[0]["text"])


def test_a_known_thread_shows_only_its_own_workers(env: Env) -> None:
    seed(env, session="thread-1")
    assert set(workers(env, {"CODEX_THREAD_ID": "thread-1"})) == {"runner"}
    assert set(workers(env, {"CODEX_THREAD_ID": "other"})) == set()
    assert set(workers(env)) == {"runner", "asker", "finisher"}


def test_thread_comes_from_codex_meta_then_the_widget_argument(env: Env) -> None:
    seed(env, session="thread-1")
    board = req(1, "tools/call", name="crew_board", arguments={}, _meta={"threadId": "thread-1"})
    poll = req(2, "tools/call", name="crew_status", arguments={"thread": "thread-1"})
    replies = talk(env, [board, poll])
    for r in replies:
        sc = cast("Json", result(r)["structuredContent"])
        assert sc["thread"] == "thread-1"
        assert [w["name"] for w in cast("list[Json]", sc["workers"])] == ["runner"]


def test_mcp_manifest_points_at_the_shim() -> None:
    manifest = json.loads((ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["mcpServers"] == "./codex/mcp.json"
    cfg = json.loads((ROOT / "codex" / "mcp.json").read_text(encoding="utf-8"))
    assert "bin/cwboard" in json.dumps(cfg)
    assert Path(ROOT / "bin" / "cwboard").is_file()
    assert Path(ROOT / "bin" / "cwboard.cmd").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="the Codex config launches through sh")
def test_mcp_config_starts_the_server_from_the_plugin_root() -> None:
    # Codex resolves a relative cwd against the plugin root and does not substitute ${PLUGIN_ROOT} here.
    server = json.loads((ROOT / "codex" / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["cw-crew-board"]
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
    proc = subprocess.run(  # noqa: S603 - the repo's own config
        [server["command"], *server["args"]],
        cwd=ROOT / server["cwd"],
        input=json.dumps(init) + "\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert json.loads(proc.stdout.splitlines()[0])["result"]["serverInfo"]["name"] == "cw-crew-board", proc.stderr
