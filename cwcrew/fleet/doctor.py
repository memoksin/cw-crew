"""`cw doctor [--json]`: one line per setup check (OK / WARN / FAIL + what to do). No model call, nothing sent out."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from cwcrew import budget, config, platform, routing
from cwcrew.out import err, out
from cwcrew.providers import agy
from cwcrew.providers.probe import Prober

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

USAGE: Final = "usage: cw doctor [--json]; see: cw help doctor"
MIN_PYTHON: Final = (3, 11)
VERSION_SECONDS: Final = 10
LEVELS: Final = ("OK", "WARN", "FAIL")


@dataclass(frozen=True)
class Check:
    name: str
    level: str
    detail: str

    def line(self) -> str:
        return f"{self.level:<4} {self.name}: {self.detail}"


def _ok(name: str, detail: str) -> Check:
    return Check(name, "OK", detail)


def _warn(name: str, detail: str) -> Check:
    return Check(name, "WARN", detail)


def _fail(name: str, detail: str) -> Check:
    return Check(name, "FAIL", detail)


def python_check(version: tuple[int, ...] = tuple(sys.version_info[:3])) -> Check:
    text = ".".join(str(n) for n in version)
    if version[:2] >= MIN_PYTHON:
        return _ok("python", text)
    return _fail("python", f"{text}; cw needs Python >= 3.11 (install it, or install uv so bin/cwpy can fetch one)")


def tool_version(binary: str) -> str:
    """First line of `<binary> --version`; "" when it does not answer."""
    try:
        done = platform.run(
            [binary, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=VERSION_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = (done.stdout or "").strip().splitlines()
    return lines[0].strip() if done.returncode == 0 and lines else ""


def tool_check(binary: str, hint: str, *, version: Callable[[str], str] = tool_version) -> Check:
    if shutil.which(binary) is None:
        return _fail(binary, f"not on PATH; {hint}")
    found = version(binary)
    return _ok(binary, found) if found else _warn(binary, "on PATH, but `--version` gave no answer; reinstall it")


def sandbox_check(plat: str = sys.platform, which: Callable[[str], str | None] = shutil.which) -> Check:
    """Claude Code's Bash sandbox: seatbelt on macOS, bubblewrap + socat on Linux/WSL2, none on native Windows."""
    name = "sandbox"
    if plat == "darwin":
        if which("sandbox-exec"):
            return _ok(name, "macOS sandbox-exec")
        return _fail(name, "sandbox-exec missing; Claude workers stop without it (restore /usr/bin/sandbox-exec)")
    if plat == "win32":
        return _fail(name, "native Windows has no sandbox; Claude workers stop. Run cw inside WSL2")
    missing = [b for b in ("bwrap", "socat") if which(b) is None]
    if missing:
        names = " and ".join(missing)
        return _fail(name, f"{names} missing; Claude workers stop without them (install bubblewrap, socat)")
    return _ok(name, "bubblewrap + socat")


def _profile_checks(cfg: config.Config, prober: Prober, request: routing.Request) -> list[Check]:
    checks: list[Check] = []
    if cfg.daily_budget:
        checks.append(_ok("local daily budget", f"{cfg.daily_budget.remaining()} cents remaining (estimate)"))
    for name in cfg.active_providers():
        if profile := cfg.profiles.get(name):
            result = prober.route(replace(request, priority=(profile,)))
            if isinstance(result, routing.NoProvider):
                checks.append(_warn(f"provider {name}", result.message))
            else:
                checks.append(_ok(f"provider {name}", f"codex {profile.protocol} (key not probed)"))
    return checks


def provider_checks(cfg: config.Config, logdir: Path, home: Path) -> list[Check]:
    """The order, then one line per provider in it, from the same readings routing uses."""
    order = tuple(routing.Provider(p) for p in cfg.active_providers() if p not in cfg.profiles)
    source = "CW_PRIORITY or cw.json" if cfg.priority_set else "default"
    checks = [_ok("priority", f"{':'.join(cfg.priority)} ({source})")]
    checks.extend(_ok(f"routing.{role}", ":".join(names)) for role, names in cfg.routing)
    request = routing.Request(role=routing.Role.SCOUT, level=1, priority=order or (routing.Provider.CODEX,))
    prober = Prober(cfg, logdir, home, codex_max=cfg.codex_max if cfg.codex_max is not None else 100)
    unread: set[routing.Provider] = set()
    for p in (routing.Provider.CODEX, routing.Provider.API):
        if p in order:
            try:
                prober.probe(p, request)
            except OSError as e:  # the limits cache lives in the log dir
                unread.add(p)
                checks.append(_warn(f"provider {p}", f"cannot read its status ({e.strerror}); see the log dir check"))
    readings = prober.readings
    if routing.Provider.AGY in order:  # the real probe builds agy's home and asks its quota; doctor only looks
        readings = replace(readings, agy=agy.reading(cfg, is_installed=agy.installed(), five=None, week=None))
    profile_checks = _profile_checks(cfg, prober, request)
    checks.extend(profile_checks)
    usable = sum(c.level == "OK" and c.name.startswith("provider ") for c in profile_checks)
    for p in dict.fromkeys(order):
        if p in unread:
            continue
        found = routing.choose(replace(request, priority=(p,)), readings)
        if isinstance(found, routing.Decision):
            usable += 1
            checks.append(_ok(f"provider {p}", f"usable now ({found.model})"))
        else:
            checks.append(_warn(f"provider {p}", f"{_reason(found)}; fix it or take {p} out of the order"))
    if usable == 0:
        checks.append(_fail("providers", "none usable now; cw would stop. Fix one above"))
    checks.extend(_api_key(cfg, order, prober))
    return checks


def _reason(found: routing.NoProvider) -> str:
    return found.skipped[0].reason if found.skipped else found.message


def _api_key(cfg: config.Config, order: tuple[routing.Provider, ...], prober: Prober) -> list[Check]:
    if routing.Provider.API not in order:
        return []
    if prober.api_key:
        src = "CW_API_KEY" if cfg.api_key else f"Keychain item {cfg.api_keychain}"
        return [_ok("api key", f"present ({src})")]
    return [
        _fail("api key", "`api` is in the order but no key; set CW_API_KEY or CW_API_KEYCHAIN (macOS Keychain item)")
    ]


def _existing_parent(path: Path) -> Path | None:
    for d in (path, *path.parents):
        if d.exists():
            return d
    return None


def logdir_check(logdir: Path) -> Check:
    """Writable now, or creatable: nothing is created here."""
    top = _existing_parent(logdir)
    if top is None or not top.is_dir():
        return _fail("log dir", f"{logdir} cannot be created; set CW_LOG_DIR to a writable directory")
    if os.access(top, os.W_OK | os.X_OK):
        return _ok("log dir", f"{logdir}" + ("" if top == logdir else " (will be created)"))
    return _fail("log dir", f"{top} is not writable; set CW_LOG_DIR to a writable directory")


def run_checks(env: dict[str, str] | None = None, cwd: Path | None = None, home: Path | None = None) -> list[Check]:
    env = dict(os.environ) if env is None else env
    home = Path.home() if home is None else home
    checks = [python_check(), tool_check("git", "install git")]
    try:
        cfg = config.current(env=env, cwd=cwd, home=home)
    except config.ConfigError as e:
        return [*checks, _fail("config", f"{e}; fix that setting")]
    if {"claude", "api"}.intersection(cfg.active_providers()):
        checks.append(tool_check("claude", "install Claude Code (https://claude.com/claude-code)"))
        checks.append(sandbox_check())
    checks.append(_ok("config", "env and cw.json parse"))
    checks.extend(
        _warn("config", f"{var} is a removed name; it still applies, move its entries to CW_{new.upper()}")
        for var, new in config.LEGACY_ENV.items()
        if env.get(var)
    )
    checks.extend(
        _warn("config", f"{var} was removed and is ignored; unset it")
        for var in ("CW_ENTRYPOINT", "CW_JEV")
        if env.get(var)
    )
    logdir = config.log_dir(cfg, home)
    checks.append(logdir_check(logdir))
    try:
        checks.extend(provider_checks(cfg, logdir, home))
    except budget.BudgetError as exc:
        checks.append(_fail("local daily budget", str(exc)))
    return checks


def report(checks: Sequence[Check]) -> dict[str, object]:
    ok = all(c.level != "FAIL" for c in checks)
    return {"ok": ok, "checks": [{"name": c.name, "level": c.level, "detail": c.detail} for c in checks]}


def main(argv: Sequence[str]) -> int:
    if list(argv) not in ([], ["--json"]):
        err(USAGE)
        return 2
    checks = run_checks()
    if argv:
        out(json.dumps(report(checks), separators=(",", ":")) + "\n")
    else:
        out("".join(c.line() + "\n" for c in checks))
    return 0 if report(checks)["ok"] else 1
