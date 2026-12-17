# Provider roadmap

## What works today

Claude Code and Codex both launch the Python CLI. The lead host, the worker executable and the account that pays for a run are separate decisions. For example, a Codex lead can select `api`, which currently runs Claude Code with an Anthropic key. `codex` currently uses a ChatGPT account.

- `cwcrew/config.py` resolves settings and role orders. Use `cw config get routing.scout` for the effective order.
- `cwcrew/routing.py` chooses an available worker. `cwcrew/providers/probe.py` obtains availability readings.
- `cwcrew/fleet/cw.py` runs the worker. `cwcrew/streams/` normalizes provider output into the shared contract.
- Key-backed Responses profiles reuse Codex without subscription probes. The profile ID prefixes the model in reports and statistics. The driver still controls sandbox policy.

## Configure a paid profile

Add these fields to the **user** file at `~/.config/cw-crew/cw.json`. The example uses placeholder prices. Replace them with your provider's current cents per million tokens for fresh input, cached input and output, in that order. Set the environment variable outside the checkout. A macOS Keychain service can be referenced as `keychain:service-name`.

```json
{
  "profiles": {
    "personal": {
      "driver": "codex",
      "protocol": "responses",
      "base_url": "https://api.openai.com/v1",
      "key_ref": "env:MY_OPENAI_KEY",
      "models": {"1": "gpt-5"},
      "capabilities": ["tools", "stream", "usage", "resume", "sandbox"],
      "prices": {"gpt-5": [100, 10, 400]},
      "allow_fallback": false
    }
  },
  "api_budget_cents": 50,
  "daily_budget": {"cents": 200, "timezone": "UTC"}
}
```

Use `cw scout -P personal -n --json <<< "check routing"` to inspect the decision without reading the key. Remove `-n --json` only for a paid run. Only user settings, the environment or an explicit CLI selection can activate a paid profile. Project and session settings cannot select one. A user priority list can place a profile first. A later paid profile requires `allow_fallback: true`. A budgeted paid run cannot start a second allowance automatically. Resume keeps the saved profile and model. Keep each ID bound to one account.

For OpenRouter use `https://openrouter.ai/api/v1`, a separate key reference and its full model ID. For OpenCode, keep separate profiles per model and protocol. Declare only capabilities verified on that endpoint. Optional `schema` and `web` capabilities gate those flags for Responses.

For Chat Completions, set `"protocol": "chat_completions"` and `"chat_bridge": true` together in a user profile. Without the second field the profile stays disabled. Use a base URL such as `https://gateway.example/v1` and the endpoint's model ID. Codex connects to an authenticated loopback adapter. The adapter posts to `/chat/completions` and converts each complete reply to a Responses event stream. Only Codex executes tools. Use fresh text tasks and one function call at a time. The endpoint must return token usage. Resume, web, schema, images and incremental upstream streaming are unsupported. A 429 pauses that profile for an hour. The next eligible run retries directly because the Anthropic credit probe uses a different protocol.

A Chat profile may set `"max_output_tokens": 256`. The bridge sends the lower of this cap and the request limit as `max_tokens` per call. Reasoning may consume the entire allowance. A truncated reply fails with `finish_length` even if it contains text.

Read `cw: chat_error=<code>` on stderr. Codex may omit the body for 429. `upstream_http_502` means the remote endpoint returned 502. Other codes distinguish client input (`client_payload`), transport (`dns`, `connection`, `timeout`, `tls`, `tls_verify`), remote errors (`upstream_error`), invalid replies (`response_json`, `response_shape`, `response_size`), incomplete turns (`finish_*`) and missing or invalid accounting (`usage_missing`, `usage_invalid`).

For `tls_verify`, use a Python 3.11+ runtime with a trusted CA store. The launcher tries `python3` first on PATH. From a checkout with a verified project environment, run `.venv/bin/python -m cwcrew cw scout -P personal -n --json <<< "check routing"` to check routing only. Keep certificate and hostname verification enabled.

The daily ledger lives beside the user settings in `budget.sqlite3`. UTC works on every platform. Other time zones require IANA data from the system or the Python `tzdata` package. Each paid launch reserves `api_budget_cents` for its start day. Final usage replaces the reservation, rounded up to cents. A crash or unknown usage retains the full hold until local midnight. The client cannot stop an in-flight paid turn at an exact dollar amount. Use a provider spending limit for a hard cap. Credit probes are disabled while a budget is active.

## Verification

Run `uv run pytest tests/py/responses_smoke.py` with Codex installed. It uses a temporary home, a dummy credential and loopback Responses and Chat Completions servers. The regular fake CLI suite covers tool errors, profile routing and resumes. No paid provider has been certified by these checks. The board reply harness simulates the Desktop bridge in Node. Installed Desktop and live OpenCode checks remain open below.

## Checklist

### 1. Separate provider profiles from worker drivers

- [x] Preserve the built-in IDs and old priority lists. Resolve a user-defined ID to a driver, protocol, base URL, key reference, per-level model IDs and capabilities. Keep profile IDs distinct from driver IDs in quota caches, resume metadata, reports and cost totals. Reserve built-in names.
- [x] Load profiles from user settings only. Reject raw credentials. Resolve an environment variable or Keychain reference only after selecting the profile. Require user approval for a paid fallback. A project must never redirect a key, enable a paid account or raise a cap.
- [x] Implement profile selection once in the Python core. Keep host adapters responsible for launch, notifications, permissions and display. Expose decisions and capabilities through CLI JSON so a later OpenCode or Cline plugin can use the same contract. No new host plugins in this phase.
- [x] Validate with two profiles on one driver. Exhausting one must leave the other usable. A resume must retain its profile and model. Keep the existing changed-tree protection on coder fallback.

### 2. Add API drivers and test each capability

- [x] Start with the OpenAI API and OpenRouter Responses endpoints. Reuse the Codex driver where supported. The worker currently uses `--ignore-user-config`, so pass the selected non-secret provider settings explicitly. Keep subscription quota probes away from key-based requests.
- [ ] Test OpenCode endpoints by model and protocol. Track Chat Completions separately. A compatible HTTP response alone does not establish tool calling, streaming, usage reporting, resume or sandbox support.
- [x] Use local fake endpoints first. Test cancellation, authentication errors, 429s, missing models, partial streams, tool errors and redaction of request failures. Never log keys in command arguments, provider errors, traces or board events. Require explicit permission before paid smoke tests.

References: [Codex provider settings](https://learn.chatgpt.com/docs/config-file/config-reference), [OpenRouter with Codex](https://openrouter.ai/blog/tutorials/codex-cli-openrouter/), [OpenCode inference](https://opencode.ai/docs/console/api/inference).

### 3. Share spending limits across workers

- [x] Add a user-controlled daily budget with an explicit reset timezone. Reserve funds atomically before launch across repos, threads and concurrent workers. Reconcile actual usage, cache charges, retries, probes and abandoned reservations. Fail closed on unknown prices or missing usage when a budget is active.
- [x] Show remaining funds and the reason a provider was skipped in `cw doctor`, dry runs and the board. Distinguish provider-enforced limits from client estimates. Never treat a local cap as an exhausted account.
- [x] Test two simultaneous launches against one remaining allowance, restart after a crash, midnight rollover and a manual resume. Verify that automatic fallback cannot silently start a second paid allowance.

### 4. Close remaining host gaps

- [x] After v0.25.0, route each worker QUESTION to its own Codex lead once, without requiring a board reply. Follow the shared orchestration rules. Answer from the spec, code or context when clear, otherwise ask the user. Resume the same worker with the answer. Test both paths with the board closed and keep PERMISSION handling separate.
- [ ] Clarify that "Send to lead" sends the user's answer. Disable it for blank input and show delivery or fallback status. Test click and Enter with empty, whitespace-only and filled replies in Codex Desktop.
- [x] Isolate fleet listing, waiting and pending questions across concurrent lead sessions, including workers that have not written a final result yet. Test two sessions in the same checkout and two repositories with the same basename.
- [ ] Verify async completion in the installed Desktop plugin. Keep the Stop fallback until [idle wake-up](../README.md#future-work) works. Named waits now acknowledge the displayed report. If a continuation is still necessary, test a short prompt that preserves the main result and adds only new findings.
- [x] Compare the board with the Claude pane for effort, context, cost, test results and changed lines. Reuse one event contract and show missing measurements as unavailable.
