from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.settings import Settings


@dataclass(frozen=True)
class User:
    id: int
    username: str
    display_name: str
    is_admin: bool
    is_active: bool
    credential_version: int


def user_from_row(row) -> User:
    return User(
        id=row["id"],
        username=row["username"],
        display_name=row["display_name"],
        is_admin=bool(row["is_admin"]),
        is_active=bool(row["is_active"]),
        credential_version=int(row["credential_version"]),
    )


def hash_password(password: str, iterations: int) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, digest_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iterations),
        )
        return secrets.compare_digest(digest.hex(), digest_hex)
    except (TypeError, ValueError):
        return False


def serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.secret_key, salt="kb-session-v1")


def new_csrf() -> str:
    return secrets.token_urlsafe(24)


def dump_session(settings: Settings, payload: dict) -> str:
    return serializer(settings).dumps(payload)


def load_session(settings: Settings, token: str) -> dict | None:
    try:
        data = serializer(settings).loads(token, max_age=settings.session_seconds)
    except BadSignature:
        return None
    if not isinstance(data, dict):
        return None
    return data


def csrf_matches(expected: str | None, provided: str | None) -> bool:
    if not expected or not provided:
        return False
    if not isinstance(expected, str) or not isinstance(provided, str):
        return False
    return secrets.compare_digest(expected, provided)
