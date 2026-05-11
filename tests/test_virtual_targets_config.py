from pathlib import Path

import pytest

from db import connect
from migrations import run_migrations
from models.virtual_target import (
    AmbiguousPolicy,
    TrailingMode,
    VirtualTargetSettings,
    WatchWindowMode,
)
from services.virtual_targets_config import (
    delete_settings,
    get_settings,
    list_settings,
    upsert_settings,
)


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "t.db"
    conn = connect(p)
    try:
        run_migrations(conn, Path("migrations"))
        conn.commit()
    finally:
        conn.close()
    return p


def _s(**ov):
    base = dict(
        account="*",
        instrument="MNQ",
        enabled=True,
        target_distances_pts=[20.0, 35.0],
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


def test_get_returns_none_when_missing(db):
    assert get_settings(db, account="*", instrument="MNQ") is None


def test_upsert_then_get(db):
    upsert_settings(db, _s())
    out = get_settings(db, account="*", instrument="MNQ")
    assert out is not None
    assert out.target_distances_pts == [20.0, 35.0]
    assert out.settings_revision == 1


def test_upsert_increments_revision_on_update(db):
    upsert_settings(db, _s())
    upsert_settings(db, _s(target_distances_pts=[20.0, 35.0, 50.0]))
    out = get_settings(db, account="*", instrument="MNQ")
    assert out.target_distances_pts == [20.0, 35.0, 50.0]
    assert out.settings_revision == 2


def test_list_returns_all_rows(db):
    upsert_settings(db, _s(instrument="MNQ"))
    upsert_settings(db, _s(instrument="MES"))
    rows = list_settings(db)
    assert sorted(r.instrument for r in rows) == ["MES", "MNQ"]


def test_delete_removes_row(db):
    upsert_settings(db, _s())
    delete_settings(db, account="*", instrument="MNQ")
    assert get_settings(db, account="*", instrument="MNQ") is None


def test_get_settings_falls_back_to_wildcard(db):
    upsert_settings(db, _s(account="*"))
    # Lookup with a real account should fall back to the * row
    out = get_settings(db, account="Sim101", instrument="MNQ")
    assert out is not None
    assert out.account == "Sim101"  # account substituted for caller consistency
    assert out.target_distances_pts == [20.0, 35.0]


def test_get_settings_real_account_beats_wildcard(db):
    upsert_settings(db, _s(account="*", target_distances_pts=[10.0]))
    upsert_settings(db, _s(account="Sim101", target_distances_pts=[20.0, 35.0]))
    out = get_settings(db, account="Sim101", instrument="MNQ")
    assert out.target_distances_pts == [20.0, 35.0]
    out2 = get_settings(db, account="Other", instrument="MNQ")
    assert out2.target_distances_pts == [10.0]
    assert out2.account == "Other"
