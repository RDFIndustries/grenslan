"""The core-enforced shared invocation budget (PC-057, EXECUTION-DESIGN.md E2)."""

from __future__ import annotations

import pytest

from grenslan.service.execution import BudgetExhausted, BudgetLedger, InvocationBudget

pytestmark = pytest.mark.gate("F-G11")


def budget(download_bytes: int = 1000) -> InvocationBudget:
    return InvocationBudget(deadline=0.0, download_bytes=download_bytes, output_bytes=1)


def test_charges_accumulate_and_refuse_past_limit() -> None:
    shared = budget(1000)
    shared.charge_download(600)
    shared.charge_download(400)
    assert shared.remaining_download == 0
    with pytest.raises(BudgetExhausted):
        shared.charge_download(1)
    assert shared.remaining_download == 0


def test_refused_charge_consumes_nothing() -> None:
    shared = budget(1000)
    shared.charge_download(900)
    with pytest.raises(BudgetExhausted):
        shared.charge_download(200)
    assert shared.remaining_download == 100


def test_ledger_charges_through_the_handle() -> None:
    ledger = BudgetLedger()
    shared = budget(500)
    handle = ledger.open(shared)
    assert handle.startswith("bud_")
    assert len(handle) > 16
    ledger.charge(handle, 300)
    assert shared.remaining_download == 200
    with pytest.raises(BudgetExhausted):
        ledger.charge(handle, 201)


def test_closed_handle_has_no_capacity() -> None:
    ledger = BudgetLedger()
    handle = ledger.open(budget(500))
    ledger.close(handle)
    with pytest.raises(BudgetExhausted):
        ledger.charge(handle, 1)
    with pytest.raises(BudgetExhausted):
        ledger.charge("bud_unknown", 1)


def test_handles_are_distinct() -> None:
    ledger = BudgetLedger()
    assert ledger.open(budget()) != ledger.open(budget())
