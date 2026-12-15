"""cw's pure pieces: option parsing, title, prompt contract, acceptance and rerun rules."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from cwcrew import accept, config, contract, platform, prompts, rerun, routing, runner, selfcall
from cwcrew.failure import Failure
from cwcrew.fleet import cw

EXIT_5, TERM_RC = 5, 143


def test_budget_rounds_spend_up_and_rejects_unknown_costs() -> None:
    provider = routing.Provider.API
    run = contract.RunResult(extra=(("total_cost_usd", 0.0101),))
    assert rerun.budget_env(provider, 100, run) == {"CW_API_BUDGET_CENTS": "98"}
    assert rerun.budget_env(provider, 100, contract.RunResult()) is None
    assert rerun.budget_env(provider, 100, None) is None
    assert rerun.budget_env(provider, None, run) == {}
    assert rerun.budget_env(routing.Provider.CLAUDE, 1, run) == {}


def test_getopts_clusters_attached_values_and_stops() -> None:
    assert cw.getopts(["-wX", "-t60", "-f", "a", "--", "-w"]) == [("w", ""), ("X", ""), ("t", "60"), ("f", "a")]
    assert cw.getopts(["-w", "extra", "-X"]) == [("w", "")]


@pytest.mark.parametrize(
    ("args", "first"),
    [(["-z"], "cw: illegal option -- z. Drop it"), (["-t"], "cw: option requires an argument -- t. Give it")],
)
def test_getopts_errors_end_in_usage(args: list[str], first: str) -> None:
    with pytest.raises(cw.Stop) as e:
        _ = cw.getopts(args)
    assert e.value.rc == cw.USAGE_RC
    assert len(e.value.lines) == len((first, cw.USAGE))
    assert e.value.lines[0].startswith(first)
    assert e.value.lines[0].endswith("see: cw help options")
    assert e.value.lines[1] == cw.USAGE


def test_parse_args_last_wins_and_lists_repeat() -> None:
    o = cw.parse_args(["coder", "-r", "a", "-r", "b", "-D", "/x", "-D", "/y", "-a", "Bash(ls)", "-C", "d", "-X"])
    assert (o.resume, o.adddirs, o.granted, o.dir, o.dir_set, o.escalate) == (
        "b",
        ("/x", "/y"),
        ("Bash(ls)",),
        "d",
        True,
        True,
    )
    with pytest.raises(cw.Stop):
        _ = cw.parse_args(["boss"])


@pytest.mark.parametrize(
    ("args", "env", "msg"),
    [
        (["coder", "-t", "10m"], {}, "cw: -t takes seconds, got '10m'"),
        (["coder", "-t", "0"], {}, "cw: -t takes seconds, got '0'"),
        (
            ["coder", "-M", "flash"],
            {},
            "cw: -M takes haiku|sonnet|opus (Claude) or luna|sol|astra (Codex), got 'flash'",
        ),
        (["coder", "-e", "turbo"], {}, "cw: -e takes auto|low|medium|high, got 'turbo'"),
        (["coder"], {"CW_PRIORITY": "codex:nope"}, "cw: unknown provider: nope"),
        (["coder", "-P", "nope"], {}, "cw: unknown provider: nope"),
        (["coder"], {"CW_PRIORITY": "codex:"}, "cw: empty provider name"),
        (["scout", "-p", "f"], {}, "cw: -p is for reviewer"),
        (["reviewer", "-w"], {}, "cw: reviewer has no web"),
    ],
)
def test_validate_errors(args: list[str], env: dict[str, str], msg: str) -> None:
    with pytest.raises(cw.Stop) as e:
        _ = cw.validate(cw.parse_args(args), env)
    assert len(e.value.lines) == 1
    assert e.value.lines[0].startswith(msg)
    assert "see: cw help" in e.value.lines[0]


def test_validate_priority() -> None:
    assert cw.validate(cw.parse_args(["coder"]), {}) is None
    assert cw.validate(cw.parse_args(["coder", "-P", "claude"]), {}) is None
    assert cw.validate(cw.parse_args(["coder"]), {"CW_PRIORITY": "api:claude"}) is None
    with pytest.raises(cw.Stop) as e:
        cw.validate(cw.parse_args(["coder"]), {"CW_PRIORITY": "api:nope"})
    assert e.value.rc == cw.USAGE_RC
    assert e.value.lines[0].startswith("cw: unknown provider: nope. ")
    assert "see: cw help providers" in e.value.lines[0]


@pytest.mark.parametrize(
    ("task", "title"),
    [
        ("\n\n# Goal: fix it\nmore", "fix it"),
        ("Task:\nreal line", "real line"),
        ("TASK fix", "fix"),
        ("x" * 200, "x" * 160),
        ("   \n", ""),
    ],
)
def test_task_title(task: str, title: str) -> None:
    assert cw.task_title(task) == title


def test_cut_diff_and_resolve() -> None:
    assert cw.cut_diff("abcdef", 3) == "abc\n[diff cut at 3 chars: Read the remaining files yourself]"
    assert cw.cut_diff("ab", 3) == "ab"
    assert cw.resolve("/w", "/abs") == Path("/abs")
    assert cw.resolve("/w", "C:\\x") == Path("C:\\x")
    assert cw.resolve("/w", "rel") == Path("/w/rel")


@pytest.mark.parametrize(
    ("model", "level", "want"),
    [
        ("codex/gpt-6-luna", "1", 1),
        ("codex/x", "sol", 2),
        ("codex/x", "astra", 3),
        ("agy/gemini", "1", 2),
        ("opus", "", 3),
        ("claude-sonnet-5", "", 2),
        ("haiku", "3", 1),
    ],
)
def test_contract_level(model: str, level: str, want: int) -> None:
    assert cw.contract_level(model, level) == want


def test_finish_prompt_fills_report_and_tail() -> None:
    sp = cw.finish_prompt(prompts.CODER, 1)
    assert "@@" not in sp
    assert prompts.PROTO in sp
    assert sp.endswith(prompts.TAIL_1)
    assert "VERIFIED" not in cw.finish_prompt(prompts.SCOUT, 3)
    assert cw.finish_prompt(prompts.CODER, 3).endswith("values, ")


def test_budget_line_names_turns_only_where_enforced() -> None:
    assert cw.budget_line(routing.Provider.CLAUDE, 80, 3600) == (
        " Budget: 80 turns, 60 min. Plan the work so you finish and report within it."
    )
    assert "turns" not in cw.budget_line(routing.Provider.CODEX, 80, 30)
    assert "1 min" in cw.budget_line(routing.Provider.CODEX, 80, 30)


def test_accept_rules(tmp_path: Path) -> None:
    rule = config.load({}, None, None).accept_fail_re
    assert not accept.output_ok("ok\n  FAIL test\n", rule)
    assert accept.output_ok("FAIL: 0\n", rule)
    assert accept.output_ok("FAIL x\n", "")
    assert not accept.output_ok("x\n", "(")
    assert (accept.next_effort("low"), accept.next_effort("medium"), accept.next_effort("high")) == (
        "medium",
        "high",
        "",
    )
    ev = [contract.Event(kind=k, t=0) for k in ("ok", "error", "ok")]
    assert accept.made_progress(ev)
    assert not accept.made_progress([*ev, contract.Event(kind="error", t=0)])
    f = tmp_path / "a"
    _ = f.write_text("".join(f"{i}\n" for i in range(30)), encoding="utf-8")
    assert accept.tail(f, 2) == "28\n29"
    assert accept.tail(tmp_path / "none") == ""
    assert accept.Verdict(1, "output").meta == " accept=FAIL(output)"
    assert accept.Verdict(0, "rc=0").meta == " accept=pass"


def test_accept_run_checks_output_and_exit(tmp_path: Path) -> None:
    out = tmp_path / "acc"
    rule = r"^\s*FAIL\b"
    assert accept.run("echo fine", tmp_path, out, timeout=30, fail_re=rule) == accept.Verdict(0, "rc=0")
    assert accept.run("echo FAIL x", tmp_path, out, timeout=30, fail_re=rule) == accept.Verdict(1, "output")
    assert accept.run("exit 7", tmp_path, out, timeout=30, fail_re=rule) == accept.Verdict(7, "rc=7")


def test_rerun_helpers() -> None:
    assert rerun.skip_list("", "api") == "api"
    assert rerun.skip_list("codex", "api") == "codex:api"
    assert rerun.parse_skip("codex::bogus:api") == (routing.Provider.CODEX, routing.Provider.API)
    run = contract.RunResult(subtype="context_limit")
    assert rerun.dry_subtype(routing.Provider.CODEX, Failure.LIMIT, run) == "context_limit"
    assert rerun.dry_subtype(routing.Provider.CODEX, Failure.UNKNOWN, contract.RunResult(subtype="failed")) == ""
    assert rerun.dry_subtype(routing.Provider.API, Failure.LIMIT, None) == "usage_limit"
    assert rerun.dry_subtype(routing.Provider.AGY, Failure.MODEL, None) == "model_unavailable"
    assert rerun.dry_subtype(routing.Provider.CLAUDE, Failure.AUTH, None) == ""


def test_runner_env_and_result_line() -> None:
    env = runner.scrubbed_env(
        {"CLAUDECODE": "1", "CW_API_KEY": "k", "PATH": os.pathsep.join(["/a", "/x/cmux-cli-shims", "/b"])},
        ("CW_API_KEY",),
    )
    assert env == {"PATH": os.pathsep.join(["/a", "/b"]), "CW_WORKER": "1"}
    assert runner._result_line('{"type": "result", "x": 1}') == '{"type":"result","x":1}'  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    assert runner._result_line('{"type":"assistant"}') is None  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    assert runner._redact("a SECRET b", "SECRET") == "a [api-key] b"  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001


def test_tree_snapshot_and_diff_event(tmp_path: Path) -> None:
    assert runner.tree_snapshot(tmp_path) == ""
    git = ["git", "-C", str(tmp_path)]
    _ = subprocess.run([*git, "init", "-q"], check=True)  # noqa: S603
    _ = (tmp_path / "a").write_text("1\n", encoding="utf-8")
    t0 = runner.tree_snapshot(tmp_path)
    assert t0
    assert runner.diff_event(tmp_path, t0, t0) is None
    _ = (tmp_path / "a").write_text("1\n2\n", encoding="utf-8")
    _ = (tmp_path / "b").write_text("x\n", encoding="utf-8")
    ev = runner.diff_event(tmp_path, t0, runner.tree_snapshot(tmp_path))
    assert ev is not None
    assert (ev.add, ev.del_, ev.files) == (2, 0, 2)


def test_selfcall_env_puts_the_package_first_once() -> None:
    env = selfcall.env({"PYTHONPATH": "/x"})
    assert env["PYTHONPATH"].split(os.pathsep) == [str(selfcall.ROOT), "/x"]
    assert selfcall.env(env)["PYTHONPATH"] == env["PYTHONPATH"]
    assert selfcall.argv("cwwt", "path", "n")[1:] == ["-m", "cwcrew", "cwwt", "path", "n"]


def test_run_limited_times_out_with_142(tmp_path: Path) -> None:
    code = "import time; time.sleep(30)"
    assert platform.run_limited([sys.executable, "-c", code], timeout=0.3, cwd=tmp_path) == platform.TIMEOUT_RC
    assert platform.run_limited([sys.executable, "-c", "raise SystemExit(5)"], timeout=30) == EXIT_5
    assert platform.run_limited([str(tmp_path / "missing")], timeout=30) == platform.NOT_FOUND_RC
    assert platform.signal_exit_code(-15) == TERM_RC
    assert platform.keychain_secret("") == ""


def test_project_rules_walks_up_from_a_subdir_to_the_git_root(tmp_path: Path) -> None:
    repo, sub = tmp_path / "r", tmp_path / "r" / "a" / "b"
    sub.mkdir(parents=True)
    _ = subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S603, S607
    _ = (repo / "AGENTS.md").write_text("RULES-XYZ\n", encoding="utf-8")
    got = cw.project_rules(str(sub), config.load({}, None, None))
    top = runner.git_out(sub, "rev-parse", "--show-toplevel")
    why = f"top={top!r} realpath(sub)={os.path.realpath(sub)!r} realpath(top)={os.path.realpath(top)!r}"
    assert "RULES-XYZ" in got, why


def _aged(path: Path, days: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text("x")
    t = path.stat().st_mtime - days * 86400
    os.utime(path, (t, t))
    return path


def test_sweep_archives_old_runs_and_drops_archived_past_keep(tmp_path: Path) -> None:
    logdir = tmp_path / "runs"
    (logdir / "dirs").mkdir(parents=True)
    fresh = _aged(logdir / "a.json", 1)
    old = _aged(logdir / "b.json", 3)
    archive = tmp_path / "runs-archive"
    kept = _aged(archive / "c.json", 10)
    gone = _aged(archive / "d.json", 31)
    cw.sweep(logdir, 30)
    assert fresh.exists()
    assert not old.exists()
    assert (archive / "b.json").exists()
    assert kept.exists()
    assert not gone.exists()


def test_sweep_keep_zero_never_deletes_the_archive(tmp_path: Path) -> None:
    logdir = tmp_path / "runs"
    (logdir / "dirs").mkdir(parents=True)
    old = _aged(tmp_path / "runs-archive" / "d.json", 400)
    cw.sweep(logdir, 0)
    assert old.exists()


def test_sweep_never_moves_or_deletes_the_stats_ledger(tmp_path: Path) -> None:
    logdir = tmp_path / "runs"
    (logdir / "dirs").mkdir(parents=True)
    ledger = _aged(logdir / "stats.jsonl", 400)
    cw.sweep(logdir, 1)
    assert ledger.exists()
    assert not (tmp_path / "runs-archive" / "stats.jsonl").exists()


def test_sweep_keeps_old_runs_when_the_ledger_cannot_be_written(tmp_path: Path) -> None:
    logdir = tmp_path / "runs"
    (logdir / "dirs").mkdir(parents=True)
    (logdir / "stats.jsonl").mkdir()  # a directory: every append fails
    old = _aged(tmp_path / "runs-archive" / "20250101-000000-scout-1.meta", 60)
    t = old.stat().st_mtime
    _ = old.write_text('{"role":"scout","model":"haiku","start":1}')
    os.utime(old, (t, t))
    cw.sweep(logdir, 30)
    assert old.exists()


def test_sweep_drops_session_settings_untouched_for_a_week(tmp_path: Path) -> None:
    logdir = tmp_path / "runs"
    (logdir / "dirs").mkdir(parents=True)
    active = _aged(logdir / "sessions" / "a.json", 6)
    stale = _aged(logdir / "sessions" / "b.json", 8)
    cw.sweep(logdir, 0)  # keep 0 keeps run archives, not session settings
    assert active.exists()
    assert not stale.exists()
