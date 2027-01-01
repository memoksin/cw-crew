"""Self-documentation: `cw help [topic]` and `-h`/`--help` of every command. Plain text, 80 columns, no user paths."""

from __future__ import annotations

import re
import textwrap
from dataclasses import MISSING, fields
from typing import TYPE_CHECKING, Final

from cwcrew.config import ENV_PREFIX, Config, field_names
from cwcrew.out import out

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

COLS: Final = 80
HELP_FLAGS: Final = ("-h", "--help")

# --- config: one line of meaning per Config field (a test asserts none is missing) --------------------------------

MEANING: Final[dict[str, str]] = {
    "priority": "provider order, ':' list (env) or list (cw.json), e.g. codex:api:claude; first usable wins",
    "routing": "JSON object of provider lists by role. A higher layer's priority overrides lower routes",
    "codex": "without a priority, 0 selects claude and 1 selects codex:claude",
    "escalate": "1 = a coder whose acceptance fails is resumed once with effort raised one level (-X)",
    "rules": "0 = do not inject the repo's AGENTS.md / CLAUDE.md into the worker prompt",
    "scout_effort": "default effort of scouts (low|medium|high|xhigh|max); -e and a resumed run win",
    "coder_effort": "default effort of coders (low|medium|high|xhigh|max); -e and a resumed run win",
    "reviewer_effort": "default effort of reviewers (low|medium|high|xhigh|max); -e and a resumed run win",
    "scout_model": "Claude model alias or full ID for scouts",
    "coder_model": "Claude model alias or full ID for coders; set, it also keeps them at level 2 (unset: 3)",
    "reviewer_model": "Claude model alias or full ID for reviewers; set, it also keeps them at level 2 (unset: 3)",
    "codex_luna": "model behind Codex tier luna (unset: newest listed in `codex debug models`)",
    "codex_sol": "model behind Codex tier sol (unset: newest listed)",
    "codex_astra": "model behind Codex tier astra (unset: newest listed)",
    "agy_model": "agy (Gemini) model base; cw adds the effort suffix",
    "agy_home": "agy home dir (unset: ~/.claude/cw-agy). Tasks and files read go to Google",
    "api_key": "Anthropic API key for the `api` provider; billed per token; never logged",
    "api_keychain": "macOS keychain item to read the API key from",
    "api_budget_cents": "estimated US cents per api worker including retries, user or env only. May overshoot",
    "accept": "default -T acceptance command for coders (user, session or env only)",
    "mode": "strict or lean; cw only validates it, the orchestrate skill reads it",
    "log_dir": "run logs (unset: ~/.claude/cw-runs); runs older than 2 days move to <dir>-archive",
    "fleet": "fleet dir (unset: <log dir>/fleet/<repo>)",
    "wt_root": "worktree root (unset: <repo>/.crew, added to the repo's .gitignore)",
    "max_turns": "coder turn limit",
    "timeout": "seconds per worker (unset: 3600 coder, 1200 scout and reviewer)",
    "auto_continue": "automatic continuations after the turn limit",
    "review_max": "characters of diff a reviewer gets inline; it reads the rest itself",
    "log_keep": "days archived runs are kept; 0 keeps them forever",
    "codex_max": "percent used (5h or week) at which Codex is skipped (unset: 100 = until spent)",
    "agy_min": "Gemini quota percent left below which agy is skipped",
    "apply_risky": "path regex: a diff touching it needs a clean review before cwgo -A applies",
    "accept_fail_re": "regex: a -T run that exits 0 but prints a matching line is accept=FAIL(output); empty = off",
    "deny": "extra absolute paths and globs (with *) denied to every worker, on top of the defaults",
    "codex_only_deny": "absolute paths and globs denied only to Codex workers (data kept Claude-only)",
    "kill_allow": "command prefixes cwkill may also stop (env only; cw.json cannot widen it)",
    "test_review": "0 = turn off the test review gates (push hook, cw coder -L); env only, cw.json cannot turn it off",
    "test_paths": "test file patterns (`dir/` = any segment, no `/` = basename, else path); env or user cw.json only",
    "creatures": "0 = hide the creature sprites in the crew pane and the Codex board (cards and text stay)",
    "shunt": "0 = turn off the shunt hook (the lead's whole reads of big files go to cwshunt)",
    "shunt_min_lines": "printed lines from which the shunt hook denies a Read or cat/head/tail/less/more/bat/sed",
    "local_cmd": "local model command for cwshunt (user, session or env only). Unset = a scout answers",
    "shunt_readers": "Bash commands the shunt hook checks for how much they print",
    "local_timeout": "seconds before cwshunt drops the local model for a level-1 scout",
    "local_max_load": "percent of cores (1-min load) at which cwshunt skips the local model (+ macOS memory pressure)",
    "local_skip": "command run before the local model; any stdout = use a scout, and that text says why",
    "sandbox": (
        "OS-sandbox box for every provider, a JSON object (env CW_SANDBOX holds it as JSON). Keys: enabled, network "
        "(bool), write, exclude, deny (lists), plus one sub-object per provider (agy, codex, api, claude) with the "
        "same keys. A provider key overrides the global one; lists add (legacy sandbox_write / sandbox_exclude / "
        "codex_only_deny first, then global, then provider); a global exclude replaces sandbox_exclude. "
        "It merges key by key across session, env (CW_SANDBOX) and user cw.json (higher wins per scalar, lists add, "
        "provider objects merge the same way) and is not read from project cw.json (nor sandbox_write / "
        "sandbox_exclude there). Defaults: enabled, network off, but agy keeps network on "
        "(its model traffic shares the box)"
    ),
    "sandbox_write": "extra paths Claude workers' sandbox may write",
    "sandbox_exclude": "Bash command patterns that run outside the sandbox; empty = none",
}


def _default_text(name: str) -> str:
    f = next(f for f in fields(Config) if f.name == name)
    d = f.default if f.default is not MISSING else f.default_factory()  # type: ignore[misc]
    if name == "priority":
        return "codex in Codex, claude otherwise"
    if name in ("codex", "api_key"):
        return "unset"
    if name == "sandbox":
        return "enabled, network off (agy on)"
    if isinstance(d, bool):
        return "1" if d else "0"
    if isinstance(d, tuple):
        return ":".join(d) if d else "none"  # pyright: ignore[reportUnknownArgumentType]
    return "unset" if d in ("", None) else str(d)  # pyright: ignore[reportUnknownArgumentType]


_CODE: Final = re.compile(r"`[^`]*`")


def _wrap(text: str, width: int, first: str, rest: str) -> list[str]:
    """textwrap with a hanging indent; a `code span` never breaks inside."""
    held = _CODE.sub(lambda m: m.group(0).replace(" ", "\x00"), text)
    rows = textwrap.wrap(
        held, width=width, initial_indent=first, subsequent_indent=rest, break_long_words=False, break_on_hyphens=False
    )
    return [w.replace("\x00", " ") for w in rows]


def config_text() -> str:
    intro = (
        "cw settings. Keep them in cw.json; env CW_* is an override. Precedence: session file, env CW_*, "
        "<repo>/.cw-crew/cw.json, ~/.config/cw-crew/cw.json, default. "
        "Each scope reads its legacy .claude/cw.json only when the new file is absent. "
        "cw.json holds the lowercase key (CW_MAX_TURNS -> max_turns). Lists are ':' separated in env "
        "(';' on Windows) and JSON arrays in cw.json. Booleans are 0/1 in env, true/false in cw.json."
    )
    change = (
        "Change them with `cw config`: set KEY VALUE [--user|--project|--session] (default --user), "
        "unset KEY [scope], get [KEY] (effective value and the layer that set it). VALUE is a JSON literal "
        '(true, 40, ["a"]) when it parses, else the env form (priority api:claude). Dotted keys reach the '
        "sandbox object (sandbox.network, sandbox.codex.network); sandbox merges key by key across "
        "session, env and user. The result is validated like a load; on an error nothing is written (exit 2). "
        "--session writes <log dir>/sessions/<id>.json, id from CLAUDE_CODE_SESSION_ID or CODEX_THREAD_ID: "
        "only that session sees it, and it beats env; deleted 7 days after its last change. "
        "test_review and kill_allow are env only; "
        "test_paths is user cw.json or env only."
    )
    examples = [
        "  cw config set priority api:claude --session    # this chat only",
        "  cw config set routing.scout codex:claude",
        "  cw config set --project mode lean",
        "  cw config migrate --dry-run",
        "  cw config set sandbox.network true",
        "  cw config get priority",
        "  cw config unset priority --session",
    ]
    lines = [
        *_wrap(intro, COLS, "", ""),
        "",
        *_wrap(change, COLS, "", ""),
        *examples,
        "",
        "ENV VAR (cw.json key)  default VALUE, then the meaning:",
    ]
    for name in field_names(Config):
        head = f"{ENV_PREFIX + name.upper()} ({name})  default {_default_text(name)}"
        lines.extend(_wrap(head, COLS, "", "    "))
        lines.extend(_wrap(MEANING[name], 76, "    ", "    "))
    return "\n".join(lines) + "\n"


# --- topics -------------------------------------------------------------------------------------------------------

ROLES: Final = """\
cw runs one worker per call; the role fixes its tools. Task text comes on stdin.

  scout     read-only research. Reads, greps, (-w) fetches the web. Writes no
            files. Default effort low, timeout 1200s. Reports inline (15 lines).
  coder     edits files and runs commands in its work dir (-C or cwd, or a
            worktree with -W). Default effort medium, timeout 3600s. Can be
            checked by -T and locked by -L.
  reviewer  read-only review of a git diff (-B ref, default the merge base) or
            -W worktree. -p adds earlier findings. No web, no -S.

Usage:   cw scout|coder|reviewer [options] < task.md
Report:  worker answer on stdout; one `[cw ...]` meta line on stderr with rc,
         sid, turns, log, accept=pass|FAIL(...). Exit codes: cw help exit-codes
Cost:    each role has tiers 1-3 (haiku sonnet opus | luna sol astra). Scouts start
         at 1, coders and reviewers at 3; go lower only for clearly simple
         work (-M). See: cw help providers
"""

OPTIONS: Final = """\
cw scout|coder|reviewer [options] < task

  -M TIER      haiku|sonnet|opus (Claude) or luna|sol|astra (Codex), or 1|2|3
  -P PROVIDER  force this provider order for this run (agy|codex|api|claude,
               ':' separated)
  -C DIR       work dir (default: cwd)
  -W NAME      run in worktree NAME (created if missing, see cwwt)
  -K PATH      with -W: carry this untracked path into the worktree (repeat)
  -r SID       resume session SID (answer a QUESTION/PERMISSION, fix, continue)
  -t SEC       timeout in seconds (default CW_TIMEOUT)
  -e EFFORT    auto|low|medium|high (xhigh, max accepted); default auto
  -w           allow web (scout, coder; not reviewer)
  -f FILE      inline FILE into the task (repeat); saves a read turn
  -a RULE      grant a tool rule once, e.g. -a 'Bash(make deploy)' (repeat)
  -D DIR       extra readable dir (repeat)
  -B REF       reviewer: diff against REF (default: merge base)
  -p FILE      reviewer: earlier findings to check (repeat)
  -S FILE      JSON schema the final answer must match (scout, coder)
  -T CMD       acceptance command run after the coder; rc!=0 -> accept=FAIL
  -L PATH      lock PATH: the coder may not change it (repeat; tests)
  -X           escalate: a failed acceptance resumes once at higher effort
  -n, --dry-run   print the routing decision, run nothing (see: cw help doctor)
  --json       with -n: machine-readable decision
  -h, --help   this text
"""

PROVIDERS: Final = """\
Order: CW_ROUTING or `routing` sets per-role lists. Within each layer, a role
order wins over CW_PRIORITY (colon list, e.g. codex:api:claude) or `priority`;
default `codex` in Codex, `claude` elsewhere. cw uses the first provider that is usable now (installed, key
present, quota left) and can serve the role/tier. -P overrides for one run.
`cw doctor` shows what is usable; `cw scout -n` shows the pick.

  claude  Claude Code CLI on your login. Tiers haiku(1) sonnet(2) opus(3).
          Bash runs in the OS sandbox. DATA: Anthropic.
  api     Claude with CW_API_KEY / CW_API_KEYCHAIN, billed per token.
          DATA: Anthropic.
  codex   official `codex` CLI on a ChatGPT plan. Default in Codex.
          Tiers luna(1) sol(2) astra(3). DATA: OpenAI gets tasks and
          the files workers read. `cwcodex` prints its limits.
  agy     Gemini on the Antigravity CLI. Level 2: scouts and coders at tier 1-2
          only; no reviewer, tier 3, -a, -S. DATA: Google gets tasks and the
          files read; its tool commands keep the network.

Levels: 1 lookups (scout default), 2 simple coding, 3 coder and reviewer default. Without -M, a provider with no
level 3 runs coders and reviewers at level 2. When a provider is spent, the next in the order takes the \
run (same session if possible). A spent api is skipped for 1 h, then one 1-token request checks the \
credit before a task goes there. Secrets: the API key never reaches logs.
"""

FILES: Final = """\
Run files, in $CW_LOG_DIR (default ~/.claude/cw-runs), RUN = <time>-<role>-<n>:
  RUN.meta       start record (role, model, provider, start time)
  RUN.events     one JSON line per step (the crew pane reads it)
  RUN.json       the worker's final result (session_id, usage, report)
  RUN.log        raw worker output
  RUN.ask        open QUESTION/PERMISSION text, one line
  RUN.closed     an ask closed by `cwopen -x` (or the Codex board)
  RUN.stopped    set by the Codex board's crew_kill: the card shows "stopped"
  RUN.done       cw's rc, set when the run ends
  RUN.verdict    lead's ok/bad mark from `cwmark`
  live/          one marker per running worker
  dirs, limits   caches (Codex model catalog, provider limits)
  $CW_LOG_DIR-archive/   runs older than 2 days (kept CW_LOG_KEEP days)
Fleet files, in $CW_FLEET (default $CW_LOG_DIR/fleet/<repo>), NAME = cwgo name:
  NAME.task      the task text given to the worker
  NAME.out       the worker's report (stdout of cw)
  NAME.err       `[cw ...]` meta lines, DENIED/ASK lines, errors
  NAME.pid       pid of the worker's cw
  NAME.seen      cwwait/cwgo already reported this worker
  NAME.patch     diff cwgo -A applied
  .apply.lock/   cwgo -A serializes applies with this dir
Worktrees live in $CW_WT_ROOT (default <repo>/.crew/NAME).
"""

EXIT_CODES: Final = """\
cw scout|coder|reviewer
  0    done (acceptance passed or none)       -> read the report
  1    failed (error, schema or acceptance FAIL) -> read meta line; fix, resume
  2    usage or setup error (message on stderr) -> fix the call
  3    QUESTION: worker needs an answer (.ask)  -> cw coder -r SID ... < answer
  4    PERMISSION: worker needs a blocked call  -> grant with -a or refuse
  142  timeout                                  -> raise -t / CW_TIMEOUT, resume
  other  rc of the worker process (128+N = signal N)
cwgo NAME ROLE ...   same rc as the cw it runs (waits for it); -d returns 0 at
                     once; 2 usage. With -A: 0 whether applied or not; read the
                     `cwgo: applied` / `not applied: why` line.
cwwait               0 a worker reported; 1 fleet idle (nothing to wait for);
                     2 usage / no fleet / stdout is /dev/null
cwls                 0 table printed; 2 no fleet
cwopen               0 requests listed; 1 none open; 2 usage (-x: 1 no such
                     worker)
cwwt                 0 ok; 1 apply with nothing to apply; 2 error (see stderr)
cwkill PID...        0 stopped; 1 no such process; 2 usage/not a PID; 3 refused (not this worker's own \
tree, not in CW_KILL_ALLOW)
cwmark               0 written; 1 cannot write; 2 usage / run not found
cwstats              0 report; 1 no log dir; 2 usage
cwcodex              0 JSON line; 2 no codex; 4 no answer from codex
cw doctor            0 no FAIL; 1 some FAIL; 2 usage
help / -h            0
"""

SAFETY: Final = """\
Worker tiers (cwcrew decides, a lead cannot widen deny):
  deny   never runs: reading credential dirs (~/.ssh, ~/.aws, ...) and secret globs (.env, *.pem, *.key, \
...); extra paths and globs (entries with *) via CW_DENY. Writes outside the work dir fail; the network is \
off in the sandbox.
  ask    a blocked call ends the run with `PERMISSION: Tool(exact call) -- why`.
  allow  the role's tools inside the work dir (scout/reviewer read-only).
Claude Bash runs in the OS sandbox and fails closed: no sandbox (native
Windows) = no run. Never turned off.

PERMISSION / QUESTION flow:
  1. worker stops; cw exits 4 (PERMISSION) or 3 (QUESTION), writes RUN.ask and prints `[cw PERM sid=... \
req=...]` or `[cw ASK sid=... q=...]`, plus a `[cw DENIED ...]` line.
  2. `cwopen` lists unanswered requests (cwwait prints them too).
  3. lead answers by resuming the same session:
       question:    cw coder -r SID <<< "answer text"
       permission:  cw coder -r SID -a 'Bash(exact command)' <<< "APPROVED: run it exactly"
     -a drops the ask rule for that exact call for that run only. Refuse by
     resuming without -a and say why. Fleet: cwgo NAME.fix coder -r SID <<< ...
  4. `cwopen -x NAME` closes a request nobody will answer.
cwkill only stops the worker's own process tree or CW_KILL_ALLOW prefixes;
anything else must be asked as PERMISSION.
"""

FLEET: Final = """\
cwgo [-d] [-A] NAME ROLE [cw options] [-- spec.md...]
    Start cw as fleet worker NAME (task on stdin, spec files prepended), wait,
    print the report. -d: detach, return at once. -A: for a coder with -W and
    -T, apply its worktree diff to the repo when accept=pass and small (else needs a clean review: \
CW_APPLY_RISKY, over 150 lines or 4 files). Run each as its own background call.
cwwait [NAME|FILE.err...]
    Block until one unreported fleet worker finishes; print its meta lines and
    report, then open requests. With names or files: wait for those. Exit 1 when idle.
cwls
    One line per fleet worker: running, done, FAILED, TIMEOUT, QUESTION,
    PERMISSION, DIED, +ACCEPT_FAIL, "(answered)", "reported".
cwopen [-x NAME...]
    List unanswered QUESTION/PERMISSION requests with the resume command;
    -x closes them. -q SID ERRFILE: exit 0 if answered (internal).
cwwt create|path|diff|apply|rm|list NAME
    Git worktrees under $CW_WT_ROOT for coders: create (carries uncommitted
    changes), path, diff [--numstat|--binary], apply (to the repo), rm, list.
cwmark NAME|SID|LOGBASE ok|bad ["note"]
    Lead's verdict on a run, read by cwstats.
cwstats [--days N] [--export]
    Local report over $CW_LOG_DIR: success, timeout, escalation, cost per
    role/model/effort. --export: numbers only, safe to share.
cwkill PID...
    Stop a process a worker started. See: cw help safety
cwcodex
    Codex plan limits as one JSON line {five, week, plan}; no model call.
cw doctor [--json]
    Setup check. See: cw help doctor
"""

DOCTOR: Final = """\
cw doctor [--json]
    One line per check: OK / WARN / FAIL + what to do. Python, claude, git,
    sandbox, config parse, log dir, provider order and each provider's state,
    API key. No model call, nothing sent out. rc 0 when no FAIL, 1 otherwise.
cw ROLE -n [--json]   (--dry-run)
    Run the whole routing and print the decision (provider, model, effort,
    work dir, allowed tools, deny lists) without starting a worker. Use it to
    check a plan before spending tokens. Task still comes on stdin.
    Codex/agy quota comes from the last cached reading, not a live query:
    a limit hit since then can route the real run elsewhere.
Smoke test: cw scout <<< "Reply ok. No tools."  -> meta line rc=0
"""

TESTS: Final = """\
Test review: tests are the gate, so a fresh reviewer checks every test change.
What it checks: BLOCKER for a change that weakens what a test proves (assert
loosened or removed, expected value bent to the current output, case or OS
skipped, xfail, timeout or threshold raised, a mock that bypasses the code,
broad except, sleep timing) and for a new test that passes without the
feature; SUGGEST for missing edge and error cases. A test change that follows
an explained behavior change in the code diff is fine.
Gate 1, git push: the plugin's PreToolUse hook denies `git push` while the
committed test changes since the upstream have no clean review. Run
`cwtestreview -B @{u}`, fix or revert what it blocks, run it again, push.
After a blocked review, commit the fixes and repeat the same command.
On a clean branch, cw saves complete blocker reports in $CW_LOG_DIR/test-blockers.
A descendant that changes only previously reviewed paths gets a focused check
of the blockers and any regressions in the fixes. Each prior location needs
an explicit fixed verdict. An unchanged blocked commit reuses the refusal.
New paths, a changed merge base or specs, and incomplete history get a full review.
Gate 2, cw coder -L PATH: before the coder starts (not on -r, not on -n), the
locked files get the same review with the coder's task as context. Not clean:
the report is printed and the coder does not start; fix the tests, run again.
cwtestreview [-B REF] [-f FILE]... [PATH...]
    No PATH: reviews the test files changed since the merge base with REF
    (default @{u}, committed changes only). PATH...: reviews those test files
    or every file in those dirs as they are on disk. -f adds spec files.
    Effort: CW_REVIEWER_EFFORT, at least medium. rc 0 clean, 1 not clean.
Marker: a clean report is saved as $CW_LOG_DIR/test-reviews/<sha256 of the
test diff, or of the files' paths and contents>; the same changes are not
reviewed twice, any other change is.
CW_TEST_REVIEW=0 (environment only; cw.json cannot) turns both gates off;
only the user sets it. CW_TEST_PATHS: os.pathsep list of patterns for what
counts as a test file (default tests/ test/ __tests__/ spec/ test_* *_test.*
*.test.* *.spec.*): `dir/` matches any directory segment, a pattern without
`/` is a glob on the basename, any other is a glob on the whole path. Read
from the environment and ~/.config/cw-crew/cw.json only: a repo cannot narrow it.
"""

TOPICS: Final[dict[str, tuple[str, Callable[[], str] | str]]] = {
    "roles": ("scout, coder, reviewer", ROLES),
    "options": ("every cw flag", OPTIONS),
    "providers": ("order, levels, where data goes", PROVIDERS),
    "config": ("every CW_* env knob and cw.json key, `cw config`", config_text),
    "files": ("run files and fleet files", FILES),
    "exit-codes": ("every rc of cw, cwgo, cwwait, ... and what to do", EXIT_CODES),
    "safety": ("deny/ask/allow, PERMISSION/QUESTION flow", SAFETY),
    "fleet": ("cwgo cwwait cwls cwopen cwwt cwmark cwstats cwkill cwcodex", FLEET),
    "doctor": ("cw doctor and --dry-run", DOCTOR),
    "tests": ("test review: cwtestreview, the push hook, cw coder -L", TESTS),
}


_LABEL: Final = re.compile(r"^(\s*\S+(?: \S+)*?\s{2,})\S")  # "  label      text": text column
_MARKER: Final = re.compile(r"^(\s*(?:\d+\.|[-*])\s+)\S")  # "  1. text", "- text"


def _hang(ln: str) -> str:
    """Indent for the continuation lines of one long line: under its text column, else under its first word."""
    m = _LABEL.match(ln) or _MARKER.match(ln)
    if m and len(m.group(1)) <= COLS // 2:
        return " " * len(m.group(1))
    return ln[: len(ln) - len(ln.lstrip())]


def fit(text: str) -> str:
    """Wrap lines over COLS at word breaks; continuation lines align with the line's text column."""
    rows: list[str] = []
    for ln in text.split("\n"):
        if len(ln) <= COLS:
            rows.append(ln)
            continue
        rows.extend(_wrap(ln, COLS, "", _hang(ln)))
    return "\n".join(rows)


def topic_text(name: str) -> str:
    body = TOPICS[name][1]
    return fit(body() if callable(body) else body)


def index() -> str:
    width = max(len(n) for n in TOPICS)
    rows = "".join(f"  {n:<{width}}  {d}\n" for n, (d, _) in TOPICS.items())
    return (
        "cw: run AI workers (scout, coder, reviewer) on Claude, Codex, Gemini.\n"
        "Task on stdin: cw scout|coder|reviewer [options] < task.md\n\n"
        f"cw help TOPIC; topics:\n{rows}\n"
        "Every command takes -h/--help: cw cwgo cwwait cwls cwopen cwwt cwkill cwmark cwstats cwcodex\n"
    )


def help_main(argv: Sequence[str]) -> int:
    """`cw help [topic]`."""
    if not argv:
        out(index())
        return 0
    name = argv[0]
    if name not in TOPICS:
        out(f"cw help: no topic {name!r}\n\n{index()}")
        return 2
    out(topic_text(name))
    return 0


# --- per-command help ---------------------------------------------------------------------------------------------

_SEE: Final = "\nsee: cw help {}\n"

COMMANDS: Final[dict[str, str]] = {
    "cw": (
        "usage: cw scout|coder|reviewer [options] < task\n"
        "       cw doctor [--json] | cw config get|set|unset ... | cw help [topic]\n\n"
        "Run one worker; the task is stdin. Report on stdout, `[cw ...]` meta line on stderr.\n\n"
        "options:\n"
        + OPTIONS.split("\n", 2)[2]
        + "\nexit codes: 0 done, 1 failed, 2 usage, 3 QUESTION, 4 PERMISSION, 142 timeout\n"
        "files: writes $CW_LOG_DIR/RUN.{meta,events,json,log,ask,done}; reads cw.json\n\n"
        "examples:\n"
        '  cw scout <<< "List the public functions in src/api.py"\n'
        '  cw coder -M sonnet -W fix1 -T "make test" < spec.md\n' + _SEE.format("roles | options | exit-codes")
    ),
    "cw config": (
        "usage: cw config get [KEY]\n"
        "       cw config set KEY VALUE [--user|--project|--session]\n"
        "       cw config unset KEY [--user|--project|--session]\n"
        "       cw config migrate [--dry-run]\n\n"
        "Read or change cw.json settings. Default scope is --user (~/.config/cw-crew/cw.json); --project is\n"
        "<repo>/.cw-crew/cw.json; --session is <log dir>/sessions/<id>.json, id from CLAUDE_CODE_SESSION_ID\n"
        "or CODEX_THREAD_ID, and applies to that session only (beats env). get prints the effective value\n"
        "and the layer (session, env, project, user, default). VALUE: a JSON literal when it parses, else the\n"
        "env form. Dotted keys reach sandbox (sandbox.network).\n"
        "migrate moves CW_* from ~/.claude/settings.json env into ~/.config/cw-crew/cw.json (env won before, so\n"
        "it replaces the same key there; removed knobs are dropped; CW_KILL_ALLOW, CW_TEST_REVIEW and unknown\n"
        "CW_* stay). It backs up settings.json first, prints one line per var (never a value), --dry-run\n"
        "writes nothing. Open Claude Code sessions keep the old env until restart.\n\n"
        "exit codes: 0 done, 2 usage, bad value or no session id; the file is left untouched\n"
        "files: reads and writes cw.json (atomic)\n\n"
        "examples:\n"
        "  cw config set priority api:claude --session\n"
        "  cw config set --project mode lean\n"
        "  cw config get priority\n" + _SEE.format("config")
    ),
    "cw doctor": (
        "usage: cw doctor [--json]\n\n"
        "Check the setup: python, claude, git, sandbox, config, log dir, providers, API key.\n"
        "No model call.\n\n"
        "options:\n  --json       one JSON object {ok, checks[]} instead of lines\n"
        "  -h, --help   this text\n\n"
        "exit codes: 0 no FAIL, 1 a FAIL, 2 usage\nfiles: none written\n\n"
        "example:\n  cw doctor\n" + _SEE.format("doctor")
    ),
    "cwgo": (
        "usage: cwgo [-d] [-A] NAME scout|coder|reviewer [cw options...] [-- spec.md...]\n\n"
        "Start a cw worker as fleet worker NAME, wait for it, print its report.\n\n"
        "options:\n  -d           detach: start and return 0 at once (use cwwait later)\n"
        "  -A           auto-apply: coder with -W and -T; apply the worktree diff when accept=pass\n"
        "  -n, --dry-run  (cw option) print the plan only\n"
        "  -h, --help   this text\n"
        "  cw options   passed through, see cw -h; spec files after `--` are prepended to the task\n\n"
        "exit codes: same as the cw it runs (0 1 3 4 142); 2 usage\n"
        "files: $CW_FLEET/NAME.{task,out,err,pid,seen,patch}\n\n"
        "examples:\n"
        '  cwgo fix1 coder -W fix1 -T "make test" -- spec.md <<< "Do the task"\n'
        '  cwgo -d scan scout <<< "Where is X defined?"\n' + _SEE.format("fleet | exit-codes")
    ),
    "cwwait": (
        "usage: cwwait [NAME|FILE.err...]\n\n"
        "Block until one unreported fleet worker finishes; print its meta lines and report, then open "
        "QUESTION/PERMISSION requests. With NAME or FILE.err args show the first ready report (missing file: rc 2). "
        "Only the displayed fleet report is marked seen. You can still replay it by name. "
        "Run it in the background, "
        "never with stdout to /dev/null.\n\n"
        "options:\n  -h, --help   this text\n\n"
        "exit codes: 0 reported, 1 fleet idle, 2 usage / no fleet / stdout is /dev/null\n"
        "files: reads $CW_FLEET/NAME.{err,out,pid}; touches NAME.seen\n\n"
        "example:\n  cwwait\n" + _SEE.format("fleet | exit-codes")
    ),
    "cwls": (
        "usage: cwls\n\n"
        "One line per fleet worker: name, state (running, done, FAILED, TIMEOUT, MAX_TURNS, QUESTION, PERMISSION, "
        "DIED; +ACCEPT_FAIL), info, ·reported.\n\n"
        "options:\n  -h, --help   this text\n\n"
        "exit codes: 0, 2 no fleet dir\nfiles: reads $CW_FLEET/*.err, .pid, .seen\n\n"
        "example:\n  cwls\n" + _SEE.format("fleet")
    ),
    "cwopen": (
        "usage: cwopen [-x NAME...]\n       cwopen -q SID ERRFILE\n\n"
        "List unanswered QUESTION/PERMISSION requests with the resume command.\n\n"
        "options:\n  -x NAME...   close the requests of these workers (nobody will answer)\n"
        "  -q SID ERRFILE  exit 0 when answered or closed, 1 otherwise (internal)\n"
        "  -h, --help   this text\n\n"
        "exit codes: 0 requests listed / closed, 1 none open (or no such worker with -x),\n2 usage\n"
        "files: reads $CW_FLEET/NAME.err and $CW_LOG_DIR/RUN.ask; -x renames .ask to\n.closed\n\n"
        "example:\n  cwopen\n" + _SEE.format("safety")
    ),
    "cwwt": (
        "usage: cwwt create|path|diff|apply|rm|list NAME\n\n"
        "Git worktrees under $CW_WT_ROOT (default <repo>/.crew) for coders.\n\n"
        "subcommands:\n  create NAME [-K PATH]...  new worktree, carries uncommitted changes and PATHs\n"
        "  path NAME     print its directory\n"
        "  diff NAME [--numstat|--binary]  changes since creation\n"
        "  apply NAME    apply its changes to the repo\n"
        "  rm NAME       remove it\n  list          list worktrees\n"
        "  -h, --help    this text\n\n"
        "exit codes: 0 ok, 1 apply with nothing to apply, 2 error (message on stderr)\n"
        "files: $CW_WT_ROOT/NAME, base record per worktree; adds .crew/ to .gitignore\n\n"
        "example:\n  cwwt create fix1 && cwwt diff fix1 --numstat\n" + _SEE.format("fleet")
    ),
    "cwkill": (
        "usage: cwkill PID...\n\n"
        "Stop processes. Only for a cw worker: allowed are its own descendants and commands starting with a "
        "CW_KILL_ALLOW prefix. Everything else is refused.\n\n"
        "options:\n  -h, --help   this text\n\n"
        "exit codes: 0 stopped, 1 no such process, 2 usage / not a PID,\n3 refused (ask with PERMISSION)\nfiles: "
        "none\n\n"
        "example:\n  cwkill 12345\n" + _SEE.format("safety")
    ),
    "cwmark": (
        'usage: cwmark NAME|SID|LOGBASE ok|bad ["note"]\n\n'
        "Record your verdict on a run (was the result correct); cwstats uses it.\n\n"
        "options:\n  -h, --help   this text\n\n"
        "exit codes: 0 written, 1 cannot write, 2 usage / run not found\n"
        "files: writes $CW_LOG_DIR/RUN.verdict\n\n"
        '  example:\n  cwmark fix1 ok "tests pass"\n' + _SEE.format("files")
    ),
    "cwstats": (
        "usage: cwstats [--days N] [--export]\n\n"
        "Local report over the run logs in $CW_LOG_DIR: success, timeout, escalation, cost per role, model, effort.\n\n"
        "options:\n  --days N     look back N days (default 14)\n"
        "  --export     numbers-only JSON, safe to share (no tasks, paths, ids)\n"
        "  -h, --help   this text\n\n"
        "exit codes: 0, 1 no log dir, 2 usage\nfiles: reads $CW_LOG_DIR/*.{json,done,verdict,meta}\n\n"
        "example:\n  cwstats --days 7\n" + _SEE.format("files")
    ),
    "cwcodex": (
        "usage: cwcodex\n\n"
        'Codex plan limits as one JSON line {"five":..,"week":..,"plan":..}. No model call.\n\n'
        "options:\n  -h, --help   this text\n\n"
        "exit codes: 0 printed, 2 codex not on PATH, 4 no answer from codex\nfiles: none\n\n"
        "example:\n  cwcodex\n" + _SEE.format("providers")
    ),
    "cwtestreview": (
        "usage: cwtestreview [-B REF] [-f FILE]... [PATH...]\n       cwtestreview --hook < PreToolUse event\n\n"
        "A fresh reviewer checks test changes (see: cw help tests). No PATH: the test files changed since the merge "
        "base with REF (default @{u}). PATH...: those test files or dirs as they are on disk. A clean report writes "
        "a marker, so the same changes are reviewed once. Commit fixes and repeat the command for a focused "
        "follow-up (see: cw help tests). --hook is the plugin's PreToolUse hook: it denies "
        "`git push` while committed test changes have no clean review.\n\n"
        "options:\n  -B REF       base of the diff (default @{u})\n"
        "  -f FILE      spec file the reviewer reads too (repeatable)\n"
        "  --hook       read a hook event on stdin, print a deny decision or nothing\n"
        "  -h, --help   this text\n\n"
        "exit codes: 0 clean or nothing to review, 1 not clean, 2 usage\n"
        "files: $CW_LOG_DIR/test-reviews/<key>\n\n"
        "example:\n  cwtestreview -B @{u}\n" + _SEE.format("tests")
    ),
    "cwshunt": (
        "usage: cwshunt FILE < question\n       cwshunt --hook < PreToolUse event\n\n"
        "Answer one question about a big file without the lead reading it. A local model answers "
        "(CW_LOCAL_CMD); a CW_LOCAL_SKIP reason, a busy machine or a failed local run send it to a level-1 cw scout, "
        "and the first stdout line says why. --hook is the plugin's PreToolUse hook: it denies the lead's "
        "Read, cat or sed that would print CW_SHUNT_MIN_LINES+ lines and names this command.\n\n"
        "options:\n  --hook       read a hook event on stdin, print a deny decision or nothing\n"
        "  -h, --help   this text\n\n"
        "exit codes: 0 answered, 2 usage or unreadable file; a scout's own exit code after a fallback\n"
        "files: reads FILE and cw.json\n\n"
        "example:\n  cwshunt src/big.py <<< 'Which function parses the config?'\n" + _SEE.format("config")
    ),
    "cwwake": (
        "usage: cwwake --hook [--claude] < PostToolUse or Stop event\n\n"
        "The async PostToolUse hook watches a detached cwgo launch for up to one hour. It sends a short "
        "context update for the first matching completion and leaves the report for cwwait. It cannot "
        "wake an idle thread.\n\n"
        "When a worker finishes with an unread report, the Claude Code and Codex Stop hooks block "
        "the stop once with a reason naming the worker and `cwwait`, so the lead continues. Never blocks inside a "
        "Stop continuation, while workers only run, or twice for one worker (NAME.woke); any error prints {}.\n\n"
        "options:\n  --hook       read an event on stdin, print context, a Stop decision or {}\n"
        "  --claude     check the Claude session instead of the Codex thread\n"
        "  -h, --help   this text\n\n"
        "exit codes: 0, 2 usage\nfiles: reads $CW_FLEET/NAME.{err,pid,seen}, the run's .meta; writes NAME.woke\n\n"
        'example:\n  echo \'{"cwd": "."}\' | cwwake --hook\n' + _SEE.format("fleet")
    ),
    "cwboard": (
        "usage: cwboard [--claude]\n\n"
        "MCP server (stdio, newline-delimited JSON-RPC) of the Codex plugin: tool crew_board opens the live crew "
        "board in the Codex app, crew_panel serves it for T3 Code's browser, crew_status lists the workers, "
        "crew_detail shows steps, report and acceptance output, "
        "crew_kill stops one live cw worker, crew_close_ask closes its open ask. The app starts it from "
        "codex/mcp.json. The Claude Code plugin starts it with --claude, for hosts that draw MCP Apps (T3 Code).\n\n"
        "options:\n  --claude     the lead is $CLAUDE_CODE_SESSION_ID when the host sends no threadId\n"
        "  -h, --help   this text\n\n"
        "exit codes: 0 stdin closed\nfiles: reads $CW_LOG_DIR run files; writes RUN.stopped (crew_kill), "
        "RUN.closed (crew_close_ask)\n\n"
        "example:\n  cwboard < requests.jsonl\n" + _SEE.format("fleet")
    ),
}


def wants_help(name: str, argv: Sequence[str]) -> bool:
    """`-h`/`--help` where the command expects an option: first arg (second for `cw ROLE`, `cwwt SUB`)."""
    return any(a in HELP_FLAGS for a in argv[: 2 if name in ("cw", "cwwt") else 1])


def command_help(name: str, argv: Sequence[str]) -> str | None:
    key = f"cw {argv[0]}" if name == "cw" and argv[:1] in (["doctor"], ["config"]) else name
    text = COMMANDS.get(key) if wants_help(name, argv) else None
    return fit(text) if text is not None else None
