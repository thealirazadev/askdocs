# Changelog

## Unreleased

### Added
- CI runs lint, the format check, and tests on every push and pull request, with a 90 percent
  coverage gate.
- Tests for the Claude client wrapper and the CLI entry point.
- MIT license file.

### Fixed
- Uploads no longer block the server while they are extracted and embedded; the work runs in a
  worker thread, so other requests, `/health` included, are answered meanwhile.
- A failed upload no longer leaves searchable chunks behind: chunks written before the failure
  are deleted, and `/ask` ignores chunks whose document is not in the metadata store.
- Chunks are written to Chroma in batches, so very large documents stay under Chroma's per-call
  limit.
- Citations list only the passages the answer used, instead of every retrieved passage.
- Uvicorn startup and access lines are emitted as JSON, and the duplicate access log is off.
- Upgraded pypdf, black, and transitive packages to resolve security advisories.

## 0.1.0

Upload `.txt`, `.md`, and `.pdf` documents, ask questions answered with citations from
local embeddings and Claude, list and delete documents, with optional API-key auth, a web UI,
and a CLI.
