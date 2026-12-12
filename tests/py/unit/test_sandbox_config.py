"""The `sandbox` setting: one box for every provider, with per-provider overrides.

Case table (input -> box), class:
- nothing set -> every provider on, network off, swift exclude defaults; agy network on (its model traffic
  shares the box)                                                                              normal
- {"network": true} -> claude, api, codex network on                                           normal
- {"network": true, "codex": {"network": false}} -> codex off, claude on                       normal
- lists add: {"write": ["/a"], "codex": {"write": ["/b"]}} -> codex ("/a","/b"), claude ("/a",)  normal
- {"enabled": false, "agy": {"enabled": true}} -> claude off, agy on                            edge
- {"agy": {"network": false}} -> agy network off (routing skips it, not this module)            edge
- legacy flat keys still add: sandbox_write, sandbox_exclude, codex_only_deny                    edge
- {"exclude": []} replaces the swift defaults; empty CW_SANDBOX_EXCLUDE does too                 edge
- env CW_SANDBOX (JSON) beats cw.json sandbox                                                   normal
- unknown key, unknown provider, wrong type, nested provider, bad env JSON -> ConfigError        error
"""

from __future__ import annotations

import json
import os

import pytest

from cwcrew.config import PROVIDERS, Box, Config, ConfigError, box, load

SWIFT = ("swift build", "swift build *", "swift test", "swift test *")


def cfg_with(sandbox: object, **extra: object) -> Config:
    return load({}, json.dumps({"sandbox": sandbox, **extra}), None)


def test_default_box_is_the_same_for_every_provider_but_agy_network() -> None:
    cfg = load({}, None, None)
    for p in ("claude", "api", "codex"):
        assert box(cfg, p) == Box(enabled=True, network=False, write=(), exclude=SWIFT, deny=())
    assert box(cfg, "agy") == Box(enabled=True, network=True, write=(), exclude=SWIFT, deny=())


def test_global_network_reaches_claude_api_and_codex() -> None:
    cfg = cfg_with({"network": True})
    assert all(box(cfg, p).network for p in ("claude", "api", "codex", "agy"))


def test_provider_value_overrides_the_global_one() -> None:
    cfg = cfg_with({"network": True, "codex": {"network": False}})
    assert box(cfg, "codex").network is False
    assert box(cfg, "claude").network is True


def test_provider_lists_add_to_the_global_lists() -> None:
    cfg = cfg_with({"write": ["/a"], "deny": ["/d"], "codex": {"write": ["/b"], "deny": ["/e"]}})
    assert box(cfg, "codex").write == ("/a", "/b")
    assert box(cfg, "codex").deny == ("/d", "/e")
    assert box(cfg, "claude").write == ("/a",)
    assert box(cfg, "claude").deny == ("/d",)


def test_sandbox_can_be_turned_off_globally_and_back_on_per_provider() -> None:
    cfg = cfg_with({"enabled": False, "agy": {"enabled": True}})
    assert box(cfg, "claude").enabled is False
    assert box(cfg, "codex").enabled is False
    assert box(cfg, "agy").enabled is True


def test_agy_network_can_be_set_off() -> None:
    assert box(cfg_with({"agy": {"network": False}}), "agy").network is False


def test_legacy_flat_keys_still_add() -> None:
    cfg = load(
        {"CW_SANDBOX_WRITE": "/env"},
        json.dumps({"sandbox_exclude": ["make *"], "codex_only_deny": ["/c"], "sandbox": {"write": ["/j"]}}),
        None,
    )
    assert box(cfg, "claude").write == ("/env", "/j")
    assert box(cfg, "claude").exclude == ("make *",)
    assert box(cfg, "codex").deny == ("/c",)
    assert box(cfg, "claude").deny == ()


def test_exclude_in_sandbox_replaces_the_defaults() -> None:
    assert box(cfg_with({"exclude": []}), "claude").exclude == ()
    assert box(cfg_with({"exclude": ["make"], "claude": {"exclude": ["ninja"]}}), "claude").exclude == (
        "make",
        "ninja",
    )
    assert box(load({"CW_SANDBOX_EXCLUDE": ""}, None, None), "claude").exclude == ()


def test_env_json_beats_cw_json() -> None:
    cfg = load({"CW_SANDBOX": '{"network": true}'}, json.dumps({"sandbox": {"network": False}}), None)
    assert box(cfg, "claude").network is True


def test_every_provider_has_a_box() -> None:
    cfg = load({}, None, None)
    assert {p: box(cfg, p).enabled for p in PROVIDERS} == dict.fromkeys(PROVIDERS, True)


@pytest.mark.parametrize(
    ("sandbox", "needle"),
    [
        ({"netwrok": True}, "sandbox.netwrok"),
        ({"gemini": {"network": True}}, "sandbox.gemini"),
        ({"network": "yes"}, "sandbox.network"),
        ({"write": "/a"}, "sandbox.write"),
        ({"codex": {"claude": {}}}, "sandbox.codex.claude"),
        ({"codex": True}, "sandbox.codex"),
        ([], "sandbox"),
    ],
)
def test_bad_sandbox_settings_name_the_key(sandbox: object, needle: str) -> None:
    with pytest.raises(ConfigError, match=needle.replace(".", r"\.")):
        _ = cfg_with(sandbox)


def test_bad_env_json_is_an_error() -> None:
    with pytest.raises(ConfigError, match="CW_SANDBOX"):
        _ = load({"CW_SANDBOX": "{network"}, None, None)


def test_env_list_separator_is_unchanged_for_legacy_write() -> None:
    cfg = load({"CW_SANDBOX_WRITE": f"/a{os.pathsep}/b"}, None, None)
    assert box(cfg, "codex").write == ("/a", "/b")


def test_sandbox_merges_key_by_key_across_layers() -> None:
    # session > env > user: a higher layer wins per key, lists add, provider sub-objects merge the same way
    user = json.dumps({"sandbox": {"network": True, "write": ["/user"], "codex": {"network": False}}})
    env = {"CW_SANDBOX": json.dumps({"write": ["/env"], "codex": {"write": ["/cx"]}})}
    session = json.dumps({"sandbox": {"network": False}})
    cfg = load(env, user, None, session)
    assert box(cfg, "claude") == Box(enabled=True, network=False, write=("/user", "/env"), exclude=SWIFT, deny=())
    assert box(cfg, "codex").network is False
    assert box(cfg, "codex").write == ("/user", "/env", "/cx")


def test_project_cw_json_cannot_set_the_sandbox() -> None:
    # a cloned repo or a worker editing <repo>/.claude/cw.json must not weaken the next run's box
    with pytest.raises(ConfigError, match=r"project cw\.json.*sandbox"):
        _ = load({}, None, json.dumps({"sandbox": {"enabled": False}}))


@pytest.mark.parametrize("key", ["sandbox_write", "sandbox_exclude"])
def test_project_cw_json_cannot_widen_the_box_with_flat_keys(key: str) -> None:
    with pytest.raises(ConfigError, match=rf"project cw\.json.*{key}"):
        _ = load({}, None, json.dumps({key: ["/anywhere"]}))
