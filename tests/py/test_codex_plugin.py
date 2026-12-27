from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from cwcrew.wake import WATCH_SECONDS

ROOT = Path(__file__).resolve().parents[2]


def load(rel: str) -> Any:  # noqa: ANN401 - raw JSON
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def hook_bins(rel: str) -> set[str]:
    text = (ROOT / rel).read_text(encoding="utf-8")
    return set(re.findall(r"/bin/(\w+)\\\" --hook", text))


def test_codex_manifest_matches_the_claude_one() -> None:
    codex, claude = load(".codex-plugin/plugin.json"), load(".claude-plugin/plugin.json")
    assert (codex["name"], codex["version"]) == (claude["name"], claude["version"])
    assert (ROOT / codex["skills"] / "orchestrate" / "SKILL.md").is_file()
    assert (ROOT / codex["hooks"]).is_file()


def test_claude_plugin_starts_the_board_for_its_session() -> None:
    server = load(".claude-plugin/plugin.json")["mcpServers"]["cw-crew-board"]
    assert server == {"command": "sh", "args": ["${CLAUDE_PLUGIN_ROOT}/bin/cwboard", "--claude"]}


def test_codex_marketplace_lists_this_plugin() -> None:
    entries = load(".agents/plugins/marketplace.json")["plugins"]
    assert [e["name"] for e in entries] == [load(".codex-plugin/plugin.json")["name"]]
    assert entries[0]["source"] == {"source": "local", "path": "./"}


def test_codex_hooks_run_the_same_gates_as_claude() -> None:
    codex = hook_bins("hooks/codex-hooks.json")
    assert codex == hook_bins("hooks/hooks.json") == {"cwshunt", "cwtestreview", "cwwake"}
    hooks = load("hooks/codex-hooks.json")["hooks"]
    assert list(hooks) == ["PreToolUse", "PostToolUse", "Stop"]
    (post,) = hooks["PostToolUse"]
    assert post["matcher"] == "Bash"
    (handler,) = post["hooks"]
    assert handler["type"] == "command"
    assert hooks["Stop"][0]["hooks"][0]["type"] == "command"
    assert handler["async"] is True
    assert handler["timeout"] > WATCH_SECONDS
    assert handler["command"] == 'sh "${PLUGIN_ROOT}/bin/cwwake" --hook'
    assert handler["command"] == hooks["Stop"][0]["hooks"][0]["command"]
    claude = load("hooks/hooks.json")["hooks"]
    for event in ("PostToolUse", "Stop"):
        (entry,) = claude[event]
        (action,) = entry["hooks"]
        assert action["command"] == 'sh "${CLAUDE_PLUGIN_ROOT}/bin/cwwake" --hook --claude'
        assert {**action, "command": handler["command"]} == hooks[event][0]["hooks"][0]
    pre = claude["PreToolUse"]
    assert any("Grep" in h["matcher"].split("|") and "/bin/cwshunt" in h["hooks"][0]["command"] for h in pre)
    assert not hooks["Stop"][0]["hooks"][0].get("async")
    assert all((ROOT / "bin" / name).is_file() for name in codex)
    assert "${PLUGIN_ROOT}" in (ROOT / "hooks/codex-hooks.json").read_text(encoding="utf-8")


COMMANDS = ("priority", "sandbox", "config")
SKILL_BODY_CAP = 4000


def test_codex_commands_are_plain_skills_codex_will_not_skip() -> None:
    folder = ROOT / load(".codex-plugin/plugin.json")["commands"]
    assert folder.is_dir()
    assert sorted(p.stem for p in folder.glob("*.md")) == sorted(COMMANDS)
    for p in folder.glob("*.md"):
        raw = p.read_bytes()
        text = raw.decode("utf-8")
        assert len(raw) < SKILL_BODY_CAP, p.name
        front = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
        assert front, p.name
        assert re.search(r"^description: \S", front[1], re.MULTILINE), p.name
        assert "$ARGUMENTS" not in text, p.name
        assert not re.search(r"\$\d", text), p.name
        assert not re.search(r"^!|!`", text, re.MULTILINE), p.name
        assert "escalated permissions" in text, p.name


def test_codex_priority_command_sets_user_level_then_drops_the_session_override() -> None:
    text = (ROOT / "codex-commands/priority.md").read_text(encoding="utf-8")
    first, second = "cw config set --user priority", "cw config unset --session priority"
    assert text.index(first) < text.index(second) < text.index("cw config get priority")


def test_codex_sandbox_command_is_session_only() -> None:
    text = (ROOT / "codex-commands/sandbox.md").read_text(encoding="utf-8")
    assert "cw config set --session sandbox." in text
    assert "--user" not in text
