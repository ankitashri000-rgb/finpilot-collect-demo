"""Validated, adapter-independent filtering before NetSuite records enter the ledger."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class InvoiceImportFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    customer: str = Field(default="", max_length=200)
    customer_id: str = Field(default="", max_length=120)
    invoice_number: str = Field(default="", max_length=120)
    due_from: date | None = None
    due_to: date | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    min_amount: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    max_amount: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    aging: Literal["all", "not_due", "overdue", "1_30", "31_60", "61_90", "90_plus"] = "all"
    limit: int = Field(default=200, ge=1, le=200)
    preview: bool = False

    @model_validator(mode="after")
    def check_ranges(self):
        if self.due_from and self.due_to and self.due_from > self.due_to:
            raise ValueError("Due date from must be on or before due date to.")
        if (
            self.min_amount is not None
            and self.max_amount is not None
            and self.min_amount > self.max_amount
        ):
            raise ValueError("Minimum open balance must not exceed maximum open balance.")
        if (self.min_amount is not None or self.max_amount is not None) and not self.currency:
            raise ValueError("Select a currency when filtering by open balance.")
        return self


def select_invoices(rows, filters, today=None):
    today = today or date.today()
    result = []
    for row in rows:
        if filters.customer.casefold() not in row["customer_name"].casefold():
            continue
        if filters.customer_id and filters.customer_id != str(row["customer_id"]):
            continue
        if filters.invoice_number.casefold() not in row["invoice_number"].casefold():
            continue
        due = date.fromisoformat(row["due_date"])
        amount = Decimal(str(row["open_amount"]))
        if not amount.is_finite() or amount <= 0:
            raise ValueError("Source returned an invalid open invoice balance.")
        if filters.due_from and due < filters.due_from:
            continue
        if filters.due_to and due > filters.due_to:
            continue
        if filters.currency and row["currency"].upper() != filters.currency:
            continue
        if filters.min_amount is not None and amount < filters.min_amount:
            continue
        if filters.max_amount is not None and amount > filters.max_amount:
            continue
        days = (today - due).days
        bands = {
            "all": True,
            "not_due": days <= 0,
            "overdue": days > 0,
            "1_30": 1 <= days <= 30,
            "31_60": 31 <= days <= 60,
            "61_90": 61 <= days <= 90,
            "90_plus": days > 90,
        }
        if bands[filters.aging]:
            result.append(row)
    # Stable, reproducible selection across source page order; oldest due first.
    result.sort(key=lambda r: (r["due_date"], str(r["invoice_number"]), str(r["id"])))
    return result[: filters.limit], len(result)
