from __future__ import annotations

import re
import sqlite3

from tests.conftest import DEMO_PASSWORD, post


def user_id(admin, username: str) -> int:
    page = admin.get("/admin/users")
    match = re.search(rf'data-user-id="(\d+)" data-username="{re.escape(username)}"', page.text)
    assert match, page.text
    return int(match.group(1))


def space_id_by_name(admin, name: str) -> int:
    page = admin.get("/admin/spaces")
    match = re.search(rf'data-space-id="(\d+)" data-space-name="{re.escape(name)}"', page.text)
    assert match, page.text
    return int(match.group(1))


def create_account(admin, username: str, display: str, password: str = DEMO_PASSWORD, is_admin: bool = False) -> int:
    data = {"username": username, "display_name": display, "password": password}
    if is_admin:
        data["is_admin"] = "1"
    response = post(admin, "/admin/users", data, page="/admin/users")
    assert response.status_code == 303, response.text
    return user_id(admin, username)


def create_space(admin, name: str, kind: str = "project") -> int:
    response = post(admin, "/admin/spaces", {"name": name, "kind": kind, "description": ""}, page="/admin/spaces")
    assert response.status_code == 303, response.text
    return space_id_by_name(admin, name)


def grant(admin, space: int, user: int, **flags) -> None:
    data = {"user_id": str(user)}
    for key in ("can_view", "can_download", "can_submit", "can_maintain"):
        if flags.get(key):
            data[key] = "1"
    response = post(admin, f"/admin/spaces/{space}/grants", data, page=f"/admin/spaces/{space}")
    assert response.status_code == 303, response.text


def remove_member(admin, space: int, user: int) -> None:
    response = post(admin, f"/admin/spaces/{space}/grants/{user}/remove", {}, page=f"/admin/spaces/{space}")
    assert response.status_code == 303, response.text


def submit_file(client, space: int, item_type: str, title: str, content: bytes, filename: str, summary: str = "", tags: str = ""):
    response = post(
        client,
        "/submit",
        {
            "space_id": str(space),
            "item_type": item_type,
            "title": title,
            "summary": summary,
            "tags": tags,
            "github_url": "",
        },
        files={"file": (filename, content, "application/octet-stream")},
        page="/submit",
    )
    assert response.status_code == 303, response.text
    match = re.search(r"/items/(\d+)/versions/(\d+)", response.headers["location"])
    assert match, response.headers
    return int(match.group(1)), int(match.group(2))


def submit_github(client, space: int, title: str, url: str, summary: str = "", tags: str = ""):
    response = post(
        client,
        "/submit",
        {
            "space_id": str(space),
            "item_type": "github",
            "title": title,
            "summary": summary,
            "tags": tags,
            "github_url": url,
        },
        page="/submit",
    )
    assert response.status_code == 303, response.text
    match = re.search(r"/items/(\d+)/versions/(\d+)", response.headers["location"])
    assert match, response.headers
    return int(match.group(1)), int(match.group(2))


def approve(client, version_id: int) -> None:
    response = post(client, f"/review/{version_id}/approve", {})
    assert response.status_code == 303, response.text


def reject(client, version_id: int, reason: str) -> None:
    response = post(client, f"/review/{version_id}/reject", {"reason": reason})
    assert response.status_code == 303, response.text


def unpublish(client, item_id: int) -> None:
    response = post(client, f"/items/{item_id}/unpublish", {})
    assert response.status_code == 303, response.text


def total_of(html: str) -> int:
    match = re.search(r'data-total="(\d+)"', html)
    assert match, html
    return int(match.group(1))


def results_html(html: str) -> str:
    match = re.search(r'data-results.*?>(.*)</ul>', html, re.S)
    assert match, html
    return match.group(1)


def version_id_of(html: str) -> int:
    match = re.search(r'data-version-id="(\d+)"', html)
    assert match, html
    return int(match.group(1))


def audit_rows(db_path) -> list[sqlite3.Row]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute("SELECT * FROM audit_logs ORDER BY id").fetchall()
    finally:
        conn.close()
