from __future__ import annotations

import pytest

from cwcrew import contract
from cwcrew.fleet import wt


def test_cw_copy_drops_comments_blanks_and_trailing_space() -> None:
    text = "# header\nnode_modules  \n\n  lead\ncache # why\n#only\n"
    assert contract.parse_cw_copy(text) == ("node_modules", "  lead", "cache")


def test_cw_copy_reads_a_last_line_without_newline() -> None:
    assert contract.parse_cw_copy("a\nb") == ("a", "b")


@pytest.mark.parametrize("name", ["a", "w-1", "x.y_z", "..a", "a.."])
def test_valid_names(name: str) -> None:
    assert wt.valid_name(name)


@pytest.mark.parametrize("name", [".", "..", "", "a b", "a/b", "a*", "é"])
def test_invalid_names(name: str) -> None:
    assert not wt.valid_name(name)


def test_create_args_collect_every_k() -> None:
    assert wt.parse_create_args(["-K", "a", "-Kb", "-K", "c"]) == ("a", "b", "c")


def test_create_args_stop_at_the_first_non_option() -> None:
    assert wt.parse_create_args(["-K", "a", "x", "-K", "b"]) == ("a",)


@pytest.mark.parametrize("args", [["-x"], ["-K"]])
def test_create_args_reject_bad_options(args: list[str]) -> None:
    with pytest.raises(ValueError, match="-"):
        _ = wt.parse_create_args(args)


def test_ignore_line_must_match_a_whole_line() -> None:
    assert wt.has_ignore_line("a\n/.crew/\n")
    assert not wt.has_ignore_line("/.crew/x\n")
