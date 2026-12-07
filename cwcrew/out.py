from __future__ import annotations

import sys


def err(line: str) -> None:
    """One line to stderr: cw-crew's channel for diagnostics and meta lines."""
    print(line, file=sys.stderr, flush=True)


def out(text: str) -> None:
    """Report text to stdout, as given."""
    print(text, end="", flush=True)
