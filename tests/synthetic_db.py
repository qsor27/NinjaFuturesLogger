"""Deterministic synthetic executions for the positions benchmark and equivalence tests."""

import random
from pathlib import Path

from models.execution import Execution
from tests.conftest import make_execution, seed_executions

ACCOUNTS = ("Sim101", "Sim102", "Live1", "Live2", "Prop1")
INSTRUMENTS = ("MNQ 03-26", "MES 03-26", "MGC 04-26", "MCL 05-26")
ORDER_NAMES = (None, None, "Entry", "GateMktNextOpen", "GateLmtNextOpen", "GateLmtNextOpenCT")
START_TS = 1_767_000_000  # late Dec 2025
SEED = 20260428


def _ex(eid, account, instrument, ts, side, qty, price, entry_exit, pos_after, name=None):
    return make_execution(
        eid,
        account=account,
        instrument=instrument,
        timestamp=ts,
        side=side,
        original_action=side,
        quantity=qty,
        price=price,
        commission=round(0.5 * qty, 2),
        entry_exit=entry_exit,
        position_after=pos_after,
        imported_at=ts,
        order_name=name,
    )


def synthetic_executions(n_positions: int, *, seed: int = SEED) -> list[Execution]:
    """About `n_positions` positions spread over accounts x instruments.

    Mostly entry/exit pairs; every 10th trade is a reversal (entry, a sell of 2
    that flips the side, then a fill that closes), and some (account,
    instrument) pairs end with an open position. Same seed, same rows.
    """
    rng = random.Random(seed)
    pairs = [(a, i) for a in ACCOUNTS for i in INSTRUMENTS]
    clocks = {pair: START_TS + k * 7 for k, pair in enumerate(pairs)}
    open_pairs: dict[tuple[str, str], tuple] = {}
    execs: list[Execution] = []
    counter = 0
    made = 0
    while made < n_positions:
        pair = pairs[rng.randrange(len(pairs))]
        account, instrument = pair
        ts = clocks[pair] + rng.randrange(60, 4 * 3600)
        price = round(rng.uniform(1000, 25000), 2)
        name = rng.choice(ORDER_NAMES)
        counter += 1
        eid = f"x{counter:07d}"
        long_ = rng.random() < 0.5
        buy, sell = ("Buy", "Sell") if long_ else ("Sell", "Buy")
        held = "1 L" if long_ else "1 S"
        move = round(rng.uniform(-50, 60), 2)
        if counter % 10 == 0:
            flipped = "1 S" if long_ else "1 L"
            execs.append(_ex(eid + "a", account, instrument, ts, buy, 1, price, "Entry", held, name))
            ts += rng.randrange(30, 900)
            execs.append(
                _ex(eid + "b", account, instrument, ts, sell, 2, price + move, "Exit", flipped)
            )
            ts += rng.randrange(30, 900)
            execs.append(_ex(eid + "c", account, instrument, ts, buy, 1, price, "Exit", "-"))
            made += 2
        elif counter % 97 == 0 and pair not in open_pairs:
            # Left open: parked until every closed trade of the pair is written.
            open_pairs[pair] = (eid + "a", buy, price, held, name)
            made += 1
        else:
            qty = rng.choice((1, 1, 2, 3))
            side_tag = "L" if long_ else "S"
            execs.append(
                _ex(eid + "a", account, instrument, ts, buy, qty, price, "Entry",
                    f"{qty} {side_tag}", name)
            )
            ts += rng.randrange(30, 3600)
            execs.append(
                _ex(eid + "b", account, instrument, ts, sell, qty, price + move, "Exit", "-")
            )
            made += 1
        clocks[pair] = ts + 1
    for (account, instrument), (eid, buy, price, held, name) in open_pairs.items():
        ts = clocks[(account, instrument)] + 60
        execs.append(_ex(eid, account, instrument, ts, buy, 1, price, "Entry", held, name))
    return execs


def seed_synthetic(db_path: Path | str, n_positions: int, *, seed: int = SEED) -> None:
    seed_executions(db_path, synthetic_executions(n_positions, seed=seed))
