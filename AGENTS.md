# cw-crew

Claude Code plugin: `orchestrate` skill + `cw` worker CLI + crew pane (hooks module).

## Layout

- `skills/orchestrate/SKILL.md`: lead's playbook. Commands named bare (`cw`), plugin `bin/` is on PATH.
- `bin/`: sh shims (+ `.cmd` twins) that run `python -m cwcrew <cmd>` via `bin/cwpy` (Python >= 3.11, else uv). macOS, Linux, Windows. Needs `git` and the selected provider CLI.
- `cwcrew/`: the code. `cli.py` entry, `config.py` settings, `routing.py` providers, `runner.py` worker run, `accept.py`/`rerun.py`, `contract.py` file formats, `platform.py` per-OS code.
- `cwcrew/providers/` (agy, api, claude, codex), `cwcrew/streams/` (event parsers), `cwcrew/fleet/` (one module per command: cw, go, wait, ls, open, kill, mark, wt, stats, codex_limits).
- `tests/py/`: pytest (fake claude/codex/agy are Python scripts in `tests/py/fakes`). `tests/*.test.ts*`: pane tests.
- `cwstats`: local report over the run logs; `--export` stays numbers-only.
- `hooks/register.tsx`: pane, `/crew`, polling of `$CW_LOG_DIR` (default `~/.claude/cw-runs`): full list once per session, then only `live/` (cw marker per running worker) + `fs.stat`.
- `hooks/scene.ts`: card layout + text. `hooks/creatures.ts`: sprites.
- Codex plugin: `.codex-plugin/plugin.json`, `.agents/plugins/marketplace.json`, `hooks/codex-hooks.json` (same gates as `hooks/hooks.json`, `${PLUGIN_ROOT}`). GPT-lead notes: `skills/orchestrate/references/codex.md`.
- `codex/board.html` + `cwcrew/board.py`: crew board (MCP App) for Codex and T3 Code. Claude's `plugin.json` starts it with `--claude`.
- `commands/`: Claude slash commands (`priority`, `sandbox`, `config`). `register.tsx` answers them through `cw config` with no model turn; the `!` blocks are the fallback.
- `frames/`: generated PNGs. Rebuild: `tools/gen_frames.sh` (bun + Pillow). Never edit by hand.
- `types/index.d.ts`: `$.state` contract. Every state key the module uses goes here.

## Contract between cw and the pane

- Per run in `$CW_LOG_DIR`: `.meta` (start), `.events` (one JSON line per step), `.ask` (QUESTION/PERMISSION), `.done` (rc).
- Change a file format → update `cwcrew/contract.py`, `scene.ts` `parseEvents`/`buildWorkers`, `contract/fixtures` and `tests/scene.test.ts` together.
- Fleet (`cwgo`/`cwwait`/`cwls`/`cwopen`): `$CW_FLEET/NAME.{task,out,err,pid,seen}`. They parse `[cw ...]` meta lines from `.err`: keep that format stable.

## Rules

- Providers are agy (scouts + coders, level 2, sandbox-exec box), codex, api, claude; order comes from `CW_PRIORITY` or `priority` in cw.json, selection lives in `cwcrew/routing.py`; the API key never reaches logs.
- No user-specific paths or names. Personal setup goes through env (`CW_*`) or cw.json, documented in README's table (a test checks it).
- Codex threads default to `codex`, other shells to `claude`. Explicit provider order wins.
- Stdlib only at runtime. No `jq`/`perl`/`rg`/`fd` in code (scouts may use `rg`/`fd`).
- No lazy imports (Ruff PLC0415): a running worker never loads code edited after it started.
- Roles: scout, coder, reviewer. A new role touches `Role` in `cwcrew/routing.py`, `fleet/cw.py`, the role regexes in `cwcrew/contract.py`, `Role` in `scene.ts`, `creatures.ts` + `tools/dump.ts` (then `tools/gen_frames.sh`).
- One OS box for every provider, from `sandbox` (cw.json / `CW_SANDBOX`, resolved by `config.box`). Default on and fail closed (`failIfUnavailable`: no sandbox on native Windows = no Claude run). Only the user turns it off or opens the network, in their own config; code never weakens the default.
- Worker safety tiers live in `cwcrew/` (deny / ask / allow). Never widen deny; `cwkill` only stops the worker's own tree or `CW_KILL_ALLOW` prefixes.
- UI text in English.
- Bump `version` in `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json` on each release (a test checks they match).
- Treat "güncelle" as approval to push and release; do not ask again.
- Write docs for new readers: no history, no personal names, every claim checked against code.
- After each release, update both the Claude plugin (GitHub) and Codex plugin (local repo).

## Checks

- `claude plugin validate .`
- `claude plugin test .`
- `tsc -p .` (types appear in `.claude-plugin/types/` after the engine loads the plugin)
- `uv run tools/check.py`: the one entry (ruff, pyright, pytest, ESLint, tsc, shellcheck, md, yaml, plugin). `--fix`, `--only py|ts|sh|md|yaml|plugin`, `--staged`.
- `pytest` runs bin/cw against fakes; `claude plugin test` cannot start processes.
- Smoke: `bin/cw scout <<< "Reply ok. No tools."` → meta line `rc=0`.
- Enable the pre-commit hook once per clone: `git config core.hooksPath .githooks`.
- Local run: `claude --plugin-dir .`, or `/reload-plugins` when installed from this folder.
