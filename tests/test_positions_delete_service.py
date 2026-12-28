import time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from db import connect
from services import positions_service
from services.db_backup import KEEP_BACKUPS, backup_database, prune_backups
from services.import_db import bulk_insert_executions, delete_executions
from services.import_pipeline import ImportPipeline
from services.position_filters import PositionFilter
from services.positions_service import DeleteRequestError, delete_positions
from tests.conftest import make_execution, write_ninja_csv

TZ = ZoneInfo("America/Chicago")


def _ex(eid, side="Buy", ts=1, **kw):
    kw.setdefault("original_action", side)
    return make_execution(eid, side=side, timestamp=ts, imported_at=ts, **kw)


def _seed(db, execs):
    conn = connect(db)
    try:
        bulk_insert_executions(conn, execs)
    finally:
        conn.close()


def _count(db, table="executions"):
    conn = connect(db)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def _pair(prefix, ts):
    return [
        _ex(f"{prefix}1", ts=ts),
        _ex(f"{prefix}2", "Sell", ts + 1, entry_exit="Exit", position_after="-"),
    ]


def test_foreign_keys_enforced_on_connection(migrated_db):
    conn = connect(migrated_db)
    try:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


def test_cascades_and_integrity_cleanup(migrated_db):
    _seed(migrated_db, _pair("a", 100) + _pair("k", 500))
    conn = connect(migrated_db)
    try:
        for eid in ("a1", "k1"):
            conn.execute("INSERT INTO execution_notes VALUES (?, 'n', 1)", (eid,))
            conn.execute("INSERT INTO execution_flags VALUES (?, 1, 1)", (eid,))
        conn.execute("INSERT INTO review_sessions (started_at) VALUES (1)")
        for eid in ("a1", "k1"):
            conn.execute(
                "INSERT INTO review_attempts (session_id, account, instrument,"
                " entry_execution_id, real_execution_id, call, outcome_pnl, created_at)"
                " VALUES (1,'Sim101','MNQ',?,?,'valid',1.0,1)",
                (eid, eid),
            )
        for eid in ("a1", "a2#close", "k1"):
            conn.execute(
                "INSERT INTO integrity_issues (account, instrument, execution_id, severity,"
                " type, description, detected_at, last_seen_at)"
                " VALUES ('Sim101','MNQ',?,'low','t','d',1,1)",
                (eid,),
            )
    finally:
        conn.close()

    out = delete_positions(migrated_db, positions=[("Sim101", "MNQ", "a1")])
    assert out.executions == 2
    assert _count(migrated_db, "execution_notes") == 1
    assert _count(migrated_db, "execution_flags") == 1
    assert _count(migrated_db, "review_attempts") == 1
    conn = connect(migrated_db)
    try:
        left = {r[0] for r in conn.execute("SELECT execution_id FROM integrity_issues")}
        assert left == {"k1"}
        assert conn.execute("SELECT nt_execution_id FROM executions ORDER BY 1").fetchall()[0][
            0
        ] == "k1"
    finally:
        conn.close()


def test_custom_field_values_cascade(migrated_db):
    _seed(migrated_db, _pair("a", 100))
    conn = connect(migrated_db)
    try:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(custom_fields)")]
        assert "field_id" in cols
        conn.execute(
            "INSERT INTO custom_fields (name, field_type, created_at) VALUES ('f','text',1)"
        )
        conn.execute(
            "INSERT INTO execution_custom_field_values VALUES ('a1', 1, 'x', 1)"
        )
    finally:
        conn.close()
    delete_positions(migrated_db, positions=[("Sim101", "MNQ", "a1")])
    assert _count(migrated_db, "execution_custom_field_values") == 0


def test_chunking_more_than_1000_ids(migrated_db):
    execs = []
    for i in range(600):
        execs.extend(_pair(f"p{i:04d}", 1000 + i * 10))
    _seed(migrated_db, execs)
    assert _count(migrated_db) == 1200
    out = delete_positions(
        migrated_db, filter_=PositionFilter(accounts=("Sim101",)), expected_count=600
    )
    assert out.executions == 1200
    assert _count(migrated_db) == 0
    assert _count(migrated_db, "deleted_executions") == 1200


def test_delete_executions_chunks(migrated_db):
    _seed(migrated_db, [_ex(f"x{i}", ts=i + 1) for i in range(1500)])
    conn = connect(migrated_db)
    try:
        assert delete_executions(conn, [f"x{i}" for i in range(1500)]) == 1500
    finally:
        conn.close()


def test_survivors_match_fresh_walk(migrated_db):
    _seed(migrated_db, _pair("a", 100) + _pair("b", 200))
    delete_positions(migrated_db, positions=[("Sim101", "MNQ", "a1")])
    left = positions_service.list_positions(migrated_db)
    assert [p.entry_execution_id for p in left] == ["b1"]


def test_service_refuses_both_or_neither(migrated_db):
    with pytest.raises(DeleteRequestError):
        delete_positions(migrated_db)


# --- importer ------------------------------------------------------------

ROW1 = (
    "MNQ,Buy,3,4237.75,1/15/2025 2:45:30 PM,abc123,Entry,3 L,"
    "12345,Manual Entry,$5.00,1,Sim101,Apex Trader Funding ,\n"
)
ROW2 = (
    "MNQ,Sell,3,4240.00,1/15/2025 3:00:00 PM,abc124,Exit,-,"
    "12346,Manual Exit,$5.00,1,Sim101,Apex Trader Funding ,\n"
)


def _pipe(db):
    return ImportPipeline(db_path=db, trader_tz=TZ)


def _delete_all(db):
    return delete_positions(db, filter_=PositionFilter(accounts=("Sim101",)))


def test_deleted_trade_not_reimported_same_file_from_start(tmp_path, migrated_db):
    path = write_ninja_csv(tmp_path / "NinjaTrader_Executions_20250115.csv", [ROW1, ROW2])
    pipe = _pipe(migrated_db)
    pipe.ingest_tick(path)
    assert _count(migrated_db) == 2
    _delete_all(migrated_db)
    conn = connect(migrated_db)
    try:
        conn.execute("DELETE FROM import_cursors")  # re-read from the start
    finally:
        conn.close()
    res = pipe.ingest_tick(path)
    assert _count(migrated_db) == 0
    assert res.status == "ok"
    assert res.rows_inserted == 0
    assert res.rows_skipped_duplicate == 2
    assert res.rows_rejected == 0


def test_deleted_trade_not_reimported_from_new_file_but_others_are(tmp_path, migrated_db):
    pipe = _pipe(migrated_db)
    pipe.ingest_tick(write_ninja_csv(tmp_path / "NinjaTrader_Executions_20250115.csv", [ROW1, ROW2]))
    _delete_all(migrated_db)
    other = ROW1.replace("abc123", "zzz999").replace("2:45:30", "2:50:30")
    path2 = write_ninja_csv(tmp_path / "NinjaTrader_Executions_20250116.csv", [ROW1, ROW2, other])
    res = pipe.ingest_tick(path2)
    assert res.rows_inserted == 1
    assert res.rows_skipped_duplicate == 2
    conn = connect(migrated_db)
    try:
        assert [r[0] for r in conn.execute("SELECT nt_execution_id FROM executions")] == ["zzz999"]
    finally:
        conn.close()


def test_rollback_does_not_block_reimport(tmp_path, migrated_db):
    path = write_ninja_csv(tmp_path / "NinjaTrader_Executions_20250115.csv", [ROW1, ROW2])
    pipe = _pipe(migrated_db)
    pipe.ingest_tick(path)
    assert pipe.rollback(["abc123", "abc124"]) == 2
    conn = connect(migrated_db)
    try:
        conn.execute("DELETE FROM import_cursors")
    finally:
        conn.close()
    pipe.ingest_tick(path)
    assert _count(migrated_db) == 2
    assert _count(migrated_db, "deleted_executions") == 0


# --- backups -------------------------------------------------------------


def test_backup_is_readable_copy(migrated_db, tmp_path):
    _seed(migrated_db, _pair("a", 100))
    dest = tmp_path / "bk"
    path = backup_database(migrated_db, dest)
    conn = connect(path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 2
    finally:
        conn.close()


def test_six_deletes_leave_five_backups_and_unrelated_files_survive(migrated_db):
    bdir = Path(migrated_db).parent / "backups"
    bdir.mkdir()
    (bdir / "notes.txt").write_text("keep me")
    (bdir / "ftl-predelete-custom.db").write_text("keep me too")
    _seed(migrated_db, [e for i in range(6) for e in _pair(f"p{i}", 100 + i * 10)])
    names = []
    for i in range(6):
        out = delete_positions(migrated_db, positions=[("Sim101", "MNQ", f"p{i}1")])
        names.append(out.backup)
        time.sleep(0.002)
    mine = sorted(p.name for p in bdir.glob("ftl-predelete-2*.db"))
    assert len(mine) == KEEP_BACKUPS == 5
    assert mine == sorted(names)[1:]
    assert (bdir / "notes.txt").exists()
    assert (bdir / "ftl-predelete-custom.db").exists()


def test_prune_missing_dir_is_noop(tmp_path):
    assert prune_backups(tmp_path / "nope") == []
