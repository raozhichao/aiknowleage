from __future__ import annotations

import json
from datetime import datetime, timedelta

# Keys that may be stored on an audit row. File bytes, storage paths, and download
# tokens are intentionally absent.
DETAIL_KEYS = {
    "item_id",
    "version_id",
    "space_id",
    "user_id",
    "old_status",
    "new_status",
    "old_grants",
    "new_grants",
    "filename",
    "reason",
    "replaced_version_id",
}


def format_utc(dt: datetime) -> str:
    from datetime import timezone

    if dt.tzinfo is None:
        raise ValueError("audit timestamps must be timezone-aware")
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def cutoff(now: datetime, retention_days: int) -> str:
    return format_utc(now - timedelta(days=retention_days))


def dumps_detail(detail: dict | None) -> str:
    clean: dict = {}
    for key, value in (detail or {}).items():
        if key not in DETAIL_KEYS:
            continue
        clean[key] = value
    return json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_audit(
    conn,
    *,
    actor_id: int | None,
    now: datetime,
    action: str,
    object_type: str,
    object_id: str,
    result: str,
    item_id: int | None = None,
    detail: dict | None = None,
) -> None:
    if result not in {"success", "denied"}:
        raise ValueError("audit result must be success or denied")
    conn.execute(
        """
        INSERT INTO audit_logs (actor_id, created_at, action, object_type, object_id, item_id, result, detail)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (actor_id, format_utc(now), action, object_type, str(object_id), item_id, result, dumps_detail(detail)),
    )


def purge_audit(conn, *, now: datetime, retention_days: int) -> int:
    from app.db import transaction

    boundary = cutoff(now, retention_days)
    with transaction(conn):
        cursor = conn.execute("DELETE FROM audit_logs WHERE created_at < ?", (boundary,))
        return int(cursor.rowcount)


def query_audit(conn, *, now: datetime, retention_days: int, item_id: int | None = None, action: str | None = None):
    boundary = cutoff(now, retention_days)
    sql = """
        SELECT a.*, u.display_name AS actor_name, u.username AS actor_username
        FROM audit_logs a
        LEFT JOIN users u ON u.id = a.actor_id
        WHERE a.created_at >= ?
    """
    args: list = [boundary]
    if item_id is not None:
        sql += " AND a.item_id = ?"
        args.append(item_id)
    if action:
        sql += " AND a.action = ?"
        args.append(action)
    sql += " ORDER BY a.created_at DESC, a.id DESC"
    return conn.execute(sql, args).fetchall()
