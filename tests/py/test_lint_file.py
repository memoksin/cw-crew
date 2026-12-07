from __future__ import annotations

from pathlib import Path

from tools import lint_file


def test_file_path_from_hook_json() -> None:
    assert lint_file.file_path('{"tool_input": {"file_path": "/a/b.py"}}') == "/a/b.py"
    assert lint_file.file_path('{"tool_input": {"command": "ls"}}') is None


def test_python_gets_format_then_lint_others_by_suffix() -> None:
    py = lint_file.commands(Path("x.py"))
    assert [c[3] for c in py] == ["format", "check"]
    assert lint_file.commands(Path("x.tsx"))[-1][-2] == "eslint"
    assert lint_file.commands(Path("x.png")) == []
