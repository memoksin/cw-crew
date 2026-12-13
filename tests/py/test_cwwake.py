"""cwwake --hook: the Codex Stop hook wakes the lead once per finished, unreported worker of its session."""

from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from cwcrew import cli, contract

if TYPE_CHECKING:
    from collections.abc import Mapping

SID = "thread-1"


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "fleet"
    d.mkdir()
    monkeypatch.setenv("CW_FLEET", str(d))
    monkeypatch.setenv("CW_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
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


def test_matches_codex_thread_id_from_the_environment(
    fleet: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    finish(fleet, "a", session="thread-9")
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-9")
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
