import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKUP_SCRIPT = ROOT / "ops" / "backup.py"


def test_backup_script_creates_restorable_database(tmp_path):
    database = tmp_path / "teaching.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        connection.execute("INSERT INTO items (name) VALUES ('保留数据')")

    result = subprocess.run(
        [sys.executable, str(BACKUP_SCRIPT), "--database", str(database), "--backup-dir", str(tmp_path / "backups")],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    backups = list((tmp_path / "backups").glob("teaching_*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as connection:
        assert connection.execute("SELECT name FROM items").fetchone() == ("保留数据",)
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_backup_script_rejects_corrupt_database_without_writing_backup(tmp_path):
    database = tmp_path / "teaching.db"
    database.write_bytes(b"not a sqlite database")

    result = subprocess.run(
        [sys.executable, str(BACKUP_SCRIPT), "--database", str(database), "--backup-dir", str(tmp_path / "backups")],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "备份失败" in result.stderr
    assert not list((tmp_path / "backups").glob("teaching_*.db"))
