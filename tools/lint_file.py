"""PostToolUse hook: fix and lint the one file an agent just edited; exit 2 feeds the findings back."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEEDBACK = 2
RUFF = (sys.executable, "-m", "ruff")
NPX = ("npx", "--no-install")


def commands(path: Path) -> list[list[str]]:
    """Fixers first, then the linters whose findings the agent must see."""
    f = str(path)
    match path.suffix:
        case ".py" | ".pyi":
            return [[*RUFF, "format", "-q", f], [*RUFF, "check", "--fix", "-q", f]]
        case ".ts" | ".tsx" | ".js":
            return [
                [*NPX, "prettier", "--write", "--log-level", "warn", f],
                [*NPX, "eslint", f],
            ]
        case ".md":
            return [[*NPX, "markdownlint-cli2", "--fix", f]]
        case _:
            return []


def file_path(hook_json: str) -> str | None:
    match json.loads(hook_json):
        case {"tool_input": {"file_path": str(raw)}}:
            return raw
        case _:
            return None


def main() -> int:
    raw = file_path(sys.stdin.read())
    if raw is None:
        return 0
    path = Path(raw).resolve()
    if not path.is_file() or not path.is_relative_to(ROOT):
        return 0
    rc = 0
    for cmd in commands(path):
        done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)  # noqa: S603 - fixed tools, one path
        if done.returncode != 0:
            _ = sys.stderr.write(f"{' '.join(cmd[:3])}:\n{done.stdout}{done.stderr}")
            rc = FEEDBACK
    return rc


if __name__ == "__main__":
    sys.exit(main())
