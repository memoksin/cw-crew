from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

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


def test_codex_marketplace_lists_this_plugin() -> None:
    entries = load(".agents/plugins/marketplace.json")["plugins"]
    assert [e["name"] for e in entries] == [load(".codex-plugin/plugin.json")["name"]]
    assert entries[0]["source"] == {"source": "local", "path": "./"}


def test_codex_hooks_run_the_same_gates_as_claude() -> None:
    codex = hook_bins("hooks/codex-hooks.json")
    assert codex == hook_bins("hooks/hooks.json") == {"cwshunt", "cwtestreview"}
    assert all((ROOT / "bin" / name).is_file() for name in codex)
    assert "${PLUGIN_ROOT}" in (ROOT / "hooks/codex-hooks.json").read_text(encoding="utf-8")
