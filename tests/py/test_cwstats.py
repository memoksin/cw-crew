"""cwstats tables and export, cwmark verdicts, against hand-written runs (port of tests/cwstats.sh)."""

from __future__ import annotations

import json
import os
import re
import time
from typing import TYPE_CHECKING, cast

import pytest

from cwcrew import contract
from cwcrew.fleet import cw
from tests.py.harness import FAIL, OK, USAGE, write

if TYPE_CHECKING:
    from pathlib import Path

    from tests.py.harness import Env, Result

NOW = int(time.time())
RECENT = NOW - 3600
RUNS_IN_WINDOW, PAIR = 7, 2
Row = dict[str, object]
SONNET, OPUS = "claude-sonnet-5-5", "claude-opus-5-5"
STATS = pytest.mark.cmd("cwstats")
MARK = pytest.mark.cmd("cwmark")


def jline(obj: dict[str, object]) -> str:
    return json.dumps(obj, separators=(",", ":")) + "\n"


def meta(**over: object) -> str:
    base: dict[str, object] = {
        "role": "coder",
        "model": SONNET,
        "resume": "",
        "start": RECENT,
        "effort": "medium",
        "maxt": 80,
        "cont": False,
    }
    return jline({**base, **over})


def result_json(sub: str, turns: int, cost: float, ms: int, sid: str, text: str) -> str:  # noqa: PLR0913, PLR0917
    return jline(
        {
            "subtype": sub,
            "is_error": sub != "success",
            "num_turns": turns,
            "total_cost_usd": cost,
            "duration_ms": ms,
            "session_id": sid,
            "result": text,
        }
    )


def events(*items: tuple[str, int, dict[str, object]]) -> str:
    return "".join(jline({"e": e, "t": RECENT * 1000 + dt, **extra}) for e, dt, extra in items)


def put_run(  # noqa: PLR0913
    logs: Path, base: str, meta_text: str, *, done: str | None = "0\n", json_text: str = "", ev: str = ""
) -> None:
    write(logs / f"{base}.meta", meta_text)
    if json_text:
        write(logs / f"{base}.json", json_text)
    if ev:
        write(logs / f"{base}.events", ev)
    if done is not None:
        write(logs / f"{base}.done", done)


R1 = "20261029-100000-coder-1001"
R2 = "20261029-100100-coder-1002"


def seed(env: Env) -> None:
    logs = env.logs
    (logs / "dirs").mkdir(parents=True)
    put_run(
        logs,
        R1,
        meta(
            session="sess-A",
            task="Implement the parser module",
            effort_src="default",
        ),
        json_text=result_json("success", 12, 0.42, 180000, "sid-1001", "Done: parser implemented."),
        ev=events(
            ("init", 0, {}),
            ("tool", 5000, {"tool": "Read", "arg": "/work/src/parser.ts"}),
            ("result", 180000, {"ok": True}),
        ),
    )
    write(logs / "dirs" / "sid-1001", "/work\n")
    put_run(
        logs,
        R2,
        meta(session="sess-B", task="Refactor the database layer", effort_src="default"),
        json_text=result_json("error_max_turns", 80, 2.10, 600000, "sid-1002", "Hit turn limit."),
        ev=events(("init", 0, {}), ("result", 600000, {"ok": False})),
    )
    put_run(
        logs,
        "20261029-100200-coder-1003",
        meta(
            model=OPUS,
            session="sess-C",
            task="Build the CI pipeline",
            effort="high",
            effort_src="default",
        ),
        done="142\n",
        json_text=result_json("error_during_execution", 40, 5.00, 3600000, "sid-1003", "Timed out."),
        ev=events(("init", 0, {}), ("result", 3600000, {"ok": False})),
    )
    put_run(
        logs,
        "20261029-100300-coder-1004",
        meta(
            session="sess-D",
            task="Fix the login form validation",
            effort_src="default",
        ),
        json_text=result_json("success", 8, 0.15, 60000, "sid-1004", "Done."),
        ev=events(("init", 0, {}), ("result", 60000, {"ok": True})),
    )
    put_run(
        logs,
        "20261029-100400-coder-1005",
        meta(
            session="sess-D",
            task="Fix the login form validation",
            start=RECENT + 300,
            effort="high",
            effort_src="default",
        ),
        json_text=result_json("success", 20, 0.80, 120000, "sid-1005", "Done properly."),
        ev=events(
            ("init", 300000, {}),
            ("accept", 400000, {}),
            ("accept_end", 410000, {"ok": True}),
            ("result", 420000, {"ok": True}),
        ),
    )
    put_run(
        logs,
        "20261029-100500-coder-1006",
        meta(
            session="sess-E",
            task="Update the config schema",
            effort_src="default",
        ),
        json_text=result_json("success", 5, 0.10, 30000, "sid-1006", "Done."),
        ev=events(("init", 0, {}), ("result", 30000, {"ok": True})),
    )
    ask = "20261029-100700-coder-1008"
    put_run(
        logs,
        ask,
        meta(session="sess-G", task="Deploy to staging", effort_src="default"),
        json_text=result_json("success", 6, 0.20, 45000, "sid-1008", "Need access."),
        ev=events(("init", 0, {}), ("result", 45000, {"ok": True})),
    )
    write(logs / f"{ask}.ask", "QUESTION: need staging creds\n")
    put_run(
        logs,
        "20200101-000000-coder-1009",
        jline(
            {
                "role": "coder",
                "model": SONNET,
                "session": "sess-H",
                "task": "Ancient history task",
                "start": 1577836800,
                "effort": "medium",
            }
        ),
        done=None,
    )
    write(logs / f"{R1}.verdict", jline({"ok": True, "note": "", "t": NOW}))
    write(logs / f"{R2}.verdict", jline({"ok": False, "note": "output mismatch", "t": NOW}))


def stats(env: Env, *args: str, logs: Path | None = None) -> Result:
    extra = {"CW_LOG_DIR": str(logs)} if logs else None
    return env.run("cwstats", "--days", "1", *args, env=extra)


def table(r: Result, name: str) -> list[Row]:
    assert r.rc == OK, r.err
    tables = cast("dict[str, list[Row]]", cast("Row", json.loads(r.out))["tables"])
    return tables[name]


def rows(r: Result, **where: object) -> list[Row]:
    return [row for row in table(r, "by_role_model_effort") if all(row.get(k) == v for k, v in where.items())]


def line_of(out: str, pattern: str) -> str:
    found = [ln for ln in out.splitlines() if re.search(pattern, ln)]
    assert found, f"no line matching {pattern!r} in:\n{out}"
    return found[0]


@STATS
def test_table_1_has_its_header_and_excludes_the_old_run(env: Env) -> None:
    seed(env)
    r = stats(env)
    assert r.rc == OK, r.err
    assert any(ln.startswith("By role / model / effort") for ln in r.out.splitlines())
    assert "Ancient" not in r.out


@STATS
def test_table_1_sonnet_medium_row_shows_runs_ok_escalated_and_right(env: Env) -> None:
    seed(env)
    r = stats(env)
    assert r.rc == OK, r.err
    row = line_of(r.out, rf"{SONNET} +medium")
    assert re.search(r"\s5\s+80\s", row)
    assert re.search(r"\s20\s", row)
    assert "1/2" in row


@STATS
def test_table_1_has_opus_high_and_sonnet_high_accept_rows(env: Env) -> None:
    seed(env)
    r = stats(env)
    assert r.rc == OK, r.err
    assert "high" in line_of(r.out, f"{OPUS} +")
    assert "1/1" in line_of(r.out, rf"{SONNET} +high")


@STATS
def test_export_is_schema_1_for_1_day_with_1_table(env: Env) -> None:
    seed(env)
    r = stats(env, "--export")
    assert r.rc == OK, r.err
    data = cast("Row", json.loads(r.out))
    assert (data["schema"], data["days"]) == (1, 1)
    assert sorted(cast("Row", data["tables"])) == ["by_role_model_effort"]


@STATS
def test_export_counts_7_runs_and_leaves_out_the_old_one(env: Env) -> None:
    seed(env)
    r = stats(env, "--export")
    assert sum(cast("int", row["runs"]) for row in table(r, "by_role_model_effort")) == RUNS_IN_WINDOW


@STATS
def test_export_sonnet_medium_numbers(env: Env) -> None:
    seed(env)
    (row,) = rows(stats(env, "--export"), model=SONNET, effort="medium")
    got = {k: row[k] for k in ("runs", "max_turns", "ask", "ok_pct", "escalated_pct", "right", "marked")}
    assert got == {"runs": 5, "max_turns": 1, "ask": 1, "ok_pct": 80, "escalated_pct": 20, "right": 1, "marked": 2}


@STATS
def test_export_opus_run_counts_one_timeout(env: Env) -> None:
    seed(env)
    (row,) = rows(stats(env, "--export"), model=OPUS)
    assert row["timeout"] == 1


@STATS
def test_export_sonnet_high_accepts_once_and_is_not_escalated(env: Env) -> None:
    seed(env)
    (row,) = rows(stats(env, "--export"), model=SONNET, effort="high")
    assert (row["accept_pass"], row["accept_total"], row["escalated_pct"]) == (1, 1, 0)


@STATS
def test_export_has_no_task_text(env: Env) -> None:
    seed(env)
    r = stats(env, "--export")
    assert r.rc == OK, r.err
    assert r.out.strip()
    assert not re.search("parser|login|config|staging|deploy|callers|refactor|pipeline", r.out, re.IGNORECASE)


@STATS
def test_export_has_no_paths(env: Env) -> None:
    seed(env)
    r = stats(env, "--export")
    assert r.rc == OK, r.err
    assert r.out.strip()
    assert not re.search("/work|/outside|file://", r.out)


@STATS
def test_export_has_no_session_ids_or_run_names(env: Env) -> None:
    seed(env)
    r = stats(env, "--export")
    assert r.rc == OK, r.err
    assert r.out.strip()
    assert not re.search("sess-|sid-|coder-100", r.out)


@STATS
def test_bad_flag_exits_2_with_usage(env: Env) -> None:
    r = env.run("cwstats", "--bogus")
    assert r.rc == USAGE
    assert "usage: cwstats" in r.err


@STATS
def test_an_empty_done_file_produces_no_stderr_output(env: Env) -> None:
    env.logs.mkdir()
    put_run(env.logs, "20261029-120000-coder-9001", meta(session="sess-X", task="Empty done test task"), done="")
    r = stats(env, "--export")
    assert r.err == ""
    (row,) = rows(r, model=SONNET, effort="medium")
    assert row["runs"] == 1


@STATS
def test_runs_with_an_empty_session_are_not_escalated(env: Env) -> None:
    env.logs.mkdir()
    task = "Same task name for escalation check"
    put_run(env.logs, "20261029-120000-coder-9002", meta(session="", task=task))
    put_run(env.logs, "20261029-120500-coder-9003", meta(session="", task=task, start=RECENT + 300, effort="high"))
    r = stats(env, "--export")
    found = table(r, "by_role_model_effort")
    assert sum(cast("int", row["runs"]) for row in found) == PAIR
    assert sum(cast("int", row["escalated_pct"]) for row in found) == 0


@STATS
def test_alias_model_ranks_detect_haiku_sonnet_opus_escalation(env: Env) -> None:
    env.logs.mkdir()
    for offset, model in enumerate(("haiku", "sonnet", "opus")):
        put_run(
            env.logs,
            f"20261029-130000-coder-{offset}",
            meta(model=model, session="rank-test", task="Same task for alias escalation", start=RECENT + offset),
        )
    r = stats(env, "--export")
    found = {cast("str", row["model"]): row["escalated_pct"] for row in table(r, "by_role_model_effort")}
    assert found == {"haiku": 100, "sonnet": 100, "opus": 0}


def mark(env: Env, *args: str, fleet: Path | None = None) -> Result:
    return env.run("cwmark", *args, env={"CW_FLEET": str(fleet or env.root / "fleet")})


def verdict(path: Path) -> Row:
    return cast("Row", json.loads(path.read_text(encoding="utf-8")))


@MARK
def test_cwmark_marks_a_run_by_log_base(env: Env) -> None:
    seed(env)
    r = mark(env, R1, "ok")
    assert (r.rc, r.out.strip()) == (OK, f"cwmark: {R1} ok")
    got = verdict(env.logs / f"{R1}.verdict")
    assert got["ok"] is True
    assert got["note"] == ""


@MARK
def test_cwmark_marks_a_run_by_fleet_name_with_a_note(env: Env) -> None:
    seed(env)
    fleet = env.root / "fleet"
    fleet.mkdir()
    write(fleet / "fake-worker.err", f"[cw coder {SONNET} rc=0 80s log={env.logs}/{R2}.json]\n")
    (env.logs / f"{R2}.verdict").unlink()
    r = mark(env, "fake-worker", "bad", "output mismatch")
    assert (r.rc, r.out.strip()) == (OK, f"cwmark: {R2} bad")
    got = verdict(env.logs / f"{R2}.verdict")
    assert (got["ok"], got["note"]) == (False, "output mismatch")


@MARK
def test_cwmark_marks_a_run_moved_to_the_archive_by_sid(env: Env) -> None:
    archive = env.root / "logs-archive"
    archive.mkdir()
    write(archive / "20250101-000000-coder-9001.json", jline({"session_id": "sid-arch"}))
    r = mark(env, "sid-arch", "ok")
    assert r.rc == OK, r.err
    assert (archive / "20250101-000000-coder-9001.verdict").is_file()


@MARK
def test_cwmark_sid_picks_newest_by_mtime_not_path(env: Env) -> None:
    env.logs.mkdir()
    newer, older = env.logs / "20240101-000000-coder-9002", env.logs / "20260101-000000-coder-9003"
    write(newer.with_suffix(".json"), jline({"session_id": "sid-new"}))
    write(older.with_suffix(".json"), jline({"session_id": "sid-new"}))
    past = time.mktime((2020, 1, 1, 0, 0, 0, 0, 0, -1))
    os.utime(older.with_suffix(".json"), (past, past))
    r = mark(env, "sid-new", "ok")
    assert r.rc == OK, r.err
    assert newer.with_suffix(".verdict").is_file()
    assert not older.with_suffix(".verdict").exists()


@MARK
def test_cwmark_sid_does_not_look_inside_fleet_dirs(env: Env) -> None:
    nested = env.logs / "fleet" / "x"
    nested.mkdir(parents=True)
    write(nested / "y.json", jline({"session_id": "sid-fleet"}))
    r = mark(env, "sid-fleet", "ok")
    assert r.rc == USAGE
    assert "run 'sid-fleet' not found" in r.err
    assert not (nested / "y.verdict").exists()


@MARK
def test_cwmark_fleet_name_with_spaces_in_the_log_path(env: Env) -> None:
    spaced = env.root / "sp ace"
    spaced.mkdir()
    write(spaced / "run.meta", "")
    fleet = env.root / "fleet"
    fleet.mkdir()
    write(fleet / "sp-worker.err", f"[cw coder {SONNET} rc=0 80s log={spaced}/run.json]\n")
    r = mark(env, "sp-worker", "ok")
    assert r.rc == OK, r.err
    assert (spaced / "run.verdict").is_file()


@MARK
def test_cwmark_unknown_run_exits_2(env: Env) -> None:
    r = mark(env, "nonexistent", "ok")
    assert r.rc == USAGE
    assert "run 'nonexistent' not found" in r.err


@MARK
def test_cwmark_failed_verdict_write_exits_nonzero_with_an_error_and_no_success_output(env: Env) -> None:
    write(env.root / "unwritable.meta", "")
    (env.root / "unwritable.verdict").mkdir()
    r = mark(env, str(env.root / "unwritable"), "ok")
    assert r.rc == FAIL
    assert "could not write" in r.err
    assert r.out == ""


# --- stats.jsonl ledger ---------------------------------------------------------------------------------------------


def ledger_lines(logs: Path) -> list[Row]:
    return [cast("Row", json.loads(ln)) for ln in (logs / "stats.jsonl").read_text(encoding="utf-8").splitlines()]


def read_opt(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def ledger_from_files(logs: Path) -> None:
    """Build stats.jsonl from the seeded run files the way cw writes it, then delete the run files."""
    lines: list[str] = []
    for m in sorted(logs.glob("*.meta")):
        base = m.name.removesuffix(".meta")
        js, ev, dn = (read_opt(logs / f"{base}.{ext}") for ext in ("json", "events", "done"))
        lines.append(
            contract.serialize_ledger_run(
                contract.LedgerRun(
                    base,
                    contract.parse_stats_meta(m.read_text(encoding="utf-8")),
                    contract.parse_stats_result(js) if js else None,
                    contract.parse_stats_done(dn) if dn else None,
                    (logs / f"{base}.ask").exists(),
                    contract.parse_stats_events(ev) if ev is not None else None,
                )
            )
        )
        if (v := contract.parse_stats_verdict(read_opt(logs / f"{base}.verdict") or "")) is not None:
            lines.append(contract.serialize_ledger_mark(contract.LedgerMark(base, v)))
    write(logs / "stats.jsonl", (read_opt(logs / "stats.jsonl") or "") + "".join(lines))
    for f in logs.iterdir():
        if f.is_file() and f.name != "stats.jsonl":
            f.unlink()


@STATS
def test_ledger_only_gives_the_same_export_as_run_files_only(env: Env) -> None:
    seed(env)
    files = stats(env, "--export")
    ledger_from_files(env.logs)
    assert not list(env.logs.glob("*.meta"))
    led = stats(env, "--export")
    assert led.rc == OK, led.err
    assert led.out == files.out
    assert stats(env).out == stats(env).out


@STATS
def test_ledger_runs_are_not_counted_twice_when_run_files_remain(env: Env) -> None:
    seed(env)
    before = stats(env, "--export").out
    ledger_from_files_keep(env)
    assert stats(env, "--export").out == before


def ledger_from_files_keep(env: Env) -> None:
    snap = {f: f.read_bytes() for f in env.logs.iterdir() if f.is_file()}
    ledger_from_files(env.logs)
    for f, b in snap.items():
        if f.name != "stats.jsonl":
            _ = f.write_bytes(b)


@STATS
@MARK
def test_cwmark_appends_a_mark_and_the_latest_wins(env: Env) -> None:
    seed(env)
    assert mark(env, R1, "bad", "meh").rc == OK
    assert mark(env, R1, "ok").rc == OK
    marks = [x for x in ledger_lines(env.logs) if "mark" in x]
    assert marks == [{"run": R1, "mark": "bad", "why": "meh"}, {"run": R1, "mark": "ok", "why": ""}]
    ledger_from_files(env.logs)
    assert re.search(r"\s1/2\s", line_of(stats(env).out, rf"{SONNET} +medium"))
    assert mark(env, R1, "bad").rc == OK
    assert re.search(r"\s0/2\s", line_of(stats(env).out, rf"{SONNET} +medium"))


@MARK
def test_cwmark_marks_a_swept_run_that_is_only_in_the_ledger(env: Env) -> None:
    seed(env)
    ledger_from_files(env.logs)
    r = mark(env, R1, "ok")
    assert (r.rc, r.out.strip()) == (OK, f"cwmark: {R1} ok")
    assert ledger_lines(env.logs)[-1] == {"run": R1, "mark": "ok", "why": ""}
    assert not (env.logs / f"{R1}.verdict").exists()


@STATS
def test_a_finished_cw_run_appends_one_ledger_line(env: Env) -> None:
    r = env.run("cw", "scout", stdin="x")
    assert r.rc == OK, r.err
    (line,) = ledger_lines(env.logs)
    done = next(env.logs.glob("*.done"))
    assert line["run"] == done.name.removesuffix(".done")
    assert line["role"] == "scout"
    assert line["rc"] == 0
    assert "mark" not in line
    assert env.run("cwstats", "--days", "1", env={"CW_LOG_DIR": str(env.logs)}).rc == OK


@STATS
def test_sweep_backfills_the_ledger_before_it_deletes_old_archived_runs(env: Env) -> None:
    seed(env)
    archive = env.root / "logs-archive"
    archive.mkdir()
    assert mark(env, R1, "ok").rc == OK
    (env.logs / "stats.jsonl").unlink()  # runs and verdicts from before the ledger
    old = time.time() - 3 * 86400
    for f in list(env.logs.iterdir()):
        if f.is_file():
            moved = archive / f.name
            _ = f.rename(moved)
            os.utime(moved, (old, old))
    before = stats(env, "--export")
    assert before.rc == OK, before.err
    assert '"right": 1' in before.out
    cw.sweep(env.logs, 1)
    assert not list(archive.glob("*.meta"))
    assert not list(archive.glob("*.verdict"))
    assert (env.logs / "stats.jsonl").exists()
    assert stats(env, "--export").out == before.out


@STATS
def test_sweep_appends_an_unledgered_archived_run_before_deleting_it(env: Env) -> None:
    seed(env)
    ledger_from_files(env.logs)
    archive = env.root / "logs-archive"
    archive.mkdir()
    base = "20261029-100900-coder-1009"
    put_run(archive, base, meta(), json_text=result_json("success", 3, 0.1, 1000, "sid-9", "ok"))
    old = time.time() - 3 * 86400
    for f in archive.iterdir():
        os.utime(f, (old, old))
    cw.sweep(env.logs, 1)
    assert not list(archive.glob("*.meta"))
    assert any(x["run"] == base for x in ledger_lines(env.logs))


@pytest.mark.cmd("cw")
def test_an_unwritable_ledger_does_not_change_the_run(env: Env) -> None:
    (env.logs / "stats.jsonl").mkdir(parents=True)
    r = env.run("cw", "scout", stdin="x")
    assert r.rc == OK
    assert len([ln for ln in r.err.splitlines() if ln.startswith("cw: stats ledger:")]) == 1
