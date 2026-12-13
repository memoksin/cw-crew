---
description: Read or change cw settings in cw.json (get, set, unset, with --user, --project or --session)
---

# cw config

Codex runs this as plain instructions (no argument substitution). Pass the user's request straight to `cw config`:

- `cw config get [KEY]`
- `cw config set KEY VALUE [--user|--project|--session]`
- `cw config unset KEY [--user|--project|--session]`

With no request, run `cw config get`. Report the output briefly. Run nothing else.

`cw` runs outside the Codex sandbox: request escalated permissions for these commands (see the orchestrate skill, references/codex.md).
