"""Initialize a private loopback PostgreSQL cluster and migrate an offline SQLite library."""
import json
import os
from pathlib import Path
import secrets
import subprocess

import psycopg
from psycopg import sql

from app.ops import backup, restore, snapshot, check_files
from app.settings import Settings


def ensure_server(data):
    tools = data / "postgres" / "bin"
    cluster = data / "cluster"
    command = [str(tools / "pg_ctl.exe"), "-D", str(cluster)]
    status = subprocess.run([*command, "status"], stdout=subprocess.DEVNULL)
    if status.returncode == 3:
        subprocess.run([*command, "-l", str(data / "postgres.log"), "-w", "start"], check=True)
    else:
        status.check_returncode()


def install():
    data = Path("data").resolve()
    cluster = data / "cluster"
    files = data / "originals"
    config = data / "deployment.json"
    root = Path(os.environ["KB_BACKUPS"])
    if config.exists() or files.exists() or cluster.exists() or not (data / "kb.sqlite").is_file():
        raise RuntimeError("Expected offline SQLite data and unused local deployment paths")
    settings = Settings.from_env()
    if settings.db_path != data / "kb.sqlite":
        raise RuntimeError("Unexpected source database")
    source = backup(settings, root)
    print("Snapshot", source)
    admin = secrets.token_hex(32)
    password = secrets.token_hex(32)
    secret_file = data / "cluster-owner.txt"
    with secret_file.open("x", encoding="ascii") as stream:
        stream.write(admin)
    subprocess.run([str(data / "postgres/bin/initdb.exe"), "-D", str(cluster), "-U", "kb_owner",
                    "--auth=scram-sha-256", "--pwfile=" + str(secret_file),
                    "--encoding=UTF8", "--locale=C"], check=True)
    with (cluster / "postgresql.conf").open("a", encoding="ascii") as stream:
        stream.write("\nlisten_addresses = '127.0.0.1'\nport = 55432\n")
    ensure_server(data)
    with psycopg.connect(host="127.0.0.1", port=55432, user="kb_owner", password=admin,
                         dbname="postgres", autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE ROLE kb_app LOGIN PASSWORD {}").format(sql.Literal(password)))
        conn.execute("CREATE DATABASE materials OWNER kb_app")
    url = f"postgresql://kb_app:{password}@127.0.0.1:55432/materials"
    restore(source, url, files)
    from dataclasses import replace
    target = replace(settings, db_path=url, files_dir=files)
    records = snapshot(target)
    check_files(records, files)
    previous = json.loads((source / "records.json").read_text(encoding="utf-8"))
    for table, rows in records.items():
        if sorted(map(str, rows)) != sorted(map(str, previous[table])):
            raise RuntimeError(f"Mismatch in {table}")
    temp = config.with_suffix(".tmp")
    temp.write_text(json.dumps({"database": url, "files": str(files), "backups": str(root),
                                "local_cluster": True}), encoding="utf-8")
    temp.rename(config)
    print("Verified all tables and originals. PostgreSQL selected.")


if __name__ == "__main__":
    install()
