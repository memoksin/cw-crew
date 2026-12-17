"""cwwt lifecycle in a disposable repo, no model calls (port of tests/cwwt.sh)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.py.harness import OK, USAGE, append, write, write_launcher

if TYPE_CHECKING:
    from tests.py.harness import Env

pytestmark = pytest.mark.cmd("cwwt")

IGNORE = "/.crew/"
GIT_SHIM = """\
import os
import subprocess
import sys

a = sys.argv[1:]
if {fail}:
    print("{msg}", file=sys.stderr)
    sys.exit(1)
sys.exit(subprocess.call([os.environ["REAL_GIT"], *a]))
"""
APPLY_FAIL = 'len(a) > 3 and a[2] == "apply" and a[3] == "--binary"'
ADD_FAIL = 'len(a) > 2 and a[2] == "add"'
TAR_SHIM = 'import sys\nprint("simulated tar failure", file=sys.stderr)\nsys.exit(1)\n'
CP_SHIM = """\
import os
import subprocess
import sys

if sys.argv[1:2] in (["-cR"], ["-R"]):
    sys.exit(1)
sys.exit(subprocess.call([os.environ["REAL_CP"], *sys.argv[1:]]))
"""


def shim(env: Env, name: str, body: str) -> dict[str, str]:
    """A directory with a fake `name` first on PATH; returns the env overrides that activate it."""
    d = env.root / f"shim-{name}"
    d.mkdir(exist_ok=True)
    script = d / f"{name}_shim.py"
    write(script, body)
    write_launcher(d, name, script)
    real_git, real_cp = shutil.which("git"), shutil.which("cp")
    assert real_git is not None
    assert real_cp is not None
    return {"PATH": f"{d}{os.pathsep}{env.vars['PATH']}", "REAL_GIT": real_git, "REAL_CP": real_cp}


def git_shim(env: Env, fail: str, msg: str) -> dict[str, str]:
    return shim(env, "git", GIT_SHIM.format(fail=fail, msg=msg))


def init_repo(env: Env, path: Path) -> Path:
    path.mkdir()
    path = path.resolve()
    env.git("init", "-q", "-b", "main", cwd=path)
    write(path / "a.txt", "one\n")
    return path


@pytest.fixture
def proj(env: Env) -> Path:
    """Repo in a path with spaces: tracked a.txt modified, an untracked file, an ignored cache/."""
    _ = env.vars.pop("CW_WT_ROOT")
    path = init_repo(env, env.root / "repo with spaces")
    write(path / ".gitignore", "cache/")
    env.git("add", ".", cwd=path)
    env.git("commit", "-qm", "init", cwd=path)
    append(path / "a.txt", "two\n")
    write(path / "untracked.txt", "new\n")
    (path / "cache").mkdir()
    write(path / "cache" / "data", "cached\n")
    return path


@pytest.fixture
def plain(env: Env) -> Path:
    """Committed repo with .gitignore already holding /.crew/ and nothing else dirty."""
    _ = env.vars.pop("CW_WT_ROOT")
    path = init_repo(env, env.root / "plain")
    write(path / ".gitignore", f"\n{IGNORE}\n")
    env.git("add", ".", cwd=path)
    env.git("commit", "-qm", "init", cwd=path)
    return path


def create(env: Env, cwd: Path, name: str, *args: str) -> Path:
    r = env.run("cwwt", "create", name, *args, cwd=cwd)
    assert r.rc == OK, r.err
    return Path(r.out.strip())


def branch_exists(env: Env, cwd: Path, name: str) -> bool:
    return f"wt/{name}" in env.git_out("branch", "--list", f"wt/{name}", cwd=cwd)


def test_create_makes_an_ignored_worktree_with_the_lead_state(env: Env, proj: Path) -> None:
    r = env.run("cwwt", "create", "first", "-K", ".", cwd=proj)
    wt = proj / ".crew" / "first"
    assert (r.rc, r.out.strip()) == (OK, str(wt))
    assert IGNORE in (proj / ".gitignore").read_text(encoding="utf-8").splitlines()
    env.git("check-ignore", "-q", ".crew/first", cwd=proj)
    assert (wt / "a.txt").read_text(encoding="utf-8") == "one\ntwo\n"
    assert (wt / "untracked.txt").is_file()
    assert (wt / "cache" / "data").is_file()
    assert not (wt / ".crew").exists()
    d = env.run("cwwt", "diff", "first", cwd=proj)
    assert (d.rc, d.out) == (OK, "")


def test_create_skips_a_nested_repo_so_the_diff_stays_clean(env: Env, proj: Path) -> None:
    nested = proj / "inner"
    nested.mkdir()
    env.git("init", "-q", cwd=nested)
    write(nested / "x.txt", "x\n")
    wt = create(env, proj, "first", "-K", ".")
    assert not (wt / "inner").exists()
    assert (wt / "untracked.txt").is_file()
    d = env.run("cwwt", "diff", "first", cwd=proj)
    assert (d.rc, d.out) == (OK, "")


def test_apply_without_changes_says_so_and_leaves_tmpdir_empty(env: Env, proj: Path) -> None:
    _ = create(env, proj, "first", "-K", ".")
    base = proj / ".crew" / ".first.base"
    before = base.read_bytes()
    tmp = env.root / "tmp"
    tmp.mkdir()
    r = env.run("cwwt", "apply", "first", env={"TMPDIR": str(tmp)}, cwd=proj)
    assert r.rc == OK
    assert "cwwt: first has no changes" in r.out
    assert base.read_bytes() == before
    assert list(tmp.iterdir()) == []


def test_diff_shows_only_the_workers_changes(env: Env, proj: Path) -> None:
    wt = create(env, proj, "first", "-K", ".")
    write(wt / "worker.txt", "worker\n")
    r = env.run("cwwt", "diff", "first", cwd=proj)
    assert r.rc == OK
    assert "+worker" in r.out.splitlines()
    assert "+two" not in r.out.splitlines()


def test_failed_real_apply_is_an_error_and_keeps_base_and_patch_source(env: Env, proj: Path) -> None:
    wt = create(env, proj, "first", "-K", ".")
    write(wt / "worker.txt", "worker\n")
    base_file = proj / ".crew" / ".first.base"
    base = base_file.read_text(encoding="utf-8")
    shimmed = git_shim(env, APPLY_FAIL, "simulated real apply failure")
    r = env.run("cwwt", "apply", "first", env={**shimmed, "TMPDIR": str(env.root)}, cwd=proj)
    assert r.rc != OK
    assert "simulated real apply failure" in r.err
    assert base_file.read_text(encoding="utf-8") == base
    assert not (proj / "worker.txt").exists()
    assert "+worker" in env.run("cwwt", "diff", "first", cwd=proj).out.splitlines()
    again = env.run("cwwt", "apply", "first", cwd=proj)
    assert again.rc == OK
    assert (proj / "worker.txt").is_file()
    assert env.run("cwwt", "diff", "first", cwd=proj).out == ""


def test_create_reuses_the_worktree_and_lists_and_paths_it(env: Env, proj: Path) -> None:
    wt = create(env, proj, "first", "-K", ".")
    again = env.run("cwwt", "create", "first", cwd=proj)
    assert (again.rc, again.out.strip()) == (OK, str(wt))
    assert (proj / ".gitignore").read_text(encoding="utf-8").splitlines().count(IGNORE) == 1
    inside = env.run("cwwt", "path", "first", cwd=wt)
    assert (inside.rc, inside.out.strip()) == (OK, str(wt))
    listed = env.run("cwwt", "list", cwd=proj)
    assert listed.rc == OK
    assert wt.as_posix() in listed.out.replace("\\", "/")  # git prints C:/... on Windows


def test_rm_removes_worktrees_and_their_base_files(env: Env, proj: Path) -> None:
    first = create(env, proj, "first", "-K", ".")
    second = create(env, proj, "second", "-K", ".")
    assert not (second / ".crew").exists()
    assert env.run("cwwt", "diff", "second", cwd=proj).out == ""
    for name in ("second", "first"):
        r = env.run("cwwt", "rm", name, cwd=proj)
        assert (r.rc, r.out.strip()) == (OK, f"cwwt: removed {name}")
    assert not first.exists()
    assert not (proj / ".crew" / ".first.base").exists()
    assert not second.exists()


@pytest.mark.parametrize("name", [".", ".."])
def test_create_rejects_dot_names(env: Env, proj: Path, name: str) -> None:
    r = env.run("cwwt", "create", name, cwd=proj)
    assert r.rc == USAGE
    assert f"cwwt: bad name: {name}" in r.err


def test_cw_wt_root_moves_the_worktree(env: Env, proj: Path) -> None:
    custom = env.root / "custom"
    r = env.run("cwwt", "create", "custom", env={"CW_WT_ROOT": str(custom)}, cwd=proj)
    assert (r.rc, r.out.strip()) == (OK, str(custom / "custom"))
    assert (custom / "custom" / "a.txt").is_file()
    rm = env.run("cwwt", "rm", "custom", env={"CW_WT_ROOT": str(custom)}, cwd=proj)
    assert (rm.rc, rm.out.strip()) == (OK, "cwwt: removed custom")
    assert not (custom / "custom").exists()


def test_create_adds_the_ignore_line_when_there_is_no_gitignore(env: Env) -> None:
    _ = env.vars.pop("CW_WT_ROOT")
    repo = init_repo(env, env.root / "no-ignore")
    env.git("add", ".", cwd=repo)
    env.git("commit", "-qm", "init", cwd=repo)
    wt = create(env, repo, "fresh")
    assert IGNORE in (repo / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert IGNORE in (wt / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert env.run("cwwt", "diff", "fresh", cwd=repo).out == ""
    rm = env.run("cwwt", "rm", "fresh", cwd=repo)
    assert rm.out.strip() == "cwwt: removed fresh"


def test_create_reports_the_location_branch_and_zero_ignored_paths(env: Env, plain: Path) -> None:
    r = env.run("cwwt", "create", "empty", cwd=plain)
    assert r.rc == OK
    assert r.err.strip() == f"cwwt: {plain / '.crew' / 'empty'} (branch wt/empty, 0 ignored paths cloned)"


def test_failed_carry_keeps_an_existing_branch_and_cleans_the_worktree(env: Env, plain: Path) -> None:
    env.git("branch", "wt/broken", cwd=plain)
    write(plain / "a.txt", "lead\n")
    env.git("commit", "-qam", "lead", cwd=plain)
    write(plain / "a.txt", "dirty\n")
    r = env.run("cwwt", "create", "broken", cwd=plain)
    assert r.rc != OK
    assert "could not carry uncommitted changes" in r.err
    assert not (plain / ".crew" / "broken").exists()
    assert not (plain / ".crew" / ".broken.base").exists()
    assert branch_exists(env, plain, "broken")
    assert f"{plain}/.crew/broken" not in env.git_out("worktree", "list", cwd=plain)


def test_failed_carry_deletes_the_branch_this_call_created(env: Env, plain: Path) -> None:
    write(plain / "a.txt", "dirty\n")
    shimmed = git_shim(env, APPLY_FAIL, "simulated real apply failure")
    r = env.run("cwwt", "create", "fresh2", env=shimmed, cwd=plain)
    assert r.rc != OK
    assert "could not carry uncommitted changes" in r.err
    assert not (plain / ".crew" / "fresh2").exists()
    assert not (plain / ".crew" / ".fresh2.base").exists()
    assert not branch_exists(env, plain, "fresh2")


def test_failed_untracked_copy_dies_and_cleans_up(env: Env, plain: Path) -> None:
    write(plain / "u.txt", "u\n")
    shimmed = shim(env, "tar", TAR_SHIM)
    r = env.run("cwwt", "create", "tarfail", env=shimmed, cwd=plain)
    assert r.rc != OK
    assert "could not copy untracked files" in r.err
    assert "simulated tar failure" in r.err
    assert not (plain / ".crew" / "tarfail").exists()
    assert not branch_exists(env, plain, "tarfail")


def test_failed_clone_copy_warns_but_create_succeeds(env: Env, plain: Path) -> None:
    (plain / "ign").mkdir()
    write(plain / "ign" / "f", "i\n")
    append(plain / ".git" / "info" / "exclude", "ign/\n")
    shimmed = shim(env, "cp", CP_SHIM)
    r = env.run("cwwt", "create", "cpfail", "-K", "ign", env=shimmed, cwd=plain)
    assert r.rc == OK
    assert "warning: could not copy ign" in r.err
    assert (plain / ".crew" / "cpfail").is_dir()


def test_failed_snapshot_is_an_error_not_no_changes(env: Env, plain: Path) -> None:
    wt = create(env, plain, "snapfail")
    base_file = plain / ".crew" / ".snapfail.base"
    base = base_file.read_text(encoding="utf-8")
    shimmed = git_shim(env, ADD_FAIL, "simulated add failure")
    d = env.run("cwwt", "diff", "snapfail", env=shimmed, cwd=plain)
    assert d.rc != OK
    assert "snapshot failed" in d.err
    write(wt / "w.txt", "w\n")
    a = env.run("cwwt", "apply", "snapfail", env=shimmed, cwd=plain)
    assert a.rc != OK
    assert "snapshot failed" in a.err
    assert "no changes" not in a.out
    assert base_file.read_text(encoding="utf-8") == base


def test_rm_of_an_unknown_name_says_so(env: Env, plain: Path) -> None:
    r = env.run("cwwt", "rm", "nosuch", cwd=plain)
    assert (r.rc, r.out.strip()) == (OK, "cwwt: no worktree or branch nosuch")


def test_create_refuses_an_incomplete_worktree(env: Env, plain: Path) -> None:
    (plain / ".crew" / "broken").mkdir(parents=True)
    r = env.run("cwwt", "create", "broken", cwd=plain)
    assert r.rc != OK
    assert "cwwt rm broken" in r.err
    assert "incomplete worktree broken" in r.err


def apply_with_late_edit(env: Env, proj: Path) -> None:
    wt = create(env, proj, "first")
    write(wt / "worker.txt", "first\n")
    hook = f"""
import os
import subprocess
import sys
from pathlib import Path

a = sys.argv[1:]
if {APPLY_FAIL}:
    Path(os.environ["LATE_EDIT"]).write_text("second\\n", encoding="utf-8")
sys.exit(subprocess.call([os.environ["REAL_GIT"], *a]))
"""
    overrides = shim(env, "git", hook)
    overrides["LATE_EDIT"] = str(wt / "worker.txt")
    assert env.run("cwwt", "apply", "first", cwd=proj, env=overrides).rc == OK
    assert (proj / "worker.txt").read_text(encoding="utf-8") == "first\n"
    assert "+second" in env.run("cwwt", "diff", "first", cwd=proj).out.splitlines()


def test_apply_keeps_edits_made_after_snapshot(env: Env, proj: Path) -> None:
    apply_with_late_edit(env, proj)
    assert env.run("cwwt", "apply", "first", cwd=proj).rc == OK
    assert (proj / "worker.txt").read_text(encoding="utf-8") == "second\n"
    assert (proj / "a.txt").read_text(encoding="utf-8") == "one\ntwo\n"


def test_apply_conflict_preserves_base_and_user_edit(env: Env, proj: Path) -> None:
    apply_with_late_edit(env, proj)
    base = proj / ".crew" / ".first.base"
    before = base.read_bytes()
    write(proj / "worker.txt", "user\n")
    result = env.run("cwwt", "apply", "first", cwd=proj, env={"TMPDIR": str(env.root)})
    assert result.rc != OK
    assert "does not apply cleanly to the main tree (nothing changed)" in result.err
    assert base.read_bytes() == before
    assert (proj / "worker.txt").read_text(encoding="utf-8") == "user\n"
    assert "+second" in env.run("cwwt", "diff", "first", cwd=proj).out.splitlines()
