#!/usr/bin/env python3
import argparse
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def verify_database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as connection:
        result = connection.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0].lower() != "ok":
            raise RuntimeError(f"数据库完整性检查失败: {result[0] if result else '无结果'}")
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"数据库外键检查失败: {len(violations)} 条异常")


def backup_database(database: Path, backup_dir: Path, retention_days: int = 30) -> Path:
    database = database.resolve()
    backup_dir = backup_dir.resolve()
    if not database.is_file():
        raise FileNotFoundError(f"数据库不存在: {database}")

    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    destination = backup_dir / f"teaching_{timestamp}.db"
    handle, temporary_name = tempfile.mkstemp(prefix=".teaching_", suffix=".tmp", dir=backup_dir)
    os.close(handle)
    temporary = Path(temporary_name)

    try:
        with closing(sqlite3.connect(database)) as source, closing(sqlite3.connect(temporary)) as target:
            source.backup(target)
        verify_database(temporary)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)

    cutoff = datetime.now().timestamp() - retention_days * 86400
    for old_backup in backup_dir.glob("teaching_*.db"):
        if old_backup != destination and old_backup.stat().st_mtime < cutoff:
            old_backup.unlink()

    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description="创建并通过完整性和外键检查的 SQLite 备份")
    parser.add_argument("--database", type=Path, default=ROOT / "backend/data/teaching.db")
    parser.add_argument("--backup-dir", type=Path, default=ROOT / "backups")
    parser.add_argument("--retention-days", type=int, default=30)
    args = parser.parse_args()

    try:
        destination = backup_database(args.database, args.backup_dir, args.retention_days)
    except Exception as exc:
        print(f"备份失败: {exc}", file=sys.stderr)
        return 1

    print(f"备份完成: {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
