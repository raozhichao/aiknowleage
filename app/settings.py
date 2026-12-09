from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    db_path: Path
    files_dir: Path
    secret_key: str
    max_upload_bytes: int = 100 * 1024 * 1024
    audit_retention_days: int = 30
    password_iterations: int = 100_000
    session_seconds: int = 14 * 24 * 3600
    cookie_secure: bool = False

    @classmethod
    def from_env(cls) -> Settings:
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
        return cls(
            db_path=Path(os.environ.get("KB_DB", data / "kb.sqlite")),
            files_dir=Path(os.environ.get("KB_FILES", data / "files")),
            secret_key=secret,
            max_upload_bytes=int(os.environ.get("KB_MAX_UPLOAD", str(100 * 1024 * 1024))),
            audit_retention_days=int(os.environ.get("KB_AUDIT_DAYS", "30")),
            password_iterations=int(os.environ.get("KB_PASSWORD_ITERATIONS", "100000")),
            cookie_secure=os.environ.get("KB_COOKIE_SECURE", "") == "1",
        )
