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
