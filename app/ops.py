"""Portable database and immutable originals. Restore only to an empty target."""
import argparse
import json
import os
import shutil
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.db import connect, init_db, transaction
from app.files import baseline, digest
from app.settings import Settings

TABLES = ("users", "spaces", "grants", "items", "versions", "version_tags", "audit_logs",
          "roles", "teams", "team_users", "team_roles", "policies", "approvals", "controls")
SEQUENCES = ("users", "spaces", "items", "versions", "audit_logs", "roles", "teams")


def check_files(records, folder, destination=None):
    hashes = {c["version_id"]: c["digest"] for c in records["controls"]}
    for version in records["versions"]:
        name = version["storage_path"]
        if not name:
            continue
        source = (folder / name).resolve()
        if source.parent != folder.resolve() or source.name != name:
            raise ValueError("Invalid original path")
        if destination:
            source = Path(shutil.copyfile(source, destination / name))
        if source.stat().st_size != version["byte_size"] or digest(source) != hashes[version["id"]]:
            raise ValueError(f"Original mismatch for version {version['id']}")


def snapshot(settings):
    init_db(settings.db_path)
    with closing(connect(settings.db_path)) as conn, transaction(conn):
        baseline(conn, settings.files_dir)
        if isinstance(settings.db_path, str):
            conn.execute("LOCK TABLE " + ",".join(TABLES) + " IN SHARE MODE")
        return {table: [dict(row) for row in conn.execute(f"SELECT * FROM {table}").fetchall()]
                for table in TABLES}


def backup(settings, root):
    root.mkdir(parents=True, exist_ok=True)
    records = snapshot(settings)
    target = root / datetime.now(timezone.utc).strftime("kb-%Y%m%dT%H%M%S-%f")
    with tempfile.TemporaryDirectory(dir=root) as temp:
        stage = Path(temp) / "snapshot"
        files = stage / "files"
        files.mkdir(parents=True)
        check_files(records, settings.files_dir, files)
        manifest = stage / "records.json"
        manifest.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        (stage / "sha256").write_text(digest(manifest), encoding="ascii")
        stage.rename(target)
    return target


def restore(source, database, files):
    manifest = source / "records.json"
    if digest(manifest) != (source / "sha256").read_text(encoding="ascii"):
        raise ValueError("Manifest mismatch")
    records = json.loads(manifest.read_text(encoding="utf-8"))
    if set(records) != set(TABLES) or files.exists():
        raise ValueError("Expected complete snapshot and a new file directory")
    if isinstance(database, Path) and database.exists():
        raise ValueError("Choose a new database")
    files.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=files.parent) as temp:
        stage = Path(temp) / "files"
        stage.mkdir()
        check_files(records, source / "files", stage)
        init_db(database)
        with closing(connect(database)) as conn, transaction(conn):
            if isinstance(database, str):
                conn.execute("LOCK TABLE " + ",".join(TABLES) + " IN ACCESS EXCLUSIVE MODE")
            for table in TABLES:
                if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    raise ValueError("Target must be empty")
                rows = records[table]
                if not rows:
                    continue
                columns = list(rows[0])
                if any(not key.isidentifier() or not key.isascii() for key in columns):
                    raise ValueError("Invalid column")
                fields = ",".join(columns)
                params = ",".join("?" for key in columns)
                conn.executemany(f"INSERT INTO {table} ({fields}) VALUES ({params})",
                                 [tuple(row[key] for key in columns) for row in rows])
                if table in SEQUENCES and isinstance(database, str):
                    conn.execute(f"SELECT setval(pg_get_serial_sequence('{table}','id'),MAX(id)) FROM {table}")
            stage.rename(files)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["backup", "restore", "migrate", "verify"])
    parser.add_argument("path", type=Path, nargs="?")
    args = parser.parse_args()
    if args.operation == "restore":
        root = args.path
        if not root or root.exists():
            parser.error("restore requires a new target directory")
        restore(Path(os.environ["KB_SNAPSHOT"]), root / "kb.sqlite", root / "files")
    elif args.operation == "migrate":
        if not args.path:
            parser.error("migrate requires a new target file directory")
        restore(Path(os.environ["KB_SNAPSHOT"]), os.environ["KB_TARGET_POSTGRES"], args.path)
    else:
        settings = Settings.from_env()
        if args.operation == "verify":
            check_files(snapshot(settings), settings.files_dir)
            print("Verified")
        else:
            print(backup(settings, args.path or Path(os.environ.get("KB_BACKUPS", "data/backups"))))


if __name__ == "__main__":
    main()
