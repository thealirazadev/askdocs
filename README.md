# askdocs

askdocs answers questions over your own `.txt`, `.md`, and `.pdf` files, and every answer cites the
passages it was built from. Documents, embeddings, and metadata stay on local disk; only the
passages retrieved for a question are sent to Claude.

It is a FastAPI service with a small web UI and a CLI on top of the same HTTP API.

## How it works

```mermaid
flowchart LR
    subgraph Ingest["POST /documents"]
        U[Upload] --> V[Validate type and size]
        V --> X[Extract text<br/>UTF-8 or pypdf]
        X --> C[Chunk<br/>up to 1000 chars, ~150 overlap]
        C --> E[Embed locally<br/>all-MiniLM-L6-v2]
        E --> CH[(Chroma<br/>chunks + vectors)]
        CH --> SQ[(SQLite<br/>document row)]
    end
    subgraph Ask["POST /ask"]
        Q[Question] --> R[Vector + BM25 search<br/>fused by rank, top-k]
        CH --> R
        SQ --> R
        R --> P[Numbered passages<br/>to Claude]
        P --> A[Answer + SOURCES line]
        A --> F[Citations filtered to<br/>the passages it used]
    end
```

- **Chunking.** Text is split into chunks of at most 1000 characters that end on a paragraph
  break, a sentence end, or failing those a word end, so no chunk cuts a word in half (only a
  single token over 500 characters is ever split). Neighbouring chunks overlap by up to 150
  characters, starting on a word. These are constants in `app/services/chunking.py`, not
  settings. Each chunk keeps its character offsets and is stored in Chroma as
  `{document_id}:{index}`.
- **Hybrid retrieval.** Each question runs a vector search in Chroma and a BM25 keyword search
  over a SQLite FTS5 index of the same chunks, and the two rankings are merged with reciprocal
  rank fusion. The keyword side finds exact tokens the embedding model blurs, such as error
  codes, part numbers, and names. FTS5 is part of SQLite, so it adds no dependency, and documents
  indexed before it existed are filled in from Chroma on startup.
- **Citations come from the model's own source list.** Retrieved passages are numbered in the
  prompt, and Claude is told to answer only from them and to finish with `SOURCES: 1, 3` or
  `SOURCES: none`. askdocs strips that line and returns citations only for the passages it names.
  If the line is missing or names no valid passage, every retrieved passage is returned instead.
- **Document text is treated as data.** Each passage and the question are fenced in tags. Any
  passage or question tag inside them, opening or closing, is escaped, so a document can neither
  end its block early nor forge a numbered passage that would pull a citation onto another file.
  The system prompt tells Claude not to follow instructions found inside them. This lowers the risk of a document steering the answer; it is not a guarantee.
- **When nothing answers the question.** With no documents indexed, `/ask` returns `200`, a fixed
  message, and no citations, without calling Claude. With documents indexed, the top-k passages are
  always sent (there is no similarity cutoff), and the prompt tells Claude to say the documents do
  not contain the answer and reply `SOURCES: none`, which yields an empty citation list.
- **Embeddings are local.** Chroma's bundled `all-MiniLM-L6-v2` runs on ONNX Runtime and is
  downloaded once on first use. `EMBEDDING_MODEL` can point at a sentence-transformers model
  instead; changing it after indexing requires re-uploading documents.
- **Auth.** Off by default. When `API_KEY` is set, every documents and ask route requires a matching
  `X-API-Key` header, compared in constant time. `GET /health` and the web UI stay open. With no
  `API_KEY`, the server logs a warning at startup that the data routes are open.
- **Access model: one shared key, no per-user access.** askdocs keeps a single collection of
  documents and checks a single key. Everyone who has that key (or, with no key set, everyone who
  can reach the server) can list, upload and delete every document and ask questions over all of
  them. There are no user accounts, roles, per-document permissions or per-client keys, and
  rotating the key means changing `API_KEY` for every client at once. To keep groups' documents
  apart, run a separate instance with its own `DATA_DIR` and `API_KEY` for each group, and put
  the server behind your own authenticating proxy if it needs per-person sign-in.
- **Errors.** Every non-2xx response is `{"error": {"code": "...", "message": "..."}}` with a stable
  snake_case code (`unsupported_file_type`, `file_too_large`, `model_rate_limited`, ...). Stack traces
  go to the JSON log, never to the client. Every response, a `500` included, carries an
  `X-Request-ID`, and every log line written while handling that request has the same
  `request_id`. A client-sent `X-Request-ID` is reused only if it is 1 to 128 characters of
  `A-Z a-z 0-9 . _ -`. Each model call logs a `model_call` line with input and output tokens,
  stop reason, and latency, never the prompt or the answer.

The reasoning behind these choices is in [docs/decisions.md](docs/decisions.md).

## Quickstart

Requires Python 3.11+, [uv](https://docs.astral.sh/uv/), and an Anthropic API key.

```bash
git clone https://github.com/thealirazadev/askdocs.git
cd askdocs
cp .env.example .env        # set ANTHROPIC_API_KEY
uv sync
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The web UI is at `http://127.0.0.1:8000/` and the OpenAPI docs at `http://127.0.0.1:8000/docs`.

Index a file and ask about it:

```bash
curl -F "file=@notes.md" http://127.0.0.1:8000/documents
# {"id": "3f2a...", "filename": "notes.md", "num_chunks": 4, "status": "indexed"}

curl -X POST http://127.0.0.1:8000/ask \
  -H "Content-Type: application/json" \
  -d '{"question": "What did we decide about the release date?"}'
# {"answer": "...", "citations": [{"document_id": "3f2a...", "filename": "notes.md",
#   "chunk_index": 2, "snippet": "...", "score": 0.71}], "truncated": false}
```

Add `-H "X-API-Key: $API_KEY"` to both when `API_KEY` is set.

The CLI talks to a running server:

```bash
uv run python -m cli.askdocs_cli add notes.md
uv run python -m cli.askdocs_cli list
uv run python -m cli.askdocs_cli ask "What did we decide about the release date?"
uv run python -m cli.askdocs_cli delete <document-id>
```

It reads `--base-url` / `ASKDOCS_URL` (default `http://127.0.0.1:8000`), `--api-key` /
`ASKDOCS_API_KEY`, and `--timeout` / `ASKDOCS_TIMEOUT` (default 300 seconds, longer than the
server's model timeout and retries).

## Configuration

Read from the environment or `.env` (see `app/config.py` and `.env.example`).

| Variable | Default | Purpose |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | (empty) | Key for the Claude API. Required for `/ask` to return answers. |
| `DATA_DIR` | `./data` | Holds the Chroma store (`chroma/`) and the SQLite database (`askdocs.db`). |
| `CLAUDE_MODEL` | `claude-opus-5-5` | Model used to compose answers. |
| `CLAUDE_TIMEOUT_SECONDS` | `60` | Timeout for each attempt at the model call. |
| `CLAUDE_MAX_RETRIES` | `2` | Retries on connection errors, 429, and 5xx, with exponential backoff and `Retry-After`. |
| `CLAUDE_MAX_TOKENS` | `1024` | Cap on answer length. A reply cut off at the cap is logged as `model_output_truncated`. |
| `EMBEDDING_MODEL` | (empty) | sentence-transformers model to use instead of the bundled MiniLM. Requires the `sentence-transformers` package. |
| `API_KEY` | (empty) | When set, data routes require a matching `X-API-Key` header. One key shared by all clients; see the access model above. |
| `MAX_UPLOAD_MB` | `10` | Upload size limit, checked before extraction. Cap request size in a reverse proxy too if the service is exposed. |
| `TOP_K` | `5` | Passages retrieved per question when the request does not set `top_k`. |
| `LOG_LEVEL` | `INFO` | Level for the JSON logger. |

## API

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/health` | open | Liveness check, returns `{"status": "ok"}`. |
| `POST` | `/documents` | key if set | Multipart upload of one `.txt`, `.md`, or `.pdf` file. `201` with id and chunk count, or `200` with the existing document and `"duplicate": true` if the same bytes are already indexed. |
| `GET` | `/documents` | key if set | Indexed documents, newest first. |
| `DELETE` | `/documents/{document_id}` | key if set | Removes the document and its chunks. `204`, or `404` if unknown. |
| `POST` | `/ask` | key if set | `{"question": str, "top_k": int?}` (question 1 to 2000 chars, `top_k` 1 to 20). Returns `answer`, `citations` and `truncated` (the answer hit `CLAUDE_MAX_TOKENS`). |
| `GET` | `/` | open | Web UI (static assets under `/web`). |

Request and response bodies and every error code are specified in
[docs/api-contracts.md](docs/api-contracts.md).

## Tests

```bash
uv run ruff check .
uv run black --check .
uv run pytest
```

Claude is mocked, so the suite needs no API key or network access to Anthropic. Chroma and
SQLite run for real against a temporary directory. CI runs all three on every push and pull
request and fails below 90 percent coverage. Details are in [docs/testing.md](docs/testing.md).

## Project layout

```
app/        FastAPI app: routers, services (extraction, chunking, embeddings, vector store,
            metadata, Claude client, answering), schemas, errors, logging, SQL migrations
cli/        HTTP client for add, list, delete, and ask
web/        Single static page: upload, ask, answer with citation chips
tests/      Unit and integration tests, PDF fixtures
docs/       Architecture, design decisions, API contracts, UI design, testing
```

## Design notes

[docs/architecture.md](docs/architecture.md) covers the pipeline, data model, and where state
lives. [docs/decisions.md](docs/decisions.md) records the decisions and why they were made.

## License

MIT. See [LICENSE](LICENSE).
