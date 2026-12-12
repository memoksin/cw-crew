"""agy worker (Gemini on the Antigravity CLI): its HOME of links, the quota reading, the sandbox-exec box, the agent."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Final

from cwcrew import contract, platform
from cwcrew.config import box
from cwcrew.providers import CODER_ASK, HARD
from cwcrew.routing import AgyReading

if TYPE_CHECKING:
    from collections.abc import Sequence

    from cwcrew.config import Config

USAGE: Final = ".agy-usage"
BUCKET: Final = "Gemini Models"
USAGE_SECONDS: Final = 20
USAGE_TTL: Final = 60  # seconds one /usage reading is reused
_SHELL_DENY: Final = ("command(bash -c)", "command(sh -c)", "command(zsh -c)", "command(eval)")
_NON_WORD: Final = re.compile(r"([^A-Za-z0-9_])")
_GLOB_NAME: Final = re.compile(r"^\*\*/([^/]+)$")
_POLY: Final = 0x04C11DB7
_MASK: Final = 0xFFFFFFFF


def _crc_table() -> tuple[int, ...]:
    table: list[int] = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ _POLY) if c & 0x80000000 else (c << 1)
            c &= _MASK
        table.append(c)
    return tuple(table)


_TABLE: Final = _crc_table()


def cksum(data: bytes) -> int:
    """POSIX `cksum` CRC (not zlib's crc32): names the agent file per prompt, as bin/cw did."""
    crc = 0
    for b in data:
        crc = ((crc << 8) & _MASK) ^ _TABLE[((crc >> 24) ^ b) & 0xFF]
    n = len(data)
    while n:
        crc = ((crc << 8) & _MASK) ^ _TABLE[((crc >> 24) ^ (n & 0xFF)) & 0xFF]
        n >>= 8
    return ~crc & _MASK


def installed() -> bool:
    return shutil.which("agy") is not None


def home_dir(cfg: Config, real_home: Path) -> Path:
    return Path(cfg.agy_home) if cfg.agy_home else real_home / ".claude" / "cw-agy"


def make_home(ah: Path, real_home: Path) -> None:
    """agy keeps login and settings under $HOME: a HOME of links to the real one, with cw's own agents/."""
    cli = Path(".gemini") / "antigravity-cli"
    layers = (
        (real_home, ah, {".gemini"}),
        (real_home / ".gemini", ah / ".gemini", {"antigravity-cli"}),
        (real_home / cli, ah / cli, {"settings.json", "agents"}),
    )
    for src, dst, skip in layers:
        dst.mkdir(parents=True, exist_ok=True)
        try:
            names = sorted(p.name for p in src.iterdir())
        except OSError:
            continue
        for name in names:
            link = dst / name
            if name in skip or name.startswith("..") or not (src / name).exists():
                continue
            if not link.exists() and not link.is_symlink():
                link.symlink_to(src / name)
    (ah / cli / "agents").mkdir(parents=True, exist_ok=True)


def quota(logdir: Path, ah: Path, *, cached: bool = False) -> tuple[int | None, int | None]:
    """Percent left (5 h, week) from `agy -p /usage`, one reading per USAGE_TTL seconds for the whole fleet.

    `cached`: only read the cache (any age), never run agy (dry run).
    """
    cache = logdir / "dirs" / USAGE
    stale = not platform.is_fresh(cache, USAGE_TTL) or not cache.is_file() or cache.stat().st_size == 0
    if stale and not cached:
        tmp = cache.with_name(f"{USAGE}.{os.getpid()}")
        with tmp.open("w", encoding="utf-8", newline="\n") as f:
            rc = platform.run_limited(
                ["agy", "-p", "/usage"],
                timeout=USAGE_SECONDS,
                cwd=ah,
                env={**os.environ, "HOME": str(ah)},
                stdout=f,
                stderr=subprocess.DEVNULL,
            )
        if rc == 0:
            _ = tmp.replace(cache)
        else:
            tmp.unlink(missing_ok=True)
            cache.unlink(missing_ok=True)
    try:
        rows = contract.parse_agy_usage(cache.read_text(encoding="utf-8")).rows
    except (OSError, contract.ContractError):
        return None, None

    def pick(label: str) -> int | None:
        return next((r.remaining for r in rows if r.bucket == BUCKET and re.match(label, r.label)), None)

    return pick("Five"), pick("Weekly")


def reading(cfg: Config, *, is_installed: bool, five: int | None, week: int | None) -> AgyReading:
    b = box(cfg, "agy")
    return AgyReading(
        installed=is_installed,
        sandbox_exec=platform.has_sandbox_exec() or not b.enabled,
        network=b.network or not b.enabled,
        five_left=five,
        week_left=week,
        min_left=cfg.agy_min,
        model=cfg.agy_model,
    )


def _sq(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _quotemeta(s: str) -> str:
    return _NON_WORD.sub(r"\\\1", s)


def _paths(items: Sequence[str]) -> list[str]:
    out: list[str] = []
    for p in items:
        if not p:
            continue
        r = os.path.realpath(p) if os.path.exists(p) else p  # noqa: PTH110 - mirrors perl -e
        r = r.removesuffix("/")
        if r and r not in out:
            out.append(r)
    return out


def sandbox_profile(write: Sequence[str], read: Sequence[str], globs: Sequence[str], wd: str) -> str:
    """sandbox-exec profile: writes only to `write`, never to .git; the deny list neither readable nor writable."""
    lines = ["(version 1)", "(allow default)"]
    keep = " ".join(f"(require-not (subpath {_sq(p)}))" for p in _paths(write))
    lines.append(f"(deny file-write* (require-all {keep}))")
    lines.append(f"(deny file-write* (subpath {_sq(wd + '/.git')}))")
    rules = [f"(subpath {_sq(p)})" for p in _paths(read)]
    for g in globs:
        m = _GLOB_NAME.match(g)
        if m is None:
            continue
        name = _quotemeta(m[1]).replace("\\*", "[^/]*")
        rules.append(f"(regex {_sq('^' + _quotemeta(wd) + '/(.*/)?' + name + '$')})")
    if rules:
        lines.append(f"(deny file-read* file-write* {' '.join(rules)})")
    return "\n".join(lines) + "\n"


def deny_settings(*, coder: bool) -> str:
    """agy deny rules match the command text: cw's hard and ask rules as prefixes, so never wider."""
    deny: list[str] = list(_SHELL_DENY)
    if coder:
        for r in (*HARD, *CODER_ASK):
            if not (r.startswith("Bash(") and r.endswith("*)")):
                continue
            p = r[5:-1].removeprefix("*").split("*", 1)[0].removesuffix(" ")
            if p:
                deny.append(f"command({p})")
    return json.dumps({"permissions": {"deny": sorted(set(deny))}}, separators=(",", ":"), ensure_ascii=False)


def agent(role: str, *, web: bool, system_prompt: str) -> tuple[str, str]:
    """(name, file text) of the agent; the name carries the prompt's checksum (repos share the agents dir)."""
    name = f"cw-{role}{'-web' if web else ''}-{cksum(system_prompt.encode('utf-8'))}"
    tools = "read_file, run_command" if role == "scout" else "read_file, write_file, edit_file, run_command"
    if web:
        tools += ", search_web"
    text = f"---\nname: {name}\ndescription: cw-crew {role}\ntools: [{tools}]\n---\n# Instructions\n{system_prompt}"
    return name, text.rstrip("\n")


def put_agent(agents: Path, name: str, text: str) -> None:
    """Atomic and only on change: concurrent runs share the file."""
    path = agents / f"{name}.md"
    try:
        current = path.read_text(encoding="utf-8").rstrip("\n")
    except FileNotFoundError:
        current = None
    if current != text:
        platform.atomic_write(path, text + "\n")


def argv(  # noqa: PLR0913
    *,
    profile: Path | None,
    prompt: str,
    agent_name: str,
    model: str,
    settings_json: str,
    add_dirs: Sequence[str],
    resume: str,
) -> list[str]:
    extra = [x for d in add_dirs for x in ("--add-dir", d)]
    conv = ["--conversation", resume] if resume else []
    return [
        *(["sandbox-exec", "-f", str(profile)] if profile else []),
        "agy",
        "-p",
        prompt,
        "--agent",
        agent_name,
        "--model",
        model,
        "--dangerously-skip-permissions",
        "--settings",
        settings_json,
        "--output-format",
        "stream-json",
        *extra,
        *conv,
    ]


GIT_UNSET: Final = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL")


def env(base: dict[str, str], *, ah: Path, bash: str) -> dict[str, str]:
    """A git config sends any push to a dead URL and leaves git no identity (commit/merge fail)."""
    out = {k: v for k, v in base.items() if k not in GIT_UNSET}
    out.update(
        HOME=str(ah),
        SHELL=bash,
        GIT_CONFIG_COUNT="3",
        GIT_CONFIG_KEY_0="url.cw-no-push://.pushInsteadOf",
        GIT_CONFIG_VALUE_0="",
        GIT_CONFIG_KEY_1="user.useConfigOnly",
        GIT_CONFIG_VALUE_1="true",
        GIT_CONFIG_KEY_2="user.name",
        GIT_CONFIG_VALUE_2="",
    )
    return out
