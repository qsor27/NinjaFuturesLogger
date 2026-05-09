"""Virtual targets HTTP API.

Endpoints under /api/virtual-targets/* and per-position routes under
/api/positions/<account>/<instrument>/<entry_execution_id>/virtual-targets/*.

This file holds the settings endpoints (Task 15). Per-position outcomes,
overrides, stats, and needs-review land in Tasks 16 and 17.
"""

from __future__ import annotations

import json
from pathlib import Path

from flask import Blueprint, jsonify, request
from pydantic import ValidationError

from config import Config
from logging_config import get_logger
from models.execution import Execution
from models.virtual_target import VirtualTargetSettings
from services.positions import build_positions
from services.virtual_targets_config import (
    delete_settings,
    get_settings,
    list_settings,
    upsert_settings,
)
from services.virtual_targets_db import enqueue_simulation, mark_outcomes_stale

log = get_logger("routes.virtual_targets")


def build_virtual_targets_blueprint(config: Config, services) -> Blueprint:
    bp = Blueprint("virtual_targets", __name__, url_prefix="/api")
    db_path = Path(config.db_path)

    @bp.get("/virtual-targets/settings")
    def list_all():
        rows = list_settings(db_path)
        return jsonify({"settings": [_settings_to_dict(s) for s in rows]})

    @bp.get("/virtual-targets/settings/<account>/<instrument>")
    def get_one(account: str, instrument: str):
        s = get_settings(db_path, account=account, instrument=instrument)
        if s is None:
            return jsonify({"error": "not_found"}), 404
        return jsonify({"settings": _settings_to_dict(s)})

    @bp.put("/virtual-targets/settings/<account>/<instrument>")
    def put_one(account: str, instrument: str):
        body = request.get_json(force=True, silent=True) or {}
        body["account"] = account
        body["instrument"] = instrument
        try:
            # Use model_validate_json so enum string values (e.g. "session_end")
            # are coerced under StrictModel's strict=True config.
            settings = VirtualTargetSettings.model_validate_json(json.dumps(body))
        except ValidationError as e:
            return (
                jsonify(
                    {
                        "error": "validation",
                        "details": e.errors(include_url=False, include_context=False),
                    }
                ),
                400,
            )

        stored = upsert_settings(db_path, settings)
        mark_outcomes_stale(db_path, account=account, instrument=instrument)
        requeued = _requeue_closed_positions(
            db_path,
            services.pool,
            account=account,
            instrument=instrument,
        )
        return jsonify(
            {
                "settings": _settings_to_dict(stored),
                "requeued_positions": requeued,
            }
        )

    @bp.delete("/virtual-targets/settings/<account>/<instrument>")
    def delete_one(account: str, instrument: str):
        delete_settings(db_path, account=account, instrument=instrument)
        return "", 204

    @bp.get("/positions/<account>/<instrument>/<entry_execution_id>/virtual-targets")
    def get_position_outcomes(account: str, instrument: str, entry_execution_id: str):
        from services.virtual_targets_db import list_outcomes_for_position

        outcomes = list_outcomes_for_position(
            db_path,
            account=account,
            instrument=instrument,
            entry_execution_id=entry_execution_id,
        )
        if not outcomes:
            return jsonify({"error": "not_found"}), 404

        settings = get_settings(db_path, account=account, instrument=instrument)
        overrides = _list_overrides(db_path, account, instrument, entry_execution_id)
        outcome_dicts = [_outcome_to_dict(o, settings, overrides.get(o.target_n)) for o in outcomes]

        # Build position summary by recomputing build_positions for the pair.
        position_summary = None
        positions = _build_positions_for(db_path, account, instrument)
        for p in positions:
            if p.entry_execution_id == entry_execution_id:
                position_summary = {
                    "account": p.account,
                    "instrument": p.instrument,
                    "entry_execution_id": p.entry_execution_id,
                    "entry_price": p.entry_price,
                    "side": p.side,
                }
                break

        return jsonify(
            {
                "position": position_summary,
                "settings_revision": settings.settings_revision if settings else 0,
                "outcomes": outcome_dicts,
            }
        )

    @bp.post(
        "/positions/<account>/<instrument>/<entry_execution_id>/virtual-targets"
        "/<int:target_n>/override"
    )
    def post_override(account: str, instrument: str, entry_execution_id: str, target_n: int):
        from datetime import UTC, datetime

        from db import connect
        from services.virtual_targets_db import list_outcomes_for_position

        body = request.get_json(force=True, silent=True) or {}
        resolved_as = body.get("resolved_as")
        if resolved_as not in ("hit", "miss"):
            return jsonify({"error": "invalid_resolved_as"}), 400

        outcomes = list_outcomes_for_position(
            db_path,
            account=account,
            instrument=instrument,
            entry_execution_id=entry_execution_id,
        )
        match = next((o for o in outcomes if o.target_n == target_n), None)
        if match is None:
            return jsonify({"error": "not_found"}), 404
        if match.status.value != "ambiguous":
            return (
                jsonify({"error": "not_ambiguous", "status": match.status.value}),
                409,
            )

        conn = connect(db_path)
        try:
            conn.execute(
                "INSERT INTO virtual_target_overrides "
                "(account, instrument, entry_execution_id, target_n, "
                " resolved_as, resolved_at, resolved_by) "
                "VALUES (?,?,?,?,?,?, 'user') "
                "ON CONFLICT(account, instrument, entry_execution_id, target_n) "
                "DO UPDATE SET resolved_as=excluded.resolved_as, "
                "  resolved_at=excluded.resolved_at",
                (
                    account,
                    instrument,
                    entry_execution_id,
                    target_n,
                    resolved_as,
                    datetime.now(UTC).isoformat(),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return jsonify({"ok": True})

    @bp.delete(
        "/positions/<account>/<instrument>/<entry_execution_id>/virtual-targets"
        "/<int:target_n>/override"
    )
    def delete_override(account: str, instrument: str, entry_execution_id: str, target_n: int):
        from db import connect

        conn = connect(db_path)
        try:
            conn.execute(
                "DELETE FROM virtual_target_overrides "
                "WHERE account=? AND instrument=? AND entry_execution_id=? "
                "  AND target_n=?",
                (account, instrument, entry_execution_id, target_n),
            )
            conn.commit()
        finally:
            conn.close()
        return "", 204

    return bp


def _settings_to_dict(s: VirtualTargetSettings) -> dict:
    return {
        "account": s.account,
        "instrument": s.instrument,
        "enabled": s.enabled,
        "target_distances_pts": s.target_distances_pts,
        "be_offset_pts": s.be_offset_pts,
        "watch_window_mode": s.watch_window_mode.value,
        "trailing_mode": s.trailing_mode.value,
        "ambiguous_policy": s.ambiguous_policy.value,
        "runner_contracts": s.runner_contracts,
        "runner_commission_per_side": s.runner_commission_per_side,
        "settings_revision": s.settings_revision,
    }


def _requeue_closed_positions(db_path: Path, executor, *, account: str, instrument: str) -> int:
    """Build positions for (account, instrument) and enqueue simulation for
    every closed one. Returns count enqueued."""
    from db import connect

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
    positions, _ = build_positions(executions)
    requeued = 0
    for p in positions:
        if p.exit_time is None:
            continue
        enqueue_simulation(
            executor,
            db_path,
            account=account,
            instrument=instrument,
            entry_execution_id=p.entry_execution_id,
        )
        requeued += 1
    return requeued


def _list_overrides(db_path, account, instrument, entry_execution_id) -> dict:
    from db import connect

    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM virtual_target_overrides "
            "WHERE account=? AND instrument=? AND entry_execution_id=?",
            (account, instrument, entry_execution_id),
        ).fetchall()
    finally:
        conn.close()
    return {r["target_n"]: dict(r) for r in rows}


def _apply_policy(status_value: str, policy_value: str, override_resolved_as: str | None) -> str:
    if status_value != "ambiguous":
        return status_value
    if override_resolved_as is not None:
        return override_resolved_as
    if policy_value == "conservative":
        return "miss"
    if policy_value == "optimistic":
        return "hit"
    return "ambiguous"  # exclude — preserved


def _outcome_to_dict(o, settings, override_row) -> dict:
    override = None
    if override_row:
        override = {
            "resolved_as": override_row["resolved_as"],
            "resolved_at": override_row["resolved_at"],
            "resolved_by": override_row["resolved_by"],
        }
    policy_value = settings.ambiguous_policy.value if settings else "conservative"
    applied = _apply_policy(
        o.status.value,
        policy_value,
        override["resolved_as"] if override else None,
    )
    return {
        "target_n": o.target_n,
        "target_price": o.target_price,
        "status": o.status.value,
        "hit_phase": o.hit_phase,
        "hit_time": o.hit_time.isoformat() if o.hit_time else None,
        "runner_pnl_if_hit": o.runner_pnl_if_hit,
        "runner_pnl_if_miss": o.runner_pnl_if_miss,
        "applied_status": applied,
        "override": override,
    }


def _build_positions_for(db_path, account: str, instrument: str):
    from db import connect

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
    positions, _ = build_positions(executions)
    return positions
