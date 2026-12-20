"""Synthetic cash decision inputs and deterministic daily cash movement."""

from decimal import Decimal

SCENARIO = {
    "currency": "INR",
    "opening_cash": "300000.00",
    "cash_floor": "150000.00",
    "bank_snapshot_id": "DEMO-TREASURY-BAL-01",
    "collection": {"id": "DEMO-FORECAST-AR-01", "amount": "180000.00", "day": 2},
    "supplier": {"id": "DEMO-AP-01", "amount": "220000.00", "day": 3},
}


def project_cash(receipt_delay_days, scenario=SCENARIO, *, horizon=7):
    receipt = scenario["collection"]
    supplier = scenario["supplier"]
    cash = Decimal(scenario["opening_cash"])
    cash_floor = Decimal(scenario["cash_floor"])
    daily = []
    for day in range(1, horizon + 1):
        receipt_today = (
            Decimal(receipt["amount"]) if day == receipt["day"] + receipt_delay_days else 0
        )
        payment_today = Decimal(supplier["amount"]) if day == supplier["day"] else 0
        # When both fall on the same day, assume the debit arrives before the credit.
        cash -= payment_today
        low = cash
        cash += receipt_today
        daily.append({"day": day, "closing_cash": str(cash), "low_cash": str(low)})
    lowest = min(daily, key=lambda row: Decimal(row["low_cash"]))
    return {
        "receipt_delay_days": receipt_delay_days,
        "daily": daily,
        "lowest_cash": lowest["low_cash"],
        "lowest_day": lowest["day"],
        "buffer_shortfall": str(max(Decimal("0.00"), cash_floor - Decimal(lowest["low_cash"]))),
    }
