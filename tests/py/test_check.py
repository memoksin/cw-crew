from collections.abc import Sequence
from pathlib import Path

import pytest

from tools import check
from tools.check import Options, Step

NOT_FOUND = 127
ALL_SCRIPTS = frozenset({"lint", "typecheck", "format:check", "format"})


def names(steps: Sequence[Step]) -> list[str]:
    return [s.name for s in steps if s.skip is None]


def test_defaults_run_every_group() -> None:
    opts = check.parse_args([])
    assert opts == Options(fix=False, only=frozenset(check.GROUPS), staged=False)


def test_only_is_repeatable() -> None:
    opts = check.parse_args(["--only", "py", "--only", "md", "--fix", "--staged"])
    assert opts.only == frozenset({"py", "md"})
    assert opts.fix
    assert opts.staged


def test_unknown_group_exits() -> None:
    with pytest.raises(SystemExit):
        _ = check.parse_args(["--only", "nope"])


def test_only_py_selects_python_steps() -> None:
    steps = check.build_steps(check.parse_args(["--only", "py"]), check.Facts(scripts=ALL_SCRIPTS))
    assert {s.group for s in steps} == {"py"}
    assert names(steps) == ["ruff format", "ruff check", "pyright", "pytest+coverage", "coverage report"]


def test_missing_npm_script_is_skipped() -> None:
    steps = check.build_steps(check.parse_args(["--only", "ts"]), check.Facts(scripts=frozenset({"lint"})))
    skipped = {s.name: s.skip for s in steps if s.skip}
    assert names(steps) == ["npm lint"]
    assert skipped["npm typecheck"] == "no npm script 'typecheck'"


def test_optional_steps_skip_cleanly() -> None:
    steps = check.build_steps(Options(), check.Facts(scripts=ALL_SCRIPTS))
    skips = {s.name: s.skip for s in steps if s.skip}
    assert skips["actionlint"] == "no .github/workflows"
    assert skips["plugin validate"] == "claude not on PATH"
    assert skips["shellcheck"] == "SHELL_FILES is empty"
    steps = check.build_steps(Options(), check.Facts(scripts=ALL_SCRIPTS, have_workflows=True, have_claude=True))
    assert {"actionlint", "plugin validate"} <= set(names(steps))


def test_staged_filters_files_per_group() -> None:
    opts = Options(only=frozenset({"py", "md"}), staged=True)
    steps = check.build_steps(opts, check.Facts(scripts=ALL_SCRIPTS, staged=["tools/check.py", "README.md", "a.ts"]))
    by_name = {s.name: s for s in steps}
    assert by_name["ruff check"].argv[-1] == "tools/check.py"
    assert by_name["markdownlint"].argv[-1] == "README.md"
    none = check.build_steps(opts, check.Facts(scripts=ALL_SCRIPTS, staged=["a.ts"]))
    assert names(none) == []


def test_execute_runs_fix_argv_and_reports_failures() -> None:
    seen: list[tuple[str, ...]] = []

    def runner(argv: Sequence[str]) -> int:
        seen.append(tuple(argv))
        return 3 if argv[0] == "bad" else 0

    steps = [
        Step("a", "py", ("check-a",), ("fix-a",)),
        Step("b", "py", ("bad",)),
        Step("c", "py", ("never",), skip="why"),
        Step("d", "py", ("check-d",)),
    ]
    results = check.execute(steps, Options(fix=True), runner)
    assert seen == [("fix-a",), ("bad",), ("check-d",)]
    assert [r.status for r in results] == ["PASS", "FAIL", "SKIP", "PASS"]
    table = check.summary(results)
    assert "exit 3" in table
    assert "why" in table


def test_main_exit_code(capsys: pytest.CaptureFixture[str]) -> None:
    ok = check.main(["--only", "plugin"], runner=lambda _argv: 0)
    bad = check.main(["--only", "py"], runner=lambda _argv: 1)
    assert (ok, bad) == (0, 1)
    assert "FAIL" in capsys.readouterr().out


def test_npm_scripts(tmp_path: Path) -> None:
    assert check.npm_scripts(tmp_path) == frozenset()
    _ = (tmp_path / "package.json").write_text('{"scripts": {"lint": "x"}}', encoding="utf-8")
    assert check.npm_scripts(tmp_path) == frozenset({"lint"})
    _ = (tmp_path / "package.json").write_text("[]", encoding="utf-8")
    assert check.npm_scripts(tmp_path) == frozenset()
    _ = (tmp_path / "package.json").write_text('{"scripts": 1}', encoding="utf-8")
    assert check.npm_scripts(tmp_path) == frozenset()


def test_default_runner_missing_command() -> None:
    assert check.default_runner(["definitely-not-a-command-xyz"]) == NOT_FOUND


def test_type_aware_ts_steps_skip_without_engine_types() -> None:
    steps = check.build_steps(
        check.parse_args(["--only", "ts"]), check.Facts(scripts=ALL_SCRIPTS, have_engine_types=False)
    )
    skips = {s.name: s.skip for s in steps if s.skip}
    assert skips == {"npm lint": check.NO_ENGINE_TYPES, "npm typecheck": check.NO_ENGINE_TYPES}
    assert names(steps) == ["npm format:check"]


def test_plugin_group_validates_and_runs_pane_tests() -> None:
    steps = check.build_steps(
        check.parse_args(["--only", "plugin"]), check.Facts(scripts=ALL_SCRIPTS, have_claude=True)
    )
    assert [s.argv for s in steps] == [("claude", "plugin", "validate", "."), ("claude", "plugin", "test", ".")]
