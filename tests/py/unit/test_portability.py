"""Rules that keep cwcrew the same on every OS, checked on the source so macOS catches Windows breakage."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[3] / "cwcrew"
SOURCES = sorted(PKG.rglob("*.py"))
SPAWNERS = {"run", "Popen", "call", "check_call", "check_output"}


def calls(path: Path) -> list[ast.Call]:
    return [n for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(n, ast.Call)]


def where(path: Path, node: ast.AST) -> str:
    return f"{path.relative_to(PKG.parent)}:{getattr(node, 'lineno', 0)}"


def text_mode(call: ast.Call) -> str | None:
    """'w'/'a' for write_text() or open('w'|'a', ...) on text files, else None."""
    f = call.func
    if isinstance(f, ast.Attribute) and f.attr == "write_text":
        return "w"
    if (isinstance(f, ast.Attribute) and f.attr == "open") or (isinstance(f, ast.Name) and f.id == "open"):
        mode = next((a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)), "r")
        mode = next(
            (k.value.value for k in call.keywords if k.arg == "mode" and isinstance(k.value, ast.Constant)), mode
        )
        if isinstance(mode, str) and mode[:1] in "wa" and "b" not in mode:
            return mode
    return None


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(PKG)))
def test_text_writes_pin_the_newline(path: Path) -> None:
    """Windows text mode writes CRLF; run files and state files are LF for every reader."""
    bad = [where(path, c) for c in calls(path) if text_mode(c) and not any(k.arg == "newline" for k in c.keywords)]
    assert not bad, f"text write without newline=: {bad}"


@pytest.mark.parametrize("path", [p for p in SOURCES if p.name != "platform.py"], ids=lambda p: str(p.relative_to(PKG)))
def test_processes_start_through_platform(path: Path) -> None:
    """platform.run/popen resolve argv[0] on PATH the same way on every OS and decode UTF-8."""
    bad = [
        where(path, c)
        for c in calls(path)
        if isinstance(c.func, ast.Attribute)
        and c.func.attr in SPAWNERS
        and isinstance(c.func.value, ast.Name)
        and c.func.value.id == "subprocess"
    ]
    assert not bad, f"use platform.run/popen: {bad}"
