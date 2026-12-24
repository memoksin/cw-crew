"""Fake `codex` CLI: serves `debug models`, `app-server` rate limits and `exec` JSONL, chosen by FAKE_* env vars."""

from __future__ import annotations

import hashlib
import http.client
import itertools
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from tests.py.harness import wait_for

FAKE = Path(os.environ["FAKE"])
ENV = os.environ

CATALOG = """{"models":[
    {"slug":"gpt-6-luna","visibility":"list","context_window":272000,"effective_context_window_percent":95},
    {"slug":"gpt-6.9-sol","visibility":"list","context_window":500000,"effective_context_window_percent":95},
    {"slug":"gpt-6.10-sol","visibility":"list","context_window":1000001,"effective_context_window_percent":95},
    {"slug":"gpt-99-sol","visibility":"hide"},
    {"slug":"gpt-99-sol-preview","visibility":"list"},
    {"slug":"gpt-6.2-astra","visibility":"list","context_window":1000000,"effective_context_window_percent":95}
  ]}"""
LUNA_ONLY = '{"models":[{"slug":"gpt-6-luna","visibility":"list"}]}'
NOMODEL = "The 'gpt-6.10-sol' model is not supported when using Codex with a ChatGPT account."
LIMIT = '{"type":"turn.failed","error":{"message":"You have hit your usage limit"}}'


def say(line: str) -> None:
    print(line, flush=True)


def models() -> int:
    with (FAKE / "catalog-calls").open("a", encoding="utf-8") as f:
        _ = f.write("call\n")
    mode = ENV.get("FAKE_CATALOG", "ok")
    if mode == "fail":
        return 1
    say({"invalid": "not-json", "luna": LUNA_ONLY}.get(mode, CATALOG))
    return 0


def app_server() -> int:
    for _ in range(3):
        _ = sys.stdin.readline()
    say('{"id":1,"result":{}}')
    if ENV.get("FAKE_USED") == "error":
        say('{"id":2,"error":{"message":"not signed in"}}')
    else:
        used, plan = ENV.get("FAKE_USED", "20"), ENV.get("FAKE_PLAN", "plus")
        say(
            '{"id":2,"result":{"rateLimits":{"primary":{"usedPercent":'
            + used
            + '},"secondary":{"usedPercent":3},"planType":"'
            + plan
            + '"}}}'
        )
    _ = sys.stdin.read()  # stay up until cwcodex is done with us
    return 0


def chat_roundtrip(args: list[str]) -> int:
    settings: dict[str, str] = {}
    for flag, value in itertools.pairwise(args):
        if flag == "-c":
            name, _, raw = value.partition("=")
            settings[name] = raw
    provider = json.loads(settings["model_provider"])
    if provider != "cwprofile":
        raise ValueError
    prefix = f"model_providers.{provider}."
    wire = str(json.loads(settings[prefix + "wire_api"]))
    key = str(json.loads(settings[prefix + "env_key"]))
    if wire != "responses" or key != "CW_RESPONSES_KEY":
        raise ValueError
    url = urlsplit(str(json.loads(settings[prefix + "base_url"])))
    if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port:
        raise ValueError
    token = ENV[key]
    with (FAKE / "token-hashes").open("a", encoding="utf-8") as hashes:
        _ = hashes.write(hashlib.sha256(token.encode()).hexdigest() + "\n")
    if not token or token == ENV["FAKE_TXT"] or any(token in arg for arg in args):
        raise ValueError
    body = {
        "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "test"}]}],
        "tools": [{"type": "function", "name": "read"}],
    }
    conn = http.client.HTTPConnection("127.0.0.1", url.port, timeout=3)
    try:
        conn.request("POST", url.path + "/" + wire, json.dumps(body), {"Authorization": f"Bearer {token}"})
        response = conn.getresponse()
        if response.status == http.client.TOO_MANY_REQUESTS:
            say(json.dumps({"type": "turn.failed", "error": {"message": f"{response.status} {response.reason}"}}))
            return 1
        if response.status != http.client.OK:
            raise ValueError
        events = [json.loads(line[6:]) for line in response.read().splitlines() if line.startswith(b"data: ")]
        if events[-1]["type"] != "response.completed":
            raise ValueError
        text = events[-2]["item"]["content"][0]["text"]
        counts = events[-1]["response"]["usage"]
        usage = {
            "input_tokens": counts["input_tokens"],
            "cached_input_tokens": counts["input_tokens_details"]["cached_tokens"],
            "output_tokens": counts["output_tokens"],
        }
    finally:
        conn.close()
    report = f"{text} {ENV['FAKE_TXT']} {token}"
    print(report, file=sys.stderr)
    say(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": report}}))
    say(json.dumps({"type": "turn.completed", "usage": usage}))
    return 0


def run_exec(args: list[str]) -> int:
    assert "ANTHROPIC_API_KEY" not in ENV
    assert "ANTHROPIC_AUTH_TOKEN" not in ENV
    _ = (FAKE / "cxargs").write_text("".join(a + "\n" for a in args), encoding="utf-8")
    _ = (FAKE / "cxprompt").write_text(sys.stdin.read(), encoding="utf-8")
    _ = (FAKE / "cxuv").write_text(ENV.get("UV_NO_SYNC", "") + "\n", encoding="utf-8")
    say('{"type":"thread.started","thread_id":"cx-1"}')
    if ENV.get("FAKE_STDERR"):
        print(ENV["FAKE_STDERR"], file=sys.stderr)
    if gate := ENV.get("FAKE_GATE"):
        assert not ENV.get("CODEX_THREAD_ID")
        assert not ENV.get("CLAUDE_CODE_SESSION_ID")
        Path(gate + ".ready").touch()
        wait_for(Path(gate).exists, timeout=30, what="lead to release worker")
    mode = ENV.get("FAKE_CX", "ok")
    if mode == "chat":
        return chat_roundtrip(args)
    if mode == "missing_usage":
        say('{"type":"item.completed","item":{"type":"agent_message","text":"DONE"}}')
        say('{"type":"turn.completed"}')
        return 0
    if mode == "tool_error":
        say('{"type":"item.completed","item":{"type":"command_execution","exit_code":1}}')
    if mode == "limit":
        say(LIMIT)
        return 1
    if mode == "nomodel":
        say('{"type":"error","message":"' + NOMODEL + '"}')
        say('{"type":"turn.failed","error":{"message":"' + NOMODEL + '"}}')
        return 1
    if mode == "edit":
        with Path("a.txt").open("a", encoding="utf-8") as f:
            _ = f.write("x\n")
        say(LIMIT)
        return 1
    if ENV.get("FAKE_THINK"):
        say('{"type":"item.completed","item":{"id":"0","type":"reasoning","text":"' + ENV["FAKE_THINK"] + '"}}')
    say('{"type":"item.started","item":{"id":"1","type":"command_execution","command":"ls"}}')
    say(
        '{"type":"item.completed","item":{"id":"1","type":"command_execution","command":"ls",'
        '"exit_code":0,"aggregated_output":""}}'
    )
    say(
        '{"type":"item.completed","item":{"id":"2","type":"agent_message","text":"'
        + ENV.get("FAKE_TXT", "DONE cx")
        + '"}}'
    )
    say('{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":60,"output_tokens":7}}')
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args[:2] == ["debug", "models"]:
        return models()
    if args[:1] == ["app-server"]:
        return app_server()
    return run_exec(args)


if __name__ == "__main__":
    sys.exit(main())
