from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import TypeAlias, TypeVar

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cwcrew import contract as c

# ruff: noqa: PLR2004

FIXTURES = Path(__file__).resolve().parents[3] / "contract" / "fixtures"
SID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def fx(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# --- golden fixtures ------------------------------------------------------------------------------------------------

Pair: TypeAlias = Callable[[str], tuple[object, str, object]]
T = TypeVar("T")


def _pair(parse: Callable[[str], T], ser: Callable[[T], str]) -> Pair:
    def go(text: str) -> tuple[object, str, object]:
        value = parse(text)
        out = ser(value)
        return value, out, parse(out)

    return go


# name -> (parse, serialize, byte-canonical). Not canonical:
#   ask.question.txt: the writer (bin/cw:814) stores the bare question; the fixture carries a "QUESTION: " prefix.
#   events.codex.jsonl: codex `result` puts cin,nin before out; the claude/agy order (out first) is canonical.
#   result.*.json: key order differs per provider (and the limit rewrite appends is_error); equal as JSON.
GOLDEN: dict[str, tuple[Pair, bool]] = {
    "accept.txt": (_pair(c.parse_text, c.serialize_text), True),
    "agy-usage.tsv": (_pair(c.parse_agy_usage, c.serialize_agy_usage), True),
    "ask.permission.txt": (_pair(c.parse_ask, c.serialize_ask), True),
    "ask.question.txt": (_pair(c.parse_ask, c.serialize_ask), False),
    "codex-limits.json": (_pair(c.parse_codex_limits, c.serialize_codex_limits), True),
    "codex-models.json": (_pair(c.parse_codex_models, c.serialize_codex_models), True),
    "codex-models.plan.txt": (_pair(c.parse_one_line, c.serialize_one_line), True),
    "dirs.lead-session.txt": (_pair(c.parse_lead, c.serialize_lead), True),
    "dirs.sid.agy.txt": (_pair(c.parse_one_line, c.serialize_one_line), True),
    "dirs.sid.codex.txt": (_pair(c.parse_one_line, c.serialize_one_line), True),
    "dirs.sid.txt": (_pair(c.parse_one_line, c.serialize_one_line), True),
    "done.txt": (_pair(c.parse_done, c.serialize_done), True),
    "err.fleet.txt": (_pair(c.parse_err, c.serialize_err), True),
    "events.agy.jsonl": (_pair(c.parse_events, c.serialize_events), True),
    "events.claude.jsonl": (_pair(c.parse_events, c.serialize_events), True),
    "events.codex.jsonl": (_pair(c.parse_events, c.serialize_events), False),
    "fleet.NAME.out": (_pair(c.parse_text, c.serialize_text), True),
    "fleet.NAME.pid": (_pair(c.parse_pid, c.serialize_pid), True),
    "fleet.NAME.rv.log": (_pair(c.parse_err, c.serialize_err), True),
    "fleet.NAME.rv.out": (_pair(c.parse_text, c.serialize_text), True),
    "fleet.NAME.rv.pid": (_pair(c.parse_pid, c.serialize_pid), True),
    "fleet.NAME.seen": (_pair(c.parse_marker, c.serialize_marker), True),
    "fleet.NAME.task": (_pair(c.parse_text, c.serialize_text), True),
    "hb.txt": (_pair(c.parse_marker, c.serialize_marker), True),
    "live.marker": (_pair(c.parse_marker, c.serialize_marker), True),
    "meta.coder.agy.json": (_pair(c.parse_meta, c.serialize_meta), True),
    "meta.coder.json": (_pair(c.parse_meta, c.serialize_meta), True),
    "meta.jev.json": (_pair(c.parse_meta, c.serialize_meta), True),
    "meta.resume.json": (_pair(c.parse_meta, c.serialize_meta), True),
    "meta.scout.codex.json": (_pair(c.parse_meta, c.serialize_meta), True),
    "metaline.txt": (_pair(c.parse_err, c.serialize_err), True),
    "result.claude.json": (_pair(c.parse_result, c.serialize_result), False),
    "result.codex.json": (_pair(c.parse_result, c.serialize_result), False),
    "result.provider-limit.codex.json": (_pair(c.parse_result, c.serialize_result), False),
    "result.provider-limit.json": (_pair(c.parse_result, c.serialize_result), False),
    "verdict.json": (_pair(c.parse_verdict, c.serialize_verdict), True),
}


def test_every_fixture_has_a_golden_entry() -> None:
    assert sorted(p.name for p in FIXTURES.iterdir() if not p.name.startswith(".")) == sorted(GOLDEN)


@pytest.mark.parametrize("name", sorted(GOLDEN))
def test_fixture_parses_and_round_trips(name: str) -> None:
    go, canonical = GOLDEN[name]
    text = fx(name)
    value, out, again = go(text)
    if canonical:
        assert out == text
    elif name.endswith((".json", ".jsonl")):
        assert [json.loads(x) for x in out.splitlines()] == [json.loads(x) for x in text.splitlines()]
    assert again == value


def test_fixture_values() -> None:
    meta = c.parse_meta(fx("meta.coder.json"))
    assert (meta.name, meta.role, meta.provider, meta.start, meta.tmo) == (
        "alpha",
        c.Role.CODER,
        c.Provider.CLAUDE,
        1790000000,
        3600,
    )
    assert meta.accept is True
    assert meta.acc_tmo == 1800
    assert meta.quota is None
    quota = c.parse_meta(fx("meta.scout.codex.json")).quota
    assert quota == c.Quota(home="codex", bucket="Codex", five=93, week=None)
    assert c.parse_meta(fx("meta.jev.json")).effort_src is c.EffortSrc.JEV
    lines = c.parse_err(fx("metaline.txt"))
    first = lines[0]
    assert isinstance(first, c.MetaLine)
    assert first.accept == c.Accept(passed=True, rc=None)
    assert first.denied == 1
    assert first.seconds == 20
    third = lines[2]
    assert isinstance(third, c.MetaLine)
    assert third.accept == c.Accept(passed=False, rc=1)
    assert third.schema is True
    fourth = lines[3]
    assert isinstance(fourth, c.MetaLine)
    assert fourth.accept == c.Accept(passed=False, rc=None)
    assert fourth.rc == 142
    locked = lines[4]
    assert isinstance(locked, c.MetaLine)
    assert locked.accept == c.Accept(passed=False, locked=True)
    short = lines[6]
    assert isinstance(short, c.MetaLineShort)
    assert short.sid == "01900000-0000-7000-8000-000000000001"
    assert short.log.endswith(".err")
    assert lines[7] == c.WorktreeLine(name="alpha", dir="/work/repo-wt/alpha")
    assert lines[8] == c.AskLine(sid=SID, q="Should the default be 3 or 5?")
    assert lines[9] == c.PermLine(sid=SID, req="Bash(npm test) -- needs the network")
    assert lines[10] == c.DeniedLine(tool="Bash", tool_input='{"command":"npm test"}')
    note = c.parse_err(fx("err.fleet.txt"))[1]
    assert note == c.TurnLimitNote(seconds=900, sid=SID, left=1)
    assert c.parse_err(fx("err.fleet.txt"))[0] == c.Note(text="cw: provider=codex")


def test_result_fixture_values() -> None:
    r = c.parse_result(fx("result.claude.json"))
    assert (r.subtype, r.is_error, r.session_id, r.num_turns) == ("success", False, SID, 3)
    assert r.usage.cache_read_input_tokens == 30000
    assert r.model_usage[0].model == "claude-sonnet-5-5"
    assert r.model_usage[0].context_window == 1000000
    assert r.permission_denials == (c.Denial(tool_name="Bash", tool_input={"command": "ls /work/repo"}),)
    limit = c.parse_result(fx("result.provider-limit.json"))
    assert (limit.is_error, limit.subtype) == (True, "usage_limit")


def test_codex_limits_are_percent_used_and_convert_to_remaining() -> None:
    lim = c.parse_codex_limits(fx("codex-limits.json"))
    assert (lim.five, lim.week, lim.plan) == (7, None, "plus")
    assert lim.five_remaining() == 93
    assert lim.week_remaining() is None
    assert c.CodexLimits(five=7.9, week=40, plan="p").five_remaining() == 93  # cw truncates ${used%.*}
    assert c.CodexLimits(five=7, week=40, plan="p").week_remaining() == 60


def test_codex_models_array_and_wrapped_forms() -> None:
    wrapped = c.parse_codex_models(fx("codex-models.json"))
    assert wrapped.wrapped
    assert wrapped.models[0].slug == "gpt-6.2-sol"
    assert wrapped.models[0].context_window == 272000
    bare = c.parse_codex_models('[{"slug":"x","visibility":"hide"}]')
    assert not bare.wrapped
    assert bare.models[0].context_window is None
    assert c.serialize_codex_models(bare) == '[{"slug":"x","visibility":"hide"}]\n'


def test_agy_usage_values() -> None:
    u = c.parse_agy_usage(fx("agy-usage.tsv"))
    assert u.rows[0] == c.AgyUsageRow("Gemini Models", "Five Hour Limit Remaining", 100, "2026-09-21T17:00:00Z")
    assert u.rows[1].remaining == 97
    short = c.parse_agy_usage("Gemini Models\tFive\t5%\n")
    assert short.rows[0].reset is None
    assert c.serialize_agy_usage(short) == "Gemini Models\tFive\t5%\n"


# --- tolerated variants (reader forms) -----------------------------------------------------------------------------


def test_meta_tolerates_missing_tmo_and_old_fields() -> None:
    m = c.parse_meta('{"role":"scout","model":"sonnet","provider":"claude","start":5}')
    assert m.tmo == 3600  # register: meta.tmo ?? 3600 (mismatch 19)
    assert m.name == ""
    assert m.effort == ""


def test_meta_keeps_unknown_fields_and_unknown_effort() -> None:
    raw = fx("meta.coder.json").rstrip("\n")[:-1] + ',"effort_new":{"a":[1,null]}}'
    m = c.parse_meta(raw)
    assert m.extra == (("effort_new", {"a": [1, None]}),)
    assert c.serialize_meta(m) == raw + "\n"
    xhigh = c.parse_meta(fx("meta.coder.json").replace('"effort":"medium"', '"effort":"xhigh"'))
    assert xhigh.effort == "xhigh"  # mismatch 18: scene knows only low/medium/high


def test_meta_quota_null_and_concatenated_values_parse() -> None:
    m = c.parse_meta(fx("meta.scout.codex.json").replace('"five":93', '"five":93100'))
    assert m.quota is not None
    assert (m.quota.five, m.quota.week) == (93100, None)  # mismatch 2/3: tolerated, not repaired


def test_meta_version_field_is_optional_and_last() -> None:
    m = c.parse_meta(fx("meta.coder.json"))
    assert m.v is None
    assert '"v"' not in c.serialize_meta(m)
    stamped = c.stamp_meta(m)
    assert stamped.v == c.FORMAT_VERSION
    out = c.serialize_meta(stamped)
    assert out.rstrip("\n").endswith(f',"v":{c.FORMAT_VERSION}}}')
    assert c.parse_meta(out) == stamped
    scene_json = json.loads(out)
    assert scene_json["tmo"] == 3600  # the pane reads the same keys


def test_ask_accepts_prefixed_and_bare_question() -> None:
    bare = c.parse_ask("Should it?\n")
    assert bare == c.Ask(kind=c.AskKind.QUESTION, text="Should it?")
    assert c.parse_ask("QUESTION: Should it?\n") == bare
    assert c.serialize_ask(bare) == "Should it?\n"
    perm = c.parse_ask("PERMISSION: Bash(ls) -- why\n")
    assert perm.kind is c.AskKind.PERMISSION
    assert perm.text == "Bash(ls) -- why"
    assert perm.tool == "Bash"
    assert bare.tool is None


def test_done_bounds() -> None:
    assert c.parse_done("142\n") == c.Done(rc=142)
    assert c.parse_done("0") == c.Done(rc=0)
    assert c.serialize_done(c.Done(rc=137)) == "137\n"


def test_events_tolerate_partial_tail_and_blank_lines() -> None:
    good = '{"e":"ok","t":1}\n'
    evs = c.parse_events(good + '\n{"e":"ok","t":2}\n{"e":"err')
    assert [e.t for e in evs] == [1, 2]
    with pytest.raises(c.ContractError, match="not json"):
        _ = c.parse_events('not json\n{"e":"ok","t":1}\n')


def test_events_keep_unknown_fields_and_kinds() -> None:
    ev = c.parse_event('{"e":"tool","tool":"X","arg":"a","zzz":1,"t":3}')
    assert ev.extra == (("zzz", 1),)
    assert c.serialize_event(ev) == '{"e":"tool","tool":"X","arg":"a","t":3,"zzz":1}'
    future = c.parse_event('{"e":"future","t":3,"q":[1]}')
    assert future.kind == "future"
    assert c.serialize_event(future) == '{"e":"future","t":3,"q":[1]}'


def test_err_free_text_and_blank_lines() -> None:
    lines = c.parse_err("cw: using sonnet\n\n[cw ASK sid= q=?]\n")
    assert lines == (c.Note("cw: using sonnet"), c.AskLine(sid="", q="?"))
    assert c.serialize_err(lines) == "cw: using sonnet\n[cw ASK sid= q=?]\n"


def test_denied_line_may_contain_closing_bracket() -> None:
    line = '[cw DENIED Bash {"command":"echo ]"}]'
    parsed = c.parse_err_line(line)
    assert parsed == c.DeniedLine(tool="Bash", tool_input='{"command":"echo ]"}')
    assert c.serialize_err_line(parsed) == line


def test_meta_line_without_sid_on_short_form() -> None:
    parsed = c.parse_err_line("[cw scout codex/x rc=142 3600s log=/l/r.err]")
    assert parsed == c.MetaLineShort(role=c.Role.SCOUT, model="codex/x", rc=142, sid=None, seconds=3600, log="/l/r.err")


# --- errors ---------------------------------------------------------------------------------------------------------

BAD_META = [
    "",
    "[]",
    "not json",
    '{"role":"boss","model":"m","provider":"claude","start":1}',
    '{"role":"coder","model":"m","provider":"nope","start":1}',
    '{"role":"coder","model":"m","provider":"claude"}',
    '{"role":"coder","model":"m","provider":"claude","start":true}',
    '{"role":"coder","model":"m","provider":"claude","start":1,"web":"no"}',
    '{"role":"coder","model":"m","provider":"claude","start":1,"effort_src":"x"}',
    '{"role":"coder","model":"m","provider":"claude","start":1,"quota":[]}',
    '{"role":"coder","model":"m","provider":"claude","start":1,"quota":{"home":"a","bucket":"b","five":"x"}}',
    '{"role":"coder","model":"m","provider":"claude","start":NaN}',
]


@pytest.mark.parametrize("text", BAD_META)
def test_bad_meta_raises_with_line(text: str) -> None:
    with pytest.raises(c.ContractError) as ei:
        _ = c.parse_meta(text)
    assert ei.value.line == text.strip()
    assert repr(text.strip()) in str(ei.value)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{}",
        '{"e":"tool","t":1}',
        '{"e":"init","t":1}',
        '{"e":"result","t":1}',
        '{"e":"diff","t":1,"add":1}',
        '{"e":"accept_end","t":1,"ok":true}',
        '{"e":"ok"}',
        '{"e":"ok","t":"1"}',
        '{"e":5,"t":1}',
        '{"e":"ok","t":1,"ctx":"x"}',
        '{"e":"ok","t":1,"ok":1}',
        '{"e":"ok","t":1,"cost":"x"}',
        '{"e":"ok","t":1,"note":3}',
        "[1]",
    ],
)
def test_bad_event_raises(text: str) -> None:
    with pytest.raises(c.ContractError):
        _ = c.parse_event(text)


@pytest.mark.parametrize(
    ("parse", "text"),
    [
        (c.parse_done, ""),
        (c.parse_done, "abc\n"),
        (c.parse_done, "256\n"),
        (c.parse_done, "1\n2\n"),
        (c.parse_done, "-1\n"),
        (c.parse_pid, "x\n"),
        (c.parse_pid, ""),
        (c.parse_lead, ""),
        (c.parse_lead, "12x"),
        (c.parse_ask, ""),
        (c.parse_ask, "\n"),
        (c.parse_ask, "QUESTION:  \n"),
        (c.parse_ask, "a\nb\n"),
        (c.parse_one_line, ""),
        (c.parse_one_line, "\n"),
        (c.parse_one_line, "a\nb\n"),
        (c.parse_marker, "x"),
        (c.parse_verdict, "{}"),
        (c.parse_verdict, '{"ok":"yes"}'),
        (c.parse_verdict, "x"),
        (c.parse_codex_limits, "{}"),
        (c.parse_codex_limits, '{"five":"x","week":null,"plan":"p"}'),
        (c.parse_codex_limits, '{"five":1,"week":"x","plan":"p"}'),
        (c.parse_codex_limits, "[]"),
        (c.parse_codex_models, "5"),
        (c.parse_codex_models, "[5]"),
        (c.parse_codex_models, '{"models":5}'),
        (c.parse_codex_models, "[{}]"),
        (c.parse_codex_models, "{}"),
        (c.parse_agy_usage, "only\ttwo\n"),
        (c.parse_agy_usage, "a\tb\t5\n"),
        (c.parse_result, ""),
        (c.parse_result, '{"type":"other"}'),
        (c.parse_result, '{"type":"result","usage":5}'),
        (c.parse_result, '{"type":"result","modelUsage":5}'),
        (c.parse_result, '{"type":"result","modelUsage":{"m":5}}'),
        (c.parse_result, '{"type":"result","permission_denials":5}'),
        (c.parse_result, '{"type":"result","permission_denials":[5]}'),
        (c.parse_result, '{"type":"result","permission_denials":[{"tool_input":1}]}'),
    ],
)
def test_bad_input_raises_contract_error(parse: Callable[[str], object], text: str) -> None:
    with pytest.raises(c.ContractError):
        _ = parse(text)


@pytest.mark.parametrize(
    "line",
    [
        "[cw coder m effort=medium(default) rc=x success sid= turns=1 new_in=1 cache_r=1 out=1 denied=0 1s log=a.json]",
        "[cw boss m rc=1 1s log=a.err]",
        "[cw WT a dir=/x merge: cwwt diff|apply|rm a]",
        "[cw WT a dir=/x  merge: cwwt diff|apply|rm b]",
        "[cw ASK q=1]",
        "[cw DENIED]",
        "[cw whatever]",
    ],
)
def test_bad_cw_line_raises(line: str) -> None:
    with pytest.raises(c.ContractError) as ei:
        _ = c.parse_err_line(line)
    assert line in str(ei.value)


def test_serialize_rejects_unwritable_values() -> None:
    with pytest.raises(c.ContractError):
        _ = c.serialize_err_line(c.AskLine(sid="a b", q="x"))
    with pytest.raises(c.ContractError):
        _ = c.serialize_err_line(c.AskLine(sid="a", q="x\ny"))
    with pytest.raises(c.ContractError):
        _ = c.serialize_err_line(c.Note(text="[cw nope]"))
    with pytest.raises(c.ContractError):
        _ = c.serialize_err_line(c.Note(text="a\nb"))
    with pytest.raises(c.ContractError):
        _ = c.serialize_done(c.Done(rc=300))
    with pytest.raises(c.ContractError):
        _ = c.serialize_ask(c.Ask(kind=c.AskKind.QUESTION, text=""))
    with pytest.raises(c.ContractError):
        _ = c.serialize_one_line(c.OneLine(value="a\nb"))
    with pytest.raises(c.ContractError):
        _ = c.serialize_meta(
            c.Meta(role=c.Role.CODER, model="m", provider=c.Provider.CLAUDE, start=1, extra=(("name", 1),))
        )


# --- properties -----------------------------------------------------------------------------------------------------

text_nl = st.text(alphabet=st.characters(exclude_characters="\n", exclude_categories=("Cs",)))
word = st.text(
    alphabet=st.characters(
        exclude_characters=" \t\r\n\x0b\x0c\x1c\x1d\x1e\x1f\x85\xa0", exclude_categories=("Cs", "Z")
    ),
    min_size=1,
)
small = st.integers(min_value=0, max_value=10**12)
json_leaf = st.one_of(st.none(), st.booleans(), st.integers(-(10**9), 10**9), text_nl)
json_val = st.recursive(
    json_leaf, lambda s: st.one_of(st.lists(s, max_size=3), st.dictionaries(text_nl, s, max_size=3)), max_leaves=6
)
extras = st.dictionaries(text_nl, json_val, max_size=3)


def _extra(known: tuple[str, ...]) -> st.SearchStrategy[c.Extras]:
    return extras.map(lambda d: tuple((k, v) for k, v in d.items() if k not in known))


quota_s = st.builds(
    c.Quota,
    home=text_nl,
    bucket=text_nl,
    five=st.none() | small,
    week=st.none() | small,
    extra=_extra(c.QUOTA_KEYS),
)
meta_s = st.builds(
    c.Meta,
    role=st.sampled_from(c.Role),
    model=text_nl,
    provider=st.sampled_from(c.Provider),
    start=small,
    name=text_nl,
    session=text_nl,
    resume=text_nl,
    task=text_nl,
    tmo=small,
    web=st.booleans(),
    pid=small,
    effort=text_nl,
    effort_src=st.sampled_from(c.EffortSrc),
    effort_p=text_nl,
    effort_jev=text_nl,
    maxt=small,
    branch=text_nl,
    wt=text_nl,
    cont=st.booleans(),
    contract=st.integers(1, 3),
    quota=st.none() | quota_s,
    accept=st.booleans(),
    acc_tmo=st.none() | small,
    v=st.none() | st.integers(1, 9),
    extra=_extra(c.META_KEYS),
)


@given(meta_s)
def test_meta_round_trip(m: c.Meta) -> None:
    text = c.serialize_meta(m)
    assert text.endswith("\n")
    assert text.count("\n") == 1
    assert c.parse_meta(text) == m


opt_int = st.none() | small
opt_str = st.none() | text_nl
event_s = st.builds(
    c.Event,
    kind=st.sampled_from(["ok", "error", "denied", "text", "think", "accept", "future"]),
    t=small,
    ok=st.none() | st.booleans(),
    sub=opt_str,
    sid=opt_str,
    tool=opt_str,
    arg=opt_str,
    note=opt_str,
    ctx=opt_int,
    mid=opt_str,
    turns=opt_int,
    denied=opt_int,
    out=opt_int,
    cost=st.none() | st.floats(min_value=0, max_value=1e6, allow_nan=False) | small,
    cin=opt_int,
    nin=opt_int,
    win=opt_int,
    add=opt_int,
    del_=opt_int,
    files=opt_int,
    rc=opt_int,
    extra=_extra(c.EVENT_KEYS),
)
required_event_s = st.one_of(
    st.builds(c.Event, kind=st.just("init"), t=small, sid=text_nl, win=opt_int),
    st.builds(
        c.Event, kind=st.just("tool"), t=small, tool=text_nl, arg=text_nl, note=opt_str, ctx=opt_int, mid=opt_str
    ),
    st.builds(
        c.Event, kind=st.just("result"), t=small, ok=st.booleans(), sub=text_nl, out=opt_int, cin=opt_int, nin=opt_int
    ),
    st.builds(c.Event, kind=st.just("diff"), t=small, add=small, del_=small, files=small),
    st.builds(c.Event, kind=st.just("accept_end"), t=small, ok=st.booleans(), rc=small),
)


@given(st.one_of(event_s, required_event_s))
def test_event_round_trip(ev: c.Event) -> None:
    line = c.serialize_event(ev)
    assert "\n" not in line
    assert c.parse_event(line) == ev


@given(st.lists(st.one_of(event_s, required_event_s), max_size=6))
def test_events_file_round_trip_preserves_order(evs: list[c.Event]) -> None:
    text = c.serialize_events(tuple(evs))
    assert c.parse_events(text) == tuple(evs)


@given(
    st.sampled_from(c.AskKind),
    text_nl.filter(lambda s: s.strip() == s and s != "" and not s.startswith(("QUESTION:", "PERMISSION:"))),
)
def test_ask_round_trip(kind: c.AskKind, text: str) -> None:
    ask = c.Ask(kind=kind, text=text)
    assert c.parse_ask(c.serialize_ask(ask)) == ask


@given(st.integers(0, 255))
def test_done_round_trip(rc: int) -> None:
    assert c.parse_done(c.serialize_done(c.Done(rc=rc))) == c.Done(rc=rc)


@given(small)
def test_pid_and_lead_round_trip(n: int) -> None:
    assert c.parse_pid(c.serialize_pid(c.Pid(n))) == c.Pid(n)
    assert c.parse_lead(c.serialize_lead(c.Lead(epoch_ms=n))) == c.Lead(epoch_ms=n)


@given(text_nl.filter(bool))
def test_one_line_round_trip(v: str) -> None:
    assert c.parse_one_line(c.serialize_one_line(c.OneLine(v))) == c.OneLine(v)


@given(st.text(alphabet=st.characters(exclude_categories=("Cs",))))
def test_text_round_trip(v: str) -> None:
    assert c.parse_text(c.serialize_text(c.TextFile(v))) == c.TextFile(v)


@given(st.booleans(), small)
def test_verdict_round_trip(ok: bool, t: int) -> None:  # noqa: FBT001
    v = c.Verdict(ok=ok, note="n", t=t)
    assert c.parse_verdict(c.serialize_verdict(v)) == v


num = st.integers(0, 100) | st.floats(0, 100, allow_nan=False)


@given(num, st.none() | num, text_nl)
def test_codex_limits_round_trip(five: float, week: float | None, plan: str) -> None:
    lim = c.CodexLimits(five=five, week=week, plan=plan)
    assert c.parse_codex_limits(c.serialize_codex_limits(lim)) == lim


model_s = st.builds(
    c.CodexModel,
    slug=text_nl,
    visibility=opt_str,
    context_window=opt_int,
    effective_context_window_percent=opt_int,
    extra=_extra(c.CODEX_MODEL_KEYS),
)


@given(st.lists(model_s, max_size=3), st.booleans())
def test_codex_models_round_trip(models: list[c.CodexModel], wrapped: bool) -> None:  # noqa: FBT001
    m = c.CodexModels(models=tuple(models), wrapped=wrapped)
    assert c.parse_codex_models(c.serialize_codex_models(m)) == m


tsv_word = st.text(alphabet=st.characters(exclude_characters="\t\n", exclude_categories=("Cs",)), min_size=1)
row_s = st.builds(
    c.AgyUsageRow, bucket=tsv_word, label=tsv_word, remaining=st.integers(0, 100), reset=st.none() | tsv_word
)


@given(st.lists(row_s, max_size=4))
def test_agy_usage_round_trip(rows: list[c.AgyUsageRow]) -> None:
    u = c.AgyUsage(rows=tuple(rows))
    assert c.parse_agy_usage(c.serialize_agy_usage(u)) == u


accept_s = (
    st.none()
    | st.builds(c.Accept, passed=st.just(value=True), rc=st.none())
    | st.builds(c.Accept, passed=st.just(value=False), rc=st.none() | small)
)
full_line_s = st.builds(
    c.MetaLine,
    role=st.sampled_from(c.Role),
    model=word,
    effort=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_", min_size=1),
    effort_src=st.sampled_from(c.EffortSrc),
    rc=small,
    sub=word,
    sid=st.text(alphabet=st.characters(exclude_categories=("Cs", "Z", "Cc")), max_size=12),
    turns=word,
    new_in=small,
    cache_r=small,
    out=small,
    denied=small,
    seconds=small,
    accept=accept_s,
    schema=st.none() | st.booleans(),
    log=text_nl.filter(bool).map(lambda s: s + ".json"),
)
short_line_s = st.builds(
    c.MetaLineShort,
    role=st.sampled_from(c.Role),
    model=word,
    rc=small,
    sid=st.none() | word,
    seconds=small,
    log=text_nl.filter(bool).map(lambda s: s + ".err"),
)
single = text_nl.filter(lambda s: "\n" not in s)
sid_s = st.text(alphabet=st.characters(exclude_categories=("Cs", "Z", "Cc")), max_size=12)
cw_line_s = st.one_of(
    full_line_s,
    short_line_s,
    st.builds(c.WorktreeLine, name=word, dir=single.filter(bool).filter(lambda s: "  merge: " not in s)),
    st.builds(c.AskLine, sid=sid_s, q=single),
    st.builds(c.PermLine, sid=sid_s, req=single),
    st.builds(c.DeniedLine, tool=word, tool_input=single),
    st.builds(c.TurnLimitNote, seconds=small, sid=word, left=small),
    st.builds(
        c.Note,
        text=single.filter(
            lambda s: s.strip() != "" and not s.startswith("[cw ") and not s.startswith("cw: turn limit")
        ),
    ),
)


@given(cw_line_s)
def test_cw_line_round_trip(line: c.ErrLine) -> None:
    text = c.serialize_err_line(line)
    assert c.parse_err_line(text) == line


@given(st.lists(cw_line_s, max_size=5))
def test_err_file_round_trip(lines: list[c.ErrLine]) -> None:
    text = c.serialize_err(tuple(lines))
    assert c.parse_err(text) == tuple(lines)


@given(extras)
def test_unknown_fields_survive_event_and_meta(d: dict[str, object]) -> None:
    known = set(c.EVENT_KEYS)
    raw = {"e": "ok", "t": 1, **{k: v for k, v in d.items() if k not in known}}
    ev = c.parse_event(json.dumps(raw))
    assert dict(ev.extra) == {k: v for k, v in raw.items() if k not in ("e", "t")}
    assert json.loads(c.serialize_event(ev)) == raw
