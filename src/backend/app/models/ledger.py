from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field


class InvoiceStatus(StrEnum):
    OPEN = "Open"
    OVERDUE = "Overdue"
    DISPUTED = "Disputed"
    SETTLED = "Settled"
    PARTIAL = "Partially Settled"


class MatchStatus(StrEnum):
    EXACT_SINGLE = "Exact Single"
    EXACT_MULTI_SPLIT = "Exact Multi-Split"
    STATUTORY_TDS = "Fully Settled (TDS)"
    DISPUTE_HOLD = "Billing Dispute"
    SUSPENSE = "Unallocated Suspense"


def aging_today():
    """Calendar date shared by workspace aging and model output, independent of host timezone."""
    return datetime.now(UTC).date()


def invoice_days_overdue(due_date, status="Open", as_of=None):
    if status == "Settled":
        return 0
    due = date.fromisoformat(due_date) if isinstance(due_date, str) else due_date
    return max(0, ((as_of or aging_today()) - due).days)


class ARInvoice(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    invoice_number: str = Field(min_length=1, max_length=120)
    customer_id: str = Field(min_length=1, max_length=120)
    customer_name: str = Field(min_length=1, max_length=200)
    amount_inr: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    due_date: date
    account_manager: str = "Finance Team"
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    status: InvoiceStatus = InvoiceStatus.OPEN
    po_number: str | None = None
    netsuite_id: str | None = None
    tds_rate: Decimal | None = Field(default=None, ge=0, le=1)
    tds_section: str | None = None

    @computed_field
    @property
    def days_overdue(self) -> int:
        return invoice_days_overdue(self.due_date, self.status)


class BankCredit(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    transaction_id: str = Field(min_length=1, max_length=120)
    bank_name: str = "Bank"
    credit_date: date
    amount_inr: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    raw_narration: str = Field(min_length=1, max_length=2000)
    utr_reference: str | None = None
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    customer_id: str | None = None


class RemittanceAdvice(BaseModel):
    advice_id: str
    sender_email: str
    received_at: datetime
    customer_name: str
    claimed_amount_inr: Decimal = Field(ge=0)
    utr_reference: str = ""
    invoice_numbers: list[str] = Field(default_factory=list)
    has_dispute: bool = False
    dispute_reason: str | None = None


class MatchProposal(BaseModel):
    proposal_id: str
    bank_transaction_id: str
    customer_name: str
    applied_invoices: list[str]
    gross_matched_inr: Decimal
    net_cash_applied_inr: Decimal
    tds_withheld_inr: Decimal = Decimal("0")
    tds_section: str | None = None
    status: MatchStatus = MatchStatus.EXACT_SINGLE
    confidence_score: float = Field(default=1, ge=0, le=1)
    reasoning: str = ""
    account_manager: str = ""
    approved: bool = False
    currency: str = "INR"


class ReconciliationSummary(BaseModel):
    reconciled_cash_inr: Decimal
    tds_withheld_inr: Decimal
    dispute_frozen_inr: Decimal
    suspense_float_inr: Decimal
    proposals: list[MatchProposal] = Field(default_factory=list)
    ai_trace: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
