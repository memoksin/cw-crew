"""Key-backed workers must not use subscription probes or leak credentials."""

from __future__ import annotations

import hashlib
import http.client
import http.server
import json
import re
import socket
import threading
import time
from typing import TYPE_CHECKING

import pytest

from cwcrew import config, profiles
from cwcrew.providers import chat
from tests.py.responses_smoke import TOKEN, ChatEndpoint

if TYPE_CHECKING:
    from tests.py.harness import Env

PROFILE = {
    "driver": "codex",
    "protocol": "responses",
    "base_url": "https://openrouter.ai/api/v1",
    "key_ref": "env:TEST_PROVIDER_KEY",
    "models": {"1": "openai/gpt-5", "2": "openai/gpt-5-mini"},
    "capabilities": ["tools", "stream", "usage", "resume", "sandbox"],
    "prices": {"openai/gpt-5": [100, 10, 200]},
}
SECRET = "fake-profile-credential"  # noqa: S105


def setup_profiles(env: Env) -> None:
    path = config.user_config_path(env.root / "home")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"profiles": {"first": PROFILE, "second": PROFILE}, "priority": ["first", "second"]}
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    env.vars["TEST_PROVIDER_KEY"] = SECRET


def test_profile_launch_and_resume(env: Env) -> None:
    setup_profiles(env)
    result = env.run("cw", "scout", stdin="hello")
    assert result.rc == 0, result.err
    assert not (env.fake / "catalog-calls").exists()
    args = env.read("cxargs")
    assert "openrouter.ai/api/v1" in args
    assert "--ignore-user-config" in args
    assert SECRET not in args + result.err + result.out
    resumed = env.run("cw", "scout", "-r", "cx-1", "-M", "sol", stdin="more")
    assert resumed.rc == 0, resumed.err
    assert "openai/gpt-5-mini" not in env.read("cxargs")
    assert "first/openai/gpt-5" in resumed.err


def test_exhaustion_and_paid_fallback(env: Env) -> None:
    setup_profiles(env)
    assert env.run("cw", "scout", stdin="hello", env={"FAKE_CX": "limit"}).rc != 0
    assert env.run("cw", "scout", "-n", stdin="hello").rc != 0
    result = env.run("cw", "scout", "-P", "second", "-n", "--json", stdin="hello")
    assert result.rc == 0, result.err
    facts = json.loads(result.out.splitlines()[-1])
    assert facts["provider"] == "second"
    assert facts["driver"] == "codex"
    assert "resume" in facts["capabilities"]


def test_profile_trust() -> None:
    for name, profile in (("api", PROFILE), ("mine", {**PROFILE, "key_ref": SECRET})):
        with pytest.raises(config.ConfigError):
            _ = config.load({}, json.dumps({"profiles": {name: profile}}), None)
    with pytest.raises(config.ConfigError):
        _ = config.load({}, None, json.dumps({"profiles": {"mine": PROFILE}}))


def test_profile_budget_and_doctor(env: Env) -> None:
    setup_profiles(env)
    path = config.user_config_path(env.root / "home")
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(api_budget_cents=9, daily_budget={"cents": 10, "timezone": "UTC"})
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    for args in ((), ("-r", "cx-1")):
        result = env.run("cw", "scout", *args, stdin="hello")
        assert result.rc == 0, result.err
    doctor = env.run("cw", "doctor")
    assert "8 cents" in doctor.out
    assert "insufficient local daily budget" in doctor.out
    assert env.run("cw", "scout", stdin="hello").rc != 0
    assert not (env.logs / "dirs" / ".spent-first").exists()


def test_stderr_and_report_hide_credentials(env: Env) -> None:
    setup_profiles(env)
    result = env.run("cw", "scout", stdin="hello", env={"FAKE_TXT": SECRET, "FAKE_STDERR": SECRET})
    assert result.rc == 0, result.err
    assert SECRET not in result.out + result.err
    assert all(SECRET.encode() not in f.read_bytes() for f in env.logs.rglob("*") if f.is_file())


def test_paid_key_required_before_reserving(env: Env) -> None:
    setup_profiles(env)
    path = config.user_config_path(env.root / "home")
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(api_budget_cents=10, daily_budget={"cents": 10, "timezone": "UTC"})
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    assert env.run("cw", "scout", stdin="hello", env={"TEST_PROVIDER_KEY": ""}).rc != 0
    assert env.run("cw", "scout", stdin="hello").rc == 0


def test_chat_protocol_is_separate(env: Env) -> None:
    setup_profiles(env)
    path = config.user_config_path(env.root / "home")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profiles"]["first"]["protocol"] = "chat_completions"
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    result = env.run("cw", "scout", "-n", stdin="hello")
    assert result.rc != 0
    assert "Chat Completions unsupported" in result.err
    assert "paid fallback not approved" in result.err


def test_acceptance_cannot_read_credentials(env: Env) -> None:
    setup_profiles(env)
    result = env.run("cw", "coder", "-T", 'test -z "$TEST_PROVIDER_KEY$CW_RESPONSES_KEY"', stdin="hello")
    assert "accept=pass" in result.err, result.out


def test_json_escaped_key_never_reaches_log(env: Env) -> None:
    setup_profiles(env)
    special = SECRET + '"quoted'
    result = env.run(
        "cw", "scout", stdin="hello", env={"TEST_PROVIDER_KEY": special, "FAKE_TXT": json.dumps(special)[1:-1]}
    )
    assert special not in result.out
    assert all(SECRET.encode() not in f.read_bytes() for f in env.logs.rglob("*") if f.is_file())


def test_cost_is_shared_with_pane(env: Env) -> None:
    setup_profiles(env)
    assert env.run("cw", "scout", stdin="hello").rc == 0
    events = next(env.logs.glob("*.events")).read_text(encoding="utf-8").splitlines()
    result = next(json.loads(line) for line in events if json.loads(line)["e"] == "result")
    assert result["cost"] == pytest.approx((40 * 100 + 60 * 10 + 7 * 200) / 100_000_000)


def test_missing_profile_key_can_reach_approved_fallback(env: Env) -> None:
    setup_profiles(env)
    path = config.user_config_path(env.root / "home")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profiles"]["first"]["key_ref"] = "env:MISSING_TEST_CREDENTIAL"
    data["profiles"]["second"]["allow_fallback"] = True
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    result = env.run("cw", "scout", stdin="hello")
    assert result.rc == 0, result.err
    assert "provider=second" in result.err


def test_project_cannot_supply_session_settings(env: Env) -> None:
    other = env.root / "other"
    src = config.sources({"CODEX_THREAD_ID": "lead"}, env.repo, env.root / "home")
    assert src.project_path is not None
    src.project_path.parent.mkdir(exist_ok=True)
    _ = src.project_path.write_text(json.dumps({"log_dir": str(other)}), encoding="utf-8")
    assert config.sources(src.env, env.repo, env.root / "home").session_path == src.session_path


def test_budgeted_worker_without_usage_keeps_hold_and_skips_acceptance(env: Env) -> None:
    setup_profiles(env)
    path = config.user_config_path(env.root / "home")
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(api_budget_cents=10, daily_budget={"cents": 10, "timezone": "UTC"})
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    result = env.run("cw", "scout", "-T", "echo ran > checked", stdin="hello", env={"FAKE_CX": "missing_usage"})
    assert result.rc != 0
    assert not (env.repo / "checked").exists()
    assert "insufficient local daily budget" in env.run("cw", "scout", "-n", stdin="hello").err


def test_profile_tool_error_does_not_poison_the_account(env: Env) -> None:
    setup_profiles(env)
    result = env.run("cw", "scout", stdin="hello", env={"FAKE_CX": "tool_error"})
    assert result.rc == 0, result.err
    events = next(env.logs.glob("*.events")).read_text(encoding="utf-8").splitlines()
    assert "error" in [json.loads(line)["e"] for line in events]
    assert not (env.logs / "dirs" / ".spent-first").exists()


@pytest.mark.parametrize("role", ["scout", "coder", "reviewer"])
@pytest.mark.parametrize("url", ["https://api.openai.com/v1", PROFILE["base_url"], "https://example.test/v1"])
def test_responses_routes(env: Env, role: str, url: str) -> None:
    setup_profiles(env)
    path = config.user_config_path(env.root / "home")
    profile = {**PROFILE, "base_url": url, "models": {"1": "test-model", "2": "test-model"}}
    data = {"profiles": {"custom": profile}, "priority": ["claude"], "routing": {role: ["custom"]}}
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    _ = (env.repo / "a.txt").write_text("changed", encoding="utf-8")
    result = env.run("cw", role, stdin="hello")
    assert result.rc == 0, result.err
    args = env.read("cxargs")
    assert f'model_providers.cwprofile.base_url="{url}"' in args
    assert 'model_providers.cwprofile.wire_api="responses"' in args
    assert SECRET not in args + result.err + result.out


@pytest.mark.parametrize("layer", ["project", "session"])
@pytest.mark.parametrize(
    "field",
    [
        {"priority": ["first"]},
        {"routing": {"coder": ["first"]}},
        {"profiles": {"first": PROFILE}},
        {"log_dir": "untrusted"},
    ],
)
def test_untrusted_routes(layer: str, field: dict[str, object]) -> None:
    user = json.dumps({"profiles": {"first": PROFILE}, "priority": ["claude"]})
    doc = json.dumps(field)
    with pytest.raises(config.ConfigError):
        _ = config.load({}, user, doc if layer == "project" else None, doc if layer == "session" else None)


@pytest.mark.parametrize(
    "session",
    [{"priority": ["api"]}, {"routing": {"coder": ["api"]}}, {"api_keychain": "test-item"}, {"api_key": SECRET}],
)
def test_session_cannot_enable_metered_api(env: Env, session: dict[str, object]) -> None:
    assert config.load({}, None, None, json.dumps(session)).project_paid
    env.vars.update(CW_API_KEY=SECRET, CW_PRIORITY="api", CODEX_THREAD_ID="test-session")
    assert env.run("cw", "coder", stdin="hello").rc == 0
    assert env.calls() == ["api "]
    src = config.sources(env.vars, env.repo, env.root / "home")
    assert src.session_path is not None
    src.session_path.parent.mkdir(exist_ok=True, parents=True)
    _ = src.session_path.write_text(json.dumps(session), encoding="utf-8")
    blocked = env.run("cw", "coder", stdin="hello")
    assert blocked.rc != 0
    assert "project or session cannot enable a paid account" in blocked.err
    assert env.calls() == ["api "]


def test_chat_opt_in(env: Env) -> None:
    setup_profiles(env)
    path = config.user_config_path(env.root / "home")
    profile = {
        **PROFILE,
        "protocol": "chat_completions",
        "chat_bridge": True,
        "capabilities": ["tools", "stream", "usage", "sandbox", "resume", "schema", "web"],
    }
    _ = path.write_text(json.dumps({"profiles": {"chat": profile}}), encoding="utf-8")
    result = env.run("cw", "scout", "-P", "chat", "-n", "--json", stdin="hello")
    assert result.rc == 0, result.err
    assert json.loads(result.out.splitlines()[-1])["protocol"] == "chat_completions"
    schema = env.repo / "schema.json"
    _ = schema.write_text('{"type":"object"}', encoding="utf-8")
    for args in (("-w",), ("-S", str(schema))):
        denied = env.run("cw", "scout", "-P", "chat", "-n", *args, stdin="hello")
        assert denied.rc != 0
        assert "Chat bridge supports fresh text and function calls only" in denied.err


def test_chat_redacts_and_preserves_cooldown(env: Env) -> None:
    setup_profiles(env)
    path = config.user_config_path(env.root / "home")
    handler = type("Chat", (ChatEndpoint,), {"authenticated": False})
    env.vars["TEST_PROVIDER_KEY"] = TOKEN
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/v1"
        profile = {
            **PROFILE,
            "base_url": url,
            "protocol": "chat_completions",
            "chat_bridge": True,
            "models": {"1": "gpt-5"},
            "prices": {"gpt-5": [100, 10, 200]},
        }
        data = {"profiles": {"chat": profile}, "priority": ["chat", "claude"]}
        _ = path.write_text(json.dumps(data), encoding="utf-8")
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            env.vars.update(FAKE_CX="chat", FAKE_TXT=TOKEN, CW_TIMEOUT="10")
            result = env.run("cw", "scout", stdin="hello")
            assert result.rc == 0, result.err
            assert handler.authenticated
            assert "DONE smoke [api-key] [api-key]" in result.out
            events = next(env.logs.glob("*.events")).read_text(encoding="utf-8").splitlines()
            final = next(json.loads(line) for line in events if json.loads(line)["e"] == "result")
            assert final["cost"] == pytest.approx((8 * 100 + 2 * 10 + 4 * 200) / 100_000_000)
            assert "[api-key] [api-key]" in next(env.logs.glob("*.err")).read_text()
            assert TOKEN not in result.err + result.out + env.read("cxargs")
            resume = env.run("cw", "scout", "-r", "cx-1", "-n", stdin="more")
            assert resume.rc != 0
            assert "Chat bridge supports fresh text and function calls only" in resume.err
            handler.mode = "429"
            handler.authenticated = False
            limited = env.run("cw", "scout", stdin="hello")
            assert handler.authenticated
            assert "chat_error=upstream_http_429" in limited.err
            assert limited.rc == 0, limited.err
            assert env.calls() == [" "]
            assert "DONE review: clean" in limited.out
            dry = env.run("cw", "scout", "-n", "--json", stdin="hello")
            assert json.loads(dry.out.splitlines()[-1])["provider"] == "claude"
            mark = env.logs / "dirs" / ".spent-chat"
            assert mark.exists()
            env.age(mark, 3601)
            handler.mode = "success"
            handler.authenticated = False
            assert env.run("cw", "scout", stdin="hello").rc == 0
            assert handler.authenticated
        finally:
            server.shutdown()
    digests = env.read("token-hashes").splitlines()
    assert len(set(digests)) == 3  # noqa: PLR2004 - one credential per launch
    for path in env.logs.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert TOKEN.encode() not in content
            assert not any(
                hashlib.sha256(value).hexdigest() in digests for value in re.findall(rb"[0-9a-f]{64}", content)
            )


def test_chat_timeout_auth_and_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    release = threading.Event()

    class HeldReply(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            _ = self.rfile.read(int(self.headers["Content-Length"]))
            calls.append(1)
            _ = release.wait(timeout=10)

    listeners: list[socket.socket] = []
    original_listen = socket.socket.listen

    def track_listener(sock: socket.socket, backlog: int) -> None:
        original_listen(sock, backlog)
        listeners.append(sock)

    def interrupt(profile: profiles.Profile) -> None:
        with chat.bridge(profile, SECRET, "test", 1) as (target, token):
            conn = http.client.HTTPConnection(target.base_url.split("/")[2], timeout=2)
            assert token != SECRET
            conn.request("POST", "/v1/responses", b"{}")
            assert conn.getresponse().status == http.client.FORBIDDEN
            body = {"input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "test"}]}]}
            conn.request("POST", "/v1/responses", json.dumps(body), {"Authorization": "Bearer invalid"})
            assert conn.getresponse().status == http.client.FORBIDDEN
            assert not calls
            start = time.monotonic()
            conn.request("POST", "/v1/responses", json.dumps(body), {"Authorization": f"Bearer {token}"})
            response = conn.getresponse()
            assert conn.timeout is not None
            assert 1 <= time.monotonic() - start < conn.timeout
            assert calls == [1]
            assert response.status == http.client.GATEWAY_TIMEOUT
            assert json.loads(response.read()) == {"error": {"message": "chat_error=timeout"}}
            conn.close()
            assert len(listeners) == 1
            assert listeners[0].fileno() >= 0
            raise KeyboardInterrupt

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), HeldReply) as server:
        url = f"http://127.0.0.1:{server.server_port}/v1"
        data = {**PROFILE, "base_url": url, "protocol": "chat_completions", "chat_bridge": True}
        profile = profiles.parse({"local": data}, ())["local"]
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            monkeypatch.setattr(socket.socket, "listen", track_listener)
            with pytest.raises(KeyboardInterrupt):
                interrupt(profile)
        finally:
            release.set()
            server.shutdown()
    assert listeners[0].fileno() == -1


def test_chat_function_translation() -> None:
    fn = {"name": "read", "arguments": "{}"}
    message = {"tool_calls": [{"id": "c", "function": fn}]}
    reply: dict[str, object] = {
        "choices": [{"message": message, "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3},
    }
    item = json.loads(chat.events(reply).splitlines()[4][6:])["item"]
    history = [item, {"type": "function_call_output", "call_id": "c", "output": "done"}]
    wire = json.loads(chat.translate({"input": history, "tools": [{"type": "function", "name": "read"}]}, "test"))
    assert wire["messages"][0] == {"role": "assistant", "tool_calls": [{"id": "c", "type": "function", "function": fn}]}
    assert wire["messages"][1] == {"role": "tool", "tool_call_id": "c", "content": "done"}


@pytest.mark.parametrize("status", [200, 401, 429])
def test_chat_transport(status: int) -> None:
    handler = type("Transport", (ChatEndpoint,), {"mode": "success" if status == http.client.OK else str(status)})
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/v1"
        profile = profiles.Profile(
            "local", "chat_completions", url, "env:TEST", {}, (), {}, allow_fallback=False, chat_bridge=True
        )
        function = {
            "name": "read",
            "description": "Read a file",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        }
        request = {
            "instructions": "check",
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "test"}]}],
            "tools": [{"type": "function", **function}],
        }
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            code, content = chat.forward(profile, TOKEN, "gpt-5", json.dumps(request).encode(), 2)
        finally:
            server.shutdown()
    assert handler.authenticated
    assert handler.payload == {
        "model": "gpt-5",
        "messages": [{"role": "system", "content": "check"}, {"role": "user", "content": "test"}],
        "tools": [{"type": "function", "function": function}],
        "parallel_tool_calls": False,
    }
    assert code == status
    assert TOKEN.encode() not in content
    assert (b"DONE smoke" in content) == (status == http.client.OK)


def test_loopback_bridge_starts_without_reverse_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_lookup(_address: str) -> str:
        pytest.fail("The local bridge must not wait on hostname resolution")

    monkeypatch.setattr(socket, "getfqdn", unexpected_lookup)
    profile = profiles.parse({"local": {**PROFILE, "protocol": "chat_completions", "chat_bridge": True}}, ())["local"]
    with chat.bridge(profile, SECRET, "test", 1) as (target, _token):
        assert target.base_url.startswith("http://127.0.0.1:")
