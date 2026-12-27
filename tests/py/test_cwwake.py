"""cwwake --hook: the Codex Stop hook wakes the lead once per finished, unreported worker of its session."""

from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from cwcrew import cli, contract, runner, wake

if TYPE_CHECKING:
    from collections.abc import Mapping

    from tests.py.harness import Env

SID = "thread-1"


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "fleet"
    d.mkdir()
    monkeypatch.setenv("CW_FLEET", str(d))
    monkeypatch.setenv("CW_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("CW_WORKER", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return d


def finish(fleet: Path, name: str, session: str = SID) -> None:
    log = fleet.parent / "logs" / f"run-{name}"
    log.parent.mkdir(exist_ok=True)
    meta = contract.Meta(
        name=name, role=contract.Role.SCOUT, model="m", provider=contract.Provider.CLAUDE, start=1, session=session
    )
    _ = Path(f"{log}.meta").write_text(contract.serialize_meta(contract.stamp_meta(meta)), encoding="utf-8")
    line = f"[cw scout m rc=0 sid=s1 3s log={log}.json]\n"
    _ = (fleet / f"{name}.err").write_text(line, encoding="utf-8")


def stop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], event: Mapping[str, object] | str
) -> tuple[int, str, str]:
    raw = event if isinstance(event, str) else json.dumps(event)
    monkeypatch.setattr("sys.stdin", io.StringIO(raw))
    rc = cli.main(["cwwake", "--hook"])
    c = capsys.readouterr()
    return rc, c.out, c.err


def ev(fleet: Path, **extra: object) -> dict[str, object]:
    return {"session_id": SID, "cwd": str(fleet), "hook_event_name": "Stop", **extra}


def test_blocks_once_for_a_finished_unseen_worker(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    finish(fleet, "a")
    rc, out, _ = stop(monkeypatch, capsys, ev(fleet))
    d = json.loads(out)
    assert rc == 0
    assert d["decision"] == "block"
    assert "a" in d["reason"]
    assert "rc=0" in d["reason"]
    assert "cwwait" in d["reason"]
    assert (fleet / "a.woke").exists()
    assert stop(monkeypatch, capsys, ev(fleet))[1].strip() == "{}"


def test_does_not_block_inside_a_stop_continuation(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    finish(fleet, "a")
    assert stop(monkeypatch, capsys, ev(fleet, stop_hook_active=True))[1].strip() == "{}"
    assert not (fleet / "a.woke").exists()


def test_does_not_block_while_the_worker_runs(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = (fleet / "a.err").write_text("working\n", encoding="utf-8")
    _ = (fleet / "a.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    assert stop(monkeypatch, capsys, ev(fleet))[1].strip() == "{}"


def test_skips_reported_and_foreign_workers(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    finish(fleet, "seen")
    _ = (fleet / "seen.seen").write_text("", encoding="utf-8")
    finish(fleet, "other", session="someone-else")
    assert stop(monkeypatch, capsys, ev(fleet))[1].strip() == "{}"


def test_skips_runs_older_than_this_lead(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    finish(fleet, "old")
    old = time.time() - 3 * 3600
    os.utime(fleet / "old.err", (old, old))
    assert stop(monkeypatch, capsys, ev(fleet))[1].strip() == "{}"


def test_ambiguous_or_child_hook_cannot_claim_parent_notice(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    finish(fleet, "a")
    assert json.loads(stop(monkeypatch, capsys, ev(fleet, agent_id="child"))[1]) == {}
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-9")
    assert json.loads(stop(monkeypatch, capsys, ev(fleet))[1]) == {}
    monkeypatch.setenv("CODEX_THREAD_ID", SID)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "inherited")
    assert json.loads(stop(monkeypatch, capsys, ev(fleet))[1])["decision"] == "block"


@pytest.mark.parametrize("raw", ["not json", "", "[1]", "{"])
def test_fails_open_on_garbage(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raw: str
) -> None:
    finish(fleet, "a")
    rc, out, _ = stop(monkeypatch, capsys, raw)
    assert (rc, out.strip()) == (0, "{}")


def test_garbage_stdin_prints_empty_json_and_a_line_on_stderr(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = fleet
    rc, out, err = stop(monkeypatch, capsys, "not json")
    assert (rc, out.strip()) == (0, "{}")
    assert "cwwake" in err


def post(fleet: Path, **extra: object) -> dict[str, object]:
    _ = (fleet / "a.2.pid").write_text("123\n", encoding="utf-8")
    event = ev(
        fleet,
        hook_event_name="PostToolUse",
        tool_name="Bash",
        tool_input={"command": 'sh "/path with spaces/bin/cwgo" -d a scout'},
        tool_response={"output": f"started a.2 (pid 123) in {fleet}\n"},
    )
    return {**event, **extra}


def test_async_context_does_not_consume_report_or_stop_fallback(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    finish(fleet, "a.2")
    finish(fleet, "unrelated")
    event = post(fleet)
    rc, output, _ = stop(monkeypatch, capsys, event)
    assert rc == 0
    data = json.loads(output)
    assert set(data) == {"hookSpecificOutput"}
    payload = data["hookSpecificOutput"]
    assert payload["hookEventName"] == "PostToolUse"
    message = payload["additionalContext"]
    assert "a.2" in message
    assert "cwwait" in message
    assert "unrelated" not in message
    assert "log=" not in message
    assert not (fleet / "a.2.seen").exists()
    assert not (fleet / "a.2.woke").exists()
    fallback = json.loads(stop(monkeypatch, capsys, ev(fleet))[1])
    assert fallback["decision"] == "block"
    assert "- a.2:" in fallback["reason"]
    assert stop(monkeypatch, capsys, event)[1].strip() == "{}"


@pytest.mark.parametrize(
    "extra",
    [
        {"session_id": "foreign"},
        {"tool_input": {"command": "cwgo a scout"}},
        {"tool_input": {"command": "echo -d"}},
        {"tool_response": "started a.2 (pid 456) in /tmp"},
        {"tool_response": "started ../a.2 (pid 123) in /tmp"},
        {"tool_response": "command failed"},
    ],
)
def test_async_ignores_other_sessions_and_unmatched_launches(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], extra: dict[str, object]
) -> None:
    finish(fleet, "a.2")
    # The traversal target would be a valid completion if names could escape the fleet.
    _ = (fleet.parent / "a.2.pid").write_text("123\n", encoding="utf-8")
    _ = (fleet.parent / "a.2.err").write_bytes((fleet / "a.2.err").read_bytes())
    assert stop(monkeypatch, capsys, post(fleet, **extra))[1].strip() == "{}"


def test_async_wait_stops_if_report_is_collected(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    event = post(fleet)
    (fleet / "a.2.err").touch()

    def collect(_: float) -> None:
        assert not (fleet / "a.2.seen").exists()
        finish(fleet, "a.2")
        (fleet / "a.2.seen").touch()

    _ = (fleet / "a.2.pid").write_text(str(os.getpid()), encoding="utf-8")
    event["tool_response"] = f"started a.2 (pid {os.getpid()}) in {fleet}"
    monkeypatch.setattr(wake.time, "sleep", collect)
    assert stop(monkeypatch, capsys, event)[1].strip() == "{}"
    assert (fleet / "a.2.seen").exists()


@pytest.mark.cmd("cwwake")
@pytest.mark.parametrize("claude", [True, False])
def test_detached_launch_through_collection(env: Env, *, claude: bool) -> None:
    env.vars.update(CW_FLEET=str(env.root / "fleet"), CODEX_THREAD_ID=SID)
    args = ["--hook"]
    if claude:
        args.append("--claude")
        env.vars.update(CLAUDE_CODE_SESSION_ID=SID, CODEX_THREAD_ID="inherited")
    started = env.run("cwgo", "-d", "demo", "scout", stdin="Reply OK.")
    assert started.rc == 0, started.err
    event = ev(
        env.repo,
        hook_event_name="PostToolUse",
        tool_name="Bash",
        tool_input={"command": "cwgo -d demo scout"},
        tool_response=started.out,
    )
    reply = env.run("cwwake", *args, stdin=json.dumps(event), timeout=12)
    assert "demo" in json.loads(reply.out)["hookSpecificOutput"]["additionalContext"]
    assert "FINISHED: demo" in env.run("cwwait").out
    assert env.run("cwwake", *args, stdin=json.dumps(ev(env.repo))).out.strip() == "{}"


def test_async_notifies_when_completion_arrives_during_poll(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    event = post(fleet)
    _ = (fleet / "a.2.pid").write_text(str(os.getpid()), encoding="utf-8")
    event["tool_response"] = f"started a.2 (pid {os.getpid()}) in {fleet}"

    def complete(_: float) -> None:
        assert not (fleet / "a.2.err").exists()
        finish(fleet, "a.2")

    monkeypatch.setattr(wake.time, "sleep", complete)
    reply = json.loads(stop(monkeypatch, capsys, event)[1])
    assert "a.2" in reply["hookSpecificOutput"]["additionalContext"]
    assert not (fleet / "a.2.seen").exists()


def test_async_timeout_preserves_stop_fallback(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    event = post(fleet)
    _ = (fleet / "a.2.pid").write_text(str(os.getpid()), encoding="utf-8")
    event["tool_response"] = f"started a.2 (pid {os.getpid()}) in {fleet}"
    (fleet / "a.2.err").touch()
    elapsed = 0.0

    def advance(seconds: float) -> None:
        nonlocal elapsed
        assert elapsed < wake.WATCH_SECONDS
        assert seconds > 0
        elapsed += wake.WATCH_SECONDS / 4

    monkeypatch.setattr(wake.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(wake.time, "sleep", advance)
    assert stop(monkeypatch, capsys, event)[1].strip() == "{}"
    assert elapsed == wake.WATCH_SECONDS
    finish(fleet, "a.2")
    assert json.loads(stop(monkeypatch, capsys, ev(fleet))[1])["decision"] == "block"


@pytest.mark.parametrize("by_path", [False, True])
def test_named_wait_acknowledges_only_the_shown_report(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, by_path: bool
) -> None:
    finish(fleet, "first.rv")
    finish(fleet, "second")
    target = str(fleet / "first.rv.err") if by_path else "first.rv"
    assert cli.main(["cwwait", target, "second"]) == 0
    assert "FINISHED: first.rv" in capsys.readouterr().out
    assert (fleet / "first.rv.seen").is_file()
    assert not (fleet / "second.seen").exists()
    assert cli.main(["cwwait", "second"]) == 0
    _ = capsys.readouterr()
    assert stop(monkeypatch, capsys, ev(fleet))[1].strip() == "{}"
    assert cli.main(["cwwait", target]) == 0
    assert "FINISHED: first.rv" in capsys.readouterr().out


def test_explicit_external_log_is_read_only(fleet: Path, capsys: pytest.CaptureFixture[str]) -> None:
    external = fleet.parent / "other"
    external.mkdir()
    finish(external, "external")
    assert cli.main(["cwwait", str(external / "external.err")]) == 0
    assert "FINISHED: external" in capsys.readouterr().out
    assert not (external / "external.seen").exists()
    finish(fleet, "local")
    assert cli.main(["cwwait", str(fleet / "local.err")]) == 0
    assert "FINISHED: local" in capsys.readouterr().out
    assert (fleet / "local.seen").is_file()


def test_worker_environment_drops_both_lead_ids() -> None:
    child = runner.scrubbed_env({"CODEX_THREAD_ID": SID, "CLAUDE_CODE_SESSION_ID": "parent"})
    assert "CODEX_THREAD_ID" not in child
    assert "CLAUDE_CODE_SESSION_ID" not in child


def test_hook_never_claims_an_inherited_parent(fleet: Path) -> None:
    finish(fleet, "parent")
    env = {**os.environ, "CODEX_THREAD_ID": SID, "CLAUDE_CODE_SESSION_ID": SID}
    assert wake.decide(ev(fleet, session_id="child"), env) == {}
    assert wake.decide(ev(fleet, session_id=""), env) == {}
    assert wake.decide(ev(fleet), {**env, "CW_WORKER": "1"}) == {}
    assert not (fleet / "parent.woke").exists()


def test_claude_stop_uses_only_the_host_session(fleet: Path) -> None:
    finish(fleet, "mine")
    env = {**os.environ, "CLAUDE_CODE_SESSION_ID": "other", "CODEX_THREAD_ID": "inherited"}
    assert wake.decide(ev(fleet), env, claude=True) == {}
    env["CLAUDE_CODE_SESSION_ID"] = SID
    response = wake.decide(ev(fleet), env, claude=True)
    assert response["decision"] == "block"
    assert "Codex sandbox" not in str(response)
    assert wake.decide(ev(fleet), env, claude=True) == {}
