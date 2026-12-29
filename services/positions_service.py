import time
from dataclasses import dataclass
from pathlib import Path

from db import read_conn, transaction
from logging_config import get_logger
from models.browsing import PageMeta, PositionListPage
from models.execution import Execution
from models.position import Fill, Position
from services.db_backup import backup_database, backup_dir_for, prune_backups
from services.execution_db import load_executions
from services.flags import list_flags_for_executions
from services.import_db import delete_executions
from services.integrity_db import delete_issues_for_executions
from services.notes import list_notes_for_executions, strip_split_suffix
from services.position_filters import PositionFilter, apply_filters, paginate
from services.positions import build_positions, build_positions_and_fills

log = get_logger("positions.delete")


def list_positions(
    db_path: Path | str,
    *,
    account: str | None = None,
    instrument: str | None = None,
) -> list[Position]:
    """Load executions per filters, group by (account, instrument), build positions."""
    executions = load_executions(db_path, account=account, instrument=instrument)
    groups: dict[tuple[str, str], list[Execution]] = {}
    for e in executions:
        groups.setdefault((e.account, e.instrument), []).append(e)

    positions: list[Position] = []
    for _key, group in groups.items():
        p, _issues = build_positions(group)
        positions.extend(p)
    return positions


def get_position(
    db_path: Path | str,
    *,
    account: str,
    instrument: str,
    entry_execution_id: str,
) -> Position | None:
    positions = list_positions(db_path, account=account, instrument=instrument)
    for p in positions:
        if p.entry_execution_id == entry_execution_id:
            return p
    return None


def get_position_with_fills(
    db_path: Path | str,
    *,
    account: str,
    instrument: str,
    entry_execution_id: str,
) -> tuple[Position, list[Fill]] | None:
    """Like get_position, but also returns the walk-order Fill list —
    reversal executions appear as their #close/#open halves."""
    executions = load_executions(db_path, account=account, instrument=instrument)
    pairs, _issues = build_positions_and_fills(executions)
    for p, fills in pairs:
        if p.entry_execution_id == entry_execution_id:
            return p, fills
    return None


def list_positions_page(
    db_path: Path | str,
    *,
    filter_: PositionFilter,
    page: int,
    page_size: int,
) -> PositionListPage:
    """Compute positions for the scope implied by the filter, apply all
    remaining filters, sort newest-first by entry_time, and paginate.

    Rule 4 from doc 12: this function recomputes positions on every call.
    No cache, no materialization.
    """
    # Push down the single-account case as a SQL WHERE filter for efficiency.
    # For zero or multiple accounts, load the superset and let apply_filters
    # narrow in Python — executions is a small table (one user).
    pushdown_account = filter_.accounts[0] if len(filter_.accounts) == 1 else None
    executions = load_executions(
        db_path,
        account=pushdown_account,
        instrument=filter_.instrument,
    )
    groups: dict[tuple[str, str], list] = {}
    for e in executions:
        groups.setdefault((e.account, e.instrument), []).append(e)

    all_positions = []
    for _key, group in groups.items():
        ps, _issues = build_positions(group, with_issues=False)
        all_positions.extend(ps)

    all_positions.sort(key=lambda p: p.entry_time, reverse=True)
    filtered = apply_filters(all_positions, filter_)
    slice_, total = paginate(filtered, page=page, page_size=page_size)
    return PositionListPage(
        positions=slice_,
        page=PageMeta(page=max(1, page), page_size=max(1, page_size), total=total),
    )


def get_filter_options(db_path: Path | str) -> dict:
    """Return the set of accounts and instruments that currently have any
    execution in the database."""
    with read_conn(db_path) as conn:
        accounts = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT account FROM executions ORDER BY account"
            ).fetchall()
        ]
        instruments = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT instrument FROM executions ORDER BY instrument"
            ).fetchall()
        ]
    return {"accounts": accounts, "instruments": instruments}


def attach_metadata(db_path: Path | str, position) -> dict:
    """Return the detail-response envelope for one position."""
    from services.custom_fields import CustomFieldsService

    notes = list_notes_for_executions(db_path, position.execution_ids)
    reviewed = list_flags_for_executions(db_path, position.execution_ids)
    svc = CustomFieldsService(db_path)
    custom_fields = svc.values_for_position(
        execution_ids=position.execution_ids,
        entry_execution_id=position.entry_execution_id,
    )
    return {
        "position": position.model_dump(),
        "notes": notes,
        "reviewed": reviewed,
        "custom_fields": custom_fields,
    }


class DeleteRequestError(Exception):
    """A refused delete request. `status` is the HTTP status to return."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class DeleteOutcome:
    positions: int
    executions: int
    affected_unselected: int
    backup: str | None = None


def _build_all_positions(db_path: Path | str) -> list[Position]:
    groups: dict[tuple[str, str], list[Execution]] = {}
    for e in load_executions(db_path):
        groups.setdefault((e.account, e.instrument), []).append(e)
    positions: list[Position] = []
    for group in groups.values():
        ps, _issues = build_positions(group)
        positions.extend(ps)
    return positions


def delete_positions(
    db_path: Path | str,
    *,
    positions: list[tuple[str, str, str]] | None = None,
    filter_: PositionFilter | None = None,
    expected_count: int | None = None,
    preview: bool = False,
    backup_dir: Path | str | None = None,
) -> DeleteOutcome:
    """Permanently delete the executions behind the selected positions.

    Selection is either explicit (account, instrument, entry_execution_id)
    keys or a filter, which must name at least one account. With
    `preview=True` nothing is changed and no backup is made.

    Order: resolve and validate (refusals make no backup) -> copy the database
    -> one transaction that deletes executions and integrity issues and records
    the deleted keys -> prune old backups (only after success).
    """
    if (positions is None) == (filter_ is None):
        raise DeleteRequestError("provide exactly one of positions or filter")

    all_positions = _build_all_positions(db_path)
    if positions is not None:
        by_key = {(p.account, p.instrument, p.entry_execution_id): p for p in all_positions}
        keys = list(dict.fromkeys(positions))
        for k in keys:
            if k not in by_key:
                raise DeleteRequestError("position not found: " + "/".join(k), 404)
        selected = [by_key[k] for k in keys]
        mode = "explicit"
    else:
        if not filter_.accounts:
            raise DeleteRequestError("filter must include at least one account")
        selected = apply_filters(all_positions, filter_)
        if not preview and expected_count is not None and expected_count != len(selected):
            raise DeleteRequestError(
                f"selection changed: expected {expected_count} positions, found {len(selected)}",
                409,
            )
        mode = "filter"

    # Split halves (#close/#open) map to their real parent row; a reversal
    # shared by two adjacent positions is counted and deleted once.
    id_account: dict[str, str] = {}
    for p in selected:
        for eid in p.execution_ids:
            id_account[strip_split_suffix(eid)] = p.account
    real_ids = sorted(id_account)

    selected_keys = {(p.account, p.instrument, p.entry_execution_id) for p in selected}
    doomed = set(real_ids)
    affected = sum(
        1
        for p in all_positions
        if (p.account, p.instrument, p.entry_execution_id) not in selected_keys
        and any(strip_split_suffix(e) in doomed for e in p.execution_ids)
    )
    outcome = DeleteOutcome(len(selected), len(real_ids), affected)
    if preview:
        return outcome
    if not real_ids:
        raise DeleteRequestError("nothing to delete")

    dest_dir = Path(backup_dir) if backup_dir is not None else backup_dir_for(db_path)
    backup_path = backup_database(db_path, dest_dir)
    now = int(time.time())
    with transaction(db_path) as conn:
        removed = delete_executions(conn, real_ids)
        if removed != len(real_ids):
            raise RuntimeError(f"expected to delete {len(real_ids)} executions, deleted {removed}")
        delete_issues_for_executions(conn, real_ids)
        conn.executemany(
            "INSERT OR IGNORE INTO deleted_executions (nt_execution_id, account, deleted_at)"
            " VALUES (?,?,?)",
            [(eid, acct, now) for eid, acct in id_account.items()],
        )
    prune_backups(dest_dir)
    log.info(
        "positions deleted",
        extra={
            "mode": mode,
            "positions": outcome.positions,
            "executions": outcome.executions,
            "backup_file": backup_path.name,
        },
    )
    return DeleteOutcome(outcome.positions, outcome.executions, affected, backup_path.name)
