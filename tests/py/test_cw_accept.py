"""cwgo -A: main-tree acceptance output decides whether the applied patch stays (port of tests/cw.sh, -A section)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import ROOT, write

if TYPE_CHECKING:
    from tests.py.harness import Env


def nohup_works() -> bool:
    """cwgo starts workers through nohup, redirected like cwgo does; some sandboxes refuse that."""
    nohup = shutil.which("nohup")
    if nohup is None:
        return False
    with open(os.devnull, "rb") as src, open(os.devnull, "wb") as dst:  # noqa: PTH123
        done = subprocess.run([nohup, "true"], stdin=src, stdout=dst, stderr=subprocess.PIPE, check=False)  # noqa: S603
    return done.returncode == 0 and b"can't detach" not in done.stderr


pytestmark = [
    pytest.mark.cmd("cwgo"),
    pytest.mark.skipif(not nohup_works(), reason="nohup cannot detach in this environment (cwgo needs it)"),
]

# mode -> (message the main-tree run prints, CW_ACCEPT_FAIL_RE override or None to unset, patch kept?)
MODES: dict[str, tuple[str, str | None, bool]] = {
    "fail": ("FAIL test", None, False),
    "script": ("SCRIPT ERROR: test", None, False),
    "custom": ("BROKEN test", "^BROKEN", False),
    "exit": ("test exited", None, False),
    "off": ("FAIL test", "", True),
    "zero": ("FAIL: 0", None, True),
}


def make_worktree(env: Env, name: str) -> Path:
    """Create the worktree through the bash cwwt: setup is not what these tests characterize."""
    bash = shutil.which("bash")
    assert bash is not None
    done = subprocess.run(  # noqa: S603 - fixed bash, repo-owned script
        [bash, str(ROOT / "bin" / "cwwt"), "create", name],
        cwd=env.repo,
        env=env.vars,
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("mode", list(MODES))
def test_accept_checks_main_tree_output(env: Env, mode: str) -> None:
    msg, fail_re, kept = MODES[mode]
    wt = make_worktree(env, "accept")
    write(wt / "applied.txt", "applied\n")
    # Only the main tree has a .git directory; the worker's worktree run stays clean (exit 0).
    acc = f"if [ -d .git ]; then echo '{msg}' >&2; [ '{mode}' != exit ]; fi"
    extra = {} if fail_re is None else {"CW_ACCEPT_FAIL_RE": fail_re}
    fleet = env.root / "fleet"
    r = env.run(
        "cwgo",
        "-A",
        f"apply-{mode}",
        "coder",
        "-W",
        "accept",
        "-T",
        acc,
        stdin="x",
        env={"CW_FLEET": str(fleet), **extra},
    )
    meta = (fleet / f"apply-{mode}.err").read_text(encoding="utf-8")
    assert re.search(r"^\[cw coder .* accept=pass ", meta, re.MULTILINE)
    if kept:
        assert re.search(r"^=== APPLIED ", r.out, re.MULTILINE)
        assert (env.repo / "applied.txt").is_file()
        assert not wt.exists()
    else:
        assert re.search(r"^=== APPLY REVERTED ", r.out, re.MULTILINE)
        assert not (env.repo / "applied.txt").exists()
        assert (wt / "applied.txt").is_file()
