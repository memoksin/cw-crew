"""Run cw again as a child (provider hop, Codex fallback, auto-continue, escalation): `python -m cwcrew cw`."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace
from typing import TYPE_CHECKING, Final

from cwcrew import platform, routing, selfcall
from cwcrew.failure import Failure

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from cwcrew.contract import RunResult
    from cwcrew.providers.probe import Prober

DRY_SUBTYPES: Final = ("usage_limit", "context_limit", "model_unavailable")
_DRY: Final = {Failure.LIMIT: "usage_limit", Failure.MODEL: "model_unavailable"}


def again(args: Sequence[str], stdin_text: str, env_updates: Mapping[str, str]) -> int:
    """cw with args and the given stdin; its stdout/stderr are ours, its exit code becomes ours."""
    _ = sys.stdout.flush()
    _ = sys.stderr.flush()
    done = subprocess.run(  # noqa: S603 - this interpreter running this package
        selfcall.argv("cw", *args),
        input=stdin_text + "\n",
        text=True,
        encoding="utf-8",
        env=selfcall.env({**os.environ, **env_updates}),
        check=False,
    )
    return platform.signal_exit_code(done.returncode)


def skip_list(current: str, provider: str) -> str:
    """CW_SKIP after this provider ran dry: the earlier ones, then it."""
    return f"{current}:{provider}" if current else provider


def parse_skip(text: str) -> tuple[routing.Provider, ...]:
    return tuple(routing.Provider(p) for p in text.split(":") if p in tuple(routing.Provider))


def dry_subtype(provider: routing.Provider, failure: Failure, run: RunResult | None) -> str:
    """The subtype a run that ran dry gets: Codex keeps its own (context_limit too); others usage/model."""
    if provider is routing.Provider.CODEX:
        sub = run.subtype if run is not None else ""
        return sub if sub in DRY_SUBTYPES else ""
    return _DRY.get(failure, "")


def can_hop(prober: Prober, decision: routing.Decision, failure: Failure, *, session_id: str, unchanged: bool) -> bool:
    """routing.next_after, with the providers the hop would try probed first (in order, up to the one it picks)."""
    _ = prober.route(routing.hop_request(decision, session_id))
    step = routing.next_after(
        replace(decision, readings=prober.readings), failure, session_id=session_id, tree_changed=not unchanged
    )
    return isinstance(step, routing.Decision)
