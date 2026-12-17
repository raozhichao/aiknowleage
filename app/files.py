import hashlib
import os
import subprocess
import zipfile
from pathlib import Path

from app.validate import UploadRejected


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_file(conn, version_id, path):
    control = conn.execute("SELECT digest FROM controls WHERE version_id=?", (version_id,)).fetchone()
    return path.is_file() and bool(control and control["digest"] == digest(path))


def baseline(conn, folder):
    rows = conn.execute(
        """SELECT v.id,v.storage_path,v.byte_size FROM versions v
           LEFT JOIN controls c ON c.version_id=v.id WHERE c.version_id IS NULL"""
    ).fetchall()
    for row in rows:
        checksum = None
        if row["storage_path"]:
            path = (folder / row["storage_path"]).resolve()
            if path.parent != folder.resolve() or not path.is_file() or path.stat().st_size != row["byte_size"]:
                raise RuntimeError(f"Missing or invalid original version {row['id']}")
            checksum = digest(path)
        conn.execute("INSERT INTO controls(version_id,digest) VALUES (?,?) ON CONFLICT DO NOTHING",
                     (row["id"], checksum))


def scan_upload(path):
    ext = path.with_suffix("").suffix.lower()
    if ext in {".docx", ".xlsx", ".pptx", ".zip", ".3mf"}:
        try:
            with zipfile.ZipFile(path) as archive:
                entries = archive.infolist()
                if len(entries) > 5000 or sum(e.file_size for e in entries) > 256 * 1024**2:
                    raise UploadRejected("压缩内容超过限制")
                for entry in entries:
                    name = entry.filename.replace("\\", "/").lower()
                    if (entry.flag_bits & 1 or ".." in name.split("/") or name.startswith("/")
                            or name.endswith((".exe", ".bat", ".cmd", ".ps1", "vbaproject.bin", ".vbs"))):
                        raise UploadRejected("压缩内容含受限文件或加密条目")
                expected = {".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}.get(ext)
                if expected and expected not in archive.namelist():
                    raise UploadRejected("Office 文件结构无效")
        except zipfile.BadZipFile:
            raise UploadRejected("无法读取压缩文件")
    scanner = os.getenv("KB_SCANNER")
    if scanner == "bridge":
        import shutil
        import time
        import uuid
        job = Path("/scan") / (uuid.uuid4().hex + ext)
        part = job.with_suffix(".part")
        result = job.with_suffix(".result")
        try:
            shutil.copyfile(path, part)
            part.rename(job)
            for _ in range(300):
                if result.exists():
                    if result.read_text().strip() == digest(path):
                        return
                    break
                time.sleep(0.2)
            raise UploadRejected("安全扫描未通过或超时")
        finally:
            for entry in (part, job, result):
                entry.unlink(missing_ok=True)
    if scanner:
        try:
            command = [scanner]
            if scanner == "defender":
                executable = Path(os.environ["ProgramFiles"]) / "Windows Defender" / "MpCmdRun.exe"
                command = [str(executable), "-Scan", "-ScanType", "3", "-DisableRemediation", "-File"]
            subprocess.run([*command, str(path.resolve())], timeout=60, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            raise UploadRejected("安全扫描未通过，文件已拒收")
    elif os.getenv("KB_PRODUCTION") == "1":
        raise UploadRejected("生产环境需要启用安全扫描")
