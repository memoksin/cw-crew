# File contract (frozen for 1.0)

What `cw` writes and what the others read. Synthetic examples: `contract/fixtures/` (same names as below). Source of truth is the code; this file records it as of the Phase 1 freeze. Every mismatch between a writer and a reader is in the last section.

Conventions

- `$LOG` = `$CW_LOG_DIR`, default `~/.claude/cw-runs`. `$ARCH` = `$LOG-archive` (a sibling, not inside `$LOG`). `RUN` = basename `YYYYMMDD-HHMMSS-<role>-<cw pid>` (local time; `-next` appended on a name clash).
- Units: `start`, `tmo`, `acc_tmo`, `.verdict t`, `.done` rc: seconds / integer. Event `t`, `doneAt`: milliseconds since epoch. `*_ms` JSON fields: ms. File freshness: mtime.
- "append" = `>>` of one whole line; "plain write" = `>`/`printf >` (a reader can see an empty or partial file); "tmp+mv" = atomic.
- "unread" = no code in the repo reads it.

## Per-run files in `$LOG` (`RUN.<ext>`)

| File | Writer (when) | Readers | Atomicity |
|---|---|---|---|
| `.meta` | cw, once at start (before `live/`, before the worker starts) | register (all fields via `Meta`), scene, cw (`.model`, `.effort` of the previous run on `-r`), cwopen (`"resume":"…"` grep), cwstats | plain write; never rewritten |
| `.events` | cw, `jq` over the provider stream, one line per step, then `diff`/`accept`/`accept_end` appended | register (whole file re-read when size changes or at `.done`), scene `parseEvents`, cwstats (`e`, `t`, `ok`), cw (`.e=="result"` tail, `.e=="init"` sid, `error`/`ok` counts) | stream `>` (line-buffered), later `>>`. agy: file rewritten tmp+mv after the run (turns patched). A half-written last line is skipped by readers |
| `.jsonl` | cw, `tee` of the raw provider stdout (claude/api: key redacted) | register detail (`"type":"assistant"` lines), cw (builds `.json`) | stream |
| `.json` | cw at end: claude/api = last `"type":"result"` line of `.jsonl`; codex/agy = synthesized in Claude shape; on provider limit cw rewrites it (only in the `CW_PRIORITY` path; the legacy codex→Claude rerun leaves `.json` as is) | cw, register detail (`.result`), cwstats, cwmark (`session_id` grep), cw resume lookup (`grep -F "\"session_id\":\"SID\""`) | plain write (tmp+mv only for the limit rewrite). Empty file = run produced no result |
| `.err` | provider's stderr (`2>`); cw appends a `cw: claude did not exit…` note | cw (`grep` of limit/model/auth regexes, `tail -5`) | stream |
| `.ask` | cw at end if the report's last QUESTION:/PERMISSION: line is non-empty | register (text), cwopen (existence), cwstats (existence of `.ask`) | plain write |
| `.closed` | `cwopen -x` renames `.ask` to it | nobody reads it (existence only matters by `.ask` being gone) | rename |
| `.done` | cw at end of a run (`write_done`) | register (rc), cwstats (`done_rc`), cw (`-e` existence in the hb loop) | tmp+mv |
| `.hb` | cw heartbeat subshell: `touch` immediately and every 30 s until `.done` exists or cw's pid dies | register (mtime only; stale > 90 s = died) | touch; empty |
| `.accept` | cw, `-T` acceptance output (`> … 2>&1`) | register detail (last 20 lines), `cw_accept_output_ok` (perl scan) | stream |
| `.sp` | cw, codex only: system prompt (`model_instructions_file`) | codex CLI; nobody in this repo | plain write |
| `.sb` | cw, agy only: sandbox-exec profile | `sandbox-exec`; nobody in this repo | plain write |
| `.verdict` | `cwmark` | cwstats (`ok`) | plain write |
| `live/RUN` | cw at start (empty marker); `rm -f` at normal end | register (directory listing only) | `: >`; cw deletes >1 day old ones daily |

### `.meta` (JSON object, one line)

Written with `jq -nc`. Fixtures: `meta.coder.json`, `meta.scout.codex.json`, `meta.coder.agy.json`, `meta.resume.json`, `meta.jev.json`.

| Field | Type | Req | Notes |
|---|---|---|---|
| `name` | string | yes | `CW_NAME` (fleet name from cwgo), `""` otherwise |
| `role` | `scout\|coder\|reviewer` | yes | |
| `model` | string | yes | alias for claude/api (`sonnet`), `codex/<slug>`, `agy/<model>-<effort>`. NOT the resolved id: `.json` `modelUsage` keys hold that |
| `provider` | `claude\|api\|codex\|agy` | yes | |
| `session` | string | yes | lead's `CLAUDE_CODE_SESSION_ID`, `""` if unset |
| `resume` | string | yes | sid being resumed, `""` for a fresh run |
| `task` | string | yes | first non-blank line of the task minus a `goal:`/`task:` prefix, cut to 160 chars |
| `start` | int, **seconds** | yes | |
| `tmo` | int, **seconds** | yes | worker timeout (`-t`/`CW_TIMEOUT`) |
| `web` | bool | yes | unread (declared in `Meta`, not used) |
| `pid` | int | yes | cw's pid; unread (declared, not used) |
| `effort` | string | yes | `low\|medium\|high\|xhigh\|max` |
| `effort_src` | `default\|flag\|resume\|jev` | yes | with `-r` and a previous `.meta` that has `effort`, it is `resume` (`jev` + resume is rare: previous meta without effort) |
| `effort_p` | string | yes | Jev probabilities like `l5 m20 h75`, else `""` |
| `effort_jev` | string | yes | Jev's pick before the step-down, else `""`. Read only by cwstats |
| `maxt` | int | yes | turn limit (`--max-turns`) |
| `branch` | string | yes | `git branch --show-current` of the work dir, `""` if none |
| `wt` | string | yes | worktree name (`-W`), else `""` |
| `cont` | bool | yes | an auto-continue / fallback / escalation segment (`CW_CONT=1`) |
| `contract` | int 1..3 | yes | report-contract level; unread (not in `Meta`) |
| `quota` | object | codex/agy only | `{home:"codex"\|"agy", bucket:"Codex"\|"Gemini Models", five:int\|null, week:int\|null}`. **Percent remaining** (see mismatches) |
| `accept` | `true` | only with `-T` | |
| `acc_tmo` | int, **seconds** | only with `-T` | `CW_ACCEPT_TMO`, default 1800 |

### `.events` (JSON lines)

Every line has `e` (kind) and `t` (**ms**, time cw's jq saw it; for `diff`/`accept`/`accept_end` whole seconds × 1000). Fixtures: `events.claude.jsonl`, `events.codex.jsonl`, `events.agy.jsonl`.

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

Claude shape; fields cw/others read: `type:"result"`, `subtype` string, `is_error` bool, `result` string (the report), `session_id`, `num_turns`, `usage{input_tokens,cache_creation_input_tokens,cache_read_input_tokens,output_tokens}`, `modelUsage{<resolved model>:{…,contextWindow}}` (keys → the meta line's model), `permission_denials[{tool_name,tool_input}]`, optional `structured_output` (only `-S`), `total_cost_usd` + `duration_ms` (**claude/api only**; read by cwstats), `stop_reason`, `api_error_status`, `error.{type,status}`, `api_error_type` (failure class). Synthesized subtypes: `usage_limit`, `context_limit`, `model_unavailable`, `empty_response`, `failed`, `error_max_turns`, `success`. Provider-limit rewrite (`CW_PRIORITY` path only): `result.provider-limit.json` is the shape when `.json` was empty; when `.json` exists its `result`, `session_id`, `num_turns`, `usage` override the defaults (so `result` is the provider's error text; `result.provider-limit.codex.json`) and only `is_error:true` and `subtype` are forced. Codex `num_turns` = 1 + completed command/file/web items. Fixtures: `result.claude.json`, `result.codex.json`. Codex/agy have `modelUsage:{<model>:{}}` (no window), `usage.cache_creation_input_tokens: 0`, no `total_cost_usd`/`duration_ms`.

### `.ask`, `.done`, `.hb`, `.accept`, `.verdict`, `live/RUN`

- `.ask`: one line. QUESTION: the text after `QUESTION:` (prefix stripped). PERMISSION: starts with the literal `PERMISSION: ` then `<Tool>(<exact command or path>) -- <why>`. Fixtures `ask.question.txt`, `ask.permission.txt`. Never written for none/n/a/`-`/empty. If both appear PERMISSION wins.
- `.done`: decimal exit code + `\n` (`done.txt`). rc is cw's `$rc` *after* schema adjustment (`-S` FAIL → 1); `accept=FAIL` does NOT change it (`.done` stays 0). It is NOT the process exit code for QUESTION (3) / PERMISSION (4): `.done` holds 0 there. 142 = timeout. register accepts `^\d+$` ≤ 255; it invents `137` (died) when `.hb` goes stale without `.done`.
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
| `lead-<session>` | ms epoch string (`dirs.lead-session.txt`) | **register** every 10 s (`$.fs.write`), not cw | register, mtime only (stale > 60 s); content unread | plain |
| `.codex-limits` | `{"five":number,"week":number\|null,"plan":string}` (cwcodex passes `usedPercent` through, so decimals are possible; cw truncates with `${used%.*}`) (`codex-limits.json`). **Percent used** | cw via `cwcodex` | cw (`.five`, `.week`, `.plan`) | tmp+mv; reused for `CW_CODEX_TTL` (60 s) by mtime; deleted when a Codex run hits a limit |
| `.codex-models` | raw `codex debug models` JSON: array or `{models:[…]}`; read: `.slug`, `.visibility=="list"`, `.context_window`, `.effective_context_window_percent` (`codex-models.json`) | cw | cw | tmp+mv; TTL `CW_CODEX_MODELS_TTL` (86400 s); stale if `.plan` ≠ current plan |
| `.codex-models.plan` | plan string + `\n` | cw | cw | plain, after the mv |
| `.agy-usage` | TSV from `agy -p /usage`: `bucket<TAB>label<TAB>NN%<TAB>reset ISO` (`agy-usage.tsv`). cw reads col1=`Gemini Models`, col2 `^Five` / `^Weekly`, col3 as number = **percent remaining**; col4 unread | cw | cw | tmp+mv; TTL `CW_AGY_TTL` (60 s); deleted on agy limit |
| `.api-spent` | empty | cw (`touch`) when an api run hits credit/billing | cw (mtime < `CW_API_RETRY`, 3600 s) | |
| `.archived` | empty | cw (`touch`) | cw (mtime < 1 day gates the daily sweep) | |

Archive (`$ARCH`): once a day cw moves every regular file in `$LOG` (maxdepth 1) with `-mtime +1` there, file by file (all extensions, `.verdict`, `.closed`, `.sp` too). `dirs/`, `live/` stay (and `fleet/` too when it sits under the default `$LOG`). Readers that also look in `$ARCH`: cw (`.json` for resume), cwmark, cwstats, cwopen (`.ask`). register and `cwopen answered` (`.meta` scan) do not.

## Fleet files

Dir: `$CW_FLEET`, default `$HOME/.claude/cw-runs/fleet/<basename of the git toplevel, else of the cwd>`. cwgo, cwls, cwopen, cwwait and cwmark all use this default and never read `CW_LOG_DIR`, so with a custom `CW_LOG_DIR` the fleet dir is NOT under `$LOG`. (The README table repeats the wrong `$LOG/fleet` form; not changed here.)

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
  Groups: role, model (the `modelUsage` keys joined with `,`, so the resolved id), effort, source, rc, subtype, sid, turns, new_in (input + cache creation tokens), cache_r, out, denied, seconds, accept, schema, log path of `.json`. The meta line's `rc` is cw's `$rc` (0 for QUESTION/PERMISSION runs); the process exit code differs (3/4).
- Meta line, no JSON (worker died / timeout): `^\[cw (scout|coder|reviewer) (\S+) rc=(\d+)( sid=\S+)? (\d+)s log=(.+\.err)\]$`. `model` is the meta `.model` value (alias); `log=` points at `.err`, and it has no effort/subtype/turns/denied/accept.
- Worktree: `^\[cw WT (\S+) dir=(.+)  merge: cwwt diff\|apply\|rm \1\]$` (two spaces before `merge:`). Printed before the meta line, only with `-W`, and not on the no-JSON path (that path exits first).
- Question: `^\[cw ASK sid=(\S*) q=(.*)\]$` (after the meta line; exit 3; printed only when the result is not `is_error`, else cw exits with rc first).
- Permission: `^\[cw PERM sid=(\S*) req=(.*)\]$` (req without the `PERMISSION:` prefix; exit 4; only when the result is not `is_error`), followed by zero or more:
- Denied: `^\[cw DENIED (\S+) (.*)\]$` (tool name, `tool_input` compact JSON cut to 300 chars; so the closing `]` may be inside the cut text).
- Turn limit note (not a `[cw ` line, so cwwait keeps waiting): `^cw: turn limit hit after (\d+)s, auto-continuing sid=(\S+) \((\d+) left\)$`. cwwait/cwls grep `^cw: turn limit`.
- Other `cw: …` lines (`provider=`, `skipped`, `stopped … trying next provider`, `using <model>`, …) are free text; nobody parses them.

Who parses what: cwwait `^\[cw (scout|coder|reviewer) ` and `^\[cw ` (prints all); cwls role regex, ` rc=142 `, ` rc=0 `, `error_max_turns`, `^\[cw ASK`, `^\[cw PERM`, `accept=FAIL`, and `sid=…`/`turns=…`/`Ns`/`accept=…`/`log=`; cwopen `^\[cw (ASK|PERM) `, `sid=`, `log=(.+)\.json\]$`; cwmark `log=(.+)\.json\]$`; cwgo `^\[cw coder `, ` rc=0 `, ` accept=pass`, `^\[cw (ASK|PERM)`.

## Writer / reader mismatches

1. **Quota units differ by file.** `.meta quota.five/week` and `.agy-usage` are percent *remaining*; `.codex-limits five/week` are percent *used* (cw converts with `100 - x`). Nothing in the field names says which.
2. **Quota concatenation (INFERRED).** `.meta quota.five` is built from `"${cx5:-}${ag5:-}"`. If a run evaluated both providers (agy readings set, agy then skipped on another condition, codex chosen) the strings join (`93` + `100` → 93100). Not reproduced.
3. **`quota.five/week` null is silent.** A failed `100 - null` (week missing) yields `null`; scene treats null as 100% left, same as "no limit".
4. **Meta `model` vs meta-line model.** `.meta model` is an alias (`sonnet`); the `[cw …]` line and `.json modelUsage` carry the resolved id. cwstats groups by the alias, cwls shows nothing of it.
5. **`.json` fields only for claude/api.** `total_cost_usd`, `duration_ms` (cwstats) and event `cost`/`win` (scene) do not exist for codex/agy; scene shows no cost, cwstats falls back to `last_t - start*1000` for minutes. Codex `result` event also lacks `sid`, `turns`, `denied`: scene's `turns` (`result.turns ?? 0`) is 0 for codex, and `runTurns` falls back to `mids.size`, also 0 (no `mid`).
6. **`.jsonl` notes are claude-only.** register's detail view looks for `"type":"assistant"` text blocks; codex (`item.completed`) and agy (`step_update`) streams give no notes.
7. **cwstats misses `-next` runs.** Its regex `^(\d{8}-\d{6}-\w+-\d+)\.(meta|…)` cannot match `…-4242-next.meta` (cw appends `-next` on a clash). register has no such restriction.
8. **cwstats undercounts asks.** It counts `.ask`; `cwopen -x` renames it to `.closed`, which cwstats's extension list does not include.
9. **Split runs across logdir/archive.** The sweep moves files one by one by mtime; cwstats takes the run's files from one directory (the later one it saw), so a run split by the 2-day boundary loses files. INFERRED.
10. **`.done` rc ≠ exit code** for QUESTION (`.done` 0, exit 3) and PERMISSION (0 vs 4); the only trace of the ask is `.ask` and the `[cw ASK|PERM]` line.
11. **Runs ended by `exec` have no `.done`** (auto-continue, escalation): their `.hb` goes stale after the pid exits and register labels the old run `137` (died) even though it succeeded and was continued. The chain logic (`bySid`) hides it in the UI.
12. **cwls info column.** Its regex requires `<N>s` directly before an optional ` accept=…` and then ` log=`; with both `accept=` and `schema=` present, or on the no-JSON meta line (no `turns=`), the info column is empty. Display only.
13. **cwopen/cwmark vs no-JSON meta line.** Both parse `log=(.+)\.json\]$`; the no-JSON line ends in `.err]`, so `ask_of` and cwmark's NAME lookup find nothing (cwmark falls through to sid/base lookups).
14. **cwwait/ASK race (INFERRED).** The meta line is written first, `[cw ASK|PERM]` a moment later; cwwait stops on the meta line and prints `^\[cw ` lines, so it can miss the ASK line when it reads between the two writes (cwopen run afterwards catches it).
15. **Not-atomic writers vs readers.** `.meta` (register retries on empty/parse error), `.ask`, `dirs/<sid>*`, `.verdict`, `NAME.pid` (written twice) are plain writes. `.events` for agy is rewritten tmp+mv after the run while register compares `size`.
16. **`.jsonl` redaction.** claude/api `.jsonl` is redacted (`[api-key]`); codex and agy are not (they never receive the key).
17. **Declared but unread.** `Meta.pid`, `Meta.web`, `meta.contract`, `.events result.denied`, `.verdict note`/`t`, `dirs/<sid>.agy` content, `dirs/lead-*` content, `.agy-usage` col 4, `.sp`, `.sb`, `.closed` content, `NAME.rv.pid`, `NAME.rv.log`, `NAME.patch`.
18. **`effort` values.** cw accepts `xhigh` and `max` (usage text says `auto|low|medium|high`); scene's `EFFORT` table knows only low/medium/high.
19. **`tmo` defaulting.** register uses `meta.tmo ?? 3600`; cw always writes `tmo` (so the default is dead code, and 3600 is the coder default, not the scout's 1200).
20. **Archive visibility.** register ignores `$ARCH`; cwopen `answered` scans `.meta` in `$LOG` only (a resume whose meta was archived no longer counts as an answer).
