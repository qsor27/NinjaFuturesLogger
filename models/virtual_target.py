"""Pydantic models for virtual profit targets.

Per Rule 7: every service-to-service contract is a StrictModel (extra='forbid',
strict=True). Validation happens at construction; downstream code can trust the
shape.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import field_validator

from models.base import StrictModel


class WatchWindowMode(StrEnum):
    SESSION_END = "session_end"
    UNTIL_BE_STOP = "until_be_stop"


class TrailingMode(StrEnum):
    NONE = "none"
    PREV_TP = "prev_tp"


class AmbiguousPolicy(StrEnum):
    CONSERVATIVE = "conservative"
    OPTIMISTIC = "optimistic"
    EXCLUDE = "exclude"


class OutcomeStatus(StrEnum):
    PENDING = "pending"
    INCOMPLETE = "incomplete"
    HIT = "hit"
    MISS = "miss"
    AMBIGUOUS = "ambiguous"
    SKIPPED = "skipped"


class VirtualTargetSettings(StrictModel):
    account: str
    instrument: str
    enabled: bool
    target_distances_pts: list[float]
    be_offset_pts: float
    watch_window_mode: WatchWindowMode
    trailing_mode: TrailingMode
    ambiguous_policy: AmbiguousPolicy
    runner_contracts: float
    runner_commission_per_side: float
    settings_revision: int

    @field_validator("target_distances_pts")
    @classmethod
    def _validate_distances(cls, v: list[float]) -> list[float]:
        if any(d <= 0 for d in v):
            raise ValueError("target_distances_pts must all be > 0")
        if len(set(v)) != len(v):
            raise ValueError("target_distances_pts must be distinct")
        if v != sorted(v):
            raise ValueError("target_distances_pts must be sorted ascending")
        return v

    @field_validator("runner_contracts")
    @classmethod
    def _validate_runner_contracts(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("runner_contracts must be > 0")
        return v

    @field_validator("runner_commission_per_side")
    @classmethod
    def _validate_commission(cls, v: float) -> float:
        if v < 0:
            raise ValueError("runner_commission_per_side must be >= 0")
        return v


class TargetOutcome(StrictModel):
    account: str
    instrument: str
    entry_execution_id: str
    target_n: int
    target_price: float
    status: OutcomeStatus
    hit_phase: Literal[1, 2] | None
    hit_time: datetime | None
    bar_resolution_secs: int
    runner_pnl_if_hit: float
    runner_pnl_if_miss: float
    settings_revision: int
    computed_at: datetime
