from __future__ import annotations

import re
from app.files import verify_file, scan_upload
from app import control
import uuid
from datetime import datetime
from pathlib import Path

from app.auditlog import format_utc, purge_audit, query_audit, write_audit
from app.db import transaction
from app.labels import ITEM_TYPE_LABEL
from app.permissions import (
    can_approve,
    can_download_version,
    can_maintain,
    can_query_audit,
    can_read_version,
    can_submit,
    can_view_space,
    grant_from_row,
    space_of,
)
from app.preview import render_stored
from app.security import User, hash_password, user_from_row
from app.settings import Settings
from app.validate import (
    DOWNLOAD_ONLY_TYPES,
    PREVIEW_TYPES,
    MEDIA_TYPES,
    UploadRejected,
    check_file,
    validate_github_url,
)

USERNAME_RE = re.compile(r"^[a-z][a-z0-9._-]{2,31}$")


class AppError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def fetch_grant_row(conn, space_id: int, user_id: int):
    return conn.execute(
        "SELECT * FROM grants WHERE space_id = ? AND user_id = ?",
        (space_id, user_id),
    ).fetchone()


def _grant(conn, space_id: int, user_id: int):
    return grant_from_row(conn.execute(
        "SELECT * FROM effective_grants WHERE space_id=? AND user_id=?", (space_id, user_id)
    ).fetchone())


def _user(conn, user_id: int) -> User | None:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return user_from_row(row) if row else None


def _require_user_row(conn, user_id: int):
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        raise AppError(404, "未找到该账号")
    return row


def _space_row(conn, space_id: int):
    row = conn.execute("SELECT * FROM spaces WHERE id = ?", (space_id,)).fetchone()
    if row is None:
        raise AppError(404, "未找到或无权查看")
    return row


def _password_ok(password: str) -> None:
    import os
    if os.getenv("KB_PRODUCTION") == "1" and len(password) < 14:
        raise AppError(400, "生产环境密码至少为 14 个字符")
    if not isinstance(password, str) or len(password) < 8 or len(password) > 200:
        raise AppError(400, "密码长度需为 8 到 200 个字符")


def _username(value: str) -> str:
    name = (value or "").strip().lower()
    if not USERNAME_RE.match(name):
        raise AppError(400, "用户名需以字母开头，3 到 32 位，只能包含字母、数字、点、下划线和连字符。")
    return name


def _display(value: str) -> str:
    name = (value or "").strip()
    if not name or len(name) > 50:
        raise AppError(400, "姓名需为 1 到 50 个字符")
    return name


def _title(value: str) -> str:
    title = (value or "").strip()
    if not title or len(title) > 200:
        raise AppError(400, "标题需为 1 到 200 个字符")
    return title


def _summary(value: str) -> str:
    summary = (value or "").strip()
    if len(summary) > 4000:
        raise AppError(400, "简介过长")
    return summary


def parse_tags(raw: str) -> list[str]:
    parts = re.split(r"[,，\s]+", (raw or "").strip())
    tags: list[str] = []
    seen: set[str] = set()
    for part in parts:
        tag = part.strip()
        if not tag:
            continue
        if len(tag) > 40:
            raise AppError(400, "标签过长")
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        tags.append(tag)
        if len(tags) > 20:
            raise AppError(400, "标签过多")
    return tags


def contains_pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _stored_file(settings: Settings, storage_path: str) -> Path:
    root = settings.files_dir.resolve()
    path = (settings.files_dir / storage_path).resolve()
    if path.parent != root:
        raise AppError(404, "未找到或无权查看")
    return path


def _store_bytes(settings: Settings, data: bytes, extension: str) -> str:
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{extension}"
    target = settings.files_dir / name
    partial = target.with_name(name + ".part")
    try:
        partial.write_bytes(data)
        scan_upload(partial)
        partial.replace(target)
    except UploadRejected as exc:
        raise AppError(400, exc.message) from exc
    finally:
        partial.unlink(missing_ok=True)
    return name


def _delete_stored(settings: Settings, storage_path: str | None) -> None:
    if not storage_path:
        return
    try:
        path = _stored_file(settings, storage_path)
    except AppError:
        return
    path.unlink(missing_ok=True)


def _replace_tags(conn, version_id: int, tags: list[str]) -> None:
    conn.execute("DELETE FROM version_tags WHERE version_id = ?", (version_id,))
    if tags:
        conn.executemany(
            "INSERT INTO version_tags (version_id, tag) VALUES (?, ?)",
            [(version_id, tag) for tag in tags],
        )


def _tags(conn, version_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT tag FROM version_tags WHERE version_id = ? ORDER BY tag",
        (version_id,),
    ).fetchall()
    return [row["tag"] for row in rows]


def _version_context(conn, version_id: int):
    return conn.execute(
        """
        SELECT v.*,
               i.space_id, i.item_type, i.current_version_id, i.created_by,
               s.name AS space_name, s.kind AS space_kind
        FROM versions v
        JOIN items i ON i.id = v.item_id
        JOIN spaces s ON s.id = i.space_id
        WHERE v.id = ?
        """,
        (version_id,),
    ).fetchone()


def _is_current(row) -> bool:
    return row["status"] == "published" and row["current_version_id"] == row["id"]


def ensure_training_space(conn, now: datetime) -> int:
    from app.auditlog import format_utc

    existing = conn.execute("SELECT id FROM spaces WHERE kind = 'training' ORDER BY id LIMIT 1").fetchone()
    if existing:
        return int(existing["id"])
    with transaction(conn):
        existing = conn.execute("SELECT id FROM spaces WHERE kind = 'training' ORDER BY id LIMIT 1").fetchone()
        if existing:
            return int(existing["id"])
        cursor = conn.execute(
            """
            INSERT INTO spaces (name, kind, description, created_at)
            VALUES (?, 'training', ?, ?) RETURNING id
            """,
            ("全员培训区", "全体在职员工可查看已发布内容。下载、投稿和审批需要单独授权。", format_utc(now)),
        )
        return int(cursor.fetchone()["id"])


def create_user(conn, settings: Settings, *, actor: User | None, username: str, display_name: str, password: str, is_admin: bool, now: datetime) -> User:
    from app.auditlog import format_utc

    if actor is not None and not actor.is_admin:
        raise AppError(403, "仅账号管理员可以创建账号")
    username = _username(username)
    display_name = _display(display_name)
    _password_ok(password)
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        raise AppError(400, "用户名已存在")
    with transaction(conn):
        cursor = conn.execute(
            """
            INSERT INTO users (username, display_name, password_hash, is_admin, is_active, credential_version, created_at)
            VALUES (?, ?, ?, ?, 1, 1, ?) RETURNING id
            """,
            (username, display_name, hash_password(password, settings.password_iterations), 1 if is_admin else 0, format_utc(now)),
        )
        user_id = int(cursor.fetchone()["id"])
    user = _user(conn, user_id)
    if user is None:
        raise AppError(500, "创建账号失败")
    return user


def reset_password(conn, settings: Settings, actor: User, user_id: int, password: str, now: datetime) -> None:
    if not actor.is_admin:
        raise AppError(403, "仅账号管理员可以重置密码")
    _password_ok(password)
    target = _require_user_row(conn, user_id)
    with transaction(conn):
        conn.execute(
            """
            UPDATE users
            SET password_hash = ?, credential_version = credential_version + 1
            WHERE id = ?
            """,
            (hash_password(password, settings.password_iterations), user_id),
        )
        write_audit(
            conn,
            actor_id=actor.id,
            now=now,
            action="reset_password",
            object_type="user",
            object_id=str(user_id),
            result="success",
            detail={"user_id": int(target["id"])},
        )


def set_account_active(conn, actor: User, user_id: int, active: bool, now: datetime) -> None:
    if not actor.is_admin:
        raise AppError(403, "仅账号管理员可以停用或启用账号")
    target = _require_user_row(conn, user_id)
    if actor.id == int(target["id"]) and not active:
        raise AppError(400, "不能停用自己的账号")
    if target["is_admin"] and not active:
        others = conn.execute(
            "SELECT COUNT(*) AS n FROM users WHERE is_admin = 1 AND is_active = 1 AND id != ?",
            (user_id,),
        ).fetchone()["n"]
        if others < 1:
            raise AppError(400, "不能停用唯一的账号管理员")
    if bool(target["is_active"]) == bool(active):
        raise AppError(400, "账号已经是该状态")
    action = "enable_account" if active else "disable_account"
    with transaction(conn):
        conn.execute(
            """
            UPDATE users
            SET is_active = ?, credential_version = credential_version + 1
            WHERE id = ?
            """,
            (1 if active else 0, user_id),
        )
        write_audit(
            conn,
            actor_id=actor.id,
            now=now,
            action=action,
            object_type="user",
            object_id=str(user_id),
            result="success",
            detail={"user_id": user_id},
        )


def create_space(conn, actor: User, *, name: str, kind: str, description: str, now: datetime) -> int:
    from app.auditlog import format_utc

    if not actor.is_admin:
        raise AppError(403, "仅账号管理员可以创建空间")
    if kind not in {"department", "project"}:
        raise AppError(400, "只能新建部门或项目空间。全员培训区由系统保留。")
    name = (name or "").strip()
    description = (description or "").strip()
    if not name or len(name) > 80:
        raise AppError(400, "空间名称需为 1 到 80 个字符")
    if len(description) > 2000:
        raise AppError(400, "空间说明过长")
    if conn.execute("SELECT 1 FROM spaces WHERE name = ?", (name,)).fetchone():
        raise AppError(400, "已有同名空间")
    with transaction(conn):
        cursor = conn.execute(
            "INSERT INTO spaces (name, kind, description, created_at) VALUES (?, ?, ?, ?) RETURNING id",
            (name, kind, description, format_utc(now)),
        )
        return int(cursor.fetchone()["id"])


def upsert_grant(conn, actor: User, space_id: int, user_id: int, *, can_view: bool, can_download: bool, can_submit: bool, can_maintain: bool, now: datetime) -> None:
    if not actor.is_admin:
        raise AppError(403, "仅账号管理员可以分配空间权限")
    space = _space_row(conn, space_id)
    target = _require_user_row(conn, user_id)
    if not target["is_active"]:
        raise AppError(400, "不能给已停用账号授权")
    if target["is_admin"]:
        raise AppError(400, "管理员默认拥有全部空间权限")
    if space["kind"] != "training" and can_download and not can_view:
        can_view = True
    if not any((can_view, can_download, can_submit, can_maintain)):
        raise AppError(400, "请至少选择一项权限，或使用移除。")
    old_row = fetch_grant_row(conn, space_id, user_id)
    old = grant_from_row(old_row)
    new = {
        "view": can_view,
        "download": can_download,
        "submit": can_submit,
        "maintain": can_maintain,
    }
    with transaction(conn):
        if old_row is None:
            conn.execute(
                """
                INSERT INTO grants (space_id, user_id, can_view, can_download, can_submit, can_maintain)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (space_id, user_id, int(can_view), int(can_download), int(can_submit), int(can_maintain)),
            )
        else:
            conn.execute(
                """
                UPDATE grants
                SET can_view = ?, can_download = ?, can_submit = ?, can_maintain = ?
                WHERE space_id = ? AND user_id = ?
                """,
                (int(can_view), int(can_download), int(can_submit), int(can_maintain), space_id, user_id),
            )
        write_audit(
            conn,
            actor_id=actor.id,
            now=now,
            action="permission_change",
            object_type="membership",
            object_id=f"{space_id}:{user_id}",
            result="success",
            detail={
                "space_id": space_id,
                "user_id": user_id,
                "old_grants": old.as_dict() if old else {"view": False, "download": False, "submit": False, "maintain": False},
                "new_grants": new,
            },
        )


def remove_member(conn, actor: User, space_id: int, user_id: int, now: datetime) -> None:
    if not actor.is_admin:
        raise AppError(403, "仅账号管理员可以移除空间成员")
    _space_row(conn, space_id)
    _require_user_row(conn, user_id)
    old_row = fetch_grant_row(conn, space_id, user_id)
    if old_row is None:
        raise AppError(404, "该用户没有此空间的单独授权")
    old = grant_from_row(old_row)
    with transaction(conn):
        conn.execute("DELETE FROM grants WHERE space_id = ? AND user_id = ?", (space_id, user_id))
        write_audit(
            conn,
            actor_id=actor.id,
            now=now,
            action="revoke_membership",
            object_type="membership",
            object_id=f"{space_id}:{user_id}",
            result="success",
            detail={"space_id": space_id, "user_id": user_id, "old_grants": old.as_dict() if old else {}},
        )


def _payload_from_upload(settings: Settings, item_type: str, *, file_bytes: bytes | None, filename: str | None, github_url: str | None, keep_note: str) -> dict:
    try:
        if item_type == "github":
            if file_bytes:
                raise UploadRejected("GitHub 条目只登记链接和说明，不能上传文件。")
            return {
                "github_url": validate_github_url(github_url or ""),
                "filename": None,
                "storage_path": None,
                "byte_size": None,
            }
        if github_url and github_url.strip():
            raise UploadRejected("文件类资料请上传文件，不要填写仓库链接。")
        if file_bytes is None:
            raise UploadRejected("请上传文件。上传不完整或未选择文件，未创建待审版本。")
        checked = check_file(item_type, filename or "", file_bytes, settings.max_upload_bytes)
    except UploadRejected as exc:
        message = exc.message if not keep_note else f"{exc.message} {keep_note}"
        raise AppError(400, message) from exc
    storage_path = _store_bytes(settings, checked.data, checked.extension)
    return {
        "github_url": None,
        "filename": checked.filename,
        "storage_path": storage_path,
        "byte_size": len(checked.data),
    }


def submit_new_item(
    conn,
    settings: Settings,
    actor: User,
    *,
    space_id: int,
    item_type: str,
    title: str,
    summary: str,
    tags_raw: str,
    file_bytes: bytes | None,
    filename: str | None,
    github_url: str | None,
    now: datetime,
    folder: str = "",
    reason: str = "",
    effective: str = "",
) -> tuple[int, int]:
    from app.auditlog import format_utc

    if item_type not in ITEM_TYPE_LABEL:
        raise AppError(400, "请选择资料类型")
    space = _space_row(conn, space_id)
    grant = _grant(conn, space_id, actor.id)
    if not can_submit(actor, grant):
        raise AppError(403, "没有该空间的投稿权限")
    title = _title(title)
    summary = _summary(summary)
    tags = parse_tags(tags_raw)
    payload = _payload_from_upload(
        settings,
        item_type,
        file_bytes=file_bytes,
        filename=filename,
        github_url=github_url,
        keep_note="",
    )
    stamp = format_utc(now)
    try:
        with transaction(conn):
            item_cursor = conn.execute(
                """
                INSERT INTO items (space_id, item_type, created_by, created_at, current_version_id)
                VALUES (?, ?, ?, ?, NULL) RETURNING id
                """,
                (space["id"], item_type, actor.id, stamp),
            )
            item_id = int(item_cursor.fetchone()["id"])
            version_cursor = conn.execute(
                """
                INSERT INTO versions (
                    item_id, version_number, title, summary, status, submitter_id, submitted_at,
                    filename, storage_path, byte_size, github_url
                ) VALUES (?, 1, ?, ?, 'pending', ?, ?, ?, ?, ?, ?) RETURNING id
                """,
                (
                    item_id,
                    title,
                    summary,
                    actor.id,
                    stamp,
                    payload["filename"],
                    payload["storage_path"],
                    payload["byte_size"],
                    payload["github_url"],
                ),
            )
            version_id = int(version_cursor.fetchone()["id"])
            _replace_tags(conn, version_id, tags)
            control.record(conn, actor, version_id, item_id, folder, reason, effective, file_bytes, now)
    except Exception:
        _delete_stored(settings, payload["storage_path"])
        raise
    return item_id, version_id


def submit_version(
    conn,
    settings: Settings,
    actor: User,
    *,
    item_id: int,
    title: str,
    summary: str,
    tags_raw: str,
    file_bytes: bytes | None,
    filename: str | None,
    github_url: str | None,
    source_version_id: int | None,
    now: datetime,
    folder: str = "",
    reason: str = "",
    effective: str = "",
) -> tuple[int, int]:
    from app.auditlog import format_utc

    item = conn.execute(
        """
        SELECT i.*, s.name AS space_name, s.kind AS space_kind
        FROM items i JOIN spaces s ON s.id = i.space_id
        WHERE i.id = ?
        """,
        (item_id,),
    ).fetchone()
    if item is None:
        raise AppError(404, "未找到或无权查看")
    space = space_of(item)
    grant = _grant(conn, space.id, actor.id)
    if not can_submit(actor, grant):
        raise AppError(403, "没有该空间的投稿权限")
    published = conn.execute(
        "SELECT id FROM versions WHERE item_id = ? AND status = 'published'",
        (item_id,),
    ).fetchone()
    keep_note = "已保留当前已发布版本。" if published else ""
    if item["item_type"] != "github" and file_bytes is None:
        source = None
        if source_version_id is not None:
            source = _version_context(conn, source_version_id)
            if source is None or source["item_id"] != item_id:
                source = None
        if source is None and item["current_version_id"]:
            source = _version_context(conn, int(item["current_version_id"]))
        if source is None or not source["storage_path"] or not can_read_version(
            actor, space, grant, source, is_current_published=_is_current(source)
        ):
            raise AppError(400, f"请上传文件。未创建待审版本。{keep_note}".strip())
        path = _stored_file(settings, source["storage_path"])
        if not path.is_file():
            raise AppError(400, f"请上传文件。未创建待审版本。{keep_note}".strip())
        if not verify_file(conn, source["id"], path):
            raise AppError(409, "原件校验失败")
        file_bytes = path.read_bytes()
        filename = filename or source["filename"]
    title = _title(title)
    summary = _summary(summary)
    tags = parse_tags(tags_raw)
    payload = _payload_from_upload(
        settings,
        item["item_type"],
        file_bytes=file_bytes,
        filename=filename,
        github_url=github_url,
        keep_note=keep_note,
    )
    stamp = format_utc(now)
    try:
        with transaction(conn):
            current_number = conn.execute(
                "SELECT COALESCE(MAX(version_number), 0) AS n FROM versions WHERE item_id = ?",
                (item_id,),
            ).fetchone()["n"]
            version_cursor = conn.execute(
                """
                INSERT INTO versions (
                    item_id, version_number, title, summary, status, submitter_id, submitted_at,
                    filename, storage_path, byte_size, github_url
                ) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?) RETURNING id
                """,
                (
                    item_id,
                    int(current_number) + 1,
                    title,
                    summary,
                    actor.id,
                    stamp,
                    payload["filename"],
                    payload["storage_path"],
                    payload["byte_size"],
                    payload["github_url"],
                ),
            )
            version_id = int(version_cursor.fetchone()["id"])
            _replace_tags(conn, version_id, tags)
            control.record(conn, actor, version_id, item_id, folder, reason, effective, file_bytes, now)
    except Exception:
        _delete_stored(settings, payload["storage_path"])
        raise
    return item_id, version_id


def _deny_review(conn, actor: User, row, now: datetime, action: str) -> None:
    if not can_read_version(actor, space_of(row), _grant(conn, row["space_id"], actor.id), row, is_current_published=_is_current(row)):
        raise AppError(404, "未找到或无权查看")
    grant = _grant(conn, row["space_id"], actor.id)
    with transaction(conn):
        write_audit(
            conn,
            actor_id=actor.id,
            now=now,
            action=action,
            object_type="version",
            object_id=str(row["id"]),
            item_id=row["item_id"],
            result="denied",
            detail={"item_id": row["item_id"], "version_id": row["id"], "space_id": row["space_id"], "old_status": row["status"]},
        )
    if actor.id == row["submitter_id"] and can_maintain(actor, grant):
        raise AppError(403, "不能审批自己提交的版本")
    raise AppError(403, "无权审批该空间的投稿")


def approve_version(conn, actor: User, version_id: int, now: datetime) -> bool:
    from app.auditlog import format_utc

    row = _version_context(conn, version_id)
    if row is None:
        raise AppError(404, "未找到或无权查看")
    grant = _grant(conn, row["space_id"], actor.id)
    mode = control.policy(conn, row["space_id"])
    if not (mode == "admin" and actor.is_admin and actor.is_active) and not can_approve(actor, grant, row["submitter_id"]):
        _deny_review(conn, actor, row, now, "approve")
    if row["status"] != "pending":
        raise AppError(409, "该版本已不在待审核状态")
    stamp = format_utc(now)
    with transaction(conn):
        if not control.review(conn, actor, row, mode, now):
            return False
        replaced = conn.execute(
            "SELECT id FROM versions WHERE item_id = ? AND status = 'published'",
            (row["item_id"],),
        ).fetchone()
        conn.execute(
            "UPDATE versions SET status = 'historical' WHERE item_id = ? AND status = 'published'",
            (row["item_id"],),
        )
        cursor = conn.execute(
            """
            UPDATE versions
            SET status = 'published', reviewer_id = ?, reviewed_at = ?, reject_reason = NULL
            WHERE id = ? AND status = 'pending'
            """,
            (actor.id, stamp, version_id),
        )
        if cursor.rowcount != 1:
            raise AppError(409, "该版本已不在待审核状态")
        conn.execute("UPDATE items SET current_version_id = ? WHERE id = ?", (version_id, row["item_id"]))
        write_audit(
            conn,
            actor_id=actor.id,
            now=now,
            action="approve",
            object_type="version",
            object_id=str(version_id),
            item_id=row["item_id"],
            result="success",
            detail={
                "item_id": row["item_id"],
                "version_id": version_id,
                "space_id": row["space_id"],
                "old_status": "pending",
                "new_status": "published",
                "replaced_version_id": int(replaced["id"]) if replaced else None,
            },
        )

    return True


def reject_version(conn, actor: User, version_id: int, reason: str, now: datetime) -> None:
    from app.auditlog import format_utc

    row = _version_context(conn, version_id)
    if row is None:
        raise AppError(404, "未找到或无权查看")
    grant = _grant(conn, row["space_id"], actor.id)
    reason = (reason or "").strip()
    if not can_approve(actor, grant, row["submitter_id"]):
        _deny_review(conn, actor, row, now, "reject")
    if not reason or len(reason) > 1000:
        raise AppError(400, "请填写驳回原因")
    if row["status"] != "pending":
        raise AppError(409, "该版本已不在待审核状态")
    with transaction(conn):
        cursor = conn.execute(
            """
            UPDATE versions
            SET status = 'rejected', reviewer_id = ?, reviewed_at = ?, reject_reason = ?
            WHERE id = ? AND status = 'pending'
            """,
            (actor.id, format_utc(now), reason, version_id),
        )
        if cursor.rowcount != 1:
            raise AppError(409, "该版本已不在待审核状态")
        write_audit(
            conn,
            actor_id=actor.id,
            now=now,
            action="reject",
            object_type="version",
            object_id=str(version_id),
            item_id=row["item_id"],
            result="success",
            detail={
                "item_id": row["item_id"],
                "version_id": version_id,
                "space_id": row["space_id"],
                "old_status": "pending",
                "new_status": "rejected",
                "reason": reason,
            },
        )


def unpublish_item(conn, actor: User, item_id: int, now: datetime) -> int:
    item = conn.execute(
        """
        SELECT i.*, s.name AS space_name, s.kind AS space_kind
        FROM items i JOIN spaces s ON s.id = i.space_id
        WHERE i.id = ?
        """,
        (item_id,),
    ).fetchone()
    if item is None or not item["current_version_id"]:
        raise AppError(404, "未找到或无权查看")
    row = _version_context(conn, int(item["current_version_id"]))
    if row is None:
        raise AppError(404, "未找到或无权查看")
    grant = _grant(conn, row["space_id"], actor.id)
    if not can_read_version(actor, space_of(row), grant, row, is_current_published=True):
        raise AppError(404, "未找到或无权查看")
    if not can_maintain(actor, grant):
        with transaction(conn):
            write_audit(
                conn,
                actor_id=actor.id,
                now=now,
                action="unpublish",
                object_type="version",
                object_id=str(row["id"]),
                item_id=item_id,
                result="denied",
                detail={"item_id": item_id, "version_id": row["id"], "space_id": row["space_id"], "old_status": "published"},
            )
        raise AppError(403, "没有该空间的维护权限，不能下架")
    with transaction(conn):
        conn.execute("UPDATE controls SET archived_at=? WHERE version_id=?", (format_utc(now), row["id"]))
        cursor = conn.execute(
            "UPDATE versions SET status = 'unpublished' WHERE id = ? AND status = 'published'",
            (row["id"],),
        )
        if cursor.rowcount != 1:
            raise AppError(409, "当前版本已不是已发布状态")
        conn.execute(
            "UPDATE items SET current_version_id = NULL WHERE id = ? AND current_version_id = ?",
            (item_id, row["id"]),
        )
        write_audit(
            conn,
            actor_id=actor.id,
            now=now,
            action="unpublish",
            object_type="version",
            object_id=str(row["id"]),
            item_id=item_id,
            result="success",
            detail={
                "item_id": item_id,
                "version_id": row["id"],
                "space_id": row["space_id"],
                "old_status": "published",
                "new_status": "unpublished",
            },
        )
    return int(row["id"])


def visible_spaces(conn, user: User) -> list:
    rows = conn.execute("SELECT * FROM spaces ORDER BY CASE kind WHEN 'training' THEN 0 WHEN 'department' THEN 1 ELSE 2 END, name").fetchall()
    visible = []
    for row in rows:
        grant = _grant(conn, row["id"], user.id)
        if can_view_space(user, space_of(row), grant):
            visible.append(row)
    return visible


def home_spaces(conn, user: User) -> list[dict]:
    cards = []
    for row in visible_spaces(conn, user):
        count = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM items i
            JOIN versions v ON v.id = i.current_version_id AND v.status = 'published'
            WHERE i.space_id = ?
            """,
            (row["id"],),
        ).fetchone()["n"]
        cards.append(
            {
                "id": row["id"],
                "name": row["name"],
                "kind": row["kind"],
                "description": row["description"],
                "count": count,
            }
        )
    return cards


def _type_options(conn, space_ids: list[int], space_id: int | None) -> list[dict]:
    if not space_ids:
        return []
    placeholders = ",".join("?" * len(space_ids))
    sql = f"""
        SELECT i.item_type AS item_type, COUNT(*) AS n
        FROM items i
        JOIN versions v ON v.id = i.current_version_id AND v.status = 'published'
        WHERE i.space_id IN ({placeholders})
    """
    args: list = list(space_ids)
    if space_id is not None:
        sql += " AND i.space_id = ?"
        args.append(space_id)
    sql += " GROUP BY i.item_type ORDER BY i.item_type"
    rows = conn.execute(sql, args).fetchall()
    return [
        {"key": row["item_type"], "label": ITEM_TYPE_LABEL.get(row["item_type"], row["item_type"]), "count": row["n"]}
        for row in rows
    ]


def search_published(conn, user: User, *, query: str, space_id: int | None, item_type: str | None, page: int = 1) -> dict:
    spaces = visible_spaces(conn, user)
    visible_ids = [row["id"] for row in spaces]
    space_options = [{"id": row["id"], "name": row["name"]} for row in spaces]
    query = (query or "").strip()
    if len(query) > 200:
        query = query[:200]
    forbidden_space = space_id is not None and space_id not in visible_ids
    selected_space = None if forbidden_space else space_id
    if item_type not in ITEM_TYPE_LABEL:
        item_type = None
    type_options = _type_options(conn, visible_ids, selected_space)
    empty = {
        "query": query,
        "space_id": selected_space,
        "item_type": item_type,
        "total": 0,
        "results": [],
        "space_options": space_options,
        "type_options": type_options,
    }
    if forbidden_space or not visible_ids:
        return empty
    placeholders = ",".join("?" * len(visible_ids))
    where = [f"i.space_id IN ({placeholders})", "v.status = 'published'", "v.id = i.current_version_id"]
    args: list = list(visible_ids)
    if selected_space is not None:
        where.append("i.space_id = ?")
        args.append(selected_space)
    if item_type:
        where.append("i.item_type = ?")
        args.append(item_type)
    if query:
        pattern = contains_pattern(query)
        where.append(
            """(
                ('KB-' || CAST(i.id AS TEXT)) LIKE ? ESCAPE '\\'
                OR v.title LIKE ? ESCAPE '\\'
                OR v.summary LIKE ? ESCAPE '\\'
                OR IFNULL(v.filename, '') LIKE ? ESCAPE '\\'
                OR EXISTS (
                    SELECT 1 FROM version_tags t
                    WHERE t.version_id = v.id AND t.tag LIKE ? ESCAPE '\\'
                )
            )"""
        )
        args.extend([pattern] * 5)
    where_sql = " AND ".join(where)
    total = conn.execute(
        f"""
        SELECT COUNT(*) AS n
        FROM items i
        JOIN versions v ON v.id = i.current_version_id
        JOIN spaces s ON s.id = i.space_id
        WHERE {where_sql}
        """,
        args,
    ).fetchone()["n"]
    rows = conn.execute(
        f"""
        SELECT i.id AS item_id, i.item_type, i.space_id, s.name AS space_name,
               v.id AS version_id, v.title, v.summary, v.filename,
               (SELECT group_concat(t.tag, ' ') FROM version_tags t WHERE t.version_id = v.id) AS tags
        FROM items i
        JOIN versions v ON v.id = i.current_version_id
        JOIN spaces s ON s.id = i.space_id
        WHERE {where_sql}
        ORDER BY COALESCE(v.reviewed_at, v.submitted_at) DESC, i.id DESC
        LIMIT 50 OFFSET ?
        """,
        [*args, (page - 1) * 50],
    ).fetchall()
    results = []
    for row in rows:
        results.append(
            {
                "id": row["item_id"],
                "version_id": row["version_id"],
                "title": row["title"],
                "summary": row["summary"],
                "space_id": row["space_id"],
                "space_name": row["space_name"],
                "item_type": row["item_type"],
                "type_label": ITEM_TYPE_LABEL.get(row["item_type"], row["item_type"]),
                "filename": row["filename"] or "",
                "tags": row["tags"] or "",
            }
        )
    return {
        "query": query,
        "space_id": selected_space,
        "item_type": item_type,
        "total": total,
        "results": results,
        "space_options": space_options,
        "type_options": type_options,
    }


def space_catalog(conn, user: User, space_id: int) -> dict:
    row = conn.execute("SELECT * FROM spaces WHERE id = ?", (space_id,)).fetchone()
    if row is None:
        raise AppError(404, "未找到或无权查看")
    grant = _grant(conn, space_id, user.id)
    if not can_view_space(user, space_of(row), grant):
        raise AppError(404, "未找到或无权查看")
    items = conn.execute(
        """
        SELECT i.id AS item_id, i.item_type, v.title, v.summary, v.filename, v.id AS version_id,
               (SELECT folder FROM controls WHERE version_id=v.id) AS folder
        FROM items i
        JOIN versions v ON v.id = i.current_version_id AND v.status = 'published'
        WHERE i.space_id = ?
        ORDER BY COALESCE(v.reviewed_at, v.submitted_at) DESC, i.id DESC
        """,
        (space_id,),
    ).fetchall()
    return {
        "space": {"id": row["id"], "name": row["name"], "kind": row["kind"], "description": row["description"]},
        "items": [
            {
                "folder": item["folder"] or "",
                "id": item["item_id"],
                "title": item["title"],
                "summary": item["summary"],
                "item_type": item["item_type"],
                "type_label": ITEM_TYPE_LABEL.get(item["item_type"], item["item_type"]),
                "filename": item["filename"] or "",
            }
            for item in items
        ],
    }


def _select_version(conn, user: User, item_id: int, version_id: int | None):
    item = conn.execute(
        """
        SELECT i.*, s.name AS space_name, s.kind AS space_kind
        FROM items i JOIN spaces s ON s.id = i.space_id
        WHERE i.id = ?
        """,
        (item_id,),
    ).fetchone()
    if item is None:
        raise AppError(404, "未找到或无权查看")
    space = space_of(item)
    grant = _grant(conn, space.id, user.id)
    if version_id is not None:
        row = _version_context(conn, version_id)
        if row is None or row["item_id"] != item_id:
            raise AppError(404, "未找到或无权查看")
        if not can_read_version(user, space, grant, row, is_current_published=_is_current(row)):
            raise AppError(404, "未找到或无权查看")
        return item, space, grant, row
    versions = conn.execute(
        "SELECT * FROM versions WHERE item_id = ? ORDER BY version_number",
        (item_id,),
    ).fetchall()
    current = None
    if item["current_version_id"]:
        current = next((version for version in versions if version["id"] == item["current_version_id"]), None)
    if current is not None and current["status"] == "published":
        merged = _version_context(conn, current["id"])
        if can_read_version(user, space, grant, merged, is_current_published=True):
            return item, space, grant, merged
    if can_maintain(user, grant):
        if versions:
            return item, space, grant, _version_context(conn, versions[-1]["id"])
    own = [
        version
        for version in versions
        if version["submitter_id"] == user.id and version["status"] in {"pending", "rejected"}
    ]
    if own:
        return item, space, grant, _version_context(conn, own[-1]["id"])
    raise AppError(404, "未找到或无权查看")


def _preview_state(settings: Settings, row) -> dict:
    item_type = row["item_type"]
    if item_type == "github":
        return {"preview_mode": "github", "preview_html": None, "preview_error": None}
    if item_type in DOWNLOAD_ONLY_TYPES:
        return {"preview_mode": "none", "preview_html": None, "preview_error": None}
    if item_type not in PREVIEW_TYPES or not row["storage_path"]:
        return {
            "preview_mode": "error",
            "preview_html": None,
            "preview_error": "预览失败。系统未因此授予原件下载权限。",
        }
    path = _stored_file(settings, row["storage_path"])
    if not path.is_file():
        return {
            "preview_mode": "error",
            "preview_html": None,
            "preview_error": "预览失败。系统未因此授予原件下载权限。",
        }
    if item_type in {"markdown", "word"}:
        try:
            return {"preview_mode": "html", "preview_html": render_stored(path, item_type), "preview_error": None}
        except Exception:
            return {
                "preview_mode": "error",
                "preview_html": None,
                "preview_error": "预览失败。系统未因此授予原件下载权限。",
            }
    return {"preview_mode": item_type if item_type != "word" else "html", "preview_html": None, "preview_error": None}


def item_page(conn, settings: Settings, user: User, item_id: int, version_id: int | None = None) -> dict:
    _item, space, grant, row = _select_version(conn, user, item_id, version_id)
    submitter = conn.execute("SELECT display_name FROM users WHERE id = ?", (row["submitter_id"],)).fetchone()
    reviewer = None
    if row["reviewer_id"]:
        reviewer = conn.execute("SELECT display_name FROM users WHERE id = ?", (row["reviewer_id"],)).fetchone()
    current = _is_current(row)
    pending = []
    if can_maintain(user, grant):
        pending_rows = conn.execute(
            """
            SELECT id, title, version_number FROM versions
            WHERE item_id = ? AND status = 'pending'
            ORDER BY version_number
            """,
            (item_id,),
        ).fetchall()
        pending = [{"id": item["id"], "title": item["title"], "version_number": item["version_number"]} for item in pending_rows]
    if row["storage_path"] and not verify_file(conn, row["id"], _stored_file(settings, row["storage_path"])):
        preview = {"preview_mode": "error", "preview_error": "预览失败。原件完整性异常。系统未因此授予原件下载权限。"}
    else:
        preview = _preview_state(settings, row)
    return {
        "item_id": item_id,
        "version_id": row["id"],
        "version_number": row["version_number"],
        "title": row["title"],
        "summary": row["summary"],
        "tags": _tags(conn, row["id"]),
        "status": row["status"],
        "item_type": row["item_type"],
        "type_label": ITEM_TYPE_LABEL.get(row["item_type"], row["item_type"]),
        "space_id": space.id,
        "space_name": space.name,
        "filename": row["filename"] or "",
        "github_url": row["github_url"] or "",
        "submitter_name": submitter["display_name"] if submitter else "",
        "submitted_at": row["submitted_at"],
        "reviewer_name": reviewer["display_name"] if reviewer else "",
        "reviewed_at": row["reviewed_at"] or "",
        "reject_reason": row["reject_reason"] or "",
        "can_download": bool(row["storage_path"]) and can_download_version(user, space, grant, row, is_current_published=current),
        "can_unpublish": bool(current and can_maintain(user, grant)),
        **control.details(conn, user, row, can_maintain(user, grant)),
        "can_approve": row["status"] == "pending" and (can_approve(user, grant, row["submitter_id"]) or (control.policy(conn, space.id) == "admin" and user.is_admin)),
        "can_submit": can_submit(user, grant),
        "show_history": can_maintain(user, grant),
        "is_current": current,
        "own_submission": row["submitter_id"] == user.id,
        "pending_versions": pending,
        **preview,
    }


def version_history(conn, user: User, item_id: int) -> dict:
    item = conn.execute(
        """
        SELECT i.*, s.name AS space_name, s.kind AS space_kind
        FROM items i JOIN spaces s ON s.id = i.space_id
        WHERE i.id = ?
        """,
        (item_id,),
    ).fetchone()
    if item is None:
        raise AppError(404, "未找到或无权查看")
    grant = _grant(conn, item["space_id"], user.id)
    if not can_maintain(user, grant):
        raise AppError(404, "未找到或无权查看")
    rows = conn.execute(
        """
        SELECT v.*, su.display_name AS submitter_name, ru.display_name AS reviewer_name
        FROM versions v
        JOIN users su ON su.id = v.submitter_id
        LEFT JOIN users ru ON ru.id = v.reviewer_id
        WHERE v.item_id = ?
        ORDER BY v.version_number
        """,
        (item_id,),
    ).fetchall()
    return {
        "item_id": item_id,
        "space_name": item["space_name"],
        "versions": [
            {
                "id": row["id"],
                "version_number": row["version_number"],
                "title": row["title"],
                "status": row["status"],
                "submitter_name": row["submitter_name"],
                "submitted_at": row["submitted_at"],
                "reviewer_name": row["reviewer_name"] or "",
                "reviewed_at": row["reviewed_at"] or "",
                "reject_reason": row["reject_reason"] or "",
            }
            for row in rows
        ],
    }


def my_submissions(conn, user: User) -> list[dict]:
    rows = conn.execute(
        """
        SELECT v.*, i.item_type, i.space_id, i.current_version_id, s.name AS space_name, s.kind AS space_kind
        FROM versions v
        JOIN items i ON i.id = v.item_id
        JOIN spaces s ON s.id = i.space_id
        WHERE v.submitter_id = ?
        ORDER BY v.submitted_at DESC, v.id DESC
        """,
        (user.id,),
    ).fetchall()
    items = []
    for row in rows:
        grant = _grant(conn, row["space_id"], user.id)
        can_open = can_read_version(user, space_of(row), grant, row, is_current_published=_is_current(row))
        items.append(
            {
                "item_id": row["item_id"],
                "version_id": row["id"],
                "version_number": row["version_number"],
                "title": row["title"],
                "status": row["status"],
                "space_name": row["space_name"],
                "reject_reason": row["reject_reason"] or "",
                "submitted_at": row["submitted_at"],
                "can_open": can_open,
                "can_resubmit": row["status"] == "rejected",
            }
        )
    return items


def review_queue(conn, user: User) -> list[dict]:
    if not user.is_active:
        return []
    rows = conn.execute(
        """
        SELECT v.id, v.title, v.version_number, v.submitted_at, v.item_id,
               i.item_type, s.name AS space_name, u.display_name AS submitter_name, v.submitter_id
        FROM versions v
        JOIN items i ON i.id = v.item_id
        JOIN spaces s ON s.id = i.space_id
        LEFT JOIN effective_grants g ON g.space_id = i.space_id AND g.user_id = :user_id
        JOIN users u ON u.id = v.submitter_id
        WHERE v.status = 'pending' AND (:is_admin OR g.can_maintain = 1)
        ORDER BY v.submitted_at, v.id
        """,
        {"user_id": user.id, "is_admin": user.is_admin},
    ).fetchall()
    return [
        {
            "id": row["id"],
            "item_id": row["item_id"],
            "title": row["title"],
            "version_number": row["version_number"],
            "submitted_at": row["submitted_at"],
            "item_type": row["item_type"],
            "type_label": ITEM_TYPE_LABEL.get(row["item_type"], row["item_type"]),
            "space_name": row["space_name"],
            "submitter_name": row["submitter_name"],
            "own": row["submitter_id"] == user.id,
        }
        for row in rows
    ]


def submit_spaces(conn, user: User) -> list[dict]:
    if not user.is_active:
        return []
    rows = conn.execute(
        """
        SELECT s.id, s.name, s.kind
        FROM spaces s
        LEFT JOIN effective_grants g ON g.space_id = s.id AND g.user_id = :user_id
        WHERE :is_admin OR g.can_submit = 1
        ORDER BY s.name
        """,
        {"user_id": user.id, "is_admin": user.is_admin},
    ).fetchall()
    return [{"id": row["id"], "name": row["name"], "kind": row["kind"]} for row in rows]


def prepare_preview(conn, settings: Settings, user: User, item_id: int, version_id: int) -> dict:
    row = _version_context(conn, version_id)
    if row is None or int(row["item_id"]) != int(item_id):
        raise AppError(404, "未找到或无权查看")
    space = space_of(row)
    grant = _grant(conn, space.id, user.id)
    if not can_read_version(user, space, grant, row, is_current_published=_is_current(row)):
        raise AppError(404, "未找到或无权查看")
    if row["item_type"] in DOWNLOAD_ONLY_TYPES or row["item_type"] == "github":
        raise AppError(404, "此类型不提供在线预览")
    if row["storage_path"] and not verify_file(conn, version_id, _stored_file(settings, row["storage_path"])):
        raise AppError(422, "预览失败，文件完整性校验失败")
    state = _preview_state(settings, row)
    if state["preview_mode"] == "error":
        raise AppError(422, "预览失败。系统未因此授予原件下载权限。")
    if state["preview_mode"] == "html":
        return {"kind": "html", "html": state["preview_html"], "filename": row["filename"] or "preview"}
    path = _stored_file(settings, row["storage_path"])
    ext = Path(row["filename"] or row["storage_path"]).suffix.lower()
    return {
        "kind": "file",
        "path": path,
        "media_type": MEDIA_TYPES.get(ext, "application/octet-stream"),
        "filename": row["filename"] or "preview",
    }


def prepare_download(conn, settings: Settings, user: User, item_id: int, version_id: int, now: datetime) -> tuple[Path, str, str]:
    row = _version_context(conn, version_id)
    if row is None or int(row["item_id"]) != int(item_id):
        raise AppError(404, "未找到或无权查看")
    space = space_of(row)
    grant = _grant(conn, space.id, user.id)
    if not can_read_version(user, space, grant, row, is_current_published=_is_current(row)):
        raise AppError(404, "未找到或无权查看")
    if row["item_type"] == "github" or not row["storage_path"]:
        raise AppError(404, "该条目没有可下载的原件")
    if not can_download_version(user, space, grant, row, is_current_published=_is_current(row)):
        with transaction(conn):
            write_audit(
                conn,
                actor_id=user.id,
                now=now,
                action="download_original",
                object_type="version",
                object_id=str(version_id),
                item_id=row["item_id"],
                result="denied",
                detail={"item_id": row["item_id"], "version_id": version_id, "space_id": space.id, "filename": row["filename"] or ""},
            )
        raise AppError(403, "没有原件下载权限")
    path = _stored_file(settings, row["storage_path"])
    if not path.is_file():
        raise AppError(404, "未找到或无权查看")
    if not verify_file(conn, version_id, path):
        raise AppError(409, "文件完整性校验失败")
    ext = Path(row["filename"] or "").suffix.lower()
    with transaction(conn):
        write_audit(
            conn,
            actor_id=user.id,
            now=now,
            action="download_original",
            object_type="version",
            object_id=str(version_id),
            item_id=row["item_id"],
            result="success",
            detail={"item_id": row["item_id"], "version_id": version_id, "space_id": space.id, "filename": row["filename"] or ""},
        )
    return path, MEDIA_TYPES.get(ext, "application/octet-stream"), row["filename"] or "download"


def admin_library(conn, user: User, query: str) -> list[dict]:
    if not user.is_admin:
        raise AppError(403, "仅账号管理员可以查看资料总库")
    query = (query or "").strip()
    sql = """
        SELECT i.id AS item_id, i.item_type, i.space_id, s.name AS space_name,
               v.id AS version_id, v.title, v.summary, v.status, v.filename, v.version_number
        FROM items i
        JOIN spaces s ON s.id = i.space_id
        JOIN versions v ON v.id = COALESCE(
            i.current_version_id,
            (SELECT v2.id FROM versions v2 WHERE v2.item_id = i.id ORDER BY v2.version_number DESC LIMIT 1)
        )
    """
    args: list = []
    if query:
        pattern = contains_pattern(query)
        sql += """
            WHERE EXISTS (
                SELECT 1 FROM versions mv
                LEFT JOIN version_tags t ON t.version_id = mv.id
                WHERE mv.item_id = i.id
                  AND (
                    mv.title LIKE ? ESCAPE '\\'
                    OR mv.summary LIKE ? ESCAPE '\\'
                    OR IFNULL(mv.filename, '') LIKE ? ESCAPE '\\'
                    OR IFNULL(t.tag, '') LIKE ? ESCAPE '\\'
                  )
            )
        """
        args.extend([pattern, pattern, pattern, pattern])
    sql += " ORDER BY i.id DESC"
    rows = conn.execute(sql, args).fetchall()
    return [
        {
            "id": row["item_id"],
            "version_id": row["version_id"],
            "title": row["title"],
            "summary": row["summary"],
            "status": row["status"],
            "space_name": row["space_name"],
            "item_type": row["item_type"],
            "type_label": ITEM_TYPE_LABEL.get(row["item_type"], row["item_type"]),
            "filename": row["filename"] or "",
            "version_number": row["version_number"],
        }
        for row in rows
    ]


def list_users(conn, actor: User) -> list:
    if not actor.is_admin:
        raise AppError(403, "仅账号管理员可以管理账号")
    return conn.execute(
        "SELECT id, username, display_name, is_admin, is_active, created_at FROM users ORDER BY username"
    ).fetchall()


def list_spaces(conn, actor: User) -> list:
    if not actor.is_admin:
        raise AppError(403, "仅账号管理员可以管理空间")
    return conn.execute("SELECT * FROM spaces ORDER BY kind, name").fetchall()


def space_admin(conn, actor: User, space_id: int) -> dict:
    if not actor.is_admin:
        raise AppError(403, "仅账号管理员可以管理空间")
    space = _space_row(conn, space_id)
    members = conn.execute(
        """
        SELECT u.id, u.username, u.display_name, u.is_active,
               g.can_view, g.can_download, g.can_submit, g.can_maintain
        FROM grants g
        JOIN users u ON u.id = g.user_id
        WHERE g.space_id = ? AND u.is_admin = 0
        ORDER BY u.username
        """,
        (space_id,),
    ).fetchall()
    users = conn.execute(
        "SELECT id, username, display_name FROM users WHERE is_active = 1 AND is_admin = 0 ORDER BY username"
    ).fetchall()
    return {"space": space, "members": members, "users": users}


def audit_page(conn, user: User, *, now: datetime, retention_days: int, item_id: int | None, action: str | None):
    if not can_query_audit(user):
        raise AppError(403, "仅账号管理员可以查询审计日志")
    purge_audit(conn, now=now, retention_days=retention_days)
    if action not in {
        "submit", "first_review", "organization", "policy", "login",
        "download_original",
        "approve",
        "reject",
        "revoke_membership",
        "disable_account",
        "enable_account",
        "permission_change",
        "unpublish",
        "reset_password",
    }:
        action = None
    return query_audit(conn, now=now, retention_days=retention_days, item_id=item_id, action=action)


def reload_session_user(conn, user_id: int, credential_version: int) -> User | None:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None or not row["is_active"] or int(row["credential_version"]) != int(credential_version):
        return None
    return user_from_row(row)
