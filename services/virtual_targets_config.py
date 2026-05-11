"""Per-instrument settings for virtual profit targets.

Settings_revision is bumped on every upsert; downstream code uses it to detect
stale outcomes and trigger re-simulation.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from db import connect
from models.virtual_target import (
    AmbiguousPolicy,
    TrailingMode,
    VirtualTargetSettings,
    WatchWindowMode,
)


def _row_to_settings(row) -> VirtualTargetSettings:
    return VirtualTargetSettings(
        account=row["account"],
        instrument=row["instrument"],
        enabled=bool(row["enabled"]),
        target_distances_pts=json.loads(row["target_distances_pts"]),
        be_offset_pts=row["be_offset_pts"],
        watch_window_mode=WatchWindowMode(row["watch_window_mode"]),
        trailing_mode=TrailingMode(row["trailing_mode"]),
        ambiguous_policy=AmbiguousPolicy(row["ambiguous_policy"]),
        runner_contracts=row["runner_contracts"],
        runner_commission_per_side=row["runner_commission_per_side"],
        settings_revision=row["settings_revision"],
    )


def get_settings(db_path: Path, *, account: str, instrument: str) -> VirtualTargetSettings | None:
    """Look up settings with wildcard fallback semantics.

    1. Exact match on (account, instrument) wins.
    2. If account != "*" and no exact row, fall back to ("*", instrument).
       The returned model has its `account` field substituted with the
       requested real account so downstream code sees consistent identity.
    3. Otherwise None.
    """
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM virtual_target_settings WHERE account=? AND instrument=?",
            (account, instrument),
        ).fetchone()
        if row is None and account != "*":
            row = conn.execute(
                "SELECT * FROM virtual_target_settings WHERE account=? AND instrument=?",
                ("*", instrument),
            ).fetchone()
            if row is not None:
                return _row_to_settings(row).model_copy(update={"account": account})
    finally:
        conn.close()
    return _row_to_settings(row) if row else None


def list_settings(db_path: Path) -> list[VirtualTargetSettings]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM virtual_target_settings ORDER BY instrument, account"
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_settings(r) for r in rows]


def upsert_settings(db_path: Path, s: VirtualTargetSettings) -> VirtualTargetSettings:
    """Upsert; bumps settings_revision by 1 on every call.

    Returns the stored model with the updated revision.
    """
    now_iso = datetime.now(UTC).isoformat()
    conn = connect(db_path)
    try:
        cur = conn.execute(
            "SELECT settings_revision FROM virtual_target_settings "
            "WHERE account=? AND instrument=?",
            (s.account, s.instrument),
        ).fetchone()
        next_rev = (cur["settings_revision"] + 1) if cur else 1
        conn.execute(
            "INSERT INTO virtual_target_settings ("
            "  account, instrument, enabled, target_distances_pts, be_offset_pts,"
            "  watch_window_mode, trailing_mode, ambiguous_policy,"
            "  runner_contracts, runner_commission_per_side,"
            "  settings_revision, updated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(account, instrument) DO UPDATE SET "
            "  enabled=excluded.enabled,"
            "  target_distances_pts=excluded.target_distances_pts,"
            "  be_offset_pts=excluded.be_offset_pts,"
            "  watch_window_mode=excluded.watch_window_mode,"
            "  trailing_mode=excluded.trailing_mode,"
            "  ambiguous_policy=excluded.ambiguous_policy,"
            "  runner_contracts=excluded.runner_contracts,"
            "  runner_commission_per_side=excluded.runner_commission_per_side,"
            "  settings_revision=excluded.settings_revision,"
            "  updated_at=excluded.updated_at",
            (
                s.account,
                s.instrument,
                int(s.enabled),
                json.dumps(s.target_distances_pts),
                s.be_offset_pts,
                s.watch_window_mode.value,
                s.trailing_mode.value,
                s.ambiguous_policy.value,
                s.runner_contracts,
                s.runner_commission_per_side,
                next_rev,
                now_iso,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return s.model_copy(update={"settings_revision": next_rev})


def delete_settings(db_path: Path, *, account: str, instrument: str) -> int:
    conn = connect(db_path)
    try:
        cur = conn.execute(
            "DELETE FROM virtual_target_settings WHERE account=? AND instrument=?",
            (account, instrument),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()
