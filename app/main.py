from __future__ import annotations

import threading
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI

from app.auditlog import purge_audit
from app.db import init_db, locked_connection
from app.services import ensure_training_space
from app.settings import Settings
from app.web import install
from app.files import baseline


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    init_db(settings.db_path)
    app = FastAPI(title="生产资料库", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.db_lock = threading.Lock()
    app.state.now = lambda: datetime.now(timezone.utc)
    app.state.template_dir = Path(__file__).resolve().parent / "templates"
    app.state.static_dir = Path(__file__).resolve().parent / "static"
    with locked_connection(settings.db_path, app.state.db_lock) as conn:
        if os.getenv("KB_PRODUCTION") == "1":
            from app.security import verify_password
            from app.bootstrap import initialize, demo_password
            initialize(conn, settings, app.state.now())
            for row in conn.execute("SELECT password_hash FROM users WHERE is_active=1").fetchall():
                if demo_password(row["password_hash"]):
                    raise RuntimeError("Disable or reset active demo credentials before production")
        baseline(conn, settings.files_dir)
        ensure_training_space(conn, app.state.now())
        purge_audit(conn, now=app.state.now(), retention_days=settings.audit_retention_days)
    install(app)
    return app


app = create_app()
