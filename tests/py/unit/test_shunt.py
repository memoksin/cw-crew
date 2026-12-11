"""shunt hook: the lead's big whole-file reads are denied and sent to a cw scout."""

from __future__ import annotations

import json
import plistlib
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from cwcrew import config, runner, shunt

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

ROOT_ENV = {"PATH": "/usr/bin"}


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
    assert f"cwshunt {big}" in reason
    assert "offset" in reason


@pytest.mark.parametrize("extra", [{"offset": 10}, {"limit": 50}, {"offset": 1, "limit": 20}, {"pages": "1-3"}])
def test_targeted_read_passes(tmp_path: Path, big: Path, extra: dict[str, object]) -> None:
    assert run(tmp_path, "Read", {"file_path": str(big), **extra}) is None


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
    "cmd", ["cat big.py", "head -n 400 big.py", "cd . && tail big.py", "bat big.py", "less ./big.py"]
)
def test_bash_reader_of_big_file_is_denied(tmp_path: Path, big: Path, cmd: str) -> None:
    assert big.exists()
    assert run(tmp_path, "Bash", {"command": cmd}) is not None


@pytest.mark.parametrize(
    "cmd", ["cat big.py | rg x", "rg x big.py", "cat small.py", "cat big.py > copy.py", "cat 'unclosed", "wc -l big.py"]
)
def test_bash_pipes_other_tools_and_small_files_pass(tmp_path: Path, big: Path, cmd: str) -> None:
    assert big.exists()
    _ = (tmp_path / "small.py").write_text("x\n", encoding="utf-8")
    assert run(tmp_path, "Bash", {"command": cmd}) is None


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
        env={**ROOT_ENV, "HOME": str(tmp_path), "CW_SHUNT_MIN_LINES": "x"},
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
        env={**ROOT_ENV, "HOME": str(tmp_path)},
        check=True,
    )
    out = json.loads(p.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"
    assert "cwshunt" in out["permissionDecisionReason"]


# --- routing: local model unless a game runs, the machine is busy or the local run fails ---------------------------

ANSWER = "import sys; sys.stdin.read(); print('<think>hm</think>line 3')"
FAIL = "import sys; sys.stdin.read(); sys.exit('boom')"


@pytest.fixture
def scout(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def fake(path: str, question: str) -> int:
        calls.append(f"{path}: {question}")
        return 0

    monkeypatch.setattr(shunt, "run_scout", fake)
    monkeypatch.setattr(shunt, "running_game", returns(None))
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


def test_game_sends_the_question_to_a_scout(
    big: Path, scout: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(shunt, "running_game", returns("Minecraft"))
    assert shunt.ask(str(big), "where?", cfg_with(ANSWER)) == 0
    assert "game running: Minecraft" in capsys.readouterr().out
    assert scout == [f"{big}: where?"]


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


def test_empty_local_cmd_means_scout(big: Path, scout: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert shunt.ask(str(big), "where?", config.load({"CW_LOCAL_CMD": ""}, None, None)) == 0
    assert "no local model set" in capsys.readouterr().out
    assert len(scout) == 1


@pytest.mark.parametrize(
    ("load", "pressure", "busy"), [(4.0, 1, False), (11.0, 1, True), (1.0, 2, True), (1.0, 4, True)]
)
def test_busy_signal(load: float, pressure: int, busy: bool) -> None:  # noqa: FBT001
    assert (shunt.too_busy(load, 14, pressure, 75) is not None) is busy


LSAPPINFO = """ 1) "Finder" ASN:0x0-0x1001:
    bundleID="com.apple.finder"
    bundle path="/System/Library/CoreServices/Finder.app"
 2) "java" ASN:0x0-0x2002:
    bundleID=[ NULL ]
 3) "PrismLauncher" ASN:0x0-0x3003:
    bundleID="org.prismlauncher.PrismLauncher"
    bundle path="/Applications/PrismLauncher.app"
"""


def test_game_rules_follow_the_hammerspoon_port(tmp_path: Path) -> None:
    cfg = config.load({}, None, None)
    finder, java, prism = shunt.apps(LSAPPINFO)
    assert java == {"name": "java"}
    assert shunt.is_game(java, cfg)
    assert not shunt.is_game(finder, cfg)
    assert not shunt.is_game({**prism, "name": "Minecraft"}, cfg)  # never a game, even by name
    assert shunt.is_game({"name": "x", "bundle path": "/Users/a/steamapps/common/X/X.app"}, cfg)
    app = tmp_path / "Chess.app" / "Contents"
    app.mkdir(parents=True)
    _ = (app / "Info.plist").write_bytes(
        plistlib.dumps({"LSApplicationCategoryType": "public.app-category.board-games"})
    )
    assert shunt.is_game({"name": "Chess", "bundle path": str(tmp_path / "Chess.app")}, cfg)
    assert not shunt.is_game(java, config.load({"CW_GAME_NAMES": ""}, None, None))
