from pathlib import Path

from db import connect
from migrations import run_migrations


def test_migration_creates_three_tables(tmp_path):
    db = tmp_path / "test.db"
    conn = connect(db)
    try:
        run_migrations(conn, Path("migrations"))
        conn.commit()
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('virtual_target_settings','target_outcomes','virtual_target_overrides') "
            "ORDER BY name"
        ).fetchall()
        assert [r[0] for r in rows] == [
            "target_outcomes",
            "virtual_target_overrides",
            "virtual_target_settings",
        ]
        idx = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND name LIKE 'idx_target_outcomes_%' ORDER BY name"
        ).fetchall()
        assert [r[0] for r in idx] == [
            "idx_target_outcomes_acct_inst",
            "idx_target_outcomes_status",
        ]
    finally:
        conn.close()
