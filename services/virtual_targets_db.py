"""Orchestrator for virtual target outcomes.

- run_simulation_for_position(): unit of work; loads inputs, calls the pure
  engine, upserts outcomes by primary key. Idempotent.
- enqueue_simulation(): submit to a thread pool.
- mark_outcomes_stale(): bulk-flip outcomes for an instrument to PENDING.
- delete_for_executions(): cascade for rollback.
- on_bars_arrived(): re-queue pending/incomplete outcomes whose window
  overlaps the new bars.
- list_outcomes_for_position(): read all outcomes for a single position.

The DB layer holds connections per-thread per Rule 7. Engine code stays pure.
"""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import Executor, Future
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from db import connect
from logging_config import get_logger
from models.execution import Execution
from models.position import Position
from models.virtual_target import (
    AmbiguousPolicy,
    OutcomeStatus,
    TargetOutcome,
    TrailingMode,
    VirtualTargetSettings,
    WatchWindowMode,
)
from services.instruments import default_session
from services.ohlc.store import read_range
from services.positions import build_positions
from services.virtual_targets import simulate
from services.virtual_targets_config import get_settings

log = get_logger("virtual_targets_db")


def run_simulation_for_position(
    db_path: Path,
    *,
    account: str,
    instrument: str,
    entry_execution_id: str,
) -> None:
    """Compute and persist outcomes for one position. Idempotent."""
    settings = get_settings(db_path, account=account, instrument=instrument)
    position = _load_position(db_path, account, instrument, entry_execution_id)
    if position is None:
        log.warning(
            "no position for %s/%s/%s — skipping simulation",
            account,
            instrument,
            entry_execution_id,
        )
        return

    if settings is None:
        # No settings row → write SKIPPED rows so the UI can surface state.
        # Synthesize a settings stub with one placeholder distance.
        settings = VirtualTargetSettings(
            account=account,
            instrument=instrument,
            enabled=False,
            target_distances_pts=[1.0],
            be_offset_pts=0.0,
            watch_window_mode=WatchWindowMode.SESSION_END,
            trailing_mode=TrailingMode.NONE,
            ambiguous_policy=AmbiguousPolicy.CONSERVATIVE,
            runner_contracts=1.0,
            runner_commission_per_side=0.0,
            settings_revision=0,
        )

    bars: list = []
    session_end: int | None = None
    if settings.enabled and position.exit_time is not None:
        session_end = (
            compute_session_end(position.exit_time, instrument)
            if settings.watch_window_mode == WatchWindowMode.SESSION_END
            else None
        )
        fetch_end = session_end if session_end is not None else position.exit_time + 24 * 60 * 60
        conn = connect(db_path)
        try:
            bars = read_range(
                conn,
                instrument=instrument,
                timeframe="1m",
                start=position.entry_time,
                end=fetch_end,
            )
        finally:
            conn.close()

    outcomes = simulate(position, bars, settings, session_end=session_end)
    _upsert_outcomes(db_path, outcomes)


def compute_session_end(exit_time_unix: int, instrument: str) -> int:
    """The next occurrence of cal.close (HH:MM in cal.timezone) on/after exit_time."""
    cal = default_session(instrument)
    tz = ZoneInfo(cal.timezone)
    exit_dt = datetime.fromtimestamp(exit_time_unix, tz=tz)
    close_h, close_m = (int(p) for p in cal.close.split(":"))
    candidate = exit_dt.replace(hour=close_h, minute=close_m, second=0, microsecond=0)
    if candidate <= exit_dt:
        candidate += timedelta(days=1)
    return int(candidate.timestamp())


def _load_position(
    db_path: Path,
    account: str,
    instrument: str,
    entry_execution_id: str,
) -> Position | None:
    """Query executions and rebuild positions; find the one matching entry_id."""
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT nt_execution_id, account, instrument, timestamp, side, "
            "  original_action, quantity, price, commission, entry_exit, "
            "  position_after, source_order_id, source_filename, imported_at "
            "FROM executions WHERE account=? AND instrument=? "
            "ORDER BY timestamp, nt_execution_id",
            (account, instrument),
        ).fetchall()
    finally:
        conn.close()
    executions = [
        Execution(
            nt_execution_id=r["nt_execution_id"],
            account=r["account"],
            instrument=r["instrument"],
            timestamp=r["timestamp"],
            side=r["side"],
            original_action=r["original_action"],
            quantity=r["quantity"],
            price=r["price"],
            commission=r["commission"],
            entry_exit=r["entry_exit"],
            position_after=r["position_after"],
            source_order_id=r["source_order_id"],
            source_filename=r["source_filename"],
            imported_at=r["imported_at"],
        )
        for r in rows
    ]
    positions, _issues = build_positions(executions)
    for p in positions:
        if p.entry_execution_id == entry_execution_id:
            return p
    return None


def _upsert_outcomes(db_path: Path, outcomes: list[TargetOutcome]) -> None:
    if not outcomes:
        return
    conn = connect(db_path)
    try:
        for o in outcomes:
            conn.execute(
                "INSERT INTO target_outcomes ("
                "  account, instrument, entry_execution_id, target_n, target_price,"
                "  status, hit_phase, hit_time, bar_resolution_secs,"
                "  runner_pnl_if_hit, runner_pnl_if_miss,"
                "  settings_revision, computed_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(account, instrument, entry_execution_id, target_n) "
                "DO UPDATE SET "
                "  target_price=excluded.target_price,"
                "  status=excluded.status,"
                "  hit_phase=excluded.hit_phase,"
                "  hit_time=excluded.hit_time,"
                "  bar_resolution_secs=excluded.bar_resolution_secs,"
                "  runner_pnl_if_hit=excluded.runner_pnl_if_hit,"
                "  runner_pnl_if_miss=excluded.runner_pnl_if_miss,"
                "  settings_revision=excluded.settings_revision,"
                "  computed_at=excluded.computed_at",
                (
                    o.account,
                    o.instrument,
                    o.entry_execution_id,
                    o.target_n,
                    o.target_price,
                    o.status.value,
                    o.hit_phase,
                    o.hit_time.isoformat() if o.hit_time else None,
                    o.bar_resolution_secs,
                    o.runner_pnl_if_hit,
                    o.runner_pnl_if_miss,
                    o.settings_revision,
                    o.computed_at.isoformat(),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def list_outcomes_for_position(
    db_path: Path,
    *,
    account: str,
    instrument: str,
    entry_execution_id: str,
) -> list[TargetOutcome]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM target_outcomes "
            "WHERE account=? AND instrument=? AND entry_execution_id=? "
            "ORDER BY target_n",
            (account, instrument, entry_execution_id),
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_outcome(r) for r in rows]


def _row_to_outcome(row) -> TargetOutcome:
    return TargetOutcome(
        account=row["account"],
        instrument=row["instrument"],
        entry_execution_id=row["entry_execution_id"],
        target_n=row["target_n"],
        target_price=row["target_price"],
        status=OutcomeStatus(row["status"]),
        hit_phase=row["hit_phase"],
        hit_time=datetime.fromisoformat(row["hit_time"]) if row["hit_time"] else None,
        bar_resolution_secs=row["bar_resolution_secs"],
        runner_pnl_if_hit=row["runner_pnl_if_hit"],
        runner_pnl_if_miss=row["runner_pnl_if_miss"],
        settings_revision=row["settings_revision"],
        computed_at=datetime.fromisoformat(row["computed_at"]),
    )


def mark_outcomes_stale(db_path: Path, *, account: str, instrument: str) -> int:
    """Delete outcomes so the next simulation rewrites them at the current
    settings revision.

    Cleaner than flip-to-pending because it handles the case where the new
    settings have fewer targets than before — orphan target_n rows (e.g. TP4
    after switching from [10,20,40] to [60,100]) would otherwise stay pending
    forever since the new simulation never emits them. Overrides in
    virtual_target_overrides are preserved (separate table). When account
    == "*" (catch-all), the account filter is dropped so all real-account
    outcomes for the instrument are removed.
    """
    conn = connect(db_path)
    try:
        if account == "*":
            cur = conn.execute(
                "DELETE FROM target_outcomes WHERE instrument=?",
                (instrument,),
            )
        else:
            cur = conn.execute(
                "DELETE FROM target_outcomes WHERE account=? AND instrument=?",
                (account, instrument),
            )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def delete_for_executions_conn(conn, execution_ids: Iterable[str]) -> int:
    """Connection-aware variant for use inside an existing transaction.

    Caller owns BEGIN/COMMIT/ROLLBACK. Returns number of target_outcomes rows
    deleted (overrides count is not returned; usually zero).
    """
    ids = list(execution_ids)
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    cur = conn.execute(
        f"DELETE FROM target_outcomes WHERE entry_execution_id IN ({placeholders})",
        ids,
    )
    conn.execute(
        f"DELETE FROM virtual_target_overrides " f"WHERE entry_execution_id IN ({placeholders})",
        ids,
    )
    return cur.rowcount


def delete_for_executions(db_path: Path, execution_ids: Iterable[str]) -> int:
    ids = list(execution_ids)
    if not ids:
        return 0
    conn = connect(db_path)
    try:
        deleted = delete_for_executions_conn(conn, ids)
        conn.commit()
        return deleted
    finally:
        conn.close()


def on_bars_arrived(
    db_path: Path,
    *,
    account: str,
    instrument: str,
    window_start: int,
    window_end: int,
    executor: Executor | None = None,
) -> list:
    """Re-queue pending/incomplete outcomes for the (account, instrument).

    For tests, executor=None runs simulations synchronously. In production,
    the executor handles concurrency. window_start/window_end currently
    inform logging only (the bars table itself indicates what's available);
    we re-sim every position with pending/incomplete outcomes.
    """
    log.debug(
        "on_bars_arrived %s/%s window=[%s, %s)",
        account,
        instrument,
        window_start,
        window_end,
    )
    conn = connect(db_path)
    try:
        if account == "*":
            # Iterate across all real accounts that have pending/incomplete
            # outcomes for this instrument.
            rows = conn.execute(
                "SELECT DISTINCT account, entry_execution_id FROM target_outcomes "
                "WHERE instrument=? AND status IN ('pending','incomplete')",
                (instrument,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT DISTINCT account, entry_execution_id FROM target_outcomes "
                "WHERE account=? AND instrument=? AND status IN ('pending','incomplete')",
                (account, instrument),
            ).fetchall()
    finally:
        conn.close()

    futures: list = []
    for r in rows:
        eid = r["entry_execution_id"]
        acct = r["account"]
        if executor is None:
            run_simulation_for_position(
                db_path,
                account=acct,
                instrument=instrument,
                entry_execution_id=eid,
            )
            futures.append(None)
        else:
            futures.append(
                enqueue_simulation(
                    executor,
                    db_path,
                    account=acct,
                    instrument=instrument,
                    entry_execution_id=eid,
                )
            )
    return futures


def enqueue_simulation(
    executor: Executor,
    db_path: Path,
    *,
    account: str,
    instrument: str,
    entry_execution_id: str,
) -> Future:
    return executor.submit(
        _safe_run,
        db_path,
        account,
        instrument,
        entry_execution_id,
    )


def _safe_run(db_path, account, instrument, entry_execution_id) -> None:
    try:
        run_simulation_for_position(
            db_path,
            account=account,
            instrument=instrument,
            entry_execution_id=entry_execution_id,
        )
    except Exception:
        log.exception(
            "virtual targets simulation failed for %s/%s/%s",
            account,
            instrument,
            entry_execution_id,
        )
