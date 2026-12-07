"""bin/cwpy: the shell launcher every ported command goes through."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import ROOT, USAGE

if TYPE_CHECKING:
    from pathlib import Path

NO_PYTHON = 127
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the sh launcher; Windows uses cwpy.cmd")


def run(path: str) -> subprocess.CompletedProcess[str]:
    sh = shutil.which("sh")
    assert sh is not None
    return subprocess.run(  # noqa: S603 - fixed launcher path
        [sh, str(ROOT / "bin" / "cwpy")],
        env={**os.environ, "PATH": path},
        capture_output=True,
        text=True,
        check=False,
    )


def test_finds_python_and_runs_the_package() -> None:
    r = run(os.environ["PATH"])
    assert (r.returncode, "usage: python -m cwcrew" in r.stderr) == (USAGE, True)


def test_no_python_and_no_uv_prints_the_install_hint(tmp_path: Path) -> None:
    for tool in ("sh", "dirname"):
        found = shutil.which(tool)
        assert found is not None
        (tmp_path / tool).symlink_to(found)
    r = run(str(tmp_path))
    assert (r.returncode, "needs Python 3.11+" in r.stderr) == (NO_PYTHON, True)
