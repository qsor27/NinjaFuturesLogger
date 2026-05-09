from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from models.bar import Bar
from models.position import Position
from models.virtual_target import (
    AmbiguousPolicy,
    OutcomeStatus,
    TargetOutcome,
    TrailingMode,
    VirtualTargetSettings,
    WatchWindowMode,
)
from services.instruments import get_multiplier
from services.virtual_targets import simulate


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


_EPOCH = datetime(2026, 4, 23, 14, 30, tzinfo=UTC)
_EPOCH_INT = int(_EPOCH.timestamp())
_BAR_SECS = 60


def _bar(
    minute_offset: int,
    *,
    o: float,
    h: float,
    lo: float,
    c: float,
    instrument: str = "MNQ",
) -> Bar:
    return Bar(
        instrument=instrument,
        timeframe="1m",
        time=_EPOCH_INT + minute_offset * _BAR_SECS,
        open=o,
        high=h,
        low=lo,
        close=c,
        volume=0,
        source="test",
    )


def _long_position(
    *,
    entry_price: float = 21000.0,
    exit_price: float | None = 21010.0,
    quantity: int = 1,
    entry_offset_min: int = 0,
    exit_offset_min: int | None = 5,
    instrument: str = "MNQ",
    account: str = "*",
    entry_execution_id: str = "exec-1",
) -> Position:
    entry_time = _EPOCH_INT + entry_offset_min * _BAR_SECS
    exit_time = _EPOCH_INT + exit_offset_min * _BAR_SECS if exit_offset_min is not None else None
    return Position(
        account=account,
        instrument=instrument,
        entry_execution_id=entry_execution_id,
        side="Long",
        quantity=quantity,
        entry_price=entry_price,
        exit_price=exit_price,
        entry_time=entry_time,
        exit_time=exit_time,
        points_pnl=None,
        dollars_pnl=None,
        commission=0.0,
        duration_minutes=None,
        execution_ids=[entry_execution_id],
    )


def _short_position(
    *,
    entry_price: float = 21000.0,
    exit_price: float | None = 20990.0,
    **kw,
) -> Position:
    p = _long_position(entry_price=entry_price, exit_price=exit_price, **kw)
    return p.model_copy(update={"side": "Short"})


def test_engine_long_clean_phase2_hit():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0])
    bars = [
        _bar(0, o=21000, h=21005, lo=20999, c=21003),
        _bar(1, o=21003, h=21007, lo=21002, c=21006),
        _bar(2, o=21006, h=21009, lo=21005, c=21008),
        _bar(3, o=21008, h=21010, lo=21007, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21015, lo=21009, c=21014),
        _bar(6, o=21014, h=21021, lo=21013, c=21020),
    ]
    out = simulate(position, bars, settings, session_end=None)
    assert len(out) == 1
    o2 = out[0]
    assert o2.target_n == 2
    assert o2.target_price == 21020.0
    assert o2.status.value == "hit"
    assert o2.hit_phase == 2


def test_engine_short_clean_phase2_hit():
    position = _short_position(
        entry_price=21000.0, exit_price=20990.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0])
    bars = [
        _bar(0, o=21000, h=21001, lo=20995, c=20997),
        _bar(1, o=20997, h=20998, lo=20992, c=20993),
        _bar(2, o=20993, h=20994, lo=20991, c=20992),
        _bar(3, o=20992, h=20992, lo=20990, c=20991),
        _bar(4, o=20991, h=20991, lo=20990, c=20990),
        _bar(5, o=20990, h=20991, lo=20985, c=20986),
        _bar(6, o=20986, h=20987, lo=20979, c=20980),
    ]
    out = simulate(position, bars, settings, session_end=None)
    assert out[0].status.value == "hit"
    assert out[0].hit_phase == 2


def test_engine_long_clean_phase1_hit_when_target_below_real_exit():
    position = _long_position(
        entry_price=21000.0, exit_price=21035.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0])
    bars = [
        _bar(0, o=21000, h=21025, lo=20999, c=21020),
        _bar(1, o=21020, h=21030, lo=21019, c=21029),
        _bar(2, o=21029, h=21036, lo=21028, c=21035),
        _bar(3, o=21035, h=21040, lo=21030, c=21035),
        _bar(4, o=21035, h=21036, lo=21030, c=21035),
    ]
    out = simulate(position, bars, settings, session_end=None)
    assert out[0].status.value == "hit"
    assert out[0].hit_phase == 1


def test_engine_long_be_stop_in_phase2_yields_miss():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0], be_offset_pts=1.0)  # BE = 21001
    bars = [
        _bar(0, o=21000, h=21005, lo=21000, c=21003),
        _bar(1, o=21003, h=21010, lo=21002, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21012, lo=21005, c=21006),  # phase 2: drift down
        _bar(6, o=21006, h=21006, lo=21000, c=21001),  # low=21000 <= BE=21001 -> stop
    ]
    out = simulate(position, bars, settings, session_end=None)
    assert out[0].status.value == "miss"


def test_engine_long_phase1_low_below_entry_does_not_stop():
    """During phase 1 the BE stop is NOT active, so a low below entry does
    not abort the simulation."""
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0], be_offset_pts=1.0)
    bars = [
        _bar(0, o=21000, h=21005, lo=20990, c=21003),
        _bar(1, o=21003, h=21010, lo=20995, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21015, lo=21009, c=21014),
        _bar(6, o=21014, h=21021, lo=21013, c=21020),  # phase 2 hit
    ]
    out = simulate(position, bars, settings, session_end=None)
    assert out[0].status.value == "hit"
    assert out[0].hit_phase == 2


def test_engine_short_be_stop_in_phase2_yields_miss():
    position = _short_position(
        entry_price=21000.0, exit_price=20990.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0], be_offset_pts=1.0)  # BE = 20999
    bars = [
        _bar(0, o=21000, h=21000, lo=20995, c=20997),
        _bar(1, o=20997, h=20998, lo=20992, c=20993),
        _bar(2, o=20993, h=20993, lo=20990, c=20991),
        _bar(3, o=20991, h=20991, lo=20990, c=20990),
        _bar(4, o=20990, h=20990, lo=20988, c=20990),
        _bar(5, o=20990, h=20995, lo=20988, c=20994),
        _bar(6, o=20994, h=21000, lo=20992, c=20999),  # high=21000 >= BE=20999 -> stop
    ]
    out = simulate(position, bars, settings, session_end=None)
    assert out[0].status.value == "miss"


def test_engine_ambiguous_intrabar_tie_long():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0], be_offset_pts=1.0)  # BE=21001
    bars = [
        _bar(0, o=21000, h=21005, lo=20999, c=21003),
        _bar(1, o=21003, h=21010, lo=21002, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21010, lo=21008, c=21009),
        _bar(6, o=21009, h=21021, lo=21000, c=21010),  # high>=TP AND low<=BE -> tie
    ]
    out = simulate(position, bars, settings, session_end=None)
    assert out[0].status.value == "ambiguous"
    assert out[0].hit_phase == 2


def test_engine_ambiguous_cascade_higher_tp_in_same_bar():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[15.0, 20.0])
    bars = [
        _bar(0, o=21000, h=21005, lo=20999, c=21003),
        _bar(1, o=21003, h=21010, lo=21002, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21010, lo=21008, c=21009),
        # bar 6 reaches both TP2(15->21015) and TP3(20->21020) AND BE(21000)
        _bar(6, o=21009, h=21025, lo=21000, c=21010),
    ]
    out = simulate(position, bars, settings, session_end=None)
    by_n = {o.target_n: o for o in out}
    assert by_n[2].status.value == "ambiguous"
    assert by_n[3].status.value == "ambiguous"


def test_engine_trailing_n2_ladder_uses_real_exit_price():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    # TP2=20 (21020), TP3=35 (21035). Trailing on. BE=21001.
    settings = _settings(
        target_distances_pts=[20.0, 35.0],
        be_offset_pts=1.0,
        trailing_mode=TrailingMode.PREV_TP,
    )
    bars = [
        _bar(0, o=21000, h=21005, lo=20999, c=21003),
        _bar(1, o=21003, h=21010, lo=21002, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21015, lo=21009, c=21014),
        _bar(6, o=21014, h=21021, lo=21013, c=21020),  # TP2 hits → ladder=21010
        # bar 7: low=21008 < ladder(21010) → trailing stop hits before TP3 (21035)
        _bar(7, o=21020, h=21025, lo=21008, c=21010),
    ]
    out = simulate(position, bars, settings, session_end=None)
    by_n = {o.target_n: o for o in out}
    assert by_n[2].status.value == "hit"
    assert by_n[3].status.value == "miss"
    # TP3 miss-exit = ladder = exit_price (21010); commission = 2*0.5*1 = 1.0
    expected = (21010.0 - 21000.0) * 1 * 1.0 * get_multiplier("MNQ") - 2 * 0.5 * 1.0
    assert by_n[3].runner_pnl_if_miss == pytest.approx(expected)


def test_engine_trailing_n3_ladder_uses_tp2_configured_price():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(
        target_distances_pts=[20.0, 35.0],
        be_offset_pts=1.0,
        trailing_mode=TrailingMode.PREV_TP,
    )
    bars = [
        _bar(0, o=21000, h=21005, lo=20999, c=21003),
        _bar(1, o=21003, h=21010, lo=21002, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21015, lo=21009, c=21014),
        _bar(6, o=21014, h=21021, lo=21013, c=21020),  # TP2 hits → ladder=21010 (real exit)
        _bar(7, o=21020, h=21036, lo=21015, c=21035),  # TP3 hits → ladder=21020 (TP2 configured)
    ]
    out = simulate(position, bars, settings, session_end=None)
    by_n = {o.target_n: o for o in out}
    assert by_n[2].status.value == "hit"
    assert by_n[3].status.value == "hit"


def test_engine_session_end_window_complete_no_hit_yields_miss():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0], be_offset_pts=1.0)
    bars = [
        _bar(0, o=21000, h=21005, lo=20999, c=21003),
        _bar(1, o=21003, h=21010, lo=21002, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21015, lo=21009, c=21014),
        _bar(6, o=21014, h=21015, lo=21013, c=21015),
        _bar(7, o=21015, h=21015, lo=21013, c=21014),
    ]
    session_end = _EPOCH_INT + 8 * _BAR_SECS  # past the last bar
    out = simulate(position, bars, settings, session_end=session_end)
    assert out[0].status.value == "miss"


def test_engine_session_end_no_phase2_bars_yields_pending():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0])
    bars = [
        _bar(0, o=21000, h=21005, lo=20999, c=21003),
        _bar(1, o=21003, h=21010, lo=21002, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
    ]
    session_end = _EPOCH_INT + 120 * _BAR_SECS
    out = simulate(position, bars, settings, session_end=session_end)
    assert out[0].status.value == "pending"


def test_engine_session_end_partial_phase2_bars_yields_incomplete():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(target_distances_pts=[20.0])
    bars = [
        _bar(0, o=21000, h=21005, lo=20999, c=21003),
        _bar(1, o=21003, h=21010, lo=21002, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21015, lo=21009, c=21014),
        _bar(6, o=21014, h=21015, lo=21013, c=21015),
    ]
    session_end = _EPOCH_INT + 60 * _BAR_SECS
    out = simulate(position, bars, settings, session_end=session_end)
    assert out[0].status.value == "incomplete"


def test_engine_until_be_stop_no_stop_no_hit_yields_pending():
    position = _long_position(
        entry_price=21000.0, exit_price=21010.0, entry_offset_min=0, exit_offset_min=5
    )
    settings = _settings(
        target_distances_pts=[20.0],
        be_offset_pts=1.0,
        watch_window_mode=WatchWindowMode.UNTIL_BE_STOP,
    )
    bars = [
        _bar(0, o=21000, h=21005, lo=20999, c=21003),
        _bar(1, o=21003, h=21010, lo=21002, c=21010),
        _bar(2, o=21010, h=21010, lo=21008, c=21010),
        _bar(3, o=21010, h=21010, lo=21008, c=21010),
        _bar(4, o=21010, h=21010, lo=21008, c=21010),
        _bar(5, o=21010, h=21015, lo=21009, c=21014),
        _bar(6, o=21014, h=21015, lo=21013, c=21015),
    ]
    out = simulate(position, bars, settings, session_end=None)
    assert out[0].status.value == "pending"


def test_engine_open_position_returns_all_skipped():
    position = _long_position(entry_offset_min=0, exit_offset_min=5)
    open_position = position.model_copy(update={"exit_time": None, "exit_price": None})
    settings = _settings(target_distances_pts=[20.0, 35.0])
    out = simulate(open_position, [], settings, session_end=None)
    assert all(o.status.value == "skipped" for o in out)
    assert {o.target_n for o in out} == {2, 3}
    assert all(o.runner_pnl_if_hit == 0.0 and o.runner_pnl_if_miss == 0.0 for o in out)


def test_engine_disabled_settings_returns_all_skipped():
    position = _long_position()
    settings = _settings(enabled=False, target_distances_pts=[20.0])
    out = simulate(
        position,
        [_bar(6, o=21014, h=21025, lo=21013, c=21020)],
        settings,
        session_end=None,
    )
    assert out[0].status.value == "skipped"
