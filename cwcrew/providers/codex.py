"""Codex worker: plan limits and model catalog (cached under dirs/), deny config, the `codex exec` command line."""

from __future__ import annotations

import math
import shutil
import subprocess
from typing import TYPE_CHECKING, Final

from cwcrew import contract, platform
from cwcrew.fleet import codex_limits
from cwcrew.routing import CodexLimits, CodexModelInfo, CodexReading

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from cwcrew.config import Config

LIMITS: Final = ".codex-limits"
MODELS: Final = ".codex-models"
LIMITS_TTL: Final = 60  # seconds one limit reading is reused
MODELS_TTL: Final = 86400  # seconds the model catalog is cached
BUCKET: Final = "Codex"
DISABLED: Final = (
    "apps",
    "browser_use",
    "computer_use",
    "image_generation",
    "goals",
    "memories",
    "plugins",
    "hooks",
    "view_image",
)
LEAN: Final = (
    "agents.enabled=false",
    "include_environment_context=false",
    "include_permissions_instructions=false",
    "include_apps_instructions=false",
    "include_collaboration_mode_instructions=false",
    "project_doc_max_bytes=0",
    "skills.include_instructions=false",
    "skills.bundled.enabled=false",
    "shell_environment_policy.ignore_default_excludes=false",
)
UV_SYNC_SECONDS: Final = 300


def installed() -> bool:
    return shutil.which("codex") is not None


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def limits(logdir: Path, *, cached: bool = False) -> contract.CodexLimits | None:
    """A fleet starts workers together: one reading serves them all for LIMITS_TTL seconds.

    `cached`: only read the cache (any age), never ask the app server (dry run).
    """
    cache = logdir / "dirs" / LIMITS
    if not cached and (not platform.is_fresh(cache, LIMITS_TTL) or not _read(cache)):
        reply = codex_limits.ask_app_server()
        parsed = None
        if reply is not None:
            try:
                parsed = contract.parse_rate_limits_reply(reply)
            except contract.ContractError:
                parsed = None
        if parsed is None:
            cache.unlink(missing_ok=True)
            return None
        cache.parent.mkdir(parents=True, exist_ok=True)
        platform.atomic_write(cache, contract.serialize_codex_limits(parsed))
    try:
        return contract.parse_codex_limits(_read(cache))
    except contract.ContractError:
        return None


def catalog(logdir: Path, plan: str, *, cached: bool = False) -> contract.CodexModels | None:
    """`codex debug models`, cached for MODELS_TTL; a plan change makes it stale. None when unreadable."""
    cache = logdir / "dirs" / MODELS
    plan_file = logdir / "dirs" / f"{MODELS}.plan"
    stale = not cached and (
        not _read(cache)
        or (plan != "" and _read(plan_file).rstrip("\n") != plan)
        or not platform.is_fresh(cache, MODELS_TTL)
    )
    if stale:
        text = _debug_models()
        try:
            _ = contract.parse_codex_models(text)
        except contract.ContractError:
            return None
        platform.atomic_write(cache, text)
        _ = plan_file.write_text(f"{plan}\n", encoding="utf-8", newline="\n")
    try:
        return contract.parse_codex_models(_read(cache))
    except contract.ContractError:
        return None


def _debug_models() -> str:
    """`codex debug models` stdout; "" when it fails."""
    try:
        done = platform.run(
            [shutil.which("codex") or "codex", "debug", "models"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return ""
    return done.stdout if done.returncode == 0 else ""


def to_routing(lim: contract.CodexLimits) -> CodexLimits:
    week = lim.five if lim.week is None else lim.week
    return CodexLimits(five=lim.five, week=week, plan=lim.plan)


def model_infos(models: contract.CodexModels) -> tuple[CodexModelInfo, ...]:
    return tuple(CodexModelInfo(slug=m.slug, listed=m.visibility == "list") for m in models.models)


def reading(
    cfg: Config,
    *,
    is_installed: bool,
    lim: contract.CodexLimits | None,
    models: contract.CodexModels | None,
    max_used: float,
) -> CodexReading:
    pins = (("luna", cfg.codex_luna), ("sol", cfg.codex_sol), ("astra", cfg.codex_astra))
    return CodexReading(
        installed=is_installed,
        limits=None if lim is None else to_routing(lim),
        catalog=None if models is None else model_infos(models),
        pins=tuple((k, v) for k, v in pins if v),
        max_used=max_used,
    )


def window(models: contract.CodexModels | None, slug: str) -> int:
    """Usable context window of slug in tokens; 0 when the catalog does not say."""
    for m in models.models if models else ():
        if m.slug == slug:
            if m.context_window is None or m.effective_context_window_percent is None:
                return 0
            return math.floor(m.context_window * m.effective_context_window_percent / 100)
    return 0


def _unique(items: Sequence[str]) -> list[str]:
    seen: list[str] = []
    for p in items:
        if p and p not in seen:
            seen.append(p)
    return seen


def filesystem_config(paths: Sequence[str], globs: Sequence[str], write: Sequence[str] = ()) -> str:
    """`permissions.cw.filesystem={...}`: reads are open disk-wide unless denied; secret globs inside the workspace.

    `write`: extra writable paths (a deny entry beats a write entry).
    """
    fs = "".join(f'"{p}"="write",' for p in _unique(write))
    fs += "".join(f'"{p}"="deny",' for p in _unique(paths))
    glob = ",".join(f'"{g}"="deny"' for g in _unique(globs))
    return f'permissions.cw.filesystem={{{fs}":workspace_roots"={{{glob}}}}}'


def argv(  # noqa: PLR0913
    *,
    slug: str,
    effort: str,
    sp_file: Path,
    web: bool,
    coder: bool,
    fs_config: str,
    schema: str,
    resume: str,
    network: bool = False,
    sandboxed: bool = True,
) -> list[str]:
    """The lean start: agents.enabled=false removes the multi-agent tools; ignoring the user config drops MCP."""
    cx = ["--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "-m", slug]
    for f in DISABLED:
        cx += ["--disable", f]
    configs = [
        *LEAN,
        f'model_reasoning_effort="{effort}"',
        f'model_instructions_file="{sp_file}"',
        f'web_search="{"live" if web else "disabled"}"',
        *(
            [
                'default_permissions="cw"',
                f'permissions.cw.extends="{":workspace" if coder else ":read-only"}"',
                fs_config,
                *(["permissions.cw.network.enabled=true"] if network else []),
            ]
            if sandboxed
            else ['default_permissions=":danger-full-access"']
        ),
    ]
    for c in configs:
        cx += ["-c", c]
    if schema:
        cx += ["--output-schema", schema]
    sub = ["resume", resume] if resume else []
    return ["codex", "exec", *sub, *cx, "-"]
