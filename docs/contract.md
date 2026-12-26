# File contract

What `cw` writes and what the other tools read: the crew pane (`hooks/`), the fleet commands, `cwstats`. Synthetic examples are in `contract/fixtures/` (same names as below). The code is the source of truth (`cwcrew/contract.py`, `hooks/scene.ts`); this file is the reference. Known limits of the formats are in the last section.

## Conventions

- `$LOG` = `$CW_LOG_DIR`, default `~/.claude/cw-runs`. `$ARCH` = `$LOG-archive` (a sibling, not inside `$LOG`). `RUN` = basename `YYYYMMDD-HHMMSS-<role>-<cw pid>` (local time; `-next` appended on a name clash).
- Units: `start`, `tmo`, `acc_tmo`, `.verdict t`, `.done` rc: seconds / integer. Event `t`, `doneAt`: milliseconds since epoch. `*_ms` JSON fields: ms. File freshness: mtime.
- "append" = `>>` of one whole line; "plain write" = `>`/`printf >` (a reader can see an empty or partial file); "tmp+mv" = atomic.
- "unread" = no code in the repo reads it.

## Per-run files in `$LOG` (`RUN.<ext>`)

| File | Writer (when) | Readers | Atomicity |
|---|---|---|---|
| `.meta` | cw, once at start (before `live/`, before the worker starts) | register (all fields via `Meta`), scene, cw (`.model`, `.effort` of the previous run on `-r`), cwopen (`"resume":"…"` text match), cwstats | plain write; never rewritten |
| `.events` | cw, from the provider stream, one line per step, then `diff`/`accept`/`accept_end` appended | register (whole file re-read when size changes or at `.done`), scene `parseEvents`, cwstats (`e`, `t`, `ok`), cw (last `result` event, `init` sid, `error`/`ok` counts) | stream `>` (line-buffered), later `>>`. agy: file rewritten tmp+mv after the run (turns patched). A half-written last line is skipped by readers |
| `.jsonl` | cw, `tee` of the raw provider stdout (claude/api: key redacted) | register detail (`"type":"assistant"` lines), cw (builds `.json`) | stream |
| `.json` | cw at end: claude/api = last `"type":"result"` line of `.jsonl`; codex/agy = synthesized in Claude shape; on provider limit cw rewrites it | cw, register detail (`.result`), cwstats, cwmark (`session_id` match), cw resume lookup (`"session_id":"SID"` text match) | plain write (tmp+mv only for the limit rewrite). Empty file = run produced no result |
| `.err` | provider's stderr (`2>`); cw appends a `cw: claude did not exit…` note | cw (limit/model/auth regexes, last 5 lines) | stream |
| `.ask` | cw at end if the report's last QUESTION:/PERMISSION: line is non-empty | register (text), cwopen (existence), cwstats (existence of `.ask`) | plain write |
| `.closed` | `cwopen -x` renames `.ask` to it | nobody reads it (existence only matters by `.ask` being gone) | rename |
| `.done` | cw at end of a run (`write_done`) | register (rc), cwstats (`done_rc`), cw (`-e` existence in the hb loop) | tmp+mv |
| `.hb` | cw heartbeat thread: touched at once and every 30 s until `.done` exists or cw's pid dies | register (mtime only; stale > 90 s = died) | touch; empty |
| `.accept` | cw, `-T` acceptance output (`> … 2>&1`) | register detail (last 20 lines), the `CW_ACCEPT_FAIL_RE` scan | stream |
| `.sp` | cw, codex only: system prompt (`model_instructions_file`) | codex CLI; nobody in this repo | plain write |
| `.sb` | cw, agy only: sandbox-exec profile | `sandbox-exec`; nobody in this repo | plain write |
| `.verdict` | `cwmark` | cwstats (`ok`) | plain write |
| `live/RUN` | cw at start (empty marker); `rm -f` at normal end | register (directory listing only) | empty write; cw deletes ones older than 1 day daily |

### `.meta` (JSON object, one line)

One compact JSON object (`cwcrew/contract.py`). Fixtures: `meta.coder.json`, `meta.scout.codex.json`, `meta.coder.agy.json`, `meta.resume.json`.

| Field | Type | Req | Notes |
|---|---|---|---|
| `name` | string | yes | `CW_NAME` (fleet name from cwgo), `""` otherwise |
| `role` | `scout\|coder\|reviewer` | yes | |
| `model` | string | yes | alias for claude/api (`sonnet`), `codex/<slug>`, `agy/<model>-<effort>`. NOT the resolved id: `.json` `modelUsage` keys hold that |
| `provider` | `claude\|api\|codex\|agy` | yes | |
| `session` | string | yes | lead's `CLAUDE_CODE_SESSION_ID` or `CODEX_THREAD_ID`, `""` if unset |
| `resume` | string | yes | sid being resumed, `""` for a fresh run |
| `task` | string | yes | first non-blank line of the task minus a `goal:`/`task:` prefix, cut to 160 chars |
| `start` | int, **seconds** | yes | |
| `tmo` | int, **seconds** | yes | worker timeout (`-t`/`CW_TIMEOUT`) |
| `web` | bool | yes | unread (declared in `Meta`, not used) |
| `pid` | int | yes | cw's pid; unread (declared, not used) |
| `effort` | string | yes | `low\|medium\|high\|xhigh\|max` |
| `effort_src` | `default\|flag\|resume` | yes | with `-r` and a previous `.meta` that has `effort`, it is `resume`. `jev` is still read, never written |
| `maxt` | int | yes | turn limit (`--max-turns`) |
| `branch` | string | yes | `git branch --show-current` of the work dir, `""` if none |
| `wt` | string | yes | worktree name (`-W`), else `""` |
| `cont` | bool | yes | an auto-continue / fallback / escalation segment (`CW_CONT=1`) |
| `contract` | int 1..3 | yes | report-contract level; unread (not in `Meta`) |
| `quota` | object | codex/agy only | `{home:"codex"\|"agy", bucket:"Codex"\|"Gemini Models", five:int\|null, week:int\|null}`. **Percent remaining** (see mismatches) |
| `accept` | `true` | only with `-T` | |
| `acc_tmo` | int, **seconds** | only with `-T` | `ACCEPT_TMO` in `cwcrew/accept.py`, 1800 |

### Session ownership

`RUN.meta.session` identifies the launching lead. The pane compares it to `$.session.id()`. The board compares it to the host's `_meta.threadId` for every read and action; with `--claude` (one server per Claude session) a call without a `threadId` uses `CLAUDE_CODE_SESSION_ID`. Empty IDs match nothing. File age, cwd, provider `init.sid`, worker `result.session_id` and `resume` never grant ownership. A heartbeat measures liveness only.

A detached launch records the lead in `NAME.owner`. Codex hooks require the event's `session_id` to match that owner (or the run metadata for older slots). A worker process, a marked subagent or a conflicting thread environment suppresses delivery. PostToolUse and Stop claim separate markers. Collecting a report acknowledges it for both.

Roll out the pane, board server, widget, worker launcher and wake hook together. Reload open Claude sessions, restart Codex and reopen the board. A separately managed system hook must point to the same revision. Older panes can still adopt workers from a patched lead. To roll back, revert the isolation commit and reload all consumers. No log or fleet migration is needed.

### `.events` (JSON lines)

Every line has `e` (kind) and `t` (**ms**, time cw saw it; for `diff`/`accept`/`accept_end` whole seconds × 1000). Fixtures: `events.claude.jsonl`, `events.codex.jsonl`, `events.agy.jsonl`.

| `e` | Fields (all other than `e`,`t` per provider as marked) | Written by |
|---|---|---|
| `init` | `sid` string (claude: session_id; codex: thread_id; agy: conversation_id). codex also `win` int (context window tokens, 0 if unknown) | stream, 1st line (a resume replays old events first on claude; scene resets state at each `init`) |
| `tool` | `tool` string (Claude tool name; codex: `Bash`/`Edit`/`WebSearch`; agy: its own `run_command`, `read_file`…), `arg` string ≤120 chars, optional `note` ≤60 chars (claude: Bash description; codex: the command whitespace-collapsed, `/bin/zsh -lc ` or `/bin/bash -lc ` prefix trimmed, quotes kept, ≤60). claude also `ctx` int (input+cache tokens of the message), `mid` string (last 8 of message id) | stream |
| `think` | claude: `ctx`, `mid`; codex: optional `note` (reasoning summary ≤60). agy never emits it | stream |
| `text` | claude: `ctx`, `mid`; agy: `ctx`; codex: none | stream |
| `ok` / `error` / `denied` | none. Result of the previous tool call; `denied` if its text matches `permission\|denied\|not allowed` (codex: `Operation not permitted\|Permission denied`; agy: also `not permitted`) | stream |
| `result` | `ok` bool, `sub` string (result subtype: `success`, `error_max_turns`, `failed`, …). claude: `sid`, `turns`, `denied` (unread), `out`, `cost` (USD), `cin`, `nin`, `win`. codex: `cin`,`nin`,`out` only (turn.completed) or `ok:false,sub:"failed"` only. agy: `sid`,`turns` (patched to the count of agent responses),`denied`,`out`,`cin`,`nin`; no `cost`, no `win` | stream, last |
| `diff` | `add`, `del`, `files` ints. Only when the tree changed during the run | `>>` after the stream |
| `accept` | none. Acceptance command started | `>>` (only when `-T` and the run is clean) |
| `accept_end` | `ok` bool, `rc` int. Acceptance finished (also written with `ok:false` just before an escalation re-exec) | `>>` |

Token units, all tokens: `out` = output tokens. `cin` = cached input: claude `cache_read_input_tokens`, codex `cached_input_tokens`, agy `cache_read_tokens`. `nin` = new input: claude `input_tokens + cache_creation_input_tokens`, codex `input_tokens − cached_input_tokens`, agy `input_tokens`. `ctx` = context size at that step: claude `input + cache_read + cache_creation` of the assistant message, agy `input + cache_read`; codex has none. `win` = context window. `cost` = USD. Order after the stream: `result`, `diff`, `accept`, `accept_end`.

### `.json` (result)

Claude shape; fields cw/others read: `type:"result"`, `subtype` string, `is_error` bool, `result` string (the report), `session_id`, `num_turns`, `usage{input_tokens,cache_creation_input_tokens,cache_read_input_tokens,output_tokens}`, `modelUsage{<resolved model>:{…,contextWindow}}` (keys → the meta line's model), `permission_denials[{tool_name,tool_input}]`, optional `structured_output` (only `-S`), `total_cost_usd` + `duration_ms` (**claude/api only**; read by cwstats), `stop_reason`, `api_error_status`, `error.{type,status}`, `api_error_type` (failure class). Synthesized subtypes: `usage_limit`, `context_limit`, `model_unavailable`, `empty_response`, `failed`, `error_max_turns`, `success`. Provider-limit rewrite: `result.provider-limit.json` is the shape when `.json` was empty; when `.json` exists its `result`, `session_id`, `num_turns`, `usage` override the defaults (so `result` is the provider's error text; `result.provider-limit.codex.json`) and only `is_error:true` and `subtype` are forced. Codex `num_turns` = 1 + completed command/file/web items. Fixtures: `result.claude.json`, `result.codex.json`. Codex/agy have `modelUsage:{<model>:{}}` (no window), `usage.cache_creation_input_tokens: 0`, no `total_cost_usd`/`duration_ms`.

### `.ask`, `.done`, `.hb`, `.accept`, `.verdict`, `live/RUN`

- `.ask`: one line. QUESTION: the text after `QUESTION:` (prefix stripped). PERMISSION: starts with the literal `PERMISSION: ` then `<Tool>(<exact command or path>) -- <why>`. Fixtures `ask.question.txt`, `ask.permission.txt`. Never written for none/n/a/`-`/empty. If both appear PERMISSION wins.
- `.done`: decimal exit code + `\n` (`done.txt`). rc is cw's result code *after* schema adjustment (`-S` FAIL → 1); `accept=FAIL` does NOT change it (`.done` stays 0). It is NOT the process exit code for QUESTION (3) / PERMISSION (4): `.done` holds 0 there. 142 = timeout. register accepts `^\d+$` ≤ 255; it invents `137` (died) when `.hb` goes stale without `.done`.
- `.hb`: empty (`hb.txt`), mtime is the data. Left in place after the run.
- `.accept`: free text (`accept.txt`).
- `.verdict`: `{"ok":bool,"note":string,"t":int seconds}` (`verdict.json`); only `ok` is read.
- `live/RUN`: empty (`live.marker`).
- Runs that end by `exec` (auto-continue, escalation) write no `.done` for the old run and remove its `live/` marker; the new run (same pid, new RUN) takes over. Provider fallbacks (`exec "$0"`) do write `.done` first.

## `$LOG/dirs/` (cw state, not per run)

| File | Content | Writer | Readers | Notes |
|---|---|---|---|---|
| `<sid>` | work dir path + `\n` (`dirs.sid.txt`) | cw after a run with a sid | cw on `-r` (`cat`) | plain write |
| `<sid>.codex` | model slug + `\n` (`dirs.sid.codex.txt`) | cw | cw: existence = "Codex session"; content = model on resume | plain |
| `<sid>.agy` | agy home path + `\n` (`dirs.sid.agy.txt`) | cw | cw: existence only; **content unread** (agy home is recomputed) | plain |
| `lead-<session>` | ms epoch string (`dirs.lead-session.txt`) | legacy panes only | ignored, including on resume | plain |
| `.codex-limits` | `{"five":number,"week":number\|null,"plan":string}` (cwcodex passes `usedPercent` through, so decimals are possible; cw truncates with `${used%.*}`) (`codex-limits.json`). **Percent used** | cw via `cwcodex` | cw (`.five`, `.week`, `.plan`) | tmp+mv; reused for `LIMITS_TTL` (60 s, codex.py) by mtime; deleted when a Codex run hits a limit |
| `.codex-models` | raw `codex debug models` JSON: array or `{models:[…]}`; read: `.slug`, `.visibility=="list"`, `.context_window`, `.effective_context_window_percent` (`codex-models.json`) | cw | cw | tmp+mv; TTL `MODELS_TTL` (86400 s, codex.py); stale if `.plan` ≠ current plan |
| `.codex-models.plan` | plan string + `\n` | cw | cw | plain, after the mv |
| `.agy-usage` | TSV from `agy -p /usage`: `bucket<TAB>label<TAB>NN%<TAB>reset ISO` (`agy-usage.tsv`). cw reads col1=`Gemini Models`, col2 `^Five` / `^Weekly`, col3 as number = **percent remaining**; col4 unread | cw | cw | tmp+mv; TTL `USAGE_TTL` (60 s, agy.py); deleted on agy limit |
| `.api-spent` | empty | cw (`touch`) when an api run hits credit/billing | cw (mtime < `RETRY_SECONDS` in `cwcrew/providers/api.py`, 3600 s) | |
| `.archived` | empty | cw (`touch`) | cw (mtime < 1 day gates the daily sweep) | |

Archive (`$ARCH`): once a day cw moves every regular file in `$LOG` (maxdepth 1) with `-mtime +1` there, file by file (all extensions, `.verdict`, `.closed`, `.sp` too). `dirs/`, `live/` stay (and `fleet/` too when it sits under the default `$LOG`). Readers that also look in `$ARCH`: cw (`.json` for resume), cwmark, cwstats, cwopen (`.ask`). register and `cwopen answered` (`.meta` scan) do not.

## Fleet files

Dir: `$CW_FLEET`, default `~/.claude/cw-runs/fleet/<basename of the git toplevel, else of the cwd>` (`config.fleet_dir`). It is never under `CW_LOG_DIR`: with a custom `CW_LOG_DIR` the fleet dir stays at the default unless `CW_FLEET` is set.

`cwgo NAME …` (a clash becomes `NAME.2`, `NAME.3`…). Fixtures `fleet.NAME.*`, `err.fleet.txt`.

| File | Writer | Readers | Content |
|---|---|---|---|
| `NAME.task` | cwgo (reserved empty with noclobber, then filled; removed if cwgo fails early) | cw (stdin), cwls (mtime = start time), cwgo `-A` review | task text |
| `NAME.out` | cw stdout (redirect) | cwwait (`tail -c 6000`), cwgo (first non-blank line must be `DONE…` for `-A`) | report |
| `NAME.err` | cw stderr (redirect) | cwwait, cwls, cwopen, cwmark, cwgo | free `cw: …` notes + the `[cw …]` lines below |
| `NAME.pid` | cwgo: first its own pid, then overwritten with cw's pid (plain, two writes) | cwwait, cwls (`kill -0`) | integer + `\n` |
| `NAME.seen` | cwgo / cwwait (`touch`) | cwwait, cwls | empty |
| `NAME.rv.pid` | cwgo `-A`: **cwgo's own** `$$`, not the reviewer's | nobody | |
| `NAME.rv.out` | reviewer stdout (`-A`) | cwgo (first non-blank line: `review: 0 blocker` / `review: clean`) | |
| `NAME.rv.log` | reviewer stderr (`-A`) | nobody | |
| `NAME.patch` | cwgo `-A` | nobody; never removed (kept on rollback failure, left over otherwise) | |
| `.apply.lock/` | cwgo `-A` (mkdir lock) | cwgo | directory |

## stderr lines of cw (also the fleet `NAME.err`)

One line each. Regexes are PCRE; `\S` = non-space. Fixture `metaline.txt`.

- Meta line, normal end (after `[cw WT]`, before ASK/PERM):
  `^\[cw (scout|coder|reviewer) (\S+) effort=(\w+)\((default|flag|resume|jev)\) rc=(\d+) (\S+) sid=(\S*) turns=(\S+) new_in=(\d+) cache_r=(\d+) out=(\d+) denied=(\d+) (\d+)s( accept=(pass|FAIL\((rc=\d+|output)\)))?( schema=(pass|FAIL))? log=(.+\.json)\]$`
  Groups: role, model (the `modelUsage` keys joined with `,`, so the resolved id), effort, source, rc, subtype, sid, turns, new_in (input + cache creation tokens), cache_r, out, denied, seconds, accept, schema, log path of `.json`. The meta line's `rc` is cw's result code (0 for QUESTION/PERMISSION runs); the process exit code differs (3/4).
- Meta line, no JSON (worker died / timeout): `^\[cw (scout|coder|reviewer) (\S+) rc=(\d+)( sid=\S+)? (\d+)s log=(.+\.err)\]$`. `model` is the meta `.model` value (alias); `log=` points at `.err`, and it has no effort/subtype/turns/denied/accept.
- Worktree: `^\[cw WT (\S+) dir=(.+)  merge: cwwt diff\|apply\|rm \1\]$` (two spaces before `merge:`). Printed before the meta line, only with `-W`, and not on the no-JSON path (that path exits first).
- Question: `^\[cw ASK sid=(\S*) q=(.*)\]$` (after the meta line; exit 3; printed only when the result is not `is_error`, else cw exits with rc first).
- Permission: `^\[cw PERM sid=(\S*) req=(.*)\]$` (req without the `PERMISSION:` prefix; exit 4; only when the result is not `is_error`), followed by zero or more:
- Denied: `^\[cw DENIED (\S+) (.*)\]$` (tool name, `tool_input` compact JSON cut to 300 chars; so the closing `]` may be inside the cut text).
- Turn limit note (not a `[cw ` line, so cwwait keeps waiting): `^cw: turn limit hit after (\d+)s, auto-continuing sid=(\S+) \((\d+) left\)$`. cwwait/cwls match `^cw: turn limit`.
- Other `cw: …` lines (`provider=`, `skipped`, `stopped … trying next provider`, `using <model>`, …) are free text; nobody parses them.

Who parses what: cwwait `^\[cw (scout|coder|reviewer) ` and `^\[cw ` (prints all); cwls role regex, ` rc=142 `, ` rc=0 `, `error_max_turns`, `^\[cw ASK`, `^\[cw PERM`, `accept=FAIL`, and `sid=…`/`turns=…`/`Ns`/`accept=…`/`log=`; cwopen `^\[cw (ASK|PERM) `, `sid=`, `log=(.+)\.json\]$`; cwmark `log=(.+)\.json\]$`; cwgo `^\[cw coder `, ` rc=0 `, ` accept=pass`, `^\[cw (ASK|PERM)`.

## Known limits

Places where a writer and a reader do not line up. Display or statistics only; none breaks a run.

1. **Quota units differ by file.** `.meta quota.five/week` and `.agy-usage` are percent *remaining*; `.codex-limits five/week` are percent *used* (cw converts with `100 - x`). The field names do not say which.
2. **A null quota is silent.** A missing `week` gives `null`; the pane treats null as 100% left, the same as "no limit".
3. **`.meta model` vs the meta line.** `.meta model` is an alias (`sonnet`); the `[cw …]` line and `.json modelUsage` carry the resolved id. `cwstats` groups by the alias.
4. **`.json` fields only for claude/api.** `total_cost_usd`, `duration_ms` (`cwstats`) and the event fields `cost`/`win` (pane) do not exist for codex/agy: the pane shows no cost, `cwstats` falls back to `last_t - start*1000` for minutes. The Codex `result` event also lacks `sid`, `turns`, `denied`, so the pane's turn count is 0 for Codex.
5. **`.jsonl` notes are claude-only.** The pane's detail view reads `"type":"assistant"` text blocks; Codex (`item.completed`) and agy (`step_update`) streams give no notes.
6. **`cwstats` skips some files.** `contract.RUN_FILE` matches `meta|json|done|ask|events|verdict` and no `-next` suffix: runs whose name got `-next` are not counted, and an ask closed with `cwopen -x` (`.closed`) no longer counts as an ask.
7. **`.done` rc differs from the exit code** for QUESTION (`.done` 0, exit 3) and PERMISSION (0 vs 4). The trace of the ask is `.ask` and the `[cw ASK|PERM]` line.
8. **Runs ended by `exec` have no `.done`** (auto-continue, escalation). Their `.hb` goes stale after the pid exits and the pane would label the old run `137` (died); its chain logic (`bySid`) hides it.
9. **Non-atomic writers.** `.meta` (the pane retries on empty or parse error), `.ask`, `dirs/<sid>*`, `.verdict` and `NAME.pid` (written twice) are plain writes. The agy `.events` file is rewritten with tmp+mv after the run while the pane compares `size`.
10. **Redaction.** claude/api `.jsonl` has the API key replaced by `[api-key]`; codex and agy runs never receive it.
11. **Declared but unread.** `Meta.pid`, `Meta.web`, `meta.contract`, `.events result.denied`, `.verdict note`/`t`, `dirs/<sid>.agy` content, `dirs/lead-*` content, `.agy-usage` col 4, `.sp`, `.sb`, `.closed` content, `NAME.rv.pid`, `NAME.rv.log`, `NAME.patch`.
12. **`effort` values.** cw accepts `xhigh` and `max`; the pane's `EFFORT` table knows only low/medium/high.
13. **`tmo` default.** The pane uses `meta.tmo ?? 3600`; cw always writes `tmo`, so the default is never used.
14. **Archive visibility.** The pane ignores `$ARCH`; `cwopen answered` scans `.meta` in `$LOG` only.
