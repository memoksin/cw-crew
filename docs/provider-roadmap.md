# Provider roadmap

## What works today

Claude Code and Codex both launch the Python CLI. The lead host, the worker executable and the account that pays for a run are separate decisions. For example, a Codex lead can select `api`, which currently runs Claude Code with an Anthropic key. `codex` currently uses a ChatGPT account.

- `cwcrew/config.py` resolves settings and role orders. Use `cw config get routing.scout` for the effective order.
- `cwcrew/routing.py` chooses an available worker. `cwcrew/providers/probe.py` obtains availability readings.
- `cwcrew/fleet/cw.py` runs the worker. `cwcrew/streams/` normalizes provider output into the shared contract.
- `api_budget_cents` limits estimated spend per Anthropic API worker, including automatic retries. Daily budgets and custom profiles are pending.

## TODO in implementation order

### 1. Separate provider profiles from worker drivers

- [ ] Preserve the built-in IDs and old priority lists. Resolve a user-defined ID to a driver, protocol, base URL, key reference, per-level model IDs and capabilities. Keep profile IDs distinct from driver IDs in quota caches, resume metadata, reports and cost totals. Reserve built-in names.
- [ ] Load profiles from user settings only. Reject raw credentials. Resolve an environment variable or Keychain reference only after selecting the profile. Require user approval for a paid fallback. A project must never redirect a key, enable a paid account or raise a cap.
- [ ] Implement profile selection once in the Python core. Keep host adapters responsible for launch, notifications, permissions and display. Expose decisions and capabilities through CLI JSON so a later OpenCode or Cline plugin can use the same contract. No new host plugins in this phase.
- [ ] Validate with two profiles on one driver. Exhausting one must leave the other usable. A resume must retain its profile and model. Keep the existing changed-tree protection on coder fallback.

### 2. Add API drivers and test each capability

- [ ] Start with the OpenAI API and OpenRouter Responses endpoints. Reuse the Codex driver where supported. The worker currently uses `--ignore-user-config`, so pass the selected non-secret provider settings explicitly. Keep subscription quota probes away from key-based requests.
- [ ] Test OpenCode endpoints by model and protocol. Track Chat Completions separately. A compatible HTTP response alone does not establish tool calling, streaming, usage reporting, resume or sandbox support.
- [ ] Use local fake endpoints first. Test cancellation, authentication errors, 429s, missing models, partial streams, tool errors and redaction of request failures. Never log keys in command arguments, provider errors, traces or board events. Require explicit permission before paid smoke tests.

References: [Codex provider settings](https://learn.chatgpt.com/docs/config-file/config-reference), [OpenRouter with Codex](https://openrouter.ai/blog/tutorials/codex-cli-openrouter/), [OpenCode inference](https://opencode.ai/docs/console/api/inference).

### 3. Share spending limits across workers

- [ ] Add a user-controlled daily budget with an explicit reset timezone. Reserve funds atomically before launch across repos, threads and concurrent workers. Reconcile actual usage, cache charges, retries, probes and abandoned reservations. Fail closed on unknown prices or missing usage when a budget is active.
- [ ] Show remaining funds and the reason a provider was skipped in `cw doctor`, dry runs and the board. Distinguish provider-enforced limits from client estimates. Never treat a local cap as an exhausted account.
- [ ] Test two simultaneous launches against one remaining allowance, restart after a crash, midnight rollover and a manual resume. Verify that automatic fallback cannot silently start a second paid allowance.

### 4. Close remaining host gaps

- [ ] After v0.25.0, route each worker QUESTION to its own Codex lead once, without requiring a board reply. Follow the shared orchestration rules. Answer from the spec, code or context when clear, otherwise ask the user. Resume the same worker with the answer. Test both paths with the board closed and keep PERMISSION handling separate.
- [ ] Clarify that "Send to lead" sends the user's answer. Disable it for blank input and show delivery or fallback status. Test click and Enter with empty, whitespace-only and filled replies in Codex Desktop.
- [ ] Isolate fleet listing, waiting and pending questions across concurrent lead sessions, including workers that have not written a final result yet. Test two sessions in the same checkout and two repositories with the same basename.
- [ ] Verify async completion in the installed Desktop plugin. Keep the Stop fallback until [idle wake-up](../README.md#future-work) works. Named waits now acknowledge the displayed report. If a continuation is still necessary, test a short prompt that preserves the main result and adds only new findings.
- [ ] Compare the board with the Claude pane for effort, context, cost, test results and changed lines. Reuse one event contract and show missing measurements as unavailable.
