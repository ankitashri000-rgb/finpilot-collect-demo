"""Evidence-constrained matching. Decimal money; no invoice allocated twice."""

import itertools
import re
import uuid
from decimal import Decimal

from app.models.ledger import InvoiceStatus, MatchProposal, MatchStatus, ReconciliationSummary


def money(value):
    return Decimal(str(value)).quantize(Decimal(".01"))


def normalise(value):
    return re.sub(r"[^a-z0-9]", "", value.lower())


class DeterministicMatchingEngine:
    @staticmethod
    def calculate_tds_variance(invoice_amount, deposit_amount, tolerance=0.01):
        # Pattern detection only: an amount alone cannot establish a tax section.
        gross, net = money(invoice_amount), money(deposit_amount)
        for rate in (Decimal(".02"), Decimal(".10")):
            tax = money(gross * rate)
            if abs(gross - tax - net) <= Decimal(str(tolerance)):
                return True, f"TDS candidate ({rate * 100:g}%; verify tax section)", tax
        return False, None, Decimal("0")

    @staticmethod
    def solve_multi_invoice_splits(invoices, target_amount, max_combination=4):
        for k in range(2, min(len(invoices), max_combination) + 1):
            for combo in itertools.combinations(invoices, k):
                if sum((money(i.amount_inr) for i in combo), Decimal("0")) == money(target_amount):
                    return list(combo)
        return None

    @classmethod
    def reconcile_batch(cls, invoices, bank_credits, remittances):
        used = set()
        seen_banks = set()
        proposals = []
        trace = []
        totals = [Decimal("0") for _ in range(4)]
        for bank in bank_credits:
            if bank.transaction_id in seen_banks:
                raise ValueError(f"Duplicate bank reference: {bank.transaction_id}")
            seen_banks.add(bank.transaction_id)
            amount = money(bank.amount_inr)
            rems = [
                r
                for r in remittances
                if r.utr_reference
                and (
                    (bank.utr_reference and r.utr_reference.upper() == bank.utr_reference.upper())
                    or r.utr_reference.upper() in bank.raw_narration.upper()
                )
            ]
            candidates = []
            for inv in invoices:
                if (
                    inv.invoice_number in used
                    or inv.currency != bank.currency
                    or inv.status == InvoiceStatus.SETTLED
                ):
                    continue
                name = normalise(inv.customer_name)
                identity = (
                    (bank.customer_id == inv.customer_id)
                    if bank.customer_id
                    else (len(name) >= 4 and name in normalise(bank.raw_narration))
                )
                rem_identity = any(
                    normalise(r.customer_name) == name and inv.invoice_number in r.invoice_numbers
                    for r in rems
                )
                if identity or rem_identity:
                    candidates.append(inv)
            customers = {i.customer_id for i in candidates}
            selected = []
            status = MatchStatus.SUSPENSE
            tax = Decimal("0")
            section = None
            reason = "No unique customer and invoice evidence. Manual remittance review required."
            if len(customers) == 1:
                disputed = [
                    i
                    for i in candidates
                    if i.status == InvoiceStatus.DISPUTED
                    or any(
                        r.has_dispute
                        and (
                            i.invoice_number in r.invoice_numbers
                            or normalise(r.customer_name) == normalise(i.customer_name)
                        )
                        for r in remittances
                    )
                ]
                if disputed:
                    selected = disputed
                    status = MatchStatus.DISPUTE_HOLD
                    reason = "Active customer dispute. Collection hold required; no payment posting allowed."
                else:
                    exact = [i for i in candidates if money(i.amount_inr) == amount]
                    if len(exact) == 1:
                        selected = exact
                        status = MatchStatus.EXACT_SINGLE
                        reason = "Unique customer, currency and exact open amount match."
                    elif len(exact) > 1:
                        refs = [
                            i
                            for i in exact
                            if i.invoice_number.casefold() in bank.raw_narration.casefold()
                            or any(i.invoice_number in r.invoice_numbers for r in rems)
                        ]
                        if len(refs) == 1:
                            selected = refs
                            status = MatchStatus.EXACT_SINGLE
                            reason = "Invoice reference resolves equal-amount ambiguity."
                        else:
                            reason = "Multiple invoices share this amount. Select the correct invoice using remittance evidence."
                    else:
                        # Bounded search: never silently select the first of several valid allocations.
                        combos = []
                        if len(candidates) <= 24:
                            for k in range(2, min(4, len(candidates)) + 1):
                                for group in itertools.combinations(candidates, k):
                                    if (
                                        sum((money(i.amount_inr) for i in group), Decimal("0"))
                                        == amount
                                    ):
                                        combos.append(list(group))
                                        if len(combos) > 1:
                                            break
                                if len(combos) > 1:
                                    break
                        if len(combos) == 1:
                            selected = combos[0]
                            status = MatchStatus.EXACT_MULTI_SPLIT
                            reason = "Unique split within one customer and currency."
                        elif len(combos) > 1:
                            reason = (
                                "Multiple split allocations are possible. Manual review required."
                            )
                        else:
                            tax_matches = []
                            for inv in candidates:
                                if inv.currency == "INR" and inv.tds_rate and inv.tds_section:
                                    t = money(inv.amount_inr * inv.tds_rate)
                                    if money(inv.amount_inr) - t == amount:
                                        tax_matches.append((inv, t))
                            if len(tax_matches) == 1:
                                selected = [tax_matches[0][0]]
                                tax = tax_matches[0][1]
                                section = selected[0].tds_section
                                status = MatchStatus.STATUTORY_TDS
                                reason = "Matches the invoice tax policy. TDS requires separate receivable/journal evidence before final settlement."
                            elif any(
                                cls.calculate_tds_variance(i.amount_inr, amount)[0]
                                for i in candidates
                            ):
                                reason = "Possible withholding difference. Supply verified invoice tax rate and section before allocation."
            cash = (
                amount
                if selected and status not in {MatchStatus.DISPUTE_HOLD, MatchStatus.SUSPENSE}
                else Decimal("0")
            )
            if cash:
                used.update(i.invoice_number for i in selected)
                totals[0] += cash
                totals[1] += tax
            elif status == MatchStatus.DISPUTE_HOLD:
                totals[2] += amount
            else:
                totals[3] += amount
            proposal = MatchProposal(
                proposal_id="PROP-" + uuid.uuid4().hex[:12],
                bank_transaction_id=bank.transaction_id,
                customer_name=selected[0].customer_name if selected else "Unallocated",
                applied_invoices=[i.invoice_number for i in selected],
                gross_matched_inr=sum((money(i.amount_inr) for i in selected), Decimal("0"))
                if selected
                else amount,
                net_cash_applied_inr=cash,
                tds_withheld_inr=tax,
                tds_section=section,
                status=status,
                confidence_score=0.98 if cash else 0,
                reasoning=reason,
                account_manager=selected[0].account_manager if selected else "Finance Team",
                currency=bank.currency,
            )
            proposals.append(proposal)
            trace.append(f"{bank.transaction_id}: {reason}")
        return ReconciliationSummary(
            reconciled_cash_inr=totals[0],
            tds_withheld_inr=totals[1],
            dispute_frozen_inr=totals[2],
            suspense_float_inr=totals[3],
            proposals=proposals,
            ai_trace=trace,
        )
