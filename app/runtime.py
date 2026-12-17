"""Local service supervisor, launched by Windows Task Scheduler."""
import logging
import json
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import time
from datetime import datetime
import urllib.request

from app.settings import Settings


def main():
    os.environ.setdefault("KB_SCANNER", "defender")
    Settings.from_env()
    log = Path(os.getenv("KB_DATA", "data")) / "runtime.log"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[RotatingFileHandler(log, maxBytes=2000000, backupCount=4, encoding="utf8")])
    config_path = log.with_name("deployment.json")
    config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    backups = Path(os.getenv("KB_BACKUPS", config.get("backups", "data/backups")))
    from app.localdb import ensure_server
    marker = log.with_name("backup.ok")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    backup_process = None
    retry = 0
    while True:
        if config.get("local_cluster"):
            ensure_server(log.parent.resolve())
        with log.with_name("server.log").open("ab") as output:
            server = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                 "--port", "8002", "--no-access-log"], stdout=output, stderr=output)
        logging.info("Launched service %s", server.pid)
        failures = 0
        while server.poll() is None:
            try:
                server.wait(timeout=30)
                break
            except subprocess.TimeoutExpired:
                pass
            try:
                with opener.open("http://127.0.0.1:8002/ready", timeout=15) as response:
                    if response.read() != b"ready":
                        raise ValueError("Unexpected health response")
                failures = 0
            except Exception:
                failures += 1
                logging.exception("Health check failed")
                if config.get("local_cluster"):
                    try:
                        ensure_server(log.parent.resolve())
                    except subprocess.SubprocessError:
                        logging.exception("PostgreSQL recovery failed")
                if failures >= 5:
                    logging.error("Service unavailable for five consecutive checks")
                continue
            if backup_process is not None and backup_process.poll() is not None:
                if backup_process.returncode == 0:
                    marker.write_text(datetime.now().isoformat(timespec="seconds"), encoding="ascii")
                    logging.info("Verified daily backup complete")
                else:
                    logging.error("Backup failed")
                backup_process = None
            if backup_process is None and time.time() >= retry:
                retry = time.time() + 3600
                if not marker.exists() or time.time() - marker.stat().st_mtime >= 86400:
                    with log.with_name("backup.log").open("ab") as output:
                        backup_process = subprocess.Popen(
                            [sys.executable, "-m", "app.ops", "backup", str(backups)], stdout=output, stderr=output)
        logging.error("Server exited with %s, retry in 15 seconds", server.returncode)
        time.sleep(15)


if __name__ == "__main__":
    main()
