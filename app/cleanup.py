from __future__ import annotations

import threading
from datetime import datetime, timezone

from app.auditlog import purge_audit
from app.db import init_db, locked_connection
from app.settings import Settings


def main() -> None:
    settings = Settings.from_env()
    init_db(settings.db_path)
    now = datetime.now(timezone.utc)
    with locked_connection(settings.db_path, threading.Lock()) as conn:
        deleted = purge_audit(conn, now=now, retention_days=settings.audit_retention_days)
    print(f"deleted {deleted} audit rows older than {settings.audit_retention_days} days")


if __name__ == "__main__":
    main()
