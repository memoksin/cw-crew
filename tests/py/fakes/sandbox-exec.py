"""Fake `sandbox-exec`: copies the profile (`-f PROFILE`) to $FAKE/sb, then runs the wrapped command unboxed."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def main() -> int:
    args = sys.argv[1:]
    _ = shutil.copyfile(args[1], Path(os.environ["FAKE"]) / "sb")
    return subprocess.run(args[2:], check=False).returncode  # noqa: S603 - the command cw wraps


if __name__ == "__main__":
    sys.exit(main())
