import itertools
import uuid
from decimal import Decimal

from app.models.ledger import (
    ARInvoice,
    BankCredit,
    MatchProposal,
    MatchStatus,
    ReconciliationSummary,
    RemittanceAdvice,
)


class DeterministicMatchingEngine:
    """
    Deterministic rule engine that implements Indian Statutory Tax Policies
    (Section 194C / 194J TDS) and combinatorial multi-invoice split resolution.
    """

    TDS_POLICIES = [
        {"section": "Section 194C (2% Contractor TDS)", "rate": 0.02},
        {"section": "Section 194J (10% Technical TDS)", "rate": 0.10},
        {"section": "Section 194J (2% IT/Call Center TDS)", "rate": 0.02},
    ]

    @staticmethod
    def calculate_tds_variance(
        invoice_amount: float, deposit_amount: float, tolerance: float = 1.0
    ) -> tuple[bool, str | None, float]:
        """
        Evaluates whether a short-paid deposit matches an exact statutory TDS deduction.
        Returns: (is_match, tds_section_name, tds_amount)
        """
        for policy in DeterministicMatchingEngine.TDS_POLICIES:
            expected_tds = round(Decimal(str(invoice_amount)) * Decimal(str(policy["rate"])), 2)
            expected_net = round(Decimal(str(invoice_amount)) - expected_tds, 2)

            if abs(Decimal(str(deposit_amount)) - expected_net) <= tolerance:
                return True, policy["section"], expected_tds

        return False, None, 0.0

    @staticmethod
    def solve_multi_invoice_splits(
        invoices: list[ARInvoice], target_amount: float, max_combination: int = 4
    ) -> list[ARInvoice] | None:
        """
        Finds a subset of open invoices for a customer whose combined amounts
        equal the target deposit amount exactly.
        """
        for k in range(2, min(len(invoices) + 1, max_combination + 1)):
            for combination in itertools.combinations(invoices, k):
                if round(sum(inv.amount_inr for inv in combination), 2) == round(target_amount, 2):
                    return list(combination)
        return None

    @classmethod
    def reconcile_batch(
        cls,
        invoices: list[ARInvoice],
        bank_credits: list[BankCredit],
        remittances: list[RemittanceAdvice],
    ) -> ReconciliationSummary:
        """
        Executes deterministic matching across the 3 ingested feeds.
        """
        proposals: list[MatchProposal] = []
        ai_trace: list[str] = []

        total_reconciled = Decimal("0")
        total_tds = Decimal("0")
        total_disputes = Decimal("0")
        total_suspense = Decimal("0")

        # Build lookup maps
        invoices_by_customer: dict[str, list[ARInvoice]] = {}
        for inv in invoices:
            invoices_by_customer.setdefault(inv.customer_name.strip().lower(), []).append(inv)

        remittances_by_utr: dict[str, RemittanceAdvice] = {
            r.utr_reference.strip().upper(): r for r in remittances if r.utr_reference
        }

        # 1. Process Bank Credits
        for credit in bank_credits:
            matched = False

            # Check for remittance advice match via UTR or narration
            matched_remittance = None
            for utr, rem in remittances_by_utr.items():
                if utr in credit.raw_narration.upper() or (
                    credit.utr_reference and utr == credit.utr_reference.upper()
                ):
                    matched_remittance = rem
                    break

            # If an active dispute exists on this customer's remittance
            if matched_remittance and matched_remittance.has_dispute:
                proposals.append(
                    MatchProposal(
                        proposal_id=f"PROP-{uuid.uuid4().hex[:6].upper()}",
                        bank_transaction_id=credit.transaction_id,
                        customer_name=matched_remittance.customer_name,
                        applied_invoices=matched_remittance.invoice_numbers,
                        gross_matched_inr=credit.amount_inr,
                        net_cash_applied_inr=0.0,
                        tds_withheld_inr=0.0,
                        status=MatchStatus.DISPUTE_HOLD,
                        confidence_score=1.0,
                        reasoning=f"Dunning Freeze Active: Customer flagged dispute - '{matched_remittance.dispute_reason}'. Collections chase halted.",
                        account_manager="Vikram Mehta",
                    )
                )
                total_disputes += credit.amount_inr
                ai_trace.append(
                    f"Dispute Halted: {matched_remittance.customer_name} (₹{credit.amount_inr:,.2f})"
                )
                continue

            # Attempt customer matching
            for _cust_name_key, cust_invoices in invoices_by_customer.items():
                # Check 1: Multi-invoice combinatorial split
                split_match = cls.solve_multi_invoice_splits(cust_invoices, credit.amount_inr)
                if split_match:
                    inv_numbers = [inv.invoice_number for inv in split_match]
                    am = split_match[0].account_manager
                    proposals.append(
                        MatchProposal(
                            proposal_id=f"PROP-{uuid.uuid4().hex[:6].upper()}",
                            bank_transaction_id=credit.transaction_id,
                            customer_name=split_match[0].customer_name,
                            applied_invoices=inv_numbers,
                            gross_matched_inr=credit.amount_inr,
                            net_cash_applied_inr=credit.amount_inr,
                            tds_withheld_inr=0.0,
                            status=MatchStatus.EXACT_MULTI_SPLIT,
                            confidence_score=0.985,
                            reasoning=f"Exact combinatorial split matched across {len(inv_numbers)} invoices: {', '.join(inv_numbers)}.",
                            account_manager=am,
                        )
                    )
                    total_reconciled += credit.amount_inr
                    matched = True
                    ai_trace.append(
                        f"Matched Split: {split_match[0].customer_name} -> {', '.join(inv_numbers)}"
                    )
                    break

                # Check 2: Single invoice with Statutory TDS
                for inv in cust_invoices:
                    is_tds, section, tds_amt = cls.calculate_tds_variance(
                        inv.amount_inr, credit.amount_inr
                    )
                    if is_tds:
                        proposals.append(
                            MatchProposal(
                                proposal_id=f"PROP-{uuid.uuid4().hex[:6].upper()}",
                                bank_transaction_id=credit.transaction_id,
                                customer_name=inv.customer_name,
                                applied_invoices=[inv.invoice_number],
                                gross_matched_inr=inv.amount_inr,
                                net_cash_applied_inr=credit.amount_inr,
                                tds_withheld_inr=tds_amt,
                                tds_section=section,
                                status=MatchStatus.STATUTORY_TDS,
                                confidence_score=0.95,
                                reasoning=f"Statutory compliance match: {section} detected. Gross: ₹{inv.amount_inr:,.2f}, Net: ₹{credit.amount_inr:,.2f}, TDS: ₹{tds_amt:,.2f}.",
                                account_manager=inv.account_manager,
                            )
                        )
                        total_reconciled += credit.amount_inr
                        total_tds += tds_amt
                        matched = True
                        ai_trace.append(
                            f"Matched TDS: {inv.customer_name} ({section} - ₹{tds_amt:,.2f})"
                        )
                        break

                if matched:
                    break

            # If unmatched, isolate into Suspense Float
            if not matched:
                proposals.append(
                    MatchProposal(
                        proposal_id=f"PROP-{uuid.uuid4().hex[:6].upper()}",
                        bank_transaction_id=credit.transaction_id,
                        customer_name="Unknown Remitter (Suspense)",
                        applied_invoices=[],
                        gross_matched_inr=credit.amount_inr,
                        net_cash_applied_inr=0.0,
                        tds_withheld_inr=0.0,
                        status=MatchStatus.SUSPENSE,
                        confidence_score=0.30,
                        reasoning=f"Isolated into Suspense Float: No open NetSuite invoice or verified customer remittance matched credit narrative '{credit.raw_narration}'.",
                        account_manager="Credit Control Pool",
                    )
                )
                total_suspense += credit.amount_inr
                ai_trace.append(
                    f"Suspense Float Isolated: {credit.transaction_id} (₹{credit.amount_inr:,.2f})"
                )

        return ReconciliationSummary(
            reconciled_cash_inr=round(total_reconciled, 2),
            tds_withheld_inr=round(total_tds, 2),
            dispute_frozen_inr=round(total_disputes, 2),
            suspense_float_inr=round(total_suspense, 2),
            proposals=proposals,
            ai_trace=ai_trace,
        )
