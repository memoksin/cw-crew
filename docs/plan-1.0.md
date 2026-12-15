# cw-crew 1.0 plan: system-independent rewrite

Status: approved 2026-12-07 (decisions below are the maintainer's).

## Goal

- Same behavior on macOS, Linux, Windows (Git Bash and PowerShell).
- No user-facing runtime deps beyond `claude`, `git` and Python. `jq`, `perl`, BSD/GNU tool differences gone.
- Every check is a tool, not a habit: one command proves the tree is good, CI runs it on 3 OSes.
- Rule: take more work now if it means less friction later.

## Shape after 1.0

- `cwcrew/`: Python package, stdlib only at runtime.
- `bin/`: 2-line shims per command (`cw`, `cwgo`, ...) for sh, plus `.cmd` twins for Windows. Shims find Python (see Launcher) and run `python -m cwcrew <cmd>`.
- `hooks/`: TypeScript pane, unchanged role. Reads the run files only.
- `contract/`: the file formats between cw, the fleet tools and the pane, with golden fixtures both test suites read.

### Package layout

| Module | Job | Pure? |
|---|---|---|
| `config.py` | every setting in one frozen dataclass. Sources, first wins: env `CW_*` (also via Claude Code `settings.json` `env`), project `.claude/cw.json`, user `~/.claude/cw.json`, defaults. Unknown keys in cw.json are an error. README table is generated from it and a test checks it | yes |
| `contract.py` | dataclasses + parse/serialize for `.meta`, `.events`, `.ask`, `.done`, `.hb`, `live/`, fleet files, the `[cw ...]` meta line; `v` field for format version | yes |
| `routing.py` | priority list + availability readings -> provider decision with all reasons | yes |
| `classify.py` | run result -> none/turns/limit/model/auth/refusal/unknown | yes |
| `streams/{claude,codex,agy}.py` | provider stream -> contract events + result | yes |
| `providers/{claude,api,codex,agy}.py` | availability probe, command line, env | no |
| `platform.py` | the ONLY place with OS branches: spawn in own process group/job, kill tree, process ancestry, atomic replace, file age, msys paths | no |
| `runner.py` | one worker run: spawn, stream, heartbeat, live marker, timeout, `.done` | no |
| `accept.py`, `rerun.py` | acceptance, escalate, auto-continue, provider hop | no |
| `fleet/{go,wait,ls,open,kill,mark,stats,wt,codex_limits}.py` | the helper commands | no |
| `cli.py` | argparse entry for all commands | no |

Pure modules get unit + property tests; the rest get black-box tests.

### Launcher

- Floor: Python 3.11 (3.10 is EOL since 2026-10).
- Shim order: `python3`/`python`/`py -3` if >= 3.11, else `uv run --no-project --python 3.11`, else one error line with the install hint.
- No lazy imports (enforced by Ruff `PLC0415`): a running worker never loads code edited after it started. Replaces the "one `{ }` block" rule.
- Reruns use `sys.executable -m cwcrew`, not `$0`.

### Platform features that stay platform-bound

- agy runs only inside `sandbox-exec` (macOS). Elsewhere the provider reports "agy needs macOS sandbox-exec" and routing skips it.
- Keychain lookups (`CW_*_KEYCHAIN`) are macOS only; env vars work everywhere.
- These are capability checks with a clear reason, not portability bugs.

### Simplify while rewriting

- One routing mode: priority order (`CW_PRIORITY` or `priority` in cw.json, default `claude`). `CW_CODEX=1` becomes `codex:claude`. Today two routing paths exist and drift.
- Audit items P5/P6 (copied fleet-dir and meta regex, role->model copies, jq per field, grep -r walks) are not fixed in bash: the rewrite removes them by design.

## Code standard (enforced by tools)

One entry: `uv run tools/check.py` (add `--fix` to apply fixers). Same command in CI, the pre-commit hook and worker acceptance (`-T`).

### Python

- Ruff format (line 120) and Ruff lint with `select = ["ALL"]`. Ignored only: `D` (docstrings; repo rule is minimal comments), `COM812`/`ISC001` (formatter conflicts), `CPY`. Banned APIs via `TID251`: `os.system`, `subprocess` with `shell=True`, `time.sleep` in tests (flaky-test rule).
- Pyright strict plus opt-ins: `reportUnnecessaryTypeIgnoreComment`, `reportImplicitOverride`, `reportUninitializedInstanceVariable`, `reportUnusedCallResult`, `reportShadowedImports`, `reportPropertyTypeMismatch`, `reportMissingSuperCall`. No `Any` from JSON: every boundary parses into dataclasses. Pyright runs from npm (`package.json`), one Node toolchain for both languages.
- pytest with `-W error`, `--strict-markers`, `xfail_strict`, pytest-randomly (order bugs), pytest-timeout (hangs), Hypothesis for pure modules, coverage with branches, `fail_under = 90`.
- Dev deps pinned in `uv.lock`; runtime deps: none (test asserts `dependencies = []`).

### TypeScript (pane, tools)

- Repo `tsconfig.json` adds on top of the engine's strict: `exactOptionalPropertyTypes`, `noImplicitOverride`, `noImplicitReturns`, `noFallthroughCasesInSwitch`, `noPropertyAccessFromIndexSignature`, `noUnusedLocals`, `noUnusedParameters`, `allowUnreachableCode: false`.
- ESLint flat config: typescript-eslint `strictTypeChecked` + `stylisticTypeChecked`. Prettier for format.
- Dev deps in `package.json` + lockfile.

### Shell, YAML, Markdown

- Shims: ShellCheck `--enable=all`, shfmt. Installed as PyPI wheels (`shellcheck-py`, `shfmt-py`) so `uv sync` brings them.
- GitHub workflows: actionlint (`actionlint-py`).
- Markdown: markdownlint-cli2.
- JSON manifests: `claude plugin validate .`.

### Enforcement layers

1. Agents while editing: `.claude/settings.json` PostToolUse hook on Edit/Write runs the fixer + linter for that one file and feeds errors back.
2. Commit: `.githooks/pre-commit` runs `tools/check.py --staged`.
3. CI: GitHub Actions, matrix macOS / Ubuntu / Windows x Python 3.11 / latest. Required to merge.

## Migration (TDD: failing tests first)

Each step is one worker task with its own spec; steps in one phase run in parallel where files do not overlap. Bash keeps working until its command flips.

### Phase 0: standards and harness (no behavior change)

Done 2026-12-07: pyproject/uv, check.py, hooks, lint config, CI on 3 OSes.

- 0a `pyproject.toml`, `uv.lock`, empty `cwcrew/`, `tools/check.py`, pre-commit hook.
- 0b `package.json`, ESLint/Prettier, stricter tsconfig; fix the TS findings in `hooks/`.
- 0c CI workflow on 3 OSes running `tools/check.py`.
- 0d Spike: get the engine types and `claude plugin test` running in CI (today the types appear only after the engine loads the plugin). Result decides whether CI runs pane tests or only local check does.

### Phase 1: contract freeze

Done 2026-12-07: contract doc, fixtures, `contract.py`, shared TS tests.

- `docs/contract.md` + `contract/fixtures/*.json` from real runs.
- `contract.py` written test-first against the fixtures; `tests/scene.test.ts` reads the same fixtures.

### Phase 2: characterization (the failing suite)

Done 2026-12-07: shell suites ported to pytest black-box tests with Python fakes.

- Port `tests/*.sh` to pytest black-box tests. Fake `claude`/`codex`/`agy`/`app-server` become Python scripts with sh + `.cmd` launchers.
- A `impl` fixture runs each test against `bash` or `py`. On macOS, bash = green (proves the port is faithful). Py = red. Windows CI marks bash as expected-fail.
- Parallel: one worker per suite (cw split by topic: routing, codex, agy, api, accept/escalate, reviewer, worktree; then cwgo, cwwt, cwstats, cwkill).

### Phase 3: migrate (red -> green)

Done 2026-12-07: every command runs from `cwcrew/` behind sh/.cmd shims.

- Pure modules first, parallel, unit + property tests: `config`, `contract`, `routing`, `classify`, `streams/*`.
- `platform.py` with per-OS tests.
- Read-only tools, parallel: `codex_limits`, `stats`, `mark`, `ls`, `open`, `wait`.
- Then `kill`, `wt`, `go`.
- `cw` last: `providers`, `runner`, `accept`, `rerun`.
- A command's shim flips to Python when its black-box suite is green on all 3 OSes.

### Phase 4: cut over

Done 2026-12-07: bash bodies and `tests/*.sh` gone; docs updated (version bump left to release).

- Delete bash bodies, `cwaccept.sh`, `tests/*.sh`; drop `jq`/`perl` from README and checks.
- Update AGENTS.md (checks, rules), the orchestrate skill, the verify skill.
- Version 1.0.0.

## Decisions (2026-12-07)

1. Python floor 3.11 with a uv fallback launcher.
2. One routing mode; the order stays configurable (env, settings.json env, cw.json).
3. Pyright strict + opt-ins.
4. ESLint typescript-eslint strict + Prettier.
