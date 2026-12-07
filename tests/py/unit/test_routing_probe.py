"""routing helpers the lazy prober uses: candidates, the pre-probe checks, the public hop request."""

from __future__ import annotations

from cwcrew.routing import (
    Decision,
    Provider,
    Readings,
    Request,
    Role,
    SessionKind,
    agy_precheck,
    candidates,
    codex_precheck,
    hop_request,
)

ALL = (Provider.AGY, Provider.CODEX, Provider.API, Provider.CLAUDE)


def req(**kw: object) -> Request:
    base: dict[str, object] = {"role": Role.CODER, "level": 2, "priority": ALL}
    return Request(**{**base, **kw})  # pyright: ignore[reportArgumentType]


def test_candidates_follow_priority_after_the_last_skip() -> None:
    assert candidates(req()) == ALL
    assert candidates(req(skip=(Provider.AGY, Provider.CODEX))) == (Provider.API, Provider.CLAUDE)
    assert candidates(req(priority=(Provider.API, Provider.CLAUDE, Provider.API), skip=(Provider.API,))) == (
        Provider.CLAUDE,
    )


def test_candidates_forced_and_pinned_sessions() -> None:
    assert candidates(req(forced=Provider.CLAUDE)) == (Provider.CLAUDE,)
    assert candidates(req(resume_id="s", resume_kind=SessionKind.CODEX)) == (Provider.CODEX,)
    assert candidates(req(resume_id="s", resume_kind=SessionKind.AGY)) == (Provider.AGY,)
    assert candidates(req(resume_id="s", resume_kind=SessionKind.CODEX, forced=Provider.API)) == ()


def test_codex_precheck_order() -> None:
    assert codex_precheck(req(grants=True), installed=False) == "-a grants need a Claude tier"
    assert codex_precheck(req(), installed=False) == "codex not on PATH"
    claude = req(resume_id="s1", resume_kind=SessionKind.CLAUDE)
    assert codex_precheck(claude, installed=True) == "session s1 is not a Codex session"
    assert codex_precheck(req(), installed=True) == ""


def test_agy_precheck_order() -> None:
    assert agy_precheck(req(role=Role.REVIEWER), installed=True, sandbox_exec=True) == "agy runs scouts and coders only"
    assert agy_precheck(req(level=3), installed=True, sandbox_exec=True) == "agy (Gemini Hydrogen) is level 2"
    assert agy_precheck(req(schema=True), installed=True, sandbox_exec=True) == "-S needs another provider"
    assert agy_precheck(req(), installed=True, sandbox_exec=False) == "agy runs only inside sandbox-exec (macOS)"
    assert agy_precheck(req(), installed=False, sandbox_exec=True) == "agy not on PATH"
    assert agy_precheck(req(), installed=True, sandbox_exec=True) == ""


def test_hop_request_resumes_claude_and_restarts_codex() -> None:
    r = req()
    claude = hop_request(Decision(Provider.API, "sonnet", (), r, Readings()), "sid-1")
    assert (claude.resume_id, claude.resume_kind, claude.skip) == ("sid-1", SessionKind.CLAUDE, (Provider.API,))
    cx = hop_request(Decision(Provider.CODEX, "codex/x", (), r, Readings()), "cx-1")
    assert (cx.resume_id, cx.resume_kind, cx.skip) == ("", SessionKind.NONE, (Provider.CODEX,))
