---
description: Set the cw worker provider order (e.g. api:claude) for every session; with no order, show the current one
---

# cw priority

Codex runs this as plain instructions (no argument substitution). Take the provider order from the user's message (e.g. `api:claude`).

1. If the user gave an order, run these two commands, in this order:
   - `cw config set --user priority <order>`
   - `cw config unset --session priority`

   The first writes the user-level cw.json, so new sessions keep it. The second drops this session's own override so the new order applies now.
2. Run `cw config get priority`.
3. Report that line in one short sentence. Run nothing else.

`cw` runs outside the Codex sandbox: request escalated permissions for these commands (see the orchestrate skill, references/codex.md).
