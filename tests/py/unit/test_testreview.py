"""Test review: a fresh reviewer checks test changes; the push hook and `cw coder -L` enforce it."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from cwcrew import config, testreview

if TYPE_CHECKING:
    from collections.abc import Sequence

CLEAN = "DONE review: clean"
BLOCK = "DONE review: 1 blocker, 0 suggest\nBLOCKER [Important] tests/test_a.py:2 - assert weakened; restore it"
TWO = (
    "DONE review: 2 blockers, 0 suggest\n"
    "BLOCKER [Important] tests/test_a.py:1 - missing f check\n"
    "BLOCKER [Important] tests/test_a.py:2 - missing g check"
)
MIXED = (
    "DONE review: 2 blockers, 0 suggest\n"
    "PRIOR tests/test_a.py:1 - fixed\n"
    "PRIOR tests/test_a.py:2 - still open\n"
    "BLOCKER [Important] tests/test_a.py:2 - g still unchecked\n"
    "BLOCKER [Important] tests/test_a.py:3 - tautology"
)
RESOLVED = "PRIOR tests/test_a.py:1 - fixed\nPRIOR tests/test_a.py:2 - fixed"
# a child Python needs the OS env (Windows: SYSTEMROOT); no CW_* setting of the machine running the tests
CHILD_ENV = {k: v for k, v in os.environ.items() if not k.startswith("CW_")}
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def git(cwd: Path, *args: str) -> str:
    exe = shutil.which("git")
    assert exe is not None
    done = subprocess.run(  # noqa: S603 - fixed git binary, test-controlled args
        [exe, *args], cwd=cwd, env={**CHILD_ENV, **GIT_ENV}, capture_output=True, text=True, check=True
    )
    return done.stdout


def commit(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(text, encoding="utf-8")
    _ = git(repo, "add", rel)
    _ = git(repo, "commit", "-qm", f"change {rel}")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repo with a pushed main branch tracking a bare origin."""
    bare, work = tmp_path / "origin.git", tmp_path / "repo"
    _ = git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    work.mkdir()
    _ = git(work, "init", "-q", "-b", "main")
    commit(work, "app.py", "def f():\n    return 1\n")
    commit(work, "tests/test_a.py", "def test_f():\n    assert f() == 1\n")
    _ = git(work, "remote", "add", "origin", str(bare))
    _ = git(work, "push", "-q", "-u", "origin", "main")
    return work


@pytest.fixture
def logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "logs"
    for k in [k for k in os.environ if k.startswith("CW_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("CW_LOG_DIR", str(d))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return d


@dataclass
class FakeReviewer:
    """Stand-in for `cw reviewer`: records (args, task) of each call and answers with `answer`."""

    calls: list[tuple[list[str], str]] = field(default_factory=list[tuple[list[str], str]])
    answer: tuple[int, str] = (0, CLEAN)

    def __call__(self, args: Sequence[str], task: str, cwd: Path) -> tuple[int, str]:
        _ = cwd
        self.calls.append((list(args), task))
        return self.answer


@pytest.fixture
def reviewer(monkeypatch: pytest.MonkeyPatch) -> FakeReviewer:
    fake = FakeReviewer()
    monkeypatch.setattr(testreview, "run_review", fake)
    return fake


def markers(logs: Path) -> list[Path]:
    d = logs / "test-reviews"
    return sorted(d.iterdir()) if d.is_dir() else []


def pair(args: list[str], flag: str) -> list[str]:
    """Every value that follows `flag` in args."""
    return [args[i + 1] for i, a in enumerate(args[:-1]) if a == flag]


def push_event(repo: Path, command: str = "git push") -> dict[str, object]:
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}


def hook_env(logs: Path, **extra: str) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", ""), "CW_LOG_DIR": str(logs), **extra}


# --- test paths ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel",
    [
        "tests/py/unit/test_x.py",
        "hooks/scene.test.ts",
        "web/src/__tests__/a.js",
        "pkg/foo_test.go",
        "app.spec.ts",
        "spec/models/user_spec.rb",
    ],
)
def test_common_test_layouts_are_test_paths(rel: str) -> None:
    assert testreview.is_test_path(rel, config.Config().test_paths)


@pytest.mark.parametrize("rel", ["cwcrew/shunt.py", "docs/testing.md", "contest/main.py", "latest/x.py"])
def test_names_that_only_contain_test_are_not_test_paths(rel: str) -> None:
    assert not testreview.is_test_path(rel, config.Config().test_paths)


def test_test_paths_setting_replaces_the_defaults() -> None:
    assert testreview.is_test_path("qa/x.py", ["qa/"])
    assert not testreview.is_test_path("tests/x.py", ["qa/"])


# --- verdict ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("report", [CLEAN, "\nDONE review: 0 blocker, 2 suggest\nSUGGEST [Nit] a.py:1 - x"])
def test_clean_or_suggest_only_passes(report: str) -> None:
    assert testreview.passed(0, report)


@pytest.mark.parametrize(
    ("rc", "report"),
    [
        (0, BLOCK),
        (0, "BLOCKED no diff"),
        (1, CLEAN),
        (0, CLEAN + "\nBLOCKER [Important] x:1 - incorrect summary"),
        (0, ""),
        (0, f"{CLEAN}\nQUESTION: is the timeout change intended?"),
        (0, "DONE review: 10 blocker, 0 suggest"),
        (0, f"Looks fine.\n{CLEAN}"),
    ],
)
def test_blockers_errors_and_questions_do_not_pass(rc: int, report: str) -> None:
    assert not testreview.passed(rc, report)


# --- cwtestreview command -----------------------------------------------------------------------------------------


def test_clean_review_of_a_test_commit_writes_a_marker(
    repo: Path, logs: Path, reviewer: FakeReviewer, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    commit(repo, "tests/test_a.py", "def test_f():\n    assert f()\n")
    assert testreview.main([]) == 0
    assert len(reviewer.calls) == 1
    args, task = reviewer.calls[0]
    assert pair(args, "-B") == ["@{u}"]
    assert pair(args, "-e") == ["medium"]
    assert "tests/test_a.py" in task
    assert CLEAN in capsys.readouterr().out
    assert len(markers(logs)) == 1


def test_same_test_changes_are_not_reviewed_twice(
    repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    commit(repo, "tests/test_a.py", "def test_f():\n    assert f()\n")
    assert testreview.main([]) == 0
    assert testreview.main([]) == 0
    assert len(reviewer.calls) == 1
    assert len(markers(logs)) == 1


def test_blocked_review_fails_and_writes_no_marker(
    repo: Path, logs: Path, reviewer: FakeReviewer, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    reviewer.answer = (0, BLOCK)
    assert testreview.main([]) == 1
    assert "assert weakened" in capsys.readouterr().out
    assert testreview.main([]) == 1
    assert "unchanged blocked commit" in capsys.readouterr().err
    assert len(reviewer.calls) == 1
    assert markers(logs) == []


def test_followup_reviews_the_fix_but_marks_the_whole_diff(
    repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    first = git(repo, "rev-parse", "HEAD").strip()
    reviewer.answer = (0, BLOCK)
    assert testreview.main([]) == 1
    assert pair(reviewer.calls[0][0], "-B") == ["@{u}"]
    commit(repo, "tests/test_a.py", "def test_f():\n    assert f() == 1  # restored\n")
    reviewer.answer = (0, CLEAN + "\nPRIOR tests/test_a.py:2 - fixed")
    assert testreview.main([]) == 0
    args, task = reviewer.calls[-1]
    assert pair(args, "-B") == [first]
    assert "<prior-findings>" in task
    assert "assert weakened" in task
    assert "regressions" in task
    assert testreview.decide(push_event(repo), hook_env(logs)) is None
    assert len(markers(logs)) == 1
    assert testreview.main([]) == 0
    assert len(reviewer.calls) == 2  # noqa: PLR2004 - one full review, one follow-up


@pytest.mark.parametrize(
    "reply", [CLEAN, CLEAN + "\nPRIOR tests/test_a.py:2 - still open", CLEAN + "\nPRIOR a:1 - fixed"]
)
def test_followup_needs_explicit_resolution(
    repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    monkeypatch.chdir(repo)
    commit(repo, "tests/test_a.py", "pass\n")
    reviewer.answer = (0, BLOCK)
    assert testreview.main([]) == 1
    commit(repo, "tests/test_a.py", "assert f() == 1\n")
    reviewer.answer = (0, reply)
    assert testreview.main([]) == 1
    assert markers(logs) == []
    assert testreview.decide(push_event(repo), hook_env(logs)) is not None


@pytest.mark.parametrize("change", ["unchanged", "new_file", "new_base", "new_spec", "bad_report", "unrelated_branch"])
def test_changed_scope_requires_full_review(
    repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    monkeypatch.chdir(repo)
    spec = logs.parent / "spec.md"
    _ = spec.write_text("original", encoding="utf-8")
    args = ["-f", str(spec)]
    commit(repo, "tests/test_a.py", "pass\n")
    first = git(repo, "rev-parse", "HEAD").strip()
    reviewer.answer = (0, BLOCK if change != "bad_report" else "DONE review: 1 blocker, 0 suggest")
    assert testreview.main(args) == 1
    if change == "new_spec":
        _ = spec.write_text("extra requirements", encoding="utf-8")
    elif change == "new_base":
        args += ["-B", "HEAD~1"]
    elif change == "unrelated_branch":
        _ = git(repo, "checkout", "-qb", "other", "origin/main")
    commit(repo, "tests/test_b.py" if change == "new_file" else "tests/test_a.py", "assert f() == 2\n")
    if change == "unchanged":
        reply = (
            "DONE review: 0 blocker, 1 suggest\nPRIOR tests/test_a.py:2 - fixed\nSUGGEST [Nit] tests/test_a.py:1 - name"
        )
        reviewer.answer = (0, reply)
        assert testreview.main(args) == 0
        assert pair(reviewer.calls[-1][0], "-B") == [first]
        assert "<prior-findings>" in reviewer.calls[-1][1]
        assert len(markers(logs)) == 1
        return
    reviewer.answer = (0, CLEAN)
    assert testreview.main(args) == 0
    assert pair(reviewer.calls[-1][0], "-B") == ["HEAD~1" if change == "new_base" else "@{u}"]
    assert "<prior-findings>" not in reviewer.calls[-1][1]


def test_fix_regression_becomes_the_next_blocker(
    repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    commit(repo, "tests/test_a.py", "pass\n")
    reviewer.answer = (0, BLOCK)
    assert testreview.main([]) == 1
    commit(repo, "tests/test_a.py", "assert f\n")
    reviewer.answer = (
        0,
        (
            "DONE review: 1 blocker, 0 suggest\nPRIOR tests/test_a.py:2 - fixed\n"
            "BLOCKER [Important] tests/test_a.py:1 - does not call f"
        ),
    )
    assert testreview.main([]) == 1
    assert not markers(logs)
    commit(repo, "tests/test_a.py", "assert f() == 1\n")
    reviewer.answer = (0, CLEAN + "\nPRIOR tests/test_a.py:1 - fixed")
    assert testreview.main([]) == 0
    assert "does not call f" in reviewer.calls[-1][1]
    assert "assert weakened" not in reviewer.calls[-1][1]


@pytest.fixture
def blocked_pair(repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch) -> str:
    _ = logs
    monkeypatch.chdir(repo)
    commit(repo, "tests/test_a.py", "f()\ng()\n")
    first = git(repo, "rev-parse", "HEAD").strip()
    reviewer.answer = (0, TWO)
    assert testreview.main([]) == 1
    commit(repo, "tests/test_a.py", "assert f() == 1\ng()\nassert True\n")
    return first


def test_mixed_review_advances_only_to_the_last_reviewed_fix(
    repo: Path, logs: Path, reviewer: FakeReviewer, blocked_pair: str
) -> None:
    second = git(repo, "rev-parse", "HEAD").strip()
    reviewer.answer = (0, MIXED)
    assert testreview.main([]) == 1
    assert pair(reviewer.calls[-1][0], "-B") == [blocked_pair]
    assert testreview.main([]) == 1
    assert len(reviewer.calls) == 2  # noqa: PLR2004 - unchanged blocked HEAD is cached
    assert not markers(logs)
    assert testreview.decide(push_event(repo), hook_env(logs)) is not None

    commit(repo, "tests/test_a.py", "assert f() == 1\nassert g() == 2\n")
    reviewer.answer = (0, CLEAN + "\nPRIOR tests/test_a.py:2 - fixed\nPRIOR tests/test_a.py:3 - fixed")
    assert testreview.main([]) == 0
    args, task = reviewer.calls[-1]
    assert pair(args, "-B") == [second]
    assert "missing f check" not in task
    assert "g still unchecked" in task
    assert "tautology" in task
    assert testreview.decide(push_event(repo), hook_env(logs)) is None


@pytest.mark.parametrize(
    "answer",
    [
        (1, MIXED),
        (0, MIXED.replace("PRIOR tests/test_a.py:1 - fixed\n", "")),
        (0, MIXED + "\nPRIOR tests/test_a.py:2 - still open"),
        (0, MIXED.replace("PRIOR tests/test_a.py:2", "PRIOR tests/test_a.py:4")),
        (0, MIXED.replace("py:2 - g", "py:4 - g")),
        (0, MIXED.replace("still open", "fixed")),
        (0, MIXED.replace("2 blockers", "3 blockers")),
        (0, MIXED.replace("py:3 - tautology", "py:3")),
        (0, MIXED.replace("0 suggest", "1 suggest")),
        (0, MIXED + "\nBLOCKED missing context"),
        (0, MIXED + "\nQUESTION: intended?"),
        (0, MIXED + "\n" + CLEAN),
        (0, CLEAN + "\n" + RESOLVED + "\nDONE review: 1 blocker, 0 suggest"),
        (0, "DONE review: 0 blocker, incomplete\n" + RESOLVED),
    ],
)
def test_incomplete_followup_keeps_the_previous_diff_and_findings(
    repo: Path, logs: Path, reviewer: FakeReviewer, blocked_pair: str, answer: tuple[int, str]
) -> None:
    reviewer.answer = answer
    assert testreview.main([]) == 1
    assert not markers(logs)
    assert testreview.decide(push_event(repo), hook_env(logs)) is not None
    commit(repo, "tests/test_a.py", "assert f() == 1\nassert g() == 2\n")
    reviewer.answer = (0, CLEAN + "\n" + RESOLVED)
    assert testreview.main([]) == 0
    args, task = reviewer.calls[-1]
    assert pair(args, "-B") == [blocked_pair]
    assert "missing f check" in task
    assert "missing g check" in task


@pytest.mark.parametrize("reply", [CLEAN, BLOCK])
def test_dirty_tree_gets_a_full_review_without_advancing(
    repo: Path, logs: Path, reviewer: FakeReviewer, blocked_pair: str, reply: str
) -> None:
    dirty = repo / "untracked"
    _ = dirty.write_text("pending", encoding="utf-8")
    reviewer.answer = (0, reply)
    assert testreview.main([]) == 1
    assert pair(reviewer.calls[-1][0], "-B") == ["@{u}"]
    assert not markers(logs)
    dirty.unlink()
    reviewer.answer = (0, MIXED)
    assert testreview.main([]) == 1
    assert pair(reviewer.calls[-1][0], "-B") == [blocked_pair]


def test_head_change_during_review_cannot_authorize_push(
    repo: Path, logs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def move_head(_args: Sequence[str], _task: str, cwd: Path) -> tuple[int, str]:
        commit(cwd, "app.py", "def f(): return 42\n")
        return 0, CLEAN

    monkeypatch.chdir(repo)
    monkeypatch.setattr(testreview, "run_review", move_head)
    commit(repo, "tests/test_a.py", "assert f() == 1\n")
    assert testreview.main([]) == 1
    assert markers(logs) == []


def test_code_only_commits_need_no_review(
    repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    commit(repo, "app.py", "def f():\n    return 2\n")
    assert testreview.main([]) == 0
    assert reviewer.calls == []
    assert markers(logs) == []


def test_reviewer_effort_setting_sets_the_review_effort(
    repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = logs
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CW_REVIEWER_EFFORT", "high")
    commit(repo, "tests/test_a.py", "def test_f():\n    assert f()\n")
    assert testreview.main([]) == 0
    assert pair(reviewer.calls[0][0], "-e") == ["high"]


def test_files_mode_inlines_spec_and_tests_and_keys_on_content(
    repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    spec = repo / "spec.md"
    _ = spec.write_text("| case | expected |\n", encoding="utf-8")
    new = repo / "tests" / "test_b.py"
    _ = new.write_text("def test_b():\n    assert True\n", encoding="utf-8")
    assert testreview.main(["-f", str(spec), "tests"]) == 0
    inlined = [Path(p).name for p in pair(reviewer.calls[0][0], "-f")]
    assert sorted(inlined) == ["spec.md", "test_a.py", "test_b.py"]
    assert testreview.main(["-f", str(spec), "tests"]) == 0
    assert len(reviewer.calls) == 1  # same content: the marker answers
    _ = new.write_text("def test_b():\n    assert 1 == 1\n", encoding="utf-8")
    assert testreview.main(["-f", str(spec), "tests"]) == 0
    assert len(reviewer.calls) == len(markers(logs)) == 2  # noqa: PLR2004 - two contents, two reviews


def test_files_mode_with_a_missing_file_is_a_usage_error(
    repo: Path, logs: Path, reviewer: FakeReviewer, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    assert testreview.main(["tests/nope.py"]) == 2  # noqa: PLR2004 - usage error
    assert "tests/nope.py" in capsys.readouterr().err
    assert reviewer.calls == []
    assert markers(logs) == []


def test_base_without_a_merge_base_is_a_usage_error(
    repo: Path, logs: Path, reviewer: FakeReviewer, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = logs
    monkeypatch.chdir(repo)
    assert testreview.main(["-B", "no-such-ref"]) == 2  # noqa: PLR2004 - usage error
    assert "no merge base with no-such-ref" in capsys.readouterr().err
    assert reviewer.calls == []


@pytest.mark.parametrize("argv", [["-B"], ["-f"], ["--nope"]])
def test_bad_options_are_usage_errors(
    repo: Path, logs: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    _ = logs
    monkeypatch.chdir(repo)
    assert testreview.main(argv) == 2  # noqa: PLR2004 - usage error
    assert reviewer.calls == []


# --- push hook ----------------------------------------------------------------------------------------------------


def test_push_with_unreviewed_test_change_is_denied(repo: Path, logs: Path, tmp_path: Path) -> None:
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    reason = testreview.decide(push_event(repo), hook_env(logs), home=tmp_path)
    assert reason is not None
    assert "tests/test_a.py" in reason
    assert "cwtestreview -B" in reason
    assert "CW_TEST_REVIEW=0" in reason


def test_push_after_a_clean_review_passes(
    repo: Path, logs: Path, tmp_path: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = reviewer
    monkeypatch.chdir(repo)
    commit(repo, "tests/test_a.py", "def test_f():\n    assert f()\n")
    assert testreview.main([]) == 0
    assert testreview.decide(push_event(repo), hook_env(logs), home=tmp_path) is None


def test_a_later_test_commit_needs_a_new_review(
    repo: Path, logs: Path, tmp_path: Path, reviewer: FakeReviewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = reviewer
    monkeypatch.chdir(repo)
    commit(repo, "tests/test_a.py", "def test_f():\n    assert f()\n")
    assert testreview.main([]) == 0
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    assert testreview.decide(push_event(repo), hook_env(logs), home=tmp_path) is not None


def test_push_of_code_only_commits_passes(repo: Path, logs: Path, tmp_path: Path) -> None:
    commit(repo, "app.py", "def f():\n    return 2\n")
    assert testreview.decide(push_event(repo), hook_env(logs), home=tmp_path) is None


@pytest.mark.parametrize("command", ["git status", 'echo "git push"', "git log --grep push"])
def test_commands_that_do_not_push_pass(repo: Path, logs: Path, tmp_path: Path, command: str) -> None:
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    assert testreview.decide(push_event(repo, command), hook_env(logs), home=tmp_path) is None


def test_push_forms_are_recognized(repo: Path, logs: Path, tmp_path: Path) -> None:
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    chained = push_event(repo, "cd . && git push origin main")
    assert testreview.decide(chained, hook_env(logs), home=tmp_path) is not None
    for command in ("git status; git push", "git fetch || git push", "git add -A\ngit push"):
        assert testreview.decide(push_event(repo, command), hook_env(logs), home=tmp_path) is not None, command
    from_parent = {**push_event(repo, f"cd {repo.name} && git push"), "cwd": str(repo.parent)}
    assert testreview.decide(from_parent, hook_env(logs), home=tmp_path) is not None
    elsewhere = {**push_event(repo, f'git -C "{repo}" push'), "cwd": str(tmp_path)}
    assert testreview.decide(elsewhere, hook_env(logs), home=tmp_path) is not None


@pytest.mark.parametrize(
    "command",
    [
        "CW_TEST_REVIEW=0 git push",
        "env git push",
        "command git push",
        "/usr/bin/git push",
        "(git push)",
        "{ git push; }",
        "git status & git push",
        "bash -c 'git push'",
        "git push 2>&1 | tee push.log",
        "cd tests 2>/dev/null && git push",
        "git --git-dir=.git push",
    ],
)
def test_disguised_pushes_are_still_pushes(repo: Path, logs: Path, tmp_path: Path, command: str) -> None:
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    assert testreview.decide(push_event(repo, command), hook_env(logs), home=tmp_path) is not None, command


@pytest.mark.parametrize("extra", [{"CW_WORKER": "1"}, {"CW_TEST_REVIEW": "0"}])
def test_workers_and_the_env_switch_pass(repo: Path, logs: Path, tmp_path: Path, extra: dict[str, str]) -> None:
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    assert testreview.decide(push_event(repo), hook_env(logs, **extra), home=tmp_path) is None


def test_repo_config_cannot_turn_the_gate_off(repo: Path, logs: Path, tmp_path: Path) -> None:
    commit(repo, ".claude/cw.json", json.dumps({"test_review": False}))
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    assert testreview.decide(push_event(repo), hook_env(logs), home=tmp_path) is not None


def test_repo_config_cannot_narrow_the_test_paths(repo: Path, logs: Path, tmp_path: Path) -> None:
    commit(repo, ".claude/cw.json", json.dumps({"test_paths": "nothing/"}))
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    assert testreview.decide(push_event(repo), hook_env(logs), home=tmp_path) is not None


def test_test_paths_env_setting_decides_what_the_hook_guards(repo: Path, logs: Path, tmp_path: Path) -> None:
    commit(repo, "qa/check.py", "def test_q():\n    pass\n")
    custom = hook_env(logs, CW_TEST_PATHS=os.pathsep.join(["qa/", "nothing/"]))
    assert testreview.decide(push_event(repo), custom, home=tmp_path) is not None
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    _ = git(repo, "push", "-q")  # qa/ is pushed; only tests/ is new now, and qa/ patterns do not cover it
    assert testreview.decide(push_event(repo), custom, home=tmp_path) is None


def test_repo_without_upstream_or_origin_passes(tmp_path: Path, logs: Path) -> None:
    lone = tmp_path / "lone"
    lone.mkdir()
    _ = git(lone, "init", "-q", "-b", "main")
    commit(lone, "tests/test_a.py", "def test_f():\n    pass\n")
    assert testreview.decide(push_event(lone), hook_env(logs), home=tmp_path) is None


def test_hook_prints_a_deny_decision(repo: Path, tmp_path: Path) -> None:
    commit(repo, "tests/test_a.py", "def test_f():\n    pass\n")
    p = subprocess.run(
        [sys.executable, "-m", "cwcrew", "cwtestreview", "--hook"],
        input=json.dumps(push_event(repo)),
        capture_output=True,
        text=True,
        env={**CHILD_ENV, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "CW_LOG_DIR": str(tmp_path / "logs")},
        check=True,
    )
    out = json.loads(p.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"
    assert "cwtestreview" in out["permissionDecisionReason"]


def test_hook_with_bad_json_is_a_non_blocking_error(tmp_path: Path) -> None:
    p = subprocess.run(
        [sys.executable, "-m", "cwcrew", "cwtestreview", "--hook"],
        input="{not json",
        capture_output=True,
        text=True,
        env={**CHILD_ENV, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)},
        check=False,
    )
    assert p.returncode == 1
    assert p.stdout == ""


def test_gate_reads_user_settings_with_legacy_fallback(tmp_path: Path) -> None:
    for folder in (tmp_path / ".claude", tmp_path / ".config" / "cw-crew"):
        folder.mkdir(parents=True)
        _ = (folder / "cw.json").write_text(json.dumps({"test_paths": [folder.name]}), encoding="utf-8")
        assert testreview.gate_config({}, tmp_path).test_paths == (folder.name,)
