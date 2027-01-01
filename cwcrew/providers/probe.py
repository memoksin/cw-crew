"""Availability readings for routing, taken lazily: a provider is probed only when routing reaches it (bin/cw order)."""

from __future__ import annotations

import shutil
import time
from dataclasses import replace
from typing import TYPE_CHECKING

from cwcrew import contract, profiles, routing
from cwcrew.providers import agy, api, codex

if TYPE_CHECKING:
    from pathlib import Path

    from cwcrew.config import Config


class Prober:
    """Holds what the probes found (limits, catalog, key, agy home) for the run that follows the choice."""

    def __init__(self, cfg: Config, logdir: Path, home: Path, *, codex_max: float, dry: bool = False) -> None:
        super().__init__()
        self.dry = dry  # readings come from caches only: no process, no network, no file written
        self.cfg = cfg
        self.logdir = logdir
        self.home = home
        self.codex_max = codex_max
        self.codex_limits: contract.CodexLimits | None = None
        self.codex_models: contract.CodexModels | None = None
        self.catalog_read = False
        self.api_key = ""
        self.agy_home: Path | None = None
        self.agy_quota: tuple[int | None, int | None] = (None, None)
        self._probed: set[str] = set()
        self._readings = routing.Readings(
            claude=routing.ClaudeModels(
                cfg.scout_model,
                cfg.coder_model or routing.ClaudeModels.coder,
                cfg.reviewer_model or routing.ClaudeModels.reviewer,
            ),
            need_price=bool(cfg.api_budget_cents),
            claude_installed=shutil.which("claude") is not None,
            now=time.time(),
        )

    @property
    def readings(self) -> routing.Readings:
        return self._readings

    def _paid_reason(self, p: routing.Candidate, r: routing.Request) -> str:
        if p is routing.Provider.API and self.cfg.project_paid:
            return "project or session cannot enable a paid account"
        if self.cfg.daily_budget:
            if not self.cfg.api_budget_cents:
                return "daily budget requires api_budget_cents"
            if self.cfg.daily_budget.remaining() < self.cfg.api_budget_cents:
                return "insufficient local daily budget"
        if not isinstance(p, profiles.Profile):
            return ""
        if (r.skip or (not r.forced and not r.pinned and p != r.priority[0])) and not p.allow_fallback:
            return "paid fallback not approved"
        return self._profile_reason(p, r)

    def _profile_reason(self, p: profiles.Profile, r: routing.Request) -> str:
        if r.resume_id and not r.pinned:
            return "cannot switch a session to a paid profile"
        if p.protocol != "responses" and (not p.chat_bridge or r.web or r.schema or r.resume_id):
            return (
                "Chat bridge supports fresh text and function calls only"
                if p.chat_bridge
                else "Chat Completions unsupported by Codex"
            )
        if r.grants or not codex.installed():
            return "Codex unavailable or unsupported grants"
        required = profiles.REQUIRED | {
            k
            for k, v in (
                ("resume", r.resume_id),
                ("schema", r.schema),
                ("web", r.web),
                ("usage", self.cfg.api_budget_cents),
            )
            if v
        }
        if missing := required.difference(p.capabilities):
            return "missing capabilities: " + ", ".join(sorted(missing))
        spent = api.spent_until(self.logdir / "dirs" / f".spent-{p.name}", self._readings.now, None)
        return "profile quota cooldown" if spent else ""

    def probe(self, p: routing.Candidate, request: routing.Request) -> None:
        if p.value in self._probed:
            return
        self._probed.add(p.value)
        if isinstance(p, profiles.Profile) or p is routing.Provider.API:
            reason = self._paid_reason(p, request)
            if reason:
                self._readings = replace(self._readings, blocked={**self._readings.blocked, p.value: reason})
                return
        if isinstance(p, profiles.Profile):
            return
        match p:
            case routing.Provider.CODEX:
                self._readings = replace(self._readings, codex=self._codex(request))
            case routing.Provider.AGY:
                self._readings = replace(self._readings, agy=self._agy(request))
            case routing.Provider.API:
                if not self._readings.claude_installed:
                    return
                self.api_key = api.key(self.cfg)
                reading = api.reading(
                    self.logdir,
                    self.api_key,
                    self._readings.now,
                    probe=not self.dry and self.cfg.api_budget_cents is None and self.cfg.daily_budget is None,
                )
                self._readings = replace(self._readings, api=reading)
            case routing.Provider.CLAUDE:
                pass

    def _codex(self, request: routing.Request) -> routing.CodexReading:
        installed = codex.installed()
        if routing.codex_precheck(request, installed=installed):
            return routing.CodexReading(installed=installed, max_used=self.codex_max)
        lim = codex.limits(self.logdir, cached=self.dry)
        self.codex_limits = lim
        if lim is not None and not request.resume_id:
            used = max(lim.five, lim.five if lim.week is None else lim.week)
            if int(used) < self.codex_max:
                self.codex_models = self.catalog(lim.plan)
        return codex.reading(
            self.cfg, is_installed=installed, lim=lim, models=self.codex_models, max_used=self.codex_max
        )

    def catalog(self, plan: str) -> contract.CodexModels | None:
        self.catalog_read = True
        return codex.catalog(self.logdir, plan, cached=self.dry)

    def _agy(self, request: routing.Request) -> routing.AgyReading:
        request = replace(request, level=request.levels[-1], floor=0)  # the level agy would end up at
        installed = agy.installed()
        reading = agy.reading(self.cfg, is_installed=installed, five=None, week=None)
        if routing.agy_precheck(
            request, installed=installed, sandbox_exec=reading.sandbox_exec, network=reading.network
        ):
            return reading
        ah = agy.home_dir(self.cfg, self.home)
        if not self.dry:
            agy.make_home(ah, self.home)
        self.agy_home = ah
        five, week = agy.quota(self.logdir, ah, cached=self.dry)
        self.agy_quota = (five, week)
        return replace(reading, five_left=five, week_left=week)

    def route(self, request: routing.Request, *, resolve_key: bool = False) -> routing.Decision | routing.NoProvider:
        """routing.choose, probing each candidate only once routing gets to it."""
        for p in routing.candidates(request):
            self.probe(p, request)
            found = routing.choose(request, self._readings)
            if not isinstance(found, routing.Decision) or found.provider != p:
                continue
            if resolve_key and isinstance(p, profiles.Profile):
                self.api_key = p.secret()
                if not self.api_key or not self.api_key.isprintable():
                    self._readings = replace(
                        self._readings, blocked={**self._readings.blocked, p.name: "missing or invalid profile key"}
                    )
                    continue
            return found
        return routing.choose(request, self._readings)
