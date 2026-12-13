---
description: Set the cw worker provider order in your cw.json (e.g. api:claude); every session's next cw call uses it
argument-hint: "[provider:provider...]"
---

!`if [ -n "$ARGUMENTS" ]; then sh "${CLAUDE_PLUGIN_ROOT}/bin/cw" config set --user priority $ARGUMENTS && sh "${CLAUDE_PLUGIN_ROOT}/bin/cw" config unset --session priority; fi; sh "${CLAUDE_PLUGIN_ROOT}/bin/cw" config get priority`

Report the line above in one short sentence. Do not run anything else.
