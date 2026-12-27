"""Fake `claude` CLI: records its args, prompt and env, then plays a stream-json run chosen by FAKE_* env vars."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

FAKE = Path(os.environ["FAKE"])
ENV = os.environ


def emit(obj: dict[str, object]) -> None:
    print(json.dumps(obj, separators=(",", ":")), flush=True)


def resumed_sid(args: list[str]) -> str:
    return args[args.index("--resume") + 1] if "--resume" in args else ""


def is_api() -> bool:
    return "ANTHROPIC_API_KEY" in ENV


def inline_files(args: list[str]) -> list[str]:
    """Record --settings <file> and --system-prompt-file <file> as the inline text they carry.

    The system prompt's own path goes last too (`--system-prompt-file <file>`), for tests that read the file.
    """
    out: list[str] = []
    files: list[str] = []
    it = iter(args)
    for a in it:
        if a in ("--settings", "--system-prompt-file"):
            value = next(it, "")
            out += ["--settings" if a == "--settings" else "--system-prompt", Path(value).read_text(encoding="utf-8")]
            if a == "--system-prompt-file":
                files += [a, value]
        else:
            out.append(a)
    return [*out, *files]


def run_hook() -> None:
    """FAKE_SH: a shell command the worker "ran" (edits files in the cwd)."""
    if ENV.get("FAKE_SH"):
        _ = subprocess.run(ENV["FAKE_SH"], shell=True, check=False)  # noqa: S602 - test-controlled command


def reported_cost() -> dict[str, float]:
    return {} if ENV.get("FAKE_OMIT_COST") else {"total_cost_usd": 0.01}


def main() -> int:
    args = inline_files(sys.argv[1:])
    _ = (FAKE / "args").write_text("".join(a + "\n" for a in args), encoding="utf-8")
    _ = (FAKE / "prompt").write_text(sys.stdin.read(), encoding="utf-8")
    _ = (FAKE / "ep").write_text(ENV.get("CLAUDE_CODE_ENTRYPOINT", ""), encoding="utf-8")
    _ = (FAKE / "ttl").write_text(ENV.get("CLAUDE_CODE_PROMPT_CACHE_TTL", ""), encoding="utf-8")
    _ = (FAKE / "key").write_text("set" if is_api() else "", encoding="utf-8")
    _ = (FAKE / "auth").write_text("set" if "ANTHROPIC_AUTH_TOKEN" in ENV else "", encoding="utf-8")
    with (FAKE / "calls").open("a", encoding="utf-8") as calls:
        _ = calls.write(f"{'api' if is_api() else ''} {resumed_sid(args)}\n")

    run_hook()
    emit({"type": "system", "subtype": "init", "session_id": "sid-1"})
    if ENV.get("FAKE_STDERR"):
        _ = sys.stderr.write(ENV["FAKE_STDERR"] + "\n")
    if ENV.get("FAKE_STOP"):
        emit({"type": "system", "subtype": "init", "session_id": "sid-stop"})
        return int(ENV["FAKE_STOP"])
    dry = ENV.get("FAKE_DRY", "")
    if dry == "api-stderr" and is_api():
        _ = sys.stderr.write("billing: Credit balance is too low\n")
        return 1
    if (dry == "api" and is_api()) or (dry == "claude" and not is_api()):
        if ENV.get("FAKE_DRY_EDIT") == "1":
            with Path("a.txt").open("a", encoding="utf-8") as f:
                _ = f.write("progress\n")
        emit(
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": "Credit balance is too low: usage limit reached",
                "session_id": "sid-1",
            }
        )
        return 1
    if dry == "api-model" and is_api():
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "api_error_status": 404,
                "result": "There's an issue with the selected model (x). "
                "It may not exist or you may not have access to it.",
                "session_id": "sid-m",
            }
        )
        return 1
    if ENV.get("FAKE_RAW"):
        _ = sys.stdout.write(ENV["FAKE_RAW"] + "\n")
        return 1
    sub = ENV.get("FAKE_SUBTYPE", "success")
    if ENV.get("FAKE_TURNS") == "1" and "--resume" not in args:
        with Path("a.txt").open("a", encoding="utf-8") as f:
            _ = f.write("progress\n")
        sub = "error_max_turns"
        emit({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": False}]}})
    result: dict[str, object] = {
        "type": "result",
        "subtype": sub,
        "is_error": ENV.get("FAKE_ERROR", "false") == "true",
        "result": ENV.get("FAKE_RESULT", "DONE review: clean"),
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
        **reported_cost(),
    }
    if ENV.get("FAKE_SO"):
        result["structured_output"] = {"ok": True, "n": 1}
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
