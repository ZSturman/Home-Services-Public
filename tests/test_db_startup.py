import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from home_services.db import SCHEMA_VERSION, Database


@pytest.mark.parametrize("legacy", [False, True])
def test_gateway_and_workers_can_initialize_schema_concurrently(tmp_path, legacy):
    path = tmp_path / "home-services.sqlite3"
    if legacy:
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO meta VALUES ('schema_version', '2');
                CREATE TABLE backup_sources (
                  id TEXT PRIMARY KEY, host TEXT NOT NULL, path TEXT NOT NULL, tag TEXT NOT NULL,
                  scheduler TEXT NOT NULL, registered_at REAL NOT NULL, registered_by TEXT,
                  UNIQUE (host, path)
                );
                INSERT INTO backup_sources VALUES ('source', 'host', '/old', 'test', 'manual', 0, NULL);
                """)
    ready = Barrier(4)

    def open_store():
        ready.wait(timeout=10)
        with closing(Database(path)) as db:
            assert db.get_meta("schema_version") == str(SCHEMA_VERSION)
            columns = [column["name"] for column in db.all("PRAGMA table_info(backup_sources)")]
            assert columns.count("repository") == 1
            if legacy:
                assert db.one("SELECT repository FROM backup_sources WHERE id='source'")["repository"] == "primary"

    with ThreadPoolExecutor(max_workers=4) as pool:
        openings = [pool.submit(open_store) for _ in range(4)]
        for opening in openings:
            opening.result(timeout=15)
