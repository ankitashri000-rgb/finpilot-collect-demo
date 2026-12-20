from datetime import date, datetime

from app.models.ledger import (
    ARInvoice,
    BankCredit,
    MatchStatus,
    RemittanceAdvice,
)
from app.services.matching_engine import DeterministicMatchingEngine


def test_section_194c_tds_calculation():
    """Verify Section 194C 2% TDS math."""
    gross = 100000.0
    net = 98000.0  # 2% deducted
    is_match, section, tds_amt = DeterministicMatchingEngine.calculate_tds_variance(gross, net)

    assert is_match is True
    assert "194C" in section
    assert tds_amt == 2000.0


def test_section_194j_tds_calculation():
    """Verify Section 194J 10% technical fees TDS math."""
    gross = 50000.0
    net = 45000.0  # 10% deducted
    is_match, section, tds_amt = DeterministicMatchingEngine.calculate_tds_variance(gross, net)

    assert is_match is True
    assert "194J" in section
    assert tds_amt == 5000.0


def test_combinatorial_split_resolution():
    """Verify multi-invoice subset sum solver."""
    invoices = [
        ARInvoice(
            invoice_number="INV-1042",
            customer_id="CUST-001",
            customer_name="Kaveri Agro",
            amount_inr=120000.0,
            due_date=date(2026, 11, 1),
            days_overdue=23,
            account_manager="Rajesh Verma",
        ),
        ARInvoice(
            invoice_number="INV-1088",
            customer_id="CUST-001",
            customer_name="Kaveri Agro",
            amount_inr=80000.0,
            due_date=date(2026, 11, 5),
            days_overdue=19,
            account_manager="Rajesh Verma",
        ),
        ARInvoice(
            invoice_number="INV-9999",
            customer_id="CUST-001",
            customer_name="Kaveri Agro",
            amount_inr=50000.0,
            due_date=date(2026, 11, 10),
            days_overdue=14,
            account_manager="Rajesh Verma",
        ),
    ]

    target_deposit = 200000.0
    split_matches = DeterministicMatchingEngine.solve_multi_invoice_splits(invoices, target_deposit)

    assert split_matches is not None
    assert len(split_matches) == 2
    inv_nums = {inv.invoice_number for inv in split_matches}
    assert inv_nums == {"INV-1042", "INV-1088"}


def test_reconcile_batch_with_dispute_and_suspense():
    """Verify full batch reconciliation with TDS, split, dispute freeze, and suspense."""
    invoices = [
        ARInvoice(
            invoice_number="INV-1042",
            customer_id="CUST-001",
            customer_name="Kaveri Agro Industries Ltd",
            amount_inr=120000.0,
            due_date=date(2026, 11, 1),
            days_overdue=23,
            account_manager="Rajesh Verma",
        ),
        ARInvoice(
            invoice_number="INV-1088",
            customer_id="CUST-001",
            customer_name="Kaveri Agro Industries Ltd",
            amount_inr=80000.0,
            due_date=date(2026, 11, 5),
            days_overdue=19,
            account_manager="Rajesh Verma",
        ),
        ARInvoice(
            invoice_number="INV-0914",
            customer_id="CUST-002",
            customer_name="Tata Steel BSL Limited",
            amount_inr=100000.0,
            due_date=date(2026, 10, 20),
            days_overdue=34,
            account_manager="Ananya Roy",
        ),
    ]

    bank_credits = [
        # Split deposit: ₹2,00,000 (Kaveri)
        BankCredit(
            transaction_id="TXN-90241",
            bank_name="HDFC",
            credit_date=date(2026, 11, 19),
            amount_inr=200000.0,
            raw_narration="NEFT/CMS/00394201/KAVERI/UTR90241",
            utr_reference="UTR90241",
        ),
        # TDS deposit: ₹98,000 (Tata Steel)
        BankCredit(
            transaction_id="TXN-89412",
            bank_name="ICICI",
            credit_date=date(2026, 11, 19),
            amount_inr=98000.0,
            raw_narration="RTGS/IN0029/TATASTEEL/UTR89412",
            utr_reference="UTR89412",
        ),
        # Dispute deposit/credit
        BankCredit(
            transaction_id="TXN-DISP-01",
            bank_name="HDFC",
            credit_date=date(2026, 11, 18),
            amount_inr=350000.0,
            raw_narration="NEFT/APEXPHARMA/REF9921",
            utr_reference="APEX-REF9921",
        ),
        # Unmatched suspense credit: ₹1,80,000
        BankCredit(
            transaction_id="TXN-UNKNOWN-99",
            bank_name="SBI",
            credit_date=date(2026, 11, 19),
            amount_inr=180000.0,
            raw_narration="CMS/ZENITHCLOUD/UNRECOGNIZED",
            utr_reference=None,
        ),
    ]

    remittances = [
        RemittanceAdvice(
            advice_id="REM-001",
            sender_email="procurement@kaveri-agro.example",
            received_at=datetime(2026, 11, 19, 10, 0),
            customer_name="Kaveri Agro Industries Ltd",
            claimed_amount_inr=200000.0,
            utr_reference="UTR90241",
            invoice_numbers=["INV-1042", "INV-1088"],
        ),
        RemittanceAdvice(
            advice_id="REM-002",
            sender_email="accounts@apex-pharma.example",
            received_at=datetime(2026, 11, 18, 16, 0),
            customer_name="Apex Pharma Solutions",
            claimed_amount_inr=350000.0,
            utr_reference="APEX-REF9921",
            invoice_numbers=["INV-2026-9921"],
            has_dispute=True,
            dispute_reason="Duplicate PO #9921 billed twice",
        ),
    ]

    summary = DeterministicMatchingEngine.reconcile_batch(invoices, bank_credits, remittances)

    assert summary.reconciled_cash_inr == 298000.0  # 200k + 98k
    assert summary.tds_withheld_inr == 2000.0
    assert summary.dispute_frozen_inr == 350000.0
    assert summary.suspense_float_inr == 180000.0

    statuses = [p.status for p in summary.proposals]
    assert MatchStatus.EXACT_MULTI_SPLIT in statuses
    assert MatchStatus.STATUTORY_TDS in statuses
    assert MatchStatus.DISPUTE_HOLD in statuses
    assert MatchStatus.SUSPENSE in statuses
