"""Run on the local Windows host, processing only the dedicated scan directory."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import time

folder = Path(__file__).resolve().parent / "scan"
scanner = Path(os.environ["ProgramFiles"]) / "Windows Defender" / "MpCmdRun.exe"
while True:
    for job in folder.iterdir():
        if not re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]+", job.name) or job.suffix in (".part", ".result", ".tmp"):
            continue
        result = job.with_suffix(".result")
        if result.exists() or job.is_symlink() or not job.is_file():
            continue
        try:
            with job.open("rb") as stream:
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            status = subprocess.run([scanner, "-Scan", "-ScanType", "3", "-DisableRemediation",
                                     "-File", job], timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
            temp = result.with_suffix(".tmp")
            temp.write_text(checksum if status.returncode == 0 else "blocked")
            temp.replace(result)
        except (OSError, subprocess.TimeoutExpired):
            continue
    time.sleep(0.5)
