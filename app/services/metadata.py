"""SQLite metadata store for documents, with a forward-only migration runner.

SQLite is the source of truth for document listing and status. A single connection is shared
across requests, guarded by a lock, since this is a single-process local service (see
docs/decisions.md).
"""

import re
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path

from app.services.chunking import Chunk

_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

# Question words that match nearly every chunk. Left in, a question whose real terms appear
# nowhere would still pull chunks into the fused ranking on "the" and "what" alone.
_STOPWORDS = frozenset(
    "a an and are as at be by can could did do does for from had has have how i in is it its "
    "me my of on or our should that the their them there these they this to was we were what "
    "when where which who why will with would you your".split()
)


class DuplicateContentError(Exception):
    """Another document with the same content hash already exists."""

    def __init__(self, existing: sqlite3.Row):
        super().__init__(f"Content already indexed as document {existing['id']}.")
        self.existing = existing


class MetadataStore:
    def __init__(self, data_dir: str):
        self._lock = threading.Lock()
        db_path = Path(data_dir)
        db_path.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path / "askdocs.db"), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._run_migrations()

    def _run_migrations(self) -> None:
        """Apply pending migrations in one write transaction.

        executescript() commits before it runs, so a migration run through it applied statement by
        statement: one that failed halfway, or a process killed before its version was recorded,
        left the schema changed but the migration unrecorded, and every later start failed running
        it again. Statements are run one at a time inside BEGIN IMMEDIATE instead, and the applied
        versions are read after taking the write lock, so a second process opening the same fresh
        database waits and then finds nothing left to do.
        """
        with self._lock:
            previous = self._conn.isolation_level
            self._conn.isolation_level = None  # transactions are managed explicitly below
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    self._apply_pending_migrations()
                except BaseException:
                    self._conn.execute("ROLLBACK")
                    raise
                self._conn.execute("COMMIT")
            finally:
                self._conn.isolation_level = previous

    def _apply_pending_migrations(self) -> None:
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        applied = {row[0] for row in self._conn.execute("SELECT version FROM schema_migrations")}
        for path in sorted(_MIGRATIONS_DIR.glob("*.sql")):
            version = int(path.name.split("_", 1)[0])
            if version in applied:
                continue
            for statement in _statements(path.read_text(encoding="utf-8")):
                self._conn.execute(statement)
            self._conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
                (version,),
            )

    def insert_document(
        self,
        *,
        document_id: str,
        filename: str,
        content_type: str,
        size_bytes: int,
        num_chunks: int,
        status: str,
        error: str | None,
        created_at: str,
        content_hash: str | None = None,
        chunks: Sequence[Chunk] = (),
    ) -> None:
        """Insert a document row and its chunks' keyword index in one transaction.

        Raises DuplicateContentError, inserting nothing, when content_hash is already taken. The
        unique index makes this hold even for two uploads of the same bytes racing each other.
        """
        with self._lock:
            try:
                with self._conn:
                    self._conn.execute(
                        "INSERT INTO documents (id, filename, content_type, size_bytes, "
                        "num_chunks, status, error, created_at, content_hash) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            document_id,
                            filename,
                            content_type,
                            size_bytes,
                            num_chunks,
                            status,
                            error,
                            created_at,
                            content_hash,
                        ),
                    )
                    self._index_chunks(document_id, filename, chunks)
            except sqlite3.IntegrityError:
                existing = self._find_by_content_hash(content_hash) if content_hash else None
                if existing is None:
                    raise
                raise DuplicateContentError(existing) from None

    def list_documents(self) -> list[sqlite3.Row]:
        with self._lock:
            cursor = self._conn.execute("SELECT * FROM documents ORDER BY created_at DESC, id DESC")
            return cursor.fetchall()

    def get_document(self, document_id: str) -> sqlite3.Row | None:
        with self._lock:
            cursor = self._conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,))
            return cursor.fetchone()

    def find_by_content_hash(self, content_hash: str) -> sqlite3.Row | None:
        with self._lock:
            return self._find_by_content_hash(content_hash)

    def _find_by_content_hash(self, content_hash: str) -> sqlite3.Row | None:
        cursor = self._conn.execute(
            "SELECT * FROM documents WHERE content_hash = ?", (content_hash,)
        )
        return cursor.fetchone()

    def delete_document(self, document_id: str) -> bool:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM chunk_search WHERE document_id = ?", (document_id,))
            cursor = self._conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
            return cursor.rowcount > 0

    def index_chunks(self, document_id: str, filename: str, chunks: Sequence[Chunk]) -> None:
        with self._lock, self._conn:
            self._index_chunks(document_id, filename, chunks)

    def _index_chunks(self, document_id: str, filename: str, chunks: Sequence[Chunk]) -> None:
        self._conn.executemany(
            "INSERT INTO chunk_search (text, document_id, filename, chunk_index) "
            "VALUES (?, ?, ?, ?)",
            [(c.text, document_id, filename, c.index) for c in chunks],
        )

    def unsearchable_documents(self) -> list[sqlite3.Row]:
        """Indexed documents with no keyword index rows, written before it existed."""
        with self._lock:
            cursor = self._conn.execute(
                "SELECT id, filename FROM documents WHERE status = 'indexed' AND id NOT IN "
                "(SELECT document_id FROM chunk_search)"
            )
            return cursor.fetchall()

    def search_chunks(self, question: str, limit: int) -> list[dict]:
        """Rank chunks by BM25 over any non-stopword of the question, best first.

        Each word is quoted, so FTS5 query syntax typed into a question (AND, NEAR, *, column
        filters) is matched as plain text instead of failing to parse.
        """
        words = dict.fromkeys(
            w for w in re.findall(r"\w+", question.lower()) if w not in _STOPWORDS
        )
        if not words:
            return []
        match = " OR ".join(f'"{word}"' for word in words)
        with self._lock:
            cursor = self._conn.execute(
                "SELECT document_id, filename, chunk_index, text FROM chunk_search "
                "WHERE chunk_search MATCH ? ORDER BY bm25(chunk_search) LIMIT ?",
                (match, limit),
            )
            return [dict(row) for row in cursor.fetchall()]

    def indexed_ids(self, document_ids: set[str]) -> set[str]:
        """Return the subset of document_ids that have an indexed row."""
        if not document_ids:
            return set()
        ids = sorted(document_ids)
        placeholders = ", ".join("?" for _ in ids)
        with self._lock:
            cursor = self._conn.execute(
                f"SELECT id FROM documents WHERE status = 'indexed' AND id IN ({placeholders})",
                ids,
            )
            return {row[0] for row in cursor.fetchall()}

    def count_documents(self) -> int:
        with self._lock:
            cursor = self._conn.execute("SELECT COUNT(*) FROM documents WHERE status = 'indexed'")
            return cursor.fetchone()[0]


def _statements(script: str) -> list[str]:
    """Split a migration into complete SQL statements, keeping semicolons inside strings, comments
    and trigger bodies where they belong."""
    statements: list[str] = []
    pending = ""
    for piece in script.split(";"):
        pending += piece + ";"
        if sqlite3.complete_statement(pending):
            if _has_sql(pending):
                statements.append(pending)
            pending = ""
    if _has_sql(pending.removesuffix(";")):
        statements.append(pending.removesuffix(";"))
    return statements


_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


def _has_sql(text: str) -> bool:
    """True when text holds anything besides whitespace, comments and semicolons."""
    for line in _BLOCK_COMMENT.sub(" ", text).splitlines():
        code = line.split("--", 1)[0].strip().strip(";").strip()
        if code:
            return True
    return False
