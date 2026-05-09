from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from models.virtual_target import (
    AmbiguousPolicy,
    OutcomeStatus,
    TargetOutcome,
    TrailingMode,
    VirtualTargetSettings,
    WatchWindowMode,
)


def _settings(**overrides):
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
    base.update(overrides)
    return VirtualTargetSettings(**base)


def test_settings_basic_construction():
    s = _settings()
    assert s.target_distances_pts == [20.0, 35.0]
    assert s.watch_window_mode == WatchWindowMode.SESSION_END


def test_settings_rejects_unsorted_distances():
    with pytest.raises(ValidationError):
        _settings(target_distances_pts=[35.0, 20.0])


def test_settings_rejects_duplicate_distances():
    with pytest.raises(ValidationError):
        _settings(target_distances_pts=[20.0, 20.0])


def test_settings_rejects_nonpositive_distance():
    with pytest.raises(ValidationError):
        _settings(target_distances_pts=[0.0, 20.0])
    with pytest.raises(ValidationError):
        _settings(target_distances_pts=[-5.0, 20.0])


def test_settings_rejects_nonpositive_runner_contracts():
    with pytest.raises(ValidationError):
        _settings(runner_contracts=0.0)


def test_settings_rejects_negative_commission():
    with pytest.raises(ValidationError):
        _settings(runner_commission_per_side=-1.0)


def test_settings_rejects_extra_fields():
    with pytest.raises(ValidationError):
        VirtualTargetSettings(
            account="*",
            instrument="MNQ",
            enabled=True,
            target_distances_pts=[20.0],
            be_offset_pts=0.0,
            watch_window_mode=WatchWindowMode.SESSION_END,
            trailing_mode=TrailingMode.NONE,
            ambiguous_policy=AmbiguousPolicy.CONSERVATIVE,
            runner_contracts=1.0,
            runner_commission_per_side=0.0,
            settings_revision=1,
            extra_field="nope",
        )


def test_outcome_basic_construction():
    o = TargetOutcome(
        account="*",
        instrument="MNQ",
        entry_execution_id="exec-1",
        target_n=2,
        target_price=21020.0,
        status=OutcomeStatus.HIT,
        hit_phase=2,
        hit_time=datetime(2026, 4, 23, 10, 42, tzinfo=UTC),
        bar_resolution_secs=60,
        runner_pnl_if_hit=40.0,
        runner_pnl_if_miss=-2.5,
        settings_revision=1,
        computed_at=datetime(2026, 4, 23, 10, 43, tzinfo=UTC),
    )
    assert o.status == OutcomeStatus.HIT
    assert o.hit_phase == 2


def test_outcome_rejects_invalid_hit_phase():
    with pytest.raises(ValidationError):
        TargetOutcome(
            account="*",
            instrument="MNQ",
            entry_execution_id="exec-1",
            target_n=2,
            target_price=21020.0,
            status=OutcomeStatus.HIT,
            hit_phase=3,  # only 1 or 2 allowed
            hit_time=None,
            bar_resolution_secs=60,
            runner_pnl_if_hit=0.0,
            runner_pnl_if_miss=0.0,
            settings_revision=1,
            computed_at=datetime(2026, 4, 23, 10, 43, tzinfo=UTC),
        )
