# Changelog

See [GitHub Releases](https://github.com/memoksin/cw-crew/releases) for v0.26.0 and earlier.

## Unreleased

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
