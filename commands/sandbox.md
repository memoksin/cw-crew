---
description: Change one cw sandbox key for this session only (e.g. "network true", "codex.network false", "enabled false")
argument-hint: "[key value]"
---

!`if [ -n "$1" ]; then sh "${CLAUDE_PLUGIN_ROOT}/bin/cw" config set --session "sandbox.$1" "$2"; fi; sh "${CLAUDE_PLUGIN_ROOT}/bin/cw" config get sandbox`

Report the result above in one short sentence. Do not run anything else.
