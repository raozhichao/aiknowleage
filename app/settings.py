from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    db_path: Path | str
    files_dir: Path
    secret_key: str
    max_upload_bytes: int = 100 * 1024 * 1024
    audit_retention_days: int = 30
    password_iterations: int = 100_000
    session_seconds: int = 8 * 3600
    cookie_secure: bool = False

    @classmethod
    def from_env(cls) -> Settings:
        if os.getenv("KB_PRODUCTION") == "1":
            if os.getenv("KB_COOKIE_SECURE") != "1" or not os.getenv("KB_SCANNER"):
                raise RuntimeError("Production requires secure cookies and an upload scanner")
            if len(os.getenv("KB_SECRET", "")) < 32:
                raise RuntimeError("Set a production secret of at least 32 random characters")
        data = Path(os.environ.get("KB_DATA", Path.cwd() / "data"))
        data.mkdir(parents=True, exist_ok=True)
        secret = os.environ.get("KB_SECRET")
        if not secret:
            secret_path = data / "secret.key"
            if secret_path.exists():
                secret = secret_path.read_text(encoding="utf-8").strip()
            else:
                secret = secrets.token_hex(32)
                secret_path.write_text(secret, encoding="utf-8")
        local = data / "deployment.json"
        config = {}
        if local.exists() and not os.getenv("KB_DB") and not os.getenv("KB_POSTGRES"):
            import json
            config = json.loads(local.read_text(encoding="utf-8"))
        return cls(
            db_path=os.environ.get("KB_POSTGRES") or config.get("database") or Path(os.environ.get("KB_DB", data / "kb.sqlite")),
            files_dir=Path(os.environ.get("KB_FILES", config.get("files", data / "files"))),
            secret_key=secret,
            max_upload_bytes=int(os.environ.get("KB_MAX_UPLOAD", str(100 * 1024 * 1024))),
            audit_retention_days=int(os.environ.get("KB_AUDIT_DAYS", "365")),
            password_iterations=int(os.environ.get("KB_PASSWORD_ITERATIONS", "100000")),
            cookie_secure=os.environ.get("KB_COOKIE_SECURE", "") == "1",
        )
