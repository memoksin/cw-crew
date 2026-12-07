"""Fake `agy` CLI: answers `/usage` with quota lines, else records args and HOME and plays a stream-json run."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

FAKE = Path(os.environ["FAKE"])
ENV = os.environ
INIT: dict[str, object] = {"event": "init", "conversation_id": "c-1"}


def emit(obj: dict[str, object]) -> None:
    print(json.dumps(obj, separators=(",", ":")), flush=True)


def step(state: str, **extra: object) -> dict[str, object]:
    return {"event": "step_update", "step_update": {"step_type": "tool", "state": state, **extra}}


def fail(message: str) -> int:
    emit(INIT)
    _ = sys.stderr.write(message + "\n")
    return 1


def main() -> int:
    args = sys.argv[1:]
    if len(args) > 1 and args[1] == "/usage":
        left = ENV.get("FAKE_AGY_LEFT", "80")
        print(f"Gemini Models\tWeekly Limit Remaining\t{left}%\tx")
        print("Gemini Models\tFive Hour Limit Remaining\t90%\tx")
        return 0
    _ = (FAKE / "agyargs").write_text("".join(a + "\n" for a in args), encoding="utf-8")
    _ = (FAKE / "agyhome").write_text(ENV.get("HOME", ""), encoding="utf-8")
    if ENV.get("FAKE_AGY_NOMODEL"):
        return fail("Error: model gemini-4-hydrogen-low not found")
    if ENV.get("FAKE_AGY_LIMIT"):
        return fail("RESOURCE_EXHAUSTED: quota")
    if ENV.get("FAKE_AGY_QUOTA_OK"):
        _ = sys.stderr.write("note: quota resets daily\n")
    emit(INIT)
    emit(step("ACTIVE", tool_name="read_file", tool_info={"parameters": {"Path": "/r/a.txt"}}))
    emit(step("DONE", tool_name="read_file"))
    emit({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE"}})
    emit(
        {
            "event": "result",
            "result": {
                "conversation_id": "c-1",
                "status": "SUCCESS",
                "response": "DONE agy",
                "num_turns": 1,
                "usage": {"input_tokens": 5, "output_tokens": 2, "cache_read_tokens": 3},
            },
        }
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
