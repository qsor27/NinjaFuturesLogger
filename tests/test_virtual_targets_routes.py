from pathlib import Path

import pytest


@pytest.fixture
def client(tmp_config):
    """Builds the app via create_app and returns (test_client, db_path)."""
    from app import create_app

    app, _services = create_app(tmp_config, start_background=False)
    return app.test_client(), Path(tmp_config.db_path)


def test_healthz_includes_virtual_targets_counters(client):
    c, _db = client
    resp = c.get("/healthz")
    assert resp.status_code in (200, 503)
    payload = resp.get_json()
    assert "virtual_targets" in payload
    vt = payload["virtual_targets"]
    assert {"pending", "incomplete", "stale_outcomes"} <= set(vt.keys())
    for k in ("pending", "incomplete", "stale_outcomes"):
        assert isinstance(vt[k], int)


def _payload(**ov):
    base = {
        "account": "*",
        "instrument": "MNQ",
        "enabled": True,
        "target_distances_pts": [20.0, 35.0],
        "be_offset_pts": 1.0,
        "watch_window_mode": "session_end",
        "trailing_mode": "none",
        "ambiguous_policy": "conservative",
        "runner_contracts": 1.0,
        "runner_commission_per_side": 0.5,
        "settings_revision": 1,
    }
    base.update(ov)
    return base


def test_get_settings_returns_404_when_missing(client):
    c, _ = client
    resp = c.get("/api/virtual-targets/settings/%2A/MNQ")
    assert resp.status_code == 404


def test_put_settings_creates_row(client):
    c, _ = client
    resp = c.put("/api/virtual-targets/settings/%2A/MNQ", json=_payload())
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["settings"]["target_distances_pts"] == [20.0, 35.0]
    assert "requeued_positions" in body


def test_put_settings_rejects_unsorted_distances(client):
    c, _ = client
    resp = c.put(
        "/api/virtual-targets/settings/%2A/MNQ",
        json=_payload(target_distances_pts=[35.0, 20.0]),
    )
    assert resp.status_code == 400


def test_list_settings(client):
    c, _ = client
    c.put("/api/virtual-targets/settings/%2A/MNQ", json=_payload(instrument="MNQ"))
    c.put("/api/virtual-targets/settings/%2A/MES", json=_payload(instrument="MES"))
    resp = c.get("/api/virtual-targets/settings")
    assert resp.status_code == 200
    body = resp.get_json()
    assert len(body["settings"]) == 2


def test_delete_settings(client):
    c, _ = client
    c.put("/api/virtual-targets/settings/%2A/MNQ", json=_payload())
    resp = c.delete("/api/virtual-targets/settings/%2A/MNQ")
    assert resp.status_code == 204
    resp = c.get("/api/virtual-targets/settings/%2A/MNQ")
    assert resp.status_code == 404


# Helpers used by per-position tests

_EPOCH_INT = 1777127400  # int(datetime(2026, 4, 23, 14, 30, tzinfo=UTC).timestamp())


def _seed_for_hit_outcome(db_path):
    """Seed exec rows + bars + settings + run sim. Outcome will be HIT."""
    from db import connect
    from models.virtual_target import (
        AmbiguousPolicy,
        TrailingMode,
        VirtualTargetSettings,
        WatchWindowMode,
    )
    from services.virtual_targets_config import upsert_settings
    from services.virtual_targets_db import run_simulation_for_position

    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO executions (nt_execution_id, account, instrument, "
            "  timestamp, side, original_action, quantity, price, commission, "
            "  entry_exit, position_after, source_order_id, source_filename, "
            "  imported_at) VALUES "
            "  ('exec-entry','*','MNQ',?,'Buy','Buy',1,21000.0,0.5,'Entry',NULL,NULL,'t.csv',?), "
            "  ('exec-exit','*','MNQ',?,'Sell','Sell',1,21010.0,0.5,'Exit',NULL,NULL,'t.csv',?)",
            (_EPOCH_INT, _EPOCH_INT, _EPOCH_INT + 5 * 60, _EPOCH_INT),
        )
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

    upsert_settings(
        db_path,
        VirtualTargetSettings(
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
        ),
    )
    run_simulation_for_position(
        db_path, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )


def _seed_for_ambiguous_outcome(db_path):
    """Same seed shape but bar 6 reaches both TP2 and BE -> AMBIGUOUS."""
    from db import connect
    from models.virtual_target import (
        AmbiguousPolicy,
        TrailingMode,
        VirtualTargetSettings,
        WatchWindowMode,
    )
    from services.virtual_targets_config import upsert_settings
    from services.virtual_targets_db import run_simulation_for_position

    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO executions (nt_execution_id, account, instrument, "
            "  timestamp, side, original_action, quantity, price, commission, "
            "  entry_exit, position_after, source_order_id, source_filename, "
            "  imported_at) VALUES "
            "  ('exec-entry','*','MNQ',?,'Buy','Buy',1,21000.0,0.5,'Entry',NULL,NULL,'t.csv',?), "
            "  ('exec-exit','*','MNQ',?,'Sell','Sell',1,21010.0,0.5,'Exit',NULL,NULL,'t.csv',?)",
            (_EPOCH_INT, _EPOCH_INT, _EPOCH_INT + 5 * 60, _EPOCH_INT),
        )
        # Bar 6 high=21021 (>= TP2=21020) AND low=21000 (<= BE=21001) -> tie
        for i, (h, lo) in enumerate(
            [
                (21005, 20999),
                (21010, 21002),
                (21010, 21008),
                (21010, 21008),
                (21010, 21008),
                (21015, 21009),
                (21021, 21000),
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

    upsert_settings(
        db_path,
        VirtualTargetSettings(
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
        ),
    )
    run_simulation_for_position(
        db_path, account="*", instrument="MNQ", entry_execution_id="exec-entry"
    )


def test_get_position_outcomes_returns_404_when_no_outcomes(client):
    c, _ = client
    resp = c.get("/api/positions/%2A/MNQ/exec-entry/virtual-targets")
    assert resp.status_code == 404


def test_get_position_outcomes_returns_hit_with_applied_status(client):
    c, db = client
    _seed_for_hit_outcome(db)
    resp = c.get("/api/positions/%2A/MNQ/exec-entry/virtual-targets")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["position"]["entry_price"] == 21000.0
    assert body["position"]["side"] == "Long"
    assert body["outcomes"][0]["status"] == "hit"
    assert body["outcomes"][0]["applied_status"] == "hit"
    assert body["outcomes"][0]["override"] is None


def test_post_override_409_when_not_ambiguous(client):
    c, db = client
    _seed_for_hit_outcome(db)
    resp = c.post(
        "/api/positions/%2A/MNQ/exec-entry/virtual-targets/2/override",
        json={"resolved_as": "miss"},
    )
    assert resp.status_code == 409


def test_post_override_400_when_invalid_resolved_as(client):
    c, db = client
    _seed_for_ambiguous_outcome(db)
    resp = c.post(
        "/api/positions/%2A/MNQ/exec-entry/virtual-targets/2/override",
        json={"resolved_as": "skip"},
    )
    assert resp.status_code == 400


def test_post_override_succeeds_for_ambiguous(client):
    c, db = client
    _seed_for_ambiguous_outcome(db)
    resp = c.post(
        "/api/positions/%2A/MNQ/exec-entry/virtual-targets/2/override",
        json={"resolved_as": "hit"},
    )
    assert resp.status_code == 200
    resp = c.get("/api/positions/%2A/MNQ/exec-entry/virtual-targets")
    o = resp.get_json()["outcomes"][0]
    assert o["status"] == "ambiguous"
    assert o["applied_status"] == "hit"
    assert o["override"]["resolved_as"] == "hit"


def test_delete_override_reverts_to_policy(client):
    c, db = client
    _seed_for_ambiguous_outcome(db)
    c.post(
        "/api/positions/%2A/MNQ/exec-entry/virtual-targets/2/override",
        json={"resolved_as": "hit"},
    )
    resp = c.delete("/api/positions/%2A/MNQ/exec-entry/virtual-targets/2/override")
    assert resp.status_code == 204
    resp = c.get("/api/positions/%2A/MNQ/exec-entry/virtual-targets")
    o = resp.get_json()["outcomes"][0]
    # Conservative policy: ambiguous -> miss
    assert o["status"] == "ambiguous"
    assert o["applied_status"] == "miss"
    assert o["override"] is None


def test_post_override_404_when_target_n_unknown(client):
    c, db = client
    _seed_for_ambiguous_outcome(db)
    resp = c.post(
        "/api/positions/%2A/MNQ/exec-entry/virtual-targets/9/override",
        json={"resolved_as": "hit"},
    )
    assert resp.status_code == 404


def test_stats_returns_per_target_aggregates_for_hit(client):
    c, db = client
    _seed_for_hit_outcome(db)
    resp = c.get("/api/virtual-targets/stats?instrument=MNQ&account=%2A")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["instrument"] == "MNQ"
    assert body["n_positions"] >= 1
    assert len(body["by_target"]) == 1
    bt = body["by_target"][0]
    assert bt["target_n"] == 2
    assert bt["hit"] == 1
    assert bt["miss"] == 0
    assert bt["applied_hit"] == 1
    assert bt["applied_miss"] == 0
    assert bt["hit_rate"] == pytest.approx(1.0)


def test_stats_conservative_policy_counts_ambiguous_as_miss(client):
    c, db = client
    _seed_for_ambiguous_outcome(db)  # default policy = conservative
    resp = c.get("/api/virtual-targets/stats?instrument=MNQ&account=%2A")
    bt = resp.get_json()["by_target"][0]
    assert bt["ambiguous"] == 1
    assert bt["applied_hit"] == 0
    assert bt["applied_miss"] == 1


def test_stats_override_beats_policy(client):
    c, db = client
    _seed_for_ambiguous_outcome(db)
    c.post(
        "/api/positions/%2A/MNQ/exec-entry/virtual-targets/2/override",
        json={"resolved_as": "hit"},
    )
    resp = c.get("/api/virtual-targets/stats?instrument=MNQ&account=%2A")
    bt = resp.get_json()["by_target"][0]
    # Conservative policy says miss, but override flips to hit
    assert bt["applied_hit"] == 1
    assert bt["applied_miss"] == 0


def test_stats_optimistic_policy_counts_ambiguous_as_hit(client):
    c, db = client
    # Seed ambiguous with optimistic policy
    from db import connect
    from models.virtual_target import (
        AmbiguousPolicy,
        TrailingMode,
        VirtualTargetSettings,
        WatchWindowMode,
    )
    from services.virtual_targets_config import upsert_settings
    from services.virtual_targets_db import run_simulation_for_position

    conn = connect(db)
    try:
        conn.execute(
            "INSERT INTO executions (nt_execution_id, account, instrument, "
            "  timestamp, side, original_action, quantity, price, commission, "
            "  entry_exit, position_after, source_order_id, source_filename, "
            "  imported_at) VALUES "
            "  ('exec-entry','*','MNQ',?,'Buy','Buy',1,21000.0,0.5,'Entry',NULL,NULL,'t.csv',?), "
            "  ('exec-exit','*','MNQ',?,'Sell','Sell',1,21010.0,0.5,'Exit',NULL,NULL,'t.csv',?)",
            (_EPOCH_INT, _EPOCH_INT, _EPOCH_INT + 5 * 60, _EPOCH_INT),
        )
        for i, (h, lo) in enumerate(
            [
                (21005, 20999),
                (21010, 21002),
                (21010, 21008),
                (21010, 21008),
                (21010, 21008),
                (21015, 21009),
                (21021, 21000),  # tie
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
    upsert_settings(
        db,
        VirtualTargetSettings(
            account="*",
            instrument="MNQ",
            enabled=True,
            target_distances_pts=[20.0],
            be_offset_pts=1.0,
            watch_window_mode=WatchWindowMode.SESSION_END,
            trailing_mode=TrailingMode.NONE,
            ambiguous_policy=AmbiguousPolicy.OPTIMISTIC,
            runner_contracts=1.0,
            runner_commission_per_side=0.5,
            settings_revision=1,
        ),
    )
    run_simulation_for_position(db, account="*", instrument="MNQ", entry_execution_id="exec-entry")
    resp = c.get("/api/virtual-targets/stats?instrument=MNQ&account=%2A")
    bt = resp.get_json()["by_target"][0]
    assert bt["ambiguous"] == 1
    assert bt["applied_hit"] == 1
    assert bt["applied_miss"] == 0


def test_needs_review_lists_ambiguous_without_override(client):
    c, db = client
    _seed_for_ambiguous_outcome(db)
    resp = c.get("/api/virtual-targets/needs-review?instrument=MNQ")
    assert resp.status_code == 200
    items = resp.get_json()["items"]
    assert len(items) == 1
    assert items[0]["entry_execution_id"] == "exec-entry"
    assert items[0]["target_n"] == 2

    c.post(
        "/api/positions/%2A/MNQ/exec-entry/virtual-targets/2/override",
        json={"resolved_as": "miss"},
    )
    resp = c.get("/api/virtual-targets/needs-review?instrument=MNQ")
    assert resp.get_json()["items"] == []


def test_stats_stale_count_reflects_revision_lag(client):
    """When settings revision is bumped after outcomes are computed, stale_count
    reflects the count of stale outcome rows."""
    c, db = client
    _seed_for_hit_outcome(db)

    # Initial state: stale_count == 0
    resp = c.get("/api/virtual-targets/stats?instrument=MNQ&account=%2A")
    assert resp.get_json()["stale_count"] == 0

    # Bump the settings revision by upserting the same settings again. We use
    # the service directly so the bump happens without re-running simulations
    # (which would refresh outcomes and zero out the lag).
    from models.virtual_target import (
        AmbiguousPolicy,
        TrailingMode,
        VirtualTargetSettings,
        WatchWindowMode,
    )
    from services.virtual_targets_config import upsert_settings

    upsert_settings(
        db,
        VirtualTargetSettings(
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
            settings_revision=1,  # ignored; service bumps deterministically
        ),
    )

    resp = c.get("/api/virtual-targets/stats?instrument=MNQ&account=%2A")
    assert resp.get_json()["stale_count"] == 1


def test_put_settings_enqueues_ohlc_fetch_per_position(client):
    """When settings PUT triggers re-queue, the route also submits OHLC
    fetches for each closed position's window."""
    c, db = client
    # Seed one closed position WITH bars + run a sim (gives us a row to re-queue).
    _seed_for_hit_outcome(db)
    # Wipe bars + outcomes so we can verify the fetch is enqueued on next PUT
    # (and the simulation has nothing to read).
    from db import connect

    conn = connect(db)
    try:
        conn.execute("DELETE FROM bars")
        conn.execute("DELETE FROM target_outcomes")
        conn.commit()
    finally:
        conn.close()

    # Capture fetch calls via a fake fetcher patched into app.config.
    calls = []

    def fake_fetch(*, db_path, instrument, timeframe, start, end, trigger):
        calls.append(
            {
                "instrument": instrument,
                "timeframe": timeframe,
                "start": start,
                "end": end,
                "trigger": trigger,
            }
        )

    c.application.config["FTL_OHLC_FETCH_FN"] = fake_fetch

    # PUT settings — triggers re-queue
    payload = {
        "account": "*",
        "instrument": "MNQ",
        "enabled": True,
        "target_distances_pts": [20.0],
        "be_offset_pts": 1.0,
        "watch_window_mode": "session_end",
        "trailing_mode": "none",
        "ambiguous_policy": "conservative",
        "runner_contracts": 1.0,
        "runner_commission_per_side": 0.5,
        "settings_revision": 1,
    }
    resp = c.put("/api/virtual-targets/settings/%2A/MNQ", json=payload)
    assert resp.status_code == 200

    # Drain the pool to let the submitted fetch task run
    services = c.application.config["BACKGROUND_SERVICES"]
    services.pool.shutdown(wait=True)

    # At least one fetch should have been enqueued for our position
    assert len(calls) >= 1, f"no fetch calls captured: {calls}"
    found = [c_ for c_ in calls if c_["instrument"] == "MNQ" and c_["timeframe"] == "1m"]
    assert len(found) >= 1
    assert found[0]["trigger"] == "virtual_targets"
