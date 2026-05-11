import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from db import connect
from migrations import run_migrations
from models.virtual_target import (
    AmbiguousPolicy,
    OutcomeStatus,
    TrailingMode,
    VirtualTargetSettings,
    WatchWindowMode,
)
from services.virtual_targets_config import upsert_settings
from services.virtual_targets_db import (
    delete_for_executions,
    list_outcomes_for_position,
    mark_outcomes_stale,
    on_bars_arrived,
    run_simulation_for_position,
)

_EPOCH = datetime(2026, 4, 23, 14, 30, tzinfo=UTC)
_EPOCH_INT = int(_EPOCH.timestamp())


def _seed_executions(conn: sqlite3.Connection, *, with_exit: bool = True) -> None:
    """Seed a single closed long position. If with_exit=False, only entry."""
    rows = [
        (
            "exec-entry",
            "*",
            "MNQ",
            _EPOCH_INT,
            "Buy",
            "Buy",
            1,
            21000.0,
            0.5,
            "Entry",
            None,
            None,
            "test.csv",
            _EPOCH_INT,
        ),
    ]
    if with_exit:
        rows.append(
            (
                "exec-exit",
                "*",
                "MNQ",
                _EPOCH_INT + 5 * 60,
                "Sell",
                "Sell",
                1,
                21010.0,
                0.5,
                "Exit",
                None,
                None,
                "test.csv",
                _EPOCH_INT,
            )
        )
    conn.executemany(
        "INSERT INTO executions (nt_execution_id, account, instrument, timestamp, "
        " side, original_action, quantity, price, commission, entry_exit, "
        " position_after, source_order_id, source_filename, imported_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )


def _seed_bars(conn: sqlite3.Connection, ohlc: list[tuple[int, int]]) -> None:
    """ohlc is a list of (high, low) tuples; one row per minute starting at _EPOCH."""
    for i, (h, low) in enumerate(ohlc):
        t = _EPOCH_INT + i * 60
        conn.execute(
            "INSERT INTO bars (instrument, timeframe, time, open, high, low, close, "
            "  volume, source, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'test', ?)",
            ("MNQ", "1m", t, 21000.0 + i, h, low, 21000.0 + i, _EPOCH_INT),
        )


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "t.db"
    conn = connect(p)
    try:
        run_migrations(conn, Path("migrations"))
        _seed_executions(conn, with_exit=True)
        # Bars: phase 1 minutes 0..4 (low/high tight); phase 2 hits TP2=21020 at minute 6
        _seed_bars(
            conn,
            [
                (21005, 20999),
                (21010, 21002),
                (21010, 21008),
                (21010, 21008),
                (21010, 21008),
                (21015, 21009),
                (21021, 21013),
                (21021, 21013),
            ],
        )
        conn.commit()
    finally:
        conn.close()
    return p


def _settings(**ov):
    base = dict(
        account="*",
        instrument="MNQ",
        enabled=True,
        target_distances_pts=[20.0],
        be_offset_pts=1.0,
        watch_window_mode=WatchWindowMode.SESSION_END,
        trailing_mode=TrailingMode.NONE,
        ambiguous_policy=AmbiguousPolicy.CONSERVATIVE,
        runner_contracts=1.0,
        runner_commission_per_side=0.5,
        settings_revision=1,
    )
    base.update(ov)
    return VirtualTargetSettings(**base)


def test_run_simulation_writes_one_row_per_target(db):
    upsert_settings(db, _settings())
    run_simulation_for_position(db, account="*", instrument="MNQ", entry_execution_id="exec-entry")
    rows = list_outcomes_for_position(
        db, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert len(rows) == 1
    assert rows[0].target_n == 2
    assert rows[0].status == OutcomeStatus.HIT


def test_run_simulation_is_idempotent(db):
    upsert_settings(db, _settings())
    run_simulation_for_position(db, account="*", instrument="MNQ", entry_execution_id="exec-entry")
    rows1 = list_outcomes_for_position(
        db, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    run_simulation_for_position(db, account="*", instrument="MNQ", entry_execution_id="exec-entry")
    rows2 = list_outcomes_for_position(
        db, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert len(rows1) == 1 and len(rows2) == 1
    assert rows1[0].target_price == rows2[0].target_price
    assert rows1[0].status == rows2[0].status


def test_open_position_writes_skipped_rows(tmp_path):
    p = tmp_path / "t.db"
    conn = connect(p)
    try:
        run_migrations(conn, Path("migrations"))
        _seed_executions(conn, with_exit=False)  # entry only — open position
        conn.commit()
    finally:
        conn.close()
    upsert_settings(p, _settings())
    run_simulation_for_position(p, account="*", instrument="MNQ", entry_execution_id="exec-entry")
    rows = list_outcomes_for_position(
        p, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert len(rows) == 1
    assert rows[0].status == OutcomeStatus.SKIPPED


def test_mark_outcomes_stale_deletes_outcomes(db):
    """After mark_outcomes_stale, outcomes are removed entirely so a new
    simulation can write the correct number of target_n rows from scratch.
    This avoids orphan TP_n rows stuck pending when the new settings have
    fewer targets than before."""
    upsert_settings(db, _settings())
    run_simulation_for_position(db, account="*", instrument="MNQ", entry_execution_id="exec-entry")
    rows_before = list_outcomes_for_position(
        db, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert len(rows_before) >= 1
    n = mark_outcomes_stale(db, account="*", instrument="MNQ")
    assert n >= 1
    rows_after = list_outcomes_for_position(
        db, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert rows_after == []


def test_delete_for_executions_cascades(db):
    upsert_settings(db, _settings())
    run_simulation_for_position(db, account="*", instrument="MNQ", entry_execution_id="exec-entry")
    # Insert an override row to verify it cascades too
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO virtual_target_overrides "
            "(account, instrument, entry_execution_id, target_n, "
            " resolved_as, resolved_at, resolved_by) "
            "VALUES ('*','MNQ','exec-entry',2,'hit','2026-04-23T10:42:00Z','user')"
        )
        conn.commit()
    finally:
        conn.close()
    delete_for_executions(db, ["exec-entry"])
    conn = connect(db)
    try:
        out = conn.execute(
            "SELECT * FROM target_outcomes WHERE entry_execution_id='exec-entry'"
        ).fetchall()
        ovr = conn.execute(
            "SELECT * FROM virtual_target_overrides WHERE entry_execution_id='exec-entry'"
        ).fetchall()
    finally:
        conn.close()
    assert out == []
    assert ovr == []


def test_on_bars_arrived_requeues_pending_for_overlapping_window(tmp_path):
    """Position closes with no bars → outcomes are PENDING. Then bars arrive
    and on_bars_arrived re-runs simulation. Outcomes transition to HIT."""
    p = tmp_path / "t.db"
    conn = connect(p)
    try:
        run_migrations(conn, Path("migrations"))
        _seed_executions(conn, with_exit=True)  # closed position, no bars yet
        conn.commit()
    finally:
        conn.close()

    upsert_settings(p, _settings())
    run_simulation_for_position(p, account="*", instrument="MNQ", entry_execution_id="exec-entry")
    rows = list_outcomes_for_position(
        p, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert rows[0].status == OutcomeStatus.PENDING

    # Now seed bars
    conn = connect(p)
    try:
        _seed_bars(
            conn,
            [
                (21005, 20999),
                (21010, 21002),
                (21010, 21008),
                (21010, 21008),
                (21010, 21008),
                (21015, 21009),
                (21021, 21013),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    on_bars_arrived(
        p,
        account="*",
        instrument="MNQ",
        window_start=_EPOCH_INT,
        window_end=_EPOCH_INT + 10 * 60,
    )

    rows = list_outcomes_for_position(
        p, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert rows[0].status == OutcomeStatus.HIT


def test_on_bars_arrived_with_wildcard_account_iterates_real_accounts(tmp_path):
    """When called with account='*', re-runs simulations for every real account
    with pending outcomes on the instrument. Combined with the wildcard
    settings fallback, real-account positions get simulated against '*' settings."""
    from services.virtual_targets_db import run_simulation_for_position

    p = tmp_path / "t.db"
    conn = connect(p)
    try:
        run_migrations(conn, Path("migrations"))
        # Seed two positions on different real accounts (entry + exit each)
        for acct in ("Sim101", "Live"):
            conn.execute(
                "INSERT INTO executions (nt_execution_id, account, instrument, timestamp, "
                "  side, original_action, quantity, price, commission, entry_exit, "
                "  position_after, source_order_id, source_filename, imported_at) "
                "VALUES (?, ?, 'MNQ', ?, 'Buy', 'Buy', 1, 21000.0, 0.5, 'Entry', "
                "  NULL, NULL, 't', ?)",
                (f"{acct}-entry", acct, _EPOCH_INT, _EPOCH_INT),
            )
            conn.execute(
                "INSERT INTO executions (nt_execution_id, account, instrument, timestamp, "
                "  side, original_action, quantity, price, commission, entry_exit, "
                "  position_after, source_order_id, source_filename, imported_at) "
                "VALUES (?, ?, 'MNQ', ?, 'Sell', 'Sell', 1, 21010.0, 0.5, 'Exit', "
                "  NULL, NULL, 't', ?)",
                (f"{acct}-exit", acct, _EPOCH_INT + 5 * 60, _EPOCH_INT),
            )
        conn.commit()
    finally:
        conn.close()

    # Settings stored under '*' only — catch-all
    upsert_settings(p, _settings(account="*"))

    # Run initial simulations per real account; no bars yet → PENDING outcomes
    for acct in ("Sim101", "Live"):
        run_simulation_for_position(
            p, account=acct, instrument="MNQ", entry_execution_id=f"{acct}-entry"
        )
    for acct in ("Sim101", "Live"):
        rows = list_outcomes_for_position(
            p, account=acct, instrument="MNQ", entry_execution_id=f"{acct}-entry"
        )
        assert len(rows) == 1
        assert rows[0].status == OutcomeStatus.PENDING, f"{acct}: {rows[0].status}"

    # Now seed bars that produce a hit on the 20-point target
    conn = connect(p)
    try:
        _seed_bars(
            conn,
            [
                (21005, 20999),
                (21010, 21002),
                (21010, 21008),
                (21010, 21008),
                (21010, 21008),
                (21015, 21009),
                (21021, 21013),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    # Wildcard call: orchestrator should iterate both real accounts
    on_bars_arrived(
        p,
        account="*",
        instrument="MNQ",
        window_start=_EPOCH_INT,
        window_end=_EPOCH_INT + 10 * 60,
    )

    for acct in ("Sim101", "Live"):
        rows = list_outcomes_for_position(
            p, account=acct, instrument="MNQ", entry_execution_id=f"{acct}-entry"
        )
        assert rows[0].status == OutcomeStatus.HIT, f"{acct}: {rows[0].status}"


def test_rollback_via_pipeline_cascades_to_outcomes_and_overrides(db):
    """Rolling back executions via ImportPipeline.rollback also deletes
    target_outcomes and virtual_target_overrides for those executions, atomically."""
    from zoneinfo import ZoneInfo

    from services.import_pipeline import ImportPipeline

    upsert_settings(db, _settings())
    run_simulation_for_position(db, account="*", instrument="MNQ", entry_execution_id="exec-entry")

    # Insert override row
    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO virtual_target_overrides "
            "(account, instrument, entry_execution_id, target_n, "
            " resolved_as, resolved_at, resolved_by) "
            "VALUES ('*','MNQ','exec-entry',2,'hit','2026-04-23T10:42:00Z','user')"
        )
        conn.commit()
    finally:
        conn.close()

    pipeline = ImportPipeline(
        db_path=db,
        trader_tz=ZoneInfo("America/Chicago"),
        post_tick_hooks=[],
    )
    deleted = pipeline.rollback(["exec-entry", "exec-exit"])
    assert deleted == 2

    conn = connect(db)
    try:
        out = conn.execute(
            "SELECT * FROM target_outcomes WHERE entry_execution_id='exec-entry'"
        ).fetchall()
        ovr = conn.execute(
            "SELECT * FROM virtual_target_overrides WHERE entry_execution_id='exec-entry'"
        ).fetchall()
        execs = conn.execute(
            "SELECT * FROM executions WHERE nt_execution_id IN ('exec-entry','exec-exit')"
        ).fetchall()
    finally:
        conn.close()
    assert execs == []
    assert out == []
    assert ovr == []
