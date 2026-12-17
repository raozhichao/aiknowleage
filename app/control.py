import hashlib
from datetime import date, timedelta, timezone

from app.auditlog import format_utc, write_audit


def record(conn, actor, version_id, item_id, folder, reason, effective, data, now):
    from app.services import AppError

    parts = [part.strip() for part in folder.split("/") if part.strip()]
    if len(folder) > 240 or len(parts) > 10 or any(p in (".", "..") for p in parts):
        raise AppError(400, "目录路径无效")
    if effective:
        try:
            effective = date.fromisoformat(effective).isoformat()
        except ValueError:
            raise AppError(400, "生效日期无效")
    digest = hashlib.sha256(data).hexdigest() if data else None
    conn.execute(
        "INSERT INTO controls(version_id,digest,folder,reason,effective) VALUES (?,?,?,?,?)",
        (version_id, digest, "/".join(parts), reason.strip()[:500], effective),
    )
    write_audit(conn, actor_id=actor.id, now=now, action="submit", object_type="version",
                object_id=str(version_id), item_id=item_id, result="success", detail={"reason": reason[:500]})


def policy(conn, space_id):
    row = conn.execute("SELECT mode FROM policies WHERE space_id=?", (space_id,)).fetchone()
    return row["mode"] if row else "peer"


def review(conn, actor, row, mode, now):
    from app.services import AppError, _version_context

    version_id = row["id"]
    current = _version_context(conn, version_id)
    if current["status"] != "pending" or mode != policy(conn, row["space_id"]):
        raise AppError(409, "审批状态已改变，请刷新")
    newer = conn.execute(
        """SELECT 1 FROM versions WHERE item_id=? AND version_number>?
           AND status IN ('published','historical','unpublished')""",
        (row["item_id"], row["version_number"]),
    ).fetchone()
    if newer:
        raise AppError(409, "已有更高版本发布过，请驳回旧稿并重新修订")
    control = conn.execute("SELECT effective FROM controls WHERE version_id=?", (version_id,)).fetchone()
    if control and control["effective"] > now.astimezone(timezone(timedelta(hours=8))).date().isoformat():
        raise AppError(409, "尚未到生效日期")
    if mode == "dual":
        prior = conn.execute("SELECT reviewer_id FROM approvals WHERE version_id=?", (version_id,)).fetchone()
        if prior is None:
            conn.execute("INSERT INTO approvals VALUES (?,?,?)", (version_id, actor.id, format_utc(now)))
            write_audit(conn, actor_id=actor.id, now=now, action="first_review", object_type="version",
                        object_id=str(version_id), item_id=row["item_id"], result="success")
            return False
        if prior["reviewer_id"] == actor.id:
            raise AppError(409, "需要另一位审核人复核")
    return True


def details(conn, user, row, maintain):
    control = conn.execute("SELECT * FROM controls WHERE version_id=?", (row["id"],)).fetchone()
    first = conn.execute(
        """SELECT display_name,approved_at FROM approvals JOIN users ON reviewer_id=users.id
           WHERE version_id=?""", (row["id"],)).fetchone()
    duplicate = False
    if control and control["digest"] and maintain:
        duplicate = bool(conn.execute(
            """SELECT 1 FROM controls c JOIN versions v ON v.id=c.version_id JOIN items i ON i.id=v.item_id
               WHERE c.digest=? AND i.space_id=? AND i.id<>? LIMIT 1""",
            (control["digest"], row["space_id"], row["item_id"])).fetchone())
    return {"control": control, "duplicate": duplicate, "first": first, "mode": policy(conn, row["space_id"])}
