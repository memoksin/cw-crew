from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

ENV_PREFIX = "CW_"
PROVIDERS = ("agy", "codex", "api", "claude")


class ConfigError(ValueError):
    """A setting is unknown, of the wrong type or out of range; the message names source and key."""


def _err(where: str, msg: str) -> ConfigError:
    return ConfigError(f"{where}: {msg}")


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
class Config:
    """Every setting the cw commands read. "" / None / () mean unset: the caller derives the bash default."""

    priority: tuple[str, ...] = field(default=("claude",), metadata={"spec": _Spec("priority")})
    priority_set: bool = False  # derived by load(): the order came from CW_PRIORITY or a cw.json, not the default
    codex: bool = _bool(default=False)
    jev: bool = _bool(default=False)
    escalate: bool = _bool(default=False)
    rules: bool = _bool(default=True)

    scout_model: str = _str("haiku")
    coder_model: str = _str("sonnet")
    reviewer_model: str = _str("sonnet")
    codex_luna: str = _str()
    codex_sol: str = _str()
    codex_astra: str = _str()
    agy_model: str = _str("gemini-4-hydrogen")
    agy_home: str = _str()
    jev_model: str = _str("typesafe/jev-1.13")
    jev_url: str = _str("https://openrouter.ai/api/alpha/decisions")
    jev_keychain: str = _str()
    api_key: str = _str(secret=True)
    api_keychain: str = _str()
    entrypoint: str = _str()
    accept: str = _str()
    mode: str = _choice("strict", "strict", "lean")
    log_dir: str = _str()
    fleet: str = _str()
    wt_root: str = _str()

    max_turns: int = _int(80)
    timeout: int | None = _opt_int(1)
    accept_tmo: int = _int(1800)
    auto_continue: int = _int(1)
    exit_grace: int = _int(20)
    review_max: int = _int(60000)
    rules_max: int = _int(16000)
    wait_report: int = _int(6000)
    apply_lines: int = _int(150)
    apply_files: int = _int(4)
    api_retry: int = _int(3600)
    log_keep: int = _int(30)
    codex_max: int | None = _opt_int(0, 100)
    codex_ttl: int = _int(60)
    codex_models_ttl: int = _int(86400)
    agy_ttl: int = _int(60)
    agy_min: int = _int(2, 0, 100)
    jev_sure: int = _int(70, 0, 100)

    apply_risky: str = _str(r"auth|secret|token|passw|credential|permission|migrat|deny|security|\.env")
    accept_fail_re: str = _str(r"^\s*(FAIL\b(?!:? *0\b)|SCRIPT ERROR)", keep_empty=True)

    deny: tuple[str, ...] = _list()
    deny_globs: tuple[str, ...] = _list()
    codex_deny: tuple[str, ...] = _list()
    codex_deny_globs: tuple[str, ...] = _list()
    codex_only_deny: tuple[str, ...] = _list()
    kill_allow: tuple[str, ...] = _list()
    sandbox_write: tuple[str, ...] = _list()
    sandbox_exclude: tuple[str, ...] = _list(
        ("swift build", "swift build *", "swift test", "swift test *"), keep_empty=True
    )


def field_names(cls: type[Config]) -> tuple[str, ...]:
    return tuple(f.name for f in fields(cls) if "spec" in f.metadata)


_SPECS: dict[str, _Spec] = {f.name: cast("_Spec", f.metadata["spec"]) for f in fields(Config) if "spec" in f.metadata}


def _parse_providers(items: list[str], where: str) -> tuple[str, ...]:
    if not items:
        raise _err(where, "empty provider list")
    for p in items:
        if p not in PROVIDERS:
            raise _err(where, f"unknown provider {p!r} (one of {', '.join(PROVIDERS)})")
    return tuple(items)


def _check_range(n: int, spec: _Spec, where: str) -> int:
    if n < spec.lo or (spec.hi is not None and n > spec.hi):
        hi = f"..{spec.hi}" if spec.hi is not None else "+"
        raise _err(where, f"{n} out of range ({spec.lo}{hi})")
    return n


def _from_env(spec: _Spec, raw: str, where: str) -> object:
    if spec.kind == "priority":
        parts = raw.split(":")
        if "" in parts:
            raise _err(where, "empty provider name")
        return _parse_providers(parts, where)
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


def _from_json(spec: _Spec, val: object, where: str) -> object:
    if spec.kind == "priority":
        return _parse_providers(_str_list(val, where), where)
    if spec.kind == "list":
        return tuple(_str_list(val, where))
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


def _read_doc(text: str | None, source: str) -> dict[str, object]:
    if text is None:
        return {}
    try:
        doc = cast("object", json.loads(text))
    except json.JSONDecodeError as e:
        raise _err(source, f"not valid JSON ({e.msg} at line {e.lineno})") from e
    if not isinstance(doc, dict):
        raise _err(source, "top level must be an object")
    known = set(field_names(Config))
    out: dict[str, object] = {}
    for key, val in cast("dict[str, object]", doc).items():
        if key not in known:
            raise _err(source, f"unknown key {key!r}")
        out[key] = _from_json(_SPECS[key], val, f"{source}: {key}")
    return out


def _read_env(env: Mapping[str, str]) -> dict[str, object]:
    out: dict[str, object] = {}
    for name in field_names(Config):
        spec = _SPECS[name]
        var = ENV_PREFIX + name.upper()
        raw = env.get(var)
        if raw is None or (raw == "" and not spec.keep_empty):
            continue
        out[name] = _from_env(spec, raw, f"env {var}")
    return out


def load(env: Mapping[str, str], user_json: str | None, project_json: str | None) -> Config:
    """Merge env, project cw.json, user cw.json and defaults; the first source that sets a key wins."""
    layers = (_read_env(env), _read_doc(project_json, "project cw.json"), _read_doc(user_json, "user cw.json"))
    merged: dict[str, object] = {}
    for layer in reversed(layers):
        merged.update(layer)
    merged["priority_set"] = any("priority" in layer for layer in layers)
    if not merged["priority_set"] and merged.get("codex") is True:
        merged["priority"] = ("codex", "claude")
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


def current(env: Mapping[str, str] | None = None, cwd: Path | None = None, home: Path | None = None) -> Config:
    """The settings this process runs with: env, then <repo>/.claude/cw.json, then ~/.claude/cw.json."""
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    root = project_root(Path.cwd() if cwd is None else cwd)
    project = _text(root / ".claude" / "cw.json") if root else None
    return load(env, _text(home / ".claude" / "cw.json"), project)


def current_for(*prefixes: str) -> Config:
    """`current()` seeing only the CW_* env settings a command reads: a bad unrelated one cannot break it."""
    return current(env={k: v for k, v in os.environ.items() if k.startswith(prefixes)})


def log_dir(cfg: Config, home: Path | None = None) -> Path:
    return Path(cfg.log_dir) if cfg.log_dir else (Path.home() if home is None else home) / ".claude" / "cw-runs"


def fleet_dir(cfg: Config, cwd: Path | None = None, home: Path | None = None) -> Path:
    """`CW_FLEET`, else ~/.claude/cw-runs/fleet/<name of the repo root, else of the cwd> (never under CW_LOG_DIR)."""
    if cfg.fleet:
        return Path(cfg.fleet)
    here = Path.cwd() if cwd is None else cwd
    root = project_root(here) or here
    return (Path.home() if home is None else home) / ".claude" / "cw-runs" / "fleet" / root.name
