"""Key-backed workers must not use subscription probes or leak credentials."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from cwcrew import config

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
    "field", [{"priority": ["first"]}, {"routing": {"coder": ["first"]}}, {"profiles": {"first": PROFILE}}]
)
def test_untrusted_routes(layer: str, field: dict[str, object]) -> None:
    user = json.dumps({"profiles": {"first": PROFILE}, "priority": ["claude"]})
    doc = json.dumps(field)
    with pytest.raises(config.ConfigError):
        _ = config.load({}, user, doc if layer == "project" else None, doc if layer == "session" else None)


@pytest.mark.parametrize("session", [{"priority": ["api"]}, {"api_keychain": "test-item"}, {"api_key": SECRET}])
def test_session_cannot_enable_metered_api(session: dict[str, object]) -> None:
    assert config.load({}, None, None, json.dumps(session)).project_paid
