# Contributing

## Setup

- Needs `git`, `claude`, Python 3.11+ (or [uv](https://docs.astral.sh/uv/)) and Node for the pane tooling.
- Clone, then `uv sync` and `npm install`.
- Enable the pre-commit hook once per clone: `git config core.hooksPath .githooks`. It runs `tools/check.py --staged`.
- Run the plugin from your clone: `claude --plugin-dir .` (or `/reload-plugins` when installed from the folder).

## Layout

- `bin/`: shell shims (and `.cmd` twins) that run `python -m cwcrew <cmd>`.
- `cwcrew/`: the code, stdlib only at runtime. `cli.py` is the entry; `fleet/` has one module per command; `providers/` and `streams/` per provider.
- `hooks/`: the crew pane (TypeScript). `codex/`: the Codex board.
- `skills/`, `commands/`, `codex-commands/`: prompts for the lead.
- `tests/py/`: pytest. `tests/*.test.ts*`: pane tests.
- `contract/fixtures/`: sample run files both test suites read.

Full notes and project rules: [AGENTS.md](AGENTS.md).

## Checks

- `uv run tools/check.py`: the one entry (ruff, pyright, pytest, ESLint, tsc, shellcheck, markdown, yaml, plugin).
  - `--fix` applies fixers; `--only py|ts|sh|md|yaml|plugin` runs one group; `--staged` checks staged files.
- `claude plugin validate .`
- `claude plugin test .`

Run them before you open a pull request.

## Tests

- Write the failing test first, then the code.
- pytest runs the real `bin/` commands against fake `claude`, `codex` and `agy` in `tests/py/fakes`. No test calls a model.
- Pure modules (`config`, `contract`, `routing`, `streams`) have unit tests in `tests/py/unit`.
- Pane tests (`tests/scene.test.ts`, `tests/pane.test.tsx`) read the same fixtures in `contract/fixtures`.
- Do not weaken a test to make it pass: no raised timeouts, dropped asserts or loosened values.
- A test checks that every `CW_*` setting is a row in the README settings table. A new setting needs a row.

## File contract

`cw` and the crew pane share the run files in `$CW_LOG_DIR`. When you change a format, update these together:

- `cwcrew/contract.py`
- `hooks/scene.ts` (`parseEvents`, `buildWorkers`)
- `contract/fixtures/`
- `tests/scene.test.ts`
- [docs/contract.md](docs/contract.md)

The `[cw ...]` meta lines in the fleet `.err` files are parsed by `cwgo`, `cwwait` and `cwls`: keep their format stable.

## Rules in short

- No user-specific paths or names in the repo. Personal setup goes through `CW_*` env or cw.json.
- No lazy imports: a running worker must not load code edited after it started.
- Never widen the worker deny list or weaken the sandbox default.
- UI text is English.
- `frames/` is generated: rebuild it with `tools/gen_frames.sh` (needs bun and Pillow), never edit by hand.

## Commits

Format: `<type>: <description>`, for example `fix: spent api waits 1 h before the next probe`. Types in use: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`.

## Release

Add a short [Unreleased](CHANGELOG.md#unreleased) note with each user-facing change. On release approval, archive the notes under the dated version and use the same text for the GitHub Release. A release is incomplete without both.

1. Bump `version` in `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json`. A test checks that they match.
2. Run `uv run tools/check.py`, `claude plugin validate .` and `claude plugin test .`.
3. Commit and tag.
