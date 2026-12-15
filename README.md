# cw-crew

Claude Code plugin. The main session (Opus) leads; cheap headless workers do the reading and the coding.

- **`orchestrate` skill** — the playbook: scout → spec → coder → reviewer → verify, fleets, permissions, cost rules.
- **`cw` CLI** (`bin/`, on the Bash PATH) — starts one `claude -p` worker with a ~3k-token cold start.
  - `scout` = Haiku, read-only (+ web with `-w`). `coder` = Sonnet, edits and runs tests (auto mode, risky calls come back as requests). `reviewer` = Sonnet, read-only, no web: a fresh context reads a diff that `cw` inlines and reports `BLOCKER` / `SUGGEST` lines with file:line.
  - Tiers (`-M`): `haiku`, `sonnet`, `opus` run on Claude.
  - Codex (opt-in: `codex` in the priority order, or `CW_CODEX=1`; `-M luna|sol|astra` pick level 1-3) runs the official `codex` CLI on your ChatGPT plan: lean start (3.6k tokens), OS sandbox, the next provider takes over near the limit. `cwcodex` prints the limits without a model call. With the network off (the default), in a `uv` project cw syncs `.venv` before a Codex coder starts; new dependencies need a lead.
  - Fleet tools: `cwgo` (run one worker, notify when it finishes or asks), `cwwait` (recovery waiter), `cwls`, `cwopen`, `cwwt` (one git worktree per writer), `cwkill`, `cwmark` (record correctness verdict on a worker run), `cwstats` (outcomes per model, tier and effort from the run logs).
- **Crew pane** — pixel-art side pane: each worker as a creature on its own card, live state, questions with a raised hand. `/crew` opens it; it also opens itself when a worker starts.
  - A card's bottom edge fills with the limit closest to running out (context, turns or time), coloured as [memobar](https://github.com/memoksin/memobar) colours usage: green under 50%, yellow to 80%, red from 80%. From 50% the card names it (`ctx 64%`).
  - A finished card shows what it left: `+128 −14` lines, `✓ test` / `✗ test`, and its cost.
  - The header counts the crew and sums its cost; `5h ~3%` estimates its share of the 5-hour limit (the window's rise since the session began, split by spend between lead and crew).
  - Click a worker's name for its details: the three limits as bars, cost, cache hits, effort and branch, then `notes`, `steps`, `report` and `test` tabs. `c` copies its resume command, `b` goes back.

## Install

```text
/plugin install cw-crew --marketplace memoksin/cw-crew
```

Answer `y` to add the marketplace, then pick a scope.

### Codex

A GPT model in Codex can be the lead too:

```sh
codex plugin marketplace add memoksin/cw-crew
codex plugin add cw-crew@cw-crew
```

Then ask for workers (`$orchestrate`, "use workers"). What changes for a Codex lead:

- `bin/` is not on PATH. The skill tells the lead to call `<skill-dir>/../../bin/cw`.
- Run `cw*` commands outside the Codex sandbox (approve the escalation; allow the prefix to stop the prompts). Inside it workers have no network, cannot write `~/.claude/cw-runs` and cannot nest their own sandbox, so cw refuses with one line. Dry runs (`-n`), `cwls`, `cwopen` and `cwstats` work inside.
- No background notifications: the lead starts workers with `cwgo -d` and waits with `cwwait` (the `cwwake` Stop hook below covers turn ends).
- The shunt and test-review hooks work the same. The Claude crew pane is Claude Code only; Codex gets a board widget instead.
- Worker order is the same `CW_PRIORITY` / cw.json as with a Claude lead. `/cw-crew:priority` is global (user cw.json) in Claude and Codex; `sandbox` stays per session.
- Crew board: the plugin MCP server `cwboard` (`codex/mcp.json`) has `crew_board` (live widget of worker cards, inline/fullscreen/pip, polls every 1 s), `crew_status`, `crew_detail` (events + report tail; click a card), `crew_kill` (stops one worker) and `crew_close_ask` (lowers a QUESTION/PERMISSION hand). An ask banner sends the answer to the lead with `sendFollowUpMessage` (clipboard fallback). The widget needs the Codex feature `enable_mcp_apps` (`codex features enable enable_mcp_apps`, under development in 0.177). Whether the app lets a widget call mutating tools is untested; the lead can do the same through `cwopen`/`cwkill`/`cw -r`.
- Settings: `codex-commands/{priority,sandbox,config}.md` become skills; the lead runs `cw config` (one model turn; Claude answers with no model turn).
- Wake-up: the Stop hook `cwwake` blocks the lead's stop once per finished, unreported worker (last 2 h) so it continues and runs `cwwait`. It fires only at turn end: an idle lead is not woken.
- `cw` records the lead session from `CLAUDE_CODE_SESSION_ID` or `CODEX_THREAD_ID`.

Limitations (Codex app):

- No side panel API: the board is a chat widget; only the user can expand it to the side panel.
- No plugin API to interrupt the lead's turn (`turn/interrupt` is app-server only) or to wake an idle thread.
- No slash commands without a model turn (`UserPromptSubmit` can only answer as a warning-styled `systemMessage`).
- No plugin access to the lead's usage / 5h limit (only app-server events).
- Hooks inside nested `codex exec` workers are unconfirmed (workers start with plugins and hooks off).
- Rendering of plugin MCP widgets and `${PLUGIN_ROOT}` in `mcp.json` are unconfirmed until tested in the app.
- The CLI TUI is not targeted.

### Windows

Claude workers run Bash only inside Claude Code's OS sandbox, which exists on macOS, Linux and WSL2 but not on native Windows. On native Windows a Claude worker stops at start (`failIfUnavailable`) instead of running Bash unsandboxed. Use WSL2 and follow the Linux steps there; the steps below install the native tools, which suits Codex workers and the fleet commands.

1. In PowerShell, install everything with winget:

   ```powershell
   winget install -e --id Git.Git
   winget install -e --id astral-sh.uv              # or Python 3.11+
   winget install -e --id Anthropic.ClaudeCode
   winget install -e --id BurntSushi.ripgrep.MSVC   # optional, faster scout searches
   winget install -e --id sharkdp.fd                # optional
   ```

   Git for Windows brings Git Bash (Claude Code's Bash tool) and `git`.
2. Open a new terminal so the new PATH applies, then run `claude` and the `/plugin install` line above.
3. If Claude Code does not find Git Bash, add to `%USERPROFILE%\.claude\settings.json`:

   ```json
   { "env": { "CLAUDE_CODE_GIT_BASH_PATH": "C:\\Program Files\\Git\\bin\\bash.exe" } }
   ```

4. Check: ask Claude to run `cw scout <<< "Reply ok. No tools."`. The last line must contain `rc=0`.

Update later with `winget upgrade --all` and `claude plugin update cw-crew@cw-crew`.

## Requirements

- macOS, Linux (with `bubblewrap` and `socat` for Claude Code's sandbox) or Windows via WSL2. Claude workers stop where the sandbox is missing, see [Windows](#windows).
- `claude`, `git` and Python 3.11+ (or [uv](https://docs.astral.sh/uv/), which fetches Python) on PATH. No `jq` or `perl`. `rg` and `fd` help scouts but are optional.
- Right-side pane: fullscreen layout (`CLAUDE_CODE_NO_FLICKER=1`, outside tmux) and ≥110 columns. Otherwise it sits above the prompt. Sprites need a terminal with an image protocol; others get half-blocks.
- Pane legend: `↻` resumed or continued · the sparkline is recent activity · header `5h ~N%` is the share of the 5-hour limit used.
- Claude desktop app (Code tab): the same pane and PNG sprites, drawn as one SVG; a `details ›` button per worker sits under it. Install the plugin from a terminal at user scope; the desktop session loads it.

## Use

Ask Claude to delegate ("use workers", `/orchestrate`). By hand:

```sh
cw doctor           # check this setup: one OK/WARN/FAIL line per check, exit 1 on FAIL (`--json` for agents)
cw help [topic]     # the whole CLI: roles, options, providers, config, files, exit codes, safety, fleet; every command takes -h
cw scout -f src/app.ts <<< "List every caller of parseConfig with file:line."
cw coder -n -M luna <<< "task"   # dry run (also --json): print provider, model, effort, timeout, prompt size; start nothing (quota from cache)
cw coder -P api <<< "Use the API provider for this run."
cwgo api coder -W api -T 'npm test' -- specs/common.md specs/api.md
#   run cwgo in the background: it waits for its worker and prints the report or question
cwwait   # recovery: fires when any unreported worker finishes (use with cwgo -d)
cwgo api.rv reviewer -W api -- specs/api.md   # review worktree api's changes
cw reviewer -B main <<< "Focus: auth."          # review this branch since main
```

Shunt hook: the lead's whole-file `Read` (or `cat`) of a file with 350+ lines is denied and pointed to `cwshunt FILE <<< 'question'`. A local model answers when you set `CW_LOCAL_CMD` (else a scout); a `CW_LOCAL_SKIP` reason (your own check, e.g. a game is running), a busy machine or a failed local run fall back to a level-1 `cw scout`. Workers (`CW_WORKER=1`) are never shunted. Settings: `CW_SHUNT*`, `CW_LOCAL_*` below.

Test review: tests are the gate, so a fresh reviewer checks every test change. `cwtestreview [-B REF] [-f FILE]... [PATH...]` reviews the committed test changes since the upstream (or the given test files); a clean report leaves a marker, so the same changes are reviewed once. Two gates make it hard to skip: a PreToolUse hook denies the lead's `git push` while committed test changes have no clean review, and `cw coder -L` reviews the locked tests before the coder starts. Only the user turns it off (`CW_TEST_REVIEW=0` in the environment). Details: `cw help tests`. Settings: `CW_TEST_*` below.

## Telemetry

`cwstats [--days N]` reads the run logs in `$CW_LOG_DIR` and prints success, timeout, escalation and cost per role, model and effort. It is local only: nothing leaves your machine. `cwstats --export` prints a numbers-only JSON summary (no tasks, paths or ids) that you can share by hand.

## Settings (env)

List values are separated like `PATH`: `:`, or `;` on Windows.

| Var | Default | What |
|---|---|---|
| `CW_SCOUT_MODEL` / `CW_CODER_MODEL` / `CW_REVIEWER_MODEL` | `haiku` / `sonnet` / `sonnet` | CLI aliases resolve to the latest Claude models; full IDs pin a version |
| `CW_SCOUT_EFFORT` / `CW_CODER_EFFORT` / `CW_REVIEWER_EFFORT` | `low` / `medium` / `low` | default effort per role (`low`, `medium`, `high`, `xhigh`, `max`); `-e` and a resumed run's effort win. `cwtestreview` reviews at the higher of `CW_REVIEWER_EFFORT` and `medium` |
| `CW_TEST_REVIEW` | 1 | `0` = turn off the test review gates (push hook, `cw coder -L`). Environment only: a repo's `cw.json` cannot turn it off |
| `CW_TEST_PATHS` | `tests/:test/:__tests__/:spec/:test_*:*_test.*:*.test.*:*.spec.*` | list of patterns marking a test file: `dir/` matches any directory segment, a pattern without `/` is a glob on the basename, any other a glob on the whole path. Env or `~/.claude/cw.json` only: a repo cannot narrow it |
| `CW_CODEX` | 0 | `1` = shorthand for `CW_PRIORITY=codex:claude` when no order is set (scouts run `luna`, coders and reviewers `sol`). **Tasks and the files workers read go to OpenAI** |
| `CW_CODEX_MAX` | 100 | percent used (5h or weekly) at which Codex is skipped for the next provider; 100 means use Codex until the limit is fully spent |
| `CW_PRIORITY` | `claude` | colon-separated provider order, e.g. `codex:api:claude`, or `priority` (a list) in `cw.json`; cw uses the first available provider. The only routing mode |
| `CW_AGY_HOME` | `~/.claude/cw-agy` | agy home for the `agy` provider (Gemini on the Antigravity CLI): symlinks to your HOME plus cw's own agents. **Tasks and the files workers read go to Google**; agy tool commands keep the network |
| `CW_AGY_MODEL` | `gemini-4-hydrogen` | agy model base; cw adds the effort (`-low` … `-xhigh`) |
| `CW_AGY_MIN` | 2 | Gemini quota percent left below which agy is skipped |
| `CW_API_KEY` | — | Anthropic API key for the `api` provider; billed per token |
| `CW_API_KEYCHAIN` | — | macOS keychain item name to read the API key from |
| `CW_DENY` | none | list of extra absolute paths and globs (an entry with `*` is a glob) denied to every worker, on top of the default credential dirs and secret globs (Claude: Read deny rules, plus Edit/Write for coders, kept under `-a`; Codex: filesystem deny) |
| `CW_CODEX_ONLY_DENY` | none | list of absolute paths and globs denied only to Codex workers (data kept Claude-only). The removed `CW_CODEX_DENY` / `CW_CODEX_DENY_GLOBS` (and `CW_DENY_GLOBS` into `CW_DENY`) still apply; `cw doctor` warns |
| `CW_CODEX_LUNA`, `CW_CODEX_SOL`, `CW_CODEX_ASTRA` | newest listed version of each family | pin the model behind each tier; defaults resolve from `codex debug models` (no tokens) |
| `CW_MAX_TURNS` | 80 | coder turn limit |
| `CW_TIMEOUT` | 3600 coder / 1200 scout, reviewer | seconds |
| `CW_ACCEPT` | unset | default `-T` command for coders that get none (cw.json `accept`) |
| `CW_MODE` | `strict` | `strict` or `lean`; cw only validates it, the orchestrate skill reads it (cw.json `mode`) |
| `CW_ESCALATE` | 0 | `1` = a coder whose acceptance fails is resumed once with effort raised one level (same as `-X`) |
| `CW_AUTO_CONTINUE` | 1 | number of automatic turn-limit continuations |
| `CW_APPLY_RISKY` | `auth\|secret\|token\|passw\|credential\|permission\|migrat\|deny\|security\|\.env` | path regex requiring clean review before automatic apply |
| `CW_REVIEW_MAX` | 60000 | characters of diff a reviewer gets inline; the rest it reads itself |
| `CW_LOG_DIR` | `~/.claude/cw-runs` | run logs (the pane reads them too); runs older than 2 days move to `$CW_LOG_DIR-archive` |
| `CW_LOG_KEEP` | 30 | days archived runs are kept; `0` keeps them forever; `stats.jsonl` (run stats and marks) is kept |
| `CW_FLEET` | `$CW_LOG_DIR/fleet/<repo>` | fleet dir |
| `CW_WT_ROOT` | `<repo>/.crew` | worktree root; default adds `/.crew/` to the repo's `.gitignore` |
| `CW_RULES` | 1 | `0` = do not inject the repo's `AGENTS.md`/`CLAUDE.md` rules into the worker prompt |
| `CW_SANDBOX` | enabled, network off (agy on) | JSON object, same as cw.json `sandbox`: `enabled`, `network` (bool), `write`, `exclude`, `deny` (lists), plus per-provider sub-objects (`agy`, `codex`, `api`, `claude`) with the same keys. Provider keys override the global ones, lists add (after `CW_SANDBOX_WRITE`/`CW_SANDBOX_EXCLUDE`/`CODEX_ONLY_DENY`); a global `exclude` replaces `CW_SANDBOX_EXCLUDE`. agy keeps network on by default. Merges key by key with the session and user cw.json `sandbox` (higher layer wins per scalar, lists add); not read from project cw.json |
| `CW_SANDBOX_WRITE` | none | list of extra paths every provider's sandbox may write, on top of temp dirs and tool caches (same as `sandbox.write`) |
| `CW_SANDBOX_EXCLUDE` | `swift build:swift build *:swift test:swift test *` | list of Bash commands that run outside the sandbox (SwiftPM nests its own sandbox); set empty for none |
| `CW_KILL_ALLOW` | — | list of command prefixes `cwkill` may also stop |
| `CW_ACCEPT_FAIL_RE` | `^\s*(FAIL\b(?!:? *0\b)\|SCRIPT ERROR)` | Perl regex: a `-T` run that exits 0 but prints a matching line is `accept=FAIL(output)`. Empty turns it off |
| `CW_CREATURES` | 1 | `0` = hide the creature sprites in the crew pane (cards and text stay); also `creatures` in `cw.json` |
| `CW_SHUNT` | 1 | `0` = turn off the shunt hook (the lead's whole-file reads of big files go to `cwshunt`) |
| `CW_SHUNT_MIN_LINES` | 350 | lines from which the shunt hook denies a whole-file Read or reader command (`CW_SHUNT_READERS`) |
| `CW_SHUNT_READERS` | `cat:head:tail:less:more:bat` | list of Bash commands the shunt hook treats as whole-file readers (a pipe or `>` always passes) |
| `CW_LOCAL_CMD` | — | local model for `cwshunt`: a command that reads the prompt on stdin and prints the answer, e.g. `mlx_lm.generate --model <dir> --verbose False --prompt -` or `ollama run <model>`. Runs with `HF_HUB_OFFLINE=1`; `<think>` blocks are dropped. Unset = a scout answers |
| `CW_LOCAL_TIMEOUT` | 180 | seconds before `cwshunt` drops the local model for a scout |
| `CW_LOCAL_MAX_LOAD` | 75 | percent of cores (1-min load) from which `cwshunt` skips the local model; on macOS, memory pressure warn skips it too |
| `CW_LOCAL_SKIP` | — | command `cwshunt` runs first: any stdout (e.g. `game running: X`) sends the question to a scout, and that text is the reason. Runs without a shell |

Sandbox: every provider gets the same OS box from `sandbox` (cw.json or `CW_SANDBOX`). Default: on, network off, the deny list (and files matching the secret globs under the work dir) unreadable, writes only in the work dir plus temp dirs and build caches (`/tmp`, `$TMPDIR`, `~/Library/Caches`, `~/.cache`, `~/Library/Developer`, Godot's app data). `network: true` opens it, `enabled: false` turns it off, `write`/`deny` add paths; a provider sub-object (`"codex": {...}`) overrides the global values, and lists add. How each provider applies it: Claude (and api) through Claude Code's sandbox settings (network off = `strictAllowlist`, no host allowed); Codex through its permission profile (off = `:danger-full-access`, which also drops its deny-read rules); agy through a `sandbox-exec` profile around the whole process, so its network stays on (its model traffic shares the box) and `"agy": {"network": false}` skips agy. Where the sandbox is unavailable (native Windows, Linux without `bubblewrap`), a Claude worker stops instead of running Bash unsandboxed. A Claude worker that needs one blocked command ends with `PERMISSION: Bash(<cmd>)`; `-a 'Bash(<cmd>)'` runs that exact command outside the box (Codex and agy cannot, so `-a` skips them). `exclude` (and `CW_SANDBOX_EXCLUDE`) lists commands Claude runs outside the box; by default `swift build` and `swift test`, since SwiftPM nests its own sandbox.

Keep settings in `cw.json`, not in `~/.claude/settings.json` `env`: project `.claude/cw.json`, user `~/.claude/cw.json`. `CW_*` env stays as an override, and it beats both files, so a value kept in `settings.json` `env` cannot be changed from a chat. Order: session file, env, project file, user file, default. Unknown keys are an error.

`cw config` reads and changes them (`cw help config`):

```sh
cw config set priority api:claude              # ~/.claude/cw.json (default scope --user)
cw config set --project mode lean              # <repo>/.claude/cw.json
cw config set sandbox.network true             # dotted keys reach the sandbox object
cw config set --session priority claude        # this session only
cw config get priority                         # effective value and its layer
cw config unset --session priority
cw config migrate [--dry-run]                  # move CW_* out of ~/.claude/settings.json env into cw.json
```

VALUE is a JSON literal when it parses (`true`, `40`, `["a"]`), else the env form (`api:claude`). The result is validated like a load; on an error nothing is written (exit 2). `--session` writes `$CW_LOG_DIR/sessions/<id>.json` (id from `CLAUDE_CODE_SESSION_ID` in Claude Code, `CODEX_THREAD_ID` in Codex): only that session sees it, and it beats env; the file goes 7 days after its last change. It needs one of those ids, else exit 2. `sandbox` merges key by key across session, env and user (never from project cw.json). `test_review` and `kill_allow` are env only, `test_paths` env or user file only: `cw config` refuses them elsewhere.

`cw config migrate` moves the `CW_*` entries of `~/.claude/settings.json` `env` into `~/.claude/cw.json` in one step: known settings are validated and moved (legacy names mapped, replacing the same key already in `cw.json`, as env won before), removed knobs are dropped, `CW_KILL_ALLOW`, `CW_TEST_REVIEW` and unknown `CW_*` stay. It backs up `settings.json` (`settings.json.cw-backup-<timestamp>`), prints one line per variable and never a value; an invalid value exits 2 with nothing written. `--dry-run` only reports. Open Claude Code sessions keep the old env until restart.

```json
{ "priority": ["codex", "api", "claude"], "timeout": 1800 }
```

### Spend order

Set the order cw should try providers:

```sh
export CW_PRIORITY=codex:api:claude   # or agy:codex:api:claude to spend the Gemini plan first (scouts, coders)
```

cw takes the first available provider in the list.
Codex uses your ChatGPT plan; `api` bills the Anthropic API key per token.
`claude` uses your Claude subscription.
When a provider runs dry, cw moves on to the next one.
Use `-P provider` only when a technical need requires a specific provider.

## Develop

```sh
claude --plugin-dir .          # run from this folder
claude plugin validate .
claude plugin test .
uv run tools/check.py          # all gates: ruff, pyright, pytest (fake claude, no model call), ts, md, plugin
uv run tools/check.py --only py   # one group: py|ts|sh|md|yaml|plugin; --fix applies fixers
tools/gen_frames.sh            # rebuild frames/ after changing hooks/creatures.ts (needs bun + Pillow)
```

## License

MIT
