"""cwwt: git worktrees for cw workers in <repo>/.crew, ready to build and test (port of bin/cwwt)."""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, NoReturn

from cwcrew import config, contract, platform
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence

USAGE: Final = "usage: cwwt create|path|diff|apply|rm|list NAME (list takes no NAME); see: cw help fleet"
IGNORE_LINE: Final = "/.crew/"
_NAME: Final = re.compile(r"[A-Za-z0-9._-]+")
_DIE: Final = 2


class Exit(Exception):  # noqa: N818 - control flow, not an error condition
    """Stop with this exit code; the message was already printed."""

    def __init__(self, rc: int) -> None:
        super().__init__(rc)
        self.rc: int = rc


def die(msg: str) -> NoReturn:
    err(f"cwwt: {msg}")
    raise Exit(_DIE)


def valid_name(name: str) -> bool:
    return _NAME.fullmatch(name) is not None and name not in {".", ".."}


def parse_create_args(args: Sequence[str]) -> tuple[str, ...]:
    """getopts "K:": `-K path` / `-Kpath`, repeated; stops at the first non-option; ValueError on a bad one."""
    keep: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        if not a.startswith("-") or a == "-":
            break
        if a[1] != "K":
            msg = f"bad option {a}"
            raise ValueError(msg)
        if len(a) > 2:  # noqa: PLR2004
            keep.append(a[2:])
        elif i + 1 < len(args):
            i += 1
            keep.append(args[i])
        else:
            msg = "option -K needs a path"
            raise ValueError(msg)
        i += 1
    return tuple(keep)


def has_ignore_line(text: str) -> bool:
    return IGNORE_LINE in text.splitlines()


@dataclass(frozen=True)
class Tree:
    repo: Path
    root: Path
    name: str

    @property
    def wt(self) -> Path:
        return self.root / self.name

    @property
    def basef(self) -> Path:
        return self.root / f".{self.name}.base"


def _run(  # noqa: PLR0913
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    data: bytes | None = None,
    capture: bool = False,
    err_to: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run argv (no shell). stdout is captured only on request; stderr is inherited unless err_to is given."""
    try:
        return platform.run(
            list(argv),
            cwd=cwd,
            env=env,
            input=data,
            stdout=subprocess.PIPE if capture else None,
            stderr=err_to,
            check=False,
        )
    except OSError as e:
        die(f"cannot run {argv[0]}: {e}. Install it or fix PATH, then retry")


def _git(
    *args: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    data: bytes | None = None,
    capture: bool = False,
    err_to: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    return _run(["git", *args], cwd=cwd, env=env, data=data, capture=capture, err_to=err_to)


def _git_text(*args: str, cwd: Path | None = None) -> str | None:
    """Trimmed stdout of a git call, or None when it fails (its stderr is hidden)."""
    done = _git(*args, cwd=cwd, capture=True, err_to=subprocess.DEVNULL)
    return os.fsdecode(done.stdout).strip() if done.returncode == 0 else None


def _find_repo() -> Path:
    top = _git_text("rev-parse", "--show-toplevel")
    if top is None:
        die("not inside a git repo. cd into the repo (or a subdir) and rerun; see: cw help fleet")
    top_path = Path(top)
    common = _git_text("rev-parse", "--git-common-dir", cwd=top_path)
    if common is None:
        die("not inside a git repo. cd into the repo (or a subdir) and rerun; see: cw help fleet")
    return Path(os.path.normpath(top_path / common)).parent


def snap(t: Tree) -> str:
    """Tree object of the worktree as it is now (tracked + untracked, minus ignored), via a throwaway index."""
    fd, idx = tempfile.mkstemp()
    os.close(fd)
    try:
        src = _git_text("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=t.wt)
        if src is not None and Path(src).is_file():
            _ = Path(idx).write_bytes(Path(src).read_bytes())
        env = {**os.environ, "GIT_INDEX_FILE": idx}
        added = _git("-C", str(t.wt), "add", "-A", env=env, err_to=subprocess.DEVNULL)
        if added.returncode != 0:
            die(f"snapshot failed in {t.wt}. Check the git error above and that the dir is writable, then retry")
        done = _git("-C", str(t.wt), "write-tree", env=env, capture=True)
        if done.returncode != 0:
            die(f"snapshot failed in {t.wt}. Check the git error above and that the dir is writable, then retry")
        return os.fsdecode(done.stdout).strip()
    finally:
        Path(idx).unlink(missing_ok=True)


def _read_base(t: Tree) -> str:
    return t.basef.read_text(encoding="utf-8").strip()


def _ensure_ignored(t: Tree) -> None:
    if t.root != t.repo / ".crew":
        return
    gi = t.repo / ".gitignore"
    try:
        text = gi.read_text(encoding="utf-8") if gi.is_file() else ""
        if not has_ignore_line(text):
            with gi.open("a", encoding="utf-8", newline="") as f:
                _ = f.write(f"\n{IGNORE_LINE}\n")
    except OSError:
        die(
            "could not ignore .crew. Make <repo>/.gitignore writable, or set CW_WT_ROOT outside the repo; see: cw "
            "help config"
        )


def _carry(t: Tree) -> None:
    """The lead's uncommitted work, so the worker starts from what the lead sees."""
    quiet = _git("-C", str(t.repo), "diff", "--quiet", "HEAD")
    if quiet.returncode != 0:
        patch = _git("-C", str(t.repo), "diff", "--binary", "HEAD", capture=True)
        applied = _git("-C", str(t.wt), "apply", "--binary", data=patch.stdout)
        if patch.returncode != 0 or applied.returncode != 0:
            die("could not carry uncommitted changes. Commit or stash them, then rerun cwwt create; see: cw help fleet")
    listed = _git("-C", str(t.repo), "ls-files", "-o", "--exclude-standard", "-z", capture=True)
    # A nested repo (another worktree) is listed as "dir/"; copied, the snapshot would hold it as a gitlink.
    files = b"\0".join(f for f in listed.stdout.split(b"\0") if f and not f.endswith(b"/"))
    if files:
        _copy_untracked(t, files + b"\0")


def _copy_untracked(t: Tree, nul_list: bytes) -> None:
    try:
        packer = platform.popen(
            ["tar", "--null", "-cf", "-", "-T", "-"],
            cwd=t.repo,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        unpacker = platform.popen(
            ["tar", "-xf", "-", "-C", str(t.wt)],
            stdin=packer.stdout,
        )
    except OSError:
        die(
            "could not copy untracked files. Check that `tar` works and the worktree dir is writable, then rerun "
            "cwwt create"
        )
    if packer.stdout is not None:
        packer.stdout.close()
    with contextlib.suppress(BrokenPipeError):  # tar may exit before reading its list
        if packer.stdin is not None:
            _ = packer.stdin.write(nul_list)
            packer.stdin.close()
    packed, unpacked = packer.wait(), unpacker.wait()
    if packed != 0 or unpacked != 0:
        die(
            "could not copy untracked files. Check that `tar` works and the worktree dir is writable, then rerun "
            "cwwt create"
        )


def _clone(src: Path, dst: Path) -> bool:
    """cp -c (APFS clone) first, plain cp -R when that is unsupported."""
    for flag in ("-cR", "-R"):
        argv = ["cp", flag, str(src), str(dst)]
        quiet = subprocess.DEVNULL if flag == "-cR" else None
        if _run(argv, err_to=quiet).returncode == 0:
            return True
    return False


def _copy_ignored(t: Tree, paths: Sequence[str]) -> int:
    n = 0
    for p in paths:
        listed = _git(
            "-C", str(t.repo), "ls-files", "-o", "-i", "--exclude-standard", "--directory", "-z", "--", p, capture=True
        )
        if listed.returncode != 0:
            err(f"cwwt: warning: could not list {p}")
            continue
        for raw in listed.stdout.split(b"\0"):
            f = os.fsdecode(raw).removesuffix("/")
            if not f or f == ".crew" or f.startswith(".crew/"):  # never clone the worktrees into themselves
                continue
            (t.wt / f).parent.mkdir(parents=True, exist_ok=True)
            if _clone(t.repo / f, t.wt / f):
                n += 1
            else:
                err(f"cwwt: warning: could not copy {f}")
    return n


def _cleanup(t: Tree, *, made: bool) -> None:
    _ = _git("-C", str(t.repo), "worktree", "remove", "--force", str(t.wt))
    t.basef.unlink(missing_ok=True)
    if made:
        _ = _git("-C", str(t.repo), "branch", "-D", f"wt/{t.name}", capture=True, err_to=subprocess.DEVNULL)


def create(t: Tree, keep: Sequence[str]) -> int:
    _ensure_ignored(t)
    if t.wt.is_dir():
        if not t.basef.is_file():
            die(f"incomplete worktree {t.name}; run `cwwt rm {t.name}` then `cwwt create {t.name}`")
        out(f"{t.wt}\n")
        return 0
    try:
        t.root.mkdir(parents=True, exist_ok=True)
    except OSError:
        die(f"could not create {t.root}. Make its parent writable or set CW_WT_ROOT; see: cw help config")
    branch = f"wt/{t.name}"
    exists = _git("-C", str(t.repo), "show-ref", "-q", "--verify", f"refs/heads/{branch}").returncode == 0
    args = (
        ["worktree", "add", "-q", str(t.wt), branch]
        if exists
        else ["worktree", "add", "-q", "-b", branch, str(t.wt), "HEAD"]
    )
    if _git("-C", str(t.repo), *args).returncode != 0:
        die(
            f"worktree add failed for {t.name}. Read the git error above; `cwwt list` shows existing ones, `cwwt rm "
            f"{t.name}` clears a stale one"
        )
    done = False
    try:
        _carry(t)
        cw_copy = t.repo / ".cw-copy"
        listed = contract.parse_cw_copy(cw_copy.read_text(encoding="utf-8")) if cw_copy.is_file() else ()
        n = _copy_ignored(t, [*listed, *keep])
        try:
            tree = snap(t)
            _ = t.basef.write_text(f"{tree}\n", encoding="utf-8", newline="\n")
        except OSError:
            die(f"could not save base for {t.name}. Check that {t.root} is writable, then rerun cwwt create {t.name}")
        done = True
    finally:
        if not done:
            _cleanup(t, made=not exists)
    err(f"cwwt: {t.wt} (branch {branch}, {n} ignored paths cloned)")
    out(f"{t.wt}\n")
    return 0


def diff(t: Tree, extra: Sequence[str]) -> int:
    if not t.basef.is_file():
        die(f"no base for {t.name}. It was not made by cwwt; run `cwwt create {t.name}` or `cwwt list`")
    cur = snap(t)
    return _git("-C", str(t.wt), "diff", *extra, _read_base(t), cur).returncode


def apply(t: Tree) -> int:
    if not t.basef.is_file():
        die(f"no base for {t.name}. It was not made by cwwt; run `cwwt create {t.name}` or `cwwt list`")
    cur = snap(t)
    made = _git("-C", str(t.wt), "diff", "--binary", _read_base(t), cur, capture=True)
    if made.returncode != 0:
        die(f"snapshot failed for {t.name}. Check the git error above, then retry")
    if not made.stdout:
        out(f"cwwt: {t.name} has no changes\n")
        return 0
    fd, patch_name = tempfile.mkstemp()
    os.close(fd)
    patch = Path(patch_name)
    _ = patch.write_bytes(made.stdout)
    check = _git("-C", str(t.repo), "apply", "--check", "--binary", patch_name, capture=True, err_to=subprocess.PIPE)
    if check.returncode != 0:
        err(f"cwwt: {t.name} does not apply cleanly to the main tree (nothing changed):")
        err(os.fsdecode(check.stderr).rstrip("\n"))
        err(f"patch kept: {patch}  (resolve: git -C {t.repo} apply --3way {patch}, or apply by hand)")
        return 1
    if _git("-C", str(t.repo), "apply", "--binary", patch_name).returncode != 0:
        die(
            f"apply failed for {t.name}; patch kept: {patch}. Fix the conflict by hand (git -C {t.repo} apply --3way "
            f"{patch}) or rerun the coder"
        )
    stat = _git("-C", str(t.repo), "apply", "--stat", patch_name, capture=True)
    lines = os.fsdecode(stat.stdout).splitlines()
    if lines:
        out(f"{lines[-1]}\n")
    # next apply/diff only shows what comes after this
    try:
        platform.atomic_write(t.basef, f"{snap(t)}\n")
    except OSError:
        die(f"could not update base for {t.name}; patch applied. Do not apply again; run `cwwt rm {t.name}` when done")
    patch.unlink(missing_ok=True)
    return 0


def remove(t: Tree) -> int:
    found = False
    if t.wt.is_dir():
        found = True
        if _git("-C", str(t.repo), "worktree", "remove", "--force", str(t.wt)).returncode != 0:
            die(f"worktree remove failed for {t.name}. Close programs using {t.wt}, then retry `cwwt rm {t.name}`")
    gone = _git("-C", str(t.repo), "branch", "-D", f"wt/{t.name}", capture=True, err_to=subprocess.DEVNULL)
    found = found or gone.returncode == 0
    if t.basef.is_file():
        found = True
        t.basef.unlink()
    out(f"cwwt: removed {t.name}\n" if found else f"cwwt: no worktree or branch {t.name}\n")
    return 0


def list_trees(t: Tree) -> int:
    done = _git("-C", str(t.repo), "worktree", "list", capture=True)
    if done.returncode != 0:
        die("worktree list failed. Check the git error above; run `git worktree list` in the repo")
    prefix = f"{t.root.as_posix()}/"  # git prints C:/... on Windows
    for line in os.fsdecode(done.stdout).splitlines():
        if prefix in line:
            out(f"{line}\n")
    return 0


def show_path(t: Tree) -> int:
    if not t.wt.is_dir():
        die(f"no worktree {t.name}. Create it with `cwwt create {t.name}`; `cwwt list` shows existing ones")
    out(f"{t.wt}\n")
    return 0


def run(argv: Sequence[str]) -> int:
    cmd = argv[0] if argv else ""
    name = argv[1] if len(argv) > 1 else ""
    rest = list(argv[2:])
    if cmd != "list" and not name:
        die(USAGE)
    if not valid_name(name) and name != "":
        die(f"bad name: {name}. Use letters, digits, . _ - only (e.g. fix1); see: cw help fleet")
    repo = _find_repo()
    configured = config.current(cwd=Path.cwd()).wt_root
    root = Path(configured) if configured else repo / ".crew"
    t = Tree(repo, root, name)
    if cmd == "create":
        try:
            keep = parse_create_args(rest)
        except ValueError:
            die("bad option for create; only -K PATH is allowed, e.g. cwwt create NAME -K .env; see: cw help fleet")
        return create(t, keep)
    if cmd == "path":
        return show_path(t)
    if cmd == "diff":
        return diff(t, rest)
    handlers = {"apply": apply, "rm": remove, "list": list_trees}
    handler = handlers.get(cmd)
    if handler is None:
        die(f"unknown command {cmd}. Use create|path|diff|apply|rm|list; see: cw help fleet")
    return handler(t)


def main(argv: Sequence[str]) -> int:
    try:
        return run(argv)
    except Exit as e:
        return e.rc
