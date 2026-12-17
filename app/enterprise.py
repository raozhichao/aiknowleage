import os
import shutil
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse

from app.auditlog import write_audit
from app.db import transaction
from app.services import AppError, submit_new_item
from app.validate import EXT_BY_TYPE
from app.web import current_time, db, ensure_csrf, render, require_user, take_upload

enterprise = APIRouter()


def administrator(request, conn):
    user = require_user(request, conn)
    if not user.is_admin:
        raise AppError(403, "需要管理员权限")
    return user


@enterprise.get("/ready")
def ready(request: Request):
    from fastapi.responses import PlainTextResponse
    try:
        with db(request) as conn:
            conn.execute("SELECT id FROM spaces LIMIT 1").fetchone()
        folder = request.app.state.settings.files_dir
        if not folder.is_dir() or shutil.disk_usage(folder).free < request.app.state.settings.max_upload_bytes:
            return PlainTextResponse("storage", status_code=503)
    except Exception:
        return PlainTextResponse("unavailable", status_code=503)
    return PlainTextResponse("ready")


@enterprise.get("/admin/operations")
def operations(request: Request):
    settings = request.app.state.settings
    with db(request) as conn:
        administrator(request, conn)
        teams = conn.execute("SELECT * FROM teams ORDER BY name").fetchall()
        roles = conn.execute("SELECT * FROM roles ORDER BY name").fetchall()
        members = conn.execute(
            """SELECT team_id,user_id,t.name,u.username FROM team_users m
               JOIN teams t ON m.team_id=t.id JOIN users u ON u.id=m.user_id"""
        ).fetchall()
        assignments = conn.execute(
            """SELECT team_id,space_id,t.name,s.name AS space,r.name AS role FROM team_roles a
               JOIN teams t ON t.id=a.team_id JOIN spaces s ON s.id=a.space_id JOIN roles r ON r.id=a.role_id"""
        ).fetchall()
        users = conn.execute("SELECT id,username FROM users WHERE is_active=1 AND is_admin=0").fetchall()
        spaces = conn.execute("SELECT id,name FROM spaces").fetchall()
        counts = conn.execute("SELECT COUNT(*) AS n FROM versions WHERE storage_path IS NOT NULL").fetchone()
    marker = Path(os.getenv("KB_DATA", "data")) / "backup.ok"
    return render(request, "operations.html", {
        "last_backup": marker.read_text(encoding="ascii") if marker.exists() else "尚无自动备份记录",
        "teams": teams, "roles": roles, "members": members, "assignments": assignments,
        "accounts": users, "spaces": spaces, "files": counts["n"],
        "engine": "PostgreSQL" if isinstance(settings.db_path, str) else "SQLite",
        "free": round(shutil.disk_usage(settings.files_dir).free / 1024**3, 1),
        "scanner": bool(os.getenv("KB_SCANNER")), "retention": settings.audit_retention_days,
    })


@enterprise.post("/admin/operations")
def configure(request: Request, csrf_token: str = Form(""), action: str = Form(""),
              name: str = Form(""), department: str = Form(""), team: int = Form(0),
              account: int = Form(0), space: int = Form(0), role: int = Form(0),
              rights: list[str] = Form([]), mode: str = Form("")):
    ensure_csrf(request, csrf_token)
    name = name.strip()
    with db(request) as conn, transaction(conn):
        actor = administrator(request, conn)
        if action in ("team", "role") and not 1 <= len(name) <= 80:
            raise AppError(400, "请提供有效名称")
        for table, value in (("teams", team), ("users", account), ("spaces", space), ("roles", role)):
            if value and not conn.execute(f"SELECT id FROM {table} WHERE id=?", (value,)).fetchone():
                raise AppError(400, "选项不存在")
        if action == "team" and department.strip():
            result = conn.execute("INSERT INTO teams(name,department) VALUES (?,?) ON CONFLICT DO NOTHING",
                                  (name, department.strip()[:80]))
        elif action == "role" and rights:
            flags = [int(key in rights) for key in ("view", "download", "submit", "maintain")]
            flags[0] = max(flags)
            result = conn.execute(
                """INSERT INTO roles(name,can_view,can_download,can_submit,can_maintain)
                   VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING""", (name, *flags))
        elif action == "join" and team and account:
            result = conn.execute("INSERT INTO team_users VALUES (?,?) ON CONFLICT DO NOTHING", (team, account))
        elif action == "leave" and team and account:
            result = conn.execute("DELETE FROM team_users WHERE team_id=? AND user_id=?", (team, account))
        elif action == "assign" and team and role and space:
            result = conn.execute(
                """INSERT INTO team_roles VALUES (?,?,?) ON CONFLICT(team_id,space_id)
                   DO UPDATE SET role_id=excluded.role_id""", (team, space, role))
        elif action == "revoke" and team and space:
            result = conn.execute("DELETE FROM team_roles WHERE team_id=? AND space_id=?", (team, space))
        elif action == "policy" and space and mode in {"peer", "dual", "admin"}:
            old_mode = conn.execute("SELECT mode FROM policies WHERE space_id=?", (space,)).fetchone()
            if old_mode and old_mode["mode"] == mode:
                return RedirectResponse(f"/admin/spaces/{space}", status_code=303)
            result = conn.execute(
                "INSERT INTO policies VALUES (?,?) ON CONFLICT(space_id) DO UPDATE SET mode=excluded.mode",
                (space, mode))
            conn.execute("""DELETE FROM approvals WHERE version_id IN
                         (SELECT v.id FROM versions v JOIN items i ON i.id=v.item_id
                          WHERE i.space_id=? AND v.status='pending')""", (space,))
        else:
            raise AppError(400, "请检查必填项")
        if not result.rowcount:
            raise AppError(409, "记录重复或已移除")
        write_audit(conn, actor_id=actor.id, now=current_time(request),
                    action="policy" if action == "policy" else "organization", object_type=action,
                    object_id=f"{team}/{space}/{account}/{role}", result="success",
                    detail={"reason": mode or name or action})
    target = f"/admin/spaces/{space}" if action == "policy" else "/admin/operations"
    return RedirectResponse(target + "?msg=granted", status_code=303)


@enterprise.post("/batch")
def batch(request: Request, csrf_token: str = Form(""), space_id: int = Form(...),
          folder: str = Form(""), files: list[UploadFile] = File(...)):
    ensure_csrf(request, csrf_token)
    if len(files) > 20:
        raise AppError(400, "一次最多上传 20 份")
    settings = request.app.state.settings
    stored = []
    with db(request) as conn:
        actor = require_user(request, conn)
        try:
            with transaction(conn):
                for upload in files:
                    data, name = take_upload(upload, settings.max_upload_bytes)
                    path = Path(name or "")
                    kind = next((key for key, exts in EXT_BY_TYPE.items() if path.suffix.lower() in exts), "")
                    _, version = submit_new_item(
                        conn, settings, actor, space_id=space_id, item_type=kind, title=path.stem,
                        summary="", tags_raw="", file_bytes=data, filename=name, github_url=None,
                        now=current_time(request), folder=folder)
                    stored.append(conn.execute("SELECT storage_path FROM versions WHERE id=?", (version,)).fetchone()["storage_path"])
        except Exception:
            for filename in stored:
                (settings.files_dir / filename).unlink(missing_ok=True)
            raise
    return RedirectResponse("/me/submissions?msg=submitted", status_code=303)
