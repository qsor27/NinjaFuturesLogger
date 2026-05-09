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
