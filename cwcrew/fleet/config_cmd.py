"""`cw config get|set|unset KEY [VALUE] [--user|--project|--session]`: read and change cw.json settings."""

from __future__ import annotations

import contextlib
import json
import os
from typing import TYPE_CHECKING, Final, NoReturn, cast

from cwcrew import config, platform
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

USAGE: Final = (
    "usage: cw config get [KEY] | cw config set KEY VALUE [--user|--project|--session] | "
    "cw config unset KEY [--user|--project|--session]; see: cw help config"
)
USAGE_RC: Final = 2
SCOPES: Final = ("user", "project", "session")
LIST_KEYS: Final = ("write", "exclude", "deny")
BOOL_KEYS: Final = ("enabled", "network")
SECRET: Final = frozenset({"api_key"})


class CmdError(Exception):
    """A usage problem: printed as `cw config: <message>`, exit 2."""


def _fail(msg: str) -> NoReturn:
    raise CmdError(msg)


def _from_env_form(key: str, raw: str) -> object:
    """VALUE as the env var of that key reads it, as a JSON value (validation happens on the whole file)."""
    top, *rest = key.split(".")
    if rest:
        last = rest[-1]
        kind = "list" if last in LIST_KEYS else "bool" if last in BOOL_KEYS else "str"
    else:
        kind = config.field_kind(top)
    if kind == "priority":
        return raw.split(":")
    if kind == "list":
        return [p for p in raw.split(os.pathsep) if p]
    if kind == "bool":
        return {"0": False, "1": True}.get(raw, raw)
    if kind in ("int", "opt_int"):
        return int(raw) if raw.isascii() and raw.isdigit() else raw
    return raw


def _candidates(key: str, raw: str) -> list[object]:
    """The JSON literal when VALUE parses, then the env form; the first that passes validation wins."""
    out_: list[object] = []
    with contextlib.suppress(json.JSONDecodeError):
        out_.append(cast("object", json.loads(raw)))
    env_form = _from_env_form(key, raw)
    if not out_ or env_form != out_[0]:
        out_.append(env_form)
    return out_


def _put(doc: dict[str, object], path: list[str], value: object) -> None:
    node = doc
    for part in path[:-1]:
        nxt = node.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            node[part] = nxt
        node = cast("dict[str, object]", nxt)
    node[path[-1]] = value


def _drop(doc: dict[str, object], path: list[str]) -> bool:
    """Remove the key; parents this empties go too. False when it was not there."""
    nxt = doc.get(path[0])
    if len(path) == 1:
        found = path[0] in doc
        _ = doc.pop(path[0], None)
        return found
    if not isinstance(nxt, dict):
        return False
    sub = cast("dict[str, object]", nxt)
    found = _drop(sub, path[1:])
    if found and not sub:
        del doc[path[0]]
    return found


def _split(argv: Sequence[str]) -> tuple[list[str], str]:
    scopes = [a[2:] for a in argv if a in {f"--{s}" for s in SCOPES}]
    if len(scopes) > 1:
        _fail(f"one scope at a time, got {', '.join('--' + s for s in scopes)}. {USAGE}")
    rest = [a for a in argv if a not in {f"--{s}" for s in SCOPES}]
    flags = [a for a in rest if a.startswith("--") and len(a) > 2]  # noqa: PLR2004
    if flags:
        _fail(f"unknown option {flags[0]}. {USAGE}")
    return rest, scopes[0] if scopes else ""


def _norm(key: str) -> str:
    return key.removeprefix("CW_").lower() if key.startswith("CW_") else key


def _target(src: config.Sources, scope: str) -> Path:
    if scope == "user":
        return src.user_path
    if scope == "project":
        if src.project_path is None:
            _fail("--project needs a git repo (no .git above the current directory). Run it inside the repo")
        return src.project_path
    if src.session_path is None:
        sid = config.session_id(src.env)
        if sid:
            msg = f"--session: the session id {sid!r} is not a plain token ([A-Za-z0-9._-], no '..'); nothing written"
        else:
            msg = (
                "--session needs a session id: CLAUDE_CODE_SESSION_ID (Claude Code) or CODEX_THREAD_ID (Codex) "
                "is not set here; nothing written. Run it from the lead's shell or use --user/--project"
            )
        _fail(msg)
    return src.session_path


def _existing(path: Path, scope: str) -> dict[str, object]:
    """The file's settings, validated; a missing file is empty."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    _ = config.parse_doc(text, f"{scope} cw.json")
    return cast("dict[str, object]", json.loads(text))


def _write(path: Path, doc: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    platform.atomic_write(path, json.dumps(doc, indent=2) + "\n")


def _set(src: config.Sources, key: str, raw: str, scope: str) -> None:
    config.check_key(key, scope)
    path = _target(src, scope)
    base = _existing(path, scope)
    path_keys = key.split(".")
    first: config.ConfigError | None = None
    for value in _candidates(key, raw):
        doc = json.loads(json.dumps(base))
        _put(doc, path_keys, value)
        try:
            _ = config.parse_doc(json.dumps(doc), f"{scope} cw.json")
        except config.ConfigError as e:
            first = first or e
            continue
        _write(path, doc)
        out(f"cw config: {key} = {json.dumps(value)} in the {scope} cw.json ({path})\n")
        return
    if first is not None:
        raise first


def _unset(src: config.Sources, key: str, scope: str) -> None:
    path = _target(src, scope)
    doc = _existing(path, scope)
    if not _drop(doc, key.split(".")):
        out(f"cw config: {key} is not set in the {scope} cw.json ({path})\n")
        return
    _write(path, doc)
    out(f"cw config: removed {key} from the {scope} cw.json ({path})\n")


def _show(name: str, val: object) -> str:
    if name in SECRET:
        return "***" if val else "(empty)"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, tuple):
        items = cast("tuple[str, ...]", val)
        return ":".join(items) if name == "priority" else json.dumps(list(items))
    return str(val) if val != "" else "(empty)"


def _layer_dict(layer: config.Layer) -> dict[str, object]:
    out_: dict[str, object] = {}
    if layer.enabled is not None:
        out_["enabled"] = layer.enabled
    if layer.network is not None:
        out_["network"] = layer.network
    for name in LIST_KEYS:
        val = cast("tuple[str, ...] | None", getattr(layer, name))
        if val or (name == "exclude" and val is not None):
            out_[name] = list(val)
    return out_


def _sandbox_dict(setting: config.SandboxSetting) -> dict[str, object]:
    out_ = _layer_dict(setting.base)
    for name, layer in setting.providers:
        out_[name] = _layer_dict(layer)
    return out_


def _get_one(cfg: config.Config, layers: dict[str, str], key: str) -> str:
    top, *rest = key.split(".")
    layer = layers.get(top)
    if top == "sandbox" and layer:
        node: object = _sandbox_dict(cfg.sandbox)
        for part in rest:
            node = cast("dict[str, object]", node).get(part) if isinstance(node, dict) else None  # pyright: ignore[reportUnnecessaryCast]
        if node is None:
            return f"{key} = (unset)  [default; the {layer} sandbox object does not name it]"
        return f"{key} = {json.dumps(node, separators=(',', ':'))}  [{layer}]"
    if rest:
        return f"{key} = (unset)  [default]"
    if layer is None and top == "priority" and cfg.codex:
        layer = "default, codex shorthand"
    return f"{key} = {_show(top, getattr(cfg, top))}  [{layer or 'default'}]"


def _get(src: config.Sources, key: str | None) -> None:
    cfg = config.load(src.env, src.user, src.project, src.session)
    layers: dict[str, str] = {}
    for name, doc in reversed(config.read_layers(src.env, src.user, src.project, src.session)):
        for k in doc:
            layers[k] = f"{name}+{layers[k]}" if k == "sandbox" and k in layers else name
    if key is not None:
        config.check_key(key, "get")
        out(_get_one(cfg, layers, key) + "\n")
        return
    names = [n for n in config.field_names(config.Config) if n in layers]
    lines = [_get_one(cfg, layers, n) for n in names]
    out("\n".join(lines) + "\n" if lines else "cw config: every setting is at its default\n")


def run(argv: Sequence[str]) -> int:
    rest, scope = _split(argv)
    if not rest or rest[0] not in ("get", "set", "unset"):
        _fail(USAGE)
    verb, args = rest[0], [_norm(rest[1]), *rest[2:]] if len(rest) > 1 else []
    want = {"get": (0, 1), "set": (2, 2), "unset": (1, 1)}[verb]
    if not want[0] <= len(args) <= want[1]:
        _fail(USAGE)
    if verb == "get" and scope:
        _fail(f"get shows the effective value and its layer, no scope flag. {USAGE}")
    src = config.sources()
    if verb == "get":
        _get(src, args[0] if args else None)
    elif verb == "set":
        _set(src, args[0], args[1], scope or "user")
    else:
        if "." in args[0] and args[0].split(".")[0] != "sandbox":
            _fail(f"{args[0]!r}: only sandbox has sub-keys")
        _unset(src, args[0], scope or "user")
    return 0


def main(argv: Sequence[str]) -> int:
    try:
        return run(argv)
    except CmdError as e:
        err(f"cw config: {e}")
        return USAGE_RC
    except config.ConfigError as e:
        err(f"cw config: {e}")
        return USAGE_RC
