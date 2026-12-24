"""cwgo: start a cw worker as part of the fleet and wait for it (port of bin/cwgo)."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from cwcrew import accept, config, contract, selfcall
from cwcrew import platform as plat
from cwcrew.fleet.wait import WAIT_REPORT
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Sequence

USAGE = "usage: cwgo [-d] [-A] NAME scout|coder|reviewer [cw options...] [-- spec.md...] < task; see: cw help fleet"
NAME_OK = re.compile(r"[A-Za-z0-9._-]+")
SETTINGS = ("CW_FLEET", "CW_APPLY_", "CW_ACCEPT_", "CW_LOG_DIR")
LOCK_WAIT = 7200
APPLY_LINES = 150  # changed lines above which an automatic apply needs a clean review
APPLY_FILES = 4  # same, for changed files
TAIL = 20


class GoError(Exception):
    """A usage or setup problem: printed as `cwgo: <message>`, exit 2."""


@dataclass(frozen=True)
class Options:
    detach: bool
    auto: bool
    name: str
    args: tuple[str, ...]
    files: tuple[str, ...]


@dataclass(frozen=True)
class Numstat:
    lines: int
    files: int
    paths: tuple[str, ...]


def parse_args(argv: Sequence[str]) -> Options:
    rest = list(argv)
    detach = auto = False
    while rest and rest[0] in ("-d", "-A"):
        if rest.pop(0) == "-d":
            detach = True
        else:
            auto = True
    if len(rest) < 2:  # noqa: PLR2004 - NAME and ROLE
        raise GoError(USAGE)
    name = rest.pop(0)
    if not NAME_OK.fullmatch(name):
        msg = f"bad name: {name}. Use letters, digits, . _ - only (e.g. fix1); see: cw help fleet"
        raise GoError(msg)
    args: list[str] = []
    files: list[str] = []
    while rest:
        item = rest.pop(0)
        if item == "--":
            files = rest
            break
        args.append(item)
    return Options(detach, auto, name, tuple(args), tuple(files))


def option_value(args: Sequence[str], flag: str) -> str:
    """The value after the last `flag` ("" when missing or last), as bash scans every position."""
    val = ""
    for i, a in enumerate(args):
        if a == flag:
            val = args[i + 1] if i + 1 < len(args) else ""
    return val


def parse_numstat(text: str) -> Numstat:
    """`git diff --numstat` rows -> changed lines (binary '-' counts 0), file count, paths."""
    rows = text.rstrip("\n").split("\n") if text.strip("\n") else []
    total = 0
    paths: list[str] = []
    for row in rows:
        cols = row.split("\t", 2)
        for c in cols[:2]:
            total += 0 if c == "-" else int(c) if c.isdigit() else 0
        paths.append(cols[2] if len(cols) > 2 else "")  # noqa: PLR2004
    return Numstat(total, len(rows), tuple(paths))


def is_heavy(stat: Numstat, max_lines: int, max_files: int, risky: str) -> bool:
    if stat.lines >= max_lines or stat.files >= max_files:
        return True
    rx = re.compile(risky)
    return any(rx.search(p) for p in stat.paths)


def first_nonblank(text: str) -> str:
    return next((ln for ln in text.splitlines() if ln.strip()), "")


def report_is_done(first: str) -> bool:
    return first == "DONE" or (first.startswith("DONE") and first[4] in " \t\n\r\f\v:")


def review_is_clean(first: str) -> bool:
    return "review: 0 blocker" in first or "review: clean" in first


def accept_output_ok(output: str, fail_re: str) -> bool:
    return accept.output_ok(output, fail_re, "cwgo")


def tail_lines(text: str, n: int) -> str:
    return "\n".join(text.rstrip("\n").split("\n")[-n:])


def exit_code(rc: int) -> int:
    """A shell's view of a wait status: death by signal N is 128+N."""
    return 128 - rc if rc < 0 else rc


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def reserve_slot(fleet: Path, name: str) -> tuple[str, Path]:
    n, i = name, 2
    while True:
        task = fleet / f"{n}.task"
        if not (fleet / f"{n}.err").exists() and not task.exists() and not task.is_symlink():
            try:
                os.close(os.open(task, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666))
            except FileExistsError:
                pass
            except OSError as e:
                msg = f"cannot reserve slot {n}"
                raise GoError(msg) from e
            else:
                return n, task
        n = f"{name}.{i}"
        i += 1


def fill_task(task: Path, files: Sequence[str]) -> None:
    if files:
        data = b""
        failed = False
        for f in files:
            try:
                data += Path(f).read_bytes()
            except OSError as e:
                err(f"cat: {f}: {e.strerror}")
                failed = True
        _ = task.write_bytes(data)
        if failed:
            msg = "cannot read spec files"
            raise GoError(msg)
    elif not sys.stdin.isatty():
        _ = task.write_bytes(sys.stdin.buffer.read())
    else:
        msg = "no task: give spec files after -- or the task on stdin"
        raise GoError(msg)
    if task.stat().st_size == 0:
        msg = "empty task"
        raise GoError(msg)


def _run(argv: list[str], cwd: Path, stdin: str | None = None) -> tuple[int, str, str]:
    proc = plat.spawn(argv, cwd=cwd, env=selfcall.env(os.environ),
                      stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # fmt: skip
    so, se = proc.communicate(stdin)
    return proc.returncode, so, se


def _run_accept(cmd: str, cwd: Path, timeout: int, env: dict[str, str] | None = None) -> tuple[int, str]:
    """`bash -c cmd` with stdout+stderr merged; killed with its tree after timeout seconds."""
    bash = shutil.which("bash")
    if bash is None:
        msg = "bash not found (needed for -T)"
        raise GoError(msg)
    proc = plat.spawn([bash, "-c", cmd], cwd=cwd,env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT)  # fmt: skip
    try:
        text, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _ = plat.kill_tree(proc.pid)
        text, _ = proc.communicate()
        return 124, text or ""
    return proc.returncode, text or ""


@dataclass(frozen=True)
class Ctx:
    fleet: Path
    name: str
    root: Path
    worktree: str
    accept: str


def _noapp(ctx: Ctx, why: str) -> None:
    out(f"=== NOT APPLIED {ctx.name}: {why}\n")


def _git(root: Path, *args: str) -> tuple[int, str]:
    done = plat.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def meta_state(errfile: Path) -> tuple[bool, str]:
    """(has an ASK/PERM line, the last `[cw coder ...]` line or "").

    The last line decides, parsed or not, as in bash.
    """
    lines = _read(errfile).splitlines()
    asked = any(line.startswith(("[cw ASK", "[cw PERM")) for line in lines)
    metas = [line for line in lines if line.startswith("[cw coder ")]
    return asked, metas[-1] if metas else ""


def _review(ctx: Ctx) -> str | None:
    """Run the Claude review for a heavy diff; the verdict line, or None after printing why not."""
    fleet, n = ctx.fleet, ctx.name
    _ = (fleet / f"{n}.rv.pid").write_text(f"{os.getpid()}\n", encoding="utf-8", newline="\n")
    prompt = "Review against this task spec:\n" + _read(fleet / f"{n}.task")
    env = selfcall.env({**os.environ, "CW_NAME": f"{n}.rv"})
    with (
        (fleet / f"{n}.rv.out").open("w", encoding="utf-8", newline="\n") as fo,
        (fleet / f"{n}.rv.log").open("w", encoding="utf-8", newline="\n") as fl,
    ):
        proc = plat.spawn(selfcall.argv("cw", "reviewer", "-W", ctx.worktree), cwd=ctx.root, env=env,
                          stdin=subprocess.PIPE, stdout=fo, stderr=fl)  # fmt: skip
        _ = proc.communicate(prompt)
    rv = first_nonblank(_read(fleet / f"{n}.rv.out"))
    if review_is_clean(rv):
        return "clean"
    _noapp(ctx, "review found blockers")
    out(_read(fleet / f"{n}.rv.out"))
    return None


def apply_worker(ctx: Ctx, cfg: config.Config) -> int:  # noqa: C901, PLR0911, PLR0912
    fleet, n, root = ctx.fleet, ctx.name, ctx.root
    asked, meta = meta_state(fleet / f"{n}.err")
    first = first_nonblank(_read(fleet / f"{n}.out"))
    if asked:
        _noapp(ctx, "worker has an open question or permission request")
        return 0
    if not contract.has_rc(meta, 0):
        _noapp(ctx, "worker did not finish with rc=0")
        return 0
    if " accept=pass" not in meta:
        _noapp(ctx, "no accept=pass")
        return 0
    if not report_is_done(first):
        _noapp(ctx, "report is not DONE")
        return 0
    rc, nums, errs = _run(selfcall.argv("cwwt", "diff", ctx.worktree, "--numstat"), root)
    if errs:
        err(errs.rstrip("\n"))
    if rc != 0:
        _noapp(ctx, f"cannot diff worktree {ctx.worktree}")
        return 0
    nums = nums.rstrip("\n")
    if not nums:
        _noapp(ctx, "no changes")
        return 0
    stat = parse_numstat(nums)
    rvtag = "skipped (light)"
    if is_heavy(stat, APPLY_LINES, APPLY_FILES, cfg.apply_risky):
        verdict = _review(ctx)
        if verdict is None:
            return 0
        rvtag = verdict
    lock = fleet / ".apply.lock"
    waited = 0
    while True:
        try:
            lock.mkdir()
        except FileExistsError:
            waited += 1
            if waited > LOCK_WAIT:
                _noapp(ctx, "apply lock busy")
                return 0
            time.sleep(1)
        else:
            break
    try:
        return _apply_locked(ctx, cfg, rvtag)
    finally:
        with contextlib.suppress(FileNotFoundError):
            lock.rmdir()


def _apply_locked(ctx: Ctx, cfg: config.Config, rvtag: str) -> int:
    fleet, n, root = ctx.fleet, ctx.name, ctx.root
    patch = fleet / f"{n}.patch"
    diff = selfcall.argv("cwwt", "diff", ctx.worktree, "--binary")
    env = selfcall.env(os.environ)
    snapshot = plat.run(diff, cwd=root, env=env, stdout=subprocess.PIPE)
    if snapshot.returncode:
        _noapp(ctx, f"cannot diff worktree {ctx.worktree}")
        return 0
    _ = patch.write_bytes(snapshot.stdout)
    rc, text = _git(root, "apply", "--check", str(patch))
    if rc != 0:
        _noapp(ctx, "does not apply cleanly")
        out(text.rstrip("\n") + "\n")
        return 0
    stat = _git(root, "apply", "--stat", str(patch))[1].rstrip("\n").split("\n")[-1]
    rc, text = _git(root, "apply", str(patch))
    if rc != 0:
        err(text.rstrip("\n"))
        _noapp(ctx, "git apply failed")
        return 0
    rc, output = _run_accept(ctx.accept, root, accept.ACCEPT_TMO, cfg.command_env())
    output = output.rstrip("\n")
    if rc == 0 and accept_output_ok(output + "\n" if output else "", cfg.accept_fail_re):
        # Acceptance can take minutes. Keep edits made after the applied snapshot.
        current = plat.run(diff, cwd=root, env=env, stdout=subprocess.PIPE)
        if current.returncode or current.stdout != snapshot.stdout:
            out(f"cwgo: worktree kept: cannot confirm {ctx.worktree} still matches the applied patch\n")
        else:
            _ = _run(selfcall.argv("cwwt", "rm", ctx.worktree), root)
        out(f"=== APPLIED {n}:{stat}, main accept=pass, review={rvtag}\n")
        return 0
    rc, text = _git(root, "apply", "-R", str(patch))
    if rc != 0:
        err(text.rstrip("\n"))
        err(f"=== ROLLBACK FAILED {n}: main-tree acceptance failed; changes may remain; patch kept at {patch}")
        err(tail_lines(output, TAIL))
        return 1
    out(f"=== APPLY REVERTED {n}: main-tree acceptance failed\n")
    out(tail_lines(output, TAIL) + "\n")
    return 0


def show(errfile: Path, report: int) -> None:
    """What cwwait prints for one finished worker."""
    base = errfile.with_suffix("")
    text = _read(errfile).splitlines()
    out(f"=== FINISHED: {base.name}\n")
    for ln in text:
        if ln.startswith("[cw "):
            out(ln + "\n")
    for ln in text:
        if ln.startswith("cw: turn limit"):
            out(ln + "\n")
    body = errfile.with_suffix(".out")
    if body.is_file():
        data = body.read_bytes()[-report:] if report > 0 else b""
        out("--- report\n" + data.decode("utf-8", errors="replace") + "\n")


def open_request_hint(n: str, errfile: Path) -> str:
    role, sid = "coder", ""
    for line in _read(errfile).splitlines():
        if not line.startswith("[cw "):
            continue
        try:
            parsed = contract.parse_err_line(line)
        except contract.ContractError:
            continue
        if isinstance(parsed, (contract.MetaLine, contract.MetaLineShort)):
            role = str(parsed.role)
        elif isinstance(parsed, (contract.AskLine, contract.PermLine)):
            sid = parsed.sid
    return (
        f'\n=== OPEN REQUEST from {n}: answer it now (resume: cwgo {n}.fix {role} -r {sid or "<sid>"} <<< "...") '
        f"or close it (cwopen -x {n})\n"
    )


def start(opts: Options, fleet: Path, session: str) -> tuple[str, subprocess.Popen[str]]:
    try:
        fleet.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        msg = f"cannot create {fleet}: {e.strerror}"
        raise GoError(msg) from e
    n, task = reserve_slot(fleet, opts.name)
    try:
        fill_task(task, opts.files)
    except BaseException:
        task.unlink(missing_ok=True)
        raise
    if session:
        _ = (fleet / f"{n}.owner").write_text(f"{session}\n", encoding="utf-8", newline="\n")
    _ = (fleet / f"{n}.pid").write_text(f"{os.getpid()}\n", encoding="utf-8", newline="\n")
    with task.open("rb") as fi, (fleet / f"{n}.out").open("wb") as fo, (fleet / f"{n}.err").open("wb") as fe:
        proc = plat.spawn(selfcall.argv("cw", *opts.args), env=selfcall.env({**os.environ, "CW_NAME": n}),
                          stdin=fi, stdout=fo, stderr=fe)  # fmt: skip
    _ = (fleet / f"{n}.pid").write_text(f"{proc.pid}\n", encoding="utf-8", newline="\n")
    out(f"started {n} (pid {proc.pid}) in {fleet}\n")
    return n, proc


def dry_run(opts: Options) -> int:
    """cw -n: the plan prints here; no fleet files, no background worker."""
    if opts.files:
        data = b""
        for f in opts.files:
            try:
                data += Path(f).read_bytes()
            except OSError as e:
                msg = f"cat: {f}: {e.strerror}"
                raise GoError(msg) from e
    elif not sys.stdin.isatty():
        data = sys.stdin.buffer.read()
    else:
        msg = "no task: give spec files after -- or the task on stdin"
        raise GoError(msg)
    env = selfcall.env(os.environ)
    done = plat.run(selfcall.argv("cw", *opts.args), env=env, input=data, check=False)
    return done.returncode


def run(argv: Sequence[str]) -> int:
    opts = parse_args(argv)
    if any(config.is_settings_file(Path(f)) for f in opts.files):
        raise GoError(config.PRIVATE_SETTINGS)
    if any(a in ("-n", "--dry-run") for a in opts.args):
        return dry_run(opts)
    cfg = config.current_for(*SETTINGS)
    worktree = accept = ""
    root = Path()
    if opts.auto:
        worktree, accept = option_value(opts.args, "-W"), option_value(opts.args, "-T")
        if not (opts.args[:1] == ("coder",) and worktree and accept):
            msg = (
                "-A needs role coder with both -W NAME and -T CMD, e.g. cwgo -A fix1 coder -W fix1 -T 'make test'; "
                "see: cw help fleet"
            )
            raise GoError(msg)
        top = config.project_root(Path.cwd())
        if top is None:
            msg = "-A needs a git repo. Run cwgo from inside the repo (cd there), or drop -A; see: cw help fleet"
            raise GoError(msg)
        root = top
    fleet = config.fleet_dir(cfg)
    n, proc = start(opts, fleet, cfg.lead_session)
    if opts.detach:
        return 0
    rc = exit_code(proc.wait())
    errfile = fleet / f"{n}.err"
    died = not any(ln.startswith("[cw ") for ln in _read(errfile).splitlines())
    if died:
        out(f"=== DIED without a result: {n} (rc={rc}, log: {errfile})\n")
        out(tail_lines(_read(errfile), 5) + "\n" if _read(errfile) else "")
    else:
        show(errfile, WAIT_REPORT)
    (fleet / f"{n}.seen").touch()
    if rc in (3, 4):
        out(open_request_hint(n, errfile))
    if opts.auto and not died:
        return apply_worker(Ctx(fleet, n, root, worktree, accept), cfg)
    return 0


def main(argv: Sequence[str]) -> int:
    try:
        return run(argv)
    except GoError as e:
        err(f"cwgo: {e}")
        return 2
