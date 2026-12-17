import os
from pathlib import Path

from app.security import verify_password
from app.services import create_user


def demo_password(stored):
    return any(verify_password(value, stored) for value in ("Admin-pass-1", "Demo-pass-1"))


def initialize(conn, settings, now):
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        return
    password = Path(os.environ["KB_ADMIN_FILE"]).read_text(encoding="utf-8").strip()
    create_user(conn, settings, actor=None, username="admin", display_name="系统管理员",
                password=password, is_admin=True, now=now)
