"""cw provider priority: Codex/API/Claude order, API key handling, fallback hops (port of tests/cw.sh)."""

from __future__ import annotations

import http.server
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
from contextlib import closing
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from cwcrew import budget, config
from cwcrew.fleet import cw as worker
from cwcrew.providers import api, codex
from cwcrew.routing import HANDOFF
from tests.py.harness import FAIL, OK, USAGE, Result

if TYPE_CHECKING:
    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")
SECRET = "priority-secret-not-for-logs"  # noqa: S105 - fake key
SOL = "gpt-6.10-sol"
ASTRA = "gpt-6.2-astra"
NO_CREDIT = 400


def setup(env: Env, priority: str = "api:claude", *, key: bool = True) -> None:
    """Priority runs: independent of model level, an API key unless `key` is false."""
    env.vars.update(CW_PRIORITY=priority)
    if key:
        env.vars["CW_API_KEY"] = SECRET


def test_short_prompt_cache_defaults_only_for_claude_workers(env: Env) -> None:
    setup(env)
    _ = env.vars.pop("CLAUDE_CODE_PROMPT_CACHE_TTL", None)
    assert cw(env, "scout", "-P", "claude").rc == OK
    assert env.read("ttl") == "5m"
    assert cw(env, "coder", "-P", "claude", CLAUDE_CODE_PROMPT_CACHE_TTL="1h").rc == OK
    assert env.read("ttl") == "1h"
    assert cw(env, "scout", "-P", "api").rc == OK
    assert env.read("ttl") == ""


def test_api_budget_applies_only_to_api(env: Env) -> None:
    setup(env)
    assert cw(env, "scout", CW_API_BUDGET_CENTS="135").rc == OK
    args = env.args()
    assert args[args.index("--max-budget-usd") + 1] == "1.35"
    assert cw(env, "scout", "-P", "claude", CW_API_BUDGET_CENTS="135").rc == OK
    assert "--max-budget-usd" not in env.args()


@pytest.mark.parametrize("flags", [(), ("-X", "-e", "low", "-T", "false")])
def test_retries_carry_remaining_api_budget(env: Env, flags: tuple[str, ...]) -> None:
    setup(env)
    _ = cw(env, "coder", *flags, CW_API_BUDGET_CENTS="100", FAKE_TURNS="0" if flags else "1")
    args = env.args()
    assert "--resume" in args
    assert args[args.index("--max-budget-usd") + 1] == "0.99"


@pytest.mark.parametrize("omit_cost", ["", "yes"])
def test_spent_worker_budget_cannot_restart_or_disable_the_provider(env: Env, omit_cost: str) -> None:
    setup(env)
    result = cw(
        env,
        "coder",
        CW_API_BUDGET_CENTS="100" if omit_cost else "1",
        FAKE_TURNS="1",
        FAKE_ERROR="true",
        FAKE_OMIT_COST=omit_cost,
    )
    assert result.rc != OK
    assert [call.strip() for call in env.calls()] == ["api"]
    assert "--resume" not in env.args()
    assert "no confirmed API budget remaining for auto-continuation" in result.err
    assert not spent(env)


def test_spent_worker_budget_prevents_acceptance_escalation(env: Env) -> None:
    setup(env)
    result = cw(env, "coder", "-X", "-e", "low", "-T", "false", CW_API_BUDGET_CENTS="1")
    assert [call.strip() for call in env.calls()] == ["api"]
    assert "no confirmed API budget remaining for escalation" in result.err
    assert "accept=FAIL" in result.err
    assert not spent(env)


def cw(env: Env, *args: str, **extra: str) -> Result:
    return env.run("cw", *args, stdin="x", env=extra)


def started(env: Env, name: str) -> bool:
    return (env.fake / name).exists()


def key(env: Env) -> str:
    return env.read("key")


def spent(env: Env) -> bool:
    return (env.logs / "dirs" / ".api-spent").exists()


def hopped(r: Result) -> bool:
    return "trying next provider" in r.err


def provider_line(r: Result) -> bool:
    return "cw: provider=" in r.err


def meta_provider(env: Env) -> str:
    meta = max(env.logs.glob("*.meta"), key=lambda p: p.stat().st_mtime)
    return str(json.loads(meta.read_text(encoding="utf-8"))["provider"])


def err_lines(r: Result) -> list[str]:
    return r.err.splitlines()


def test_codex_at_99_percent_still_runs_with_codex_off(env: Env) -> None:
    setup(env, "codex:api:claude")
    r = cw(env, "coder", FAKE_USED="99")
    assert r.rc == OK
    assert ASTRA in env.read("cxargs")
    assert not started(env, "args")
    assert "cw: provider=codex" in err_lines(r)


def test_codex_at_100_percent_skips_to_api_with_the_key(env: Env) -> None:
    setup(env, "codex:api:claude")
    r = cw(env, "coder", FAKE_USED="100")
    assert r.rc == OK
    assert not started(env, "cxargs")
    assert key(env) == "set"
    assert "cw: provider=api (skipped codex: Codex limit at 100% used)" in err_lines(r)


def test_no_api_key_uses_claude_and_scrubs_inherited_key_and_auth(env: Env) -> None:
    setup(env)
    r = cw(env, "coder", CW_API_KEY="", ANTHROPIC_API_KEY="caller-key", ANTHROPIC_AUTH_TOKEN="caller-token")  # noqa: S106 - fake token
    assert r.rc == OK
    assert started(env, "args")
    assert key(env) == ""
    assert env.read("auth") == ""
    assert "provider=claude" in r.err


def test_api_key_present_provider_meta_and_no_secret_in_logs_stderr_or_args(env: Env) -> None:
    setup(env)
    r = cw(env, "coder", ANTHROPIC_AUTH_TOKEN="caller-token")  # noqa: S106 - fake token
    assert r.rc == OK
    assert key(env) == "set"
    assert env.read("auth") == ""
    assert meta_provider(env) == "api"
    assert SECRET not in r.err
    assert SECRET not in env.read("args")
    files = [p for p in env.logs.rglob("*") if p.is_file()]
    assert files
    assert all(SECRET.encode() not in p.read_bytes() for p in files)


def test_api_turn_limit_is_not_credit_spent_or_a_provider_switch(env: Env) -> None:
    setup(env)
    r = cw(env, "coder", FAKE_SUBTYPE="error_max_turns", FAKE_ERROR="true")
    assert r.rc == FAIL
    assert "rc=1 error_max_turns" in r.err
    assert [f.read_text(encoding="utf-8").strip() for f in env.logs.glob("*.done")] == ["1"]
    assert not spent(env)
    assert env.calls() == ["api "]
    assert not hopped(r)


def test_api_success_mentioning_billing_is_not_dry(env: Env) -> None:
    setup(env)
    r = cw(env, "coder", FAKE_STDERR="billing", FAKE_RESULT="DONE billing report")
    assert r.rc == OK
    assert "rc=0 success" in r.err
    assert not spent(env)
    assert env.calls() == ["api "]


def test_claude_success_mentioning_rate_limit_stays_successful(env: Env) -> None:
    setup(env)
    r = cw(
        env,
        "coder",
        CW_PRIORITY="claude:api",
        FAKE_RESULT="DONE checked rate limit",
        FAKE_STDERR="usage limit",
    )
    assert r.rc == OK
    assert "rc=0 success" in r.err
    assert key(env) == ""
    assert not hopped(r)


def test_fallback_401_failure_does_not_hop(env: Env) -> None:
    setup(env)
    raw = (
        '{"type":"result","subtype":"success","is_error":true,"api_error_status":401,'
        '"result":"Invalid authentication credentials; rate limit docs","session_id":"sid-1"}'
    )
    r = cw(env, "coder", FAKE_RAW=raw)
    assert r.rc != OK
    assert env.calls() == ["api "]
    assert any(ln.startswith("cw: api failed (auth); not falling back. Sign in again") for ln in err_lines(r))
    assert not hopped(r)


def test_fallback_real_usage_limit_hops_to_next_provider(env: Env) -> None:
    setup(env)
    r = cw(env, "coder", FAKE_DRY="api")
    calls = env.calls()
    assert len(calls) == 2  # noqa: PLR2004
    assert calls[0] == "api "
    assert not calls[1].startswith("api ")
    assert "api stopped (usage_limit); trying next provider" in r.err
    assert "not falling back" not in r.err


def test_fallback_unusable_model_stops_with_the_name_and_no_hop(env: Env) -> None:
    setup(env)
    r = cw(env, "coder", FAKE_DRY="api-model")
    assert r.rc != OK
    assert env.calls() == ["api "]
    assert re.search(r"cw: api cannot use model .*; check the CW_\*_MODEL settings; not falling back", r.err)
    assert not hopped(r)
    assert not spent(env)


def test_empty_priority_dash_p_claude_works_without_provider_line(env: Env) -> None:
    setup(env, "")
    r = cw(env, "coder", "-P", "claude")
    assert r.rc == OK
    assert "opus" in env.args()
    assert not provider_line(r)


def test_dash_m_sonnet_selects_level_2_on_codex(env: Env) -> None:
    setup(env, "codex:claude")
    r = cw(env, "coder", "-M", "sonnet")
    assert r.rc == OK
    assert SOL in env.read("cxargs")
    assert not started(env, "args")


def test_dash_p_claude_forces_claude_without_changing_level(env: Env) -> None:
    setup(env, "codex:claude")
    r = cw(env, "coder", "-P", "claude", "-M", "sonnet")
    assert r.rc == OK
    assert "sonnet" in env.args()
    assert not started(env, "cxargs")
    assert key(env) == ""


def test_plan_change_refreshes_catalog_and_no_sol_skips_codex(env: Env) -> None:
    setup(env, "codex:claude")
    assert cw(env, "coder").rc == OK
    assert ASTRA in env.read("cxargs")
    (env.fake / "cxargs").unlink()
    (env.fake / "args").unlink(missing_ok=True)
    env.age(env.logs / "dirs" / ".codex-limits", codex.LIMITS_TTL + 1)
    r = cw(env, "coder", FAKE_PLAN="free", FAKE_CATALOG="luna")
    assert r.rc == OK
    assert not started(env, "cxargs")
    assert "opus" in env.args()
    assert "skipped codex: no Codex sol model on this plan" in r.err


def test_a_coder_model_set_by_the_user_keeps_level_2_on_codex(env: Env) -> None:
    setup(env, "codex:claude")
    assert cw(env, "coder").rc == OK
    assert ASTRA in env.read("cxargs")
    assert cw(env, "coder", CW_CODER_MODEL="sonnet").rc == OK
    assert SOL in env.read("cxargs")


def test_same_plan_still_runs_luna_scouts_on_codex(env: Env) -> None:
    setup(env, "codex:claude")
    r = cw(env, "scout", FAKE_PLAN="free", FAKE_CATALOG="luna")
    assert r.rc == OK
    assert "gpt-6-luna" in env.read("cxargs")
    assert not started(env, "args")


def test_codex_model_rejected_at_run_time_reruns_on_next_provider(env: Env) -> None:
    setup(env, "codex:claude")
    r = cw(env, "coder", FAKE_CX="nomodel")
    assert r.rc == OK
    assert "opus" in env.args()
    assert "codex stopped (model_unavailable), no file changes; trying next provider" in r.err


def test_dry_api_marks_spent_and_resumes_same_session_on_claude(env: Env) -> None:
    setup(env)
    r = cw(env, "coder", "-M", "opus", FAKE_DRY="api")
    assert r.rc == OK
    assert spent(env)
    assert env.calls() == ["api ", " sid-1"]
    args = env.args()
    assert "--resume" in args
    assert "sid-1" in args
    assert "opus" in args
    assert "Continue exactly where you stopped" in env.prompt()


def test_later_run_skips_recently_spent_api(env: Env) -> None:
    setup(env)
    _ = cw(env, "coder", FAKE_DRY="api")
    r = cw(env, "coder")
    assert r.rc == OK
    assert key(env) == ""
    assert "provider=claude (skipped api: API credit spent)" in r.err


def test_api_retries_after_the_spent_interval(env: Env) -> None:
    setup(env)
    _ = cw(env, "coder", FAKE_DRY="api")
    assert cw(env, "coder").rc == OK
    assert key(env) == ""
    env.age(env.logs / "dirs" / ".api-spent", api.RETRY_SECONDS + 1)
    r = cw(env, "coder")
    assert r.rc == OK
    assert key(env) == "set"
    assert "provider=api" in r.err


def test_api_to_claude_resumes_even_after_file_changes(env: Env) -> None:
    setup(env)
    r = cw(env, "coder", FAKE_DRY="api", FAKE_DRY_EDIT="1")
    assert r.rc == OK
    args = env.args()
    assert "--resume" in args
    assert "sid-1" in args
    assert key(env) == ""
    assert "progress" in (env.repo / "a.txt").read_text(encoding="utf-8").splitlines()


def test_api_billing_stderr_without_a_result_resumes_the_init_session(env: Env) -> None:
    setup(env)
    r = cw(env, "coder", FAKE_DRY="api-stderr")
    assert r.rc == OK
    assert key(env) == ""
    args = env.args()
    assert "--resume" in args
    assert "sid-1" in args
    assert spent(env)


def test_dry_claude_resumes_the_same_session_on_api(env: Env) -> None:
    setup(env, "claude:api")
    r = cw(env, "coder", FAKE_DRY="claude")
    assert r.rc == OK
    assert env.calls() == [" ", "api sid-1"]
    assert "--resume" in env.args()
    assert key(env) == "set"


def test_no_claude_provider_left_stops_with_subtype_not_a_codex_resume(env: Env) -> None:
    setup(env, "api:codex")
    r = cw(env, "coder", FAKE_DRY="api")
    assert r.rc != OK
    assert not started(env, "cxargs")
    assert re.search(r"^\[cw coder .*usage_limit", r.err, re.MULTILINE)


def test_repeated_dry_providers_do_not_hide_the_next_provider(env: Env) -> None:
    setup(env, "api:claude:api")
    r = cw(env, "coder", FAKE_DRY="api")
    assert r.rc == OK
    assert key(env) == ""
    assert "--resume" in env.args()


def test_codex_dry_without_edits_starts_fresh_on_api(env: Env) -> None:
    setup(env, "codex:api:claude")
    r = cw(env, "coder", FAKE_CX="limit")
    assert r.rc == OK
    assert key(env) == "set"
    assert "--resume" not in env.args()
    assert "provider=api" in r.err


def test_codex_dry_with_edits_still_stops_for_the_lead(env: Env) -> None:
    setup(env, "codex:api:claude")
    r = cw(env, "coder", FAKE_CX="edit")
    assert r.rc != OK
    assert not started(env, "args")
    assert "usage_limit" in r.err
    assert f"cw: codex stopped (usage_limit) with file changes; not rerunning. {HANDOFF}" in r.err


def test_unknown_provider_exits_2_before_any_model_call(env: Env) -> None:
    setup(env, "codex:nope:claude")
    r = cw(env, "coder")
    assert r.rc == USAGE
    assert not started(env, "args")
    assert not started(env, "cxargs")
    assert "unknown provider: nope" in r.err


def test_forced_unavailable_codex_exits_2_with_reason(env: Env) -> None:
    setup(env, "codex:claude")
    r = cw(env, "coder", "-P", "codex", FAKE_USED="100")
    assert r.rc == USAGE
    assert not started(env, "args")
    assert not started(env, "cxargs")
    assert "Codex limit at 100% used" in r.err


def test_unset_priority_inherited_api_key_still_records_provider_claude(env: Env) -> None:
    setup(env, "")
    for name in ("CW_PRIORITY", "CW_API_KEY", "CW_CODEX"):
        _ = env.vars.pop(name, None)
    r = cw(env, "coder", ANTHROPIC_API_KEY="inherited")
    assert r.rc == OK
    assert key(env) == "set"
    assert meta_provider(env) == "claude"
    assert not provider_line(r)


def test_unset_priority_dash_p_claude_works(env: Env) -> None:
    setup(env, "")
    for name in ("CW_PRIORITY", "CW_API_KEY", "CW_CODEX"):
        _ = env.vars.pop(name, None)
    r = cw(env, "coder", "-P", "claude", "-M", "sonnet")
    assert r.rc == OK
    assert "sonnet" in env.args()
    assert key(env) == ""
    assert started(env, "args")


class _Credit(http.server.BaseHTTPRequestHandler):
    status = 200
    hits = 0

    def do_POST(self) -> None:
        type(self).hits += 1
        payload = json.loads(self.rfile.read(int(self.headers["content-length"])))
        assert self.path == "/v1/messages"
        assert payload["max_tokens"] == 1
        assert payload["messages"] == [{"role": "user", "content": "."}]
        body = b'{"error":{"message":"Your credit balance is too low"}}' if self.status == NO_CREDIT else b"{}"
        self.send_response(self.status)
        self.end_headers()
        _ = self.wfile.write(body)


@pytest.mark.parametrize("status", [NO_CREDIT, 200])
def test_expired_spent_mark_asks_a_probe_not_a_task(env: Env, status: int) -> None:
    handler = type("H", (_Credit,), {"status": status, "hits": 0})
    srv = http.server.HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        setup(env)
        env.vars["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{srv.server_address[1]}"
        mark = env.logs / "dirs" / ".api-spent"
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
        env.age(mark, api.RETRY_SECONDS + 1)
        r = cw(env, "coder")
    finally:
        srv.shutdown()
        srv.server_close()
    assert r.rc == OK
    assert handler.hits == 1
    assert not hopped(r)
    if status == NO_CREDIT:
        assert key(env) == ""
        assert "skipped api: API credit spent" in r.err
        assert time.time() - mark.stat().st_mtime < api.RETRY_SECONDS
    else:
        assert key(env) == "set"
        assert not spent(env)


@pytest.mark.parametrize(
    "mode", [{}, {"FAKE_DRY": "api"}, {"FAKE_TURNS": "1"}, {"FAKE_STOP": "142"}, {"FAKE_OMIT_COST": "1"}]
)
def test_failed_settlement_closes_worker_without_retry(env: Env, mode: dict[str, str]) -> None:
    setup(env)
    path = config.user_config_path(env.root / "home")
    ledger = budget.Ledger(path.parent, 100, "UTC")
    ledger.settle(ledger.reserve(1), 0)
    data = {"daily_budget": {"cents": 100, "timezone": "UTC"}, "api_budget_cents": 50}
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    with closing(sqlite3.connect(path.parent / "budget.sqlite3")) as db:
        _ = db.execute("""CREATE TRIGGER broken_settlement BEFORE UPDATE ON reservations
                          BEGIN SELECT RAISE(ABORT, 'private-storage-detail'); END""")
        result = env.run("cw", "coder", "-T", "echo ran > checked", stdin="test", env=mode)
        assert result.rc == int(mode.get("FAKE_STOP", "1"))
        assert "budget settlement failed" in result.err
        assert "private-storage-detail" not in result.err + result.out
        assert f"rc={result.rc}" in result.err
        assert [int(f.read_text()) for f in env.logs.glob("*.done")] == [result.rc]
        assert not list((env.logs / "live").glob("*"))
        assert not (env.repo / "checked").exists()
        assert len(env.calls()) == 1
        assert db.execute("SELECT cents FROM reservations WHERE settled = 0").fetchall() == [(50,)]


def test_settlement_attempted_once(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup(env)
    path = config.user_config_path(env.root / "home")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"daily_budget": {"cents": 100, "timezone": "UTC"}, "api_budget_cents": 50}
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.chdir(env.repo)
    attempts: list[int | None] = []

    def fail(_ledger: budget.Ledger, _token: str, actual_cents: int | None) -> None:
        attempts.append(actual_cents)
        raise budget.BudgetError(SECRET)

    monkeypatch.setattr(budget.Ledger, "settle", fail)
    with patch.dict(os.environ, env.vars, clear=True), io.TextIOWrapper(io.BytesIO(b"test")) as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)
        assert worker.main(["coder"]) == FAIL
    assert attempts == [1]
    assert env.calls() == ["api "]
    output = capsys.readouterr()
    assert "budget settlement failed" in output.err
    assert SECRET not in output.err + output.out
    assert budget.Ledger(path.parent, 100, "UTC").remaining() == data["api_budget_cents"]
