# Security policy

## Supported versions

Only the latest release (0.1.0, the version in `pyproject.toml`) on `main` receives security
fixes.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting
(Security tab, "Report a vulnerability") or email thealirazadev@gmail.com with the
steps to reproduce. You should get a reply within 72 hours.

## How askdocs protects documents and keys

- The optional `X-API-Key` check on data routes uses a constant-time comparison, and the key
  and header value are never logged. It is one key shared by every client, not per-user access:
  anyone holding it can read and delete every document. Run one instance per group that must
  not see each other's documents. With no key set, the server warns at startup.
- Uploads are limited to `.txt`, `.md`, and `.pdf` files, and the size limit (10 MB by default,
  `MAX_UPLOAD_MB`) is enforced while the body is read: a `POST /documents` whose Content-Length,
  or whose bytes received so far, pass the limit plus 64 KB of multipart framing is refused with
  `413 file_too_large` before the rest is read or the API key is checked, so no client can make
  the server spool an unbounded body to disk.
- PDFs are also capped after decompression, because a few kilobytes of compressed PDF can expand
  into hundreds of megabytes of text: more than 2000 pages, more than 10 million extracted
  characters, or tripping pypdf's own stream limits is rejected with `413 file_too_large`.
  Malformed, password-protected, and unreadable encrypted PDFs return `422 extraction_failed`
  instead of a server error.
- Questions are capped at 2000 characters and validated before any model call.
- Document text, metadata, and embeddings stay on local disk. Only the passages retrieved for a
  question are sent to the Claude API.
- Log lines are structured JSON, and secrets such as `ANTHROPIC_API_KEY` and `API_KEY` are not
  passed as log fields.

## Known advisories in dependencies

`pip-audit` reports chromadb advisories (GHSA-36p7-vc44-83pf, GHSA-xph7-9rjv-w5fr,
GHSA-2wm9-hf6c-p5cr). All three are in Chroma's HTTP server: its collection endpoint loading
remote embedding models with `trust_remote_code`, and its multi-tenant authorization providers.
askdocs never starts that server. It uses the embedded `PersistentClient` in-process, behind its
own API, and never sets `trust_remote_code`. No chromadb release fixes them yet; 1.x carries the
same three plus a pre-authentication variant of the first (GHSA-f4j7-r4q5-qw2c), and would force
every existing index to be rebuilt, so askdocs stays on 0.5.23 until a fixed release ships.
Running Chroma as a separate server is not supported.

`pip-audit` also reports orjson advisories (PYSEC-2026-4403, PYSEC-2026-4405,
PYSEC-2026-4406: a key-cache collision and a released-buffer read in `loads()`, and an
out-of-bounds write in compact `dumps()` of nested arrays). orjson is installed only as a
chromadb dependency, and chromadb imports it only in its HTTP server and HTTP clients, which
askdocs never loads; askdocs itself parses and writes JSON with the standard library and
pydantic. No orjson release fixes any of the three yet.
