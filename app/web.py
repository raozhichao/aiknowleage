from __future__ import annotations

import json
import hashlib
from urllib.parse import urlencode
from datetime import datetime
from app.auditlog import write_audit
from app.files import verify_file
from app.control import policy
from zoneinfo import ZoneInfo

from fastapi import APIRouter, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from app.db import locked_connection
from app.labels import ACTION_LABEL, ITEM_TYPE_LABEL, ITEM_TYPES, KIND_LABEL, MSG, RESULT_LABEL, STATUS_LABEL
from app.security import csrf_matches, dump_session, load_session, new_csrf, user_from_row, verify_password
from app.services import (
    AppError,
    admin_library,
    approve_version,
    audit_page,
    create_space,
    create_user,
    home_spaces,
    item_page,
    list_spaces,
    list_users,
    my_submissions,
    prepare_download,
    prepare_preview,
    reject_version,
    reload_session_user,
    remove_member,
    reset_password,
    review_queue,
    search_published,
    set_account_active,
    space_admin,
    space_catalog,
    submit_new_item,
    submit_spaces,
    submit_version,
    unpublish_item,
    upsert_grant,
    version_history,
)
from app.settings import Settings

COOKIE = "kb_session"
router = APIRouter()

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; media-src 'self'; "
        "style-src 'self'; script-src 'self'; frame-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
    ),
}


class RedirectLogin(Exception):
    pass


def fmt_time(value: str | None) -> str:
    if not value:
        return ""
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return stamp.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")


def current_time(request: Request) -> datetime:
    return request.app.state.now()


def render(request: Request, name: str, context: dict | None = None, status: int = 200):
    user = None if request.state.session_revoked else request.state.user
    msg = request.query_params.get("msg", "")
    payload = {
        "user": user,
        "csrf_token": request.state.csrf,
        "msg": msg,
        "msg_text": MSG.get(msg, ""),
    }
    if context:
        payload.update(context)
    return request.app.state.templates.TemplateResponse(request, name, payload, status_code=status)


def require_user(request: Request, conn, *, mode: str = "page"):
    if request.state.session_revoked:
        raise AppError(401, "会话已失效")
    if request.state.user is None or request.state.session_version is None:
        if mode == "page":
            raise RedirectLogin()
        raise AppError(401, "请先登录")
    fresh = reload_session_user(conn, request.state.user.id, request.state.session_version)
    if fresh is None:
        request.state.session_revoked = True
        request.state.clear_session = True
        request.state.issue_anon = True
        request.state.csrf = new_csrf()
        raise AppError(401, "会话已失效")
    request.state.user = fresh
    return fresh


def ensure_csrf(request: Request, token: str) -> None:
    if not csrf_matches(request.state.csrf, token):
        raise AppError(403, "页面已过期，请刷新后重试。")


def start_session(request: Request, user) -> None:
    csrf = new_csrf()
    request.state.csrf = csrf
    request.state.issue_anon = False
    request.state.set_session = dump_session(
        request.app.state.settings,
        {"uid": user.id, "ver": user.credential_version, "csrf": csrf},
    )


def db(request: Request):
    settings: Settings = request.app.state.settings
    return locked_connection(settings.db_path, request.app.state.db_lock)


def flag(value: str | None) -> bool:
    return value in {"1", "on", "true", "yes"}


def parse_int(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def take_upload(upload: UploadFile | None, max_bytes: int) -> tuple[bytes | None, str | None]:
    if upload is None or not upload.filename:
        return None, None
    return upload.file.read(max_bytes + 1), upload.filename


def plain_error(exc: AppError) -> PlainTextResponse:
    return PlainTextResponse(
        exc.message,
        status_code=exc.status,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


def detail_text(action: str, detail: dict) -> str:
    if detail.get("old_status") or detail.get("new_status"):
        old = STATUS_LABEL.get(detail.get("old_status"), detail.get("old_status") or "—")
        new = STATUS_LABEL.get(detail.get("new_status"), detail.get("new_status") or "—")
        return f"状态 {old} → {new}"
    if action in {"revoke_membership", "permission_change"}:
        return f"用户 #{detail.get('user_id')} · 空间 #{detail.get('space_id')}"
    if action in {"disable_account", "enable_account", "reset_password"}:
        return f"用户 #{detail.get('user_id')}"
    if action == "download_original":
        return f"条目 #{detail.get('item_id')} · 版本 #{detail.get('version_id')}"
    return detail.get("reason", "")


def present_audit(rows) -> list[dict]:
    presented = []
    for row in rows:
        try:
            detail = json.loads(row["detail"] or "{}")
        except json.JSONDecodeError:
            detail = {}
        presented.append(
            {
                "id": row["id"],
                "action": row["action"],
                "result": row["result"],
                "object_type": row["object_type"],
                "object_id": row["object_id"],
                "item_id": row["item_id"],
                "actor_name": row["actor_name"] or "",
                "actor_username": row["actor_username"] or "",
                "created_at": row["created_at"],
                "old_status": detail.get("old_status") or "",
                "new_status": detail.get("new_status") or "",
                "summary": detail_text(row["action"], detail),
            }
        )
    return presented


@router.get("/healthz")
def healthz():
    return PlainTextResponse("ok")


@router.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


@router.get("/login")
def login_form(request: Request):
    if request.state.user and not request.state.session_revoked:
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", {"error": ""})


@router.post("/login")
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    csrf_token: str = Form(""),
):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        now = current_time(request)
        stamp = int(now.timestamp())
        identity = hashlib.sha256(username.strip().lower().encode()).hexdigest()
        conn.execute("DELETE FROM login_failures WHERE failed_at <= ?", (stamp - 900,))
        count = conn.execute("SELECT COUNT(*) AS n FROM login_failures WHERE identity_key=?", (identity,)).fetchone()
        if count["n"] >= 5:
            return render(request, "login.html", {"error": "登录失败次数过多，请稍后重试"}, status=429)
        row = conn.execute(
            "SELECT * FROM users WHERE username = ?",
            (username.strip().lower(),),
        ).fetchone()
        allowed = row and row["is_active"] and verify_password(password, row["password_hash"])
        if not allowed:
            conn.execute("INSERT INTO login_failures VALUES (?,?)", (identity, stamp))
        else:
            conn.execute("DELETE FROM login_failures WHERE identity_key=?", (identity,))
        write_audit(conn, actor_id=row["id"] if row else None, now=now, action="login",
                    object_type="user", object_id=str(row["id"]) if row else "unknown",
                    result="success" if allowed else "denied")
        if row is not None and not row["is_active"]:
            return render(request, "login.html", {"error": "账号已停用"}, status=401)
        if not allowed:
            return render(request, "login.html", {"error": "账号或密码错误"}, status=401)
        user = user_from_row(row)
        start_session(request, user)
        conn.execute("DELETE FROM sessions WHERE touched<?", (stamp - 1800,))
        conn.execute("INSERT INTO sessions VALUES (?,?,?)",
                     (hashlib.sha256(request.state.csrf.encode()).hexdigest(), user.id, stamp))
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
def logout(request: Request, csrf_token: str = Form("")):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(csrf_token.encode()).hexdigest(),))
    request.state.clear_session = True
    request.state.set_session = None
    request.state.issue_anon = False
    return RedirectResponse("/login", status_code=303)


@router.get("/")
def home(request: Request):
    with db(request) as conn:
        user = require_user(request, conn)
        spaces = home_spaces(conn, user)
    return render(request, "home.html", {"spaces": spaces})


@router.get("/search")
def search(request: Request, q: str = "", space_id: str = "", item_type: str = "", page: int = 1):
    page = max(1, min(page, 10000000))
    with db(request) as conn:
        user = require_user(request, conn)
        result = search_published(
            conn,
            user,
            query=q, page=page,
            space_id=parse_int(space_id),
            item_type=item_type or None,
        )
    result["page"] = page
    result["previous"] = request.url.path + "?" + str(urlencode(dict(request.query_params, page=page-1)))
    result["following"] = request.url.path + "?" + str(urlencode(dict(request.query_params, page=page+1)))
    return render(request, "search.html", result)


@router.get("/spaces/{space_id}")
def space_page(request: Request, space_id: int):
    with db(request) as conn:
        user = require_user(request, conn)
        payload = space_catalog(conn, user, space_id)
    tree = {}
    for item in payload["items"]:
        node = tree
        for part in filter(None, item["folder"].split("/")):
            node = node.setdefault(part, {})
        node.setdefault("", []).append(item)
    return render(request, "space.html", {**payload, "tree": tree})


@router.get("/items/{item_id}")
def item_default(request: Request, item_id: int):
    with db(request) as conn:
        user = require_user(request, conn)
        payload = item_page(conn, request.app.state.settings, user, item_id, None)
    return render(request, "item.html", payload)


@router.get("/items/{item_id}/versions/{version_id}")
def item_version(request: Request, item_id: int, version_id: int):
    with db(request) as conn:
        user = require_user(request, conn)
        payload = item_page(conn, request.app.state.settings, user, item_id, version_id)
    return render(request, "item.html", payload)


@router.get("/items/{item_id}/history")
def history(request: Request, item_id: int):
    with db(request) as conn:
        user = require_user(request, conn)
        payload = version_history(conn, user, item_id)
    return render(request, "history.html", payload)


@router.get("/items/{item_id}/versions/{version_id}/preview")
def preview(request: Request, item_id: int, version_id: int):
    try:
        with db(request) as conn:
            user = require_user(request, conn, mode="file")
            prepared = prepare_preview(conn, request.app.state.settings, user, item_id, version_id)
            if prepared["kind"] == "html":
                return request.app.state.templates.TemplateResponse(
                    request,
                    "preview_frame.html",
                    {"body": prepared["html"]},
                )
            path = prepared["path"]
            media_type = prepared["media_type"]
            filename = prepared["filename"]
    except AppError as exc:
        return plain_error(exc)
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/items/{item_id}/versions/{version_id}/download")
def download(request: Request, item_id: int, version_id: int):
    try:
        with db(request) as conn:
            user = require_user(request, conn, mode="file")
            path, media_type, filename = prepare_download(
                conn,
                request.app.state.settings,
                user,
                item_id,
                version_id,
                current_time(request),
            )
    except AppError as exc:
        return plain_error(exc)
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        content_disposition_type="attachment",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/submit")
def submit_form(request: Request):
    with db(request) as conn:
        user = require_user(request, conn)
        spaces = submit_spaces(conn, user)
    return render(request, "submit.html", {"spaces": spaces, "item_types": ITEM_TYPES, "error": ""})


@router.post("/submit")
def submit_post(
    request: Request,
    csrf_token: str = Form(""),
    space_id: str = Form(""),
    item_type: str = Form(""),
    title: str = Form(""),
    summary: str = Form(""),
    tags: str = Form(""),
    github_url: str = Form(""),
    folder: str = Form(""),
    reason: str = Form(""),
    effective: str = Form(""),
    file: UploadFile | None = File(None),
):
    ensure_csrf(request, csrf_token)
    file_bytes, filename = take_upload(file, request.app.state.settings.max_upload_bytes)
    with db(request) as conn:
        user = require_user(request, conn)
        item_id, version_id = submit_new_item(
            conn,
            request.app.state.settings,
            user,
            space_id=parse_int(space_id) or 0,
            item_type=item_type,
            title=title,
            summary=summary,
            tags_raw=tags,
            folder=folder, reason=reason, effective=effective,
            file_bytes=file_bytes,
            filename=filename,
            github_url=github_url,
            now=current_time(request),
        )
    return RedirectResponse(f"/items/{item_id}/versions/{version_id}?msg=submitted", status_code=303)


@router.get("/items/{item_id}/new-version")
def new_version_form(request: Request, item_id: int, source: str = ""):
    with db(request) as conn:
        user = require_user(request, conn)
        source_id = parse_int(source)
        payload = item_page(conn, request.app.state.settings, user, item_id, source_id)
        if not payload["can_submit"]:
            raise AppError(403, "没有该空间的投稿权限")
    return render(request, "new_version.html", payload)


@router.post("/items/{item_id}/new-version")
def new_version_post(
    request: Request,
    item_id: int,
    csrf_token: str = Form(""),
    title: str = Form(""),
    summary: str = Form(""),
    tags: str = Form(""),
    github_url: str = Form(""),
    source_version_id: str = Form(""),
    folder: str = Form(""),
    reason: str = Form(""),
    effective: str = Form(""),
    file: UploadFile | None = File(None),
):
    ensure_csrf(request, csrf_token)
    file_bytes, filename = take_upload(file, request.app.state.settings.max_upload_bytes)
    with db(request) as conn:
        user = require_user(request, conn)
        item_id, version_id = submit_version(
            conn,
            request.app.state.settings,
            user,
            item_id=item_id,
            title=title,
            summary=summary,
            tags_raw=tags,
            folder=folder, reason=reason, effective=effective,
            file_bytes=file_bytes,
            filename=filename,
            github_url=github_url,
            source_version_id=parse_int(source_version_id),
            now=current_time(request),
        )
    return RedirectResponse(f"/items/{item_id}/versions/{version_id}?msg=version", status_code=303)


@router.get("/me/submissions")
def submissions(request: Request):
    with db(request) as conn:
        user = require_user(request, conn)
        rows = my_submissions(conn, user)
    return render(request, "submissions.html", {"submissions": rows})


@router.get("/review")
def review_list(request: Request):
    with db(request) as conn:
        user = require_user(request, conn)
        rows = review_queue(conn, user)
    return render(request, "review_list.html", {"queue": rows})


@router.post("/review/{version_id}/approve")
def approve(request: Request, version_id: int, csrf_token: str = Form("")):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        user = require_user(request, conn)
        row = conn.execute("SELECT item_id FROM versions WHERE id = ?", (version_id,)).fetchone()
        original = conn.execute("SELECT storage_path FROM versions WHERE id=?", (version_id,)).fetchone()
        if original and original["storage_path"]:
            path = request.app.state.settings.files_dir / original["storage_path"]
            if not verify_file(conn, version_id, path):
                raise AppError(409, "原件校验失败，无法发布")
        published = approve_version(conn, user, version_id, current_time(request))
        if not published:
            return RedirectResponse("/review?msg=first", status_code=303)
    item_id = row["item_id"] if row else 0
    return RedirectResponse(f"/items/{item_id}/versions/{version_id}?msg=approved", status_code=303)


@router.post("/review/{version_id}/reject")
def reject(request: Request, version_id: int, csrf_token: str = Form(""), reason: str = Form("")):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        user = require_user(request, conn)
        row = conn.execute("SELECT item_id FROM versions WHERE id = ?", (version_id,)).fetchone()
        reject_version(conn, user, version_id, reason, current_time(request))
    item_id = row["item_id"] if row else 0
    return RedirectResponse(f"/items/{item_id}/versions/{version_id}?msg=rejected", status_code=303)


@router.post("/items/{item_id}/unpublish")
def unpublish(request: Request, item_id: int, csrf_token: str = Form("")):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        user = require_user(request, conn)
        version_id = unpublish_item(conn, user, item_id, current_time(request))
    return RedirectResponse(f"/items/{item_id}/versions/{version_id}?msg=unpublished", status_code=303)


@router.get("/admin/users")
def admin_users(request: Request):
    with db(request) as conn:
        user = require_user(request, conn)
        accounts = list_users(conn, user)
    return render(request, "admin_users.html", {"accounts": accounts, "error": ""})


@router.post("/admin/users")
def admin_create_user(
    request: Request,
    csrf_token: str = Form(""),
    username: str = Form(""),
    display_name: str = Form(""),
    password: str = Form(""),
    is_admin: str | None = Form(None),
):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        actor = require_user(request, conn)
        create_user(
            conn,
            request.app.state.settings,
            actor=actor,
            username=username,
            display_name=display_name,
            password=password,
            is_admin=flag(is_admin),
            now=current_time(request),
        )
    return RedirectResponse("/admin/users?msg=created", status_code=303)


@router.post("/admin/users/{user_id}/disable")
def admin_disable(request: Request, user_id: int, csrf_token: str = Form("")):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        actor = require_user(request, conn)
        set_account_active(conn, actor, user_id, False, current_time(request))
    return RedirectResponse("/admin/users?msg=disabled", status_code=303)


@router.post("/admin/users/{user_id}/enable")
def admin_enable(request: Request, user_id: int, csrf_token: str = Form("")):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        actor = require_user(request, conn)
        set_account_active(conn, actor, user_id, True, current_time(request))
    return RedirectResponse("/admin/users?msg=enabled", status_code=303)


@router.post("/admin/users/{user_id}/reset")
def admin_reset(request: Request, user_id: int, csrf_token: str = Form(""), password: str = Form("")):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        actor = require_user(request, conn)
        reset_password(conn, request.app.state.settings, actor, user_id, password, current_time(request))
        reset_self = actor.id == user_id
    if reset_self:
        request.state.clear_session = True
        request.state.set_session = None
        request.state.issue_anon = False
        return RedirectResponse("/login", status_code=303)
    return RedirectResponse("/admin/users?msg=reset", status_code=303)


@router.get("/admin/spaces")
def admin_spaces(request: Request):
    with db(request) as conn:
        user = require_user(request, conn)
        spaces = list_spaces(conn, user)
    return render(request, "admin_spaces.html", {"spaces": spaces})


@router.post("/admin/spaces")
def admin_create_space(
    request: Request,
    csrf_token: str = Form(""),
    name: str = Form(""),
    kind: str = Form("project"),
    description: str = Form(""),
):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        actor = require_user(request, conn)
        space_id = create_space(
            conn,
            actor,
            name=name,
            kind=kind,
            description=description,
            now=current_time(request),
        )
    return RedirectResponse(f"/admin/spaces/{space_id}?msg=created", status_code=303)


@router.get("/admin/spaces/{space_id}")
def admin_space_page(request: Request, space_id: int):
    with db(request) as conn:
        actor = require_user(request, conn)
        payload = space_admin(conn, actor, space_id)
        payload["mode"] = policy(conn, space_id)
    return render(request, "admin_space.html", payload)


@router.post("/admin/spaces/{space_id}/grants")
def admin_grant(
    request: Request,
    space_id: int,
    csrf_token: str = Form(""),
    user_id: str = Form(""),
    can_view: str | None = Form(None),
    can_download: str | None = Form(None),
    can_submit: str | None = Form(None),
    can_maintain: str | None = Form(None),
):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        actor = require_user(request, conn)
        upsert_grant(
            conn,
            actor,
            space_id,
            parse_int(user_id) or 0,
            can_view=flag(can_view),
            can_download=flag(can_download),
            can_submit=flag(can_submit),
            can_maintain=flag(can_maintain),
            now=current_time(request),
        )
    return RedirectResponse(f"/admin/spaces/{space_id}?msg=granted", status_code=303)


@router.post("/admin/spaces/{space_id}/grants/{user_id}/remove")
def admin_remove(request: Request, space_id: int, user_id: int, csrf_token: str = Form("")):
    ensure_csrf(request, csrf_token)
    with db(request) as conn:
        actor = require_user(request, conn)
        remove_member(conn, actor, space_id, user_id, current_time(request))
    return RedirectResponse(f"/admin/spaces/{space_id}?msg=removed", status_code=303)


@router.get("/admin/library")
def library(request: Request, q: str = ""):
    with db(request) as conn:
        user = require_user(request, conn)
        rows = admin_library(conn, user, q)
    return render(request, "admin_library.html", {"query": q, "items": rows})


@router.get("/admin/audit")
def audit(request: Request, item_id: str = "", action: str = ""):
    with db(request) as conn:
        user = require_user(request, conn)
        rows = audit_page(
            conn,
            user,
            now=current_time(request),
            retention_days=request.app.state.settings.audit_retention_days,
            item_id=parse_int(item_id),
            action=action or None,
        )
    return render(
        request,
        "admin_audit.html",
        {
            "rows": present_audit(rows),
            "item_id": item_id,
            "action": action,
            "actions": ACTION_LABEL,
        },
    )


def apply_cookie(request: Request, response):
    settings: Settings = request.app.state.settings
    if request.state.set_session:
        response.set_cookie(
            COOKIE,
            request.state.set_session,
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
            max_age=settings.session_seconds,
            path="/",
        )
        return
    if request.state.issue_anon:
        response.set_cookie(
            COOKIE,
            dump_session(settings, {"csrf": request.state.csrf}),
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
            max_age=settings.session_seconds,
            path="/",
        )
        return
    if request.state.clear_session:
        response.delete_cookie(COOKIE, path="/")


def install_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def session_middleware(request: Request, call_next):
        settings: Settings = request.app.state.settings
        request.state.user = None
        request.state.csrf = None
        request.state.session_version = None
        request.state.session_revoked = False
        request.state.clear_session = False
        request.state.issue_anon = False
        request.state.set_session = None
        token = request.cookies.get(COOKIE)
        data = load_session(settings, token) if token else None
        if token and data is None:
            request.state.clear_session = True
        if data and isinstance(data.get("csrf"), str):
            request.state.csrf = data["csrf"]
        if data and "uid" in data:
            try:
                user_id = int(data["uid"])
                version = int(data.get("ver") or 0)
            except (TypeError, ValueError):
                user_id = 0
                version = 0
            request.state.session_version = version
            with locked_connection(settings.db_path, request.app.state.db_lock) as conn:
                user = reload_session_user(conn, user_id, version)
                stamp = int(current_time(request).timestamp())
                key = hashlib.sha256((request.state.csrf or "").encode()).hexdigest()
                session = conn.execute(
                    "SELECT touched FROM sessions WHERE token_hash=? AND user_id=?", (key, user_id)
                ).fetchone()
                if session is None or stamp - session["touched"] > 1800:
                    user = None
                elif stamp - session["touched"] >= 60:
                    conn.execute("UPDATE sessions SET touched=? WHERE token_hash=?", (stamp, key))
            if user is None:
                request.state.session_revoked = True
                request.state.user = None
                request.state.clear_session = True
                request.state.csrf = new_csrf()
                request.state.issue_anon = True
            else:
                request.state.user = user
        if not request.state.csrf:
            request.state.csrf = new_csrf()
            request.state.issue_anon = True
        if request.method == "POST" and (request.url.path in ("/submit", "/batch") or request.url.path.endswith("/new-version")) and not request.state.user:
            return RedirectResponse("/login", status_code=303)
        if request.method == "POST":
            length = request.headers.get("content-length", "")
            if not length.isdigit() or int(length) > settings.max_upload_bytes + 1024**2:
                return PlainTextResponse("请求过大或缺少长度", status_code=413)
        response = await call_next(request)
        apply_cookie(request, response)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        response.headers["Cache-Control"] = "private, no-store"
        return response


def install_exceptions(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError):
        return render(request, "error.html", {"message": exc.message}, status=exc.status)

    @app.exception_handler(RedirectLogin)
    async def handle_redirect(request: Request, exc: RedirectLogin):
        return RedirectResponse("/login", status_code=303)


def install(app: FastAPI) -> None:
    templates = Jinja2Templates(directory=str(app.state.template_dir))
    templates.env.filters["fmt_time"] = fmt_time
    templates.env.globals["status_label"] = lambda value: STATUS_LABEL.get(value, value)
    templates.env.globals["kind_label"] = lambda value: KIND_LABEL.get(value, value)
    templates.env.globals["action_label"] = lambda value: ACTION_LABEL.get(value, value)
    templates.env.globals["type_label"] = lambda value: ITEM_TYPE_LABEL.get(value, value)
    templates.env.globals["result_label"] = lambda value: RESULT_LABEL.get(value, value)
    templates.env.globals["item_types"] = ITEM_TYPES
    app.state.templates = templates
    install_middleware(app)
    install_exceptions(app)
    from app.enterprise import enterprise
    app.include_router(enterprise)
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=str(app.state.static_dir)), name="static")
