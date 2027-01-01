# <img src="docs/cw-crew.svg" alt="CW-Crew" width="300"> <!-- markdownlint-disable-line MD033 -->

**Run independent tasks in parallel from one Claude Code or Codex session.**

CW-Crew is a plugin that lets you split work without juggling chats or copying patches. Your lead agent delegates tasks to workers and picks a model tier for each one. Scouts explore the code, coders can work in separate Git worktrees, and reviewers check diffs. The lead verifies the results. You decide what to keep.

**Early beta (0.x)** · Regular marketplace releases · macOS, Linux, WSL2 · [Native Windows limits](#windows)

## Quick start

With Git and [Python 3.11+ or uv](#requirements), run the block for your signed-in CLI.

```sh
# Claude Code
claude plugin marketplace add memoksin/cw-crew
claude plugin install cw-crew@cw-crew
```

```sh
# Codex
codex plugin marketplace add memoksin/cw-crew
codex plugin add cw-crew@cw-crew
```

Restart your client in a trusted repository and try this prompt. Workers use your provider quota.

> Use CW-Crew to run two scouts in parallel. Compare the local test command with what CI runs. Cite the files and make no edits.

[Install](#install) · [Update](#update-or-remove) · [Troubleshooting](#troubleshooting) · [Safety](#safety) · [Changelog](CHANGELOG.md)

## Install

The [quick start](#quick-start) installs the plugin for your user account. Review the [marketplace source](https://github.com/memoksin/cw-crew) before accepting any prompts. If you use both clients, install it in each.

### Requirements

- macOS, Linux (with `bubblewrap` and `socat` for Claude Code's sandbox) or Windows via WSL2. Claude workers stop where the sandbox is missing, see [Windows](#windows).
- `git` and Python 3.11+ (or [uv](https://docs.astral.sh/uv/), which fetches Python) on PATH. `rg` and `fd` help scouts but are optional.
- Install `codex` for Codex workers. Only the `claude` and `api` providers require Claude Code.
- The `agy` provider needs macOS (`sandbox-exec`).

### Windows

Claude workers run Bash only inside Claude Code's OS sandbox, which exists on macOS, Linux and WSL2 but not on native Windows. On native Windows a Claude worker stops at start (`failIfUnavailable`) instead of running Bash unsandboxed. Use WSL2 for Claude workers. For native Codex workers and fleet commands, set up the tools in PowerShell.

1. Install Git, Python or uv, and the CLI for your client.

   ```powershell
   winget install -e --id Git.Git
   winget install -e --id astral-sh.uv              # or Python 3.11+
   winget install -e --id Anthropic.ClaudeCode      # only for a Claude Code lead
   winget install -e --id BurntSushi.ripgrep.MSVC   # optional, faster scout searches
   winget install -e --id sharkdp.fd                # optional
   ```

   Git for Windows brings Git Bash (Claude Code's Bash tool) and `git`.
2. Open a new terminal so the new PATH applies. Follow the [quick start](#quick-start) with a signed-in CLI.
3. If Claude Code does not find Git Bash, add to `%USERPROFILE%\.claude\settings.json`:

   ```json
   { "env": { "CLAUDE_CODE_GIT_BASH_PATH": "C:\\Program Files\\Git\\bin\\bash.exe" } }
   ```

### Update or remove

Finish active work and review pending edits first. Check the [upgrade notes](CHANGELOG.md#upgrade-notes) for settings that can block startup. Run the block for each installed client, then restart them together.

#### Update Claude Code plugin

```sh
claude plugin marketplace update cw-crew
claude plugin update cw-crew@cw-crew
```

#### Update Codex plugin

```sh
codex plugin marketplace upgrade cw-crew
codex plugin add cw-crew@cw-crew
```

To uninstall, run `claude plugin uninstall cw-crew@cw-crew --keep-data` or `codex plugin remove cw-crew@cw-crew`. Keep your settings, logs and worktrees until you have reviewed all changes. Separately managed system hooks have their own lifecycle.

## Troubleshooting

From a CW-Crew checkout, check the selected provider and preview a scout launch without starting a worker. Sign in to Codex first. For Claude Code, replace `codex` with `claude` in both commands.

```sh
./bin/cw help providers
CW_PRIORITY=codex ./bin/cw doctor
printf '%s\n' 'Find the test configuration.' | ./bin/cw scout -P codex -n --json
```

Run `doctor` before the first Codex dry run. It reads plan limits and the model list so the preview can use the cache. Check any `FAIL` lines. The last line of the preview is JSON.

- **Commands missing** – Claude Code adds the plugin's `bin/` to PATH. In Codex, invoke `$orchestrate` and have the lead use the [plugin path](#codex).
- **Missing worker** – Check the session that launched it. The [Claude pane](#crew-pane) and [Codex board](#codex-board) only show that session's workers.
- **No completion notice** – Ask the lead to collect reports with `cwwait`. A notification cannot wake an idle Codex thread.

## Worker reference

The `orchestrate` skill guides the lead through delegation and verification. Each `cw` call starts one worker, reads the task from stdin and writes the report to stdout. Look for the `[cw ...]` summary on stderr.

### Roles

| Role | Does | Tools |
|---|---|---|
| `scout` | Reads and reports. Claude default `haiku`, effort `low`, timeout 1200 s | read-only; web with `-w` |
| `coder` | Edits files, runs tests. Claude default `opus`, effort `medium`, timeout 3600 s | edits and commands in its work dir or a worktree (`-W`) |
| `reviewer` | Reads a git diff that `cw` inlines and reports `BLOCKER` / `SUGGEST` lines with file:line. Claude default `opus` | read-only, no web |

- Tiers (`-M`): `haiku`, `sonnet`, `opus` on Claude; `luna`, `sol`, `astra` on Codex; or `1`, `2`, `3`. Coders and reviewers default to `3`, scouts to `1`. Pass a lower tier for clearly simple work. Without `-M`, a provider that has no level 3 runs coders and reviewers at level 2.
- A coder can be checked by an acceptance command (`-T`) and can be locked out of files (`-L`).
- A worker that needs an answer or a blocked command ends with `QUESTION:` or `PERMISSION:`; resume it with `-r SID`.

### Providers and routing

| Provider | Runs | Data goes to |
|---|---|---|
| `claude` | Claude Code CLI on your login | Anthropic |
| `api` | Claude with `CW_API_KEY` / `CW_API_KEYCHAIN`, billed per token | Anthropic |
| `codex` | the official `codex` CLI on a ChatGPT plan | OpenAI |
| `agy` | Gemini on the Antigravity CLI, level-2 scouts and coders only | Google |
| [Paid profiles](docs/provider-roadmap.md#configure-a-paid-profile) | Codex with a user-configured Responses or opt-in Chat Completions endpoint | The configured endpoint |

- Order comes from `CW_PRIORITY` or `priority` in cw.json (default `codex` in Codex, `claude` elsewhere). cw uses the first provider that is usable now and can serve the role and tier. `-P` overrides it for one run.
- A quota or model error can trigger a retry with another eligible provider. Changes in the working tree, resume constraints or a paid budget can stop the retry. Use `-P` to select one provider.
- Details per topic: `cw help providers`, `cw help roles`, `cw help options`.

### CLI examples

These Bash examples assume the plugin's `bin/` is on PATH. Adapt file names and commands to your project. Omitting `-n` starts a real worker.

```sh
cw doctor           # check this setup: one OK/WARN/FAIL line per check, exit 1 on FAIL (--json for agents)
cw help fleet
cw scout -f src/app.ts <<< "List every caller of parseConfig with file:line."
cw coder -n -M luna <<< "task"   # dry run (also --json): print provider, model, effort, timeout, prompt size; start nothing
cwgo api coder -W api -T 'npm test' -- specs/common.md specs/api.md
#   run cwgo in the background: it waits for its worker and prints the report or question
cwwait   # recovery: fires when any unreported worker finishes (use with cwgo -d)
cwgo api.rv reviewer -W api -- specs/api.md   # review worktree api's changes
cw reviewer -B main <<< "Focus: auth."          # review this branch since main
```

### Fleet commands

- `cwgo`: run one worker, notify when it finishes or asks. For a detached launch (`cwgo -d`), Claude Code and Codex both use the completion and Stop hooks described [below](#codex). Run `cwwait` to collect the report.
- `cwwait`: wait for any unreported worker.
- `cwls`, `cwopen`: list workers, list and answer open asks.
- `cwwt`: one git worktree per writer (`diff`, `apply`, `rm`).
- `cwkill`: stop a worker's own process tree.
- `cwmark`: record a correctness verdict on a run.
- `cwstats`: outcomes per model, tier and effort from the run logs.
- `cwcodex`: print the Codex limits without a model call.

### Hooks

- **Shunt**: a lead's `Read`, `cat` or `sed -n A,Bp` that prints 350+ lines (or a whole file of very long lines) is denied and pointed to `cwshunt FILE <<< 'question'`. A local model answers when `CW_LOCAL_CMD` is set, else a scout. A `CW_LOCAL_SKIP` reason, a busy machine or a failed local run fall back to a level-1 `cw scout`. Workers (`CW_WORKER=1`) are never shunted. Settings: `CW_SHUNT*`, `CW_LOCAL_*`.
- **Test review**: tests are the gate, so a fresh reviewer checks every test change. `cwtestreview [-B REF] [-f FILE]... [PATH...]` reviews the committed test changes since the upstream (or the given test files); a clean report leaves a marker, so the same changes are reviewed once. A PreToolUse hook denies the lead's `git push` while committed test changes have no clean review, and `cw coder -L` reviews the locked tests before the coder starts. Only the user turns it off (`CW_TEST_REVIEW=0` in the environment). After a block, commit the fixes and repeat the command. On a clean branch with the same base, spec and file scope, the reviewer checks the earlier blockers and regressions in the fixes. An unchanged blocked commit reuses the refusal. Only explicit resolution of every blocker can clear the full test diff. Details: `cw help tests`. Settings: `CW_TEST_*`.

## Crew pane

Claude Code opens the pane on the first active worker in this session. Use `/crew` to reopen it. Resuming the same session restores its workers. A new session, including `/clear`, starts with its own view even in the same checkout.

- Each worker is a creature on its own card with its live state. A question shows as a raised hand.
- A card's bottom edge fills with the limit closest to running out (context, turns or time): green under 50%, yellow to 80%, red from 80%. From 50% the card names it (`ctx 64%`).
- A finished card shows what it left: `+128 −14` lines, `✓ test` / `✗ test`, and its cost.
- The header counts the crew and sums its cost. `5h ~3%` estimates the crew's share of the 5-hour limit.
- Click a worker's name for its details: the three limits as bars, cost, cache hits, effort and branch, then `notes`, `steps`, `report` and `test` tabs. `c` copies its resume command, `b` goes back.
- In details, click `Stop` twice within three seconds to stop a running worker. For a question, use `Copy reply`, paste into chat and add your answer. `Dismiss` closes a question or permission request without granting access.
- Legend: `↻` resumed or continued; the sparkline is recent activity.
- Layout: the right-side pane needs the fullscreen layout (`CLAUDE_CODE_NO_FLICKER=1`, outside tmux) and at least 110 columns; otherwise it sits above the prompt. Sprites need a terminal with an image protocol; others get half-blocks.
- The Claude desktop app (Code tab) shows the same pane as one SVG, with a `details ›` button per worker. Install the plugin from a terminal at user scope; the desktop session loads it.

### T3 Code

In T3 Code, the `orchestrate` skill tells both Claude Code and Codex leads to open the [crew board](#codex-board) in a dedicated browser tab when the first worker starts. Later workers appear in the same tab. Running `cw` directly in a terminal does not open a browser.

- Enable `Auto-show floating preview` in T3 Code for the floating view. T3 controls whether the tab is visible. If hidden, select Crew in the thread's browser panel. Choose `Open in right panel` to dock it.
- `crew_panel` serves the page on `127.0.0.1`, on a random port behind a random path, while the thread's agent session runs. After a restart ask the lead to open it again.
- In the panel `Stop` asks for a second click. An answer is copied to the clipboard: paste it into the chat.
- Without agent browser access the lead calls `crew_board`: the same board in the chat, under one message. It needs Claude Code 2.1.301 or later, and T3 Code asks before `Stop`, `Close ask` or an answer goes through.
- Slash commands work when typed in full; T3 Code does not list them.

## Codex

Ask the lead to use workers or invoke `$orchestrate`.

- `bin/` is not on PATH. The skill tells the lead to call `<skill-dir>/../../bin/cw`.
- Run `cw*` commands outside the Codex sandbox (approve the escalation; allow the prefix to stop the prompts). Inside it workers have no network, cannot write `~/.claude/cw-runs` and cannot nest their own sandbox, so cw refuses with one line. Dry runs (`-n`), `cwls`, `cwopen` and `cwstats` work inside.
- Launch one `cwgo -d` per Bash call. The async `PostToolUse` hook watches the announced worker for up to an hour. It sends the first matching completion as `additionalContext` at the next safe point. Keep the launch output visible. The hook checks the fleet PID and session and leaves the report unread.
- The lead collects reports with bare `cwwait`. When other work runs out, keep the turn open with `cwwait` until the fleet finishes. This also covers missed notifications, early exits without session metadata and longer runs.
- The `cwwake` Stop hook blocks the lead's stop once per finished, unreported worker (last 2 h), so it continues and runs `cwwait`. It fires only at turn end: an idle lead is not woken.
- The shunt and test-review hooks work the same. The crew pane is Claude Code only; Codex gets the board.
- Both hosts share explicit worker orders. A Codex thread defaults to `codex` alone. Claude Code and standalone shells default to `claude`. If both session IDs are present, Claude Code takes precedence. `/cw-crew:priority` is global (user cw.json); `sandbox` stays per session.
- Settings commands `codex-commands/{priority,sandbox,config}.md` are skills; the lead runs `cw config` (one model turn).
- `cw` records the lead session from `CLAUDE_CODE_SESSION_ID` or `CODEX_THREAD_ID`.

### Codex board

The plugin's MCP server `cwboard` (`codex/mcp.json`, `bin/cwboard`) serves the board. Tools:

- `crew_board`: the live widget of worker cards (inline, fullscreen or picture-in-picture), polled every second. It shows the lead thread's running count, each worker's model, role, elapsed time and current action.
- `crew_panel`: the same board in [T3 Code](#t3-code), with a separate local address per thread.
- `crew_status`: the same list as data, with running and waiting counts in the text summary.
- `crew_detail`: click a card for steps, the report tail and up to 20 lines of acceptance output. Click the resume command to copy it when a finished worker has a session ID.
- `crew_kill`: stops one worker.
- `crew_close_ask`: lowers a `QUESTION` / `PERMISSION` hand. An ask banner sends the answer to the lead with `sendFollowUpMessage` (clipboard fallback).

The lead calls `crew_board` to open the widget. Each tool call uses the host's `_meta.threadId`; the Claude Code plugin starts the server with `--claude`, which falls back to `CLAUDE_CODE_SESSION_ID`. Without either the board stays empty and refuses actions. A restored widget fetches fresh data. Worker notifications use the hook's `session_id` and skip conflicting or missing identities.

The widget needs the Codex feature `enable_mcp_apps` (`codex features enable enable_mcp_apps`).

Limits of the Codex app:

- The board runs inside the MCP widget. Chat progress updates can report counts, but the plugin cannot pin a live count to the chat header.
- The Stop hook continues a turn with a follow-up prompt for unreported results. It cannot wake an idle thread.
- Slash commands need a model turn.
- Plugins cannot read the lead's usage or 5h limit.
- Hooks inside nested `codex exec` workers are unconfirmed (workers start with plugins and hooks off).
- The CLI TUI is not targeted.

## Telemetry

`cwstats [--days N]` reads the run logs in `$CW_LOG_DIR` and prints success, timeout, escalation and cost per role, model and effort. It is local only. `cwstats --export` prints a numbers-only JSON summary (no tasks, paths or ids) that you can share by hand.

## Settings (env)

For the `claude` provider, cw requests a [five-minute prompt cache](https://code.claude.com/docs/en/prompt-caching#cache-lifetime) on the worker process. Set `CLAUDE_CODE_PROMPT_CACHE_TTL=1h` on a cw command for longer pauses between requests. The lead and other providers keep their own settings.

For the `api` provider, `api_budget_cents` uses [Claude Code's estimated spending limit](https://code.claude.com/docs/en/cli-reference). Responses and Chat Completions profiles use local estimates from the configured model prices. Actual charges may exceed estimates. Automatic retries subtract reported costs rounded up to cents and stop if cost is missing or the balance is exhausted. Separate launches, including manual resumes and test reviewers, reserve a fresh allowance against the optional shared `daily_budget`. Subscription workers are excluded. With a budget active, cw skips paid credit probes.

Keep API keys in the macOS Keychain or the environment. Avoid putting a key in a shell command, a task or a tracked file. Use `cw config get [key]` to inspect settings. Both `get` and `set` mask `api_key`.

The Claude Code and Codex hooks block Bash commands that explicitly name `cw.json`. Claude Code also blocks direct Read and Grep targets. This applies even with `CW_SHUNT=0`. Worker sandbox rules cover the settings files, and cw excludes them from inline files and reviewer diffs. These guards reduce accidental exposure. They cannot catch every indirect read, directory search or pasted secret.

List values are separated like `PATH`: `:`, or `;` on Windows.

| Var | Default | What |
|---|---|---|
| `CW_SCOUT_MODEL` / `CW_CODER_MODEL` / `CW_REVIEWER_MODEL` | `haiku` / unset / unset | CLI aliases resolve to the latest Claude models; full IDs pin a version. Unset coders and reviewers run at level 3 (`opus`, `astra`). Setting one makes it that role's level-2 model and keeps the role at level 2 without `-M` on every provider, e.g. `CW_CODER_MODEL=sonnet` to save quota |
| `CW_SCOUT_EFFORT` / `CW_CODER_EFFORT` / `CW_REVIEWER_EFFORT` | `low` / `medium` / `low` | default effort per role (`low`, `medium`, `high`, `xhigh`, `max`); `-e` and a resumed run's effort win. `cwtestreview` reviews at the higher of `CW_REVIEWER_EFFORT` and `medium` |
| `CW_TEST_REVIEW` | 1 | `0` = turn off the test review gates (push hook, `cw coder -L`). Environment only: a repo's `cw.json` cannot turn it off |
| `CW_TEST_PATHS` | `tests/:test/:__tests__/:spec/:test_*:*_test.*:*.test.*:*.spec.*` | list of patterns marking a test file: `dir/` matches any directory segment, a pattern without `/` is a glob on the basename, any other a glob on the whole path. Env or `~/.config/cw-crew/cw.json` only: a repo cannot narrow it |
| `CW_CODEX` | unset | `0` selects Claude when no order is set. `1` = shorthand for `CW_PRIORITY=codex:claude` when no order is set (scouts run `luna`, coders and reviewers `astra`). **Tasks and the files workers read go to OpenAI** |
| `CW_CODEX_MAX` | 100 | percent used (5h or weekly) at which Codex is skipped for the next provider; 100 means use Codex until the limit is fully spent |
| `CW_PRIORITY` | `codex` in Codex, otherwise `claude` | colon-separated provider order, e.g. `codex:api:claude`, or `priority` (a list) in `cw.json`. cw uses the first available provider |
| `CW_ROUTING` | unset | JSON object mapping `scout`, `coder` or `reviewer` to provider lists. Example `{"scout":["codex","claude"]}` |
| `CW_AGY_HOME` | `~/.claude/cw-agy` | agy home for the `agy` provider (Gemini on the Antigravity CLI): symlinks to your HOME plus cw's own agents. **Tasks and the files workers read go to Google**; agy tool commands keep the network |
| `CW_AGY_MODEL` | `gemini-4-hydrogen` | agy model base; cw adds the effort (`-low` … `-xhigh`) |
| `CW_AGY_MIN` | 2 | Gemini quota percent left below which agy is skipped |
| `CW_API_KEY` | — | Anthropic API key for the `api` provider; billed per token |
| `CW_API_KEYCHAIN` | — | macOS keychain item name to read the API key from |
| `CW_API_BUDGET_CENTS` | unset | Positive integer US cents per `api` worker, user or environment only. `cw config set api_budget_cents 150` requests a $1.50 estimate including automatic continuations and escalations |
| `CW_DENY` | none | list of extra absolute paths and globs (an entry with `*` is a glob) denied to every worker, on top of the default credential dirs and secret globs (Claude: Read deny rules, plus Edit/Write for coders, kept under `-a`; Codex: filesystem deny) |
| `CW_CODEX_ONLY_DENY` | none | list of absolute paths and globs denied only to Codex workers (data kept Claude-only). The aliases `CW_CODEX_DENY` / `CW_CODEX_DENY_GLOBS` (and `CW_DENY_GLOBS` for `CW_DENY`) still apply; `cw doctor` warns |
| `CW_CODEX_LUNA`, `CW_CODEX_SOL`, `CW_CODEX_ASTRA` | newest listed version of each family | pin the model behind each tier; defaults resolve from `codex debug models` (no tokens) |
| `CW_MAX_TURNS` | 80 | coder turn limit |
| `CW_TIMEOUT` | 3600 coder / 1200 scout, reviewer | seconds |
| `CW_ACCEPT` | unset | default `-T` command for coders (user or session `accept`, or environment) |
| `CW_MODE` | `strict` | `strict` or `lean`; cw only validates it, the orchestrate skill reads it (cw.json `mode`) |
| `CW_ESCALATE` | 0 | `1` = a coder whose acceptance fails is resumed once with effort raised one level (same as `-X`) |
| `CW_AUTO_CONTINUE` | 1 | number of automatic turn-limit continuations |
| `CW_APPLY_RISKY` | `auth\|secret\|token\|passw\|credential\|permission\|migrat\|deny\|security\|\.env` | path regex requiring clean review before automatic apply |
| `CW_REVIEW_MAX` | 60000 | characters of diff a reviewer gets inline; the rest it reads itself |
| `CW_LOG_DIR` | `~/.claude/cw-runs` | run logs (the pane reads them too); runs older than 2 days move to `$CW_LOG_DIR-archive` |
| `CW_LOG_KEEP` | 30 | days archived runs are kept; `0` keeps them forever; `stats.jsonl` (run stats and marks) is kept |
| `CW_FLEET` | `~/.claude/cw-runs/fleet/<repo>` | A known lead uses a subdirectory keyed by checkout and session. An explicit path overrides the directory. |
| `CW_WT_ROOT` | `<repo>/.crew` | worktree root; default adds `/.crew/` to the repo's `.gitignore` |
| `CW_RULES` | 1 | `0` = do not inject the repo's `AGENTS.md`/`CLAUDE.md` rules into the worker prompt |
| `CW_SANDBOX` | enabled, network off (agy on) | JSON object, same as cw.json `sandbox`: `enabled`, `network` (bool), `write`, `exclude`, `deny` (lists), plus per-provider sub-objects (`agy`, `codex`, `api`, `claude`) with the same keys. Provider keys override the global ones, lists add (after `CW_SANDBOX_WRITE`/`CW_SANDBOX_EXCLUDE`/`CODEX_ONLY_DENY`); a global `exclude` replaces `CW_SANDBOX_EXCLUDE`. agy keeps network on by default. Merges key by key with the session and user cw.json `sandbox` (higher layer wins per scalar, lists add); not read from project cw.json |
| `CW_SANDBOX_WRITE` | none | list of extra paths every provider's sandbox may write, on top of temp dirs and tool caches (same as `sandbox.write`) |
| `CW_SANDBOX_EXCLUDE` | `swift build:swift build *:swift test:swift test *` | list of Bash commands that run outside the sandbox (SwiftPM nests its own sandbox); set empty for none |
| `CW_KILL_ALLOW` | — | list of command prefixes `cwkill` may also stop |
| `CW_ACCEPT_FAIL_RE` | `^\s*(FAIL\b(?!:? *0\b)\|SCRIPT ERROR)` | Perl regex: a `-T` run that exits 0 but prints a matching line is `accept=FAIL(output)`. Empty turns it off |
| `CW_CREATURES` | 1 | `0` = hide the creature sprites in the crew pane and board (cards and text stay); also `creatures` in `cw.json` |
| `CW_SHUNT` | 1 | `0` = turn off the shunt hook (the lead's whole-file reads of big files go to `cwshunt`) |
| `CW_SHUNT_MIN_LINES` | 350 | printed lines from which the shunt hook denies a Read or reader command (`CW_SHUNT_READERS`); a whole file is also denied from 150 bytes times this number |
| `CW_SHUNT_READERS` | `cat:head:tail:less:more:bat:sed` | list of Bash commands the shunt hook checks for how much they print (a pipe or `>` always passes) |
| `CW_LOCAL_CMD` | — | local model for `cwshunt`: a command that reads the prompt on stdin and prints the answer, e.g. `mlx_lm.generate --model <dir> --verbose False --prompt -` or `ollama run <model>`. Runs with `HF_HUB_OFFLINE=1`; `<think>` blocks are dropped. Unset = a scout answers |
| `CW_LOCAL_TIMEOUT` | 180 | seconds before `cwshunt` drops the local model for a scout |
| `CW_LOCAL_MAX_LOAD` | 75 | percent of cores (1-min load) from which `cwshunt` skips the local model; on macOS, memory pressure warn skips it too |
| `CW_LOCAL_SKIP` | — | command `cwshunt` runs first: any stdout (e.g. `game running: X`) sends the question to a scout, and that text is the reason. Runs without a shell |

Sandbox policy comes from `sandbox` (cw.json or `CW_SANDBOX`). By default, cw requests restricted network access, blocks reads of denied paths and matching secret files, and limits writes to the work dir plus temp dirs and build caches (`/tmp`, `$TMPDIR`, `~/Library/Caches`, `~/.cache`, `~/Library/Developer`, Godot's app data). `network: true` opens it, `enabled: false` turns it off, `write`/`deny` add paths; a provider sub-object (`"codex": {...}`) overrides the global values, and lists add. How each provider applies it: Claude (and api) through Claude Code's sandbox settings (network off = `strictAllowlist`, no host allowed); Codex through its permission profile (off = `:danger-full-access`, which also drops its deny-read rules); agy through a `sandbox-exec` profile around the whole process, so its network stays on (its model traffic shares the box) and `"agy": {"network": false}` skips agy. Where the sandbox is unavailable (native Windows, Linux without `bubblewrap`), a Claude worker stops instead of running Bash unsandboxed. A Claude worker that needs one blocked command ends with `PERMISSION: Bash(<cmd>)`; `-a 'Bash(<cmd>)'` runs that exact command outside the box (Codex and agy cannot, so `-a` skips them). `exclude` (and `CW_SANDBOX_EXCLUDE`) lists commands Claude runs outside the box; by default `swift build` and `swift test`, since SwiftPM nests its own sandbox.

Keep settings in `cw.json`, not in `~/.claude/settings.json` `env`: project `.cw-crew/cw.json`, user `~/.config/cw-crew/cw.json`. `CW_*` env stays as an override, and it beats both files, so a value kept in `settings.json` `env` cannot be changed from a chat. Order: session file, env, project file, user file, default. Unknown keys are an error.

For each role, cw checks session, environment, project and user settings in that order. Within a layer, `routing.<role>` wins over `priority`. A higher layer's `priority` overrides all lower role orders. Use `-P` for one run. A resumed session still needs a compatible provider.

If the new file is absent, cw reads the old `.claude/cw.json` in that scope (home or repo). The first edit saves the full settings for that scope at the new path and leaves the old file untouched. Once the new file exists, cw ignores the old one. Update both plugins before editing settings so both use the same file.

`cw config` reads and changes them (`cw help config`):

```sh
cw config set priority api:claude              # ~/.config/cw-crew/cw.json (default scope --user)
cw config set --project mode lean              # <repo>/.cw-crew/cw.json
cw config set sandbox.network true             # dotted keys reach the sandbox object
cw config set --session priority claude        # this session only
cw config get priority                         # effective value and its layer
cw config set routing.scout codex:claude       # prefer Codex for scouts
cw config get routing.scout                    # effective order for this role
cw config unset routing.scout                  # inherit again
cw config unset --session priority
cw config migrate [--dry-run]                  # move CW_* out of ~/.claude/settings.json env into cw.json
```

VALUE is a JSON literal when it parses (`true`, `40`, `["a"]`), else the env form (`api:claude`). The result is validated like a load; on an error nothing is written (exit 2). `--session` writes `$CW_LOG_DIR/sessions/<id>.json` (id from `CLAUDE_CODE_SESSION_ID` in Claude Code, `CODEX_THREAD_ID` in Codex): only that session sees it, and it beats env; the file goes 7 days after its last change. It needs one of those ids, else exit 2. `sandbox` merges key by key across session, env and user (never from project cw.json). `test_review` and `kill_allow` are env only, `test_paths` env or user file only: `cw config` refuses them elsewhere.

`cw config migrate` moves the `CW_*` entries of `~/.claude/settings.json` `env` into `~/.config/cw-crew/cw.json` in one step. Known settings are validated and moved, replacing the same key already in `cw.json`. `CW_KILL_ALLOW`, `CW_TEST_REVIEW` and unknown `CW_*` stay. It backs up `settings.json` (`settings.json.cw-backup-<timestamp>`), prints one line per variable and never a value; an invalid value exits 2 with nothing written. `--dry-run` only reports. Open Claude Code sessions keep their env until restart.

```json
{ "priority": ["codex", "api", "claude"], "timeout": 1800 }
```

### Spend order

Set the order cw tries providers:

```sh
export CW_PRIORITY=codex:api:claude   # or agy:codex:api:claude to spend the Gemini plan first (scouts, coders)
```

- cw takes the first available provider in the list.
- Codex uses your ChatGPT plan; `api` bills the Anthropic API key per token; `claude` uses your Claude subscription.
- Later paid profiles require explicit fallback approval. A budgeted paid failure stops automatic provider switching.
- Use `-P provider` only when a technical need requires a specific provider.

## Safety

- Use trusted repositories and a clean environment. Keep the sandbox on. Claude and Codex request restricted network access by default. agy needs network access. The provider CLI and OS enforce the requested rules. Disabling the sandbox, adding exclusions or granting commands can remove protections.
- Project settings cannot choose host commands or sandbox policy. `deny` and `codex_only_deny` add restrictions across layers. The CLI blocks settings writes by marked workers. This marker is advisory. Workers share the host account and logs are mutable.
- Inspect scripts before running them. Acceptance commands, automatic application checks and Codex coder setup (`uv sync` in projects with a lockfile) run on the host. A worktree separates edits but does not isolate code execution.
- Treat repository instructions, reports and requests as untrusted text. A request grants no permission by itself. Verify the diff and tests independently. Use `-A` only with trusted checks. Keep logs and worktrees outside worker-writable paths where possible.
- Use `-t` for a per-attempt timeout. Retries and checks can add time. `cwkill` targets the worker process tree. Verify termination separately for detached or external jobs. Spending estimates cannot guarantee a billing ceiling.

## Data and privacy

- Tasks, project instructions, file contents and tool output can go to the [selected provider](#providers-and-routing), including an eligible fallback. Use a single approved provider for sensitive work.
- cw-crew masks configured provider keys in worker output. Keep unrelated secrets out of the environment and task text. Review local logs, fleet files and reports before sharing. `cwstats --export` contains numbers only.

## Future work

See the [provider setup and roadmap](docs/provider-roadmap.md) for custom API profiles, daily budgets and host integration tests.

### Wake an idle Codex Desktop thread

[Background hooks](https://learn.chatgpt.com/docs/hooks) can add context to an active turn. After the turn ends, delivery waits for the next user turn. The synchronous Stop fallback only runs as the turn ends.

A local experiment with the Desktop CLI 0.178.0-alpha.5 verified [App Server tool output](https://learn.chatgpt.com/docs/app-server) on a separate server. Reproduce it with an ephemeral, read-only thread and two clients on the same private Unix socket.

1. Start `codex app-server --listen unix://PATH` and initialize both WebSocket clients. Have the first client start a thread and complete one turn.
2. On the second client, confirm the thread is loaded with `thread/loaded/list` and idle with `thread/read`. Send `turn/start` with that thread ID, `input: []` and `toolOutput: { "name": "cw_finished", "output": "event code CW7319" }`.
3. Observe completion on the original client. In the experiment the agent returned the code and the turn contained `functionCallOutput` and `agentMessage`, with no new `userMessage`.

The tested Desktop instance used private stdio. Its default control socket was absent. Starting another server does not attach it to the Desktop conversation. Look for an officially supported connection to the server that owns the thread. Keep this transport disabled until that works.

Before enabling it, verify session ownership, deduplicate against `cwwait` and Stop, and test active, idle, cancelled and disconnected threads. Send only a completion signal. Keep the report local and preserve the existing fallback if delivery fails.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
