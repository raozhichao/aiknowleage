import os
from pathlib import Path
import time
import uvicorn


def main():
    config = Path("/run/kb")
    password = (config / "db.txt").read_text().strip()
    os.environ["KB_POSTGRES"] = f"postgresql://materials:{password}@db/materials"
    os.environ["KB_SECRET"] = (config / "secret.txt").read_text().strip()
    if os.getenv("KB_BACKUP_WORKER"):
        from app.ops import backup
        from app.settings import Settings
        settings = Settings.from_env()
        while True:
            backup(settings, Path("/backups"))
            (settings.files_dir.parent / "backup.ok").write_text(time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()))
            time.sleep(86400)
    uvicorn.run("app.main:app", host="0.0.0.0", port=8443, ssl_keyfile="/run/kb/key.pem",
                ssl_certfile="/run/kb/cert.pem", access_log=False)


if __name__ == "__main__":
    main()
