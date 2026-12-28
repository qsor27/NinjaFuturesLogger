import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from logging_config import get_logger

log = get_logger("db.backup")

BACKUP_DIR_NAME = "backups"
KEEP_BACKUPS = 5
_PREFIX = "ftl-predelete-"
# Only files matching this exact pattern are ever pruned.
_NAME_RE = re.compile(r"^ftl-predelete-\d{8}-\d{6}-\d{6}\.db$")


class BackupError(Exception):
    """The pre-delete database copy could not be made."""


def backup_dir_for(db_path: Path | str) -> Path:
    return Path(db_path).parent / BACKUP_DIR_NAME


def backup_database(db_path: Path | str, backup_dir: Path | str | None = None) -> Path:
    """Copy the database with SQLite's online backup API (safe with WAL).

    Written under a temp name and renamed, so a partial copy never carries a
    name that pruning or a restore would treat as a real backup.
    """
    dest_dir = Path(backup_dir) if backup_dir is not None else backup_dir_for(db_path)
    name = f"{_PREFIX}{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.db"
    final = dest_dir / name
    tmp = dest_dir / (name + ".tmp")
    src = dst = None
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(str(db_path))
        dst = sqlite3.connect(str(tmp))
        src.backup(dst)
        dst.close()
        dst = None
        os.replace(tmp, final)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        raise BackupError(f"backup failed: {e}") from e
    finally:
        if dst is not None:
            dst.close()
        if src is not None:
            src.close()
    return final


def prune_backups(backup_dir: Path | str, keep: int = KEEP_BACKUPS) -> list[str]:
    """Remove all but the `keep` newest backups made by this feature."""
    d = Path(backup_dir)
    if not d.is_dir():
        return []
    mine = sorted((p.name for p in d.iterdir() if _NAME_RE.match(p.name)), reverse=True)
    removed: list[str] = []
    for name in mine[keep:]:
        try:
            (d / name).unlink()
            removed.append(name)
        except OSError:
            log.warning("could not remove old backup", extra={"backup_file": name})
    return removed
