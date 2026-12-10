"""The single check entry: `uv run tools/check.py [--fix] [--only GROUP]... [--staged]`."""

import argparse
import json
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

ROOT = Path(__file__).resolve().parent.parent
GROUPS = ("py", "ts", "sh", "md", "yaml", "plugin")
Group = Literal["py", "ts", "sh", "md", "yaml", "plugin"]
Status = Literal["PASS", "FAIL", "SKIP"]

# Shell files that shellcheck and shfmt must keep clean. Grows as shims replace the bash scripts.
SHELL_FILES: list[str] = sorted(
    str(p.relative_to(ROOT))
    for p in (ROOT / "bin").iterdir()
    if p.is_file() and not p.suffix and not p.name.startswith(".")
)
MD_GLOBS = ["*.md", "docs/**/*.md", "skills/**/*.md"]
EXTENSIONS: dict[Group, tuple[str, ...]] = {
    "py": (".py", ".pyi"),
    "ts": (".ts", ".tsx", ".js", ".mjs", ".json"),
    "sh": (".sh",),
    "md": (".md",),
    "yaml": (".yml", ".yaml"),
    "plugin": (),
}

Runner = Callable[[Sequence[str]], int]
ENGINE_TYPES = ROOT / ".claude-plugin" / "types" / "claude-code" / "index.d.ts"
NO_ENGINE_TYPES = "engine types missing: open one Claude Code session in this repo to write them"


@dataclass(frozen=True)
class Step:
    name: str
    group: Group
    argv: tuple[str, ...]
    fix_argv: tuple[str, ...] | None = None
    skip: str | None = None


@dataclass(frozen=True)
class Options:
    fix: bool = False
    only: frozenset[Group] = field(default_factory=lambda: frozenset(GROUPS))
    staged: bool = False


@dataclass(frozen=True)
class Result:
    name: str
    status: Status
    note: str = ""


def parse_args(argv: Sequence[str]) -> Options:
    parser = argparse.ArgumentParser(prog="check.py", description="Run every repo check.")
    _ = parser.add_argument("--fix", action="store_true", help="apply fixers instead of only checking")
    _ = parser.add_argument("--only", action="append", choices=GROUPS, help="limit to a group (repeatable)")
    _ = parser.add_argument("--staged", action="store_true", help="only staged files, where the tool takes a list")
    ns = parser.parse_args(argv)
    only = cast_groups(ns.only) if ns.only else frozenset(GROUPS)
    return Options(fix=bool(ns.fix), only=only, staged=bool(ns.staged))


def cast_groups(values: list[str]) -> frozenset[Group]:
    return frozenset(g for g in GROUPS if g in values)


def npm_scripts(root: Path) -> frozenset[str]:
    pkg = root / "package.json"
    if not pkg.is_file():
        return frozenset()
    data = cast("object", json.loads(pkg.read_text(encoding="utf-8")))
    if not isinstance(data, dict):
        return frozenset()
    scripts = cast("dict[str, object]", data).get("scripts")
    if not isinstance(scripts, dict):
        return frozenset()
    return frozenset(cast("dict[str, object]", scripts))


def staged_files(root: Path) -> list[str]:
    git = shutil.which("git")
    if git is None:
        return []
    cp = subprocess.run(  # noqa: S603
        [git, "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return [line for line in cp.stdout.splitlines() if line]


def select(files: Sequence[str], group: Group) -> list[str]:
    return [f for f in files if f.endswith(EXTENSIONS[group])]


@dataclass(frozen=True)
class Facts:
    """What the tree and the machine have; decides which steps run."""

    scripts: frozenset[str]
    staged: Sequence[str] | None = None
    have_workflows: bool = False
    have_claude: bool = False
    have_engine_types: bool = True


def build_steps(opts: Options, facts: Facts) -> list[Step]:
    """Return the steps to run, in order. A step with `skip` set is reported but not run."""
    scripts, staged = facts.scripts, facts.staged
    have_workflows, have_claude, have_engine_types = facts.have_workflows, facts.have_claude, facts.have_engine_types
    py = (sys.executable, "-m")
    steps: list[Step] = []

    def files(group: Group, fallback: Sequence[str]) -> tuple[Sequence[str], str | None]:
        if opts.staged and staged is not None:
            picked = select(staged, group)
            return (picked, None if picked else "no staged files")
        return (fallback, None)

    py_files, py_skip = files("py", ["."])
    steps += [
        Step(
            "ruff format",
            "py",
            (*py, "ruff", "format", "--check", *py_files),
            (*py, "ruff", "format", *py_files),
            py_skip,
        ),
        Step(
            "ruff check",
            "py",
            (*py, "ruff", "check", *py_files),
            (*py, "ruff", "check", "--fix", *py_files),
            py_skip,
        ),
        Step("pyright", "py", ("npx", "--no-install", "pyright"), skip=py_skip),
        Step(
            "pytest+coverage",
            "py",
            (*py, "coverage", "run", "-m", "pytest", "-n", "auto"),
            skip=py_skip,
        ),
        Step("coverage report", "py", (*py, "coverage", "report"), skip=py_skip),
    ]

    ts_skip = files("ts", [])[1] if opts.staged and staged is not None else None
    for name, script, fix_argv in (
        ("npm lint", "lint", ("npm", "run", "--silent", "lint", "--", "--fix")),
        ("npm typecheck", "typecheck", None),
        ("npm format:check", "format:check", ("npm", "run", "--silent", "format")),
    ):
        missing = None if script in scripts else f"no npm script '{script}'"
        # tsc and type-aware lint need the engine's declarations, which only a Claude Code session writes.
        no_types = None if have_engine_types or script == "format:check" else NO_ENGINE_TYPES
        steps.append(Step(name, "ts", ("npm", "run", "--silent", script), fix_argv, missing or no_types or ts_skip))

    sh_files = list(SHELL_FILES)
    sh_skip = None if sh_files else "SHELL_FILES is empty"
    if opts.staged and staged is not None and sh_files:
        sh_files = [f for f in sh_files if f in staged]
        sh_skip = None if sh_files else "no staged shell files"
    steps += [
        Step("shellcheck", "sh", ("shellcheck", "--enable=all", *sh_files), skip=sh_skip),
        Step("shfmt", "sh", ("shfmt", "-d", *sh_files), ("shfmt", "-w", *sh_files), sh_skip),
    ]

    steps.append(
        Step(
            "actionlint",
            "yaml",
            ("actionlint",),
            skip=None if have_workflows else "no .github/workflows",
        ),
    )

    md_args = list(MD_GLOBS)
    md_skip = None
    if opts.staged and staged is not None:
        md_args = select(staged, "md")
        md_skip = None if md_args else "no staged files"
    steps.append(
        Step(
            "markdownlint",
            "md",
            ("npx", "--no-install", "markdownlint-cli2", *md_args),
            ("npx", "--no-install", "markdownlint-cli2", "--fix", *md_args),
            md_skip,
        ),
    )

    steps.append(
        Step(
            "plugin validate",
            "plugin",
            ("claude", "plugin", "validate", "."),
            skip=None if have_claude else "claude not on PATH",
        ),
    )
    steps.append(
        Step(
            "plugin test",
            "plugin",
            ("claude", "plugin", "test", "."),
            skip=None if have_claude else "claude not on PATH",
        ),
    )
    return [s for s in steps if s.group in opts.only]


def execute(steps: Sequence[Step], opts: Options, runner: Runner) -> list[Result]:
    results: list[Result] = []
    for step in steps:
        if step.skip is not None:
            results.append(Result(step.name, "SKIP", step.skip))
            continue
        argv = step.fix_argv if opts.fix and step.fix_argv is not None else step.argv
        print(f"\n== {step.name}: {' '.join(argv)}", flush=True)
        rc = runner(argv)
        results.append(Result(step.name, "PASS" if rc == 0 else "FAIL", "" if rc == 0 else f"exit {rc}"))
    return results


def summary(results: Sequence[Result]) -> str:
    width = max((len(r.name) for r in results), default=4)
    lines = ["", f"{'step'.ljust(width)}  status  note", f"{'-' * width}  ------  ----"]
    lines += [f"{r.name.ljust(width)}  {r.status.ljust(6)}  {r.note}".rstrip() for r in results]
    return "\n".join(lines)


def default_runner(argv: Sequence[str]) -> int:
    exe = shutil.which(argv[0])
    if exe is None:
        print(f"check.py: command not found: {argv[0]}", file=sys.stderr)
        return 127
    return subprocess.run([exe, *argv[1:]], cwd=ROOT, check=False).returncode  # noqa: S603


def main(argv: Sequence[str] | None = None, runner: Runner = default_runner) -> int:
    opts = parse_args(sys.argv[1:] if argv is None else argv)
    steps = build_steps(
        opts,
        Facts(
            scripts=npm_scripts(ROOT),
            staged=staged_files(ROOT) if opts.staged else None,
            have_workflows=any((ROOT / ".github" / "workflows").glob("*.y*ml")),
            have_claude=shutil.which("claude") is not None,
            have_engine_types=ENGINE_TYPES.is_file(),
        ),
    )
    results = execute(steps, opts, runner)
    print(summary(results))
    return 1 if any(r.status == "FAIL" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
