"""Copy the database to a dated file, safely while the API is running (SQLite's own backup API, not a file copy:
a file copy of a database in use can be torn).

    python scripts/backup.py              # -> data/backups/soc-YYYYMMDD-HHMMSS.db
    python scripts/backup.py /mnt/backups

Run it from a scheduler (cron, Task Scheduler) and move the files off the machine.
KEEP data/secret.key (or the SOC_SECRET value) WITH THE BACKUPS: certificate ids are signed with it, so a database
restored under a different secret has certificates whose shared links no longer verify, and everyone is signed out.
For a server on Postgres (DATABASE_URL) this refuses and prints the pg_dump command to use instead.
ponytail: no rotation; delete old files yourself or let the scheduler's job do it.
"""
import os
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings  # noqa: E402


def main(folder: str | None = None) -> Path:
    if settings.database_url:
        raise SystemExit("This copies the SQLite file, and DATABASE_URL is set: accounts are in Postgres. Nothing was backed up. Use:\n"
                         '    pg_dump --schema=soc --no-owner --format=custom --file=soc.dump "$DATABASE_URL"\n'
                         "It includes the sign-in secret when SOC_SECRET is not set (table soc.meta), so keep the file private.")
    if not settings.db_path.is_file():
        raise SystemExit(f"There is no database at {settings.db_path}. Nothing was backed up.")
    out = Path(folder) if folder else settings.db_path.parent / "backups"
    out.mkdir(parents=True, exist_ok=True)
    dest = out / f"soc-{time.strftime('%Y%m%d-%H%M%S')}.db"
    src, dst = sqlite3.connect(settings.db_path), sqlite3.connect(dest)
    try:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit(f"{dest} failed its integrity check; do not rely on it")
    finally:
        src.close()
        dst.close()
    return dest


if __name__ == "__main__":
    print(f"Backed up to {main(sys.argv[1] if len(sys.argv) > 1 else None)}. Keep data/secret.key (or SOC_SECRET) with it.")
