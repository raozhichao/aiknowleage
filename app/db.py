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


SCHEMA += """
CREATE TABLE IF NOT EXISTS roles (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
    can_view INTEGER NOT NULL, can_download INTEGER NOT NULL,
    can_submit INTEGER NOT NULL, can_maintain INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS teams (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, department TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS team_users (
    team_id INTEGER REFERENCES teams(id), user_id INTEGER REFERENCES users(id),
    PRIMARY KEY(team_id,user_id)
);
CREATE TABLE IF NOT EXISTS team_roles (
    team_id INTEGER REFERENCES teams(id), space_id INTEGER REFERENCES spaces(id),
    role_id INTEGER REFERENCES roles(id), PRIMARY KEY(team_id,space_id)
);
CREATE TABLE IF NOT EXISTS login_failures (
    identity_key TEXT NOT NULL, failed_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user_id INTEGER REFERENCES users(id), touched INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS failure_time ON login_failures(failed_at);
CREATE TABLE IF NOT EXISTS approvals (
    version_id INTEGER REFERENCES versions(id), reviewer_id INTEGER REFERENCES users(id),
    approved_at TEXT NOT NULL, PRIMARY KEY(version_id,reviewer_id)
);
CREATE TABLE IF NOT EXISTS policies (
    space_id INTEGER PRIMARY KEY REFERENCES spaces(id), mode TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS controls (
    version_id INTEGER PRIMARY KEY REFERENCES versions(id), digest TEXT,
    folder TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
    effective TEXT NOT NULL DEFAULT '', archived_at TEXT
);
CREATE INDEX IF NOT EXISTS digest_index ON controls(digest);
CREATE VIEW IF NOT EXISTS effective_grants AS
SELECT space_id,user_id,MAX(can_view) AS can_view,MAX(can_download) AS can_download,
       MAX(can_submit) AS can_submit,MAX(can_maintain) AS can_maintain
FROM (
    SELECT * FROM grants
    UNION ALL
    SELECT t.space_id,m.user_id,r.can_view,r.can_download,r.can_submit,r.can_maintain
    FROM team_roles t JOIN team_users m ON t.team_id=m.team_id JOIN roles r ON r.id=t.role_id
) rights_union GROUP BY space_id,user_id;
"""


def connect(path: Path) -> sqlite3.Connection:
    if isinstance(path, str) and path.startswith(("postgres://", "postgresql://")):
        from app.postgres import Database
        return Database(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db(path: Path) -> None:
    conn = connect(path)
    try:
        if isinstance(conn, sqlite3.Connection):
            conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    if conn.in_transaction:
        yield
        return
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
