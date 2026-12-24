#!/usr/bin/env python3
"""Safe SQLite WAL consistency backup script using sqlite3.Connection.backup().
Keeps the latest 7 daily backups and verifies integrity on each run.
"""
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "study.db"
BACKUP_DIR = BASE_DIR / "backups"
TZ_CN = timezone(timedelta(hours=8))
KEEP_COUNT = 7


def run_backup(db_path: Path = DB_PATH, backup_dir: Path = BACKUP_DIR) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(TZ_CN).strftime("%Y%m%d-%H%M%S")
    dest_path = backup_dir / f"study-{stamp}.db"

    src = sqlite3.connect(str(db_path), timeout=15.0)
    dst = sqlite3.connect(str(dest_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    chk = sqlite3.connect(str(dest_path))
    try:
        integrity = chk.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Backup integrity check failed: {integrity}")
        users = chk.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        focus_min = chk.execute("SELECT COALESCE(SUM(total_focus_minutes), 0) FROM users").fetchone()[0]
        pixels = chk.execute("SELECT COUNT(*) FROM pixels").fetchone()[0]
        print(f"BACKUP_OK file={dest_path.name} users={users} focus_min={focus_min} pixels={pixels}")
    finally:
        chk.close()

    backups = sorted(backup_dir.glob("study-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[KEEP_COUNT:]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest_path


if __name__ == "__main__":
    try:
        run_backup()
    except Exception as exc:
        print(f"BACKUP_FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
