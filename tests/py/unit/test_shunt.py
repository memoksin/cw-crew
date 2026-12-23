"""shunt hook: the lead's big whole-file reads are denied and sent to a cw scout."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from cwcrew import config, platform, runner, shunt
from tests.py.harness import USAGE, wait_for

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

ROOT_ENV = {"PATH": "/usr/bin"}
# a child Python needs the OS env (Windows: SYSTEMROOT); no CW_* setting of the machine running the tests
CHILD_ENV = {k: v for k, v in os.environ.items() if not k.startswith("CW_")}


@pytest.fixture
def big(tmp_path: Path) -> Path:
    f = tmp_path / "big.py"
    _ = f.write_text("x = 1\n" * 400, encoding="utf-8")
    return f


def run(tmp_path: Path, tool: str, inp: dict[str, object], env: dict[str, str] | None = None) -> str | None:
    event = {"tool_name": tool, "tool_input": inp, "cwd": str(tmp_path)}
    return shunt.decide(event, {**ROOT_ENV, **(env or {})}, home=tmp_path)


def test_big_whole_read_is_denied_with_a_scout_command(tmp_path: Path, big: Path) -> None:
    reason = run(tmp_path, "Read", {"file_path": str(big)})
    assert reason is not None
    assert f"cwshunt {shlex.quote(str(big))}" in reason
    assert "offset" in reason


@pytest.mark.parametrize(
    "extra",
    [{"offset": 60}, {"limit": 349}, {"offset": 1, "limit": 20}, {"offset": 390, "limit": 2000}, {"pages": "1-3"}],
)
def test_targeted_read_passes(tmp_path: Path, big: Path, extra: dict[str, object]) -> None:
    assert run(tmp_path, "Read", {"file_path": str(big), **extra}) is None


@pytest.mark.parametrize("extra", [{"offset": 10}, {"limit": 2000}, {"offset": 1, "limit": 350}])
def test_wide_range_counts_as_a_whole_read(tmp_path: Path, big: Path, extra: dict[str, object]) -> None:
    assert run(tmp_path, "Read", {"file_path": str(big), **extra}) is not None


def test_few_but_very_long_lines_are_denied(tmp_path: Path) -> None:
    f = tmp_path / "wide.json"
    _ = f.write_text("x" * 200_000, encoding="utf-8")
    reason = run(tmp_path, "Read", {"file_path": str(f)})
    assert reason is not None
    assert "KB" in reason
    assert run(tmp_path, "Bash", {"command": "cat wide.json"}) is not None
    assert run(tmp_path, "Read", {"file_path": str(f), "limit": 1}) is None


def test_small_file_passes(tmp_path: Path) -> None:
    f = tmp_path / "small.py"
    _ = f.write_text("x\n" * 349, encoding="utf-8")
    assert run(tmp_path, "Read", {"file_path": str(f)}) is None


def test_binary_and_missing_files_pass(tmp_path: Path) -> None:
    b = tmp_path / "img.png"
    _ = b.write_bytes(b"\x89PNG\0" + b"\n" * 1000)
    assert run(tmp_path, "Read", {"file_path": str(b)}) is None
    assert run(tmp_path, "Read", {"file_path": str(tmp_path / "nope")}) is None


@pytest.mark.parametrize(
    "cmd",
    [
        "cat big.py",
        "head -n 400 big.py",
        "cd . && tail -400 big.py",
        "tail -n +2 big.py",
        "bat big.py",
        "bat -pp -r 1:380 big.py",
        "bat --line-range=20: big.py",
        "less ./big.py",
        "command cat big.py",
        "LC_ALL=C cat -n big.py",
        "sed -n 1,350p big.py",
        "sed -n '1,$p' big.py",
        "sed 's/x/y/' big.py",
        "sed -n -e 1,200p -e 201,400p big.py",
    ],
)
def test_bash_reader_of_big_file_is_denied(tmp_path: Path, big: Path, cmd: str) -> None:
    assert big.exists()
    assert run(tmp_path, "Bash", {"command": cmd}) is not None


@pytest.mark.parametrize(
    "cmd",
    [
        "cat big.py | rg x",
        "rg x big.py",
        "cat small.py",
        "cat big.py > copy.py",
        "cat 'unclosed",
        "wc -l big.py",
        "head big.py",
        "head -n 50 big.py",
        "head -c 200 big.py",
        "tail -20 big.py",
        "tail -n +380 big.py",
        "bat -r 10:60 big.py",
        "bat --line-range=60: big.py",
        "sed -n 10,60p big.py",
        "sed -n 380,900p big.py",
        "sed -n /x/p big.py",
        "sed -i s/x/y/ big.py",
        "command -v cat big.py",
    ],
)
def test_bash_pipes_other_tools_and_small_files_pass(tmp_path: Path, big: Path, cmd: str) -> None:
    assert big.exists()
    _ = (tmp_path / "small.py").write_text("x\n", encoding="utf-8")
    assert run(tmp_path, "Bash", {"command": cmd}) is None


def test_byte_count_is_not_a_line_count(tmp_path: Path, big: Path) -> None:
    env = {"CW_SHUNT_MIN_LINES": "10"}
    assert big.exists()
    assert run(tmp_path, "Bash", {"command": "head big.py"}, env) is not None
    assert run(tmp_path, "Bash", {"command": "head -c 1 big.py"}, env) is None


@pytest.mark.parametrize(("size", "denied"), [(52_499, False), (52_500, True)])
def test_wide_file_cutoff(tmp_path: Path, size: int, denied: bool) -> None:  # noqa: FBT001 - a parametrized expectation
    f = tmp_path / "wide.json"
    _ = f.write_text("x" * size, encoding="utf-8")
    assert (run(tmp_path, "Read", {"file_path": str(f)}) is not None) is denied


def test_worker_context_passes(tmp_path: Path, big: Path) -> None:
    assert run(tmp_path, "Read", {"file_path": str(big)}, {"CW_WORKER": "1"}) is None
    assert runner.scrubbed_env({"PATH": "/a"})["CW_WORKER"] == "1"


def test_switch_off_passes(tmp_path: Path, big: Path) -> None:
    assert run(tmp_path, "Read", {"file_path": str(big)}, {"CW_SHUNT": "0"}) is None


def test_threshold_env_is_respected(tmp_path: Path, big: Path) -> None:
    assert run(tmp_path, "Read", {"file_path": str(big)}, {"CW_SHUNT_MIN_LINES": "401"}) is None
    assert run(tmp_path, "Read", {"file_path": str(big)}, {"CW_SHUNT_MIN_LINES": "400"}) is not None


def test_bad_setting_never_blocks(tmp_path: Path, big: Path) -> None:
    # exit 2 from a PreToolUse hook blocks the call: a bad env value must fail open instead
    event = json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(big)}, "cwd": str(tmp_path)})
    p = subprocess.run(
        [sys.executable, "-m", "cwcrew", "cwshunt", "--hook"],
        input=event,
        capture_output=True,
        text=True,
        env={**CHILD_ENV, "HOME": str(tmp_path), "CW_SHUNT_MIN_LINES": "x"},
        check=False,
    )
    assert p.returncode == 1
    assert p.stdout == ""


def test_hook_prints_a_deny_decision(tmp_path: Path, big: Path) -> None:
    event = json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(big)}, "cwd": str(tmp_path)})
    p = subprocess.run(
        [sys.executable, "-m", "cwcrew", "cwshunt", "--hook"],
        input=event,
        capture_output=True,
        text=True,
        env={**CHILD_ENV, "HOME": str(tmp_path)},
        check=True,
    )
    out = json.loads(p.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"
    assert "cwshunt" in out["permissionDecisionReason"]


# --- routing: local model unless CW_LOCAL_SKIP says no, the machine is busy or the local run fails ------------

ANSWER = "import sys; sys.stdin.read(); print('<think>hm</think>line 3')"
FAIL = "import sys; sys.stdin.read(); sys.exit('boom')"


@pytest.fixture
def scout(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def fake(path: str, question: str) -> int:
        calls.append(f"{path}: {question}")
        return 0

    monkeypatch.setattr(shunt, "run_scout", fake)
    monkeypatch.setattr(shunt, "busy", returns(None))
    return calls


def returns(value: str | None) -> Callable[[config.Config], str | None]:
    def probe(_cfg: config.Config) -> str | None:
        return value

    return probe


def cfg_with(code: str) -> config.Config:
    return config.load({"CW_LOCAL_CMD": f'{sys.executable} -c "{code}"'}, None, None)


def test_idle_machine_asks_the_local_model(big: Path, scout: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert shunt.ask(str(big), "where?", cfg_with(ANSWER)) == 0
    assert capsys.readouterr().out == "line 3\n"
    assert scout == []


@pytest.mark.parametrize(("printed", "local"), [("game running: Minecraft", False), ("", True)])
def test_local_skip_command_decides(
    big: Path,
    scout: list[str],
    capsys: pytest.CaptureFixture[str],
    printed: str,
    local: bool,  # noqa: FBT001
) -> None:
    skip = f"{sys.executable} -c \"print('{printed}')\""
    cfg = config.load({"CW_LOCAL_CMD": cfg_with(ANSWER).local_cmd, "CW_LOCAL_SKIP": skip}, None, None)
    assert shunt.ask(str(big), "where?", cfg) == 0
    out = capsys.readouterr().out
    assert (out == "line 3\n") is local
    assert ("[cwshunt] game running: Minecraft; answer from a cw scout" in out) is not local
    assert len(scout) == (0 if local else 1)


def test_busy_machine_sends_the_question_to_a_scout(
    big: Path, scout: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(shunt, "busy", returns("load 13.0 on 14 cores"))
    assert shunt.ask(str(big), "where?", cfg_with(ANSWER)) == 0
    assert "load 13.0" in capsys.readouterr().out
    assert len(scout) == 1


def test_local_failure_falls_back_to_a_scout_and_says_why(
    big: Path, scout: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert shunt.ask(str(big), "where?", cfg_with(FAIL)) == 0
    assert "local model failed rc=1: boom" in capsys.readouterr().out
    assert len(scout) == 1


def test_no_local_model_by_default_goes_straight_to_a_scout(
    big: Path, scout: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert shunt.ask(str(big), "where?", config.load({}, None, None)) == 0
    assert capsys.readouterr().out == ""  # not a fallback: nothing to explain
    assert len(scout) == 1


def test_readers_list_is_a_setting(tmp_path: Path, big: Path) -> None:
    assert big.exists()
    assert run(tmp_path, "Bash", {"command": "bat big.py"}, {"CW_SHUNT_READERS": "cat"}) is None
    assert run(tmp_path, "Bash", {"command": "view big.py"}, {"CW_SHUNT_READERS": "view"}) is not None


@pytest.mark.parametrize(
    ("load", "pressure", "busy"), [(4.0, 1, False), (11.0, 1, True), (1.0, 2, True), (1.0, 4, True)]
)
def test_busy_signal(load: float, pressure: int, busy: bool) -> None:  # noqa: FBT001
    assert (shunt.too_busy(load, 14, pressure, 75) is not None) is busy


def test_local_timeout_stops_the_whole_process_tree(tmp_path: Path) -> None:
    # a wrapper (uvx, a script) that starts the model: on timeout the model must not keep the GPU busy
    pidfile = tmp_path / "pid"
    child = "import time; time.sleep(60)"
    code = (
        "import subprocess, sys, pathlib; "
        f"p = subprocess.Popen([sys.executable, '-c', {child!r}]); "
        f"pathlib.Path({str(pidfile)!r}).write_text(str(p.pid)); p.wait()"
    )
    answer, why = shunt.run_local(f'{sys.executable} -c "{code}"', "q", timeout=2)
    assert answer is None
    assert "timed out after 2s" in why
    pid = int(pidfile.read_text())
    wait_for(lambda: not platform.is_alive(pid), what="the model process to stop")


@pytest.mark.parametrize(
    ("tool", "params"),
    [
        ("Read", {"file_path": "/home/user/.config/cw-crew/cw.json", "limit": 1}),
        ("Grep", {"path": ".claude/cw.json"}),
        ("Bash", {"command": "jq '.providers' ~/.config/cw-crew/cw.json | head"}),
        ("Bash", {"command": "python -c \"print(open('cw.json').read())\""}),
        ("Bash", {"command": "rg key '.cw-crew/cw.json'"}),
    ],
)
@pytest.mark.parametrize("env", [{"CW_SHUNT": "0", "CW_WORKER": "1"}, {"CW_SHUNT": "0"}, {}])
def test_settings_are_private_even_with_shunt_disabled(
    tmp_path: Path, tool: str, params: dict[str, object], env: dict[str, str]
) -> None:
    reason = run(tmp_path, tool, params, env)
    assert reason
    assert "cw config get" in reason


def test_safe_settings_commands_stay_available(tmp_path: Path) -> None:
    blocked = run(tmp_path, "Bash", {"command": "cat .cw-crew/cw.json"})
    assert blocked
    assert "cw config get" in blocked
    for command in (
        "cw config get priority",
        "cw config set mode lean",
        "cat cw.json.example",
        "git commit -m 'fix: guard cw.json reads'",
    ):
        assert run(tmp_path, "Bash", {"command": command}) is None


def test_shunt_never_sends_settings_to_a_model(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "cw.json"
    _ = path.write_text("{}", encoding="utf-8")
    assert shunt.ask(str(path), "read this", cfg_with(ANSWER)) == USAGE
    assert "cw config get" in capsys.readouterr().err
