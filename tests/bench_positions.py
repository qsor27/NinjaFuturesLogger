"""Benchmark: positions list and statistics pages at several database sizes.

Run (from the repo root):

    python -m tests.bench_positions [--sizes 1000,5000,20000] [--repeat 3]

Seeds a throw-away database per size from tests/synthetic_db.py (fixed seed,
so every run times the same data), then prints a table of best-of-N timings in
milliseconds. Not collected by pytest; tests/test_bench_smoke.py runs it at a
tiny size to prove it executes. To time it in the sandbox, add the command to
.ci/test.sh for one run; don't commit that.
"""

import argparse
import tempfile
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from app import create_app
from config import Config, SchedulerConfig, SessionConfig, ThreadPoolConfig
from db import connect
from migrations import run_migrations
from models.statistics import StatsFilter
from db import read_conn
from services.execution_db import EXECUTION_COLUMNS, execution_from_row, load_executions
from services.position_filters import PositionFilter, apply_filters, paginate
from services.positions import build_positions
from services.positions_service import list_positions_page
from services.simulation_service import SimulationService
from services.statistics import StatisticsService
from tests.synthetic_db import ACCOUNTS, INSTRUMENTS, seed_synthetic

DEFAULT_SIZES = (1000, 5000, 20000)
PAGE_SIZE = 50

LIST_CASES: dict[str, PositionFilter] = {
    "none": PositionFilter(),
    "one account": PositionFilter(accounts=(ACCOUNTS[0],)),
    "two accounts": PositionFilter(accounts=ACCOUNTS[:2]),
    "instrument": PositionFilter(instrument=INSTRUMENTS[0]),
    "outcome=winner": PositionFilter(outcome="winner"),
    "hour_of_day": PositionFilter(hour_of_day=9, hour_tz="America/Chicago"),
}

STATS_METHODS = (
    "summary",
    "by_instrument",
    "by_day",
    "by_week",
    "by_month",
    "by_hour",
    "by_side",
    "by_entry_method",
    "by_trend_alignment",
    "equity_curve",
    "distribution",
    "by_day_of_week",
    "by_trades_per_day",
)


def best_ms(fn: Callable[[], object], repeat: int) -> float:
    best = float("inf")
    for _ in range(repeat):
        t0 = time.perf_counter()
        fn()
        best = min(best, time.perf_counter() - t0)
    return best * 1000.0


def make_config(root: Path) -> Config:
    return Config(
        data_dir=str(root),
        db_path=str(root / "bench.db"),
        inbox_dir=str(root),
        archive_dir=str(root),
        log_dir=str(root),
        session=SessionConfig(
            exchange_timezone="America/Chicago",
            trade_date_rollover="16:00",
            archive_job_time="18:00",
        ),
        thread_pool=ThreadPoolConfig(max_workers=2),
        scheduler=SchedulerConfig(heartbeat_seconds=60),
    )


def stats_call(svc: StatisticsService, method: str, flt: StatsFilter):
    return getattr(svc, method)(flt)


def bench_size(n: int, repeat: int, profile: bool = False) -> list[tuple[str, float]]:
    rows: list[tuple[str, float]] = []
    with tempfile.TemporaryDirectory() as tmp:
        cfg = make_config(Path(tmp))
        conn = connect(cfg.db_path)
        try:
            run_migrations(conn, Path("migrations"))
        finally:
            conn.close()
        t0 = time.perf_counter()
        seed_synthetic(cfg.db_path, n)
        rows.append(("seed (one-off)", (time.perf_counter() - t0) * 1000.0))

        if profile:
            import cProfile
            import io
            import pstats

            pr = cProfile.Profile()
            pr.enable()
            list_positions_page(cfg.db_path, filter_=PositionFilter(), page=1, page_size=PAGE_SIZE)
            pr.disable()
            buf = io.StringIO()
            pstats.Stats(pr, stream=buf).sort_stats("tottime").print_stats(14)
            print(f"PROFILE list p1 [none] @ {n} (tottime):\n{buf.getvalue()}")

        for name, flt in LIST_CASES.items():
            rows.append((
                f"list p1 [{name}]",
                best_ms(
                    lambda f=flt: list_positions_page(
                        cfg.db_path, filter_=f, page=1, page_size=PAGE_SIZE
                    ),
                    repeat,
                ),
            ))
        rows.append((
            "list deep page [none]",
            best_ms(
                lambda: list_positions_page(
                    cfg.db_path, filter_=PositionFilter(), page=max(1, n // PAGE_SIZE // 2),
                    page_size=PAGE_SIZE,
                ),
                repeat,
            ),
        ))

        # Where the time goes for the unfiltered case: SQL + model hydration,
        # the build_positions walk, then sort + filter + paginate.
        execs = load_executions(cfg.db_path)
        rows.append(("stage: load_executions", best_ms(lambda: load_executions(cfg.db_path), repeat)))
        sql = (
            f"SELECT {EXECUTION_COLUMNS} FROM executions"
            " ORDER BY account, instrument, timestamp, nt_execution_id"
        )

        def fetch_rows():
            with read_conn(cfg.db_path) as c:
                return c.execute(sql).fetchall()

        rows.append(("stage:   sql fetchall only", best_ms(fetch_rows, repeat)))
        raw = fetch_rows()
        rows.append(("stage:   validated hydrate (old)", best_ms(
            lambda: [execution_from_row(r) for r in raw], repeat)))
        with read_conn(cfg.db_path) as c:
            plan = [r[3] for r in c.execute("EXPLAIN QUERY PLAN " + sql)]
        print(f"query plan @ {n}: {plan}")
        groups: dict[tuple[str, str], list] = {}
        for e in execs:
            groups.setdefault((e.account, e.instrument), []).append(e)

        def build_all():
            out = []
            for g in groups.values():
                out.extend(build_positions(g, with_issues=False)[0])
            return out

        rows.append(("stage: build_positions", best_ms(build_all, repeat)))
        built = build_all()
        rows.append((
            "stage: sort+filter+paginate",
            best_ms(
                lambda: paginate(
                    apply_filters(sorted(built, key=lambda p: p.entry_time, reverse=True),
                                  PositionFilter()),
                    page=1, page_size=PAGE_SIZE,
                ),
                repeat,
            ),
        ))

        app, services = create_app(cfg, start_background=False)
        try:
            client = app.test_client()
            rows.append((
                "GET /api/positions",
                best_ms(lambda: client.get(f"/api/positions?page_size={PAGE_SIZE}"), repeat),
            ))
            for ep in ("summary", "by-instrument", "by-day", "equity-curve", "distribution"):
                rows.append((f"GET /api/stats/{ep}",
                             best_ms(lambda e=ep: client.get(f"/api/stats/{e}"), repeat)))
        finally:
            services.stop()

        svc = StatisticsService(cfg)
        flt = StatsFilter(accounts=())
        for method in STATS_METHODS:
            rows.append((f"stats.{method}", best_ms(lambda m=method: stats_call(svc, m, flt), repeat)))
        flt_dates = StatsFilter(accounts=ACCOUNTS[:2], from_date=date(2026, 1, 1))
        rows.append(("stats.summary [2 accts, from]",
                     best_ms(lambda: svc.summary(flt_dates), repeat)))
        sim = SimulationService(cfg)
        rows.append(("simulation.run [no rules]", best_ms(lambda: sim.run([], flt), repeat)))
    return rows


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sizes", default=",".join(map(str, DEFAULT_SIZES)))
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--profile", action="store_true", help="cProfile one page-1 list call")
    args = ap.parse_args(argv)
    sizes = [int(s) for s in args.sizes.split(",") if s]
    results = {n: dict(bench_size(n, args.repeat, args.profile)) for n in sizes}
    labels = list(results[sizes[0]])
    width = max(len(label) for label in labels)
    print("BENCH positions (best of %d, ms)" % args.repeat)
    print(f"{'case':<{width}} " + " ".join(f"{n:>9}" for n in sizes))
    for label in labels:
        print(f"{label:<{width}} " + " ".join(f"{results[n][label]:>9.1f}" for n in sizes))


if __name__ == "__main__":
    main()
