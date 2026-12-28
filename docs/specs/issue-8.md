# Spec: issue #8 — Make the positions list fast with thousands of trades

## Problem

The app slows down once the database holds thousands of trades.
`services/positions_service.py::list_positions_page` (called from `GET /api/positions` in `routes/positions.py`) does the following on every request, including every page of results:

1. `load_executions` reads executions. SQL filters only a single account (`filter_.accounts[0]` when exactly one is selected) and the instrument.
2. It groups the executions by `(account, instrument)` and runs `build_positions` on every group.
3. It sorts every position by `entry_time`, runs `apply_filters` in Python, then `paginate` slices one page.

The cost therefore grows with the whole database, not with the page size.

The statistics pages have a similar shape. `services/statistics.py::load_closed_positions` loads executions for the selected accounts and rebuilds every position. It is shared by `StatisticsService` and `SimulationService`, and the `/api/stats/*` endpoints in `routes/stats.py` use it.

We have no measurements yet. The issue requires measuring first and fixing only what the numbers show.

The rule "no cache, no materialization" is deliberate. It is stated in the `list_positions_page` docstring ("Rule 4 from doc 12"). It must not be broken without an explicit decision from the owner.

## Scope

1. A repeatable benchmark that builds synthetic databases of about 1,000, 5,000 and 20,000 positions. It times:
   - the positions list (`list_positions_page`, and ideally `GET /api/positions`);
   - the statistics pages (`/api/stats/*` via `load_closed_positions`).
2. Recorded results (a table of sizes against timings) in the PR description or in this spec's follow-up comment on the issue.
3. Optimizations the numbers justify, provided they respect the no-cache, no-materialization rule. Examples are listed under Approach; they are candidates, not commitments.
4. A regression test proving identical results before and after the change.

## Non-goals

- Caching or materializing positions in any form: in-process memo, a positions table, a materialized view, or a cached page or total. If measurement shows this is the only real fix, stop and ask on the issue and include the measurements.
- Bulk delete (#7). It changes the same page. This work starts only after #7 merges.
- Changes to position-building semantics (`build_positions`, reversal handling, issues reporting) or to filter semantics.
- UI changes, API response shape changes, new query parameters, new migrations or indexes unless the measurements justify them (see Open questions).
- Fixing the deselected date-bound `test_yfinance_fallback` tests or the lint backlog.

## Affected files

Likely, depending on measurements:

- `services/positions_service.py` (`list_positions_page`)
- `services/position_filters.py` (`apply_filters`, `paginate`)
- `services/execution_db.py` (`load_executions`)
- `services/positions.py` (`build_positions`, `build_positions_and_fills`)
- `services/statistics.py` (`load_closed_positions`) and `services/statistics_aggregations.py`
- `routes/positions.py` and `routes/stats.py` (only if the endpoints need rewiring)
- A new test or benchmark module under `tests/`, plus a seeding helper that reuses `tests/conftest.py::seed_executions` and `make_execution`
- A new migration under `migrations/` only if an index is justified. The current highest migration is `015_execution_order_name.sql`.

## Approach

1. Wait for #7 to merge. Branch from the updated `origin/master`.
2. Write the benchmark. Generate deterministic synthetic executions (fixed seed) across several accounts and instruments. Each trade is an entry/exit pair, with some reversals and open positions to cover the `build_positions` branches. Seed through `seed_executions`. Make the benchmark a standalone script or a pytest module that is not part of the default fast run, so CI timing noise cannot fail it.
3. Measure at 1k, 5k and 20k positions:
   - `list_positions_page` for page 1, a deep page, and the filter combinations used by the UI (no filter, one account, an instrument, and Python-only filters such as outcome or hour_of_day);
   - each `/api/stats/*` endpoint.
   Profile to find out where the time goes: SQL read, Pydantic model construction in `load_executions`, the `build_positions` walk, sorting, filtering, or JSON serialization.
4. Before changing anything, capture golden outputs from the unchanged code: full `list_positions_page` results for a set of filters and pages, and the statistics results. Store them as test fixtures or compute them with a reference implementation kept in the test.
5. Fix what the numbers show, within the no-cache rule. Candidate fixes to be chosen only if measurement supports them:
   - Push more filters into SQL (several accounts via the existing `accounts` IN-list, instruments).
   - Avoid building positions for groups that cannot match.
   - Cheaper model construction when loading executions.
   - Avoid a full sort when only one page is needed.
   - An index on `executions` if the query plan shows scans.
6. Re-run the benchmark and report before and after numbers. If no fix short of caching gives a meaningful improvement, stop and post the measurements on the issue. Do not implement caching.

## Acceptance criteria

1. A benchmark exists, can be run with one documented command, and seeds databases of about 1,000, 5,000 and 20,000 positions. Seeding is deterministic.
2. The benchmark reports timings for the positions list and for the statistics pages at all three sizes. The before and after numbers are included in the PR body.
3. For a fixed set of filters (none, single account, multiple accounts, instrument, side, outcome, entry_method, trend_alignment, entry-time range, session-date range, day_of_week, hour_of_day with hour_tz, trades_per_day) and pages (first, middle, last, beyond last), `list_positions_page` returns results identical to the pre-change implementation. This covers the positions, their order, and `total`, `page`, `page_size`, `total_pages`, `has_next` and `has_prev`.
4. The statistics service outputs (summary, by-instrument, by-day, by-week, by-month, by-hour, by-side, by-entry-method, by-trend-alignment, equity-curve, distribution, by-day-of-week, by-trades-per-day) are identical before and after on the same seeded database. If statistics are not changed, a test shows they are untouched.
5. No positions cache or materialization is introduced. There is no module-level or persistent store of built positions, and positions are still computed from executions on each call. The docstring rule stays true.
6. Each performance change is justified by a recorded measurement. The PR states which measured hotspot it addresses.
7. At 20,000 positions, the page-1 positions list is measurably faster than the baseline (the target is set after measurement, see Open questions). Or, if no non-caching fix is effective, the work stops with the measurements posted on the issue and no code change beyond the benchmark.
8. `GET /api/positions` and `/api/stats/*` response shapes are unchanged, and the existing tests (`tests/test_positions_service_page.py` and the statistics tests) still pass.
9. `./.ci/kit/remote-test.sh` exits 0.

## Test plan

`.ci/test.sh` runs the full pytest suite (minus the three deselected yfinance tests) and must prove:

- Equivalence tests (criteria 3 and 4). They seed a moderately sized deterministic database. Comparison is against golden data captured from the pre-change code, or against a straightforward reference implementation kept in the test (load everything, build, sort, `apply_filters`, `paginate`).
- The existing `tests/test_positions_service_page.py` cases (basic, account filter, pagination) still pass.
- A route-level test through `client` that `/api/positions` and a stats endpoint return the same JSON shape.
- A guard test that no cache or materialization exists. For example, two calls after a direct DB insert of an execution reflect the new data without any invalidation step. This test also covers the interaction with #7's deletes.
- The 1k, 5k and 20k benchmark does not run in `.ci/test.sh` by default. Only a small-scale smoke run proves it executes. Absolute timing assertions are avoided because the sandbox is noisy.

## Open questions

1. What is the performance target (for example, page 1 under X ms at 20k positions)? The issue says to fix what the numbers show but gives no threshold.
2. Does "the statistics pages" mean all `/api/stats/*` endpoints plus the simulation page, or only the stats summary? This spec assumes everything that calls `load_closed_positions`.
3. May a schema index on `executions` (a new migration) be added, or should the fix stay in code only?
4. Should the benchmark live in the repo (for example `tests/bench/` or `scripts/`) or only in the PR description?
5. Should #7 be confirmed merged before the implementation branch starts? #7 touches the same page, and `origin/issue-7` exists but its state is not confirmed here.
6. If measurement shows the only real fix is caching, the issue says to stop and ask. Who decides, and does that reopen "Rule 4 from doc 12"? The doc itself is not in the repo, so its exact wording is unverified.
