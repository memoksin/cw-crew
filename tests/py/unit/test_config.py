from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cwcrew.config import PROVIDERS, Config, ConfigError, current, load, log_dir
from cwcrew.docs import env_names

ENV_TURNS = 30
JSON_TURNS = 5
ROOT = Path(__file__).resolve().parents[3]


def test_defaults_equal_bash() -> None:
    c = load({}, None, None)
    assert c == Config()
    assert c.priority == ("claude",)
    assert (c.max_turns, c.auto_continue) == (80, 1)
    assert (c.scout_model, c.coder_model, c.reviewer_model) == ("haiku", "sonnet", "sonnet")
    assert (c.timeout, c.codex_max) == (None, None)
    assert (c.agy_min, c.review_max) == (2, 60000)
    assert c.agy_model == "gemini-4-hydrogen"
    assert c.rules is True
    assert (c.codex, c.escalate) == (False, False)
    assert c.sandbox_exclude == ("swift build", "swift build *", "swift test", "swift test *")
    assert c.accept_fail_re.startswith(r"^\s*(FAIL")
    assert c.apply_risky.startswith("auth|secret|")


def test_env_beats_project_beats_user() -> None:
    user = json.dumps({"max_turns": 10, "coder_model": "u", "scout_model": "u"})
    project = json.dumps({"max_turns": 20, "coder_model": "p"})
    c = load({"CW_MAX_TURNS": str(ENV_TURNS)}, user, project)
    assert c.max_turns == ENV_TURNS
    assert c.coder_model == "p"
    assert c.scout_model == "u"
    assert c.reviewer_model == "sonnet"


def test_empty_env_counts_as_unset() -> None:
    assert load({"CW_MAX_TURNS": ""}, None, json.dumps({"max_turns": JSON_TURNS})).max_turns == JSON_TURNS


def test_empty_env_kept_where_bash_uses_dash() -> None:
    c = load({"CW_ACCEPT_FAIL_RE": "", "CW_SANDBOX_EXCLUDE": ""}, None, None)
    assert c.accept_fail_re == ""
    assert c.sandbox_exclude == ()


def test_path_separator_lists_in_env_and_lists_in_json() -> None:
    sep = os.pathsep
    assert load({"CW_DENY": f"/a{sep}/b"}, None, None).deny == ("/a", "/b")
    assert load({}, None, json.dumps({"deny": ["/a", "/b"]})).deny == ("/a", "/b")
    assert load({"CW_DENY": f"/a{sep}{sep}/b{sep}"}, None, None).deny == ("/a", "/b")


def test_list_items_keep_a_drive_colon_where_paths_hold_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "pathsep", ";")
    assert load({"CW_DENY": r"C:\a;D:\b"}, None, None).deny == (r"C:\a", r"D:\b")


def test_bools() -> None:
    assert load({"CW_CODEX": "1"}, None, None).codex is True
    assert load({"CW_RULES": "0"}, None, None).rules is False
    assert load({}, None, json.dumps({"codex": True})).codex is True


@pytest.mark.parametrize("val", ["yes", "2", "true"])
def test_env_bool_must_be_zero_or_one(val: str) -> None:
    with pytest.raises(ConfigError, match=r"env.*CW_CODEX"):
        _ = load({"CW_CODEX": val}, None, None)


def test_priority_modes() -> None:
    assert load({"CW_PRIORITY": "agy:codex:api:claude"}, None, None).priority == ("agy", "codex", "api", "claude")
    assert load({"CW_CODEX": "1"}, None, None).priority == ("codex", "claude")
    assert load({"CW_CODEX": "1", "CW_PRIORITY": "api"}, None, None).priority == ("api",)
    assert load({}, None, json.dumps({"priority": ["api", "claude"]})).priority == ("api", "claude")
    assert load({}, None, json.dumps({"codex": True})).priority == ("codex", "claude")
    assert load({"CW_CODEX": "0"}, None, json.dumps({"codex": True})).priority == ("claude",)


def test_role_routes_merge_by_role_until_higher_priority_overrides() -> None:
    user = '{"priority":["claude"],"routing":{"scout":["api"],"coder":["codex"]}}'
    project = '{"routing":{"coder":["claude","api"]}}'
    cfg = load({"CW_ROUTING": '{"reviewer":["codex"]}'}, user, project)
    assert dict(cfg.routing) == {"scout": ("api",), "coder": ("claude", "api"), "reviewer": ("codex",)}
    assert cfg.for_role("coder").priority == ("claude", "api")
    assert load({"CW_PRIORITY": "claude"}, user, project).routing == ()
    session = '{"priority":["api"],"routing":{"coder":["codex"]}}'
    cfg = load({"CW_PRIORITY": "claude"}, user, project, session)
    assert cfg.for_role("scout").priority == ("api",)
    assert cfg.for_role("coder").priority == ("codex",)


@pytest.mark.parametrize("bad", ['{"unknown":["claude"]}', '{"scout":[]}', '{"coder":["bad"]}', "[]", "invalid"])
def test_invalid_role_orders_are_rejected(bad: str) -> None:
    with pytest.raises(ConfigError, match="CW_ROUTING"):
        _ = load({"CW_ROUTING": bad}, None, None)


def test_api_budget_is_user_controlled() -> None:
    cap, override = 125, 50
    user = json.dumps({"api_budget_cents": cap})
    assert load({}, user, None).api_budget_cents == cap
    assert load({"CW_API_BUDGET_CENTS": str(override)}, user, None).api_budget_cents == override
    with pytest.raises(ConfigError, match="api_budget_cents"):
        _ = load({}, user, user)
    with pytest.raises(ConfigError, match="api_budget_cents"):
        _ = load({}, user, None, user)
    with pytest.raises(ConfigError, match="CW_API_BUDGET_CENTS"):
        _ = load({"CW_API_BUDGET_CENTS": "0"}, None, None)


@pytest.mark.parametrize("val", ["gpt", "claude:", "claude::api", ":claude"])
def test_bad_priority(val: str) -> None:
    with pytest.raises(ConfigError, match="CW_PRIORITY"):
        _ = load({"CW_PRIORITY": val}, None, None)


def test_bad_priority_in_json() -> None:
    with pytest.raises(ConfigError, match=r"project cw.json.*priority"):
        _ = load({}, None, json.dumps({"priority": ["nope"]}))
    with pytest.raises(ConfigError, match=r"user cw.json.*priority"):
        _ = load({}, json.dumps({"priority": []}), None)


def test_errors_name_source_and_key() -> None:
    with pytest.raises(ConfigError, match=r"project cw.json.*max_turns"):
        _ = load({}, None, json.dumps({"max_turns": "x"}))
    with pytest.raises(ConfigError, match=r"user cw.json.*bogus"):
        _ = load({}, json.dumps({"bogus": 1}), None)
    with pytest.raises(ConfigError, match=r"env.*CW_MAX_TURNS"):
        _ = load({"CW_MAX_TURNS": "x"}, None, None)


@pytest.mark.parametrize(
    "bad",
    [
        {"max_turns": True},
        {"max_turns": -1},
        {"max_turns": 1.5},
        {"codex": 1},
        {"coder_model": 3},
        {"deny": "a"},
        {"deny": [1]},
    ],
)
def test_wrong_json_types(bad: dict[str, object]) -> None:
    with pytest.raises(ConfigError, match=r"cw\.json"):
        _ = load({}, None, json.dumps(bad))


@pytest.mark.parametrize("env", [{"CW_AGY_MIN": "-1"}, {"CW_CODEX_MAX": "101"}, {"CW_TIMEOUT": "0"}])
def test_out_of_range(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError, match="CW_"):
        _ = load(env, None, None)


@pytest.mark.parametrize("text", ["{", "[]", "3", "null"])
def test_bad_json_document(text: str) -> None:
    with pytest.raises(ConfigError, match=r"project cw\.json"):
        _ = load({}, None, text)


def test_empty_json_text_is_an_empty_object() -> None:
    assert load({}, "{}", "{}") == Config()


def test_secret_not_in_repr() -> None:
    c = load({"CW_API_KEY": "sk-secret-123"}, None, None)
    assert c.api_key == "sk-secret-123"
    assert "sk-secret-123" not in repr(c)
    assert "sk-secret-123" not in str(c)
    c2 = load({}, None, json.dumps({"api_key": "sk-json-9"}))
    assert "sk-json-9" not in repr(c2)


def test_secret_not_in_error() -> None:
    with pytest.raises(ConfigError) as ei:
        _ = load({"CW_API_KEY": "sk-secret-123", "CW_MAX_TURNS": "x"}, None, None)
    assert "sk-secret-123" not in str(ei.value)


def test_frozen() -> None:
    c = Config()
    with pytest.raises(AttributeError):
        c.max_turns = 1  # type: ignore[misc]


def test_env_names_listing() -> None:
    names = env_names()
    assert "CW_MAX_TURNS" in names
    assert "CW_API_KEY" in names
    assert not {"CW_CONT", "CW_ESCALATED", "CW_NAME", "CW_SKIP", "CW_REDACT"} & names
    assert all(re.fullmatch(r"CW_[A-Z0-9_]+", n) for n in names)


def test_readme_table_lists_exactly_the_config_names() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    section = text.split("## Settings (env)", 1)[1]
    rows = [ln for ln in section.splitlines() if ln.startswith("| ")]
    first_cells = [ln.split("|")[1] for ln in rows[1:]]
    found = {m for cell in first_cells for m in re.findall(r"CW_[A-Z0-9_]+", cell)}
    assert found == set(env_names())


@given(st.integers(min_value=0, max_value=10**9))
def test_int_round_trip_env_and_json(n: int) -> None:
    assert load({"CW_MAX_TURNS": str(n)}, None, None).max_turns == n
    assert load({}, None, json.dumps({"max_turns": n})).max_turns == n


@given(st.lists(st.sampled_from(PROVIDERS), min_size=1, max_size=6))
def test_priority_round_trip(provs: list[str]) -> None:
    assert load({"CW_PRIORITY": ":".join(provs)}, None, None).priority == tuple(provs)
    assert load({}, None, json.dumps({"priority": provs})).priority == tuple(provs)


@given(
    st.dictionaries(
        st.sampled_from(["CW_MAX_TURNS", "CW_CODEX", "CW_PRIORITY", "CW_DENY", "CW_TIMEOUT", "CW_CODEX_MAX"]),
        st.text(max_size=12),
    ),
    st.one_of(st.none(), st.text(max_size=30)),
)
def test_load_is_total(env: dict[str, str], doc: str | None) -> None:
    try:
        c = load(env, doc, None)
    except ConfigError:
        return
    assert isinstance(c, Config)
    assert c.priority


@given(st.integers(0, 3), st.integers(0, 3), st.integers(0, 3))
def test_first_source_wins(e: int, p: int, u: int) -> None:
    env = {"CW_MAX_TURNS": str(e)} if e else {}
    proj = json.dumps({"max_turns": p}) if p else None
    user = json.dumps({"max_turns": u}) if u else None
    assert load(env, user, proj).max_turns == (e or p or u or 80)


def test_current_reads_both_cw_json_files_env_first(tmp_path: Path) -> None:
    home, repo = tmp_path / "home", tmp_path / "repo"
    (home / ".claude").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)
    (repo / "sub").mkdir()
    (repo / ".claude").mkdir()
    _ = (home / ".claude" / "cw.json").write_text('{"max_turns": 7, "review_max": 9}', encoding="utf-8")
    _ = (repo / ".claude" / "cw.json").write_text('{"max_turns": 8}', encoding="utf-8")
    c = current({"CW_REVIEW_MAX": "10"}, cwd=repo / "sub", home=home)
    assert (c.max_turns, c.review_max) == (8, 10)
    assert current({}, cwd=tmp_path, home=tmp_path / "none").max_turns == load({}, None, None).max_turns


def test_log_dir_defaults_under_home(tmp_path: Path) -> None:
    assert log_dir(load({}, None, None), home=tmp_path) == tmp_path / ".claude" / "cw-runs"
    assert log_dir(load({"CW_LOG_DIR": "/x"}, None, None)) == Path("/x")


def test_priority_set_marks_an_explicit_order() -> None:
    assert not load({}, None, None).priority_set
    assert not load({"CW_CODEX": "1"}, None, None).priority_set
    assert not load({"CW_PRIORITY": ""}, None, None).priority_set
    assert load({"CW_PRIORITY": "claude"}, None, None).priority_set
    assert load({}, None, json.dumps({"priority": ["claude"]})).priority_set
    assert load({}, json.dumps({"priority": ["api"]}), None).priority_set


def test_priority_set_is_not_a_setting() -> None:
    with pytest.raises(ConfigError, match="unknown key"):
        _ = load({}, None, json.dumps({"priority_set": True}))


@pytest.mark.parametrize(
    "key",
    ["accept", "local_cmd", "apply_risky", "accept_fail_re", "fleet", "log_dir", "agy_home", "wt_root", "log_keep"],
)
def test_project_cannot_set_host_controls(key: str) -> None:
    value = 7 if key == "log_keep" else "example"
    with pytest.raises(ConfigError, match=key):
        _ = load({}, None, json.dumps({key: value}))


@pytest.mark.parametrize("key", ["deny", "codex_only_deny"])
@pytest.mark.parametrize("session", [[], ["/session"]])
def test_deny_lists_are_additive_across_layers(key: str, session: list[str]) -> None:
    cfg = load(
        {f"CW_{key.upper()}": "/env"},
        json.dumps({key: ["/user"]}),
        json.dumps({key: ["/repo"]}),
        json.dumps({key: session}),
    )
    assert set(getattr(cfg, key)) == {"/user", "/env", "/repo", *session}


def test_removed_deny_names_still_deny() -> None:
    cfg = load(
        {
            "CW_DENY": "/a",
            "CW_DENY_GLOBS": "**/*.sec",
            "CW_CODEX_DENY": "/b",
            "CW_CODEX_DENY_GLOBS": os.pathsep.join(["**/*.x", "secret.json"]),
        },
        None,
        None,
    )
    assert set(cfg.deny) == {"/a", "**/*.sec"}
    assert set(cfg.codex_only_deny) == {"/b", "**/*.x", "**/secret.json"}


def test_old_cw_json_keys_keep_working() -> None:
    doc = '{"deny_globs": ["secret.json"], "codex_deny": ["/b"], "codex_deny_globs": ["/abs/x"], "jev": true}'
    cfg = load({}, doc, None)
    assert cfg.deny == ("**/secret.json",)
    assert set(cfg.codex_only_deny) == {"/b", "/abs/x"}
