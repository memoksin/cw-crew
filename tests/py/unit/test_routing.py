from __future__ import annotations

from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cwcrew.failure import Failure
from cwcrew.profiles import Profile
from cwcrew.routing import (
    HANDOFF,
    AgyReading,
    ApiReading,
    Candidate,
    ClaudeModels,
    CodexLimits,
    CodexModelInfo,
    CodexReading,
    Decision,
    NoProvider,
    Provider,
    Readings,
    Request,
    Role,
    RoutingError,
    SessionKind,
    Stop,
    choose,
    next_after,
    parse_priority,
)

ALL = (Provider.AGY, Provider.CODEX, Provider.API, Provider.CLAUDE)


def good_readings(**kw: object) -> Readings:
    base = Readings(
        codex=CodexReading(installed=True, limits=CodexLimits(five=10, week=20, plan="plus")),
        agy=AgyReading(installed=True, sandbox_exec=True, five_left=90, week_left=90),
        api=ApiReading(key_present=True),
    )
    return replace(base, **kw)


def req(**kw: object) -> Request:
    base = Request(role=Role.CODER, level=2, priority=ALL)
    return replace(base, **kw)


def skips(d: Decision | NoProvider) -> dict[Candidate, str]:
    return {s.provider: s.reason for s in d.skipped}


def decided(d: Decision | NoProvider) -> Decision:
    assert isinstance(d, Decision)
    return d


def test_first_available_wins_and_models_map_by_level() -> None:
    d = decided(choose(req(priority=(Provider.CODEX, Provider.CLAUDE)), good_readings()))
    assert (d.provider, d.model) == (Provider.CODEX, "codex/gpt-6.2-sol")
    d = decided(choose(req(priority=(Provider.CODEX,), level=1), good_readings()))
    assert d.model == "codex/gpt-6-luna"
    d = decided(choose(req(priority=(Provider.CODEX,), level=3), good_readings()))
    assert d.model == "codex/gpt-6.3-astra"


@pytest.mark.parametrize(
    ("role", "level", "model"),
    [
        (Role.SCOUT, 1, "haiku"),
        (Role.CODER, 1, "haiku"),
        (Role.REVIEWER, 1, "haiku"),
        (Role.SCOUT, 2, "sonnet"),
        (Role.CODER, 2, "sonnet"),
        (Role.REVIEWER, 2, "sonnet"),
        (Role.SCOUT, 3, "opus"),
        (Role.CODER, 3, "opus"),
    ],
)
def test_claude_model_by_role_and_level(role: Role, level: int, model: str) -> None:
    d = decided(choose(req(role=role, level=level, priority=(Provider.CLAUDE,)), good_readings()))
    assert d.model == model


def test_claude_model_overrides() -> None:
    r = good_readings(claude=ClaudeModels(scout="h2", coder="c2", reviewer="r2"))
    assert decided(choose(req(role=Role.SCOUT, level=1, priority=(Provider.API,)), r)).model == "h2"
    assert decided(choose(req(role=Role.CODER, priority=(Provider.API,)), r)).model == "c2"
    assert decided(choose(req(role=Role.REVIEWER, priority=(Provider.API,)), r)).model == "r2"
    assert decided(choose(req(role=Role.REVIEWER, level=3, priority=(Provider.API,)), r)).model == "opus"


def test_codex_limit_reason_and_threshold() -> None:
    r = good_readings(codex=CodexReading(installed=True, limits=CodexLimits(five=100, week=3, plan="plus")))
    d = decided(choose(req(priority=(Provider.CODEX, Provider.API)), r))
    assert d.provider is Provider.API
    assert skips(d) == {Provider.CODEX: "Codex limit at 100% used"}
    r99 = good_readings(codex=CodexReading(installed=True, limits=CodexLimits(five=99.9, week=3, plan="plus")))
    assert decided(choose(req(priority=(Provider.CODEX,)), r99)).provider is Provider.CODEX


def test_codex_limit_uses_the_week_when_higher_and_custom_max() -> None:
    r = good_readings(codex=CodexReading(installed=True, limits=CodexLimits(five=1, week=42.5, plan="p"), max_used=40))
    assert skips(choose(req(priority=(Provider.CODEX,)), r)) == {Provider.CODEX: "Codex limit at 42.5% used"}


def test_codex_reasons() -> None:
    p = (Provider.CODEX,)
    assert skips(choose(req(priority=p, grants=True), good_readings())) == {
        Provider.CODEX: "-a grants need a Claude tier"
    }
    r = good_readings(codex=CodexReading(installed=False))
    assert skips(choose(req(priority=p), r)) == {Provider.CODEX: "codex not on PATH"}
    r = good_readings(codex=CodexReading(installed=True, limits=None))
    assert skips(choose(req(priority=p), r)) == {Provider.CODEX: "no Codex limit reading (signed in? codex login)"}


def test_codex_catalog_picks_newest_listed_and_pins_win() -> None:
    cat = (
        CodexModelInfo("gpt-6.2-sol", listed=True),
        CodexModelInfo("gpt-6.10-sol", listed=True),
        CodexModelInfo("gpt-7-sol", listed=False),
        CodexModelInfo("gpt-6.9-sol-mini", listed=True),
    )
    lim = CodexLimits(five=1, week=1, plan="pro")
    r = good_readings(codex=CodexReading(installed=True, limits=lim, catalog=cat))
    assert decided(choose(req(priority=(Provider.CODEX,)), r)).model == "codex/gpt-6.10-sol"
    r = good_readings(codex=CodexReading(installed=True, limits=lim, catalog=cat, pins=(("sol", "mine"),)))
    assert decided(choose(req(priority=(Provider.CODEX,)), r)).model == "codex/mine"


def test_codex_catalog_without_the_family_skips_with_plan() -> None:
    cat = (CodexModelInfo("gpt-6-luna", listed=True),)
    lim = CodexLimits(five=1, week=1, plan="free")
    r = good_readings(codex=CodexReading(installed=True, limits=lim, catalog=cat))
    assert skips(choose(req(priority=(Provider.CODEX,)), r)) == {
        Provider.CODEX: "no Codex sol model on this plan (free)"
    }
    lim = CodexLimits(five=1, week=1, plan="")
    r = good_readings(codex=CodexReading(installed=True, limits=lim, catalog=cat))
    assert skips(choose(req(priority=(Provider.CODEX,)), r)) == {
        Provider.CODEX: "no Codex sol model on this plan (unknown)"
    }
    assert decided(choose(req(priority=(Provider.CODEX,), level=1), r)).model == "codex/gpt-6-luna"


def test_codex_resume_rules() -> None:
    p = (Provider.CODEX, Provider.CLAUDE)
    r = req(priority=p, resume_id="s1", resume_kind=SessionKind.CLAUDE)
    d = decided(choose(r, good_readings()))
    assert d.provider is Provider.CLAUDE
    assert skips(d) == {Provider.CODEX: "session s1 is not a Codex session"}
    r = req(priority=(Provider.CLAUDE,), resume_id="s2", resume_kind=SessionKind.CODEX, resume_model="gpt-x-sol")
    d = decided(choose(r, good_readings()))
    assert (d.provider, d.model) == (Provider.CODEX, "codex/gpt-x-sol")


def test_agy_reasons_in_bash_order() -> None:
    p = (Provider.AGY,)
    a = good_readings().agy
    assert skips(choose(req(priority=p, role=Role.REVIEWER), good_readings())) == {
        Provider.AGY: "agy runs scouts and coders only"
    }
    assert skips(choose(req(priority=p, level=3), good_readings())) == {
        Provider.AGY: "agy (Gemini Hydrogen) is level 2"
    }
    assert skips(choose(req(priority=p, grants=True), good_readings())) == {
        Provider.AGY: "-a grants need a Claude tier"
    }
    assert skips(choose(req(priority=p, schema=True), good_readings())) == {Provider.AGY: "-S needs another provider"}
    r = good_readings(agy=replace(a, sandbox_exec=False))
    assert skips(choose(req(priority=p), r)) == {Provider.AGY: "agy runs only inside sandbox-exec (macOS)"}
    r = good_readings(agy=replace(a, installed=False))
    assert skips(choose(req(priority=p), r)) == {Provider.AGY: "agy not on PATH"}
    r = good_readings(agy=replace(a, five_left=None, week_left=None))
    assert skips(choose(req(priority=p), r)) == {Provider.AGY: "no agy quota reading (signed in? run agy once)"}
    # reviewer wins over level 3; level 3 wins over grants
    assert skips(choose(req(priority=p, role=Role.REVIEWER, level=3, grants=True), good_readings())) == {
        Provider.AGY: "agy runs scouts and coders only"
    }


def test_agy_quota_and_model_and_resume() -> None:
    p = (Provider.AGY,)
    a = good_readings().agy
    r = good_readings(agy=replace(a, five_left=90, week_left=1))
    assert skips(choose(req(priority=p), r)) == {Provider.AGY: "Gemini quota at 90% (5h) / 1% (week) left"}
    r = good_readings(agy=replace(a, five_left=None, week_left=1))
    assert skips(choose(req(priority=p), r)) == {Provider.AGY: "Gemini quota at ?% (5h) / 1% (week) left"}
    r = good_readings(agy=replace(a, five_left=2, week_left=None))
    d = decided(choose(req(priority=p), r))
    assert d.model == "agy/gemini-4-hydrogen"
    r = good_readings(agy=replace(a, model="g-x"))
    assert decided(choose(req(priority=p, role=Role.SCOUT, level=1), r)).model == "agy/g-x"
    rq = req(priority=(Provider.CLAUDE, Provider.AGY), resume_id="s9", resume_kind=SessionKind.CLAUDE)
    d = decided(choose(replace(rq, priority=(Provider.AGY, Provider.CLAUDE)), good_readings()))
    assert skips(d) == {Provider.AGY: "session s9 is not an agy session"}


def test_api_reasons() -> None:
    p = (Provider.API, Provider.CLAUDE)
    r = good_readings(api=ApiReading(key_present=False))
    d = decided(choose(req(priority=p), r))
    assert d.provider is Provider.CLAUDE
    assert skips(d) == {Provider.API: "no API key"}
    r = good_readings(api=ApiReading(key_present=True, spent_until=200), now=100)
    assert skips(choose(req(priority=p), r)) == {Provider.API: "API credit spent"}
    r = good_readings(api=ApiReading(key_present=True, spent_until=100), now=100)
    assert decided(choose(req(priority=p), r)).provider is Provider.API


def test_no_provider_lists_every_reason_in_bash_text() -> None:
    r = good_readings(codex=CodexReading(installed=False), api=ApiReading(key_present=False))
    n = choose(req(priority=(Provider.CODEX, Provider.API)), r)
    assert isinstance(n, NoProvider)
    assert n.message == "skipped codex: codex not on PATH; skipped api: no API key"


def test_decision_describe_matches_the_provider_line() -> None:
    r = good_readings(codex=CodexReading(installed=True, limits=CodexLimits(five=100, week=0, plan="")))
    d = decided(choose(req(priority=(Provider.CODEX, Provider.API)), r))
    assert d.describe() == "provider=api (skipped codex: Codex limit at 100% used)"
    d = decided(choose(req(priority=(Provider.CLAUDE,)), r))
    assert d.describe() == "provider=claude"


def test_forced_overrides_priority_and_reports_reason() -> None:
    r = good_readings(codex=CodexReading(installed=False))
    n = choose(req(forced=Provider.CODEX), r)
    assert isinstance(n, NoProvider)
    assert n.message == "skipped codex: codex not on PATH"
    assert decided(choose(req(forced=Provider.CLAUDE), r)).provider is Provider.CLAUDE


def test_empty_candidate_list_and_all_in_skip() -> None:
    n = choose(req(priority=(Provider.CLAUDE,), skip=(Provider.CLAUDE,)), good_readings())
    assert isinstance(n, NoProvider)
    assert n.message == "no provider left"


def test_resume_pins_the_provider() -> None:
    c = req(resume_id="a", resume_kind=SessionKind.CODEX, resume_model="m")
    assert decided(choose(c, good_readings())).provider is Provider.CODEX
    a = req(resume_id="a", resume_kind=SessionKind.AGY)
    assert decided(choose(a, good_readings())).provider is Provider.AGY
    n = choose(replace(c, forced=Provider.CLAUDE), good_readings())
    assert isinstance(n, NoProvider)
    assert n.message == "a Codex session cannot resume on claude: rerun it fresh"
    n = choose(replace(a, forced=Provider.API), good_readings())
    assert isinstance(n, NoProvider)
    assert n.message == "an agy session cannot resume on api: rerun it fresh"
    assert decided(choose(replace(a, forced=Provider.AGY), good_readings())).provider is Provider.AGY


def test_skip_set_resumes_after_the_last_skipped_provider() -> None:
    d = decided(choose(req(skip=(Provider.CODEX,)), good_readings()))
    # window starts after codex: agy (before codex) is not tried again
    assert d.provider is Provider.API
    assert d.skipped == ()
    d = decided(choose(req(skip=(Provider.AGY, Provider.API)), good_readings()))
    assert d.provider is Provider.CLAUDE


def test_request_validation() -> None:
    with pytest.raises(RoutingError, match="level"):
        _ = Request(role=Role.CODER, level=4, priority=ALL)
    with pytest.raises(RoutingError, match="empty provider list"):
        _ = Request(role=Role.CODER, level=2, priority=())


def test_parse_priority() -> None:
    assert parse_priority("agy:codex:api:claude") == ALL
    with pytest.raises(RoutingError, match="unknown provider: gpt"):
        _ = parse_priority("claude:gpt")
    with pytest.raises(RoutingError, match="empty provider name"):
        _ = parse_priority("claude:")
    with pytest.raises(RoutingError, match="empty provider list"):
        _ = parse_priority("")


# next_after


def test_limit_on_claude_hops_and_resumes_the_session() -> None:
    d = decided(choose(req(priority=(Provider.API, Provider.CLAUDE)), good_readings()))
    r = next_after(d, Failure.LIMIT, session_id="sid1")
    assert isinstance(r, Decision)
    assert r.provider is Provider.CLAUDE
    assert r.request.resume_id == "sid1"
    assert r.request.resume_kind is SessionKind.CLAUDE
    assert r.request.skip == (Provider.API,)


def test_limit_without_session_starts_fresh() -> None:
    d = decided(choose(req(priority=(Provider.API, Provider.CLAUDE)), good_readings()))
    r = next_after(d, Failure.LIMIT)
    assert isinstance(r, Decision)
    assert r.request.resume_kind is SessionKind.NONE


def test_codex_and_agy_hop_fresh_on_limit_and_model() -> None:
    for f in (Failure.LIMIT, Failure.MODEL):
        d = decided(choose(req(priority=(Provider.CODEX, Provider.CLAUDE)), good_readings()))
        r = next_after(d, f, session_id="x")
        assert isinstance(r, Decision)
        assert r.provider is Provider.CLAUDE
        assert r.request.resume_kind is SessionKind.NONE
        assert r.request.resume_id == ""
        d = decided(choose(req(priority=(Provider.AGY, Provider.CLAUDE)), good_readings()))
        r = next_after(d, f)
        assert isinstance(r, Decision)
        assert r.provider is Provider.CLAUDE


def test_codex_hop_blocked_by_edits_or_resume() -> None:
    d = decided(choose(req(priority=(Provider.CODEX, Provider.CLAUDE)), good_readings()))
    s = next_after(d, Failure.LIMIT, tree_changed=True)
    assert s == Stop(Failure.LIMIT, f"codex stopped (usage_limit) with file changes; not rerunning. {HANDOFF}")
    s = next_after(d, Failure.MODEL, tree_changed=True)
    assert isinstance(s, Stop)
    assert "codex stopped (model_unavailable) with file changes" in s.message
    sc = decided(choose(req(role=Role.SCOUT, priority=(Provider.CODEX, Provider.CLAUDE)), good_readings()))
    assert isinstance(next_after(sc, Failure.LIMIT, tree_changed=True), Decision)
    dr = decided(
        choose(
            req(priority=(Provider.CODEX, Provider.CLAUDE), resume_id="c", resume_kind=SessionKind.CODEX),
            good_readings(),
        )
    )
    s = next_after(dr, Failure.LIMIT)
    assert isinstance(s, Stop)
    assert s.message == ""


def test_claude_family_stops_on_model_auth_refusal_unknown() -> None:
    d = decided(choose(req(priority=(Provider.API, Provider.CLAUDE)), good_readings()))
    s = next_after(d, Failure.MODEL)
    assert isinstance(s, Stop)
    assert s.failure is Failure.MODEL
    assert s.message.startswith("api cannot use model sonnet; check the CW_*_MODEL settings; not falling back. ")
    assert "-P" in s.message
    for f in (Failure.AUTH, Failure.REFUSAL, Failure.UNKNOWN):
        s = next_after(d, f)
        assert isinstance(s, Stop)
        assert s.message.startswith(f"api failed ({f.value}); not falling back. ")


def test_none_and_turns_are_not_hops() -> None:
    d = decided(choose(req(priority=(Provider.API, Provider.CLAUDE)), good_readings()))
    for f in (Failure.NONE, Failure.TURNS):
        assert next_after(d, f) == Stop(f, "")


def test_hop_with_nothing_left_stops_with_the_reasons() -> None:
    d = decided(choose(req(priority=(Provider.CLAUDE,)), good_readings()))
    s = next_after(d, Failure.LIMIT, session_id="s")
    assert isinstance(s, Stop)
    assert s.message == "no provider left"


def test_repeated_dry_providers_walk_the_whole_list() -> None:
    d: Decision | Stop = decided(choose(req(priority=ALL), good_readings()))
    seen = [d.provider]
    while isinstance(d, Decision):
        d = next_after(d, Failure.LIMIT, session_id="s")
        if isinstance(d, Decision):
            seen.append(d.provider)
    assert seen == [Provider.AGY, Provider.CODEX, Provider.API, Provider.CLAUDE]


# properties

providers_st = st.permutations(ALL).map(tuple)
pct = st.one_of(st.none(), st.floats(0, 100, allow_nan=False))


@st.composite
def readings_st(draw: st.DrawFn) -> Readings:
    lim = draw(
        st.one_of(
            st.none(), st.builds(CodexLimits, five=st.floats(0, 100), week=st.floats(0, 100), plan=st.text(max_size=3))
        )
    )
    return Readings(
        codex=CodexReading(installed=draw(st.booleans()), limits=lim),
        agy=AgyReading(
            installed=draw(st.booleans()),
            sandbox_exec=draw(st.booleans()),
            five_left=draw(pct),
            week_left=draw(pct),
        ),
        api=ApiReading(key_present=draw(st.booleans()), spent_until=draw(st.one_of(st.none(), st.floats(0, 200)))),
        now=draw(st.floats(0, 200)),
    )


@st.composite
def request_st(draw: st.DrawFn) -> Request:
    order = draw(providers_st)
    n = draw(st.integers(1, 4))
    return Request(
        role=draw(st.sampled_from(Role)),
        level=draw(st.integers(1, 3)),
        priority=order[:n],
        grants=draw(st.booleans()),
        schema=draw(st.booleans()),
        skip=tuple(draw(st.lists(st.sampled_from(ALL), max_size=3, unique=True))),
    )


@given(request_st(), readings_st())
def test_property_choice_is_available_deterministic_and_reasons_cover_the_prefix(r: Request, rd: Readings) -> None:
    out = choose(r, rd)
    assert choose(r, rd) == out
    skipped = [s.provider for s in out.skipped]
    assert len(set(skipped)) == len(skipped)
    assert all(s.reason for s in out.skipped)
    last = r.skip[-1] if r.skip else None
    window = list(r.priority)
    start = window.index(last) + 1 if last is not None and last in window else 0
    cands = [p for p in window[start:] if p not in r.skip]
    if isinstance(out, Decision):
        assert out.provider in cands
        assert skipped == cands[: cands.index(out.provider)]
        assert out.provider not in skipped
        assert out.model
        again = choose(replace(r, priority=(out.provider,), skip=()), rd)
        assert isinstance(again, Decision)
        assert again.provider is out.provider
    else:
        assert skipped == cands


@given(request_st(), readings_st(), st.sampled_from(Failure))
def test_property_next_after_never_repeats_a_provider(r: Request, rd: Readings, f: Failure) -> None:
    d = choose(r, rd)
    if not isinstance(d, Decision):
        return
    n = next_after(d, f, session_id="s")
    if isinstance(n, Decision):
        assert n.provider is not d.provider
        assert d.provider in n.request.skip
        assert f in (Failure.LIMIT, Failure.MODEL)
    else:
        assert n.failure is f


@given(st.lists(st.sampled_from(ALL), min_size=1, max_size=4))
def test_property_parse_priority_round_trip(ps: list[Provider]) -> None:
    assert parse_priority(":".join(ps)) == tuple(ps)


STRONG = req(level=3, floor=2)


def test_strong_default_drops_a_level_before_it_skips_a_provider() -> None:
    got = decided(choose(replace(STRONG, priority=(Provider.AGY, Provider.CLAUDE)), good_readings()))
    assert (got.provider, got.level) == (Provider.AGY, 2)
    assert not got.skipped
    got = decided(choose(replace(STRONG, priority=(Provider.CLAUDE,)), good_readings()))
    assert (got.model, got.level) == ("opus", 3)


def test_strong_default_keeps_codex_when_only_sol_is_listed() -> None:
    catalog = (CodexModelInfo("gpt-6.2-sol", listed=True),)
    rd = good_readings()
    rd = replace(rd, codex=replace(rd.codex, catalog=catalog))
    got = decided(choose(replace(STRONG, priority=(Provider.CODEX, Provider.CLAUDE)), rd))
    assert (got.provider, got.model, got.level) == (Provider.CODEX, "codex/gpt-6.2-sol", 2)


def test_strong_default_is_strong_again_after_a_hop() -> None:
    got = decided(choose(replace(STRONG, priority=(Provider.AGY, Provider.CLAUDE)), good_readings()))
    nxt = next_after(got, Failure.LIMIT)
    assert isinstance(nxt, Decision)
    assert (nxt.provider, nxt.model) == (Provider.CLAUDE, "opus")


def test_strong_default_takes_the_strongest_profile_model_it_may_run() -> None:
    models = {"2": "mid", "3": "top"}
    prof = Profile("p", "responses", "https://x.test", "env:K", models, (), {"mid": (1, 1, 1)}, allow_fallback=False)
    ask = replace(STRONG, priority=(prof,))
    assert decided(choose(ask, good_readings())).model == "p/top"
    assert decided(choose(ask, good_readings(need_price=True))).model == "p/mid"
    none = choose(replace(ask, floor=0), good_readings(need_price=True))
    assert [k.reason for k in none.skipped] == ["unknown model price"]


def test_floor_above_the_level_is_rejected() -> None:
    with pytest.raises(RoutingError):
        _ = req(level=1, floor=2)
