"""The migration runner: each migration applies whole or not at all, once, across processes."""

import sqlite3
import threading

import pytest

from app.services import metadata
from app.services.metadata import MetadataStore


@pytest.fixture
def migrations_dir(tmp_path, monkeypatch):
    directory = tmp_path / "migrations"
    directory.mkdir()
    (directory / "001_init.sql").write_text("CREATE TABLE items (id TEXT PRIMARY KEY);\n")
    monkeypatch.setattr(metadata, "_MIGRATIONS_DIR", directory)
    return directory


def _columns(data_dir):
    conn = sqlite3.connect(str(data_dir / "askdocs.db"))
    try:
        return {row[1] for row in conn.execute("PRAGMA table_info(items)")}
    finally:
        conn.close()


def test_a_failing_migration_leaves_nothing_behind_and_can_be_rerun(tmp_path, migrations_dir):
    data_dir = tmp_path / "data"
    broken = migrations_dir / "002_add_column.sql"
    # The first statement works and the second fails: without a transaction around the whole
    # migration the column stays, the version is not recorded, and every later start fails on
    # "duplicate column name" when the fixed migration runs again.
    broken.write_text(
        "-- a comment; with a semicolon\n"
        "ALTER TABLE items ADD COLUMN name TEXT;\n"
        "CREATE INDEX items_name ON missing_table (name);\n"
    )

    with pytest.raises(sqlite3.OperationalError):
        MetadataStore(str(data_dir))
    assert "name" not in _columns(data_dir)

    broken.write_text(
        "ALTER TABLE items ADD COLUMN name TEXT;\nCREATE INDEX items_name ON items (name);\n"
    )
    MetadataStore(str(data_dir))
    assert _columns(data_dir) == {"id", "name"}


def test_stores_opening_a_fresh_database_together_apply_each_migration_once(
    tmp_path, migrations_dir
):
    # Separate stores share no lock: two server processes started on one data dir.
    (migrations_dir / "002_add_column.sql").write_text("ALTER TABLE items ADD COLUMN name TEXT;\n")
    data_dir = str(tmp_path / "data")
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []

    def open_store() -> None:
        barrier.wait()
        try:
            MetadataStore(data_dir)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=open_store) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    conn = sqlite3.connect(str(tmp_path / "data" / "askdocs.db"))
    versions = [row[0] for row in conn.execute("SELECT version FROM schema_migrations")]
    conn.close()
    assert sorted(versions) == [1, 2]


def test_migrations_split_on_statement_ends_only():
    script = (
        "-- notes; with a semicolon\n"
        "CREATE TABLE a (x TEXT DEFAULT ';');\n"
        "CREATE TRIGGER t AFTER INSERT ON a BEGIN UPDATE a SET x = 'y'; END;\n"
        "/* trailing; comment */\n"
    )

    statements = metadata._statements(script)

    assert len(statements) == 2
    assert statements[0].rstrip().endswith("DEFAULT ';');")
    assert "UPDATE a SET x = 'y'; END;" in statements[1]
