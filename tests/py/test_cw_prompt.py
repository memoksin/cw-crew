"""cw prompt content: contract level per model, project rules, escalation -X (port of tests/cw.sh)."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest

from cwcrew.fleet.cw import RULES_MAX
from tests.py.harness import OK, write, write_launcher

if TYPE_CHECKING:
    from pathlib import Path

    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")

L1, L2, L3 = 1, 2, 3  # contract levels
TWO_CALLS = 2
QUESTION_LINE = "QUESTION: <one concrete question>"
PERMISSION_LINE = "PERMISSION: <Tool>"
FAKE_CODEX = """\
import sys

args = sys.argv[1:]
if args[:2] == ["debug", "models"]:
    print('{"models":[{"slug":"gpt-6.2-sol","visibility":"list"}]}')
elif args[:1] == ["app-server"]:
    for _ in range(3):
        _ = sys.stdin.readline()
    print('{"id":1,"result":{}}')
    print('{"id":2,"result":{"rateLimits":{"primary":{"usedPercent":20},"secondary":{"usedPercent":3},"planType":"plus"}}}')
else:
    _ = sys.stdin.read()
    print('{"type":"turn.completed","usage":{}}')
"""


def contract(env: Env) -> object:
    metas = sorted(env.logs.glob("*.meta"), key=lambda p: p.stat().st_mtime)
    assert metas
    return json.loads(metas[-1].read_text(encoding="utf-8"))["contract"]


def system_prompt(env: Env) -> str:
    """The text after --system-prompt in the fake claude's args, up to --tools."""
    out: list[str] = []
    on = False
    for line in env.args():
        if line == "--tools":
            on = False
        if on:
            out.append(line)
        if line == "--system-prompt":
            on = True
    return "\n".join(out)


def rules_repo(env: Env) -> Path:
    repo = env.root / "rrepo"
    (repo / "sub").mkdir(parents=True)
    env.git("init", "-q", "-b", "main", cwd=repo)
    return repo


# --- contract level follows the resolved model ---


def test_contract_haiku_scout_is_explicit_and_keeps_protocol(env: Env) -> None:
    r = env.run("cw", "scout", stdin="x")
    assert r.rc == OK
    text = env.prompt() + "\n".join(env.args())
    assert "VERIFIED" in text
    assert "INFERRED" in text
    assert QUESTION_LINE in text
    assert PERMISSION_LINE in text
    assert contract(env) == L1


def test_contract_opus_coder_is_minimal_and_keeps_protocol(env: Env) -> None:
    r = env.run("cw", "coder", "-M", "opus", stdin="x")
    assert r.rc == OK
    text = env.prompt() + "\n".join(env.args())
    assert "VERIFIED" not in text
    assert "INFERRED" not in text
    assert QUESTION_LINE in text
    assert PERMISSION_LINE in text
    assert contract(env) == L3


def test_contract_sol_falling_back_to_sonnet_keeps_level_2(env: Env) -> None:
    r = env.run("cw", "coder", "-M", "sol", stdin="x", env={"CW_CODEX": "0"})
    assert r.rc == OK
    assert "sonnet" in env.args()
    assert contract(env) == L2


# --- project rules in the worker system prompt ---


def test_rules_only_claude_md_goes_into_the_claude_system_prompt(env: Env) -> None:
    repo = rules_repo(env)
    write(repo / "CLAUDE.md", "CLAUDE-RULES-XYZ\n")
    _ = env.run("cw", "scout", stdin="x", cwd=repo)
    sp = system_prompt(env)
    assert re.search(r'<project-rules path=".*CLAUDE.md">', sp)
    assert "CLAUDE-RULES-XYZ" in sp
    assert sp.startswith("You are a read-only ")


def test_rules_agents_md_beats_claude_md_walking_up_from_a_subdir(env: Env) -> None:
    repo = rules_repo(env)
    write(repo / "CLAUDE.md", "CLAUDE-RULES-XYZ\n")
    write(repo / "AGENTS.md", "AGENTS-RULES-XYZ\n")
    _ = env.run("cw", "coder", "-C", "sub", stdin="x", cwd=repo)
    sp = system_prompt(env)
    assert "AGENTS-RULES-XYZ" in sp
    assert "CLAUDE-RULES-XYZ" not in sp


def test_rules_off_adds_nothing(env: Env) -> None:
    repo = rules_repo(env)
    write(repo / "AGENTS.md", "AGENTS-RULES-XYZ\n")
    _ = env.run("cw", "scout", stdin="x", cwd=repo, env={"CW_RULES": "0"})
    sp = system_prompt(env)
    assert sp.startswith("You are a read-only ")
    assert "project-rules" not in sp
    assert "AGENTS-RULES-XYZ" not in sp


def test_rules_oversize_file_is_cut_with_a_notice(env: Env) -> None:
    repo = rules_repo(env)
    write(repo / "AGENTS.md", "a" * (RULES_MAX + 200))
    _ = env.run("cw", "scout", stdin="x", cwd=repo)
    sp = system_prompt(env)
    assert re.search(rf"cut at {RULES_MAX} bytes: Read .*AGENTS.md for the rest", sp)
    assert "a" * (RULES_MAX + 1) not in sp


def test_rules_files_outside_the_git_root_are_never_used(env: Env) -> None:
    repo = rules_repo(env)
    write(env.root / "AGENTS.md", "OUTSIDE-RULES\n")
    _ = env.run("cw", "scout", stdin="x", cwd=repo)
    sp = system_prompt(env)
    assert sp.startswith("You are a read-only ")
    assert "project-rules" not in sp
    assert "OUTSIDE-RULES" not in sp


def test_rules_codex_instructions_file_carries_the_rules(env: Env) -> None:
    repo = rules_repo(env)
    write(repo / "AGENTS.md", "CX-RULES-XYZ\n")
    script = env.root / "fake_codex.py"
    write(script, FAKE_CODEX)
    write_launcher(env.bin, "codex", script)
    _ = env.run("cw", "coder", "-M", "sol", stdin="x", cwd=repo, env={"CW_CODEX": "1"})
    sps = sorted(env.logs.glob("*.sp"), key=lambda p: p.stat().st_mtime)
    assert sps
    text = sps[-1].read_text(encoding="utf-8")
    assert "CX-RULES-XYZ" in text
    assert "<project-rules" in text


def test_rules_priority_claude_includes_project_rules(env: Env) -> None:
    repo = rules_repo(env)
    write(repo / "AGENTS.md", "CX-RULES-XYZ\n")
    _ = env.run("cw", "scout", stdin="x", cwd=repo, env={"CW_PRIORITY": "claude"})
    sp = system_prompt(env)
    assert "<project-rules" in sp
    assert "CX-RULES-XYZ" in sp


# --- escalation on failed acceptance (-X / CW_ESCALATE=1): once, one level up, never past high ---


def flaky(env: Env) -> str:
    ok = env.root / "esc-ok"
    return f"if [ -e '{ok}' ]; then exit 0; else touch '{ok}'; echo 'FAIL boom'; exit 1; fi"


def test_escalate_failed_acceptance_resumes_once_at_next_effort(env: Env) -> None:
    r = env.run("cw", "coder", "-X", "-e", "low", "-T", flaky(env), stdin="x")
    assert r.rc == OK
    assert len(env.calls()) == TWO_CALLS
    assert "escalating effort low→medium" in r.err
    assert re.search(r"effort=medium\(flag\) .* accept=pass", r.err)
    assert "medium" in env.args()
    prompt = env.prompt()
    assert any(line.startswith("Acceptance failed. Output below.") for line in prompt.splitlines())
    assert "FAIL boom" in prompt
    assert "do not weaken the check" in prompt


def test_escalate_env_works_and_default_medium_goes_to_high(env: Env) -> None:
    r = env.run("cw", "coder", "-T", flaky(env), stdin="x", env={"CW_ESCALATE": "1"})
    assert r.rc == OK
    assert "escalating effort medium→high" in r.err
    assert re.search(r"effort=high\(flag\) .* accept=pass", r.err)


def test_escalate_already_high_does_not_escalate_and_says_why(env: Env) -> None:
    r = env.run("cw", "coder", "-X", "-e", "high", "-T", flaky(env), stdin="x")
    assert len(env.calls()) == 1
    assert "not escalating: effort is already high" in r.err
    assert "accept=FAIL" in r.err


def test_escalate_is_off_without_flag_or_env(env: Env) -> None:
    r = env.run("cw", "coder", "-T", flaky(env), stdin="x")
    assert len(env.calls()) == 1
    assert "escalating" not in r.err
    assert re.search(r"effort=medium\(default\) .* accept=FAIL", r.err)


def test_escalate_only_once_per_cw_call(env: Env) -> None:
    r = env.run("cw", "coder", "-X", "-e", "low", "-T", "echo FAIL always; exit 1", stdin="x")
    assert len(env.calls()) == TWO_CALLS
    assert r.err.count("escalating effort") == 1
    assert "accept=FAIL" in r.err


def test_escalate_survives_the_turn_limit_auto_continue(env: Env) -> None:
    r = env.run("cw", "coder", "-X", "-e", "low", "-T", flaky(env), stdin="x", env={"FAKE_TURNS": "1"})
    assert r.rc == OK
    assert "auto-continuing" in r.err
    assert "escalating effort low→medium" in r.err
