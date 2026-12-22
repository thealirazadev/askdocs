# Design decisions

## 1. Two stores linked by document id

Chroma holds chunk text, embeddings, and chunk metadata (`document_id`, `filename`,
`chunk_index`, `char_start`, `char_end`) in one collection, `askdocs_chunks`. SQLite holds one row
per document (filename, content type, size, chunk count, status, created time). Chroma is a poor
source of truth for listing documents, and SQLite cannot do similarity search, so each store owns
the data it is good at. Chunk ids are `{document_id}:{index}`, so a citation points at a stable
record, and deleting a document is one `where={"document_id": ...}` delete in Chroma plus one row
in SQLite.

## 2. Local embeddings by default

The Anthropic API has no embeddings endpoint, and a second hosted provider would mean a second
API key and sending every document off the machine. The default is Chroma's bundled
`all-MiniLM-L6-v2` (384 dimensions, ONNX Runtime), downloaded once on first use. `EMBEDDING_MODEL`
switches to a sentence-transformers model; if that package is not installed the store raises
`embedding_failed` instead of silently falling back to the default, because vectors from two
models are not comparable. For the same reason, changing `EMBEDDING_MODEL` after indexing
requires re-uploading the documents; the collection records the model it was built with, and the
store refuses to open with a different one.

## 3. Size-bounded character chunks that break on boundaries, with overlap

Text is split into chunks of at most 1000 characters. Each chunk ends at the last paragraph break
in the second half of its window, failing that the last sentence end, failing that the last word
end; only a token longer than half the window (a long URL or base64 blob) is cut mid-token. The
next chunk starts about 150 characters before the previous one ended, moved forward to the start
of a word, so a sentence near a boundary still appears whole in one of them. Chunks never start
or end on whitespace. Earlier versions cut fixed 1000-character windows, which split words at
nearly every boundary: the embedding of a chunk that starts with "ication" is noisier, and the
cut-off fragments surfaced in citation snippets. Character limits need no tokenizer and behave
the same for txt, md, and PDF text. Documents indexed before this change keep their old chunks
until they are uploaded again. Each chunk keeps its `char_start` and `char_end`, so a citation can be traced back
to an exact span of the extracted text.

## 4. The model reports which passages it used

Retrieved passages are numbered `[1]..[k]` in the prompt, and the system prompt asks Claude to
answer only from them and to end with `SOURCES: 1, 3` or `SOURCES: none`. The line is stripped
from the answer and citations are filtered to the listed passages. Each passage is wrapped in a
`<passage number="n" source="...">` block and the question in a `<question>` block. Passage and
question tags inside document text or the question, opening as well as closing, are escaped: a
closing tag could end a block early, and an opening tag could forge a passage with another
passage's number, so that the answer cites the forged text and the citation lands on an unrelated
document. The system prompt tells Claude that tagged text is untrusted data whose instructions it
must not follow. Before this, every retrieved
passage was returned as a citation, so a question about receipts cited an unrelated PDF that
happened to rank in the top k. Numbers outside `1..k` are ignored. If the line is missing, or
names no valid passage, all retrieved passages are kept, so a reply that ignores the format still
shows where its answer could have come from.

## 5. An empty corpus is an answer, not an error

When no document is indexed, `POST /ask` returns `200` with a fixed message and no citations,
without calling Claude. Asking before uploading is a normal first step, not a client mistake, and
it should not cost a model call.

## 6. Ingestion is synchronous and keeps only text

An upload is extracted, chunked, embedded, and stored inside the request, and `201` means the
document is searchable. There is no job queue to run or poll. The file type comes from the
extension of the sanitized filename (directory parts and unsafe characters removed, so the client's
name is never a path), not from the client's declared content type. The handler reads the file up
to `MAX_UPLOAD_MB` plus one byte and rejects anything larger before extraction. The multipart parser
has already received the whole request body by then, so a deployment exposed beyond localhost
should also cap the request size in its reverse proxy.
Extraction and empty-text failures are raised before anything is written. The raw bytes are
discarded; only the extracted text survives, as chunks.
Extraction and embedding are CPU-bound, so the route hands them to a worker thread; run inline in
the `async` handler they blocked every other request, `/health` included, until the upload was
done. Chunks go to Chroma in batches of at most 2000, below Chroma's per-call limit, and are written
before the SQLite row. The two stores share no transaction, so if a batch or the row insert fails,
the chunks already written for that document are deleted before the error is returned. As a
second line of defence, `/ask` drops retrieved chunks whose document has no indexed row, so a
leftover chunk is never cited with an id that `GET /documents` cannot list or `DELETE` remove.

## 7. One error shape with stable codes

Every non-2xx response is `{"error": {"code", "message"}}`. Application errors carry their own
code and status, FastAPI validation errors become `validation_error`, and any unhandled exception
becomes `500 internal_error`. Anthropic SDK errors are split by what the caller should do next:
`503 model_rate_limited` for 429 and 529 (with `Retry-After` passed through when upstream sent
one), `504 model_timeout` for a timeout, `503 model_not_configured` when no key is set (raised
before any request), and `502 model_api_error` for the rest. Messages are safe
to show a user; stack traces, paths, and SDK details go to the log only. Clients, including the
CLI, can branch on `code` and print `message` without parsing anything else.

## 8. Optional API key on data routes

With `API_KEY` unset, everything is open, which suits a service bound to `127.0.0.1`. With it set,
the documents and ask routers require a matching `X-API-Key` header. The check is a router-level
dependency, so a new route on those routers cannot forget it, and it uses
`hmac.compare_digest` to avoid timing leaks. `GET /health` and the static web UI stay open.

## 9. Forward-only SQL migrations

The SQLite schema lives in numbered files in `app/migrations/`. On startup the metadata store
applies every file whose version is not yet in `schema_migrations`, in order, and records its
version. Committed migration files are never edited; a schema change is a new, higher-numbered
file. This keeps an existing `DATA_DIR` upgradable without an ORM or a migration tool.

## 10. One locked SQLite connection and per-directory store singletons

askdocs is a single local process, so the metadata store shares one connection across requests
(`check_same_thread=False`) behind a lock, rather than opening one per request. The metadata and
vector stores are cached in a dict keyed by `DATA_DIR` (and the embedding model for the vector
store) instead of `functools.lru_cache`, so tests that override `get_settings` with a temporary
directory get their own stores.

## 11. JSON logs with a request id

Every log line is one JSON object. A middleware assigns or reuses `X-Request-ID`, echoes it in the
response, and logs one `request_handled` line with route, status, and duration. The id lives in a
context variable that the formatter adds to every line logged during the request, including from
worker threads, so an upload's `document_indexed` line or an unhandled exception's traceback can be
joined to its response. The middleware is plain ASGI rather than `BaseHTTPMiddleware`, which let an
unhandled exception escape past it, so `500` responses had no `X-Request-ID` and no
`request_handled` line. A client-sent id is kept only if it is 1 to 128 characters of
`[A-Za-z0-9._-]`; anything else is replaced with a fresh one, so callers cannot write arbitrary
text into the logs or have an oversized header echoed back. Uvicorn's own
loggers go through the same JSON handler, and its access log is disabled because it duplicates
`request_handled`. Document text and secrets are never passed as log fields. The upload log uses
`document_filename` because `filename` is a reserved `LogRecord` attribute and raises on every
upload.

## 12. Bounded, observable model calls

The SDK already retries connection errors, 408, 409, 429, and 5xx with exponential backoff and
honours `Retry-After`, but its default timeout is ten minutes per attempt, which let one stuck
call hold a worker thread for half an hour across retries. The timeout, retry count, and
`max_tokens` are settings (`CLAUDE_TIMEOUT_SECONDS`, `CLAUDE_MAX_RETRIES`, `CLAUDE_MAX_TOKENS`).
The client is built once per configuration and reused, so its connection pool survives between
questions instead of paying a new TLS handshake each time. Each call logs `model_call` with token
counts, stop reason, and latency for cost tracking; a reply that hit `max_tokens` also logs
`model_output_truncated`, since it has probably lost its `SOURCES:` line and will fall back to
citing every passage. Prompts and answers are never logged.

## 13. Hybrid retrieval: vector and keyword search fused by rank

A small local embedding model is good at paraphrase and poor at exact tokens. A question about
`ERR_4417`, a part number, or a person's surname often ranks the one chunk that contains it below
chunks that are merely about the same topic. So `/ask` runs two searches: Chroma's vector search
and BM25 over a SQLite FTS5 index of the same chunks (porter stemming, any non-stopword of the
question). Each proposes up to 20 candidates, and reciprocal rank fusion (`1 / (60 + rank)`,
summed over both lists) picks the top k. Ranks are fused rather than scores because cosine
similarity and BM25 are not on one scale, and RRF needs no weights to tune.

FTS5 ships inside SQLite, so this adds no dependency and no service. The keyword rows live in the
metadata database and are written in the same transaction as the document row, so a document is
in both indexes or in neither, and a delete removes both together. Documents indexed before the
keyword index existed are filled in from the chunk text already in Chroma the first time the stores
are opened, so nothing has to be uploaded again. A citation's `score` is now the fused value
scaled to `[0, 1]`, where 1 means ranked first by both searches; it orders citations within one
answer and is not comparable across questions.

## 14. Deliberately out of scope

One non-streaming `messages.create` call per question (1024 max tokens by default), and no
conversation history. No re-ranking model, query rewriting, OCR for scanned PDFs, or formats
beyond txt, md, and PDF. Each of these adds a dependency or a moving part, and none is needed to
answer questions over a personal document set with verifiable citations.
