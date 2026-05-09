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
