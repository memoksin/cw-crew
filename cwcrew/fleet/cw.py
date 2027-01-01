"""cw: run one headless worker. Task on stdin, report on stdout, one meta line on stderr.
cw scout|coder|reviewer [-M tier] [-P provider] [-C dir] [-W name [-K path]...] [-r session_id] [-t timeout_s] [-e
  auto|low|medium|high] [-w] [-f file]... [-a rule]... [-D dir]... [-S schema.json] < task.md
-S file: JSON Schema for the report (scout, coder). Meta line: schema=pass|FAIL; on pass the
  compact structured_output JSON is the last stdout line. FAIL makes an rc-0 run rc 1. Not persisted: pass it
    again on -r.
-T cmd: acceptance command, run by cw in the worker's dir after a clean finish; result in the meta line
  (accept=pass|FAIL).
-L path (repeatable, coder only): tests the lead wrote. cw hashes them (a dir = every file under it) before the
  worker starts; after a clean finish an edited or deleted one is accept=FAIL(locked) and -T is skipped. Paths are
  relative to the worker's dir. A -r resume keeps the first baseline. CW_ACCEPT: default -T for coders.
-n / --dry-run: plan and route, print what would run (stdout), exit 0; no model process, network call, run log,
  live marker or worktree. Provider readings (Codex/agy quota) come from caches only. --json: the last stdout line is
  one JSON object.
-X (or CW_ESCALATE=1): a coder whose acceptance fails is resumed once with effort raised one level
  (low>medium>high),
  then acceptance reruns; the final meta line shows the effort it ended with. Not done when effort is already
    high or above.
A coder that hits the turn limit is resumed once with a "continue" message (CW_AUTO_CONTINUE, default 1), only if
  that
run changed files and under half of its tool calls failed; otherwise it stops with error_max_turns for the lead.
-W name: run in a git worktree in <repo>/.crew (cwwt create name; reused if it exists). -K: extra ignored path to
  clone
  into it (besides <repo>/.cw-copy). Merge back with: cwwt diff|apply|rm name. A resume (-r) returns to the
    run's dir.
-M tier: luna|sol|astra (Codex, ChatGPT plan quota) or haiku|sonnet|opus (Claude). See the tier block.
CW_PRIORITY=agy:codex:api:claude: first available provider; -M picks only the level. -P forces one provider (also
  without CW_PRIORITY).
  agy (Gemini on the Antigravity CLI, Google AI quota) runs only level-2 scouts and coders, inside a macOS
    sandbox-exec box.
-D dir: extra directory the worker may read (repeatable; e.g. screenshots under /tmp for a review).
-a rule: extra --allowedTools rule the lead approved after a PERMISSION request (e.g. -a 'Bash(rm /abs/file)').
reviewer: read-only, no web. cw inlines the diff to review: -W name = that worktree's changes (cwwt diff),
  -B ref = changes since the merge base with ref, else uncommitted changes (untracked included). -f = specs.
  -p file (repeatable): findings of a prior review round, inlined as <prior-findings>; the reviewer answers each
    fixed / still open.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from cwcrew import (
    accept,
    classify,
    config,
    contract,
    platform,
    profiles,
    prompts,
    rerun,
    routing,
    runner,
    selfcall,
    testreview,
)
from cwcrew import (
    budget as spending,
)
from cwcrew import help as help_
from cwcrew.failure import Failure
from cwcrew.fleet import config_cmd, doctor
from cwcrew.out import err, out
from cwcrew.providers import (
    CODER_ASK,
    HARD,
    RO_ALLOW,
    agy,
    api,
    chat,
    claude,
    codex,
    deny_globs,
    deny_paths,
    sandbox_write,
)
from cwcrew.providers.probe import Prober
from cwcrew.streams.agy import AgyStream
from cwcrew.streams.claude import ClaudeStream
from cwcrew.streams.codex import CodexStream

if TYPE_CHECKING:
    from collections.abc import Sequence

    from cwcrew.contract import JsonValue

USAGE: Final = (
    "usage: cw scout|coder|reviewer [-M tier] [-P provider] [-C dir] [-W name [-K path]...] [-r sid] [-t sec] "
    "[-e auto|low|medium|high] [-w] [-f file]... [-a rule]... [-D dir]... [-B ref] [-p findings]... "
    "[-S schema.json] [-T cmd] [-L path]... [-X] [-n|--dry-run [--json]] < task"
)
OPTSTRING: Final = "C:r:t:wf:p:e:a:W:K:T:D:B:M:S:P:L:Xn"
ROLES: Final = ("scout", "coder", "reviewer")
TASK_STDIN: Final = (
    'cw: task must come on stdin. Pipe it: cw coder < task.md, or cw coder <<< "text"; see: cw help roles'
)
TIERS: Final = ("", "1", "2", "3", "haiku", "sonnet", "opus", "luna", "sol", "astra")
EFFORTS: Final = ("auto", "low", "medium", "high", "xhigh", "max")
LEVEL: Final = {"1": 1, "haiku": 1, "luna": 1, "2": 2, "sonnet": 2, "sol": 2, "3": 3, "opus": 3, "astra": 3}
RULE_FILES: Final = ("AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md")
TITLE_RE: Final = re.compile(r"^\s*(#+\s*)?(goal|task)\s*:?\s*", re.IGNORECASE)
TITLE_MAX: Final = 160
DAY: Final = 86400
SESSION_DAYS: Final = 7  # a session layer untouched this long belongs to a session that has ended
RULES_MAX: Final = 16000  # bytes of repo rules injected into the worker prompt
OK, FAIL, USAGE_RC, QUESTION, PERMISSION = 0, 1, 2, 3, 4


class Stop(Exception):  # noqa: N818 - control flow: exit with this code after printing lines
    def __init__(self, rc: int, *lines: str) -> None:
        super().__init__(rc)
        self.rc: int = rc
        self.lines: tuple[str, ...] = lines


def usage(*before: str) -> Stop:
    return Stop(USAGE_RC, *before, USAGE)


# --- options ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Opts:
    role: str
    base: str = ""
    dir: str = ""
    dir_set: bool = False
    accept: str = ""
    wtname: str = ""
    keep: tuple[str, ...] = ()
    resume: str = ""
    tmo: str = ""
    web: bool = False
    files: tuple[str, ...] = ()
    prior: tuple[str, ...] = ()
    effort: str = "auto"
    granted: tuple[str, ...] = ()
    adddirs: tuple[str, ...] = ()
    tier: str = ""
    schema: str = ""
    forced: str = ""
    escalate: bool = False
    lock: tuple[str, ...] = ()
    dry: bool = False
    json: bool = False


def getopts(args: Sequence[str], spec: str = OPTSTRING) -> list[tuple[str, str]]:
    """bash getopts: clustered flags, `-tVAL` or `-t VAL`, stops at the first non-option or `--`."""
    takes = {c: spec[i + 1 : i + 2] == ":" for i, c in enumerate(spec) if c != ":"}
    found: list[tuple[str, str]] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        if not a.startswith("-") or a == "-":
            break
        j = 1
        while j < len(a):
            c = a[j]
            if c not in takes:
                msg = f"cw: illegal option -- {c}. Drop it or use a flag from the usage below; see: cw help options"
                raise usage(msg)
            if not takes[c]:
                found.append((c, ""))
                j += 1
                continue
            if j + 1 < len(a):
                found.append((c, a[j + 1 :]))
            elif i + 1 < len(args):
                i += 1
                found.append((c, args[i]))
            else:
                msg = f"cw: option requires an argument -- {c}. Give it a value, e.g. -{c} VALUE; see: cw help options"
                raise usage(msg)
            break
        i += 1
    return found


def parse_args(argv: Sequence[str]) -> Opts:
    role = argv[0] if argv else ""
    if role not in ROLES:
        got = f"'{role}'" if role else "nothing"
        msg = (
            f"cw: first argument must be scout, coder or reviewer, got {got}. Run e.g. `cw scout < task.md`; see: "
            "cw help roles"
        )
        raise usage(msg)
    o = Opts(role=role, dir=os.getcwd())  # noqa: PTH109 - bash $PWD
    lists: dict[str, list[str]] = {"K": [], "f": [], "p": [], "a": [], "D": [], "L": []}
    scalar = {"B": "base", "T": "accept", "W": "wtname", "r": "resume", "t": "tmo", "e": "effort", "M": "tier"}
    scalar |= {"S": "schema", "P": "forced"}
    long = [a for a in argv[1:] if a in ("--dry-run", "--json")]
    o = replace(o, dry="--dry-run" in long, json="--json" in long)
    for c, v in getopts([a for a in argv[1:] if a not in ("--dry-run", "--json")]):
        if c in lists:
            lists[c].append(v)
        elif c in scalar:
            o = replace(o, **{scalar[c]: v})
        elif c == "C":
            o = replace(o, dir=v, dir_set=True)
        elif c == "w":
            o = replace(o, web=True)
        elif c == "n":
            o = replace(o, dry=True)
        else:
            o = replace(o, escalate=True)
    return replace(
        o,
        keep=tuple(lists["K"]),
        files=tuple(lists["f"]),
        prior=tuple(lists["p"]),
        granted=tuple(lists["a"]),
        adddirs=tuple(lists["D"]),
        lock=tuple(lists["L"]),
    )


def validate(o: Opts, env: dict[str, str], names: tuple[str, ...] = ()) -> None:  # noqa: C901
    """Option errors exit 2 in bin/cw's order (a bad CW_PRIORITY or -P included)."""
    if o.tmo and (not (o.tmo.isascii() and o.tmo.isdigit()) or o.tmo == "0"):
        raise Stop(
            USAGE_RC,
            f"cw: -t takes seconds, got '{o.tmo}'. Use a positive whole number, e.g. -t 600; see: cw help options",
        )
    if o.tier not in TIERS:
        raise Stop(
            USAGE_RC,
            f"cw: -M takes haiku|sonnet|opus (Claude) or luna|sol|astra (Codex), got '{o.tier}'. Example: -M sonnet; "
            "see: cw help options",
        )
    if o.effort not in EFFORTS:
        raise Stop(
            USAGE_RC, f"cw: -e takes auto|low|medium|high, got '{o.effort}'. Example: -e high; see: cw help options"
        )
    raw = env.get("CW_PRIORITY", "")
    raw = ":".join("codex" if k in names else k for k in raw.split(":"))
    if o.forced in names:
        o = replace(o, forced="codex")
    if raw or o.forced:
        try:
            _ = routing.parse_priority(raw or o.forced)
            if o.forced:
                _ = routing.parse_priority(o.forced)
        except routing.RoutingError as e:
            hint = (
                "-P and CW_PRIORITY take agy, codex, api, claude joined by ':', e.g. codex:claude; see: cw help "
                "providers"
            )
            raise Stop(USAGE_RC, f"cw: {e}. {hint}") from e
    if o.json and not o.dry:
        raise Stop(
            USAGE_RC, "cw: --json goes with -n/--dry-run. Add -n: cw scout -n --json < task; see: cw help doctor"
        )
    if o.role != "reviewer" and o.prior:
        raise Stop(USAGE_RC, "cw: -p is for reviewer. Drop -p or use `cw reviewer -p FILE`; see: cw help roles")
    if o.role == "reviewer" and o.web:
        raise Stop(
            USAGE_RC, "cw: reviewer has no web. Drop -w, or use `cw scout -w` to research online; see: cw help roles"
        )


def compact_schema(o: Opts) -> str:
    if not o.schema:
        return ""
    if o.role == "reviewer":
        raise Stop(USAGE_RC, "cw: -S is for scout and coder. Drop -S for a reviewer; see: cw help options")
    path = Path(o.schema)
    if not path.is_file():
        raise Stop(
            USAGE_RC,
            f"cw: no such schema file: {o.schema}. Fix the -S path (relative to the current dir) or drop -S; see: cw "
            "help options",
        )
    try:
        doc = cast("object", json.loads(path.read_text(encoding="utf-8")))
    except (ValueError, OSError) as e:
        raise Stop(
            USAGE_RC,
            f"cw: schema is not valid JSON: {o.schema}. Fix the JSON in that file or drop -S; see: cw help options",
        ) from e
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False)


# --- task ---------------------------------------------------------------------------------------------------------


def cmdsub(text: str) -> str:
    """`$(...)`: the output without its trailing newlines."""
    return text.rstrip("\n")


def read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="replace")


def resolve(workdir: str, f: str) -> Path:
    """A path as given when absolute (POSIX or drive letter), else under the work dir."""
    if f.startswith("/") or re.match(r"[A-Za-z]:[/\\]", f):
        return Path(f)
    return Path(workdir) / f


def inline(task: str, workdir: str, files: Sequence[str], tag: str) -> str:
    """Inline files so the worker spends no tool turns (each turn resends the whole context) reading them."""
    for f in files:
        p = resolve(workdir, f)
        if config.is_settings_file(p):
            raise Stop(USAGE_RC, config.PRIVATE_SETTINGS)
        if not p.is_file():
            raise Stop(
                USAGE_RC,
                f"cw: no such file: {f}. Fix the -f path (relative to the work dir {workdir}) or drop -f; see: cw "
                "help options",
            )
        task += f'\n\n<{tag} path="{f}">\n{cmdsub(read_text(p))}\n</{tag}>'
    return task


def task_title(task: str) -> str:
    """First non-blank line minus a `goal:` / `task:` prefix, cut to 160 characters."""
    for line in task.splitlines(keepends=True):
        rest = TITLE_RE.sub("", line, count=1)
        if re.search(r"\S", rest):
            return cmdsub(rest[:TITLE_MAX])
    return ""


def cut_diff(diff: str, cap: int) -> str:
    if len(diff) > cap:
        return f"{diff[:cap]}\n[diff cut at {cap} chars: Read the remaining files yourself]"
    return diff


def self_run(*args: str, cwd: str) -> tuple[int, str]:
    """Another cw-crew command (cwwt) in cwd: (rc, stdout); its stderr is ours."""
    _ = sys.stderr.flush()
    try:
        done = platform.run(
            selfcall.argv(*args),
            cwd=cwd,
            env=selfcall.env(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return 1, ""
    return done.returncode, done.stdout


def review_diff(o: Opts, workdir: str, cfg: config.Config) -> str:
    """The diff a fresh reviewer gets inline: the worktree's changes, changes since -B, or the uncommitted ones."""
    if o.wtname:
        rc, d = self_run("cwwt", "diff", o.wtname, cwd=workdir)
        if rc != 0:
            raise Stop(
                USAGE_RC,
                f"cw: cannot diff worktree {o.wtname} (cwwt said why above). List them with `cwwt list`; see: cw "
                "help fleet",
            )
        src = f"worktree {o.wtname}"
    else:
        wd = Path(workdir)
        if not runner.git_out(wd, "rev-parse", "-q", "--git-dir"):
            raise Stop(
                USAGE_RC,
                "cw: reviewer needs a git repo. Run it inside one (-C DIR) or review a worktree with -W NAME; see: "
                "cw help roles",
            )
        start, src = "HEAD", "uncommitted changes"
        if o.base:
            start = runner.git_out(wd, "merge-base", o.base, "HEAD")
            if not start:
                raise Stop(
                    USAGE_RC,
                    f"cw: no merge base with {o.base}. Pass an existing ref to -B (see `git branch -a`) or drop -B; "
                    "see: cw help options",
                )
            src = f"changes since {o.base}"
        d = runner.git_out(wd, "diff", start, runner.tree_snapshot(wd))
    # Reviewers receive the diff before their sandbox starts.
    d = "".join(
        "[cw.json omitted]\n" if config.SETTINGS_REFERENCE.search(part.partition("\n")[0]) else part
        for part in re.split(r"(?m)(?=^diff --git )", d)
    )
    d = cmdsub(d)
    if not d and o.files:
        return "\n\nNo diff (nothing changed): review the inlined files as they are."
    if not d:
        raise Stop(
            USAGE_RC,
            f"cw: nothing to review ({src}). Make changes first, or pass -B REF to review committed ones; see: cw "
            "help roles",
        )
    return f'\n\n<diff of="{src}">\n{cut_diff(d, cfg.review_max)}\n</diff>'


def project_rules(workdir: str, cfg: config.Config) -> str:
    """The work dir's own instruction file (nearest to it, up to the git root), as a <project-rules> block."""
    if not cfg.rules:
        return ""
    top = runner.git_out(Path(workdir), "rev-parse", "--show-toplevel")
    if not top:
        return ""
    d, root = Path(os.path.realpath(workdir)), Path(os.path.realpath(top))
    found = None
    while found is None:
        found = next((d / n for n in RULE_FILES if (d / n).is_file() and not (d / n).is_symlink()), None)
        if d in (root, Path(d.anchor)):
            break
        d = d.parent
    if found is None:
        return ""
    data = found.read_bytes()
    text = cmdsub(data[:RULES_MAX].decode("utf-8", errors="replace"))
    if len(data) > RULES_MAX:
        text += f"\n[cut at {RULES_MAX} bytes: Read {found} for the rest]"
    return f'\n\n<project-rules path="{found}">\n{text}\n</project-rules>'


# --- roles, routing, prompt ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RoleSetup:
    sp: str
    tools: str
    maxt: int
    args: tuple[str, ...]
    ask: tuple[str, ...] = ()


def role_setup(o: Opts, cfg: config.Config) -> RoleSetup:
    if o.role == "scout":
        allow = list(RO_ALLOW)
        tools = "Read,Bash"
        if o.web:
            tools += ",WebFetch,WebSearch"
            allow += ["WebFetch", "WebSearch"]
        args = ("--permission-mode", "dontAsk", "--max-turns", "40", "--allowedTools", *allow)
        return RoleSetup(prompts.SCOUT, tools, 40, args)
    if o.role == "reviewer":
        args = ("--permission-mode", "dontAsk", "--max-turns", "20", "--allowedTools", *RO_ALLOW)
        return RoleSetup(prompts.REVIEWER, "Read,Bash", 20, args)
    cwkill = str(selfcall.BIN / "cwkill")
    sp = prompts.CODER.replace("{cwkill}", cwkill)
    maxt = cfg.max_turns
    args = ("--permission-mode", "auto", "--max-turns", str(maxt), "--allowedTools", f"Bash({cwkill} *)")
    args += ("--disallowedTools", *HARD)
    return RoleSetup(sp, "Read,Edit,Write,Bash", maxt, args, CODER_ASK)


def start_level(o: Opts, cfg: config.Config) -> tuple[int, int]:
    """(level, floor). Without -M a fresh coder or reviewer starts at level 3; a model set for the role keeps 2."""
    if o.tier:
        return LEVEL[o.tier], 0
    if o.role == "scout":
        return 1, 0
    own = cfg.reviewer_model if o.role == "reviewer" else cfg.coder_model
    return (2, 0) if own or o.resume else (3, 2)


@dataclass(frozen=True)
class Route:
    provider: routing.Provider
    model: str
    tier: str  # the -M the caller gave; reruns forward it
    level: str  # what the contract level reads: the level number, else the tier name
    slug: str = ""  # Codex model
    quota: contract.Quota | None = None
    sp_extra: str = ""
    keep_saved: bool = True  # a resumed Claude session keeps the model of its earlier run
    decision: routing.Decision | None = None
    skipped_line: str = ""
    profile: profiles.Profile | None = None


@dataclass(frozen=True)
class Session:
    """What -r tells: the session's kind, its saved Codex model, and the newest run that had it."""

    kind: routing.SessionKind = routing.SessionKind.NONE
    codex_model: str = ""
    prev: Path | None = None
    profile_id: str = ""


def session_of(resume: str, logdir: Path) -> Session:
    if not resume:
        return Session()
    dirs = logdir / "dirs"
    mark = dirs / f"{resume}.codex"
    kind = routing.SessionKind.CLAUDE
    slug = ""
    if mark.is_file():
        kind, slug = routing.SessionKind.CODEX, cmdsub(read_text(mark))
    elif (dirs / f"{resume}.agy").is_file():
        kind = routing.SessionKind.AGY
    needle = f'"session_id":"{resume}"'
    runs = [p for d in (logdir, Path(f"{logdir}-archive")) for p in sorted(d.glob("*.json")) if p.is_file()]
    hits = sorted(str(p) for p in runs if needle in read_text(p))
    profile_id, sep, model = slug.partition("\t")
    return Session(kind, model if sep else slug, Path(hits[-1]) if hits else None, profile_id if sep else "")


def prev_meta(s: Session) -> contract.StatsMeta | None:
    if s.prev is None:
        return None
    meta = s.prev.with_name(s.prev.name.removesuffix(".json") + ".meta")
    try:
        return contract.parse_stats_meta(read_text(meta))
    except (OSError, contract.ContractError):
        return None


def codex_quota(lim: contract.CodexLimits | None) -> contract.Quota:
    five = None if lim is None else lim.five_remaining()
    week = None if lim is None else lim.week_remaining()
    return contract.Quota(home="codex", bucket=codex.BUCKET, five=five, week=week)


def route_priority(o: Opts, cfg: config.Config, prober: Prober, s: Session) -> Route:
    level, floor = start_level(o, cfg)

    def candidate(name: str) -> routing.Candidate:
        return cfg.profiles.get(name) or routing.Provider(name)

    if s.profile_id and s.profile_id not in cfg.profiles:
        raise Stop(USAGE_RC, "cw: saved profile missing")
    request = routing.Request(
        role=routing.Role(o.role),
        level=level,
        floor=floor,
        priority=tuple(candidate(p) for p in cfg.priority),
        grants=bool(o.granted),
        schema=bool(o.schema),
        forced=candidate(o.forced) if o.forced else None,
        pinned=cfg.profiles.get(s.profile_id),
        web=o.web,
        resume_id=o.resume,
        resume_kind=s.kind,
        resume_model=s.codex_model,
        skip=tuple(
            candidate(k) for k in os.environ.get("CW_SKIP", "").split(":") if k in cfg.profiles or k in config.PROVIDERS
        ),
    )
    found = prober.route(request, resolve_key=not o.dry)
    if isinstance(found, routing.NoProvider):
        raise Stop(
            USAGE_RC,
            f"cw: {found.message}. Run `cw doctor` to see what is usable, or choose with -P / CW_PRIORITY; see: cw "
            "help providers",
        )
    line = f"cw: {found.describe()}" if cfg.priority_set else ""
    if isinstance(found.provider, profiles.Profile):
        return Route(
            routing.Provider.CODEX,
            found.model,
            o.tier,
            str(found.level),
            slug=found.model.split("/", 1)[1],
            decision=found,
            profile=found.provider,
            skipped_line=found.describe(),
            sp_extra=codex_note(cfg),
            keep_saved=False,
        )
    base = Route(found.provider, found.model, o.tier, str(found.level), decision=found, skipped_line=line)
    if found.provider is routing.Provider.CODEX:
        lim = prober.codex_limits
        if not prober.catalog_read:
            prober.codex_models = prober.catalog(lim.plan if lim else "")
        slug = found.model.removeprefix("codex/")
        q = codex_quota(lim)
        return replace(base, model=found.model, slug=slug, quota=q, sp_extra=codex_note(cfg), keep_saved=False)
    if found.provider is routing.Provider.AGY:
        five, week = prober.agy_quota
        q = contract.Quota(home="agy", bucket=agy.BUCKET, five=five, week=week)
        return replace(base, model=found.model, quota=q, keep_saved=False)
    return base


def codex_note(cfg: config.Config) -> str:
    b = config.box(cfg, "codex")
    return prompts.codex_box(enabled=b.enabled, network=b.network)


def contract_level(model: str, level: str) -> int:
    """1 explicit (haiku, luna, unknown/small models), 2 shorter (sonnet, sol, agy), 3 minimal (opus, astra)."""
    if model.startswith("codex/"):
        return 3 if level in ("3", "opus", "astra") else 2 if level in ("2", "sonnet", "sol") else 1
    if model.startswith("agy/"):
        return 2
    return 3 if "opus" in model else 2 if "sonnet" in model else 1


def report_for(level: int) -> str:
    text = {1: prompts.REPORT_1, 2: prompts.REPORT_2}.get(level, prompts.REPORT_3)
    return f"{text} {prompts.PROTO}"


def budget_line(provider: routing.Provider, maxt: int, tmo: int) -> str:
    turns = f"{maxt} turns, " if provider in (routing.Provider.CLAUDE, routing.Provider.API) else ""
    return f" Budget: {turns}{max(1, tmo // 60)} min. Plan the work so you finish and report within it."


def finish_prompt(sp: str, level: int) -> str:
    tail = {1: prompts.TAIL_1, 2: prompts.TAIL_2}.get(level, "")
    return sp.replace("@@TAIL@@", tail).replace("@@REPORT@@", report_for(level))


# --- effort -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Effort:
    value: str
    src: contract.EffortSrc


def pick_effort(o: Opts, meta: contract.StatsMeta | None, cfg: config.Config) -> Effort:
    """-e wins; a resume keeps its run's effort; otherwise the role's setting."""
    if o.effort != "auto":
        return Effort(o.effort, contract.EffortSrc.FLAG)
    if meta is not None and meta.effort:
        return Effort(meta.effort, contract.EffortSrc.RESUME)
    by_role = {"scout": cfg.scout_effort, "coder": cfg.coder_effort, "reviewer": cfg.reviewer_effort}
    return Effort(by_role[o.role], contract.EffortSrc.DEFAULT)


# --- the run ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """Everything decided before the worker starts."""

    o: Opts
    cfg: config.Config
    logdir: Path
    workdir: str
    task: str
    spec: str
    tmo: int
    schema: str
    rs: RoleSetup
    route: Route
    sp: str
    contract: int
    effort: Effort
    args: tuple[str, ...]
    ask: tuple[str, ...]
    lock: tuple[tuple[str, str], ...] = ()  # (absolute path, sha256) of every locked file, taken before the run


@dataclass
class Live:
    """Run state that the end of the run reads and updates (rc first of all)."""

    log: Path
    start: int
    tree0: str
    rc: int = 0
    ah: Path | None = None
    sid: str = ""
    tree1: str = ""
    extra_env: dict[str, str] = field(default_factory=dict[str, str])


def run_file(log: Path, ext: str) -> Path:
    return Path(f"{log}.{ext}")


def sweep(logdir: Path, keep_days: int = 30) -> None:
    """The crew pane lists the log dir on every poll: once a day, move run files older than 2 days aside
    and delete archived ones older than keep_days (0 keeps them forever)."""
    stamp = logdir / "dirs" / ".archived"
    age = platform.age_seconds(stamp)
    if age is not None and age < DAY:
        return
    stamp.touch()
    archive = Path(f"{logdir}-archive")
    archive.mkdir(parents=True, exist_ok=True)
    for f in logdir.iterdir():
        a = platform.age_seconds(f)
        if f.is_file() and not f.is_symlink() and f.name != contract.LEDGER and a is not None and a >= 2 * DAY:
            with contextlib.suppress(FileNotFoundError):  # a parallel cw start moved it first
                _ = shutil.move(f, archive / f.name)
    doomed = [
        f
        for f in (archive.iterdir() if keep_days > 0 else ())
        if f.is_file() and not f.is_symlink() and (a := platform.age_seconds(f)) is not None and a >= keep_days * DAY
    ]
    if backfill_ledger(logdir, archive, doomed):  # no stats may be lost: never delete what the ledger lacks
        for f in doomed:
            f.unlink(missing_ok=True)
    live = logdir / "live"
    for f in live.iterdir() if live.is_dir() else ():
        a = platform.age_seconds(f)
        if f.is_file() and a is not None and a >= 2 * DAY:
            f.unlink(missing_ok=True)  # markers of workers killed before .done
    sessions = logdir / "sessions"
    for f in sessions.glob("*.json") if sessions.is_dir() else ():
        a = platform.age_seconds(f)
        if a is not None and a >= SESSION_DAYS * DAY:
            f.unlink(missing_ok=True)  # `cw config set --session` layers of sessions long gone


def ledger_known(path: Path) -> tuple[set[str], set[str]]:
    """Run ids that have a run line, and run ids that have a mark line, in the ledger."""
    runs: set[str] = set()
    marks: set[str] = set()
    with contextlib.suppress(OSError):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            e = contract.parse_ledger_line(line)
            if isinstance(e, contract.LedgerRun):
                runs.add(e.run)
            elif e is not None:
                marks.add(e.run)
    return runs, marks


def finished_runs(logdir: Path, archive: Path) -> dict[str, Path]:
    """run id -> directory, for every archived run and every run in the log dir that has its `.done`."""
    found: dict[str, Path] = {}
    for d in (archive, logdir):
        for f in d.iterdir():
            parts = contract.split_run_file(f.name)
            if parts is not None and parts[1] == "meta" and (d == archive or (d / f"{parts[0]}.done").exists()):
                found[parts[0]] = d
    return found


def backfill_ledger(logdir: Path, archive: Path, doomed: list[Path]) -> bool:
    """Put runs from before the ledger into it: every finished run when stats.jsonl does not exist yet, and any run
    whose files are about to be deleted. False (after one stderr line) when the ledger cannot be written."""
    ledger = logdir / contract.LEDGER
    cands = {} if ledger.exists() else finished_runs(logdir, archive)
    for f in doomed:
        parts = contract.split_run_file(f.name)
        if parts is not None:
            _ = cands.setdefault(parts[0], archive)
    runs, marks = ledger_known(ledger)
    try:
        for base, d in sorted(cands.items()):
            log = d / base
            entry = None if base in runs else ledger_entry(log, done_rc(log))
            if entry is not None:
                platform.append_line(ledger, contract.serialize_ledger_run(entry))
            verdict = read_opt(run_file(log, "verdict"))
            if verdict is not None and base not in marks and (ok := contract.parse_stats_verdict(verdict)) is not None:
                platform.append_line(ledger, contract.serialize_ledger_mark(contract.LedgerMark(base, ok)))
    except OSError as e:
        err(f"cw: stats ledger: {e}. Check that $CW_LOG_DIR is writable; old runs are kept until it is")
        return False
    return True


def read_opt(path: Path) -> str | None:
    try:
        return read_text(path)
    except OSError:
        return None


def done_rc(log: Path) -> int | None:
    text = read_opt(run_file(log, "done"))
    return None if text is None else contract.parse_stats_done(text)


def new_log(logdir: Path, role: str) -> Path:
    log = logdir / f"{time.strftime('%Y%m%d-%H%M%S')}-{role}-{os.getpid()}"
    while run_file(log, "meta").exists():
        log = Path(f"{log}-next")
    return log


def write_meta(p: Plan, live: Live) -> None:
    o, r = p.o, p.route
    m = contract.Meta(
        name=os.environ.get("CW_NAME", ""),
        role=contract.Role(o.role),
        model=r.model,
        provider=contract.Provider(r.provider.value),
        session=config.session_id(os.environ) or "",
        resume=o.resume,
        task=task_title(p.task),
        start=live.start,
        tmo=p.tmo,
        web=o.web,
        pid=os.getpid(),
        effort=p.effort.value,
        effort_src=p.effort.src,
        maxt=p.rs.maxt,
        branch=runner.git_out(Path(p.workdir), "branch", "--show-current"),
        wt=o.wtname,
        cont=os.environ.get("CW_CONT") == "1",
        contract=p.contract,
        quota=r.quota,
        accept=bool(o.accept),
        acc_tmo=accept.ACCEPT_TMO if o.accept else None,
    )
    _ = run_file(live.log, "meta").write_text(
        contract.serialize_meta(contract.stamp_meta(m)), encoding="utf-8", newline="\n"
    )


def worker_env(p: Plan) -> dict[str, str]:
    unset = (
        "CW_API_KEY",
        profiles.KEY_VAR,
        *(x.key_ref[4:] for x in p.cfg.profiles.values() if x.key_ref.startswith("env:")),
    )
    if p.cfg.priority_set or p.route.provider is not routing.Provider.CLAUDE:
        unset += ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
    return runner.scrubbed_env(dict(os.environ), unset)


def bash_path() -> str:
    return shutil.which("bash") or "bash"


def run_claude(p: Plan, live: Live, api_key: str) -> None:
    o, cfg, home = p.o, p.cfg, str(Path.home())
    coder = o.role == "coder"
    b = config.box(cfg, p.route.provider.value)
    paths, globs = deny_paths(cfg, Path.home(), b.deny), deny_globs(cfg, b.deny)
    deny = claude.deny_rules(paths, globs, home, coder=coder)
    wd = Path(os.path.abspath(p.workdir))  # noqa: PTH100 - bash $PWD after cd: logical, not resolved
    box = claude.sandbox_base(enabled=b.enabled, network=b.network)
    if wd.is_dir():
        write = (*sandbox_write(cfg, Path.home(), os.environ.get("TMPDIR", "")), *b.write)
        box = claude.sandbox_settings(
            paths, claude.secret_files(wd, globs), write, o.granted, b.exclude, enabled=b.enabled, network=b.network
        )
    note = prompts.claude_box(enabled=b.enabled, network=b.network)
    sp = " ".join(s for s in (p.sp, note, prompts.SECRETS) if s)
    env = worker_env(p)
    env["CLAUDE_CODE_SHELL"] = bash_path()
    if p.route.provider is routing.Provider.CLAUDE:
        _ = env.setdefault("CLAUDE_CODE_PROMPT_CACHE_TTL", "5m")
    if p.route.provider is routing.Provider.API:
        env["ANTHROPIC_API_KEY"] = api_key
    settings_file, sp_file = run_file(live.log, "settings.json"), run_file(live.log, "sp")
    _ = settings_file.write_text(claude.settings(p.ask, deny, box), encoding="utf-8", newline="\n")
    _ = sp_file.write_text(sp, encoding="utf-8", newline="\n")
    argv = claude.argv(
        settings_file=settings_file, model=p.route.model, sp_file=sp_file, tools=p.rs.tools, extra=p.args
    )
    if p.route.provider is routing.Provider.API and cfg.api_budget_cents is not None:
        dollars, cents = divmod(cfg.api_budget_cents, 100)
        argv.extend(("--max-budget-usd", f"{dollars}.{cents:02d}"))
    job = runner.Job(argv, wd, env, p.task, p.tmo, redact=api_key, exit_grace=runner.EXIT_GRACE)
    done = runner.run(job, live.log, ClaudeStream(runner.now_ms))
    live.rc = done.rc
    _ = run_file(live.log, "json").write_text(
        f"{done.result_line}\n" if done.result_line else "", encoding="utf-8", newline="\n"
    )


def uv_sync(p: Plan) -> dict[str, str]:
    """The Codex sandbox has no network and cannot write uv's cache: sync out here; inside, `uv run` uses .venv."""
    wd = Path(p.workdir)
    if p.o.role != "coder" or not (wd / "uv.lock").is_file() or shutil.which("uv") is None:
        return {}
    uv = shutil.which("uv") or "uv"
    rc = platform.run_limited(
        [uv, "sync", "--frozen", "-q"], timeout=codex.UV_SYNC_SECONDS, cwd=wd, env=p.cfg.command_env()
    )
    if rc != 0:
        err(
            f"cw: uv sync failed in {p.workdir}. Run `uv sync --frozen` there to see why; the worker starts without "
            "a synced .venv"
        )
    tmp = os.environ.get("TMPDIR", "") or "/tmp"  # noqa: S108 - bin/cw's ${TMPDIR:-/tmp}
    return {"UV_NO_SYNC": "1", "UV_CACHE_DIR": f"{tmp}/cw-uv"}


def run_codex(p: Plan, live: Live, models: contract.CodexModels | None, key: str = "") -> None:
    o, cfg = p.o, p.cfg
    sp_file = run_file(live.log, "sp")
    _ = sp_file.write_text(p.sp + "\n", encoding="utf-8", newline="\n")
    b = config.box(cfg, "codex")
    coder = o.role == "coder"
    paths, globs = deny_paths(cfg, Path.home(), b.deny), deny_globs(cfg, b.deny)
    write = (*sandbox_write(cfg, Path.home(), os.environ.get("TMPDIR", "")), *b.write) if coder else ()
    uvenv = uv_sync(p)
    argv = codex.argv(
        slug=p.route.slug, effort=p.effort.value, sp_file=sp_file, web=o.web, coder=coder,
        fs_config=codex.filesystem_config(paths, globs, write), schema=o.schema, resume=o.resume,
        network=b.network, sandboxed=b.enabled,
    )  # fmt: skip
    env = {**worker_env(p), **uvenv, "SHELL": bash_path()}
    profile = p.route.profile
    stream = CodexStream(
        runner.now_ms,
        model=p.route.model,
        win=codex.window(models, p.route.slug),
        schema=bool(p.schema),
        rates=profile.prices.get(p.route.slug) if profile else None,
    )
    with contextlib.ExitStack() as stack:
        if profile:
            target, credential = (
                stack.enter_context(chat.bridge(profile, key, p.route.slug, p.tmo))
                if profile.chat_bridge
                else (profile, key)
            )
            env[profiles.KEY_VAR] = credential
            argv[-1:-1] = target.flags()
        redactions = (key, env[profiles.KEY_VAR]) if profile and profile.chat_bridge else key
        done = runner.run(runner.Job(argv, Path(p.workdir), env, p.task, p.tmo, redact=redactions), live.log, stream)
    live.rc = done.rc
    run = stream.finish().run
    _ = run_file(live.log, "json").write_text(
        contract.serialize_result(run) if run else "", encoding="utf-8", newline="\n"
    )


def run_agy(p: Plan, live: Live, ah: Path) -> str:
    """The whole agy process runs in a sandbox-exec box: agy runs its tools in-process, not through $SHELL."""
    o, cfg, home = p.o, p.cfg, Path.home()
    coder = o.role == "coder"
    b = config.box(cfg, "agy")
    wd = os.path.realpath(p.workdir)
    write = [str(home / ".gemini"), str(ah), "/dev", "/private/var/folders"]
    write += (*sandbox_write(cfg, home, os.environ.get("TMPDIR", "")), *b.write)
    if coder:
        write.insert(0, wd)
    profile = run_file(live.log, "sb") if b.enabled else None
    if profile is not None:
        _ = profile.write_text(
            agy.sandbox_profile(write, deny_paths(cfg, home, b.deny), deny_globs(cfg, b.deny), wd),
            encoding="utf-8",
            newline="\n",
        )
    sp = f"{p.sp} {prompts.agy_box(enabled=b.enabled, coder=coder)}"
    name, text = agy.agent(o.role, web=o.web, system_prompt=sp)
    agy.put_agent(ah / ".gemini" / "antigravity-cli" / "agents", name, text)
    where = f"Workspace: {p.workdir}"
    if o.adddirs:
        where += f" (also readable: {''.join(d + ' ' for d in o.adddirs)})"
    argv = agy.argv(
        profile=profile, prompt=f"{where}.\n\n{p.task}", agent_name=name, model=p.route.model.removeprefix("agy/"),
        settings_json=agy.deny_settings(coder=coder), add_dirs=o.adddirs, resume=o.resume,
    )  # fmt: skip
    env = agy.env(worker_env(p), ah=ah, bash=bash_path())
    stream = AgyStream(runner.now_ms, model=p.route.model)
    done = runner.run(runner.Job(argv, Path(p.workdir), env, None, p.tmo), live.log, stream)
    live.rc = 1 if done.rc == QUESTION else done.rc  # agy model error; in cw rc 3 means QUESTION
    stderr = read_text(run_file(live.log, "err"))
    run = stream.finish(stderr).run
    _ = run_file(live.log, "json").write_text(
        contract.serialize_result(run) if run else "", encoding="utf-8", newline="\n"
    )
    return stderr


# --- after the run ------------------------------------------------------------------------------------------------


def json_text(live: Live) -> str:
    try:
        return read_text(run_file(live.log, "json"))
    except FileNotFoundError:
        return ""


def ledger_entry(log: Path, rc: int | None) -> contract.LedgerRun | None:
    """The run as cwstats reads it from its files; None when the run has no readable `.meta`."""
    try:
        meta = contract.parse_stats_meta(read_text(run_file(log, "meta")))
    except (OSError, contract.ContractError):
        return None
    result = events = None
    with contextlib.suppress(OSError, contract.ContractError):
        result = contract.parse_stats_result(read_text(run_file(log, "json")))
    with contextlib.suppress(OSError):
        events = contract.parse_stats_events(read_text(run_file(log, "events")))
    return contract.LedgerRun(log.name, meta, result, rc, run_file(log, "ask").exists(), events)


def write_done(live: Live) -> None:
    rc = min(max(live.rc, 0), 255)
    platform.atomic_write(run_file(live.log, "done"), contract.serialize_done(contract.Done(rc)))
    entry = ledger_entry(live.log, rc)
    if entry is not None:
        try:
            platform.append_line(live.log.parent / contract.LEDGER, contract.serialize_ledger_run(entry))
        except OSError as e:  # the stats are a side note: never change the run's outcome
            err(f"cw: stats ledger: {e}. Check that $CW_LOG_DIR is writable; the run goes on")


def drop_live(p: Plan, live: Live) -> None:
    (p.logdir / "live" / live.log.name).unlink(missing_ok=True)


def init_sid(live: Live) -> str:
    """The newest `init` event's session id (a run that died before its result)."""
    sid = ""
    try:
        text = read_text(run_file(live.log, "events"))
    except FileNotFoundError:
        return ""
    for line in text.splitlines():
        try:
            ev = contract.parse_event(line)
        except contract.ContractError:
            continue
        if ev.kind == "init":
            sid = ev.sid or ""
    return sid


def lock_baseline(o: Opts, workdir: str, logdir: Path) -> tuple[tuple[str, str], ...]:
    """Hashes of the -L files: a resumed session loads its saved baseline, else the files are hashed now."""
    if not o.lock:
        return ()
    paths = [resolve(workdir, f) for f in o.lock]
    for f, path in zip(o.lock, paths, strict=True):
        if not path.exists():
            raise Stop(
                USAGE_RC,
                f"cw: no such path to lock: {f}. Fix the -L path (relative to the work dir) or drop -L; see: cw help "
                "options",
            )
    saved = logdir / "dirs" / f"{o.resume}.lock"
    if o.resume and saved.is_file():
        pairs = [ln.split("  ", 1) for ln in read_text(saved).splitlines() if "  " in ln]
        return tuple((path, digest) for digest, path in pairs)
    return tuple(accept.hash_files(paths).items())


def show_paths(workdir: str, names: Sequence[str]) -> str:
    """Locked paths relative to the worker's dir when under it, with `/` on every OS (as the lead writes them)."""
    base = Path(workdir)
    return ", ".join(Path(os.path.relpath(n, base) if Path(n).is_relative_to(base) else n).as_posix() for n in names)


def test_gate(o: Opts, cfg: config.Config, task: str) -> None:
    """The locked tests get a test review before the coder starts (a marker answers an unchanged set)."""
    fd, name = tempfile.mkstemp(suffix=".md", prefix="cw-task-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            _ = f.write(task)
        rc = testreview.review_files(o.lock, [name], cfg, Path(o.dir))
    finally:
        Path(name).unlink(missing_ok=True)
    if rc != 0:
        raise Stop(
            FAIL,
            "cw: the locked tests did not pass the test review (report above); fix the tests, then start the coder "
            "again; see: cw help tests",
        )


def lock_setup(o: Opts, cfg: config.Config, task: str, logdir: Path) -> tuple[Opts, str, tuple[tuple[str, str], ...]]:
    """-L (coder only), the CW_ACCEPT default for -T, and the -X warning: (options, task, lock baseline)."""
    lock: tuple[tuple[str, str], ...] = ()
    if o.lock and o.role != "coder":
        err("cw: -L is ignored: only a coder has locked tests. Use `cw coder -L PATH`, or drop -L")
        o = replace(o, lock=())
    if o.role == "coder" and not o.accept and cfg.accept:
        o = replace(o, accept=cfg.accept)
    if o.escalate and (o.role != "coder" or not o.accept):
        err("cw: -X is ignored without -T on a coder. Add -T 'CMD' (or set CW_ACCEPT), or drop -X")
    if o.lock:
        lock = lock_baseline(o, o.dir, logdir)
        if not o.resume and not o.dry and testreview.enabled(os.environ):
            test_gate(o, cfg, task)
        task += f"\n\nLocked: {', '.join(o.lock)}: tests the lead wrote; make them pass, do not edit them."
    return o, task, lock


def record_session(p: Plan, live: Live, sid: str) -> None:
    if not sid:
        return
    dirs = p.logdir / "dirs"
    _ = (dirs / sid).write_text(f"{p.workdir}\n", encoding="utf-8", newline="\n")
    if p.route.slug:
        prefix = p.route.profile.name + "\t" if p.route.profile else ""
        _ = (dirs / f"{sid}.codex").write_text(
            f"{prefix}{p.route.slug}\n", encoding="utf-8", newline="\n"
        )  # a resume stays on Codex
    if p.lock:
        body = "".join(f"{digest}  {path}\n" for path, digest in p.lock)
        _ = (dirs / f"{sid}.lock").write_text(body, encoding="utf-8", newline="\n")
    if p.route.provider is routing.Provider.AGY and live.ah is not None:
        _ = (dirs / f"{sid}.agy").write_text(f"{live.ah}\n", encoding="utf-8", newline="\n")


def forward_flags(p: Plan) -> list[str]:
    """The flags a rerun (auto-continue, escalate) must carry over."""
    o = p.o
    again: list[str] = []
    if o.accept:
        again += ["-T", o.accept]
    if o.schema:
        again += ["-S", o.schema]
    if o.forced:
        again += ["-P", o.forced]
    if o.wtname:
        again += ["-W", o.wtname]
    if o.web:
        again.append("-w")
    if p.route.tier:
        again += ["-M", p.route.tier]
    if o.escalate:
        again.append("-X")
    again += [x for g in o.granted for x in ("-a", g)]
    again += [x for d in o.adddirs for x in ("-D", d)]
    again += [x for f in o.lock for x in ("-L", f)]
    return again


def classify_run(p: Plan, live: Live, text: str) -> classify.Classification:
    stderr = read_text(run_file(live.log, "err")) if run_file(live.log, "err").exists() else ""
    jsonl = read_text(run_file(live.log, "jsonl")) if run_file(live.log, "jsonl").exists() else ""
    return classify.classify(p.route.provider.value, live.rc, contract.result_object(text), stderr, jsonl)


def provider_hop(p: Plan, live: Live, prober: Prober, argv: Sequence[str]) -> int | None:  # noqa: C901, PLR0911
    """A dry provider hands the task to the next one; claude/api failures stop with the reason."""
    decision = p.route.decision
    if decision is None:
        return None
    provider = p.route.provider
    text = json_text(live)
    run = contract.parse_result_loose(text)
    failure = classify_run(p, live, text).failure
    if provider in (routing.Provider.API, routing.Provider.CLAUDE):
        if failure is Failure.LIMIT and provider is routing.Provider.API:
            api.mark_spent(p.logdir)
        elif failure in (Failure.MODEL, Failure.AUTH, Failure.REFUSAL, Failure.UNKNOWN):
            live.rc = live.rc or 1
            stop = routing.next_after(replace(decision, model=p.route.model), failure)
            if isinstance(stop, routing.Stop) and stop.message:
                err(f"cw: {stop.message}")
            return None
    if p.route.profile and run and run.subtype == "usage_limit":
        (p.logdir / "dirs" / f".spent-{p.route.profile.name}").touch()
    dry = rerun.dry_subtype(provider, failure, run)
    if not dry:
        return None
    sid = live.sid or init_sid(live)
    fixed = contract.provider_limit_result(run, session_id=sid, model=p.route.model, subtype=dry)
    platform.atomic_write(run_file(live.log, "json"), contract.serialize_result(fixed))
    live.rc = live.rc or 1
    unchanged = bool(live.tree0) and live.tree1 == live.tree0
    if (p.route.profile or provider is routing.Provider.API) and p.cfg.api_budget_cents:
        err("cw: paid worker stopped; a new allowance requires a manual run")
        return None
    if rerun.can_hop(prober, decision, failure, session_id=sid, unchanged=unchanged):
        write_done(live)
        drop_live(p, live)
        skip = rerun.skip_list(os.environ.get("CW_SKIP", ""), decision.provider.value)
        if provider in (routing.Provider.CODEX, routing.Provider.AGY):
            for cache in () if p.route.profile else (codex.LIMITS, agy.USAGE):
                (p.logdir / "dirs" / cache).unlink(missing_ok=True)
            err(f"cw: {provider} stopped ({fixed.subtype}), no file changes; trying next provider")
            return rerun.again(argv, p.spec, {"CW_SKIP": skip})
        err(f"cw: {provider} stopped ({dry}); trying next provider" + (f", resuming sid={sid}" if sid else ""))
        spec = prompts.CONTINUE_LIMIT if sid else p.spec
        return rerun.again([*argv, "-r", sid], spec, {"CW_SKIP": skip, "CW_CONT": "1"})
    if live.tree0 and live.tree1 != live.tree0:
        err(f"cw: {provider} stopped ({dry}) with file changes; not rerunning. {routing.HANDOFF}")
    return None


def auto_continue(p: Plan, live: Live) -> int | None:
    """Turn limit: resume once with a standard message, only when the segment made progress."""
    left = p.cfg.auto_continue
    run = contract.parse_result_loose(json_text(live))
    if p.o.role != "coder" or not live.sid or left <= 0 or run is None or run.subtype != "error_max_turns":
        return None
    if live.tree1 == live.tree0:
        return None
    try:
        events = contract.parse_events(read_text(run_file(live.log, "events")))
    except (OSError, contract.ContractError):
        return None
    if not accept.made_progress(events):
        return None
    budget = rerun.budget_env(
        routing.Provider.API if p.route.profile else p.route.provider, p.cfg.api_budget_cents, run
    )
    if budget is None:
        err("cw: no confirmed API budget remaining for auto-continuation")
        return None
    err(f"cw: turn limit hit after {int(time.time()) - live.start}s, auto-continuing sid={live.sid} ({left} left)")
    drop_live(p, live)  # no .done for this segment: the resumed run carries on
    args = ["coder", "-r", live.sid, "-t", str(p.tmo), *forward_flags(p)]
    env = {"CW_AUTO_CONTINUE": str(left - 1), "CW_CONT": "1", **budget}
    return rerun.again(args, prompts.CONTINUE_TURNS, env)


def say(line: contract.ErrLine, plain: str) -> None:
    """A `[cw ...]` line through the contract serializer; the plain text when a field does not fit the format."""
    try:
        err(contract.serialize_err_line(line))
    except contract.ContractError:
        err(plain)


def no_json(p: Plan, live: Live) -> int:
    write_done(live)
    drop_live(p, live)
    hint = "; timeout, raise -t or CW_TIMEOUT" if live.rc == platform.TIMEOUT_RC else ""
    err(
        f"cw: worker produced no JSON (rc={live.rc}){hint}; read the log below, then resume with -r "
        "SID; see: cw help exit-codes"
    )
    tail = accept.tail(run_file(live.log, "err"), 5)
    if tail:
        err(tail)
    sid = init_sid(live)
    record_session(replace(p, route=replace(p.route, provider=routing.Provider.CLAUDE)), live, sid)
    return short_result(p, live, sid)


def short_result(p: Plan, live: Live, sid: str) -> int:
    secs = int(time.time()) - live.start
    log = f"{live.log}.err"
    sid_part = f" sid={sid}" if sid else ""
    plain = f"[cw {p.o.role} {p.route.model} rc={live.rc}{sid_part} {secs}s log={log}]"
    say(contract.MetaLineShort(contract.Role(p.o.role), p.route.model, live.rc, sid or None, secs, log), plain)
    return live.rc or 1


def acceptance(p: Plan, live: Live) -> tuple[str, int | None]:
    """Check the -L files, then run -T; on failure maybe escalate once. (meta field, rerun rc or None)."""
    o = p.o
    bad = accept.changed_files(dict(p.lock))
    if bad:
        out(f"\n--- acceptance FAILED (locked): {show_paths(p.workdir, bad)}\n")
        runner.append_event(live.log, contract.Event(kind="accept_end", t=int(time.time()) * 1000, ok=False, rc=1))
        return " accept=FAIL(locked)", None
    if not o.accept:
        return " accept=pass", None
    runner.append_event(live.log, contract.Event(kind="accept", t=int(time.time()) * 1000))
    out_file = run_file(live.log, "accept")
    v = accept.run(
        o.accept,
        Path(p.workdir),
        out_file,
        timeout=accept.ACCEPT_TMO,
        fail_re=p.cfg.accept_fail_re,
        env=p.cfg.command_env(),
    )
    if not v.passed:
        out(f"\n--- acceptance FAILED ({v.why}): {o.accept}\n")
        tail = accept.tail(out_file)
        if tail:
            out(tail + "\n")
        if o.role == "coder" and (o.escalate or p.cfg.escalate) and os.environ.get("CW_ESCALATED") != "1":
            new = accept.next_effort(p.effort.value)
            run = contract.parse_result_loose(json_text(live))
            esid = run.session_id if run else ""
            budget = rerun.budget_env(
                routing.Provider.API if p.route.profile else p.route.provider, p.cfg.api_budget_cents, run
            )
            if budget is None:
                err("cw: no confirmed API budget remaining for escalation")
            elif not new:
                err(f"cw: accept failed, not escalating: effort is already {p.effort.value}")
            elif not esid:
                err("cw: accept failed, not escalating: no session to resume")
            else:
                err(f"cw: accept failed, escalating effort {p.effort.value}→{new}")
                end = contract.Event(kind="accept_end", t=int(time.time()) * 1000, ok=False, rc=v.rc)
                runner.append_event(live.log, end)
                drop_live(p, live)
                args = ["coder", "-r", esid, "-t", str(p.tmo), "-e", new, *forward_flags(p)]
                text = f"{prompts.ESCALATE}\n{accept.tail(out_file)}"
                if p.lock:
                    text += f"\nLocked, do not edit: {show_paths(p.workdir, [n for n, _ in p.lock])}"
                return v.meta, rerun.again(args, text, {"CW_ESCALATED": "1", "CW_CONT": "1", **budget})
    end = contract.Event(kind="accept_end", t=int(time.time()) * 1000, ok=v.passed, rc=v.rc)
    runner.append_event(live.log, end)
    return v.meta, None


def meta_line(p: Plan, live: Live, run: contract.RunResult, extra: tuple[str, str]) -> None:
    acc, sch = extra
    secs = int(time.time()) - live.start
    models = ",".join(m.model for m in run.model_usage)
    u = run.usage
    log = f"{live.log}.json"
    new_in = u.input_tokens + u.cache_creation_input_tokens
    plain = (
        f"[cw {p.o.role} {models} effort={p.effort.value}({p.effort.src.value}) rc={live.rc} {run.subtype}"
        f" sid={run.session_id} turns={run.num_turns} new_in={new_in} cache_r={u.cache_read_input_tokens}"
        f" out={u.output_tokens} denied={len(run.permission_denials)} {secs}s{acc}{sch} log={log}]"
    )
    accepted = None
    if acc:
        m = re.fullmatch(r" accept=FAIL\(rc=(\d+)\)", acc)
        accepted = contract.Accept(passed=acc == " accept=pass", rc=int(m[1]) if m else None, locked="(locked)" in acc)
    line = contract.MetaLine(
        role=contract.Role(p.o.role),
        model=models,
        effort=p.effort.value,
        effort_src=p.effort.src,
        rc=live.rc,
        sub=run.subtype,
        sid=run.session_id,
        turns=str(run.num_turns),
        new_in=new_in,
        cache_r=u.cache_read_input_tokens,
        out=u.output_tokens,
        denied=len(run.permission_denials),
        seconds=secs,
        log=log,
        accept=accepted,
        schema=None if not sch else sch == " schema=pass",
    )
    say(line, plain)


def tojson(v: JsonValue) -> str:
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def finish(p: Plan, live: Live, prober: Prober, argv: Sequence[str]) -> int:  # noqa: C901, PLR0911, PLR0912
    run = contract.parse_result_loose(json_text(live))
    live.sid = run.session_id if run else ""
    record_session(p, live, live.sid)
    live.tree1 = runner.tree_snapshot(Path(p.workdir))
    diff = runner.diff_event(Path(p.workdir), live.tree0, live.tree1)
    if diff is not None:
        runner.append_event(live.log, diff)
    for step in (
        lambda: provider_hop(p, live, prober, argv),
        lambda: auto_continue(p, live),
    ):
        rc = step()
        if rc is not None:
            return rc
    text = json_text(live)
    run = contract.parse_result_loose(text)
    ask = contract.ask_from_report(run.result) if run else None
    if ask is not None:
        try:
            body = contract.serialize_ask(ask)
        except contract.ContractError:
            body = f"{ask.text}\n"
        _ = run_file(live.log, "ask").write_text(body, encoding="utf-8", newline="\n")
    if run is None or run.is_error:
        live.rc = live.rc or 1
    if run is None:
        return no_json(p, live)
    out(contract.result_report(text) + "\n")
    sch = ""
    so = dict(run.extra).get("structured_output")
    if p.schema:
        if isinstance(so, dict):
            sch = " schema=pass"
        else:
            sch = " schema=FAIL"
            if live.rc == 0 and ask is None:
                live.rc = 1  # an open question stays an ask
    acc = ""
    if (p.o.accept or p.lock) and live.rc == 0 and not run.is_error and (ask is None):
        acc, again = acceptance(p, live)
        if again is not None:
            return again
    if sch == " schema=pass" and so is not None:
        out(tojson(so) + "\n")
    write_done(live)
    drop_live(p, live)
    if p.o.wtname:
        wt = contract.WorktreeLine(p.o.wtname, p.workdir)
        say(wt, f"[cw WT {p.o.wtname} dir={p.workdir}  merge: cwwt diff|apply|rm {p.o.wtname}]")
    meta_line(p, live, run, (acc, sch))
    if run.is_error:
        return live.rc
    if ask is not None and ask.kind is contract.AskKind.PERMISSION:
        say(contract.PermLine(run.session_id, ask.text), f"[cw PERM sid={run.session_id} req={ask.text}]")
        for d in run.permission_denials:
            shown = tojson(d.tool_input)[:300]
            say(contract.DeniedLine(d.tool_name, shown), f"[cw DENIED {d.tool_name} {shown}]")
        return PERMISSION
    if ask is not None:
        say(contract.AskLine(run.session_id, ask.text), f"[cw ASK sid={run.session_id} q={ask.text}]")
        return QUESTION
    return live.rc


# --- main ---------------------------------------------------------------------------------------------------------


def read_task(o: Opts) -> str:
    if sys.stdin is None or sys.stdin.isatty():
        if o.role != "reviewer":
            raise Stop(USAGE_RC, TASK_STDIN)
        task = ""
    else:
        task = cmdsub(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    if o.role == "reviewer" and not task:
        task = "Review the diff below."
    if not task:
        raise Stop(USAGE_RC, "cw: empty task. Put the task text on stdin: cw coder < task.md; see: cw help roles")
    return task


def dry_worktree(o: Opts, cfg: config.Config) -> Path:
    """Where `cwwt create` would put worktree -W (cwwt's rule); nothing is created."""
    root = cfg.wt_root
    if not root:
        argv = ["git", "rev-parse", "--git-common-dir"]
        done = platform.run(argv, cwd=o.dir, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
        common = done.stdout.strip()
        top = Path(os.path.normpath(Path(o.dir) / common)).parent if done.returncode == 0 and common else Path(o.dir)
        root = str(top / ".crew")
    return Path(root) / o.wtname


def work_dir(o: Opts, cfg: config.Config, logdir: Path) -> str:
    if o.wtname and o.role == "reviewer":
        rc, path = self_run("cwwt", "path", o.wtname, cwd=o.dir)
        if rc != 0:
            raise Stop(
                USAGE_RC,
                f"cw: no worktree {o.wtname} to review. Create it with `cwwt create {o.wtname}` or run a coder with "
                f"-W {o.wtname} first; list: `cwwt list`",
            )
        return cmdsub(path)
    if o.wtname and o.dry:
        return str(dry_worktree(o, cfg))
    if o.wtname:
        keep = [x for k in o.keep for x in ("-K", k)]
        rc, path = self_run("cwwt", "create", o.wtname, *keep, cwd=o.dir)
        if rc != 0:
            raise Stop(
                USAGE_RC,
                f"cw: worktree setup failed for -W {o.wtname} (cwwt said why above). Fix that, drop -W, or check "
                "`cwwt list`; see: cw help fleet",
            )
        return cmdsub(path)
    saved = logdir / "dirs" / o.resume
    if o.resume and not o.dir_set and saved.is_file():
        return cmdsub(read_text(saved))  # a resumed session must run where it ran before
    return o.dir


def build_plan(argv: Sequence[str]) -> tuple[Plan, Prober]:
    o = parse_args(argv)
    try:
        cfg = config.current().for_role(o.role)
        validate(o, dict(os.environ), tuple(cfg.profiles))
    except config.ConfigError as e:
        raise Stop(USAGE_RC, f"cw: {e}") from e
    schema = compact_schema(o)
    if o.role != "reviewer" and (sys.stdin is None or sys.stdin.isatty()):
        raise Stop(USAGE_RC, TASK_STDIN)
    tmo = int(o.tmo) if o.tmo else cfg.timeout or (3600 if o.role == "coder" else 1200)
    task = read_task(o)
    logdir = config.log_dir(cfg)
    if not o.dry:
        (logdir / "dirs").mkdir(parents=True, exist_ok=True)
        sweep(logdir, cfg.log_keep)
    workdir = work_dir(o, cfg, logdir)
    o = replace(o, dir=workdir)
    spec = task
    task = inline(task, workdir, o.files, "file")
    task = inline(task, workdir, o.prior, "prior-findings")
    if o.role == "reviewer" and not o.resume:
        task += review_diff(o, workdir, cfg)
    o, task, lock = lock_setup(o, cfg, task, logdir)
    rs = role_setup(o, cfg)
    args = rs.args + (("--resume", o.resume) if o.resume else ()) + (("--json-schema", schema) if schema else ())
    ask = rs.ask
    if o.granted:
        args += ("--allowedTools", *o.granted)
        ask = claude.filter_ask(ask, o.granted)
    session = session_of(o.resume, logdir)
    prober = Prober(cfg, logdir, Path.home(), codex_max=cfg.codex_max if cfg.codex_max is not None else 100,
                    dry=o.dry)  # fmt: skip
    route = route_priority(o, cfg, prober, session)
    if route.skipped_line and not o.dry:
        err(route.skipped_line)
    sp = rs.sp + (f" {route.sp_extra}" if route.sp_extra else "") + project_rules(workdir, cfg)
    meta = prev_meta(session)
    saved = meta.model if meta and not o.tier and session.kind is not routing.SessionKind.CODEX else ""
    if saved and route.keep_saved:
        route = replace(route, model=saved)
    level = contract_level(route.model, route.level)
    effort = pick_effort(o, meta, cfg)
    args += ("--effort", effort.value, *(x for d in o.adddirs for x in ("--add-dir", d)))
    if route.provider is routing.Provider.AGY:
        route = replace(route, model=f"{route.model}-{'xhigh' if effort.value == 'max' else effort.value}")
    plan = Plan(o, cfg, logdir, workdir, task, spec, tmo, schema, rs, route,
                finish_prompt(sp, level) + budget_line(route.provider, rs.maxt, tmo),
                level, effort, args, ask, lock)  # fmt: skip
    return plan, prober


def start_run(p: Plan, prober: Prober) -> Live:
    live = Live(new_log(p.logdir, p.o.role), int(time.time()), runner.tree_snapshot(Path(p.workdir)))
    write_meta(p, live)
    if p.route.decision and p.route.decision.skipped:
        runner.append_event(live.log, contract.Event("routing", runner.now_ms(), note=p.route.decision.describe()))
    marker = p.logdir / "live" / live.log.name
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    runner.Heartbeat(live.log).start()
    match p.route.provider:
        case routing.Provider.AGY:
            ah = prober.agy_home or agy.home_dir(p.cfg, Path.home())
            live.ah = ah
            _ = run_agy(p, live, ah)
        case routing.Provider.CODEX:
            run_codex(p, live, prober.codex_models, prober.api_key if p.route.profile else "")
        case routing.Provider.API | routing.Provider.CLAUDE:
            run_claude(p, live, prober.api_key)
    return live


def dry_facts(p: Plan) -> dict[str, JsonValue]:
    """What a run would do, as plain data (no process, no network)."""
    o, cfg, r = p.o, p.cfg, p.route
    home = Path.home()
    b = config.box(cfg, r.provider.value)
    paths, globs = deny_paths(cfg, home, b.deny), deny_globs(cfg, b.deny)
    claude_side = r.provider in (routing.Provider.CLAUDE, routing.Provider.API)
    d = r.decision
    skipped: dict[str, JsonValue] = {s.provider.value: s.reason for s in d.skipped} if d else {}
    order: list[JsonValue] = [*cfg.priority]
    name = r.profile.name if r.profile else r.provider.value
    later: list[JsonValue] = order[order.index(name) + 1 :] if name in order else []
    chars = len(p.sp) + len(p.task)
    return {
        "dry_run": True,
        "role": o.role,
        "provider": name,
        "driver": r.provider.value,
        "capabilities": [*r.profile.capabilities] if r.profile else None,
        "protocol": r.profile.protocol if r.profile else None,
        "remaining_cents": cfg.daily_budget.remaining() if cfg.daily_budget else None,
        "model": r.model,
        "effort": p.effort.value,
        "effort_source": p.effort.src.value,
        "timeout_s": p.tmo,
        "max_turns": p.rs.maxt if claude_side else None,
        "workdir": os.path.abspath(p.workdir),  # noqa: PTH100 - same form the run uses
        "worktree": o.wtname or None,
        "worktree_exists": Path(p.workdir).is_dir(),
        "deny_paths": len(paths),
        "deny_globs": len(globs),
        "deny_tools": len(HARD) if o.role == "coder" else 0,
        "ask_rules": len(p.ask),
        "sandbox_write": len({*sandbox_write(cfg, home, os.environ.get("TMPDIR", "")), *b.write}),
        "sandbox": "off" if not b.enabled else f"on, network {'on' if b.network else 'off'}",
        "accept": o.accept or None,
        "prompt_chars": chars,
        "prompt_tokens_est": (chars + 3) // 4,
        "order": order,
        "skipped": skipped,
        "not_reached": later,
    }


def dry_text(f: dict[str, JsonValue]) -> str:
    """The human form of dry_facts."""
    skipped = f["skipped"]
    why = "; ".join(f"{k}: {v}" for k, v in skipped.items()) if isinstance(skipped, dict) else ""
    later = f["not_reached"]
    wt = f"{f['workdir']}" + (
        "" if not f["worktree"] else " (worktree exists)" if f["worktree_exists"] else " (worktree would be created)"
    )
    lines = [
        "cw dry run: nothing started",
        f"role:     {f['role']}",
        f"provider: {f['provider']}",
        f"model:    {f['model']}",
        f"effort:   {f['effort']} ({f['effort_source']})",
        f"timeout:  {f['timeout_s']}s",
        f"turns:    {f['max_turns'] if f['max_turns'] is not None else 'n/a for this provider'}",
        f"workdir:  {wt}",
        (
            f"deny:     {f['deny_paths']} paths, {f['deny_globs']} globs, {f['deny_tools']} tool rules; "
            f"{f['ask_rules']} ask rules; sandbox write {f['sandbox_write']} paths"
        ),
        f"sandbox:  {f['sandbox']}",
        f"accept:   {f['accept'] or 'none'}",
        f"prompt:   {f['prompt_chars']} chars, ~{f['prompt_tokens_est']} tokens (chars/4)",
        f"order:    {':'.join(str(x) for x in f['order']) if isinstance(f['order'], list) else ''}",
        f"skipped:  {why or 'none'}",
    ]
    if f.get("remaining_cents") is not None:
        lines.append(f"local daily budget: {f['remaining_cents']} cents remaining (estimate)")
    if later:
        lines.append(
            f"unprobed: {', '.join(str(x) for x in later) if isinstance(later, list) else ''} (after the choice)"
        )
    return "\n".join(lines)


def dry_run(p: Plan) -> int:
    facts = dry_facts(p)
    out(dry_text(facts) + "\n")
    if p.o.json:
        out(tojson(facts) + "\n")
    return OK


def run(argv: Sequence[str]) -> int:
    plan, prober = build_plan(argv)
    if plan.o.dry:
        return dry_run(plan)
    ledger = plan.cfg.daily_budget
    paid = plan.route.profile or plan.route.provider is routing.Provider.API
    token = ledger.reserve(plan.cfg.api_budget_cents) if ledger and paid and plan.cfg.api_budget_cents else ""
    live = start_run(plan, prober)
    if paid and plan.cfg.api_budget_cents:
        run_result = contract.parse_result_loose(json_text(live))
        cost = dict(run_result.extra).get("total_cost_usd") if run_result else None
        cents = spending.to_cents(cost)
        if ledger and token:
            try:
                ledger.settle(token, cents)
            except spending.BudgetError:
                live.rc = platform.TIMEOUT_RC if live.rc == platform.TIMEOUT_RC else FAIL
                err("cw: budget settlement failed; reservation retained, no automatic retry")
                write_done(live)
                drop_live(plan, live)
                sid = run_result.session_id if run_result else init_sid(live)
                record_session(plan, live, sid)
                return short_result(plan, live, sid)
        if cents is None:
            live.rc = live.rc or 1
            err("cw: missing usage; cannot confirm remaining budget")
    return finish(plan, live, prober, argv)


def main(argv: Sequence[str]) -> int:
    if argv[:1] == ["doctor"]:
        return doctor.main(argv[1:])
    if argv[:1] == ["config"]:
        return config_cmd.main(argv[1:])
    if argv[:1] == ["help"]:
        return help_.help_main(argv[1:])
    try:
        return run(argv)
    except spending.BudgetError as e:
        err(f"cw: {e}")
        return USAGE_RC
    except Stop as e:
        for line in e.lines:
            err(line)
        return e.rc
