"""Test review: a fresh reviewer checks test changes before they count as the gate.

`cwtestreview` reviews committed test changes (diff mode) or given test files (files mode); a clean review leaves a
marker under `<log_dir>/test-reviews/`. `cwtestreview --hook` is the PreToolUse hook that denies `git push` while
test changes have no marker; `cw coder -L` runs the files-mode review before the coder starts.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

from cwcrew import config, platform, prompts, runner, selfcall
from cwcrew.out import err, out

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
PUSHY = re.compile(r"\bgit\b.*\bpush\b", re.DOTALL)
WRAPPERS = frozenset({"env", "command", "exec", "sudo", "nice", "time", "nohup", "!"})
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
MAX_DEPTH = 3
CLEAN = re.compile(r"DONE review: (clean|0 blocker\b.*)$")
USAGE = "usage: cwtestreview [-B REF] [-f FILE]... [PATH...] | cwtestreview --hook < PreToolUse event"
SHOWN = 10
SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules"})
GLOBAL_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"})


def enabled(env: Mapping[str, str]) -> bool:
    """CW_TEST_REVIEW from the environment only: a repo's cw.json must not turn the gate off."""
    raw = env.get("CW_TEST_REVIEW")
    return config.load({} if raw is None else {"CW_TEST_REVIEW": raw}, None, None).test_review


def is_test_path(rel: str, patterns: Sequence[str]) -> bool:
    parts = rel.split("/")
    for pat in patterns:
        if pat.endswith("/"):
            if pat[:-1] in parts[:-1]:
                return True
        elif "/" not in pat:
            if fnmatch.fnmatchcase(parts[-1], pat):
                return True
        elif fnmatch.fnmatchcase(rel, pat):
            return True
    return False


def passed(rc: int, report: str) -> bool:
    lines = [ln.strip() for ln in report.splitlines() if ln.strip()]
    if rc != 0 or not lines or CLEAN.match(lines[0]) is None:
        return False
    return not any(ln.startswith("QUESTION:") for ln in lines)


def run_review(args: Sequence[str], task: str, cwd: Path) -> tuple[int, str]:
    """`cw reviewer ARGS` with the task on stdin: (rc, stdout); its stderr stays ours."""
    _ = sys.stderr.flush()
    try:
        done = platform.run(
            selfcall.argv("cw", "reviewer", *args),
            cwd=cwd,
            env=selfcall.env(os.environ),
            input=task,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as e:
        err(f"cwtestreview: cannot start cw reviewer: {e}")
        return 1, ""
    return done.returncode, done.stdout


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def marker_path(cfg: config.Config, key: str, home: Path | None = None) -> Path:
    return config.log_dir(cfg, home) / "test-reviews" / key


def effort(cfg: config.Config) -> str:
    """The reviewer's effort setting, but never below medium: a test review is the gate's own check."""
    return max(cfg.reviewer_effort, "medium", key=config.EFFORT_LEVELS.index)


def gate_config(env: Mapping[str, str], home: Path | None = None) -> config.Config:
    """Env and ~/.claude/cw.json only: a repo's cw.json must not narrow CW_TEST_PATHS for its own push."""
    user = (Path.home() if home is None else home) / ".claude" / "cw.json"
    return config.load(env, user.read_text(encoding="utf-8") if user.is_file() else None, None)


def conclude(cfg: config.Config, key: str, args: Sequence[str], task: str, cwd: Path) -> int:
    """Run the review, print the report; a pass leaves the marker."""
    rc, report = run_review(args, task, cwd)
    out(report if report.endswith("\n") or not report else report + "\n")
    if not passed(rc, report):
        return 1
    mark = marker_path(cfg, key)
    mark.parent.mkdir(parents=True, exist_ok=True)
    _ = mark.write_text(report, encoding="utf-8", newline="\n")
    return 0


# --- diff mode ----------------------------------------------------------------------------------------------------


def test_changes(repo: Path, ref: str, patterns: Sequence[str]) -> tuple[list[str], str] | None:
    """(test files, their diff) of the commits since the merge base with ref; None when ref has no merge base."""
    base = runner.git_out(repo, "merge-base", ref, "HEAD")
    if not base:
        return None
    names = runner.git_out(repo, "diff", "--name-only", "-z", base, "HEAD").split("\0")
    files = [n for n in names if n and is_test_path(n, patterns)]
    if not files:
        return [], ""
    return files, runner.git_out(repo, "diff", base, "HEAD", "--", *files)


def diff_key(diff: str) -> str:
    return sha(diff.encode("utf-8"))


def task_for(files: Sequence[str]) -> str:
    return prompts.TEST_REVIEW + "\n\nTest files:\n" + "".join(f"- {f}\n" for f in files)


def review_diff(ref: str, specs: Sequence[str], cfg: config.Config, cwd: Path) -> int:
    changes = test_changes(cwd, ref, cfg.test_paths)
    if changes is None:
        err(f"cwtestreview: no merge base with {ref}. Pass an existing ref to -B; see: cw help tests")
        return 2
    files, diff = changes
    if not files:
        out(f"cwtestreview: no test changes since {ref}; nothing to review\n")
        return 0
    key = diff_key(diff)
    if marker_path(cfg, key).is_file():
        out(f"cwtestreview: these test changes were already reviewed (clean); marker {key[:12]}\n")
        return 0
    args = ["-e", effort(cfg), *(a for f in specs for a in ("-f", f)), "-B", ref]
    return conclude(cfg, key, args, task_for(files), cwd)


# --- files mode ---------------------------------------------------------------------------------------------------


def expand(paths: Sequence[str], cwd: Path) -> list[Path]:
    found: list[Path] = []
    for p in paths:
        path = cwd / p
        if path.is_dir():
            found += sorted(
                f for f in path.rglob("*") if f.is_file() and not SKIP_DIRS.intersection(f.relative_to(path).parts)
            )
        else:
            found.append(path)
    return found


def files_key(files: Sequence[Path], cwd: Path) -> str:
    pairs = sorted((os.path.relpath(f, cwd).replace(os.sep, "/"), sha(f.read_bytes())) for f in files)
    return sha("".join(f"{rel}\0{digest}\n" for rel, digest in pairs).encode("utf-8"))


def review_files(paths: Sequence[str], specs: Sequence[str], cfg: config.Config, cwd: Path) -> int:
    files = expand(paths, cwd)
    missing = [p for p in paths if not (cwd / p).exists()]  # as given: the user's spelling on every OS
    if missing or not files:
        err(f"cwtestreview: no such test file: {', '.join(missing or paths)}. Fix it; see: cw help tests")
        return 2
    key = files_key(files, cwd)
    if marker_path(cfg, key).is_file():
        out(f"cwtestreview: these test files were already reviewed (clean); marker {key[:12]}\n")
        return 0
    names = [str(f) for f in files]
    args = ["-e", effort(cfg), *(a for f in (*specs, *names) for a in ("-f", f))]
    return conclude(cfg, key, args, task_for([os.path.relpath(f, cwd).replace(os.sep, "/") for f in files]), cwd)


# --- push hook ----------------------------------------------------------------------------------------------------


def _segments(command: str) -> list[list[str]] | None:
    """Simple commands of a shell line, split at ; & | ( ) { } and newlines; None when it does not parse."""
    segs: list[list[str]] = []
    for line in command.splitlines():
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        cur: list[str] = []
        try:
            for tok in lex:
                if (tok and all(c in "();<>|&" for c in tok)) or tok in ("{", "}"):
                    segs.append(cur)
                    cur = []
                else:
                    cur.append(tok)
        except ValueError:
            return None
        segs.append(cur)
    return [s for s in segs if s]


def _strip_prefix(words: list[str]) -> list[str]:
    """Drop leading NAME=value words and wrappers (env, command, exec, sudo, nice, time, nohup)."""
    i = 0
    while i < len(words) and (ASSIGN.match(words[i]) or words[i] in WRAPPERS):
        i += 1
    return words[i:]


def _git_push_dir(words: list[str], here: Path) -> Path | None:
    """The repo dir of a `git ... push` simple command, else None."""
    if not words or Path(words[0]).name.removesuffix(".exe") != "git":
        return None
    where, i = here, 1
    while i < len(words) and words[i].startswith("-"):
        opt, _, inline = words[i].partition("=")
        value = inline or (words[i + 1] if opt in GLOBAL_WITH_VALUE and not inline and i + 1 < len(words) else "")
        if opt in ("-C", "--git-dir", "--work-tree") and value:
            where = where / Path(value).expanduser()
        i += 2 if opt in GLOBAL_WITH_VALUE and not inline else 1
    return where if i < len(words) and words[i] == "push" else None


def push_dirs(command: str, cwd: Path, depth: int = 0) -> list[Path]:
    """The directory of every `git push` in a shell command line (`cd DIR`, `git -C DIR` and `sh -c` followed).

    A line that does not parse but names git and push counts as a push from cwd: the gate fails closed.
    """
    segs = _segments(command)
    if segs is None:
        return [cwd] if PUSHY.search(command) else []
    here, found = cwd, list[Path]()
    for seg in segs:
        words = _strip_prefix(seg)
        if words and words[0] == "cd":
            target = next((w for w in words[1:] if not w.startswith("-")), "")
            here = here / Path(target).expanduser() if target else here
            continue
        if words and Path(words[0]).name in SHELLS and "-c" in words and depth < MAX_DEPTH:
            k = words.index("-c")
            found += push_dirs(words[k + 1], here, depth + 1) if k + 1 < len(words) else []
            continue
        where = _git_push_dir(words, here)
        if where is not None:
            found.append(where)
    return found


def upstream(repo: Path) -> str | None:
    for ref in ("@{u}", "origin/HEAD"):
        if runner.git_out(repo, "rev-parse", "--verify", "-q", ref):
            return ref
    return None


def reason(files: Sequence[str], base: str, where: str) -> str:
    names = ", ".join(files[:SHOWN]) + (f" and {len(files) - SHOWN} more" if len(files) > SHOWN else "")
    return (
        f"cw-crew test review: this push sends test changes that no fresh reviewer has checked: {names}. "
        f"Run: {where}cwtestreview -B {base}. Fix or revert what the review blocks, then run it again and push. "
        "Never edit a test just to make it pass. Only the user may turn the gate off (CW_TEST_REVIEW=0 in the "
        "session environment)."
    )


def decide(event: Mapping[str, object], env: Mapping[str, str], home: Path | None = None) -> str | None:
    """The deny reason, or None when the call may run. Raises ConfigError on a bad setting."""
    if env.get("CW_WORKER") == "1" or not enabled(env):
        return None
    raw = event.get("tool_input")
    if not isinstance(raw, dict):
        return None
    command = str(cast("dict[str, object]", raw).get("command") or "")
    cwd = Path(str(event.get("cwd") or "."))
    for repo in push_dirs(command, cwd):
        base = upstream(repo)
        if base is None:
            continue
        cfg = gate_config(env, home)
        changes = test_changes(repo, base, cfg.test_paths)
        if changes is None or not changes[0]:
            continue
        if marker_path(cfg, diff_key(changes[1]), home).is_file():
            continue
        where = f"cd {shlex.quote(str(repo))} && " if repo != cwd else ""
        return reason(changes[0], "@{u}" if base == "@{u}" else base, where)
    return None


def hook() -> int:
    try:
        event: object = json.loads(sys.stdin.read())
        why = decide(cast("dict[str, object]", event), os.environ) if isinstance(event, dict) else None
    except ValueError as e:  # bad JSON or ConfigError
        # exit 1 is a non-blocking hook error; exit 2 would block every Bash call
        err(f"cwtestreview: {e}")
        return 1
    if why:
        decision = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}
        out(json.dumps({"hookSpecificOutput": decision}))
    return 0


# --- command ------------------------------------------------------------------------------------------------------


def main(argv: Sequence[str]) -> int:
    if list(argv) == ["--hook"]:
        return hook()
    ref, specs, paths = "@{u}", list[str](), list[str]()
    it = iter(argv)
    for a in it:
        if a in ("-B", "-f"):
            value = next(it, "")
            if not value:
                err(f"cwtestreview: {a} needs a value. {USAGE}")
                return 2
            if a == "-B":
                ref = value
            else:
                specs.append(value)
        elif a.startswith("-"):
            err(f"cwtestreview: unknown option {a}. {USAGE}")
            return 2
        else:
            paths.append(a)
    cwd = Path.cwd()
    if paths:
        return review_files(paths, specs, config.current(), cwd)
    return review_diff(ref, specs, gate_config(os.environ), cwd)  # the same test paths as the push hook
