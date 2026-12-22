# Changelog

## Unreleased

### Added
- A startup warning when `API_KEY` is not set, since the documents and ask routes are then open to
  anyone who can reach the server. The README now states the access model plainly: one shared
  key, no per-user access.
- Hybrid retrieval: `/ask` fuses Chroma vector search with BM25 keyword search over a SQLite FTS5
  index by reciprocal rank, so exact codes, identifiers, and names are found. Existing documents
  are indexed from Chroma on startup. Citation `score` is now the fused rank score.
- `CLAUDE_TIMEOUT_SECONDS`, `CLAUDE_MAX_RETRIES`, and `CLAUDE_MAX_TOKENS` settings. The timeout
  defaults to 60 seconds per attempt instead of the SDK's ten minutes.
- `/ask` errors that say what to do next: `503 model_rate_limited` (with `Retry-After` when the
  API sent one), `504 model_timeout`, and `503 model_not_configured` when no API key is set.
- A `model_call` log line per question with input and output tokens, stop reason, and latency,
  and a `model_output_truncated` warning when the answer hit `max_tokens`.
- `/ask` returns `truncated: true` when the answer was cut off at `CLAUDE_MAX_TOKENS`, and the CLI
  and web UI say so, instead of passing an incomplete answer off as whole.
- CLI `--timeout` / `ASKDOCS_TIMEOUT`, default 300 seconds. The fixed 30 second timeout gave up on
  questions the server was still answering within its own 60 second model timeout.
- CI runs lint, the format check, and tests on every push and pull request, with a 90 percent
  coverage gate.
- Tests for the Claude client wrapper and the CLI entry point.
- MIT license file.

### Fixed
- `askdocs delete` quotes the id, so an id holding `/`, `?` or `..` can no longer reach another
  path or lose its tail, and an error body that is JSON of another shape prints the status
  instead of a traceback.
- An answer whose last line used the word "sources" before the `SOURCES:` label (for example
  "Primary sources: the 2019 audit. SOURCES: 2") was cut at the first "sources:" and lost the end
  of its text. The last label on the line is the one read now.
- Changing `EMBEDDING_MODEL` after documents were indexed is caught: the Chroma collection records
  the model that built it, and the store refuses to open with another one (`vector_store_error`,
  naming both) instead of silently ranking questions against vectors from a different model.
- Migrations run in one write transaction. A migration that failed halfway used to leave its
  first statements applied but unrecorded, so every later start failed running it again, and two
  processes opening a fresh data directory together could both apply the same migration.
- Chunks left behind by a failed upload or delete are dropped before the top-k cut instead of
  after it, so they no longer push a real passage out of the answer.
- `TOP_K` and `MAX_UPLOAD_MB` below 1 are refused at startup. `TOP_K=0` answered every question
  as if the documents held no answer, and `MAX_UPLOAD_MB=0` refused every upload.
- Concurrent first requests after startup no longer fail with a 500 while opening a fresh
  data directory: the stores are built once under a lock, so two connections no longer race
  the SQLite migrations, and the keyword index backfill runs once.
- An `X-API-Key` header with a non-ASCII byte is answered with `401 unauthorized` instead of a
  `500`.
- A bad `ASKDOCS_TIMEOUT` or `--timeout` (not a number, zero, negative, or infinite) is reported
  by the CLI as a usage error before any request is sent. A non-numeric value used to crash
  with a traceback.
- `/ask` no longer says no documents are indexed when documents are indexed but no passage was
  retrieved.
- Uploads no longer block the server while they are extracted and embedded; the work runs in a
  worker thread, so other requests, `/health` included, are answered meanwhile.
- A failed upload no longer leaves searchable chunks behind: chunks written before the failure
  are deleted, and `/ask` ignores chunks whose document is not in the metadata store.
- Chunks are written to Chroma in batches, so very large documents stay under Chroma's per-call
  limit.
- The model client is created once and reused instead of once per question, so connections are
  pooled.
- Responses to unhandled exceptions now carry `X-Request-ID` and get a `request_handled` log
  line, and every log line written during a request includes its `request_id`.
- A client-sent `X-Request-ID` is only reused if it is 1 to 128 characters of `[A-Za-z0-9._-]`.
- Citations list only the passages the answer used, instead of every retrieved passage.
- Uvicorn startup and access lines are emitted as JSON, and the duplicate access log is off.
- Upgraded pypdf, black, and transitive packages to resolve security advisories.

## 0.1.0

Upload `.txt`, `.md`, and `.pdf` documents, ask questions answered with citations from
local embeddings and Claude, list and delete documents, with optional API-key auth, a web UI,
and a CLI.
