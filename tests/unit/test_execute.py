import json
from pathlib import Path
from typing import Any

import pytest

from fightprob.paper import execute
from fightprob.paper.execute import Executor


class FakePlacer:
    """Fills `fill` of each order at its limit, with a cent's fee a contract; or raises."""

    def __init__(self, fill: float | None = None, fails: bool = False) -> None:
        self.sent: list[tuple[Any, ...]] = []
        self.fill, self.fails = fill, fails

    def place(
        self, ticker: str, side: str, count: int, price: float, *, reduce_only: bool = False
    ) -> dict[str, Any]:
        self.sent.append((ticker, side, count, price, reduce_only))
        if self.fails:
            raise RuntimeError("Kalshi POST: 500")
        filled = count if self.fill is None else self.fill
        return {"order_id": "o1", "fill_count": f"{filled:.2f}", "remaining_count": "0.00",
                "average_fill_price": f"{price:.4f}", "average_fee_paid": "0.0100"}  # fmt: skip


def _order(rule: str = "distance", side: str = "yes", contracts: float = 12.5,
           worst: float = 0.40) -> dict[str, Any]:  # fmt: skip
    paid = contracts * worst
    return {"fight_id": "1", "rule": rule, "ticker": "T", "side": side, "fighter": "a", "k": None,
            "contracts": contracts, "paid": paid, "fee": 0.2, "worst_price": worst}  # fmt: skip


def test_a_yes_buy_is_a_bid_at_the_worst_paper_price_in_whole_contracts(tmp_path: Path) -> None:
    placer = FakePlacer()
    (row,) = Executor(placer, tmp_path, 100.0, log=lambda _: None)([_order()])
    assert placer.sent == [("T", "bid", 12, 0.40, False)]
    assert row["contracts"] == 12.0
    assert (row["paid"], row["fee"]) == (pytest.approx(4.8), pytest.approx(0.12))
    assert row["paper"]["contracts"] == 12.5 and row["real"]["order_id"] == "o1"


def test_a_no_buy_sells_yes_at_one_less_the_price_and_pays_the_no_price(tmp_path: Path) -> None:
    placer = FakePlacer()
    (row,) = Executor(placer, tmp_path, 100.0, log=lambda _: None)([_order(side="no", worst=0.3)])
    assert placer.sent == [("T", "ask", 12, 0.7, False)]
    assert row["paid"] == pytest.approx(12 * 0.3)


def test_a_partial_fill_counts_only_what_filled(tmp_path: Path) -> None:
    run = Executor(FakePlacer(fill=5), tmp_path, 100.0, log=lambda _: None)
    (row,) = run([_order()])
    assert row["contracts"] == 5.0 and run.spent == pytest.approx(5 * 0.41)


def test_the_winner_rules_sell_only_reduces_and_is_not_spending(tmp_path: Path) -> None:
    placer = FakePlacer()
    run = Executor(placer, tmp_path, 100.0, log=lambda _: None)
    run([_order(rule="winner", side="no", worst=0.5)])
    assert placer.sent[0][1:] == ("ask", 12, 0.5, True) and run.spent == 0.0


def test_nothing_is_sent_with_a_stop_file_or_past_the_cap(tmp_path: Path) -> None:
    placer = FakePlacer()
    run = Executor(placer, tmp_path, 4.0, log=lambda _: None)
    (row,) = run([_order()])  # $5.20 of paper cost against a $4 cap
    assert row["real"]["skipped"].startswith("over the card's") and row["contracts"] == 0.0
    (tmp_path / execute.STOP).touch()
    (row,) = Executor(placer, tmp_path, 100.0, log=lambda _: None)([_order()])
    assert row["real"] == {"skipped": "stop file"} and placer.sent == []


def test_failed_orders_are_not_resent_and_three_in_a_row_stop_the_card(tmp_path: Path) -> None:
    placer = FakePlacer(fails=True)
    run = Executor(placer, tmp_path, 100.0, log=lambda _: None)
    rows = run([_order() for _ in range(4)])
    assert len(placer.sent) == execute.MAX_ERRORS
    assert all(row["contracts"] == 0.0 for row in rows)
    assert rows[-1]["real"]["skipped"].startswith("stopped after")


def test_unbought_rows_pass_through_and_a_restart_keeps_the_real_spending(tmp_path: Path) -> None:
    placer = FakePlacer()
    run = Executor(placer, tmp_path, 100.0, log=lambda _: None)
    rows = run([_order(), {**_order(), "contracts": 0.0}])
    assert rows[1] == {**_order(), "contracts": 0.0} and len(placer.sent) == 1
    (tmp_path / "orders.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert Executor(placer, tmp_path, 100.0).spent == pytest.approx(run.spent)
