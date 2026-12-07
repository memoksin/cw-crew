"""cw -S: schema forwarding, validation and the schema= meta field (port of tests/cw.sh, -S section)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.py.harness import FAIL, OK, QUESTION, USAGE, write

if TYPE_CHECKING:
    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cw")


def test_schema_forwarded_compact_and_passes(env: Env) -> None:
    schema = env.root / "s.json"
    write(schema, '{\n "type": "object"\n}\n')
    r = env.run("cw", "scout", "-S", str(schema), stdin="x", env={"FAKE_SO": "1"})
    assert r.rc == OK
    args = env.args()
    assert args[args.index("--json-schema") + 1] == '{"type":"object"}'
    assert " schema=pass " in r.err
    assert r.out.splitlines()[-1] == '{"ok":true,"n":1}'


def test_schema_without_structured_output_fails_with_rc_1(env: Env) -> None:
    schema = env.root / "s.json"
    write(schema, '{"type":"object"}\n')
    r = env.run("cw", "coder", "-S", str(schema), stdin="x")
    assert r.rc == FAIL
    assert " schema=FAIL " in r.err
    assert r.out.strip() == "DONE review: clean"


def test_schema_invalid_json_exits_2_before_the_model(env: Env) -> None:
    bad = env.root / "bad.json"
    write(bad, "{bad")
    r = env.run("cw", "scout", "-S", str(bad), stdin="x")
    assert r.rc == USAGE
    assert "not valid JSON" in r.err
    assert env.args() == []


def test_schema_missing_file_exits_2_before_the_model(env: Env) -> None:
    r = env.run("cw", "scout", "-S", str(env.root / "none.json"), stdin="x")
    assert r.rc == USAGE
    assert "no such schema file" in r.err
    assert env.args() == []


def test_schema_empty_file_exits_2(env: Env) -> None:
    empty = env.root / "empty.json"
    write(empty, "")
    r = env.run("cw", "scout", "-S", str(empty), stdin="x")
    assert r.rc == USAGE
    assert "not valid JSON" in r.err
    assert env.args() == []


def test_schema_open_question_keeps_rc_3_and_clean_done(env: Env) -> None:
    schema = env.root / "q.json"
    write(schema, '{"type":"object"}\n')
    r = env.run("cw", "scout", "-S", str(schema), stdin="x", env={"FAKE_RESULT": "QUESTION: which one?"})
    assert r.rc == QUESTION
    assert "QUESTION" in r.out
    dones = list(env.logs.glob("*.done"))
    assert len(dones) == 1
    assert dones[0].read_text(encoding="utf-8").strip() == "0"


def test_cw_entrypoint_sets_the_client_label(env: Env) -> None:
    _ = env.run("cw", "scout", stdin="x", env={"CW_ENTRYPOINT": "cw-crew"})
    assert env.args() != []
    assert env.read("ep") == "cw-crew"


def test_inherited_entrypoint_label_is_scrubbed(env: Env) -> None:
    _ = env.run("cw", "scout", stdin="x", env={"CLAUDE_CODE_ENTRYPOINT": "cli"})
    assert env.args() != []
    assert env.read("ep") == ""
