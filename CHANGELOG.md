# Changelog

See [GitHub Releases](https://github.com/memoksin/cw-crew/releases) for v0.26.0 and earlier.

## 0.31.0 - 2027-01-01

- Antigravity workers use auto mode instead of skipping permission checks. The sandbox and read-only scout restrictions stay in place.
- Follow-up test reviews focus on unresolved blockers and regressions in the fixes. A mixed verdict advances the review only when it accounts for every previous blocker.

- Coders and reviewers now start on the strongest level without `-M`: `opus` on Claude, `astra` on Codex. Scouts still start on `haiku` / `luna`. Pass `-M sonnet` or `-M haiku` for clearly simple work. This uses more quota per run.
- A provider without that level runs them at level 2 and keeps its place in your order. `CW_CODER_MODEL` and `CW_REVIEWER_MODEL` keep the role on that model and on level 2; set `CW_CODER_MODEL=sonnet` for the earlier default.

## 0.30.1 - 2026-12-28

- T3 Code opens a dedicated Crew tab for the first worker when the Claude Code or Codex lead uses the orchestration skill. Each thread gets its own board. Hosts with MCP Apps can also show the board in chat.
- The board ignores late refreshes, keeps keyboard focus and answer drafts during updates, and wraps long status text. Embedded boards can send answers through the host. The standalone panel copies answers for chat.
- Claude Code can stop a worker, copy a reply prompt and dismiss requests from the pane. Detached launches use the same completion and Stop hooks as Codex.
- The Codex and T3 Code board follows the session’s creature setting and shows acceptance output and resume commands for finished workers.
- Claude subscription workers request a five-minute prompt cache by default. An explicit `CLAUDE_CODE_PROMPT_CACHE_TTL` still takes precedence.

## 0.30.0 - 2026-12-26

- Claude Code hosts that draw MCP Apps (T3 Code) can show the crew board in the chat. The Claude plugin now ships the `cw-crew-board` MCP server, bound to the session that started it.
- The board fits its height to the cards, sends answers through the standard `ui/message` bridge and never stacks refreshes.

## 0.29.0 - 2026-12-25

CW-Crew 0.29.0 keeps worker panels and notifications in their own lead sessions. This is a regular release in the 0.x beta series.

### Install this version

The default marketplace follows `main`, which still serves 0.28.0 at publication. For a fresh install of 0.29.0, use the tag below. A pinned marketplace stays on that version.

```sh
# Claude Code
claude plugin marketplace add 'https://github.com/memoksin/cw-crew.git#v0.29.0'
claude plugin install cw-crew@cw-crew
```

```sh
# Codex
codex plugin marketplace add https://github.com/memoksin/cw-crew.git --ref v0.29.0
codex plugin add cw-crew@cw-crew
```

### Upgrade notes

Finish active workers, update both plugins and restart both clients together. Older panes can pick up workers from another session.

Before starting a worker, check project settings and remove `accept`, `local_cmd`, `apply_risky`, `accept_fail_re`, `log_dir`, `log_keep`, `fleet`, `agy_home` and `wt_root`. Review acceptance scripts and pass them with `-T`. Keep trusted overrides in user settings or the environment.

### Worker and session fixes

- The Claude Code pane opens only for workers launched by the current session. Codex board reads, actions and completion notices stay with their lead. A board without a thread ID stays empty and refuses actions.
- Project settings can no longer choose host commands, override acceptance checks or redirect worker state. File deny lists now combine across settings layers. The settings CLI rejects writes from processes marked as workers.
- Codex and agy worker launches drop inherited Anthropic API credentials even when selected through defaults.
- `cwgo -A` keeps the worktree if its diff changes during main-tree acceptance or cannot be checked again. Review the remaining edits before cleanup.
- `cwwait NAME` reports a worker that exited without a result. The next fleet sweep skips the acknowledged report.
- Missing results and provider errors now record a nonzero status in worker metadata and completion files, even if the provider process exited successfully.

### Limits and verification

- Use trusted checkouts. Host-side checks run repository code. Sandbox enforcement depends on the provider CLI and operating system. Paid profiles are optional and spending limits are estimates.
- Claude workers require WSL2 on Windows. Codex notifications cannot wake an idle Desktop thread. Use `cwwait` to collect outstanding reports.
- Local checks used macOS and simulated providers. Live providers, graphical sessions and native Linux and Windows installs remain unverified for this build.

## 0.28.0 - 2026-12-23

- The shunt hook now judges how much a call prints. It denies wide ranges (`Read` with `limit: 2000`, `sed -n 1,350p`), `command cat` and whole files of very long lines. Narrow `head`, `tail` and `bat -r` calls on big files now pass.

## 0.27.0 - 2026-12-17

Chat Completions is opt-in. The default provider order and sandbox settings are unchanged.

### Added

- Codex workers can use Chat Completions through an opt-in local adapter. Set `chat_bridge` to `true` in a trusted Chat profile. Optionally cap each call with `max_output_tokens`. See the [configuration example](https://github.com/memoksin/cw-crew/blob/v0.27.0/docs/provider-roadmap.md#configure-a-paid-profile).
- Read `cw: chat_error=<code>` on stderr to distinguish an upstream 502 (`upstream_http_502`) from certificate failures (`tls_verify`), truncated replies (`finish_length`) and invalid usage data.

### Fixes

- Session settings now follow the same restriction as project settings and cannot activate paid profiles. Worker logs mask both the provider key and the temporary adapter credential.
- `cwwt apply` keeps edits made after the patch snapshot visible in the next diff.
- Workers respect timeouts and exit grace periods when a child keeps stdout open after the provider exits.
- If budget settlement fails, the worker records a failure, clears its live marker and keeps the reservation without retrying.

### Known limitations

- The adapter buffers replies and supports fresh text tasks with one function call at a time. Resume, web, schemas, images and incremental upstream streaming are unsupported.
- One live OpenRouter protocol check passed on an earlier adapter build. End-to-end compatibility with live providers remains unverified for this release.
