"""Fake `claude` for cwgo -A: a coder edits files in its cwd; a reviewer answers $RV (port of tests/cwgo.sh's fake)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from cwcrew.platform import is_alive

FAKE = Path(os.environ["FAKE"])
ENV = os.environ


def append(name: str, text: str) -> None:
    with (FAKE / name).open("a", encoding="utf-8") as f:
        _ = f.write(text)


def fleet_pid_alive() -> bool:
    pid_file = Path(ENV.get("CW_FLEET", "")) / f"{ENV.get('CW_NAME', '')}.pid"
    if not pid_file.is_file():
        return False
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except ValueError:
        return False
    return is_alive(pid)  # os.kill(pid, 0) on Windows is Ctrl+C to the whole console


def main() -> int:
    args = sys.argv[1:]
    append("args", "".join(a + "\n" for a in args))
    prompt = sys.stdin.read()
    if fleet_pid_alive():
        _ = (FAKE / "worker.live").write_text("live\n", encoding="utf-8")
    if "Review against this task spec" in prompt:
        if fleet_pid_alive():
            _ = (FAKE / "rv.live").write_text("live\n", encoding="utf-8")
        append("rv.called", " ".join(args) + "\n")
        txt = ENV.get("RV") or "DONE review: clean"
    else:
        _ = Path("a.txt").write_text("one\ntwo\nthree\n" + "more\n" * int(ENV.get("BIG_LINES", "0")), encoding="utf-8")
        _ = Path("new.txt").write_text("x\n", encoding="utf-8")
        txt = ENV.get("REPORT") or "DONE"
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "sid-1"}, separators=(",", ":")))
    result: dict[str, object] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": txt,
        "session_id": "sid-1",
        "num_turns": 1,
        "usage": {
            "input_tokens": 1,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "output_tokens": 1,
        },
        "modelUsage": {"m": {}},
        "permission_denials": [],
        "total_cost_usd": 0.01,
    }
    print(json.dumps(result, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
