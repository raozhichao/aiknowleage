from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import locked_connection
from app.main import create_app
from app.services import create_user
from app.settings import Settings

ADMIN_PASSWORD = "Admin-pass-1"
DEMO_PASSWORD = "Demo-pass-1"


def make_settings(tmp_path, max_upload_bytes: int = 100 * 1024 * 1024) -> Settings:
    return Settings(
        db_path=tmp_path / "kb.sqlite",
        files_dir=tmp_path / "files",
        secret_key="test-secret-key-not-for-production",
        max_upload_bytes=max_upload_bytes,
        audit_retention_days=30,
        password_iterations=500,
    )


@pytest.fixture()
def app(tmp_path):
    return create_app(make_settings(tmp_path))


def bootstrap_admin(app) -> None:
    now = datetime.now(timezone.utc)
    with locked_connection(app.state.settings.db_path, app.state.db_lock) as conn:
        create_user(
            conn,
            app.state.settings,
            actor=None,
            username="admin",
            display_name="系统管理员",
            password=ADMIN_PASSWORD,
            is_admin=True,
            now=now,
        )


@pytest.fixture()
def admin(app):
    bootstrap_admin(app)
    with TestClient(app) as client:
        login(client, "admin", ADMIN_PASSWORD)
        yield client


@pytest.fixture()
def small_app(tmp_path):
    return create_app(make_settings(tmp_path / "small", max_upload_bytes=32))


def csrf(html: str) -> str:
    import re

    match = re.search(r'name="csrf_token" value="([^"]+)"', html) or re.search(
        r'<meta name="csrf-token" content="([^"]+)"', html
    )
    if not match:
        raise AssertionError(html[:800])
    return match.group(1)


def login(client: TestClient, username: str, password: str) -> TestClient:
    page = client.get("/login")
    assert page.status_code == 200, page.text
    response = client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": csrf(page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    return client


def post(client: TestClient, path: str, data: dict, files=None, page: str = "/"):
    source = client.get(page)
    assert source.status_code == 200, source.text[:800]
    payload = {**data, "csrf_token": csrf(source.text)}
    kwargs = {"data": payload, "follow_redirects": False}
    if files is not None:
        kwargs["files"] = files
    return client.post(path, **kwargs)


@contextmanager
def logged_in(app, username: str, password: str = DEMO_PASSWORD):
    with TestClient(app) as client:
        login(client, username, password)
        yield client
