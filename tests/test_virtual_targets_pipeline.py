"""End-to-end: a CSV import triggers the virtual-targets hook and produces
target_outcomes rows.

We construct a Config via the conftest tmp_config fixture, call
create_app(start_background=False), seed executions + bars + settings,
manually fire the hook chain (simulating "tick imported"), then drain the
thread pool and assert outcomes appear.
"""

from datetime import UTC, datetime
from pathlib import Path

from db import connect
from models.virtual_target import (
    AmbiguousPolicy,
    OutcomeStatus,
    TrailingMode,
    VirtualTargetSettings,
    WatchWindowMode,
)
from services.virtual_targets_config import upsert_settings
from services.virtual_targets_db import list_outcomes_for_position

_EPOCH = datetime(2026, 4, 23, 14, 30, tzinfo=UTC)
_EPOCH_INT = int(_EPOCH.timestamp())


def _seed(db_path: Path, *, with_exit: bool = True, with_bars: bool = True):
    conn = connect(db_path)
    try:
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
            )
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
            "INSERT INTO executions (nt_execution_id, account, instrument, "
            "  timestamp, side, original_action, quantity, price, commission, "
            "  entry_exit, position_after, source_order_id, source_filename, "
            "  imported_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        if with_bars:
            for i, (high, low) in enumerate(
                [
                    (21005, 20999),
                    (21010, 21002),
                    (21010, 21008),
                    (21010, 21008),
                    (21010, 21008),
                    (21015, 21009),
                    (21021, 21013),
                ]
            ):
                t = _EPOCH_INT + i * 60
                conn.execute(
                    "INSERT INTO bars (instrument, timeframe, time, open, high, "
                    "  low, close, volume, source, fetched_at) "
                    "VALUES ('MNQ', '1m', ?, ?, ?, ?, ?, 0, 'test', ?)",
                    (t, 21000.0 + i, high, low, 21000.0 + i, _EPOCH_INT),
                )
        conn.commit()
    finally:
        conn.close()


def _settings_payload():
    return VirtualTargetSettings(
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


def test_post_tick_hook_writes_outcomes(tmp_config):
    """After the post-tick hook chain fires, target_outcomes has one row per
    configured target for the closed position."""
    from app import create_app

    app, services = create_app(tmp_config, start_background=False)
    db = Path(tmp_config.db_path)

    _seed(db, with_exit=True, with_bars=True)
    upsert_settings(db, _settings_payload())

    pipeline = app.config["FTL_IMPORT_PIPELINE"]
    affected = [("*", "MNQ")]
    for hook in pipeline.post_tick_hooks:
        hook(None, None, affected)

    services.pool.shutdown(wait=True)

    rows = list_outcomes_for_position(
        db, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert len(rows) == 1
    assert rows[0].status == OutcomeStatus.HIT


def test_bars_arrived_settles_pending_outcomes(tmp_config):
    """When new bars arrive after a position closed, on_bars_arrived re-runs
    simulation and resolves PENDING outcomes."""
    from app import create_app
    from services.virtual_targets_db import on_bars_arrived

    app, services = create_app(tmp_config, start_background=False)
    db = Path(tmp_config.db_path)

    # Closed position, NO bars yet
    _seed(db, with_exit=True, with_bars=False)
    upsert_settings(db, _settings_payload())

    # Run hook chain — outcomes become PENDING (no bars to walk)
    pipeline = app.config["FTL_IMPORT_PIPELINE"]
    for hook in pipeline.post_tick_hooks:
        hook(None, None, [("*", "MNQ")])
    services.pool.shutdown(wait=True)
    rows = list_outcomes_for_position(
        db, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert rows[0].status == OutcomeStatus.PENDING

    # Now bars arrive
    conn = connect(db)
    try:
        for i, (h, lo) in enumerate(
            [
                (21005, 20999),
                (21010, 21002),
                (21010, 21008),
                (21010, 21008),
                (21010, 21008),
                (21015, 21009),
                (21021, 21013),
            ]
        ):
            t = _EPOCH_INT + i * 60
            conn.execute(
                "INSERT INTO bars (instrument, timeframe, time, open, high, low, "
                "  close, volume, source, fetched_at) "
                "VALUES ('MNQ', '1m', ?, ?, ?, ?, ?, 0, 'test', ?)",
                (t, 21000.0 + i, h, lo, 21000.0 + i, _EPOCH_INT),
            )
        conn.commit()
    finally:
        conn.close()

    on_bars_arrived(
        db,
        account="*",
        instrument="MNQ",
        window_start=_EPOCH_INT,
        window_end=_EPOCH_INT + 10 * 60,
    )

    rows = list_outcomes_for_position(
        db, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )
    assert rows[0].status == OutcomeStatus.HIT
