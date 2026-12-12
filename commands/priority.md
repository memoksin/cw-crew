---
description: Set the cw worker provider order for this session only (e.g. api:claude); the next cw call uses it
argument-hint: "[provider:provider...]"
---

!`if [ -n "$ARGUMENTS" ]; then sh "${CLAUDE_PLUGIN_ROOT}/bin/cw" config set --session priority $ARGUMENTS; fi; sh "${CLAUDE_PLUGIN_ROOT}/bin/cw" config get priority`

Report the line above in one short sentence. Do not run anything else.
