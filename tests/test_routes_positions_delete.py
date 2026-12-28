from pathlib import Path

import pytest
from flask import Flask

from db import connect
from migrations import run_migrations
from routes.positions import build_positions_blueprint
from services import positions_service
from services.db_backup import BackupError
from services.import_db import bulk_insert_executions
from tests.conftest import make_execution


@pytest.fixture
def app(tmp_path: Path):
    db_path = tmp_path / "t.db"
    conn = connect(db_path)
    run_migrations(conn, Path("migrations"))
    conn.close()
    app = Flask(__name__)
    app.config["FTL_DB_PATH"] = str(db_path)
    app.register_blueprint(build_positions_blueprint())
    return app.test_client(), db_path


def _ex(eid, side, qty, ts, *, account="A", instrument="MNQ", position_after="1 L", **kw):
    entry_exit = kw.pop("entry_exit", "Entry")
    return make_execution(
        eid,
        account=account,
        instrument=instrument,
        timestamp=ts,
        side=side,
        original_action=side,
        quantity=qty,
        entry_exit=entry_exit,
        position_after=position_after,
        imported_at=ts,
        **kw,
    )


def _roundtrip(prefix, account, ts, instrument="MNQ"):
    return [
        _ex(f"{prefix}1", "Buy", 1, ts, account=account, instrument=instrument),
        _ex(
            f"{prefix}2",
            "Sell",
            1,
            ts + 10,
            account=account,
            instrument=instrument,
            entry_exit="Exit",
            position_after="-",
        ),
    ]


def _seed(db_path, execs):
    conn = connect(db_path)
    try:
        bulk_insert_executions(conn, execs)
    finally:
        conn.close()


def _ids(db_path):
    conn = connect(db_path)
    try:
        return {r[0] for r in conn.execute("SELECT nt_execution_id FROM executions")}
    finally:
        conn.close()


def _backups(db_path):
    d = Path(db_path).parent / "backups"
    return sorted(d.glob("*.db")) if d.exists() else []


def _key(account, instrument, eid):
    return {"account": account, "instrument": instrument, "entry_execution_id": eid}


def _two_accounts(db_path):
    _seed(db_path, _roundtrip("a", "A", 100) + _roundtrip("b", "A", 300) + _roundtrip("c", "B", 100))


def test_explicit_delete_removes_positions(app):
    client, db = app
    _two_accounts(db)
    resp = client.post("/api/positions/delete", json={"positions": [_key("A", "MNQ", "a1")]})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["deleted_positions"] == 1
    assert body["deleted_executions"] == 2
    assert body["backup"].endswith(".db")
    assert _ids(db) == {"b1", "b2", "c1", "c2"}
    listed = client.get("/api/positions").get_json()["positions"]
    assert "a1" not in {p["entry_execution_id"] for p in listed}
    assert client.get("/api/positions/A/MNQ/a1").status_code == 404
    assert client.get("/api/positions/A/MNQ/b1").status_code == 200


def test_filter_delete_account_only(app):
    client, db = app
    _two_accounts(db)
    resp = client.post("/api/positions/delete", json={"filter": {"account": ["A"]}})
    assert resp.status_code == 200
    assert resp.get_json()["deleted_positions"] == 2
    assert _ids(db) == {"c1", "c2"}


def test_filter_delete_applies_all_fields(app):
    client, db = app
    _seed(db, _roundtrip("a", "A", 100, "MNQ") + _roundtrip("e", "A", 300, "ES"))
    resp = client.post(
        "/api/positions/delete",
        json={"filter": {"account": ["A"], "instrument": "ES", "side": "Long", "outcome": ""}},
    )
    assert resp.status_code == 200
    assert _ids(db) == {"a1", "a2"}


def test_filter_expected_count_mismatch_409(app):
    client, db = app
    _two_accounts(db)
    resp = client.post(
        "/api/positions/delete", json={"filter": {"account": ["A"]}, "expected_count": 5}
    )
    assert resp.status_code == 409
    assert len(_ids(db)) == 6
    assert _backups(db) == []


def test_filter_expected_count_match(app):
    client, db = app
    _two_accounts(db)
    resp = client.post(
        "/api/positions/delete", json={"filter": {"account": ["A"]}, "expected_count": 2}
    )
    assert resp.status_code == 200


@pytest.mark.parametrize("flt", [{}, {"account": []}, {"instrument": "MNQ"}])
def test_filter_without_account_400(app, flt):
    client, db = app
    _two_accounts(db)
    resp = client.post("/api/positions/delete", json={"filter": flt})
    assert resp.status_code == 400
    assert "error" in resp.get_json()
    assert len(_ids(db)) == 6


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {},
        {"positions": []},
        {"positions": "a1"},
        {"positions": [{"account": "A"}]},
        {"positions": [_key("A", "MNQ", "a1")], "filter": {"account": ["A"]}},
        {"filter": {"account": ["A"], "side": "Sideways"}},
        {"filter": {"account": ["A"], "bogus": 1}},
        {"filter": "A"},
        {"filter": {"account": ["A"]}, "expected_count": "2"},
        {"positions": [_key("A", "MNQ", "a1")], "preview": "yes"},
    ],
)
def test_invalid_bodies_400(app, body):
    client, db = app
    _two_accounts(db)
    resp = client.post("/api/positions/delete", json=body)
    assert resp.status_code == 400
    assert "error" in resp.get_json()
    assert len(_ids(db)) == 6
    assert _backups(db) == []


def test_malformed_json_400(app):
    client, db = app
    resp = client.post("/api/positions/delete", data="{nope", content_type="application/json")
    assert resp.status_code == 400


def test_unknown_position_404_is_atomic(app):
    client, db = app
    _two_accounts(db)
    resp = client.post(
        "/api/positions/delete",
        json={"positions": [_key("A", "MNQ", "a1"), _key("A", "MNQ", "nope")]},
    )
    assert resp.status_code == 404
    assert "error" in resp.get_json()
    assert len(_ids(db)) == 6
    assert _backups(db) == []


def test_failure_mid_delete_rolls_back(app, monkeypatch):
    client, db = app
    _two_accounts(db)

    def boom(*a, **k):
        raise RuntimeError("injected")

    monkeypatch.setattr(positions_service, "delete_issues_for_executions", boom)
    resp = client.post("/api/positions/delete", json={"filter": {"account": ["A"]}})
    assert resp.status_code == 500
    assert "error" in resp.get_json()
    assert len(_ids(db)) == 6
    conn = connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM deleted_executions").fetchone()[0] == 0
    finally:
        conn.close()


def test_backup_failure_500_deletes_nothing(app, monkeypatch):
    client, db = app
    _two_accounts(db)

    def fail(*a, **k):
        raise BackupError("disk full")

    monkeypatch.setattr(positions_service, "backup_database", fail)
    resp = client.post("/api/positions/delete", json={"filter": {"account": ["A"]}})
    assert resp.status_code == 500
    assert "disk full" in resp.get_json()["error"]
    assert len(_ids(db)) == 6


def test_reversal_split_halves_and_shared_position(app):
    client, db = app
    _seed(
        db,
        [
            _ex("r1", "Buy", 1, 100, position_after="1 L"),
            _ex("r2", "Sell", 2, 200, entry_exit="Exit", position_after="1 S"),
            _ex("r3", "Buy", 1, 300, entry_exit="Exit", position_after="-"),
        ],
    )
    # Positions: r1 (long, closed by r2#close) and r2#open (short, closed by r3).
    preview = client.post(
        "/api/positions/delete",
        json={"positions": [_key("A", "MNQ", "r1")], "preview": True},
    ).get_json()
    assert preview == {"positions": 1, "executions": 2, "affected_unselected": 1}
    assert _ids(db) == {"r1", "r2", "r3"}
    assert _backups(db) == []

    resp = client.post("/api/positions/delete", json={"positions": [_key("A", "MNQ", "r1")]})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["deleted_positions"] == 1
    assert body["deleted_executions"] == 2  # r1 and the real row behind r2#close
    assert _ids(db) == {"r3"}


def test_preview_filter_mode_changes_nothing(app):
    client, db = app
    _two_accounts(db)
    resp = client.post(
        "/api/positions/delete",
        json={"filter": {"account": ["A"]}, "expected_count": 99, "preview": True},
    )
    assert resp.status_code == 200
    assert resp.get_json() == {"positions": 2, "executions": 4, "affected_unselected": 0}
    assert len(_ids(db)) == 6
    assert _backups(db) == []


def test_response_includes_backup_that_holds_deleted_rows(app):
    client, db = app
    _two_accounts(db)
    body = client.post(
        "/api/positions/delete", json={"positions": [_key("A", "MNQ", "a1")]}
    ).get_json()
    backup = Path(db).parent / "backups" / body["backup"]
    conn = connect(backup)
    try:
        ids = {r[0] for r in conn.execute("SELECT nt_execution_id FROM executions")}
    finally:
        conn.close()
    assert ids == {"a1", "a2", "b1", "b2", "c1", "c2"}
