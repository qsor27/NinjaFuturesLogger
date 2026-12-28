# Spec: Bulk-delete positions from history (issue #7)

## Problem
The Positions history page (`templates/positions_list.html`, `static/js/positions_list.js`) is read-only.
Users cannot remove old trades. The issue asks for:

- selecting trades in the list, including "select all" for the current account filter, and deleting them with one click;
- deleted trades to be permanently removed;
- better performance once there are thousands of trades (split into its own issue).

Positions are not stored. `services/positions_service.py::list_positions_page` rebuilds them from the
`executions` table on every request (the "no cache" rule in its docstring). A position is a derived
grouping of executions, so "deleting a position" means deleting its executions. Deleting executions
cascades to notes, flags, custom-field values and review attempts (migrations 005, 006 and 013).
Deleting rows alone is also not enough for permanence: the importer could re-ingest the same
executions from the NinjaTrader inbox files (see Decisions).

## Scope
1. Row checkboxes and a header "select all on this page" checkbox in the positions table.
2. A "select all N matching the current filters" action. It is offered when an account filter is
   active, and covers every page of results, not only the visible one.
3. A "Delete selected" button with a confirmation dialog that states the number of positions
   (and executions) to be removed and says the action is permanent.
4. A new backend endpoint that permanently deletes the executions of the selected positions in
   one transaction.
5. Dependent rows removed or kept consistent: FK-cascaded rows (notes, flags, custom-field values,
   review attempts), plus `integrity_issues` rows for the deleted executions. Integrity issues have
   no FK.
6. A record of deleted executions, so the importer never adds them back.
7. A copy of the database, made before each delete.

## Non-goals
- Making the positions list faster. That is its own issue.
- A screen for restoring a backup. Restoring means putting the file back by hand.
- Deleting individual executions from within a position.
- Undo or soft-delete. The issue says permanent.
- Changes to import parsing, the OHLC/bars cache, or simulation definitions.
- Materialising or caching positions. This would reverse the "recompute every call" rule, so it
  is out of scope here.
- Multi-user permissions or auth. The app is single-user.

## Affected files
- `routes/positions.py`: new `POST /api/positions/delete` endpoint. Reuses `_parse_filter_from_query`
  semantics for the filter mode.
- `services/positions_service.py`: new `delete_positions(...)` function. Resolves the selection to
  execution IDs and deletes them, with a preview mode that returns the counts and deletes nothing.
- `services/import_pipeline.py` / `services/import_db.py`: skip executions recorded as deleted.
- `services/import_db.py`: reuse `delete_executions` (already exists). It may need chunking for
  large ID lists because of SQLite's variable limit.
- `services/integrity_db.py`: delete integrity issues for removed executions.
- `static/js/positions_list.js`, `templates/positions_list.html`, and CSS in `static/`: checkboxes,
  select-all banner, delete button, confirm dialog. Selection must survive re-render and must not
  trigger the row-click navigation.
- `static/js/api.js`: possibly a small helper for POST/DELETE if none exists.
- `tests/`: new `tests/test_routes_positions_delete.py` and service-level tests.
- A new migration: table `deleted_executions`, keyed by the same columns that make an execution unique in
  `executions`, plus `deleted_at`. Unmerged work on another branch may also add a migration, so take the next free
  number on master.

## Approach
**Selection model.** The client sends one of two bodies:
- explicit: `{"positions": [{"account", "instrument", "entry_execution_id"}, ...]}`, for hand-picked rows;
- filter: `{"filter": {<same keys as GET /api/positions>}, "expected_count": N}`, for "select all
  matching". The server re-resolves the filter itself, so the client never has to hold thousands of IDs.
  It rejects the request with 409 if the resolved count differs from `expected_count`. This stops a
  stale view from deleting more than the user saw.
The filter form must require at least one account, as the issue describes. An empty account list in
filter mode returns 400. No other restriction applies.

**Preview.** Either body may carry `"preview": true`. The server then returns `positions`, `executions` and
`affected_unselected` (unselected positions sharing an execution with the selection) and changes nothing. The dialog shows these
counts. Filter mode takes `expected_count` from the preview.

**Resolution and deletion.** The server builds positions with `build_positions`, applies
`apply_filters`, maps each position to its `execution_ids`, and strips split suffixes with
`strip_split_suffix` (`#close`/`#open` halves map to the parent row). It then deletes those
executions inside one `transaction()`, chunked under SQLite's variable limit. A reversal execution
shared by two adjacent positions is removed once, and both positions are affected. The confirm
dialog and response must report this.

**Cascades and cleanup.** FK cascades require `PRAGMA foreign_keys=ON` on the connection. Verify
this in `db.py` and add a test rather than assuming. Delete `integrity_issues` rows whose
`execution_id` was removed.

**Remaining positions.** Deleting part of a day's executions can change how the leftover
executions pair up, so surviving positions may be rebuilt differently. This is inherent in the
derived model. The spec requires the post-delete list to be consistent with a fresh walk of the
remaining executions.

**Deleted executions stay deleted.** The delete transaction also writes each removed execution's key to
`deleted_executions`. The importer skips those keys and counts them as skipped, not as failed. The existing import rollback
(`ImportPipeline.rollback`) doesn't write to this table, so rolled-back trades can still be imported again.

**Backup.** Before the delete transaction starts, copy the database with SQLite's online backup API (safe with WAL)
to `backups/` beside the database file, named with the date and time. Keep the 5 newest of these copies and remove older ones only
after the delete succeeds. Only files matching this feature's own name pattern may be removed. If the copy fails, delete nothing and return 500 with a message. The confirmation says that a copy is kept, so
"permanent" is accurate about the app and not about those files. `backups/` must be ignored by git.

## Acceptance criteria
1. The positions table has a checkbox per row and a header checkbox that selects all rows on the current page.
2. Clicking a row checkbox does not navigate to the detail page. Clicking elsewhere on the row still does.
3. When at least one account is selected in the account filter and the result spans more than one
   page, a banner offers "Select all N positions matching filters". Choosing it sets the selection
   to the full filtered result set, not only the visible page.
4. With no account filter, the select-all-matching action is not offered (page-level selection
   remains).
5. "Delete selected" is disabled when nothing is selected. Clicking it shows a confirmation that
      states the position and execution counts, how many unselected positions share an execution with the selection, that a
   backup copy is kept, and that deletion can't be undone in the app. Cancel makes no change.
6. Confirming issues one request to `POST /api/positions/delete`. On success the list reloads at a
   valid page number (clamped if the current page no longer exists) and the selection is cleared.
7. Explicit mode: after deleting positions P1..Pk, `GET /api/positions` no longer returns them, and
   `GET /api/positions/<account>/<instrument>/<entry_execution_id>` returns 404 for each.
8. Filter mode: for a seeded DB with accounts A and B, deleting with `{"filter": {"account": ["A"]}}`
   removes every execution of A and none of B's.
9. Filter mode applies every filter field accepted by `GET /api/positions` (instrument, side,
   outcome, dates, and so on). Only positions matching the full filter are deleted.
10. Filter mode with `expected_count` different from the server-resolved count returns 409 and
    deletes nothing.
11. Filter mode with an empty or absent account list returns 400 and deletes nothing.
12. Invalid input (malformed body, unknown filter value, an empty or non-list `positions`, a position
    that does not exist) returns 400 or 404 with a JSON `error`. The operation is atomic: on any
    failure no rows are deleted.
13. Deleted executions are gone from the `executions` table. Rows in `execution_notes`, the flags
    table, `execution_custom_field_values` and `review_attempts` referencing them are gone.
    `integrity_issues` rows for them are removed.
14. Executions of positions that were not selected are untouched. A reversal execution split into
    `#close`/`#open` halves is deleted via its real ID, and the response reports the number of
    executions actually deleted.
15. The response is `{"deleted_positions": n, "deleted_executions": m, "backup": "<file name>"}`.
16. A deleted trade doesn't reappear when the importer re-reads the same file from the start, or reads a new file with the
    same fills. Other rows in that file still import. A trade removed by import rollback can still be imported again.
17. Each delete first writes a readable backup that still contains the deleted rows. If the backup fails, nothing is deleted. After
    six deletes, five backups remain, and unrelated files in `backups/` are untouched. A refused request (400, 404,
    409) makes no backup.
18. All pre-existing tests pass unchanged, apart from the deselects already in `.ci/test.sh`.

19. A preview returns correct counts for both modes, including a reversal shared with an unselected position, and changes no
    row and makes no backup. `expected_count` isn't required in a preview.

## Test plan
`./.ci/kit/remote-test.sh` runs `.ci/test.sh`, which runs `ruff` and `pytest`. It must prove:
- Route tests in `tests/test_routes_positions_delete.py`, using the existing fixtures from
  `tests/test_routes_positions.py`, cover criteria 7-12, 14 and 15: happy paths, 400/404/409,
  and atomicity (inject a failure mid-delete, then assert the row count is unchanged).
- Service tests cover criteria 13 and 14: cascade and cleanup of dependent tables (including that
  foreign keys are enforced on the connection), split-suffix handling, chunking with more than
  1,000 IDs, and positions sharing a reversal execution.
- Importer tests cover criterion 16 (re-import after delete, and after rollback).
- Backup tests cover criterion 17, using a temporary folder and an injected copy failure.
- The front-end has no JS test harness in the repo. Criteria 1-6 are covered by manual checks
  recorded in the PR description. If a harness is wanted, raise it on the issue.

## Decisions (review, 2026-12-28)
1. **Re-import:** deleted executions are remembered and the importer skips them (option b). Cursors don't change.
2. **Select all matching** needs at least one account in the filter.
3. **Speed** of the list with thousands of trades is a separate issue. This one changes no list query.
4. **Reversals:** a position that shares an execution with a selected one may be deleted from or change. That is allowed, and the
   confirmation says how many unselected positions are affected.
5. **Confirmation:** a normal dialog, with the position, execution and affected-position counts.
6. **Logging:** one log line per delete with the counts, the mode and the backup file name.
7. **OHLC bars** are left alone.
8. **Backup:** the database is copied before each delete.

## Open questions
None.
