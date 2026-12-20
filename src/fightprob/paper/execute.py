"""Send the paper trader's buys to Kalshi as real orders (`paper live --execute`).

Each buy the rules make goes out as an immediate-or-cancel limit order at the dearest price
the paper fill took, so it never pays more than the paper trader would have, and what does
not fill at once is cancelled. The order's row then carries what really filled (`contracts`,
`paid`, `fee`), so the budgets count real dollars; the paper fill is kept under `paper` and
Kalshi's answer under `real`.

Three guards: a file named STOP in the run folder stops new orders; so do `MAX_ERRORS`
failed orders in a row; and no buy goes out that could take the card's real spending past
`max_spend`. A failed order is never sent again: it may have filled.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

Json = dict[str, Any]
MAX_ERRORS = 3
STOP = "STOP"


class Placer(Protocol):
    def place(
        self, ticker: str, side: str, count: int, price: float, *, reduce_only: bool = False
    ) -> Json: ...


def is_sell(order: Json) -> bool:
    """The winner rule's sell: a no bought against yes contracts already held."""
    return order["rule"] in ("winner", "knockdown") and order["side"] == "no"


class Executor:
    def __init__(
        self,
        placer: Placer,
        out: Path,
        max_spend: float,
        log: Callable[[str], None] = print,
        orders_file: str = "orders.jsonl",
    ) -> None:
        self.placer, self.out, self.max_spend, self.log = placer, out, max_spend, log
        self.errors = 0
        self.spent = 0.0
        path = out / orders_file
        if path.exists():  # a restart keeps count of the real money spent
            for line in path.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                if "real" in row and not is_sell(row):
                    self.spent += row["paid"] + row["fee"]

    def _why_not(self, order: Json, count: int) -> str | None:
        if (self.out / STOP).exists():
            return "stop file"
        if self.errors >= MAX_ERRORS:
            return f"stopped after {MAX_ERRORS} failed orders"
        if count < 1:
            return "under one contract"
        cost = (order["paid"] + order["fee"]) * count / order["contracts"]
        if not is_sell(order) and self.spent + cost > self.max_spend + 1e-9:
            return f"over the card's ${self.max_spend:,.2f} cap"
        return None

    def __call__(self, orders: list[Json]) -> list[Json]:
        return [self._send(order) if order["contracts"] > 0 else order for order in orders]

    def _send(self, order: Json) -> Json:
        # shortcut: whole contracts only, as not every market takes fractions; send
        # fractions once the demo run shows which markets do.
        count = int(order["contracts"])
        paper = {key: order[key] for key in ("contracts", "paid", "fee")}
        none: Json = {**order, "contracts": 0.0, "paid": 0.0, "fee": 0.0, "paper": paper}
        why = self._why_not(order, count)
        if why is not None:
            self.log(f"    real: {order['ticker']} {order['side']} not sent: {why}")
            return {**none, "real": {"skipped": why}}
        yes_side = order["side"] == "yes"
        # Kalshi prices every order on the yes side: a no bought at p is yes sold at 1 - p.
        price = order["worst_price"] if yes_side else round(1 - order["worst_price"], 4)
        try:
            answer = self.placer.place(
                order["ticker"], "bid" if yes_side else "ask", count, price,
                reduce_only=is_sell(order),
            )  # fmt: skip
        except Exception as error:
            self.errors += 1
            self.log(f"    real: {order['ticker']} order failed ({self.errors}): {error!r}")
            return {**none, "real": {"error": repr(error)}}
        self.errors = 0
        filled = float(answer.get("fill_count") or 0)
        yes_price = float(answer.get("average_fill_price") or 0)
        each = yes_price if yes_side else 1 - yes_price
        paid, fee = filled * each, filled * float(answer.get("average_fee_paid") or 0)
        if not is_sell(order):
            self.spent += paid + fee
        self.log(
            f"    real: {'SELL' if is_sell(order) else 'BUY'} {order['ticker']} "
            f"{order['side']} {filled:.0f} of {count} at {each:.2f}, fee ${fee:.2f}; "
            f"card's real spending ${self.spent:,.2f} of ${self.max_spend:,.2f}"
        )
        return {**order, "contracts": filled, "paid": paid, "fee": fee, "paper": paper,
                "real": answer}  # fmt: skip
