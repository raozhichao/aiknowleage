from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0, 1)),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    credential_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS spaces (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('department', 'project', 'training')),
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS grants (
    space_id INTEGER NOT NULL REFERENCES spaces(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    can_view INTEGER NOT NULL DEFAULT 0 CHECK (can_view IN (0, 1)),
    can_download INTEGER NOT NULL DEFAULT 0 CHECK (can_download IN (0, 1)),
    can_submit INTEGER NOT NULL DEFAULT 0 CHECK (can_submit IN (0, 1)),
    can_maintain INTEGER NOT NULL DEFAULT 0 CHECK (can_maintain IN (0, 1)),
    PRIMARY KEY (space_id, user_id)
);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    space_id INTEGER NOT NULL REFERENCES spaces(id),
    item_type TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    current_version_id INTEGER
);

CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id),
    version_number INTEGER NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('pending', 'published', 'rejected', 'historical', 'unpublished')),
    submitter_id INTEGER NOT NULL REFERENCES users(id),
    submitted_at TEXT NOT NULL,
    reviewer_id INTEGER REFERENCES users(id),
    reviewed_at TEXT,
    reject_reason TEXT,
    filename TEXT,
    storage_path TEXT,
    byte_size INTEGER,
    github_url TEXT,
    UNIQUE (item_id, version_number)
);

CREATE TABLE IF NOT EXISTS version_tags (
    version_id INTEGER NOT NULL REFERENCES versions(id),
    tag TEXT NOT NULL,
    PRIMARY KEY (version_id, tag)
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY,
    actor_id INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    action TEXT NOT NULL,
    object_type TEXT NOT NULL,
    object_id TEXT NOT NULL,
    item_id INTEGER,
    result TEXT NOT NULL CHECK (result IN ('success', 'denied')),
    detail TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_grants_user ON grants(user_id);
CREATE INDEX IF NOT EXISTS idx_items_space ON items(space_id);
CREATE INDEX IF NOT EXISTS idx_items_current ON items(current_version_id);
CREATE INDEX IF NOT EXISTS idx_versions_item ON versions(item_id, version_number);
CREATE INDEX IF NOT EXISTS idx_versions_status ON versions(status);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_item ON audit_logs(item_id);
CREATE INDEX IF NOT EXISTS idx_tags_tag ON version_tags(tag);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db(path: Path) -> None:
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


@contextmanager
def locked_connection(path: Path, lock: threading.Lock) -> Iterator[sqlite3.Connection]:
    with lock:
        conn = connect(path)
        try:
            yield conn
        finally:
            conn.close()
