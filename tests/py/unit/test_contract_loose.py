from __future__ import annotations

import pytest

from cwcrew import contract as c

FULL = (
    "[cw coder m effort=high(default) rc=0 success sid=sid-1 turns=3 new_in=1 cache_r=2 out=3 denied=0 12s"
    " accept=FAIL(rc=1) log=/l/r1.json]"
)
ODD = "[cw coder claude rc=1 error_during_execution turns=1 1s log=/x.err]"


def test_result_lines_are_found_even_when_the_strict_parser_rejects_them() -> None:
    text = f"cw: note\n{ODD}\n[cw ASK sid= q=why]\n"
    assert c.is_result_line(ODD)
    assert not c.is_result_line("[cw ASK sid=a q=b]")
    assert c.last_result_line(text) == ODD
    assert c.last_result_line("nothing\n") is None
    assert c.last_role(f"{FULL}\n{ODD}\n") == "coder"
    assert c.last_role("x\n") is None


def test_last_request_line_takes_ask_or_perm() -> None:
    assert c.last_request_line("[cw ASK sid=a q=b]\n[cw PERM sid=c req=d]\n") == "[cw PERM sid=c req=d]"
    assert c.last_request_line("[cw ASKING]\n") is None


def test_has_line_starting_matches_whole_lines_only() -> None:
    assert c.has_line_starting("a\n[cw ASK x\n", "[cw ASK")
    assert not c.has_line_starting("a [cw ASK x\n", "[cw ASK")


@pytest.mark.parametrize(
    ("line", "sid"),
    [(FULL, "sid-1"), ("[cw ASK sid=abc q=hi]", "abc"), ("[cw ASK sid= q=why]", ""), ("[cw ASK q=none]", "")],
)
def test_line_sid(line: str, sid: str) -> None:
    assert c.line_sid(line) == sid


def test_rc_info_and_log_base() -> None:
    assert c.has_rc(FULL, 0)
    assert not c.has_rc(FULL, 142)
    assert c.result_info(FULL) == "12s turns=3 sid=sid-1 accept=FAIL(rc=1)"
    assert c.result_info(ODD) == ""
    assert c.log_base(FULL) == "/l/r1"
    assert c.log_base(ODD) is None


def test_meta_resume_reads_only_that_field() -> None:
    assert c.meta_resume('{"ts":"x","resume":"s1"}\n') == "s1"
    assert c.meta_resume('{"role":"coder"}') == ""
    with pytest.raises(c.ContractError):
        _ = c.meta_resume("not json")


def test_rate_limits_reply() -> None:
    ok = (
        '{"id":2,"result":{"rateLimits":{"primary":{"usedPercent":20.5},'
        '"secondary":{"usedPercent":3},"planType":"pro"}}}'
    )
    assert c.parse_rate_limits_reply(ok) == c.CodexLimits(five=20.5, week=3, plan="pro")
    assert c.parse_rate_limits_reply('{"id":2,"error":{"message":"not signed in"}}') is None
    assert c.parse_rate_limits_reply('{"id":2,"result":{"rateLimits":{"primary":{}}}}') is None
    no_week = '{"id":2,"result":{"rateLimits":{"primary":{"usedPercent":1},"planType":null}}}'
    assert c.parse_rate_limits_reply(no_week) == c.CodexLimits(five=1, week=None, plan="")
