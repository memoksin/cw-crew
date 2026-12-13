---
description: Change one cw sandbox key for this session only (e.g. network true, codex.network false, enabled false)
---

# cw sandbox

Codex runs this as plain instructions (no argument substitution). Take the key and value from the user's message (e.g. `network true`).

1. If the user gave a key and a value, run `cw config set --session sandbox.<key> <value>`.
2. Run `cw config get sandbox`.
3. Report the result in one short sentence. Run nothing else.

This changes this session only; other sessions keep their sandbox settings.

`cw` runs outside the Codex sandbox: request escalated permissions for these commands (see the orchestrate skill, references/codex.md).
