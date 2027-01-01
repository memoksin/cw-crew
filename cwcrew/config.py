from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

from cwcrew import budget, profiles
from cwcrew.routing import Role

if TYPE_CHECKING:
    from collections.abc import Mapping

ENV_PREFIX = "CW_"
PRIVATE_SETTINGS = "cw.json can contain secrets. Use cw config get [key] for masked settings."
SETTINGS_REFERENCE = re.compile(r"(?<![\w.-])cw\.json(?![\w.-])", re.IGNORECASE)
PROVIDERS = ("agy", "codex", "api", "claude")
RoleOrders = tuple[tuple[str, tuple[str, ...]], ...]
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
TEST_PATHS = ("tests/", "test/", "__tests__/", "spec/", "test_*", "*_test.*", "*.test.*", "*.spec.*")


def is_settings_file(path: Path) -> bool:
    return path.name.lower() == "cw.json" or (path.is_symlink() and path.resolve().name.lower() == "cw.json")


class ConfigError(ValueError):
    """A setting is unknown, of the wrong type or out of range; the message names source and key."""


def _err(where: str, msg: str) -> ConfigError:
    fix = (
        "Fix: export a valid value or unset it"
        if where.startswith(ENV_PREFIX)
        else "Fix: edit that cw.json key or remove it"
    )
    return ConfigError(f"{where}: {msg}. {fix}; see: cw help config")


@dataclass(frozen=True)
class _Spec:
    kind: str
    lo: int = 0
    hi: int | None = None
    keep_empty: bool = False
    choices: tuple[str, ...] = ()


def _int(default: int, lo: int = 0, hi: int | None = None) -> int:
    return field(default=default, metadata={"spec": _Spec("int", lo, hi)})


def _opt_int(lo: int = 0, hi: int | None = None) -> int | None:
    return field(default=None, metadata={"spec": _Spec("opt_int", lo, hi)})


def _bool(*, default: bool) -> bool:
    return field(default=default, metadata={"spec": _Spec("bool")})


def _str(default: str = "", *, keep_empty: bool = False, secret: bool = False) -> str:
    return field(default=default, repr=not secret, metadata={"spec": _Spec("str", keep_empty=keep_empty)})


def _choice(default: str, *choices: str) -> str:
    return field(default=default, metadata={"spec": _Spec("choice", choices=choices)})


def _list(default: tuple[str, ...] = (), *, keep_empty: bool = False) -> tuple[str, ...]:
    return field(default=default, metadata={"spec": _Spec("list", keep_empty=keep_empty)})


@dataclass(frozen=True)
class Layer:
    """One `sandbox` object (the global one or one provider's): None / () = not given."""

    enabled: bool | None = None
    network: bool | None = None
    write: tuple[str, ...] = ()
    exclude: tuple[str, ...] | None = None
    deny: tuple[str, ...] = ()


@dataclass(frozen=True)
class SandboxSetting:
    """The parsed `sandbox` setting: the global layer plus one layer per provider that has one."""

    base: Layer = field(default_factory=Layer)
    providers: tuple[tuple[str, Layer], ...] = ()


@dataclass(frozen=True)
class Box:
    """The OS-sandbox box one provider's worker runs in."""

    enabled: bool
    network: bool
    write: tuple[str, ...]
    exclude: tuple[str, ...]
    deny: tuple[str, ...]


@dataclass(frozen=True)
class Config:
    """Every setting the cw commands read. "" / None / () mean unset: the caller derives the bash default."""

    profiles: dict[str, profiles.Profile] = field(default_factory=dict[str, profiles.Profile])
    daily_budget: budget.Ledger | None = None
    project_paid: bool = False

    priority: tuple[str, ...] = field(default=("claude",), metadata={"spec": _Spec("priority")})
    routing: RoleOrders = field(default=(), metadata={"spec": _Spec("routing")})
    priority_set: bool = False  # derived by load(): the order came from CW_PRIORITY or a cw.json, not the default
    codex: bool = _bool(default=False)
    escalate: bool = _bool(default=False)
    rules: bool = _bool(default=True)
    shunt: bool = _bool(default=True)
    creatures: bool = _bool(default=True)
    test_review: bool = _bool(default=True)  # read from the environment only: see testreview.enabled

    scout_model: str = _str("haiku")
    coder_model: str = _str()  # unset: a run without -M starts at the strongest level; set: it stays at level 2
    reviewer_model: str = _str()
    scout_effort: str = _choice("low", *EFFORT_LEVELS)
    coder_effort: str = _choice("medium", *EFFORT_LEVELS)
    reviewer_effort: str = _choice("low", *EFFORT_LEVELS)
    codex_luna: str = _str()
    codex_sol: str = _str()
    codex_astra: str = _str()
    agy_model: str = _str("gemini-4-hydrogen")
    agy_home: str = _str()
    api_key: str = _str(secret=True)
    api_keychain: str = _str()
    api_budget_cents: int | None = _opt_int(1)
    accept: str = _str()
    mode: str = _choice("strict", "strict", "lean")
    log_dir: str = _str()
    fleet: str = _str()
    lead_session: str = ""  # derived by load(): owner of the default fleet
    wt_root: str = _str()

    max_turns: int = _int(80)
    timeout: int | None = _opt_int(1)
    auto_continue: int = _int(1)
    review_max: int = _int(60000)
    log_keep: int = _int(30)
    codex_max: int | None = _opt_int(0, 100)
    agy_min: int = _int(2, 0, 100)
    shunt_min_lines: int = _int(350, 1)
    local_timeout: int = _int(180, 1)
    local_max_load: int = _int(75, 1)
    local_skip: str = _str()
    local_cmd: str = _str()

    apply_risky: str = _str(r"auth|secret|token|passw|credential|permission|migrat|deny|security|\.env")
    accept_fail_re: str = _str(r"^\s*(FAIL\b(?!:? *0\b)|SCRIPT ERROR)", keep_empty=True)

    deny: tuple[str, ...] = _list()
    codex_only_deny: tuple[str, ...] = _list()
    kill_allow: tuple[str, ...] = _list()
    test_paths: tuple[str, ...] = _list(TEST_PATHS)
    sandbox: SandboxSetting = field(default_factory=SandboxSetting, metadata={"spec": _Spec("sandbox")})
    sandbox_write: tuple[str, ...] = _list()
    shunt_readers: tuple[str, ...] = _list(("cat", "head", "tail", "less", "more", "bat", "sed"), keep_empty=True)
    sandbox_exclude: tuple[str, ...] = _list(
        ("swift build", "swift build *", "swift test", "swift test *"), keep_empty=True
    )

    def command_env(self) -> dict[str, str]:
        omit = {"CW_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", profiles.KEY_VAR}
        omit.update(p.key_ref[4:] for p in self.profiles.values() if p.key_ref.startswith("env:"))
        return {k: v for k, v in os.environ.items() if k.upper() not in omit}

    def for_role(self, role: str) -> Config:
        order = dict(self.routing).get(role)
        return replace(self, priority=order, priority_set=True) if order else self

    def active_providers(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(p for role in Role for p in self.for_role(role).priority))


def field_kind(name: str) -> str:
    return _SPECS[name].kind


def field_names(cls: type[Config]) -> tuple[str, ...]:
    return tuple(f.name for f in fields(cls) if "spec" in f.metadata)


_SPECS: dict[str, _Spec] = {f.name: cast("_Spec", f.metadata["spec"]) for f in fields(Config) if "spec" in f.metadata}


def _parse_providers(items: list[str], where: str, names: tuple[str, ...] = ()) -> tuple[str, ...]:
    if not items:
        raise _err(where, "empty provider list")
    for p in items:
        if p not in PROVIDERS and p not in names:
            raise _err(where, f"unknown provider: {p} (one of {', '.join(PROVIDERS)})")
    return tuple(items)


def _check_range(n: int, spec: _Spec, where: str) -> int:
    if n < spec.lo or (spec.hi is not None and n > spec.hi):
        hi = f"..{spec.hi}" if spec.hi is not None else "+"
        raise _err(where, f"{n} out of range ({spec.lo}{hi})")
    return n


_BOX_KEYS: Final = ("enabled", "network", "write", "exclude", "deny")


def _parse_layer(val: object, where: str, path: str, *, providers: bool) -> tuple[Layer, tuple[tuple[str, Layer], ...]]:
    if not isinstance(val, dict):
        raise _err(where, f"{path}: expected an object")
    raw = cast("dict[str, object]", val)
    flags: dict[str, bool] = {}
    lists: dict[str, tuple[str, ...]] = {}
    subs: list[tuple[str, Layer]] = []
    for key, item in raw.items():
        here = f"{path}.{key}"
        if providers and key in PROVIDERS:
            subs.append((key, _parse_layer(item, where, here, providers=False)[0]))
        elif key in ("enabled", "network"):
            if not isinstance(item, bool):
                raise _err(where, f"{here}: expected true or false")
            flags[key] = item
        elif key in ("write", "exclude", "deny"):
            lists[key] = tuple(_str_list(item, f"{where}: {here}"))
        else:
            known = ", ".join((*_BOX_KEYS, *(PROVIDERS if providers else ())))
            raise _err(where, f"unknown key {here!r} (one of {known})")
    layer = Layer(
        enabled=flags.get("enabled"),
        network=flags.get("network"),
        write=lists.get("write", ()),
        exclude=lists.get("exclude"),
        deny=lists.get("deny", ()),
    )
    return layer, tuple(subs)


def _sandbox(val: object, where: str) -> SandboxSetting:
    base, subs = _parse_layer(val, where, "sandbox", providers=True)
    return SandboxSetting(base, subs)


def _role_orders(val: object, where: str, names: tuple[str, ...] = ()) -> RoleOrders:
    if not isinstance(val, dict):
        raise _err(where, "expected a role-to-provider object")
    orders: list[tuple[str, tuple[str, ...]]] = []
    for role, providers in cast("dict[str, object]", val).items():
        if role not in tuple(Role):
            raise _err(where, "expected scout, coder or reviewer")
        key = f"{where}.{role}"
        orders.append((role, _parse_providers(_str_list(providers, key), key, names)))
    return tuple(orders)


def _object_env(spec: _Spec, raw: str, where: str, names: tuple[str, ...] = ()) -> object:
    try:
        doc = cast("object", json.loads(raw))
    except json.JSONDecodeError as e:
        raise _err(where, f"not valid JSON ({e.msg} at column {e.colno})") from e
    return _from_json(spec, doc, where, names)


def _from_env(spec: _Spec, raw: str, where: str, names: tuple[str, ...] = ()) -> object:
    if spec.kind in ("sandbox", "routing"):
        return _object_env(spec, raw, where, names)
    if spec.kind == "priority":
        parts = raw.split(":")
        if "" in parts:
            raise _err(where, "empty provider name")
        return _parse_providers(parts, where, names)
    if spec.kind == "list":
        return tuple(p for p in raw.split(os.pathsep) if p)  # like PATH: ";" on Windows, where paths hold ":"
    if spec.kind == "bool":
        if raw not in ("0", "1"):
            raise _err(where, f"expected 0 or 1, got {raw!r}")
        return raw == "1"
    if spec.kind in ("int", "opt_int"):
        if not (raw.isascii() and raw.isdigit()):
            raise _err(where, f"expected a non-negative integer, got {raw!r}")
        return _check_range(int(raw), spec, where)
    if spec.kind == "choice" and raw not in spec.choices:
        raise _err(where, f"expected {' or '.join(spec.choices)}, got {raw!r}")
    return raw


def _from_json(spec: _Spec, val: object, where: str, names: tuple[str, ...] = ()) -> object:
    if spec.kind == "routing":
        return _role_orders(val, where, names)
    if spec.kind == "sandbox":
        return _sandbox(val, where.removesuffix(": sandbox"))
    if spec.kind in ("list", "priority"):
        items = _str_list(val, where)
        return _parse_providers(items, where, names) if spec.kind == "priority" else tuple(items)
    if spec.kind == "bool":
        if not isinstance(val, bool):
            raise _err(where, "expected true or false")
        return val
    if spec.kind in ("int", "opt_int"):
        if isinstance(val, bool) or not isinstance(val, int):
            raise _err(where, "expected an integer")
        return _check_range(val, spec, where)
    if not isinstance(val, str):
        raise _err(where, "expected a string")
    if spec.kind == "choice" and val not in spec.choices:
        raise _err(where, f"expected {' or '.join(spec.choices)}, got {val!r}")
    return val


def _str_list(val: object, where: str) -> list[str]:
    if not isinstance(val, list) or not all(isinstance(x, str) for x in cast("list[object]", val)):
        raise _err(where, "expected a list of strings")
    return cast("list[str]", val)


# Removed deny knobs still add to the list that replaced them: dropping them would silently widen access.
LEGACY_ENV: Final = {
    "CW_DENY_GLOBS": "deny",
    "CW_CODEX_DENY": "codex_only_deny",
    "CW_CODEX_DENY_GLOBS": "codex_only_deny",
}
LEGACY_KEYS: Final = {k.removeprefix("CW_").lower(): v for k, v in LEGACY_ENV.items()}
# Removed knobs with nothing to carry: a cw.json that still names one keeps working.
GONE_KEYS: Final = frozenset((
    "jev", "jev_model", "jev_url", "jev_keychain", "jev_sure", "entrypoint", "exit_grace", "api_retry",
    "codex_ttl", "agy_ttl", "codex_models_ttl", "wait_report", "rules_max", "accept_tmo", "apply_lines",
    "apply_files",
))  # fmt: skip


def _legacy(key: str, val: tuple[str, ...]) -> tuple[str, ...]:
    if not key.lower().endswith("_globs"):
        return val
    # a glob with no wildcard would read as a path now: keep it a glob, wider
    return tuple(e if e.startswith("/") or any(c in e for c in "*?[") else f"**/{e}" for e in val)


def _add(out: dict[str, object], name: str, val: object) -> None:
    out[name] = cast("tuple[str, ...]", out[name]) + cast("tuple[str, ...]", val) if name in out else val


PROJECT_FORBIDDEN: Final = (
    "sandbox", "sandbox_write", "sandbox_exclude",
    "accept", "local_cmd", "apply_risky", "accept_fail_re",
    "log_dir", "log_keep", "fleet", "agy_home", "wt_root",
)  # fmt: skip
ADDITIVE_DENY: Final = ("deny", "codex_only_deny")


def _project_refusal(where: str, key: str) -> ConfigError:
    msg = f"{where}: {key} may not be set in a project cw.json"
    return ConfigError(f"{msg}. Remove it and use CW_{key.upper()} or trusted user settings. See: cw help config")


def _trusted(doc: dict[str, object], source: str) -> dict[str, object]:
    custom: dict[str, object] = {}
    for key in ("profiles", "daily_budget"):
        if key not in doc:
            continue
        if not source.startswith("user"):
            raise _err(source, f"{key} is user only")
        try:
            if key == "profiles":
                custom[key] = profiles.parse(doc[key], PROVIDERS)
            else:
                data = profiles.object_fields(doc[key])
                if data.keys() != {"cents", "timezone"} or not isinstance(data["timezone"], str):
                    raise ValueError  # noqa: TRY301
                custom[key] = budget.Ledger(
                    Path.home() / ".config" / "cw-crew", cast("int", data["cents"]), data["timezone"]
                )
        except (TypeError, ValueError, budget.BudgetError) as e:
            raise _err(source, f"invalid {key}") from e
    return custom


def _read_doc(text: str | None, source: str) -> dict[str, object]:
    if text is None:
        return {}
    try:
        doc = cast("object", json.loads(text))
    except json.JSONDecodeError as e:
        raise _err(source, f"not valid JSON ({e.msg} at line {e.lineno})") from e
    if not isinstance(doc, dict):
        raise _err(source, "top level must be an object")
    custom = _trusted(cast("dict[str, object]", doc), source)
    names = tuple(cast("dict[str, profiles.Profile]", custom.get("profiles", {})))
    known = set(field_names(Config))
    out: dict[str, object] = {}
    for key, val in cast("dict[str, object]", doc).items():
        if key == "api_budget_cents" and source.startswith(("project", "session")):
            raise _err(source, "api_budget_cents is user or environment only")
        if key in GONE_KEYS or key in custom:
            continue
        if source.startswith("project") and key in PROJECT_FORBIDDEN:
            raise _project_refusal(source, key)
        if key in LEGACY_KEYS:
            name = LEGACY_KEYS[key]
            _add(
                out,
                name,
                _legacy(key, cast("tuple[str, ...]", _from_json(_SPECS[name], val, f"{source}: {key}"))),
            )
            continue
        if key not in known:
            raise _err(source, f"unknown key {key!r}")
        _add(out, key, _from_json(_SPECS[key], val, f"{source}: {key}", names))
    return {**out, **custom}


def _read_env(env: Mapping[str, str], names: tuple[str, ...] = ()) -> dict[str, object]:
    out: dict[str, object] = {}
    for var, name in LEGACY_ENV.items():
        raw = env.get(var)
        if raw:
            _add(out, name, _legacy(var, cast("tuple[str, ...]", _from_env(_SPECS[name], raw, f"env {var}"))))
    for name in field_names(Config):
        spec = _SPECS[name]
        var = ENV_PREFIX + name.upper()
        raw = env.get(var)
        if raw is None or (raw == "" and not spec.keep_empty):
            continue
        _add(out, name, _from_env(spec, raw, f"env {var}", names))
    return out


def parse_env_var(var: str, raw: str) -> tuple[str, object] | None:
    """(cw.json key, JSON value) for one CW_* var, validated like the env layer; None when env ignores it (empty)."""
    got = _read_env({var: raw})
    if not got:
        return None
    ((name, val),) = got.items()
    if _SPECS[name].kind in ("sandbox", "routing"):
        return name, cast("object", json.loads(raw))
    if isinstance(val, tuple):
        return name, list(cast("tuple[str, ...]", val))
    return name, val


ENV_ONLY: Final = ("test_review", "kill_allow")  # a cw.json (any layer) must not set these: see testreview, kill
USER_ONLY: Final = ("test_paths", "api_budget_cents")


def check_key(key: str, scope: str) -> None:
    """Raise ConfigError unless `key` (dotted for the sandbox object) may be written to the `scope` cw.json."""
    where = "cw settings" if scope == "get" else f"{scope} cw.json"
    top, *rest = key.split(".")
    if top not in field_names(Config):
        raise _err(where, f"unknown key {key!r}")
    if scope == "project" and top in PROJECT_FORBIDDEN:
        raise _project_refusal(where, top)
    if scope != "get" and (top in ENV_ONLY or (top in USER_ONLY and scope != "user")):
        only = "the environment" if top in ENV_ONLY else "the environment and the user cw.json"
        msg = f"{where}: {top} is read from {only} only. Set it there; see: cw help config"
        raise ConfigError(msg)
    if not rest:
        return
    if top == "routing" and len(rest) == 1 and rest[0] in tuple(Role):
        return
    if top != "sandbox":
        raise _err(where, f"{key!r}: {top} has no sub-keys")
    ok = (
        len(rest) == 1 and rest[0] in (*_BOX_KEYS, *PROVIDERS),
        len(rest) == 2 and rest[0] in PROVIDERS and rest[1] in _BOX_KEYS,  # noqa: PLR2004
    )
    if not any(ok):
        raise _err(
            where, f"unknown key {key!r} (sandbox.KEY or sandbox.PROVIDER.KEY, KEY one of {', '.join(_BOX_KEYS)})"
        )


LAYER_NAMES: Final = ("session", "env", "project", "user")


def read_layers(
    env: Mapping[str, str], user_json: str | None, project_json: str | None, session_json: str | None = None
) -> tuple[tuple[str, dict[str, object]], ...]:
    """The settings each layer gives, highest first (session, env, project, user)."""
    user = _read_doc(user_json, "user cw.json")
    names = tuple(cast("dict[str, profiles.Profile]", user.get("profiles", {})))
    return (
        ("session", _read_doc(session_json, "session cw.json")),
        ("env", _read_env(env, names)),
        ("project", _read_doc(project_json, "project cw.json")),
        ("user", user),
    )


def parse_doc(text: str | None, source: str) -> dict[str, object]:
    """Validate one cw.json text exactly as `load` does; raises ConfigError naming source and key."""
    return _read_doc(text, source)


def _merge_layer(low: Layer, high: Layer) -> Layer:
    exclude = None if low.exclude is None and high.exclude is None else (low.exclude or ()) + (high.exclude or ())
    return Layer(
        enabled=low.enabled if high.enabled is None else high.enabled,
        network=low.network if high.network is None else high.network,
        write=low.write + high.write,
        exclude=exclude,
        deny=low.deny + high.deny,
    )


def merge_sandbox(low: SandboxSetting, high: SandboxSetting) -> SandboxSetting:
    """Key by key: `high` wins per scalar, lists add low then high, provider objects merge the same way."""
    provs = dict(low.providers)
    for name, layer in high.providers:
        provs[name] = _merge_layer(provs[name], layer) if name in provs else layer
    return SandboxSetting(_merge_layer(low.base, high.base), tuple(provs.items()))


def role_sources(layers: tuple[tuple[str, dict[str, object]], ...]) -> dict[str, tuple[str, tuple[str, ...]]]:
    """A higher layer's general order supersedes all lower role overrides."""
    routes: dict[str, tuple[str, tuple[str, ...]]] = {}
    for source, layer in layers:
        for role, order in cast("RoleOrders", layer.get("routing", ())):
            _ = routes.setdefault(role, (source, order))
        if "priority" in layer:
            break
    return routes


def load(
    env: Mapping[str, str], user_json: str | None, project_json: str | None, session_json: str | None = None
) -> Config:
    """Merge session, env, project cw.json, user cw.json and defaults; the first source that sets a key wins
    (`sandbox` merges key by key across session, env and user)."""
    layers = read_layers(env, user_json, project_json, session_json)
    merged: dict[str, object] = {}
    sandbox = SandboxSetting()
    for _, layer in reversed(layers):
        if "sandbox" in layer:
            sandbox = merge_sandbox(sandbox, cast("SandboxSetting", layer["sandbox"]))
        for key, value in layer.items():
            if key in ADDITIVE_DENY:
                _add(merged, key, value)
            else:
                merged[key] = value
    untrusted = [layer for source, layer in layers if source in ("project", "session")]
    merged["project_paid"] = any(
        "api" in cast("tuple[str,...]", layer.get("priority", ()))
        or any("api" in order for _, order in cast("RoleOrders", layer.get("routing", ())))
        or bool({"api_key", "api_keychain"} & layer.keys())
        for layer in untrusted
    )
    if "profiles" in merged and any("log_dir" in layer for layer in untrusted):
        msg = "project or session"
        raise _err(msg, "log_dir cannot supply paid profile metadata")
    merged["sandbox"] = sandbox
    merged["routing"] = tuple((role, order) for role, (_, order) in role_sources(layers).items())
    merged["priority_set"] = "priority" in merged
    merged["lead_session"] = session_id(env) or ""
    if not merged["priority_set"]:
        if merged.get("codex") is True:
            merged["priority"] = ("codex", "claude")
        elif "codex" not in merged and env.get("CODEX_THREAD_ID") and not env.get("CLAUDE_CODE_SESSION_ID"):
            merged["priority"] = ("codex",)
    return Config(**cast("dict[str, Any]", merged))


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def project_root(start: Path) -> Path | None:
    """The nearest directory at or above start that holds .git (a dir, or a file in a worktree)."""
    for d in (start, *start.parents):
        if (d / ".git").exists():
            return d
    return None


SESSION_VARS: Final = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")  # Claude Code, Codex: exported to the lead's shell
_TOKEN: Final = re.compile(r"[A-Za-z0-9._-]+")


def session_id(env: Mapping[str, str]) -> str | None:
    """The lead's session id as given (first of SESSION_VARS that is set), safe or not."""
    return next((raw for var in SESSION_VARS if (raw := env.get(var))), None)


def safe_session_id(sid: str) -> bool:
    """A plain token ([A-Za-z0-9._-], no ".."): the only kind that may become a file name."""
    return _TOKEN.fullmatch(sid) is not None and ".." not in sid


@dataclass(frozen=True)
class Sources:
    """Where the settings come from: env, the text of each cw.json layer and the path each one lives at."""

    env: Mapping[str, str]
    user: str | None
    project: str | None
    session: str | None
    user_path: Path
    project_path: Path | None  # None outside a git repo
    session_path: Path | None  # None without a (safe) session id


def user_config_path(home: Path) -> Path:
    return home / ".config" / "cw-crew" / "cw.json"


def settings_text(path: Path, scope: str) -> str | None:
    """Read one complete file per scope. Writes always target the new path."""
    text = _text(path)
    if text is not None or scope == "session":
        return text
    root = path.parents[2] if scope == "user" else path.parents[1]
    return _text(root / ".claude" / "cw.json")


def sources(env: Mapping[str, str] | None = None, cwd: Path | None = None, home: Path | None = None) -> Sources:
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    root = project_root(Path.cwd() if cwd is None else cwd)
    user_path = user_config_path(home)
    project_path = root / ".cw-crew" / "cw.json" if root else None
    user = settings_text(user_path, "user")
    project = settings_text(project_path, "project") if project_path else None
    sid = session_id(env)
    session_path = None
    if sid and safe_session_id(sid):  # a checkout must not supply trusted session settings
        session_path = log_dir(load(env, user, None), home) / "sessions" / f"{sid}.json"
    return Sources(
        env, user, project, _text(session_path) if session_path else None, user_path, project_path, session_path
    )


def current(env: Mapping[str, str] | None = None, cwd: Path | None = None, home: Path | None = None) -> Config:
    """The settings this process runs with: session file, env, project file, user file."""
    s = sources(env, cwd, home)
    return load(s.env, s.user, s.project, s.session)


def current_for(*prefixes: str, env: Mapping[str, str] | None = None, cwd: Path | None = None) -> Config:
    """`current()` seeing only the CW_* env settings a command reads: a bad unrelated one cannot break it."""
    env = os.environ if env is None else env
    return current(env={k: v for k, v in env.items() if k.startswith(prefixes) or k in SESSION_VARS}, cwd=cwd)


def box(cfg: Config, provider: str) -> Box:
    """The box for one provider: its value, else the global one, else the default; lists add."""
    base = cfg.sandbox.base
    own = dict(cfg.sandbox.providers).get(provider, Layer())
    exclude = cfg.sandbox_exclude if base.exclude is None else base.exclude
    deny = (*base.deny, *own.deny, *(cfg.codex_only_deny if provider == "codex" else ()))
    return Box(
        enabled=next((v for v in (own.enabled, base.enabled) if v is not None), True),
        network=next((v for v in (own.network, base.network) if v is not None), provider == "agy"),
        write=(*cfg.sandbox_write, *base.write, *own.write),
        exclude=(*exclude, *(own.exclude or ())),
        deny=deny,
    )


def log_dir(cfg: Config, home: Path | None = None) -> Path:
    return Path(cfg.log_dir) if cfg.log_dir else (Path.home() if home is None else home) / ".claude" / "cw-runs"


def fleet_dir(cfg: Config, cwd: Path | None = None, home: Path | None = None) -> Path:
    """`CW_FLEET`, else a fleet under ~/.claude/cw-runs scoped to the lead and checkout when known."""
    if cfg.fleet:
        return Path(cfg.fleet)
    here = Path.cwd() if cwd is None else cwd.resolve()
    root = project_root(here) or here
    fleet = (Path.home() if home is None else home) / ".claude" / "cw-runs" / "fleet" / root.name
    if not cfg.lead_session:
        return fleet
    key = json.dumps([str(root), cfg.lead_session])
    return fleet / hashlib.sha256(key.encode()).hexdigest()
