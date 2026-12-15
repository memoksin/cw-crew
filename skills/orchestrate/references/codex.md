# Lead in Codex (GPT)

You are the lead: read "Opus" in SKILL.md as you. The playbook holds as written; only these host parts change.

- Commands: the plugin's `bin/` is not on PATH. Call `<skill-dir>/../../bin/<name>`, where `<skill-dir>` is the folder of this skill's SKILL.md (the path in your skills list). Resolve it to an absolute path once and reuse it.
- Sandbox: run every `cw*` command outside the Codex sandbox (ask for escalated permissions; the user can allow the prefix once). Inside it, workers have no network, cannot write `~/.claude/cw-runs` and cannot start their own sandbox, so cw refuses with one line. Dry runs (`-n`), `cwls`, `cwopen` and `cwstats` work inside.
- Subagents: never use Codex's own subagents (spawn_agent, multi-agent). The rule against the Agent tool means them.
- Background runs: launch each worker in a separate Bash call with `cwgo -d NAME <role> ...`. The async hook can signal completion while you work. Collect unreported results with bare `cwwait` and verify them. Ignore late notices for reports already collected. When you have no other work, wait in the foreground with `cwwait` and a long timeout. Repeat until no worker is running or unreported. Send progress updates while waiting. A final reply ends the turn and the hook cannot wake an idle thread.
- Questions to the user (AskUserQuestion in SKILL.md): ask in chat, then stop and wait.
- Shunt: the hook denies a whole-file `cat`/`sed` of a 350+ line file in your shell, as it does for a Claude lead.
- Crew pane and `/crew`: Claude Code only. Use `cwls` and `cwopen`.
- Crew board: the plugin's MCP server `cw-crew-board` gives the Codex app a live board. After you start the first worker, call the `crew_board` tool once (it opens the widget; the user sees every worker, open questions and resume commands). `crew_status` returns the same list as text. If the tools are missing, the MCP server did not load; carry on with `cwls`.
- Chat updates: include the running worker count after a batch starts and when it changes. Use the latest board or fleet result, count pending questions separately, and keep the update to one line.
- Workers: the same `CW_PRIORITY` / cw.json order as a Claude lead. Your own model is not a worker; a `-M astra` worker is a separate `codex exec` process. Codex workers start with plugins and hooks off, so this plugin does not load inside them.
- Settings: when the user asks to change one (provider order, sandbox), run `cw config set --session priority api:claude` (or `sandbox.network true`) for this thread only, or without `--session` for good. The next cw call uses it. Claude Code has `/cw-crew:priority` (writes the user cw.json), `/cw-crew:sandbox` (this session) and `/cw-crew:config` for this.
