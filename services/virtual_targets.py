"""Pure simulation of virtual profit targets.

Walks 1m bars over a position's window, classifies each configured target as
hit / miss / ambiguous / pending / incomplete / skipped. No DB, no fetch,
no globals. Settings, bars, and session boundary are all passed in.

Times throughout this module are unix seconds (int). The engine converts to
datetime only when populating TargetOutcome.hit_time and TargetOutcome.computed_at.
"""

from __future__ import annotations

from datetime import UTC, datetime

from models.bar import Bar
from models.position import Position
from models.virtual_target import (
    OutcomeStatus,
    TargetOutcome,
    TrailingMode,
    VirtualTargetSettings,
    WatchWindowMode,
)
from services.instruments import get_multiplier

_BAR_SECS = 60


def _sign_for(side: str) -> int:
    return 1 if side == "Long" else -1


def _target_prices(position: Position, settings: VirtualTargetSettings) -> list[float]:
    sign = _sign_for(position.side)
    return [position.entry_price + sign * d for d in settings.target_distances_pts]


def _be_level(position: Position, settings: VirtualTargetSettings) -> float:
    return position.entry_price + _sign_for(position.side) * settings.be_offset_pts


def simulate(
    position: Position,
    bars: list[Bar],
    settings: VirtualTargetSettings,
    *,
    session_end: int | None,
) -> list[TargetOutcome]:
    """Classify each configured target for `position`.

    Returns one TargetOutcome per configured distance (target_n=2,3,4,...).
    Skip cases (open position, disabled settings) short-circuit to all SKIPPED.

    `session_end` is the unix-seconds timestamp at which the session ends for
    the position's instrument, only used when watch_window_mode=session_end.
    Pass None for watch_window_mode=until_be_stop.
    """
    target_prices = _target_prices(position, settings)
    outcomes_template = [(n + 2, target_prices[n]) for n in range(len(target_prices))]

    if not settings.enabled or position.exit_time is None:
        return [
            _make_outcome(
                position,
                settings,
                target_n=n,
                target_price=tp,
                status=OutcomeStatus.SKIPPED,
                hit_phase=None,
                hit_time=None,
                miss_exit_price=position.entry_price,
            )
            for n, tp in outcomes_template
        ]

    sign = _sign_for(position.side)
    be_level = _be_level(position, settings)
    ladder = be_level

    # Per-target state
    states: dict[int, dict] = {
        n: {
            "status": None,
            "hit_phase": None,
            "hit_time": None,
            "miss_exit_price": be_level,
        }
        for n, _ in outcomes_template
    }

    saw_any_phase2_bar = False
    window_completed = False
    be_active = False
    last_bar_time: int | None = None

    for bar in bars:
        # Filter to entry .. session_end (or unbounded for until_be_stop)
        if bar.time + _BAR_SECS <= position.entry_time:
            continue
        if (
            settings.watch_window_mode == WatchWindowMode.SESSION_END
            and session_end is not None
            and bar.time >= session_end
        ):
            window_completed = True
            break

        last_bar_time = bar.time
        phase = 1 if bar.time <= position.exit_time else 2
        if phase == 2:
            be_active = True
            saw_any_phase2_bar = True

        # Stop detection. When trailing is enabled (PREV_TP) and BE is active,
        # the ladder replaces BE as the stop level.
        stop_level = (
            ladder if (be_active and settings.trailing_mode == TrailingMode.PREV_TP) else be_level
        )
        stop_touched = False
        if be_active:
            stop_touched = (sign == 1 and bar.low <= stop_level) or (
                sign == -1 and bar.high >= stop_level
            )

        ambiguous_this_bar = False
        clean_hit_this_bar = False
        for n, tp in outcomes_template:
            if states[n]["status"] is not None:
                continue
            tp_touched = (sign == 1 and bar.high >= tp) or (sign == -1 and bar.low <= tp)
            if not tp_touched:
                # Targets are sorted ascending; closer-not-touched ⇒ farther
                # also not touched. Stop scanning.
                break
            if stop_touched:
                # Intrabar tie — record THIS target plus any higher unhit
                # targets reached in the same bar's range as ambiguous.
                states[n]["status"] = OutcomeStatus.AMBIGUOUS
                states[n]["hit_phase"] = phase
                states[n]["hit_time"] = bar.time
                states[n]["miss_exit_price"] = stop_level
                ambiguous_this_bar = True
                for nn, tpp in outcomes_template:
                    if nn <= n or states[nn]["status"] is not None:
                        continue
                    higher_touched = (sign == 1 and bar.high >= tpp) or (
                        sign == -1 and bar.low <= tpp
                    )
                    if higher_touched:
                        states[nn]["status"] = OutcomeStatus.AMBIGUOUS
                        states[nn]["hit_phase"] = phase
                        states[nn]["hit_time"] = bar.time
                        states[nn]["miss_exit_price"] = stop_level
                break
            states[n]["status"] = OutcomeStatus.HIT
            states[n]["hit_phase"] = phase
            states[n]["hit_time"] = bar.time
            clean_hit_this_bar = True
            if settings.trailing_mode == TrailingMode.PREV_TP and phase == 2:
                if n == 2:
                    ladder = position.exit_price
                else:
                    # outcomes_template[i] = (target_n=i+2, target_price). For
                    # current target n, the previous configured TP is at index
                    # (n-1) - 2 = n - 3.
                    ladder = outcomes_template[n - 3][1]

        if stop_touched and not (clean_hit_this_bar or ambiguous_this_bar):
            for n, _tp in outcomes_template:
                if states[n]["status"] is None:
                    states[n]["status"] = OutcomeStatus.MISS
                    states[n]["hit_phase"] = 2
                    states[n]["hit_time"] = bar.time
                    states[n]["miss_exit_price"] = stop_level
            window_completed = True
            break

        if ambiguous_this_bar:
            window_completed = True
            break

    # If bars exhausted under SESSION_END mode and the last processed bar's
    # slot reached session_end, the window is considered complete even though
    # no bar triggered the explicit break.
    if (
        settings.watch_window_mode == WatchWindowMode.SESSION_END
        and session_end is not None
        and not window_completed
        and last_bar_time is not None
        and last_bar_time + _BAR_SECS >= session_end
    ):
        window_completed = True

    # End-of-window finalization, mode-aware.
    if settings.watch_window_mode == WatchWindowMode.UNTIL_BE_STOP:
        # In this mode, only an explicit BE stop ends the window cleanly.
        # If we reach here without one, outcomes are PENDING (waiting for
        # more bars).
        for n, _tp in outcomes_template:
            if states[n]["status"] is None:
                states[n]["status"] = OutcomeStatus.PENDING
    else:
        # SESSION_END
        for n, _tp in outcomes_template:
            if states[n]["status"] is None:
                if window_completed and saw_any_phase2_bar:
                    states[n]["status"] = OutcomeStatus.MISS
                    states[n]["miss_exit_price"] = ladder if be_active else be_level
                elif saw_any_phase2_bar:
                    states[n]["status"] = OutcomeStatus.INCOMPLETE
                else:
                    states[n]["status"] = OutcomeStatus.PENDING

    return [
        _make_outcome(
            position,
            settings,
            target_n=n,
            target_price=tp,
            status=states[n]["status"],
            hit_phase=states[n]["hit_phase"],
            hit_time=states[n]["hit_time"],
            miss_exit_price=states[n]["miss_exit_price"],
        )
        for n, tp in outcomes_template
    ]


def _make_outcome(
    position: Position,
    settings: VirtualTargetSettings,
    *,
    target_n: int,
    target_price: float,
    status: OutcomeStatus,
    hit_phase: int | None,
    hit_time: int | None,
    miss_exit_price: float,
) -> TargetOutcome:
    """Construct a TargetOutcome with both P&L branches populated.

    `hit_time` is unix seconds (int) coming from the bar; convert to datetime
    here for the model field.
    """
    sign = _sign_for(position.side)
    mult = get_multiplier(position.instrument)
    commission = 2.0 * settings.runner_commission_per_side * settings.runner_contracts

    raw_hit = (target_price - position.entry_price) * sign * settings.runner_contracts * mult
    raw_miss = (miss_exit_price - position.entry_price) * sign * settings.runner_contracts * mult

    runner_pnl_if_hit = raw_hit - commission
    runner_pnl_if_miss = raw_miss - commission

    return TargetOutcome(
        account=position.account,
        instrument=position.instrument,
        entry_execution_id=position.entry_execution_id,
        target_n=target_n,
        target_price=target_price,
        status=status,
        hit_phase=hit_phase,
        hit_time=datetime.fromtimestamp(hit_time, tz=UTC) if hit_time is not None else None,
        bar_resolution_secs=_BAR_SECS,
        runner_pnl_if_hit=runner_pnl_if_hit if status != OutcomeStatus.SKIPPED else 0.0,
        runner_pnl_if_miss=runner_pnl_if_miss if status != OutcomeStatus.SKIPPED else 0.0,
        settings_revision=settings.settings_revision,
        computed_at=datetime.now(UTC),
    )
