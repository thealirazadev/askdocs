# Changelog

## Unreleased

### Added
- `CLAUDE_TIMEOUT_SECONDS`, `CLAUDE_MAX_RETRIES`, and `CLAUDE_MAX_TOKENS` settings. The timeout
  defaults to 60 seconds per attempt instead of the SDK's ten minutes.
- `/ask` errors that say what to do next: `503 model_rate_limited` (with `Retry-After` when the
  API sent one), `504 model_timeout`, and `503 model_not_configured` when no API key is set.
- A `model_call` log line per question with input and output tokens, stop reason, and latency,
  and a `model_output_truncated` warning when the answer hit `max_tokens`.
- CI runs lint, the format check, and tests on every push and pull request, with a 90 percent
  coverage gate.
- Tests for the Claude client wrapper and the CLI entry point.
- MIT license file.

### Fixed
- The model client is created once and reused instead of once per question, so connections are
  pooled.
- Citations list only the passages the answer used, instead of every retrieved passage.
- Uvicorn startup and access lines are emitted as JSON, and the duplicate access log is off.
- Upgraded pypdf, black, and transitive packages to resolve security advisories.

## 0.1.0

Upload `.txt`, `.md`, and `.pdf` documents, ask questions answered with citations from
local embeddings and Claude, list and delete documents, with optional API-key auth, a web UI,
and a CLI.
