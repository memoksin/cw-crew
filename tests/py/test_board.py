"""cwboard: the stdio MCP server drives over a pipe against a fake $CW_LOG_DIR built from contract fixtures."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import cast

import pytest

from cwcrew import board, config, contract
from tests.py.harness import ROOT, Env, wait_for, write

FIX = ROOT / "contract" / "fixtures"
URI = "ui://cw-crew/board.html"
METHOD_NOT_FOUND = -32601
Json = dict[str, object]


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def meta(name: str, start: int, pid: int, session: str = "lead") -> str:
    obj = json.loads(fixture("meta.coder.json"))
    obj.update(name=name, start=start, pid=pid, session=session)
    return json.dumps(obj)


def seed(env: Env, session: str = "lead") -> None:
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


def talk(env: Env, messages: list[Json], extra: dict[str, str] | None = None, argv: tuple[str, ...] = ()) -> list[Json]:
    stdin = "".join(json.dumps(m) + "\n" for m in messages)
    proc = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "cwcrew", "cwboard", *argv],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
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


def workers(env: Env, thread: str = "lead") -> dict[str, Json]:
    replies = talk(env, [req(1, "tools/call", name="crew_status", arguments={}, _meta={"threadId": thread})])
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
    assert {"crew_board", "crew_status"} <= set(tools)
    assert tools["crew_board"]["_meta"] == {"ui": {"resourceUri": URI}, "openai/outputTemplate": URI}


def test_resources_read_returns_the_board_html(env: Env) -> None:
    listed, read = talk(env, [req(1, "resources/list"), req(2, "resources/read", uri=URI)])
    assert cast("list[Json]", result(listed)["resources"])[0]["uri"] == URI
    (item,) = cast("list[Json]", result(read)["contents"])
    assert item["mimeType"] == "text/html;profile=mcp-app"
    assert item["_meta"] == {"ui": {"prefersBorder": True}}
    assert "<html" in cast("str", item["text"])
    html = cast("str", item["text"])
    assert "ui/initialize" in html
    sprites = json.loads(html.split('id="sprites">')[1].split("</script>")[0])
    assert set(sprites["sheets"]) == {"scout", "coder", "reviewer"}
    assert all(url.startswith("data:image/png;base64,iVBOR") for url in sprites["sheets"].values())
    assert {"boot", "think", "ask", "done", "failed", "sleep"} <= set(sprites["layout"]["poses"])


def test_missing_sheet_only_omits_that_role(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(board, "ROOT", tmp_path)
    (tmp_path / "frames").mkdir()
    _ = (tmp_path / "frames" / "sheet.json").write_text('{"cols":1}', encoding="utf-8")
    _ = (tmp_path / "frames" / "sheet-coder.png").write_bytes(b"png")
    assert json.loads(board.sprites()) == {"layout": {"cols": 1}, "sheets": {"coder": "data:image/png;base64,cG5n"}}


def test_no_layout_means_no_sprites(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(board, "ROOT", tmp_path)
    assert json.loads(board.sprites()) == {"layout": None, "sheets": {}}


def test_sheet_layout_matches_the_frame_set() -> None:
    layout = json.loads((ROOT / "frames" / "sheet.json").read_text(encoding="utf-8"))
    total = 0
    for pose, spec in layout["poses"].items():
        assert spec["start"] == total
        n = spec["intro"] + spec["loop"]
        total += n * (2 if spec["blink"] else 1)
        assert (ROOT / "frames" / f"coder-{pose}-{n - 1}.png").exists()
        assert (ROOT / "frames" / f"coder-{pose}-{n - 1}b.png").exists() == spec["blink"]
    assert total == layout["count"]


def ev(kind: str, t: int, **kw: object) -> contract.Event:
    return contract.Event(kind=kind, t=t, **kw)  # pyright: ignore[reportArgumentType]


def pose(events: list[contract.Event], now_ms: int, state: str = "running", **kw: object) -> tuple[str, int]:
    m = dataclasses.replace(contract.parse_meta(meta("x", 1000, 0)), start=1000, **kw)
    return board.pose_of(m, events, state, 0, now_ms / 1000)


def test_pose_follows_what_the_worker_does() -> None:
    now = 1_000_000 + 60_000
    t = now - 5000
    assert pose([], now - 59_000)[0] == "boot"  # no event yet, <1.5 s in
    assert pose([], now)[0] == "think"
    assert pose([ev("init", t)], now)[0] == "think"
    for tool, arg, want in [
        ("Read", "a.py", "read"),
        ("Edit", "a.py", "write"),
        ("WebFetch", "http://x", "web"),
        ("Bash", "rg foo", "read"),
        ("Bash", "make", "bash"),
    ]:
        assert pose([ev("tool", t, tool=tool, arg=arg)], now) == (want, t)
    assert pose([ev("tool", t, tool="Bash", arg="make"), ev("ok", t + 1)], now)[0] == "think"  # result is back, idle
    assert pose([ev("tool", t, tool="Bash", arg="make"), ev("denied", now - 1000)], now) == ("blocked", now - 1000)
    assert pose([ev("tool", t, tool="Bash", arg="make"), ev("error", now - 1000)], now) == ("error", now - 1000)
    assert pose([ev("denied", now - 9000), ev("error", now - 9000)], now)[0] == "think"
    assert pose([ev("init", t), ev("result", now - 100, ok=True)], now, accept=True) == ("test", now - 100)


def test_finished_pose_follows_the_board_state() -> None:
    m = contract.parse_meta(meta("x", 1000, 0))
    got = {s: board.pose_of(m, [], s, 50.0, 99.0) for s in ("asking", "ok", "failed", "stopped")}
    assert got == {
        "asking": ("ask", 50_000),
        "ok": ("done", 50_000),
        "failed": ("failed", 50_000),
        "stopped": ("sleep", 50_000),
    }


def test_crew_status_carries_the_pose(env: Env) -> None:
    seed(env)
    ws = workers(env)
    assert ws["asker"]["pose"] == "ask"
    assert ws["finisher"]["pose"] == "done"
    assert ws["runner"]["pose"] in board.POSES
    assert isinstance(ws["runner"]["poseAt"], int)


def test_crew_status_reports_running_asking_and_done_workers(env: Env) -> None:
    seed(env)
    ws = workers(env)
    assert set(ws) == {"runner", "asker", "finisher"}  # the day-old one is out
    assert board.summary(list(ws.values())).startswith("1 running · 1 needs input\n")
    write(env.logs / "20260101-100300-coder-5.meta", meta("second", int(time.time()) - 5, os.getpid()))
    (response,) = talk(env, [req(1, "tools/call", name="crew_status", arguments={}, _meta={"threadId": "lead"})])
    text = cast("str", cast("list[Json]", result(response)["content"])[0]["text"])
    assert text.startswith("2 running · 1 needs input\n")
    assert "second" in text
    assert "runner" in text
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
    (reply,) = talk(env, [req(1, "tools/call", name="crew_board", arguments={}, _meta={"threadId": "lead"})])
    sc = cast("Json", result(reply)["structuredContent"])
    states = {w["name"]: w["state"] for w in cast("list[Json]", sc["workers"])}
    assert states["finisher"] == "failed"
    assert "asker" in cast("str", cast("list[Json]", result(reply)["content"])[0]["text"])


def test_stale_live_marker_cannot_revive_a_stopped_heartbeat(env: Env) -> None:
    seed(env)
    hb = env.logs / f"{RUNNER}.hb"
    hb.touch()
    (env.logs / "live").mkdir()
    (env.logs / "live" / RUNNER).touch()
    env.age(hb, 120)
    assert "runner" not in workers(env)
    hb.touch()
    assert workers(env)["runner"]["state"] == "running"


def test_a_known_thread_shows_only_its_own_workers(env: Env) -> None:
    seed(env, session="thread-1")
    assert set(workers(env, "thread-1")) == {"runner"}
    assert set(workers(env, "other")) == set()
    assert set(workers(env)) == {"asker", "finisher"}


def test_thread_comes_from_codex_meta_on_each_call(env: Env) -> None:
    seed(env, session="thread-1")
    board = req(1, "tools/call", name="crew_board", arguments={}, _meta={"threadId": "thread-1"})
    poll = req(2, "tools/call", name="crew_status", arguments={"thread": "other"}, _meta={"threadId": "thread-1"})
    switch = req(3, "tools/call", name="crew_status", arguments={"thread": "thread-1"}, _meta={"threadId": "lead"})
    first, second, third = talk(env, [board, poll, switch])
    for reply, thread, names in (
        (first, "thread-1", ["runner"]),
        (second, "thread-1", ["runner"]),
        (third, "lead", ["finisher", "asker"]),
    ):
        sc = cast("Json", result(reply)["structuredContent"])
        assert sc["thread"] == thread
        assert [w["name"] for w in cast("list[Json]", sc["workers"])] == names


def test_no_global_or_cross_thread_board(env: Env) -> None:
    seed(env, session="thread-1")
    calls = [
        req(1, "tools/call", name="crew_board"),
        req(2, "tools/call", name="crew_status", arguments={"thread": "thread-1"}),
        req(3, "tools/call", name="crew_status", arguments={"thread": "thread-1"}, _meta={"threadId": "child"}),
    ]
    for reply in talk(env, calls, {"CODEX_THREAD_ID": "thread-1"}):
        assert cast("Json", result(reply)["structuredContent"])["workers"] == []


def test_claude_flag_takes_the_lead_from_env(env: Env) -> None:
    seed(env, session="thread-1")
    calls = [
        req(1, "tools/call", name="crew_status", _meta={"claudecode/toolUseId": "toolu_1"}),
        req(2, "tools/call", name="crew_status", _meta={"threadId": "child"}),
    ]
    lead = {"CLAUDE_CODE_SESSION_ID": "thread-1"}

    def counts(*argv: str) -> list[int]:
        found = [cast("Json", result(r)["structuredContent"])["workers"] for r in talk(env, calls, lead, argv)]
        return [len(cast("list[Json]", ws)) for ws in found]

    assert counts("--claude") == [1, 0]  # the host's own threadId still wins
    assert counts() == [0, 0]


@pytest.mark.parametrize("tool", ["crew_detail", "crew_close_ask", "crew_kill"])
@pytest.mark.parametrize("host", [{"threadId": "child"}, {}])
def test_foreign_run_is_unknown(env: Env, tool: str, host: dict[str, str]) -> None:
    seed(env)
    msg = req(1, "tools/call", name=tool, arguments={"run": ASKER}, _meta=host)
    (reply,) = talk(env, [msg], {"CODEX_THREAD_ID": "lead"})
    sc = cast("Json", result(reply)["structuredContent"])
    assert sc["ok"] is False
    assert "unknown run" in str(sc["message"])
    assert (env.logs / f"{ASKER}.ask").exists()


RUNNER, ASKER, FINISHER = "20260101-100000-coder-1", "20260101-100100-coder-2", "20260101-100200-coder-3"


def call(env: Env, name: str, **arguments: object) -> Json:
    (reply,) = talk(env, [req(1, "tools/call", name=name, arguments=arguments, _meta={"threadId": "lead"})])
    assert "error" not in reply, reply
    return cast("Json", result(reply)["structuredContent"])


WORKER_CMD = "python -m cwcrew cw coder"
OTHER_CMD = "python -c import time; time.sleep(120)"


def sleeper() -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])


def local_call(env: Env, monkeypatch: pytest.MonkeyPatch, command: str | None, name: str, run: str) -> Json:
    """Drive the tool in-process with `ps` stubbed (the answer for any pid is `command`)."""
    monkeypatch.setenv("CW_LOG_DIR", str(env.logs))

    def fake_ps(_pid: int) -> str | None:
        return command

    monkeypatch.setattr(board.platform, "command_of", fake_ps)
    reply = board.handle(req(1, "tools/call", name=name, arguments={"run": run}, _meta={"threadId": "lead"}), {})
    assert reply is not None
    assert "error" not in reply, reply
    return cast("Json", cast("Json", reply["result"])["structuredContent"])


def test_tools_list_has_the_three_actions_with_schemas_and_annotations(env: Env) -> None:
    tools = {
        cast("str", t["name"]): t for t in cast("list[Json]", result(talk(env, [req(1, "tools/list")])[0])["tools"])
    }
    assert set(tools) == {"crew_board", "crew_panel", "crew_status", "crew_detail", "crew_kill", "crew_close_ask"}
    for name in ("crew_detail", "crew_kill", "crew_close_ask"):
        schema = cast("Json", tools[name]["inputSchema"])
        assert schema["required"] == ["run"]
        assert cast("Json", cast("Json", schema["properties"])["run"])["type"] == "string"
    assert cast("Json", tools["crew_detail"]["annotations"])["readOnlyHint"] is True
    assert cast("Json", tools["crew_kill"]["annotations"]) == {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
    }
    assert cast("Json", tools["crew_close_ask"]["annotations"])["readOnlyHint"] is False


def test_crew_detail_returns_worker_events_and_report(env: Env) -> None:
    seed(env)
    write(env.logs / f"{FINISHER}.json", json.dumps({"result": "x" * 3000 + "END"}))
    sc = call(env, "crew_detail", run=RUNNER)
    assert sc["ok"] is True
    assert cast("Json", sc["worker"])["name"] == "runner"
    events = cast("list[Json]", sc["events"])
    assert 0 < len(events) <= board.DETAIL_EVENTS
    assert {"kind", "text"} == set(events[0])
    assert any(e["text"] == "Edit /work/repo/src/main.py" for e in events)
    assert sc["report"] == ""
    done = call(env, "crew_detail", run=FINISHER)
    report = cast("str", done["report"])
    assert len(report) == board.REPORT_MAX
    assert report.endswith("END")


def test_crew_detail_falls_back_to_the_log_tail(env: Env) -> None:
    seed(env)
    write(env.logs / f"{FINISHER}.log", "first\n" + "y" * 5000 + "\nlast line")
    report = cast("str", call(env, "crew_detail", run=FINISHER)["report"])
    assert report.endswith("last line")
    assert len(report) <= board.REPORT_MAX


@pytest.mark.parametrize("run", ["../x", "a/b", "", "..", "a\\b", "/etc/passwd", ".hidden", "no-such-run", "x" * 300])
@pytest.mark.parametrize("tool", ["crew_detail", "crew_kill", "crew_close_ask"])
def test_bad_run_names_are_refused_without_touching_anything(env: Env, tool: str, run: str) -> None:
    seed(env)
    outside = env.logs.parent / "x.meta"
    write(outside, meta("outside", int(time.time()), os.getpid()))
    before = sorted(p.name for p in env.logs.iterdir())
    sc = call(env, tool, run=run)
    assert sc["ok"] is False
    assert cast("str", sc["message"])
    assert sorted(p.name for p in env.logs.iterdir()) == before
    assert outside.exists()


@pytest.mark.parametrize("tool", ["crew_detail", "crew_kill", "crew_close_ask"])
def test_missing_or_non_string_run_is_refused(env: Env, tool: str) -> None:
    seed(env)
    assert call(env, tool)["ok"] is False
    assert call(env, tool, run=7)["ok"] is False
    assert call(env, tool, run=["a"])["ok"] is False


def test_crew_kill_stops_a_worker_and_the_card_shows_it_stopped(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(env)
    proc = sleeper()
    try:
        write(env.logs / f"{RUNNER}.meta", meta("runner", int(time.time()) - 90, proc.pid))
        sc = local_call(env, monkeypatch, WORKER_CMD, "crew_kill", RUNNER)
        assert sc["ok"] is True, sc
        wait_for(lambda: proc.poll() is not None, what="the worker to stop")
        assert (env.logs / f"{RUNNER}.stopped").exists()
        assert workers(env)["runner"]["state"] == "stopped"
        assert local_call(env, monkeypatch, WORKER_CMD, "crew_kill", RUNNER)["ok"] is False
    finally:
        if proc.poll() is None:
            proc.kill()
        _ = proc.wait()


def test_crew_kill_refuses_a_pid_that_is_not_a_worker(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(env)
    other = sleeper()
    try:
        write(env.logs / f"{RUNNER}.meta", meta("runner", int(time.time()) - 90, other.pid))
        sc = local_call(env, monkeypatch, OTHER_CMD, "crew_kill", RUNNER)
        assert sc["ok"] is False
        assert "not a cw worker" in cast("str", sc["message"])
        assert other.poll() is None
        assert not (env.logs / f"{RUNNER}.stopped").exists()
        assert workers(env)["runner"]["state"] == "running"
        assert local_call(env, monkeypatch, None, "crew_kill", RUNNER)["ok"] is False  # ps finds nothing
        assert other.poll() is None
    finally:
        other.kill()
        _ = other.wait()


def test_crew_kill_refuses_finished_dead_and_pidless_runs(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(env)
    done = local_call(env, monkeypatch, WORKER_CMD, "crew_kill", FINISHER)
    assert "already finished" in cast("str", done["message"])
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    _ = gone.wait()
    write(env.logs / f"{RUNNER}.meta", meta("runner", int(time.time()) - 90, gone.pid))
    sc = local_call(env, monkeypatch, WORKER_CMD, "crew_kill", RUNNER)
    assert sc["ok"] is False
    assert "no live worker process" in cast("str", sc["message"])
    write(env.logs / f"{ASKER}.meta", meta("asker", int(time.time()) - 60, 0))
    assert local_call(env, monkeypatch, WORKER_CMD, "crew_kill", ASKER)["ok"] is False


def test_crew_close_ask_lowers_the_hand(env: Env) -> None:
    seed(env)
    assert workers(env)["asker"]["state"] == "asking"
    sc = call(env, "crew_close_ask", run=ASKER)
    assert sc["ok"] is True
    assert (env.logs / f"{ASKER}.closed").exists()
    assert not (env.logs / f"{ASKER}.ask").exists()
    after = workers(env)["asker"]
    assert after["ask"] is None
    assert after["state"] == "running"
    again = call(env, "crew_close_ask", run=ASKER)
    assert again["ok"] is False
    assert "no open ask" in cast("str", again["message"])


def test_a_file_that_vanishes_mid_build_does_not_crash_the_poll(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(env)
    monkeypatch.setenv("CW_LOG_DIR", str(env.logs))
    monkeypatch.setattr(board.Path, "stat", _vanishing_stat(f"{FINISHER}.done"))
    names = {w["name"] for w in board.workers("lead", time.time())}  # the old code raised FileNotFoundError here
    assert {"runner", "asker"} <= names


def _vanishing_stat(name: str):  # noqa: ANN202
    real = Path.stat

    def stat(self: Path, *a: object, **k: object) -> os.stat_result:
        if self.name == name:
            raise FileNotFoundError(str(self))
        return real(self, *a, **k)

    return stat


def test_an_unexpected_exception_in_a_tool_is_a_jsonrpc_error_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_p: Json, _thread: str) -> Json:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setitem(board.TOOL_FNS, "crew_detail", boom)
    bad = board.handle(req(1, "tools/call", name="crew_detail", arguments={"run": "x"}), {})
    assert bad is not None
    assert cast("Json", bad["error"])["code"] == board.INTERNAL
    good = board.handle(req(2, "ping"), {})
    assert good is not None
    assert good["result"] == {}


def test_old_finished_runs_are_not_parsed(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(env)
    parsed: list[str] = []
    real = board.worker

    def spy(meta_file: Path, now: float, thread: str) -> Json | None:
        parsed.append(meta_file.name)
        return real(meta_file, now, thread)

    monkeypatch.setenv("CW_LOG_DIR", str(env.logs))
    monkeypatch.setattr(board, "worker", spy)
    _ = board.workers("lead")
    assert "20200101-100000-coder-4.meta" not in parsed
    assert f"{RUNNER}.meta" in parsed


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


@pytest.mark.parametrize("same_repo", [True, False])
def test_two_live_leads_and_hook_delivery(env: Env, *, same_repo: bool) -> None:
    leads = ("alpha", "beta")
    other = env.repo if same_repo else Env.create(env.root / "other").repo
    env.vars.update(CW_CODEX="1", CW_PRIORITY="codex")

    def launch(name: str, cwd: Path) -> None:
        gate = env.root / name
        extra = {"CODEX_THREAD_ID": name, "FAKE_GATE": str(gate)}
        r = env.run("cwgo", "-d", name, "scout", stdin="Reply OK", env=extra, cwd=cwd)
        assert r.rc == 0, r.err
        wait_for(gate.with_suffix(".ready").exists, what=f"{name} to start")

    def stop(name: str, cwd: Path, **extra: str) -> str:
        event = {"session_id": name, "hook_event_name": "Stop", "cwd": str(cwd)}
        r = env.run("cwwake", "--hook", stdin=json.dumps(event), cwd=cwd, env=extra)
        assert r.rc == 0, r.err
        return str(json.loads(r.out).get("reason", ""))

    try:
        launch("alpha", env.repo)
        assert workers(env, "beta") == {}
        launch("beta", other)
        for name in leads:
            ws = workers(env, name)
            assert list(ws) == [name]
            assert ws[name]["state"] == "running"
        assert workers(env, "cx-1") == {}
        assert workers(env, "") == {}
    finally:
        for name in leads:
            (env.root / name).touch()
    reports = [
        config.fleet_dir(config.Config(lead_session=name), cwd, env.root / "home") / f"{name}.err"
        for name, cwd in zip(leads, (env.repo, other), strict=True)
    ]
    wait_for(
        lambda: all(contract.last_result_line(path.read_text(encoding="utf-8")) for path in reports),
        what="both fleet results",
    )
    beta = reports[1]
    assert not stop("cx-1", other, CW_FLEET=str(beta.parent))
    assert not beta.with_suffix(".woke").exists()
    for name, cwd in (("alpha", env.repo), ("beta", other)):
        ws = workers(env, name)
        assert list(ws) == [name]
        assert ws[name]["state"] == "ok"
        assert f"finished: {name}." in stop(name, cwd)
        assert not stop(name, cwd)


def test_board_pane_features(env: Env) -> None:
    seed(env)
    write(env.logs / f"{FINISHER}.events", fixture("events.claude.jsonl"))
    write(env.logs / f"{FINISHER}.accept", "older\n" + "line\n" * 19 + "END\n")
    (env.logs / "sessions").mkdir(exist_ok=True)
    write(env.logs / "sessions/lead.json", '{"creatures":false}')
    assert workers(env)["runner"]["creatures"] is False
    done = call(env, "crew_detail", run=FINISHER)
    assert cast("Json", done["worker"])["resume"] == "cw coder -r aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    assert done["test"] == "line\n" * 19 + "END"
    assert "test" not in workers(env)["finisher"]
    write(env.logs / f"{FINISHER}.events", '{"e":"init","sid":"bad;cmd","t":1}\n')
    assert workers(env)["finisher"]["resume"] is None


def test_native_pane_actions_require_ownership(env: Env) -> None:
    seed(env)
    env.vars["CLAUDE_CODE_SESSION_ID"] = "other"
    for action in ("crew_close_ask", "crew_kill"):
        assert env.run("cwboard", "--claude", action, ASKER).rc != 0
    assert (env.logs / f"{ASKER}.ask").exists()
    env.vars["CLAUDE_CODE_SESSION_ID"] = "lead"
    assert env.run("cwboard", "--claude", "crew_close_ask", ASKER).rc == 0
    assert (env.logs / f"{ASKER}.closed").exists()
