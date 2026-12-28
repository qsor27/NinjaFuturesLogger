"""Issue #8: results of the positions list and statistics must not change when
the loading path is optimized. The reference below is the pre-change pipeline
(load everything, build, sort, apply_filters, paginate). It runs with full
Pydantic validation switched back on, as it was before the change; otherwise it
would share the shortcut it is meant to check."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

import pytest

from config import Config
from db import connect
from models.base import StrictModel
from models.browsing import PageMeta, PositionListPage
from models.statistics import StatsFilter
from services.execution_db import load_executions
from services.position_filters import PositionFilter, apply_filters, paginate
from services.positions import build_positions
from services.positions_service import delete_positions, list_positions_page
from services.simulation_service import SimulationService
from services.statistics import StatisticsService
from tests.bench_positions import STATS_METHODS
from tests.conftest import make_execution, seed_executions
from tests.synthetic_db import ACCOUNTS, INSTRUMENTS, seed_synthetic

N_POSITIONS = 400
PAGE_SIZE = 20


@contextmanager
def full_validation() -> Iterator[None]:
    """Make from_trusted validate again: strict types, every field, model_post_init."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(StrictModel, "from_trusted", classmethod(lambda cls, values: cls(**values)))
        yield


def reference_page(db_path, filter_, page, page_size) -> PositionListPage:
    with full_validation():
        return _reference_page(db_path, filter_, page, page_size)


def _reference_page(db_path, filter_, page, page_size) -> PositionListPage:
    pushdown = filter_.accounts[0] if len(filter_.accounts) == 1 else None
    executions = load_executions(db_path, account=pushdown, instrument=filter_.instrument)
    groups: dict[tuple[str, str], list] = {}
    for e in executions:
        groups.setdefault((e.account, e.instrument), []).append(e)
    all_positions = []
    for group in groups.values():
        ps, _issues = build_positions(group)
        all_positions.extend(ps)
    all_positions.sort(key=lambda p: p.entry_time, reverse=True)
    slice_, total = paginate(apply_filters(all_positions, filter_), page=page, page_size=page_size)
    return PositionListPage(
        positions=slice_,
        page=PageMeta(page=max(1, page), page_size=max(1, page_size), total=total),
    )


@pytest.fixture
def seeded(tmp_config: Config) -> Config:
    conn = connect(tmp_config.db_path)
    try:
        from pathlib import Path

        from migrations import run_migrations

        run_migrations(conn, Path("migrations"))
    finally:
        conn.close()
    seed_synthetic(tmp_config.db_path, N_POSITIONS)
    return tmp_config


FILTERS = {
    "none": PositionFilter(),
    "single account": PositionFilter(accounts=(ACCOUNTS[1],)),
    "multiple accounts": PositionFilter(accounts=(ACCOUNTS[0], ACCOUNTS[3], "NoSuch")),
    "instrument": PositionFilter(instrument=INSTRUMENTS[1]),
    "account+instrument": PositionFilter(accounts=(ACCOUNTS[2],), instrument=INSTRUMENTS[0]),
    "side": PositionFilter(side="Short"),
    "outcome winner": PositionFilter(outcome="winner"),
    "outcome loser": PositionFilter(outcome="loser"),
    "outcome open": PositionFilter(outcome="open"),
    "entry_method": PositionFilter(entry_method="limit_next_open"),
    "trend_alignment": PositionFilter(trend_alignment="counter_trend"),
    "entry time range": PositionFilter(entry_time_min=1_767_000_000 + 86400,
                                       entry_time_max=1_767_000_000 + 5 * 86400),
    "session date range": PositionFilter(session_date_from=date(2026, 1, 2),
                                         session_date_to=date(2026, 1, 6)),
    "day_of_week": PositionFilter(day_of_week=1),
    "hour_of_day": PositionFilter(hour_of_day=9, hour_tz="America/Chicago"),
    "trades_per_day": PositionFilter(trades_per_day=3),
    "combined": PositionFilter(accounts=(ACCOUNTS[0], ACCOUNTS[1]), side="Long",
                               outcome="winner", entry_time_min=1_767_000_000),
}


@pytest.mark.parametrize("name", list(FILTERS))
def test_list_positions_page_matches_reference(seeded, name):
    flt = FILTERS[name]
    total_pages = max(1, -(-reference_page(seeded.db_path, flt, 1, PAGE_SIZE).page.total // PAGE_SIZE))
    for page in (0, 1, (total_pages + 1) // 2, total_pages, total_pages + 1, total_pages + 5):
        got = list_positions_page(seeded.db_path, filter_=flt, page=page, page_size=PAGE_SIZE)
        want = reference_page(seeded.db_path, flt, page, PAGE_SIZE)
        assert got == want
        assert got.model_dump_json() == want.model_dump_json()  # 1 and 1.0 differ here
        assert got.page.total_pages == want.page.total_pages
        assert got.page.has_next == want.page.has_next
        assert got.page.has_prev == want.page.has_prev


def test_unvalidated_models_equal_validated_ones(seeded):
    fast = load_executions(seeded.db_path)
    with full_validation():
        slow = load_executions(seeded.db_path)
    assert fast == slow
    assert [e.model_dump_json() for e in fast] == [e.model_dump_json() for e in slow]
    assert [e.model_fields_set for e in fast] == [e.model_fields_set for e in slow]


def test_reference_really_validates():
    with full_validation(), pytest.raises(ValueError):
        type(make_execution("x")).from_trusted({"nt_execution_id": 1})


def test_seed_is_deterministic_and_covers_branches(seeded):
    page = list_positions_page(seeded.db_path, filter_=PositionFilter(), page=1, page_size=10_000)
    assert page.page.total >= N_POSITIONS
    outcomes = {p.exit_time is None for p in page.positions}
    assert outcomes == {True, False}  # open and closed both present
    assert any(eid.endswith("#close") for p in page.positions for eid in p.execution_ids)


def _reference_loaded(cfg: Config, flt: StatsFilter):
    with full_validation():
        return _reference_loaded_validated(cfg, flt)


def _reference_loaded_validated(cfg: Config, flt: StatsFilter):
    """Pre-change load_closed_positions, as (with_pnl, missing_mult, open) id lists."""
    from services.statistics import _in_session_range

    execs = load_executions(cfg.db_path, accounts=flt.accounts)
    groups: dict[tuple[str, str], list] = {}
    for e in execs:
        groups.setdefault((e.account, e.instrument), []).append(e)
    out = ([], [], [])
    for group in groups.values():
        for p in build_positions(group)[0]:
            if p.exit_time is None:
                out[2].append(p)
            elif p.dollars_pnl is None:
                out[1].append(p)
            else:
                out[0].append(p)
    if flt.from_date or flt.to_date:
        out = tuple([p for p in lst if _in_session_range(p, flt.from_date, flt.to_date)] for lst in out)
    if flt.side:
        out = tuple([p for p in lst if p.side == flt.side] for lst in out)
    if flt.entry_method:
        out = tuple([p for p in lst if p.entry_method == flt.entry_method] for lst in out)
    if flt.trend_alignment:
        out = tuple([p for p in lst if p.trend_alignment == flt.trend_alignment] for lst in out)
    return out


STATS_FILTERS = {
    "all": StatsFilter(),
    "accounts": StatsFilter(accounts=(ACCOUNTS[0], ACCOUNTS[4])),
    "dates+side": StatsFilter(from_date=date(2026, 1, 2), to_date=date(2026, 1, 8), side="Long"),
    "method": StatsFilter(entry_method="market_next_open", trend_alignment="with_trend"),
}


@pytest.mark.parametrize("name", list(STATS_FILTERS))
def test_load_closed_positions_matches_reference(seeded, name):
    from services.statistics import load_closed_positions

    flt = STATS_FILTERS[name]
    got = load_closed_positions(seeded, flt)
    want = _reference_loaded(seeded, flt)
    assert (got.closed_with_pnl, got.closed_missing_multiplier, got.open) == want


@pytest.mark.parametrize("name", list(STATS_FILTERS))
def test_statistics_outputs_match_reference(seeded, name, monkeypatch):
    """Every StatisticsService method and the simulation, against the reference loader."""
    import services.statistics as stats_mod
    from services.statistics import LoadedPositions

    flt = STATS_FILTERS[name]
    svc = StatisticsService(seeded)
    actual = {m: getattr(svc, m)(flt).model_dump() for m in STATS_METHODS}
    sim_actual = SimulationService(seeded).run([], flt).model_dump()

    def reference_loader(config, f):
        a, b, c = _reference_loaded(config, f)
        return LoadedPositions(closed_with_pnl=a, closed_missing_multiplier=b, open=c)

    monkeypatch.setattr(stats_mod, "load_closed_positions", reference_loader)
    monkeypatch.setattr("services.simulation_service.load_closed_positions", reference_loader)
    for m, got in actual.items():
        assert getattr(svc, m)(flt).model_dump() == got, m
    assert SimulationService(seeded).run([], flt).model_dump() == sim_actual


def test_routes_keep_response_shape(seeded):
    from app import create_app

    app, services = create_app(seeded, start_background=False)
    try:
        client = app.test_client()
        body = client.get("/api/positions?page_size=5").get_json()
        assert set(body) == {"positions", "page"}
        assert len(body["positions"]) == 5
        assert {"page", "page_size", "total", "total_pages", "has_next", "has_prev"} <= set(
            body["page"]
        )
        summary = client.get("/api/stats/summary").get_json()
        assert {"total_positions", "total_pnl", "wins", "open_positions"} <= set(summary)
        assert client.get("/api/stats/by-day").get_json()["granularity"] == "day"
    finally:
        services.stop()


def test_no_cache_new_rows_and_deletes_are_seen_immediately(migrated_db):
    def total():
        return list_positions_page(
            migrated_db, filter_=PositionFilter(), page=1, page_size=50
        ).page.total

    def pair(prefix, ts):
        return [
            make_execution(prefix + "a", timestamp=ts, imported_at=ts),
            make_execution(
                prefix + "b", timestamp=ts + 60, imported_at=ts, side="Sell",
                original_action="Sell", entry_exit="Exit", position_after="-",
            ),
        ]

    seed_executions(migrated_db, pair("p", 100))
    assert total() == 1
    assert total() == 1
    seed_executions(migrated_db, pair("q", 1000))  # direct insert, no invalidation step
    assert total() == 2
    delete_positions(
        migrated_db,
        positions=[("Sim101", "MNQ", "q" + "a")],
        backup_dir=migrated_db.parent / "bk",
    )
    assert total() == 1
