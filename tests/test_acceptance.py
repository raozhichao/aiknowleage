from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.auditlog import write_audit
from app.db import locked_connection
from app.main import create_app
from app.samples import docx_bytes, fixture_bytes, markdown_bytes, pdf_bytes, stl_bytes
from app.seed import DEMO_PASSWORD, seed_database
from app.settings import Settings
from tests.conftest import ADMIN_PASSWORD, bootstrap_admin, logged_in, make_settings
from tests.support import (
    approve,
    audit_rows,
    create_account,
    create_space,
    grant,
    reject,
    remove_member,
    results_html,
    space_id_by_name,
    submit_file,
    submit_github,
    total_of,
    unpublish,
    version_id_of,
)


def _ids(admin, username: str):
    from tests.support import user_id

    return user_id(admin, username)


def test_no_self_signup_or_public_docs(app):
    with TestClient(app) as client:
        assert client.post("/register", data={"username": "a", "password": "password1"}).status_code == 404
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/healthz").status_code == 200
        assert "download" not in Path("app/static/preview.js").read_text(encoding="utf-8")


class TestAC01:
    def test_active_employee_sees_only_authorized_spaces(self, app, admin):
        project = create_space(admin, "项目A")
        create_space(admin, "机密项目")
        create_account(admin, "zhang.jia", "张甲")
        grant(admin, project, _ids(admin, "zhang.jia"), can_view=True)
        with logged_in(app, "zhang.jia") as employee:
            home = employee.get("/")
            assert home.status_code == 200
            assert 'data-space-name="项目A"' in home.text
            assert 'data-space-name="全员培训区"' in home.text
            assert "机密项目" not in home.text

    def test_disabled_account_cannot_login_and_existing_session_fails_next_request(self, app, admin):
        create_account(admin, "ting.yong", "停用员工")
        user = _ids(admin, "ting.yong")
        with logged_in(app, "ting.yong") as employee:
            assert employee.get("/").status_code == 200
            response = post_disable(admin, user)
            assert response.status_code == 303
            denied = employee.get("/")
            assert denied.status_code == 401
            assert "会话已失效" in denied.text
        with TestClient(app) as fresh:
            page = fresh.get("/login")
            failed = fresh.post(
                "/login",
                data={
                    "username": "ting.yong",
                    "password": DEMO_PASSWORD,
                    "csrf_token": re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1),
                },
            )
            assert failed.status_code == 401
            assert "账号已停用" in failed.text


class TestAC02:
    def test_view_without_download_and_non_member_blocked_on_every_path(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhang.jia", "张甲")
        create_account(admin, "li.yi", "李乙")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        grant(admin, space, _ids(admin, "zhang.jia"), can_view=True)
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        body = markdown_bytes("# 预览正文\n\n只有查看权的人可以读到这段。\n")
        with logged_in(app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(
                submitter, space, "markdown", "压力表说明", body, "gauge.md", summary="表计说明独有句子", tags="压力"
            )
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        with logged_in(app, "zhang.jia") as viewer:
            found = viewer.get("/search", params={"q": "压力表说明"})
            assert total_of(found.text) == 1
            assert "压力表说明" in results_html(found.text)
            page = viewer.get(f"/items/{item_id}")
            assert page.status_code == 200
            assert "只有查看权的人可以读到这段" in page.text
            assert "data-download-url" not in page.text
            preview = viewer.get(f"/items/{item_id}/versions/{version_id}/preview")
            assert preview.status_code == 200
            assert "只有查看权的人可以读到这段" in preview.text
            download = viewer.get(f"/items/{item_id}/versions/{version_id}/download")
            assert download.status_code == 403
            assert "没有原件下载权限" in download.text
            assert "只有查看权的人可以读到这段".encode() not in download.content
        with logged_in(app, "li.yi") as outsider:
            found = outsider.get("/search", params={"q": "压力表说明"})
            assert total_of(found.text) == 0
            assert "表计说明独有句子" not in found.text
            assert "gauge.md" not in found.text
            assert outsider.get(f"/spaces/{space}").status_code == 404
            direct = outsider.get(f"/items/{item_id}")
            assert direct.status_code == 404
            assert "压力表说明" not in direct.text
            assert "表计说明独有句子" not in direct.text
            preview = outsider.get(f"/items/{item_id}/versions/{version_id}/preview")
            assert preview.status_code == 404
            assert "只有查看权的人可以读到这段".encode() not in preview.content
            download = outsider.get(f"/items/{item_id}/versions/{version_id}/download")
            assert download.status_code == 404

    def test_removal_blocks_next_request_and_keeps_other_spaces(self, app, admin):
        space_a = create_space(admin, "项目A")
        space_b = create_space(admin, "项目B")
        create_account(admin, "zhang.jia", "张甲")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        create_account(admin, "zhou.whb", "周外维")
        person = _ids(admin, "zhang.jia")
        grant(admin, space_a, person, can_view=True, can_download=True)
        grant(admin, space_b, person, can_view=True)
        grant(admin, space_a, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space_b, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space_a, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        grant(admin, space_b, _ids(admin, "zhou.whb"), can_view=True, can_maintain=True)
        with logged_in(app, "zhao.tg") as submitter:
            item_a, version_a = submit_file(
                submitter, space_a, "markdown", "项目A机密手册", markdown_bytes("项目A正文MARKER-A\n"), "a.md", summary="只属于A"
            )
            item_b, version_b = submit_file(
                submitter, space_b, "markdown", "项目B周报", markdown_bytes("项目B正文\n"), "b.md", summary="只属于B"
            )
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_a)
        with logged_in(app, "zhou.whb") as maintainer:
            approve(maintainer, version_b)
        with logged_in(app, "zhang.jia") as employee:
            assert total_of(employee.get("/search", params={"q": "项目A机密手册"}).text) == 1
            preview_url = f"/items/{item_a}/versions/{version_a}/preview"
            download_url = f"/items/{item_a}/versions/{version_a}/download"
            assert b"MARKER-A" in employee.get(preview_url).content
            remove_member(admin, space_a, person)
            found = employee.get("/search", params={"q": "项目A机密手册"})
            assert total_of(found.text) == 0
            assert "只属于A" not in found.text
            detail = employee.get(f"/items/{item_a}")
            assert detail.status_code == 404
            assert "项目A机密手册" not in detail.text
            assert b"MARKER-A" not in employee.get(preview_url).content
            assert employee.get(download_url).status_code in {403, 404}
            assert b"MARKER-A" not in employee.get(download_url).content
            other = employee.get(f"/items/{item_b}")
            assert other.status_code == 200
            assert "项目B周报" in other.text

    def test_admin_has_all_space_permissions_without_membership(self, app, admin):
        training = space_id_by_name(admin, "全员培训区")
        space = create_space(admin, "项目A")
        workshop = create_space(admin, "车间", kind="department")
        submit_page = admin.get("/submit")
        assert f'<option value="{training}">全员培训区</option>' in submit_page.text
        assert f'<option value="{space}">项目A</option>' in submit_page.text
        assert f'<option value="{workshop}">车间</option>' in submit_page.text
        create_account(admin, "zhao.tg", "赵投稿")
        grant(admin, space, _ids(admin, "zhao.tg"), can_submit=True, can_view=True)
        with logged_in(app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(
                submitter, space, "markdown", "管理员可见手册", markdown_bytes("管理员预览句子\n"), "admin-read.md"
            )
        assert f'data-version-id="{version_id}"' in admin.get("/review").text
        approve(admin, version_id)
        found = admin.get("/search", params={"q": "管理员可见手册"})
        assert total_of(found.text) == 1
        page = admin.get(f"/items/{item_id}")
        assert page.status_code == 200
        assert "管理员预览句子" in page.text
        assert "data-download-url" in page.text
        preview = admin.get(f"/items/{item_id}/versions/{version_id}/preview")
        assert preview.status_code == 200
        download = admin.get(f"/items/{item_id}/versions/{version_id}/download")
        assert download.status_code == 200
        assert download.content == markdown_bytes("管理员预览句子\n")

        own_item, own_version = submit_file(
            admin, training, "markdown", "管理员培训资料", markdown_bytes("培训资料\n"), "training.md"
        )
        assert 'data-status="pending"' in admin.get(f"/items/{own_item}/versions/{own_version}").text
        assert post_raw(admin, f"/review/{own_version}/approve", {}).status_code == 403
        assert admin.get(f"/items/{item_id}/new-version").status_code == 200

    def test_training_zone_is_view_only_by_default(self, app, admin):
        training = space_id_by_name(admin, "全员培训区")
        create_account(admin, "li.yi", "李乙")
        create_account(admin, "wu.px", "吴培训")
        create_account(admin, "zheng.ps", "郑培审")
        grant(admin, training, _ids(admin, "wu.px"), can_submit=True)
        grant(admin, training, _ids(admin, "zheng.ps"), can_maintain=True)
        with logged_in(app, "wu.px") as trainer:
            item_id, version_id = submit_file(
                trainer, training, "markdown", "入职培训", markdown_bytes("培训正文可查看\n"), "train.md"
            )
        with logged_in(app, "zheng.ps") as reviewer:
            approve(reviewer, version_id)
        with logged_in(app, "li.yi") as employee:
            found = employee.get("/search", params={"q": "入职培训"})
            assert total_of(found.text) == 1
            assert employee.get(f"/items/{item_id}/versions/{version_id}/preview").status_code == 200
            assert employee.get(f"/items/{item_id}/versions/{version_id}/download").status_code == 403
            denied = post_raw(employee, "/submit", {"space_id": str(training), "item_type": "markdown", "title": "越权培训投稿", "summary": "", "tags": "", "github_url": ""}, files={"file": ("x.md", b"nope\n", "text/markdown")})
            assert denied.status_code == 403
        with logged_in(app, "wu.px") as trainer:
            assert "越权培训投稿" not in trainer.get("/me/submissions").text
        with logged_in(app, "li.yi") as employee:
            denied_review = post_raw(employee, f"/review/{version_id}/approve", {})
            assert denied_review.status_code in {403, 404}
        with logged_in(app, "zheng.ps") as reviewer:
            assert 'data-status="published"' in reviewer.get(f"/items/{item_id}/versions/{version_id}").text


class TestAC03:
    def test_pending_hidden_until_approval_then_visible_immediately(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        create_account(admin, "zhang.jia", "张甲")
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        grant(admin, space, _ids(admin, "zhang.jia"), can_view=True)
        with logged_in(app, "zhao.tg") as submitter:
            _item, version_id = submit_file(submitter, space, "markdown", "待发布夹具说明", markdown_bytes("稍后可见\n"), "later.md")
        with logged_in(app, "zhang.jia") as viewer:
            assert total_of(viewer.get("/search", params={"q": "待发布夹具说明"}).text) == 0
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        with logged_in(app, "zhang.jia") as viewer:
            found = viewer.get("/search", params={"q": "待发布夹具说明"})
            assert total_of(found.text) == 1

    def test_rejection_reason_resubmit_and_foreign_maintainer_cannot_approve(self, app, admin):
        space_a = create_space(admin, "项目A")
        space_b = create_space(admin, "项目B")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        create_account(admin, "zhou.whb", "周外维")
        create_account(admin, "zhang.jia", "张甲")
        grant(admin, space_a, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space_a, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        grant(admin, space_b, _ids(admin, "zhou.whb"), can_view=True, can_maintain=True)
        grant(admin, space_a, _ids(admin, "zhang.jia"), can_view=True)
        with logged_in(app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(submitter, space_a, "markdown", "被驳回的工艺单", markdown_bytes("初稿\n"), "rej.md")
        with logged_in(app, "zhou.whb") as outsider:
            denied = post_raw(outsider, f"/review/{version_id}/approve", {})
            assert denied.status_code in {403, 404}
        with logged_in(app, "zhao.tg") as submitter:
            own = submitter.get("/me/submissions")
            assert f'data-version-id="{version_id}" data-status="pending"' in own.text
        with logged_in(app, "qian.wh") as maintainer:
            reject(maintainer, version_id, "缺少扭矩数值")
        with logged_in(app, "zhao.tg") as submitter:
            own = submitter.get("/me/submissions")
            assert "缺少扭矩数值" in own.text
            assert f'data-version-id="{version_id}" data-status="rejected"' in own.text
            resubmit = post_raw(
                submitter,
                f"/items/{item_id}/new-version",
                {"title": "被驳回的工艺单", "summary": "已补充", "tags": "工艺", "github_url": "", "source_version_id": str(version_id)},
                files={"file": ("rej2.md", markdown_bytes("补充扭矩\n"), "text/markdown")},
            )
            assert resubmit.status_code == 303
        with logged_in(app, "zhang.jia") as viewer:
            assert total_of(viewer.get("/search", params={"q": "被驳回的工艺单"}).text) == 0
            hidden = viewer.get(f"/items/{item_id}")
            assert hidden.status_code == 404
            assert "缺少扭矩数值" not in hidden.text
            assert "被驳回的工艺单" not in hidden.text

    def test_unpublish_hides_content_and_keeps_audit(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        create_account(admin, "zhang.jia", "张甲")
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        grant(admin, space, _ids(admin, "zhang.jia"), can_view=True)
        with logged_in(app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(submitter, space, "markdown", "即将下架规程", markdown_bytes("下架前正文\n"), "old.md")
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        unpublish(admin, item_id)
        with logged_in(app, "zhang.jia") as viewer:
            assert total_of(viewer.get("/search", params={"q": "即将下架规程"}).text) == 0
            direct = viewer.get(f"/items/{item_id}")
            assert direct.status_code == 404
            assert "下架前正文" not in direct.text
            old = viewer.get(f"/items/{item_id}/versions/{version_id}/preview")
            assert old.status_code == 404
            assert "下架前正文".encode() not in old.content
        audit = admin.get("/admin/audit", params={"item_id": str(item_id)})
        assert audit.status_code == 200
        assert 'data-action="approve"' in audit.text
        assert 'data-action="unpublish"' in audit.text
        assert 'data-old-status="published"' in audit.text
        assert 'data-new-status="unpublished"' in audit.text
        library = admin.get("/admin/library", params={"q": "即将下架规程"})
        assert 'data-status="unpublished"' in library.text
        kept = admin.get(f"/items/{item_id}/versions/{version_id}")
        assert kept.status_code == 200
        assert "下架前正文" in kept.text
        assert admin.get(f"/items/{item_id}/versions/{version_id}/download").status_code == 403

    def test_maintainer_cannot_approve_own_submission(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "qian.wh", "钱维护")
        create_account(admin, "sun.wh", "孙维护")
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_submit=True, can_maintain=True)
        grant(admin, space, _ids(admin, "sun.wh"), can_view=True, can_maintain=True)
        with logged_in(app, "qian.wh") as owner:
            _item, version_id = submit_file(owner, space, "markdown", "自审条目", markdown_bytes("自己写的\n"), "own.md")
            denied = post_raw(owner, f"/review/{version_id}/approve", {})
            assert denied.status_code == 403
            assert "不能审批自己提交的版本" in denied.text
            assert 'data-status="pending"' in owner.get(f"/items/{_item}/versions/{version_id}").text
        with logged_in(app, "sun.wh") as other:
            approve(other, version_id)


class TestAC04:
    def test_video_playback_does_not_grant_original_until_download_is_granted(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhang.jia", "张甲")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        viewer_id = _ids(admin, "zhang.jia")
        grant(admin, space, viewer_id, can_view=True)
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        video = fixture_bytes("sample.mp4")
        with logged_in(app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(submitter, space, "video", "换模视频", video, "changeover.mp4")
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        with logged_in(app, "zhang.jia") as viewer:
            page = viewer.get(f"/items/{item_id}")
            assert page.status_code == 200
            assert "data-preview-video" in page.text
            assert "data-download-url" not in page.text
            preview = viewer.get(f"/items/{item_id}/versions/{version_id}/preview")
            assert preview.status_code == 200
            assert preview.headers["content-type"].startswith("video/mp4")
            assert "inline" in preview.headers["content-disposition"]
            assert preview.content == video
            denied = viewer.get(f"/items/{item_id}/versions/{version_id}/download")
            assert denied.status_code == 403
            grant(admin, space, viewer_id, can_view=True, can_download=True)
            allowed = viewer.get(f"/items/{item_id}/versions/{version_id}/download")
            assert allowed.status_code == 200
            assert allowed.content == video
            assert "attachment" in allowed.headers["content-disposition"]

    def test_model_is_metadata_only_until_download_is_granted(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhang.jia", "张甲")
        create_account(admin, "wang.dl", "王下载")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        grant(admin, space, _ids(admin, "zhang.jia"), can_view=True)
        grant(admin, space, _ids(admin, "wang.dl"), can_view=True, can_download=True)
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        model = stl_bytes("KBMODEL")
        with logged_in(app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(submitter, space, "model3d", "夹具三维模型", model, "fixture.stl", summary="模型说明")
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        with logged_in(app, "zhang.jia") as viewer:
            page = viewer.get(f"/items/{item_id}")
            assert page.status_code == 200
            assert "模型说明" in page.text
            assert "data-no-preview" in page.text
            assert b"solid KBMODEL" not in page.content
            assert "data-download-url" not in page.text
            preview = viewer.get(f"/items/{item_id}/versions/{version_id}/preview")
            assert preview.status_code == 404
            assert b"solid KBMODEL" not in preview.content
            assert viewer.get(f"/items/{item_id}/versions/{version_id}/download").status_code == 403
        with logged_in(app, "wang.dl") as downloader:
            downloaded = downloader.get(f"/items/{item_id}/versions/{version_id}/download")
            assert downloaded.status_code == 200
            assert downloaded.content == model

    def test_invalid_or_incomplete_upload_creates_no_version_and_keeps_published(self, app, admin, small_app):
        space = create_space(admin, "项目A")
        create_account(admin, "zhao.tg", "赵投稿")
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        with logged_in(app, "zhao.tg") as submitter:
            rejected = post_raw(
                submitter,
                "/submit",
                {"space_id": str(space), "item_type": "word", "title": "旧版Word", "summary": "", "tags": "", "github_url": ""},
                files={"file": ("legacy.doc", b"\xd0\xcf\x11\xe0legacy", "application/msword")},
            )
            assert rejected.status_code == 400
            assert ".doc" in rejected.text
            assert "旧版Word" not in submitter.get("/me/submissions").text
            empty = post_raw(
                submitter,
                "/submit",
                {"space_id": str(space), "item_type": "markdown", "title": "空文件", "summary": "", "tags": "", "github_url": ""},
                files={"file": ("empty.md", b"", "text/markdown")},
            )
            assert empty.status_code == 400
            assert "未创建" in empty.text
            assert "空文件" not in submitter.get("/me/submissions").text
            bad = post_raw(
                submitter,
                "/submit",
                {"space_id": str(space), "item_type": "pdf", "title": "假PDF", "summary": "", "tags": "", "github_url": ""},
                files={"file": ("fake.pdf", b"not-a-pdf", "application/pdf")},
            )
            assert bad.status_code == 400
            assert "假PDF" not in submitter.get("/me/submissions").text

        bootstrap_admin(small_app)
        with TestClient(small_app) as small_admin:
            from tests.conftest import login

            login(small_admin, "admin", ADMIN_PASSWORD)
            small_space = create_space(small_admin, "小文件项目")
            create_account(small_admin, "zhao.tg", "赵投稿")
            create_account(small_admin, "qian.wh", "钱维护")
            grant(small_admin, small_space, _ids(small_admin, "zhao.tg"), can_view=True, can_submit=True)
            grant(small_admin, small_space, _ids(small_admin, "qian.wh"), can_view=True, can_maintain=True)
        with logged_in(small_app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(submitter, small_space, "markdown", "仍在发布的短文", b"ok\n", "short.md")
        with logged_in(small_app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        with logged_in(small_app, "zhao.tg") as submitter:
            failed = post_raw(
                submitter,
                f"/items/{item_id}/new-version",
                {"title": "超限新版本", "summary": "", "tags": "", "github_url": "", "source_version_id": str(version_id)},
                files={"file": ("big.md", b"x" * 100, "text/markdown")},
            )
            assert failed.status_code == 400
            assert "已保留当前已发布版本" in failed.text
            assert "超限新版本" not in submitter.get("/me/submissions").text
        with logged_in(small_app, "qian.wh") as maintainer:
            current = maintainer.get(f"/items/{item_id}")
            assert current.status_code == 200
            assert 'data-status="published"' in current.text
            assert "仍在发布的短文" in current.text

    def test_supported_documents_and_images_preview_without_download(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhang.jia", "张甲")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        grant(admin, space, _ids(admin, "zhang.jia"), can_view=True)
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        samples = [
            ("markdown", "手册条目", markdown_bytes("# 手册\n\n点检必须断电。\n\n<script>alert(1)</script>\n"), "manual.md", "点检必须断电", None),
            ("pdf", "规程条目", pdf_bytes("PDFPREVIEW"), "rule.pdf", b"%PDF", "application/pdf"),
            ("word", "指导条目", docx_bytes("焊接前确认接地"), "guide.docx", "焊接前确认接地", None),
            ("image", "照片条目", fixture_bytes("sample.jpg"), "photo.jpg", b"\xff\xd8\xff", "image/jpeg"),
            ("image", "布局条目", fixture_bytes("sample.png"), "layout.png", b"\x89PNG", "image/png"),
        ]
        published = []
        with logged_in(app, "zhao.tg") as submitter:
            for item_type, title, content, filename, _marker, _media in samples:
                published.append((submit_file(submitter, space, item_type, title, content, filename), _marker, _media))
        with logged_in(app, "qian.wh") as maintainer:
            for (item_id, version_id), _marker, _media in published:
                approve(maintainer, version_id)
                _ = item_id
        with logged_in(app, "zhang.jia") as viewer:
            for (item_id, version_id), marker, media in published:
                page = viewer.get(f"/items/{item_id}")
                assert page.status_code == 200
                assert "data-download-url" not in page.text
                preview = viewer.get(f"/items/{item_id}/versions/{version_id}/preview")
                assert preview.status_code == 200
                if isinstance(marker, bytes):
                    assert preview.content.startswith(marker)
                    assert preview.headers["content-type"].startswith(media)
                else:
                    assert marker in preview.text
                    assert "<script" not in preview.text.lower()
                assert viewer.get(f"/items/{item_id}/versions/{version_id}/download").status_code == 403

    def test_preview_failure_does_not_grant_original(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhang.jia", "张甲")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        grant(admin, space, _ids(admin, "zhang.jia"), can_view=True)
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        with logged_in(app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(submitter, space, "word", "损坏的指导书", docx_bytes("原本可读"), "broken.docx")
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        conn = sqlite3.connect(app.state.settings.db_path)
        storage = conn.execute("SELECT storage_path FROM versions WHERE id = ?", (version_id,)).fetchone()[0]
        conn.close()
        (app.state.settings.files_dir / storage).write_bytes(b"this is not a docx anymore")
        with logged_in(app, "zhang.jia") as viewer:
            page = viewer.get(f"/items/{item_id}")
            assert page.status_code == 200
            assert "预览失败" in page.text
            assert "未因此授予原件下载权限" in page.text
            assert "data-download-url" not in page.text
            preview = viewer.get(f"/items/{item_id}/versions/{version_id}/preview")
            assert preview.status_code == 422
            assert "预览失败" in preview.text
            assert "/download" not in preview.text
            download = viewer.get(f"/items/{item_id}/versions/{version_id}/download")
            assert download.status_code == 403


class TestAC05:
    def test_github_entry_is_link_only(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhang.jia", "张甲")
        create_account(admin, "li.yi", "李乙")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        grant(admin, space, _ids(admin, "zhang.jia"), can_view=True)
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        url = "https://github.com/example/press-control"
        with logged_in(app, "zhao.tg") as submitter:
            before = list(app.state.settings.files_dir.glob("*"))
            item_id, version_id = submit_github(submitter, space, "压机控制程序", url, summary="私有仓库说明", tags="控制")
            after = list(app.state.settings.files_dir.glob("*"))
            assert before == after
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        conn = sqlite3.connect(app.state.settings.db_path)
        stored = conn.execute("SELECT storage_path, github_url FROM versions WHERE id = ?", (version_id,)).fetchone()
        conn.close()
        assert stored[0] is None
        assert stored[1] == url
        with logged_in(app, "zhang.jia") as viewer:
            page = viewer.get(f"/items/{item_id}")
            assert page.status_code == 200
            assert f'data-github-url href="{url}"' in page.text or f'href="{url}"' in page.text
            assert "私有仓库说明" in page.text
            assert "不复制" in page.text or "不复制仓库" in page.text or "只保存链接" in page.text
        with logged_in(app, "li.yi") as outsider:
            found = outsider.get("/search", params={"q": "压机控制程序"})
            assert total_of(found.text) == 0
            assert url not in found.text
            direct = outsider.get(f"/items/{item_id}")
            assert direct.status_code == 404
            assert url not in direct.text
            assert "私有仓库说明" not in direct.text
            assert "压机控制程序" not in direct.text


class TestAC06:
    def test_pending_replacement_keeps_current_until_decision(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhang.jia", "张甲")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        grant(admin, space, _ids(admin, "zhang.jia"), can_view=True)
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_download=True, can_maintain=True)
        with logged_in(app, "zhao.tg") as submitter:
            item_id, v1 = submit_file(submitter, space, "markdown", "工艺参数卡现行", markdown_bytes("现行参数120\n"), "v1.md")
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, v1)
        with logged_in(app, "zhao.tg") as submitter:
            response = post_raw(
                submitter,
                f"/items/{item_id}/new-version",
                {"title": "工艺参数卡待审", "summary": "", "tags": "", "github_url": "", "source_version_id": str(v1)},
                files={"file": ("v2.md", markdown_bytes("待审参数140\n"), "text/markdown")},
            )
            assert response.status_code == 303
            v2 = int(re.search(r"/versions/(\d+)", response.headers["location"]).group(1))
        with logged_in(app, "zhang.jia") as viewer:
            page = viewer.get(f"/items/{item_id}")
            assert "现行参数120" in page.text
            assert "工艺参数卡待审" not in page.text
            assert "待审参数140" not in page.text
        with logged_in(app, "qian.wh") as maintainer:
            reject(maintainer, v2, "参数未评审")
        with logged_in(app, "zhang.jia") as viewer:
            page = viewer.get(f"/items/{item_id}")
            assert "现行参数120" in page.text
            assert "待审参数140" not in page.text
        with logged_in(app, "zhao.tg") as submitter:
            response = post_raw(
                submitter,
                f"/items/{item_id}/new-version",
                {"title": "工艺参数卡新版", "summary": "", "tags": "", "github_url": "", "source_version_id": str(v1)},
                files={"file": ("v3.md", markdown_bytes("新版参数150\n"), "text/markdown")},
            )
            v3 = int(re.search(r"/versions/(\d+)", response.headers["location"]).group(1))
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, v3)
        with logged_in(app, "zhang.jia") as viewer:
            page = viewer.get(f"/items/{item_id}")
            assert "新版参数150" in page.text
            assert "现行参数120" not in page.text
            old = viewer.get(f"/items/{item_id}/versions/{v1}")
            assert old.status_code == 404
            assert "现行参数120" not in old.text
            assert viewer.get(f"/items/{item_id}/history").status_code == 404
        with logged_in(app, "qian.wh") as maintainer:
            history = maintainer.get(f"/items/{item_id}/history")
            assert history.status_code == 200
            assert "工艺参数卡现行" in history.text
            assert "工艺参数卡新版" in history.text
            old = maintainer.get(f"/items/{item_id}/versions/{v1}")
            assert old.status_code == 200
            assert "现行参数120" in old.text
            downloaded = maintainer.get(f"/items/{item_id}/versions/{v1}/download")
            assert downloaded.status_code == 200
            assert "现行参数120".encode() in downloaded.content
        old_admin = admin.get(f"/items/{item_id}/versions/{v1}")
        assert old_admin.status_code == 200
        downloaded = admin.get(f"/items/{item_id}/versions/{v1}/download")
        assert downloaded.status_code == 200
        assert "现行参数120".encode() in downloaded.content


class TestAC07:
    def test_metadata_filters_return_only_visible_published_items(self, app, admin):
        space_a = create_space(admin, "项目A")
        space_b = create_space(admin, "项目B")
        secret = create_space(admin, "机密夹具项目")
        create_account(admin, "zhang.jia", "张甲")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        create_account(admin, "sun.wh", "孙维护")
        grant(admin, space_a, _ids(admin, "zhang.jia"), can_view=True)
        grant(admin, space_b, _ids(admin, "zhang.jia"), can_view=True)
        grant(admin, space_a, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space_b, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, secret, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space_a, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        grant(admin, space_b, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        grant(admin, secret, _ids(admin, "sun.wh"), can_view=True, can_maintain=True)
        with logged_in(app, "zhao.tg") as submitter:
            photo = submit_file(submitter, space_a, "image", "工装照片", fixture_bytes("sample.jpg"), "jig.jpg", tags="夹具图纸")
            pdf = submit_file(submitter, space_a, "pdf", "工装说明", pdf_bytes("JIG"), "jig.pdf", tags="夹具图纸")
            other = submit_file(submitter, space_b, "image", "其他空间工装", fixture_bytes("sample.png"), "other.png", tags="夹具图纸")
            hidden = submit_file(submitter, secret, "model3d", "机密夹具模型", stl_bytes("SECRETMODEL"), "secret.stl", tags="夹具图纸")
            pending = submit_file(submitter, space_a, "video", "夹具待审草稿", fixture_bytes("sample.mp4"), "draft.mp4", tags="夹具图纸")
            body = submit_file(
                submitter,
                space_a,
                "markdown",
                "点检记录摘要",
                markdown_bytes("仅正文关键词ZZZ\n"),
                "notes-body.md",
                summary="例行点检",
                tags="点检",
            )
        with logged_in(app, "qian.wh") as maintainer:
            for item in (photo, pdf, other, body):
                approve(maintainer, item[1])
        with logged_in(app, "sun.wh") as maintainer:
            approve(maintainer, hidden[1])
        with logged_in(app, "zhang.jia") as viewer:
            filtered = viewer.get("/search", params={"q": "夹具图纸", "space_id": str(space_a), "item_type": "image"})
            assert total_of(filtered.text) == 1
            assert "工装照片" in results_html(filtered.text)
            assert "工装说明" not in results_html(filtered.text)
            assert "其他空间工装" not in results_html(filtered.text)
            broad = viewer.get("/search", params={"q": "夹具图纸"})
            assert total_of(broad.text) == 3
            assert "机密夹具模型" not in broad.text
            assert "机密夹具项目" not in broad.text
            assert "夹具待审草稿" not in broad.text
            assert 'value="model3d"' not in broad.text
            assert 'value="video"' not in broad.text
            assert viewer.get("/search", params={"q": "仅正文关键词ZZZ"}).text
            assert total_of(viewer.get("/search", params={"q": "仅正文关键词ZZZ"}).text) == 0
            by_name = viewer.get("/search", params={"q": "notes-body.md"})
            assert total_of(by_name.text) == 1
            assert "点检记录摘要" in results_html(by_name.text)
            _ = pending


class TestAC08:
    def test_approval_audit_is_visible_to_admin_only_and_not_editable(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        create_account(admin, "zhang.jia", "张甲")
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        grant(admin, space, _ids(admin, "zhang.jia"), can_view=True)
        app.state.now = lambda: datetime(2026, 12, 9, 2, 0, tzinfo=timezone.utc)
        with logged_in(app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(submitter, space, "markdown", "审计样本", markdown_bytes("正文\n"), "audit.md")
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        page = admin.get("/admin/audit", params={"item_id": str(item_id)})
        assert page.status_code == 200
        assert 'data-action="approve"' in page.text
        assert 'data-old-status="pending"' in page.text
        assert 'data-new-status="published"' in page.text
        assert 'data-actor="钱维护"' in page.text
        assert 'data-time="2026-12-09T02:00:00Z"' in page.text
        assert "2026-12-09 10:00" in page.text
        with logged_in(app, "zhang.jia") as employee:
            denied = employee.get("/admin/audit", params={"item_id": str(item_id)})
            assert denied.status_code == 403
            assert "data-audit-id" not in denied.text
            before = [tuple(row) for row in audit_rows(app.state.settings.db_path)]
            edit = employee.post(f"/admin/audit/{version_id}", data={"detail": "tamper"})
            assert edit.status_code in {403, 404, 405}
            after = [tuple(row) for row in audit_rows(app.state.settings.db_path)]
            assert before == after

    def test_download_and_revocation_are_audited_without_file_bytes(self, app, admin):
        space = create_space(admin, "项目A")
        create_account(admin, "wang.dl", "王下载")
        create_account(admin, "zhao.tg", "赵投稿")
        create_account(admin, "qian.wh", "钱维护")
        person = _ids(admin, "wang.dl")
        grant(admin, space, person, can_view=True, can_download=True)
        grant(admin, space, _ids(admin, "zhao.tg"), can_view=True, can_submit=True)
        grant(admin, space, _ids(admin, "qian.wh"), can_view=True, can_maintain=True)
        marker = "AUDIT_MUST_NOT_SEE_BYTES_9f3a"
        with logged_in(app, "zhao.tg") as submitter:
            item_id, version_id = submit_file(
                submitter, space, "markdown", "可下载手册", markdown_bytes(f"hello {marker}\n"), "secret-body.md"
            )
        with logged_in(app, "qian.wh") as maintainer:
            approve(maintainer, version_id)
        with logged_in(app, "wang.dl") as employee:
            preview = employee.get(f"/items/{item_id}/versions/{version_id}/preview")
            assert preview.status_code == 200
            downloaded = employee.get(f"/items/{item_id}/versions/{version_id}/download")
            assert downloaded.status_code == 200
            assert marker.encode() in downloaded.content
        remove_member(admin, space, person)
        page = admin.get("/admin/audit")
        assert 'data-action="download_original"' in page.text
        assert 'data-result="success"' in page.text
        assert 'data-action="revoke_membership"' in page.text
        assert marker not in page.text
        blob = Path(app.state.settings.db_path).read_bytes()
        assert marker.encode() not in blob
        with logged_in(app, "wang.dl") as employee:
            assert employee.get("/admin/audit").status_code == 403

    def test_audit_retention_is_thirty_days_from_the_event(self, app, admin):
        base = datetime(2026, 8, 1, tzinfo=timezone.utc)
        app.state.now = lambda: base
        with locked_connection(app.state.settings.db_path, app.state.db_lock) as conn:
            write_audit(
                conn,
                actor_id=None,
                now=base - timedelta(days=30, seconds=1),
                action="disable_account",
                object_type="user",
                object_id="expired-case",
                result="success",
                detail={"user_id": 1},
            )
            write_audit(
                conn,
                actor_id=None,
                now=base - timedelta(days=30),
                action="disable_account",
                object_type="user",
                object_id="boundary-case",
                result="success",
                detail={"user_id": 1},
            )
        page = admin.get("/admin/audit")
        assert page.status_code == 200
        assert "expired-case" not in page.text
        assert "boundary-case" in page.text
        remaining = {row["object_id"] for row in audit_rows(app.state.settings.db_path)}
        assert "expired-case" not in remaining
        assert "boundary-case" in remaining

    def test_password_reset_audit_does_not_store_the_password(self, app, admin):
        create_account(admin, "zhao.tg", "赵投稿")
        secret = "Unique-Secret-99"
        response = post_raw(admin, f"/admin/users/{_ids(admin, 'zhao.tg')}/reset", {"password": secret})
        assert response.status_code == 303
        assert secret not in admin.get("/admin/audit").text
        assert secret.encode() not in Path(app.state.settings.db_path).read_bytes()


def test_seed_covers_manual_acceptance_paths(tmp_path):
    settings = make_settings(tmp_path)
    assert seed_database(settings) is True
    seeded = create_app(settings)
    with TestClient(seeded) as client:
        from tests.conftest import login

        login(client, "zhang.jia", DEMO_PASSWORD)
        home = client.get("/")
        assert 'data-space-name="冲压项目A"' in home.text
        assert 'data-space-name="全员培训区"' in home.text
        assert total_of(client.get("/search", params={"q": "试制报告草稿"}).text) == 0
        assert total_of(client.get("/search", params={"q": "压机安全"}).text) == 1
        current = client.get("/search", params={"q": "工艺参数卡（现行）"})
        assert total_of(current.text) == 1
        assert "待审修订" not in results_html(current.text)
        assert total_of(client.get("/search", params={"q": "仅正文出现的句子XYZ"}).text) == 0
    with TestClient(seeded) as client:
        page = client.get("/login")
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        failed = client.post("/login", data={"username": "qian.ting", "password": DEMO_PASSWORD, "csrf_token": token})
        assert failed.status_code == 401


def post_disable(admin, user_id: int):
    from tests.conftest import post

    return post(admin, f"/admin/users/{user_id}/disable", {})


def post_raw(client, path: str, data: dict, files=None):
    from tests.conftest import post

    return post(client, path, data, files=files)
