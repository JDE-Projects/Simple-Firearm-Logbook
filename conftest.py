"""Shared pytest helpers. This file's presence at the repo root also makes
pytest add the repo root to sys.path, so tests can import the app module
without relying on the working directory pytest was launched from."""
import sqlite3

import pytest


@pytest.fixture
def v132_layout():
    """Build a v1.3.2 logbook with a firearm and a photo on disk."""
    def build(folder, filename="simple_firearm_logbook.db"):
        path = folder / filename
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE firearms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                log_number TEXT NOT NULL UNIQUE, make TEXT NOT NULL, model TEXT NOT NULL,
                serial_number TEXT NOT NULL DEFAULT '', firearm_type TEXT NOT NULL DEFAULT '',
                caliber TEXT NOT NULL DEFAULT '', acquisition_date TEXT NOT NULL DEFAULT '',
                acquired_from TEXT NOT NULL DEFAULT '', purchase_price TEXT NOT NULL DEFAULT '',
                estimated_value TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
                disposition_status TEXT NOT NULL DEFAULT 'Owned', disposition_date TEXT NOT NULL DEFAULT '',
                disposition_to TEXT NOT NULL DEFAULT '', disposition_address TEXT NOT NULL DEFAULT '',
                disposition_amount TEXT NOT NULL DEFAULT '', disposition_notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE photos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                firearm_id INTEGER NOT NULL REFERENCES firearms(id), filename TEXT NOT NULL,
                seq INTEGER NOT NULL, is_primary INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE counters (id INTEGER PRIMARY KEY CHECK (id = 1), next_log_number INTEGER NOT NULL);
        """)
        conn.execute(
            "INSERT INTO firearms (log_number, make, model, created_at, updated_at) VALUES ('00001', 'Old', 'Layout', 'then', 'then')"
        )
        conn.execute("INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (1, 'photos/old.jpg', 1, 1)")
        conn.execute("INSERT INTO counters (id, next_log_number) VALUES (1, 2)")
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()
        (folder / "photos").mkdir(exist_ok=True)
        photo = folder / "photos" / "old.jpg"
        photo.write_bytes(b"v132-photo-bytes")
        return path, photo
    return build
