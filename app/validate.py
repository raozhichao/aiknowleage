from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import Path

from app.labels import ITEM_TYPE_LABEL

PREVIEW_TYPES = {"markdown", "pdf", "word", "video", "image"}
DOWNLOAD_ONLY_TYPES = {"model3d", "other"}
LINK_TYPES = {"github"}

EXT_BY_TYPE = {
    "markdown": {".md"},
    "pdf": {".pdf"},
    "word": {".docx"},
    "video": {".mp4"},
    "image": {".jpg", ".jpeg", ".png"},
    "model3d": {".stl", ".obj", ".step", ".stp", ".iges", ".igs", ".glb", ".gltf", ".3mf", ".fbx", ".ply", ".usd", ".usdz"},
    "other": {".txt", ".csv", ".xlsx", ".pptx", ".zip"},
}

MEDIA_TYPES = {
    ".md": "text/markdown; charset=utf-8",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".mp4": "video/mp4",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


class UploadRejected(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class CheckedFile:
    filename: str
    extension: str
    data: bytes
    media_type: str


def format_limit(max_bytes: int) -> str:
    if max_bytes % (1024 * 1024) == 0:
        return f"{max_bytes // (1024 * 1024)} MB"
    return f"{max_bytes} 字节"


def safe_filename(name: str) -> str:
    base = Path(name or "").name.replace("\x00", "").strip()
    if not base or base in {".", ".."}:
        raise UploadRejected("文件名无效，未创建待审版本。")
    if len(base) > 200:
        raise UploadRejected("文件名过长，未创建待审版本。")
    return base


def read_upload(upload, max_bytes: int) -> bytes:
    if upload is None or not getattr(upload, "filename", None):
        raise UploadRejected("请上传文件。上传不完整或未选择文件，未创建待审版本。")
    data = upload.file.read(max_bytes + 1)
    if data is None or len(data) == 0:
        raise UploadRejected("上传不完整或文件为空，未创建待审版本。")
    if len(data) > max_bytes:
        raise UploadRejected(f"文件超过 {format_limit(max_bytes)} 上限，未创建待审版本。")
    return data


def _is_docx(data: bytes) -> bool:
    if not data.startswith(b"PK"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return "word/document.xml" in set(archive.namelist())
    except zipfile.BadZipFile:
        return False


def _matches_content(ext: str, data: bytes) -> bool:
    if ext == ".pdf":
        return data.startswith(b"%PDF")
    if ext == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in {".jpg", ".jpeg"}:
        return data.startswith(b"\xff\xd8\xff")
    if ext == ".docx":
        return _is_docx(data)
    if ext == ".md":
        if b"\x00" in data:
            return False
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True
    if ext == ".mp4":
        return b"ftyp" in data[:64]
    return True


def check_file(item_type: str, filename: str, data: bytes, max_bytes: int) -> CheckedFile:
    if item_type not in ITEM_TYPE_LABEL or item_type == "github":
        raise UploadRejected("资料类型无效，未创建待审版本。")
    if len(data) == 0:
        raise UploadRejected("上传不完整或文件为空，未创建待审版本。")
    if len(data) > max_bytes:
        raise UploadRejected(f"文件超过 {format_limit(max_bytes)} 上限，未创建待审版本。")
    stored_name = safe_filename(filename)
    ext = Path(stored_name).suffix.lower()
    if ext == ".doc":
        raise UploadRejected("不支持旧版 .doc，请另存为 .docx 后上传。未创建待审版本。")
    allowed = EXT_BY_TYPE.get(item_type, set())
    if ext not in allowed:
        kind = ITEM_TYPE_LABEL[item_type]
        raise UploadRejected(f"文件扩展名与资料类型「{kind}」不符，未创建待审版本。")
    if not _matches_content(ext, data):
        raise UploadRejected("文件内容与所选类型不符，未创建待审版本。")
    return CheckedFile(
        filename=stored_name,
        extension=ext,
        data=data,
        media_type=MEDIA_TYPES.get(ext, "application/octet-stream"),
    )


def validate_github_url(url: str) -> str:
    import re

    value = (url or "").strip()
    if not value or "@" in value or "\\" in value or not value.startswith("https://"):
        raise UploadRejected("GitHub 地址必须是 https://github.com/组织/仓库 形式，且不能包含凭据。")
    pattern = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.~/-]*)?$")
    if not pattern.match(value):
        raise UploadRejected("GitHub 地址必须是 https://github.com/组织/仓库 形式。")
    return value
