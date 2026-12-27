"""Session-scoped fleet readers and Codex hook delivery with no board."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import TYPE_CHECKING

import pytest

from cwcrew import config, wake
from cwcrew.fleet.ls import worker_alive
from tests.py.harness import FAIL, USAGE, wait_for, write

if TYPE_CHECKING:
    from pathlib import Path

    from tests.py.harness import Env

LEAD = "lead"
OTHER = "other"
QUESTION = "Which file should change?"


def stop(cwd: Path, session: str = LEAD) -> dict[str, object]:
    return {"hook_event_name": "Stop", "cwd": str(cwd), "session_id": session}


def post(cwd: Path, started: str, session: str = LEAD) -> dict[str, object]:
    return {
        **stop(cwd, session),
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "cwgo -d work scout"},
        "tool_response": started,
    }


@pytest.mark.parametrize(
    ("via_stop", "answer"),
    [(False, "The spec says a.txt."), (True, "The user chose b.txt.")],
)
@pytest.mark.parametrize("claude", [True, False])
def test_question_reaches_lead_and_resumes_same_worker(env: Env, *, via_stop: bool, answer: str, claude: bool) -> None:
    host = {"CLAUDE_CODE_SESSION_ID" if claude else "CODEX_THREAD_ID": LEAD}
    launch_env = {**host, "FAKE_RESULT": f"QUESTION: {QUESTION}"}
    launch = env.run("cwgo", "-d", "work", "scout", stdin="Change one file.", env=launch_env)
    assert launch.rc == 0, launch.err
    cfg = config.load(launch_env, None, None)
    fleet = config.fleet_dir(cfg, env.repo, env.root / "home")
    assert (fleet / "work.owner").read_text(encoding="utf-8").strip() == LEAD
    event = post(env.repo, launch.out)
    if via_stop:
        # Wait for the fake to finish without acknowledging its fleet report.
        wait_for(lambda: not worker_alive(fleet / "work"), what="worker exit")
        event = stop(env.repo)
    flags = ["--hook", "--claude"] if claude else ["--hook"]
    result = env.run("cwwake", *flags, stdin=json.dumps(event), env=host)
    assert result.rc == 0, result.err
    notice = json.loads(result.out)
    message = notice["reason"] if via_stop else notice["hookSpecificOutput"]["additionalContext"]
    assert QUESTION in message
    assert "task spec, code or context" in message
    assert "ask the user" in message
    assert "cwgo -d work.fix scout -r sid-1" in message
    assert not (fleet / "work.seen").exists()

    resumed = env.run("cwgo", "work.fix", "scout", "-r", "sid-1", stdin=f"ANSWER: {answer}", env=host)
    assert resumed.rc == 0, resumed.err
    assert "--resume\nsid-1\n" in env.read("args")
    assert f"ANSWER: {answer}" in env.read("prompt")
    assert env.run("cwopen", env=host).out == ""


def test_shared_explicit_fleet_hides_foreign_early_slot_and_question(env: Env) -> None:
    fleet = env.root / "shared"
    fleet.mkdir()
    env.vars["CW_FLEET"] = str(fleet)
    write(fleet / "early.owner", f"{OTHER}\n")
    write(fleet / "early.pid", f"{os.getpid()}\n")
    write(fleet / "early.err", "starting\n")
    asked = env.run(
        "cwgo", "ask", "scout", stdin="Task", env={"CODEX_THREAD_ID": OTHER, "FAKE_RESULT": f"QUESTION: {QUESTION}"}
    )
    assert asked.rc == 0, asked.err

    lead = {"CODEX_THREAD_ID": LEAD}
    owner = {"CODEX_THREAD_ID": OTHER}
    assert env.run("cwls", env=lead).out == ""
    assert "early" in env.run("cwls", env=owner).out
    assert env.run("cwwait", env=lead, timeout=12).rc == FAIL
    assert env.run("cwwait", "early", env=lead).rc == USAGE
    assert env.run("cwopen", env=lead).out == ""
    assert env.run("cwopen", "-x", "ask", env=lead).rc == FAIL
    assert QUESTION in env.run("cwopen", env=owner).out


def test_default_fleet_keeps_same_name_worker_separate(env: Env) -> None:
    lead, other = {"CODEX_THREAD_ID": LEAD}, {"CODEX_THREAD_ID": OTHER}
    # Foreground answers are reported immediately; named waits can reread them.
    ran = env.run("cwgo", "work", "scout", stdin="Task", env={**lead, "FAKE_RESULT": f"QUESTION: {QUESTION}"})
    assert ran.rc == 0, ran.err
    ran = env.run("cwgo", "work", "scout", stdin="Task", env={**other, "FAKE_RESULT": "Other lead's report."})
    assert ran.rc == 0, ran.err
    assert "QUESTION" in env.run("cwls", env=lead).out
    assert "QUESTION" not in env.run("cwls", env=other).out
    assert QUESTION in env.run("cwopen", env=lead).out
    assert env.run("cwopen", env=other).out == ""
    assert QUESTION in env.run("cwwait", "work", env=lead).out
    assert "Other lead's report." in env.run("cwwait", "work", env=other).out
    same_basename = env.root / "different" / env.repo.name
    same_basename.mkdir(parents=True)
    env.git("init", "-q", cwd=same_basename)
    assert env.run("cwls", cwd=same_basename, env=lead).rc == USAGE


def make_slot(fleet: Path, log_dir: Path, *, owner: str = LEAD, request: str = QUESTION) -> None:
    fleet.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(exist_ok=True)
    write(fleet / "work.owner", f"{owner}\n")
    write(fleet / "work.pid", "321\n")
    write(fleet / "work.err", f"[cw scout m rc=0 sid=worker 1s log={log_dir / 'run'}.json]\n")
    write(log_dir / "run.ask", f"{request}\n")


def test_concurrent_hooks_deliver_question_once(tmp_path: Path) -> None:
    fleet, logs = tmp_path / "fleet", tmp_path / "logs"
    make_slot(fleet, logs)
    env = {"CW_FLEET": str(fleet), "CW_LOG_DIR": str(logs)}
    started = f"started work (pid 321) in {fleet}"
    events = [post(tmp_path, started)] * 2 + [stop(tmp_path)] * 2
    barrier = Barrier(len(events))

    def enter(event: dict[str, object]) -> dict[str, object]:
        _ = barrier.wait(timeout=5)
        return wake.decide(event, env)

    with ThreadPoolExecutor(max_workers=len(events)) as pool:
        results = list(pool.map(enter, events))
    assert sum(QUESTION in json.dumps(reply) for reply in results) == 1
    assert sum(reply.get("decision") == "block" for reply in results) == 1
    assert sum("hookSpecificOutput" in reply for reply in results) <= 1
    assert not (fleet / "work.seen").exists()


@pytest.mark.parametrize("ask", [f"PERMISSION: Bash(example) -- {QUESTION}", QUESTION])
def test_foreign_hook_has_no_notice_and_permission_stays_separate(tmp_path: Path, ask: str) -> None:
    fleet, logs = tmp_path / "fleet", tmp_path / "logs"
    make_slot(fleet, logs, owner=OTHER, request=ask)
    env = {"CW_FLEET": str(fleet), "CW_LOG_DIR": str(logs)}
    started = f"started work (pid 321) in {fleet}"
    assert wake.decide(post(tmp_path, started), env) == {}
    assert wake.decide(stop(tmp_path), env) == {}
    assert wake.decide(stop(tmp_path, OTHER), {**env, "CODEX_THREAD_ID": LEAD}) == {}
    reply = wake.decide(post(tmp_path, started, OTHER), env)
    assert "hookSpecificOutput" in reply
    assert ("ANSWER:" in json.dumps(reply)) == (ask == QUESTION)
    assert wake.decide(post(tmp_path, started, OTHER), env) == {}
    fallback = wake.decide(stop(tmp_path, OTHER), env)
    assert fallback["decision"] == "block"
    assert "cwwait" in str(fallback["reason"])
    assert QUESTION not in str(fallback["reason"])


@pytest.mark.parametrize("resumer", [LEAD, OTHER])
def test_only_own_resume_suppresses_pending_question(tmp_path: Path, resumer: str) -> None:
    fleet, logs = tmp_path / "fleet", tmp_path / "logs"
    make_slot(fleet, logs)
    os.utime(fleet / "work.err", (1, 1))
    write(logs / "resume.meta", json.dumps({"session": resumer, "resume": "worker"}))
    env = {"CW_FLEET": str(fleet), "CW_LOG_DIR": str(logs)}
    reply = wake.decide(post(tmp_path, f"started work (pid 321) in {fleet}"), env)
    assert (QUESTION in json.dumps(reply)) == (resumer != LEAD)


def test_stop_recovers_own_early_failure_only(tmp_path: Path) -> None:
    fleet = tmp_path / "fleet"
    fleet.mkdir()
    for name, owner in [("mine", LEAD), ("theirs", OTHER)]:
        write(fleet / f"{name}.owner", f"{owner}\n")
        write(fleet / f"{name}.err", "failed before result\n")
    env = {"CW_FLEET": str(fleet)}
    reply = wake.decide(stop(tmp_path), env)
    assert reply["decision"] == "block"
    assert "mine: DIED without a result" in str(reply["reason"])
    assert "theirs" not in str(reply["reason"])
    assert wake.decide(stop(tmp_path), env) == {}
    assert "theirs" in str(wake.decide(stop(tmp_path, OTHER), env)["reason"])
