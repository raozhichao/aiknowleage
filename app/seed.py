"""Demo accounts and acceptance-scenario materials.

Run from the repository root: python -m app.seed
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.db import init_db, locked_connection
from app.samples import docx_bytes, fixture_bytes, markdown_bytes, pdf_bytes, stl_bytes
from app.services import (
    approve_version,
    create_space,
    create_user,
    ensure_training_space,
    set_account_active,
    submit_new_item,
    submit_version,
    unpublish_item,
    upsert_grant,
)
from app.settings import Settings

DEMO_PASSWORD = "Demo-pass-1"
ADMIN_PASSWORD = "Admin-pass-1"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def seed_database(settings: Settings, now: datetime | None = None) -> bool:
    now = now or _now()
    init_db(settings.db_path)
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    from threading import Lock

    lock = Lock()
    with locked_connection(settings.db_path, lock) as conn:
        ensure_training_space(conn, now)
        if conn.execute("SELECT 1 FROM users WHERE username = 'admin'").fetchone():
            return False
        admin = create_user(
            conn,
            settings,
            actor=None,
            username="admin",
            display_name="系统管理员",
            password=ADMIN_PASSWORD,
            is_admin=True,
            now=now,
        )

        def add_user(username: str, display_name: str):
            return create_user(
                conn,
                settings,
                actor=admin,
                username=username,
                display_name=display_name,
                password=DEMO_PASSWORD,
                is_admin=False,
                now=now,
            )

        zhang = add_user("zhang.jia", "张甲")
        li = add_user("li.yi", "李乙")
        wang = add_user("wang.dl", "王下载")
        zhao = add_user("zhao.tg", "赵投稿")
        qian = add_user("qian.wh", "钱维护")
        sun = add_user("sun.wh", "孙维护")
        zhou = add_user("zhou.whb", "周外维")
        wu = add_user("wu.px", "吴培训")
        zheng = add_user("zheng.ps", "郑培审")
        stopped = add_user("qian.ting", "钱停")
        set_account_active(conn, admin, stopped.id, False, now)

        project_a = create_space(conn, admin, name="冲压项目A", kind="project", description="冲压产线项目资料。", now=now)
        project_b = create_space(conn, admin, name="焊接项目B", kind="project", description="焊接项目资料。", now=now)
        workshop = create_space(conn, admin, name="冲压车间", kind="department", description="部门空间示例。", now=now)
        training = conn.execute("SELECT id FROM spaces WHERE kind = 'training'").fetchone()["id"]

        def grant(space_id: int, person, **flags):
            upsert_grant(
                conn,
                admin,
                space_id,
                person.id,
                can_view=flags.get("view", False),
                can_download=flags.get("download", False),
                can_submit=flags.get("submit", False),
                can_maintain=flags.get("maintain", False),
                now=now,
            )

        grant(project_a, zhang, view=True)
        grant(project_b, zhang, view=True, download=True)
        grant(project_a, wang, view=True, download=True)
        grant(project_a, zhao, view=True, submit=True)
        grant(project_b, zhao, view=True, submit=True)
        grant(workshop, zhao, view=True, submit=True)
        grant(project_a, qian, view=True, download=True, maintain=True)
        grant(workshop, qian, view=True, maintain=True)
        grant(project_a, sun, view=True, maintain=True)
        grant(project_b, zhou, view=True, maintain=True)
        grant(training, wu, submit=True)
        grant(training, zheng, view=True, maintain=True)
        _ = li

        def publish(space_id, submitter, reviewer, item_type, title, summary, tags, filename=None, data=None, github_url=None):
            item_id, version_id = submit_new_item(
                conn,
                settings,
                submitter,
                space_id=space_id,
                item_type=item_type,
                title=title,
                summary=summary,
                tags_raw=tags,
                file_bytes=data,
                filename=filename,
                github_url=github_url,
                now=now,
            )
            approve_version(conn, reviewer, version_id, now)
            return item_id, version_id

        publish(
            project_a,
            zhao,
            qian,
            "markdown",
            "压机安全操作手册",
            "开机前点检。",
            "安全 压机",
            "safety-handbook.md",
            markdown_bytes("# 压机安全操作手册\n\n开机前确认防护门关闭。\n"),
        )
        publish(project_a, zhao, qian, "pdf", "模具维护规程", "模具保养周期。", "模具", "mold.pdf", pdf_bytes("PDFPREVIEW"))
        publish(
            project_a,
            zhao,
            qian,
            "word",
            "焊接作业指导",
            "焊接前确认接地。",
            "焊接",
            "weld.docx",
            docx_bytes("焊接作业指导：先确认接地。"),
        )
        publish(project_a, zhao, qian, "video", "换模操作视频", "换模步骤录像，按原文件播放。", "换模", "changeover.mp4", fixture_bytes("sample.mp4"))
        publish(project_a, zhao, qian, "image", "工装照片", "夹具外观。", "工装", "fixture.jpg", fixture_bytes("sample.jpg"))
        publish(project_a, zhao, qian, "image", "线体布局图", "产线平面。", "布局", "layout.png", fixture_bytes("sample.png"))
        publish(project_a, zhao, qian, "model3d", "夹具三维模型", "仅授权下载，不能在线打开模型。", "夹具 三维", "fixture.stl", stl_bytes("KBMODEL"))
        publish(
            project_a,
            zhao,
            qian,
            "github",
            "压机控制程序",
            "仅登记链接，不复制代码。",
            "控制",
            github_url="https://github.com/example/press-control",
        )
        publish(
            project_a,
            zhao,
            qian,
            "markdown",
            "点检记录摘要",
            "例行点检。",
            "点检",
            "notes-body.md",
            markdown_bytes("仅正文出现的句子XYZ。检索不应该命中这一句。\n"),
        )
        card_id, _card_v1 = publish(
            project_a,
            zhao,
            qian,
            "markdown",
            "工艺参数卡（现行）",
            "当前已发布版本。",
            "工艺",
            "params-v1.md",
            markdown_bytes("现行参数：压力 120。\n"),
        )
        submit_version(
            conn,
            settings,
            zhao,
            item_id=card_id,
            title="工艺参数卡（待审修订）",
            summary="待审，普通员工仍应看到现行版。",
            tags_raw="工艺",
            file_bytes=markdown_bytes("待审参数：压力 140。\n"),
            filename="params-v2.md",
            github_url=None,
            source_version_id=None,
            now=now,
        )
        submit_new_item(
            conn,
            settings,
            zhao,
            space_id=project_a,
            item_type="markdown",
            title="试制报告草稿",
            summary="尚未审核。",
            tags_raw="试制",
            file_bytes=markdown_bytes("这是未发布草稿。\n"),
            filename="draft.md",
            github_url=None,
            now=now,
        )
        retired_id, _retired_version = publish(
            project_a,
            zhao,
            qian,
            "markdown",
            "已下架的旧规程",
            "下架后普通员工不可见。",
            "规程",
            "retired.md",
            markdown_bytes("旧规程正文。\n"),
        )
        unpublish_item(conn, qian, retired_id, now)
        publish(
            project_b,
            zhao,
            zhou,
            "markdown",
            "项目B周报",
            "张甲被移出项目A后仍可查看。",
            "周报",
            "weekly-b.md",
            markdown_bytes("项目B本周进度。\n"),
        )
        publish(
            training,
            wu,
            zheng,
            "markdown",
            "新员工入职培训",
            "全体在职员工可查看，默认不能下载。",
            "入职",
            "onboarding.md",
            markdown_bytes("# 入职培训\n\n本页只对在职员工开放查看。\n"),
        )
        publish(
            workshop,
            zhao,
            qian,
            "markdown",
            "车间点名表说明",
            "部门空间示例。",
            "车间",
            "workshop.md",
            markdown_bytes("部门资料示例。\n"),
        )
    return True


def main() -> None:
    created = seed_database(Settings.from_env())
    if created:
        print("Seeded demo data.")
    else:
        print("Demo data already exists.")
    print(f"Admin: admin / {ADMIN_PASSWORD}")
    print(f"Employees: Demo-pass-1 (zhang.jia, li.yi, wang.dl, zhao.tg, qian.wh, sun.wh, zhou.whb, wu.px, zheng.ps)")
    print("Disabled: qian.ting")


if __name__ == "__main__":
    main()
