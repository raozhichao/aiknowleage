
from tests.conftest import logged_in, post
from tests.support import approve, create_account, create_space, submit_file, unpublish
from app.ops import backup, restore, snapshot, check_files
from dataclasses import replace


def test_workflow_and_archive(app, admin):
    space = create_space(admin, "Assembly")
    create_account(admin, "second", "B", is_admin=True)
    config = {"action": "policy", "space": space, "mode": "admin"}
    assert post(admin, "/admin/operations", config).status_code == 303
    item, version = submit_file(admin, space, "markdown", "First", b"one", "first.md")
    approve(admin, version)
    for number in (2, 3):
        response = post(admin, f"/items/{item}/new-version",
                        {"title": f"Rev{number}", "source_version_id": version, "reason": "update"})
        assert response.status_code == 303
    approve(admin, version + 2)
    assert post(admin, f"/review/{version + 1}/approve", {}).status_code == 409
    assert "Rev3" in admin.get(f"/items/{item}").text
    unpublish(admin, item)
    assert post(admin, f"/review/{version + 1}/approve", {}).status_code == 409
    assert "作废归档" in admin.get(f"/items/{item}/versions/{version + 2}").text
    config["mode"] = "dual"
    post(admin, "/admin/operations", config)
    create_account(admin, "third", "C", is_admin=True)
    item, version = submit_file(admin, space, "markdown", "Dual", b"text", "dual.md")
    with logged_in(app, "second") as second, logged_in(app, "third") as third:
        approve(second, version)
        assert post(second, f"/review/{version}/approve", {}).status_code == 409
        assert 'data-status="pending"' in admin.get(f"/items/{item}").text
        approve(third, version)
        assert 'data-status="published"' in admin.get(f"/items/{item}").text


def test_organization_and_batch(app, admin):
    space = create_space(admin, "Quality")
    account = create_account(admin, "member", "M")
    for payload in (
        {"action": "team", "name": "A", "department": "QA"},
        {"action": "role", "name": "Editor", "rights": ["submit"]},
        {"action": "join", "team": 1, "account": account},
        {"action": "assign", "team": 1, "role": 1, "space": space},
    ):
        assert post(admin, "/admin/operations", payload).status_code == 303
    assert "Editor" in admin.get("/admin/operations").text
    with logged_in(app, "member") as member:
        assert member.get("/admin/operations").status_code == 403
        assert "Quality" in member.get("/submit").text
        data = {"space_id": space, "folder": "A/B"}
        files = [("files", ("one.md", b"one")), ("files", ("bad.pdf", b"bad"))]
        assert post(member, "/batch", data, files=files).status_code == 400
        assert not list(app.state.settings.files_dir.iterdir())
        files[1] = ("files", ("two.md", b"two"))
        assert post(member, "/batch", data, files=files).status_code == 303
        approve(admin, 1)
        assert "<summary>B</summary>" in member.get(f"/spaces/{space}").text
        post(admin, "/admin/operations", {"action": "leave", "team": 1, "account": account})
        assert member.get(f"/spaces/{space}").status_code == 404


def test_recovery_and_integrity(app, admin, tmp_path):
    space = create_space(admin, "Store")
    submit_file(admin, space, "markdown", "Store", b"data", "store.md")
    settings = app.state.settings
    target = replace(settings, db_path=tmp_path/"clone.db", files_dir=tmp_path/"clone")
    restore(backup(settings, tmp_path/"backup"), target.db_path, target.files_dir)
    check_files(snapshot(target), target.files_dir)
    next(settings.files_dir.iterdir()).write_bytes(b"edit")
    assert post(admin, "/review/1/approve", {}).status_code == 409


def test_login_limit(app, admin):
    from fastapi.testclient import TestClient
    with TestClient(app) as client:
        for index in range(6):
            response = post(client, "/login", {"username":"admin","password":"invalid"}, page="/login")
            assert response.status_code == (429 if index == 5 else 401)


def test_paging_and_not_before(app, admin):
    from app.db import locked_connection
    from app.services import approve_version, submit_new_item
    from app.security import user_from_row
    space = create_space(admin, "Press")
    post(admin, "/admin/operations", {"action": "policy", "space": space, "mode": "admin"})
    with locked_connection(app.state.settings.db_path, app.state.db_lock) as conn:
        actor = user_from_row(conn.execute("SELECT * FROM users WHERE username='admin'").fetchone())
        for index in range(52):
            item, version = submit_new_item(
                conn, app.state.settings, actor, space_id=space, item_type="markdown",
                title=f"Doc {index:02d}", file_bytes=b"data", filename="file.md", github_url=None,
                summary="", tags_raw="", now=app.state.now(), effective="2099-12-31" if index == 51 else "")
            if index < 51:
                approve_version(conn, actor, version, app.state.now())
    assert post(admin, f"/review/{version}/approve", {}).status_code == 409
    first = admin.get("/search", params={"q":"Doc", "space_id":space})
    second = admin.get("/search", params={"q":"Doc", "space_id":space, "page":2})
    assert "下一页" in first.text and "Doc 00" not in first.text
    assert "上一页" in second.text and "Doc 00" in second.text
    assert "Doc 51" not in first.text
