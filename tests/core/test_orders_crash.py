"""Exactly-once execution of an approved batch across a crash at ANY durable step.

Reasons:
  * defect reproduced 2026-11-24: a process killed right after the POST (before the
    'submitted' write) left a PLACING record; re-submitting the same origin_id — which
    scripts/hl_live_order.py --origin promises is safe — placed the order a SECOND time;
  * invariant between runs: reprocessing the same batch of approved intents after a crash
    (and after a crash DURING that recovery) never adds an order at the exchange, and every
    approved intent ends filled exactly once — none is lost, none runs twice.

The crash is injected in-process at the k-th step of the order path: each durable write
(append / checkpoint) and each POST. Mode "before" dies before the step; mode "halfway"
leaves what SIGKILL leaves — a torn WAL line, a checkpoint .tmp that was never renamed, or a
POST the exchange applied whose response never came back. Nothing in the order path catches
BaseException, and the exchange (MockBitsoAPI) outlives the process, as the real one does.
The simulation runner's WAL is killed with a real SIGKILL in test_wal_replay.py.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import tempfile

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from treasuryforge.control_totals import reconcile_balances
from treasuryforge.exchanges.bitso.executor import BitsoExecutor
from treasuryforge.exchanges.bitso.mock import MockBitsoAPI
from treasuryforge.exchanges.bitso.signer import BitsoSigner, NonceV2
from treasuryforge.journal import Journal
from treasuryforge.orders import IdempotentOrderManager, OrderState
from treasuryforge.types import Intent, Side

POST = ("POST", "/api/v3/orders/")


class _Killed(BaseException):
    """Stands in for SIGKILL: not an Exception, so no handler in the order path sees it."""


class _Crash:
    """Counts the steps of one process incarnation and kills it at step `kill_at`."""

    def __init__(self, kill_at: int = 0, halfway: bool = False) -> None:
        self.kill_at, self.halfway, self.steps = kill_at, halfway, 0

    def step(self, leave_partial) -> None:
        self.steps += 1
        if self.steps == self.kill_at:
            if self.halfway:
                leave_partial()
            raise _Killed()


class _CrashingJournal(Journal):
    def __init__(self, directory: str, crash: _Crash) -> None:
        self.crash = crash
        super().__init__(directory)

    def append_event(self, event: dict) -> int:
        def torn_line() -> None:
            with open(self.ledger_path, "a", encoding="utf-8") as f:
                f.write('{"kind":"order","torn')
        self.crash.step(torn_line)
        return super().append_event(event)

    def checkpoint(self, state: dict) -> None:
        def tmp_never_renamed() -> None:
            fd, _ = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write('{"orders": {"half')
        self.crash.step(tmp_never_renamed)
        super().checkpoint(state)


class _CrashingExecutor:
    """The real BitsoExecutor; a crash can hit before the POST leaves or after the exchange
    applied it (response lost)."""

    def __init__(self, inner: BitsoExecutor, crash: _Crash) -> None:
        self.inner, self.crash = inner, crash

    def place_order(self, intent, origin_id):
        if self.crash.steps + 1 == self.crash.kill_at and self.crash.halfway:
            self.inner.place_order(intent, origin_id)       # landed, but we die before hearing it
        self.crash.step(lambda: None)
        return self.inner.place_order(intent, origin_id)

    def reconcile(self, handle, symbol):
        return self.inner.reconcile(handle, symbol)


def _exchange() -> tuple[MockBitsoAPI, BitsoExecutor]:
    api = MockBitsoAPI(balances={"mxn": 100_000.0, "btc": 1.0})
    clock = itertools.count(1_700_000_000_000)
    signer = BitsoSigner("k", "s", NonceV2(now_ms=lambda: next(clock), salt=lambda: 0))
    return api, BitsoExecutor(signer, api, book_map={"BTC": "btc_mxn"})


BATCH = [
    ("lote:BTC:1", Intent("BTC", Side.BUY, 0.0002)),
    ("lote:BTC:2", Intent("BTC", Side.SELL, 0.0001)),
    ("lote:BTC:3", Intent("BTC", Side.BUY, 0.0003)),
]


def _incarnation(api_exec, directory: str, batch, crash: _Crash, *, recover: bool):
    """One process lifetime: build the manager from disk, (recover,) submit the batch."""
    mgr = IdempotentOrderManager(_CrashingExecutor(api_exec, crash), _CrashingJournal(directory, crash))
    if recover:
        mgr.recover()
    return [mgr.submit(intent, oid, "BTC") for oid, intent in batch]


def _run_until_done(directory: str, batch, crashes: list[_Crash], *, recover: bool = True):
    api, ex = _exchange()
    for crash in crashes:                       # each crash kills one incarnation part-way
        with contextlib.suppress(_Killed):      # dying here is the point of the test
            _incarnation(ex, directory, batch, crash, recover=recover)
    final = _incarnation(ex, directory, batch, _Crash(), recover=recover)
    return api, final


def _orders_at_exchange(api: MockBitsoAPI, origin_id: str) -> int:
    return sum(1 for o in api.orders.values() if o.get("origin_id") == origin_id)


def _exactly_once_violations(api: MockBitsoAPI, batch, outcomes) -> list[str]:
    out = []
    for (oid, _), outcome in zip(batch, outcomes):
        if outcome.state is not OrderState.FILLED:
            out.append(f"{oid}: ended {outcome.state.value}, not filled")
        n = _orders_at_exchange(api, oid)
        if n != 1:
            out.append(f"{oid}: {n} orders at the exchange")
    return out


def _steps_of_a_clean_run(batch) -> int:
    crash = _Crash()
    with tempfile.TemporaryDirectory() as d:
        _api, ex = _exchange()
        _incarnation(ex, d, batch, crash, recover=True)
    return crash.steps


# -- the exact defect ---------------------------------------------------------
def test_resubmit_after_a_crash_right_after_the_post_does_not_place_twice(tmp_path):
    # steps of one order: 1 append(placing) 2 checkpoint(placing) 3 POST 4 append(submitted)...
    # die at 4: the exchange has the order, the journal still says PLACING.
    api, final = _run_until_done(str(tmp_path), BATCH[:1], [_Crash(kill_at=4)], recover=False)
    assert _orders_at_exchange(api, "lote:BTC:1") == 1          # was 2 before the fix
    assert final[0].state is OrderState.FILLED


def test_a_placing_record_read_back_from_disk_is_unknown_until_reconciled(tmp_path):
    _api, ex = _exchange()
    with pytest.raises(_Killed):
        _incarnation(ex, str(tmp_path), BATCH[:1], _Crash(kill_at=4), recover=False)
    reborn = IdempotentOrderManager(ex, Journal(str(tmp_path)))
    rec = reborn._orders["lote:BTC:1"]
    assert (rec.state, rec.reason) == (OrderState.UNKNOWN, "recovered mid-flight")


def test_an_approved_intent_whose_post_never_left_is_placed_once_after_restart(tmp_path):
    # die BEFORE the POST (step 3, clean): journal says PLACING, the exchange never saw it.
    api, final = _run_until_done(str(tmp_path), BATCH[:1], [_Crash(kill_at=3)])
    assert _orders_at_exchange(api, "lote:BTC:1") == 1          # not lost ...
    assert final[0].is_filled                                    # ... and not doubled


# -- every step of the path, both ways of dying --------------------------------
# recover=True is the Service path (recover() before the loop); recover=False is a plain
# re-submit of the same origin ids, as scripts/hl_live_order.py --origin does.
@pytest.mark.parametrize("recover", [True, False], ids=["with-recover", "plain-resubmit"])
def test_a_crash_at_every_step_never_loses_nor_duplicates_an_approved_intent(tmp_path, recover):
    total = _steps_of_a_clean_run(BATCH)
    assert total == 3 * 7          # per order: 3 appends + 3 checkpoints + 1 POST
    failures = []
    for k in range(1, total + 1):
        for halfway in (False, True):
            d = str(tmp_path / f"k{k}-{'halfway' if halfway else 'before'}")
            api, final = _run_until_done(d, BATCH, [_Crash(k, halfway)], recover=recover)
            failures += [f"step {k} {'halfway' if halfway else 'before'}: {v}"
                         for v in _exactly_once_violations(api, BATCH, final)]
    assert failures == []


def _executor_for(api: MockBitsoAPI) -> BitsoExecutor:
    clock = itertools.count(1_800_000_000_000)
    signer = BitsoSigner("k", "s", NonceV2(now_ms=lambda: next(clock), salt=lambda: 0))
    return BitsoExecutor(signer, api, book_map={"BTC": "btc_mxn"})


def test_reprocessing_the_same_batch_is_idempotent(tmp_path):
    # step 10 halfway = the 2nd order's POST landed but its response was lost (the defect's class)
    api, first = _run_until_done(str(tmp_path), BATCH, [_Crash(kill_at=10, halfway=True)])
    posts_before = api.calls.count(POST)
    again = _incarnation(_executor_for(api), str(tmp_path), BATCH, _Crash(), recover=True)
    assert api.calls.count(POST) == posts_before                 # no new order reached the exchange
    assert [(o.state, o.fill) for o in again] == [(o.state, o.fill) for o in first]


def test_fills_of_a_crashed_batch_reconcile_with_the_exchange_balances(tmp_path):
    # cuadre: what the journal says was filled == what moved at the exchange (fee in BASE on a
    # BUY, in QUOTE on a SELL), even when the batch was interrupted at the 2nd order's POST.
    api, final = _run_until_done(str(tmp_path), BATCH, [_Crash(kill_at=10, halfway=True)])
    before = {"quote": 100_000.0, "BTC": 1.0}
    after = {"quote": api.balances["mxn"], "BTC": api.balances["btc"]}
    assert reconcile_balances(before, [o.fill for o in final if o.fill], after) == []
    lost = [o.fill for o in final if o.fill][1:]                  # control negativo: drop one fill
    assert reconcile_balances(before, lost, after) != []


# -- property: arbitrary batches, crash points, and a crash during recovery ----
_intents = st.lists(
    st.tuples(st.sampled_from([Side.BUY, Side.SELL]),
              st.integers(min_value=2, max_value=50).map(lambda n: n / 100_000)),
    min_size=1, max_size=4)


@settings(max_examples=40, deadline=None)
@given(sides_amounts=_intents,
       crashes=st.lists(st.tuples(st.integers(min_value=1, max_value=30), st.booleans()),
                        max_size=2),
       recover=st.booleans())
def test_property_exactly_once_under_repeated_crashes(sides_amounts, crashes, recover):
    batch = [(f"p:BTC:{i}", Intent("BTC", side, amount))
             for i, (side, amount) in enumerate(sides_amounts)]
    with tempfile.TemporaryDirectory() as d:
        api, final = _run_until_done(d, batch, [_Crash(k, h) for k, h in crashes], recover=recover)
        assert _exactly_once_violations(api, batch, final) == []
        posts = api.calls.count(POST)
        again = _incarnation(_executor_for(api), d, batch, _Crash(), recover=recover)
        assert api.calls.count(POST) == posts
        assert [o.fill for o in again] == [o.fill for o in final]
