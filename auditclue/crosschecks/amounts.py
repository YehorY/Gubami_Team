"""Amount cross-checks: what a document says was paid or claimed against the bank, the ledger and receipts."""

from collections import defaultdict
from decimal import Decimal

from auditclue.crosschecks.base import (
    AMOUNT_TEXT,
    MISSING,
    REVERSED,
    TYPO,
    Mismatch,
    crosscheck,
    money,
    to_amount,
    to_date,
)
from auditclue.crosschecks.context import Context
from auditclue.people import normalise


def _gap_severity(stated: Decimal, reference: Decimal) -> float:
    base = max(abs(stated), abs(reference)) or Decimal(1)
    return 0.5 + 0.4 * float(min(Decimal(1), abs(stated - reference) / base))


def _amounts_text(amounts: list[Decimal]) -> str:
    return " / ".join(money(a) for a in sorted(set(amounts), reverse=True))


@crosscheck("amount_vs_bank_or_ledger", needs=(("payee_account",), ("amount",), ("bank_counterparty", "ledger")),
            summary="The amount on a payment document differs from the bank statement or the ledger.")
def amount_vs_bank_or_ledger(ctx: Context) -> list[Mismatch]:
    """The amount on a payment document matches neither the bank statement row nor the ledger's cash side."""
    bank_by_entry = defaultdict(list)
    for p in ctx.payments():
        if p.source == "bank" and p.entry and p.amounts:
            bank_by_entry[p.entry].append(p)
    found = []
    seen_docs = set()
    for p in ctx.payments():
        if p.source != "document" or not p.amounts or not p.entry or p.document_id in seen_docs:
            continue
        seen_docs.add(p.document_id)
        stated = set(p.amounts)
        doc_facts = [f for f in p.facts if f.kind == "amount"]
        rows = bank_by_entry.get(p.entry, [])
        bank_amounts = [a for r in rows for a in r.amounts]
        later = ctx.ledger.later_references(p.entry) if ctx.ledger is not None else []
        if rows:
            if stated & set(bank_amounts):
                continue
            reference = bank_amounts[0]
            text = (f"{ctx.doc_kind(p.document_id).replace('_', ' ').capitalize()} for {p.entry} states "
                    f"{_amounts_text(p.amounts)}, but the bank statement shows {_amounts_text(bank_amounts)} "
                    f"paid for that entry")
            facts = doc_facts + [f for r in rows for f in r.facts]
        else:
            entry = ctx.ledger.entry(p.entry) if ctx.ledger is not None else None
            if entry is None or entry.get("amount") is None:
                continue
            credits = {c for _, _, c in entry["lines"] if c}
            reference = entry["amount"]
            if stated & (credits | {reference}):
                continue
            text = (f"{ctx.doc_kind(p.document_id).replace('_', ' ').capitalize()} for {p.entry} states "
                    f"{_amounts_text(p.amounts)}, but the ledger entry totals {money(reference)}")
            partial = [acct for acct, debit, credit in entry["lines"] if debit in stated or credit in stated]
            if partial:
                text += f" (the stated amount equals only the ledger line {', '.join(partial)})"
            facts = doc_facts
        severity = max(_gap_severity(a, reference) for a in stated)
        if later:
            text += f"; later ledger entr{'ies' if len(later) > 1 else 'y'} {', '.join(later)} refer to it"
            severity *= 0.5
        found.append(ctx.mismatch("amount_vs_bank_or_ledger", facts, text + ".", severity, [REVERSED, TYPO, MISSING],
                                  counterparties=[p.entry, p.account]))
    return found


# --- claim line above its receipt -------------------------------------------------------------


def _line_amount(details: dict[str, str]) -> Decimal | None:
    values = [a for v in details.values() if v and AMOUNT_TEXT.match(v.strip()) and (a := to_amount(v)) is not None]
    return max(values) if values else None


def _receipt_for(ctx: Context, claim_doc: str, details: dict[str, str]) -> str | None:
    """The receipt (a document of the same entries whose issuer is the line's merchant, same date if several)."""
    values = {normalise(v) for v in details.values() if v}
    days = {d for v in details.values() if (d := to_date(v))}
    entries = set(ctx.doc_entries(claim_doc))
    candidates = []
    for f in ctx.by_kind.get("issuer", []):
        doc = f.document_id
        if doc == claim_doc or not f.subject_name or normalise(f.subject_name) not in values:
            continue
        if not entries & set(ctx.doc_entries(doc)) or not ctx.doc_has(doc, "amount"):
            continue
        candidates.append(doc)
    if len(candidates) > 1 and days:
        dated = [d for d in candidates if ctx.doc_latest_date(d) in days]
        candidates = dated or candidates
    return candidates[0] if len(set(candidates)) == 1 else None


def _repayments(ctx: Context, claim_doc: str, reference: str | None) -> list:
    """Other documents that name the claim and carry an amount (adjustments, repayments)."""
    if not reference:
        return []
    found = []
    for doc, facts in ctx.by_doc.items():
        if doc == claim_doc or not any(f.kind == "field" and f.value == reference for f in facts):
            continue
        found += [f for f in facts if f.kind == "amount"]
    return found


@crosscheck("claim_above_receipt", needs=(("claimed_by",), ("line",), ("issuer",), ("amount",)),
            summary="A claim line states more than the receipt for it.")
def claim_above_receipt(ctx: Context) -> list[Mismatch]:
    """A claim line states more than the total of the receipt for it."""
    found = []
    for claimant in ctx.by_kind.get("claimed_by", []):
        doc = claimant.document_id
        reference = claimant.counterparty
        for line in (f for f in ctx.by_doc[doc] if f.kind == "line" and f.details):
            claimed = _line_amount(line.details)
            receipt = _receipt_for(ctx, doc, line.details)
            if claimed is None or receipt is None:
                continue  # a line without its receipt is missing paperwork, not a contradiction
            receipt_amounts = [(a, f) for f in ctx.by_doc[receipt] if f.kind == "amount"
                               and (a := to_amount(f.value)) is not None]
            total, total_fact = max(receipt_amounts, key=lambda pair: pair[0])
            if claimed <= total:
                continue
            excess = claimed - total
            merchant = next((f.subject_name for f in ctx.by_doc[receipt] if f.kind == "issuer"), "the merchant")
            text = (f"Claim {reference} line {line.value or '?'} ({merchant}) claims {money(claimed)}, but the "
                    f"receipt totals {money(total)}: {money(excess)} more than was spent")
            severity = 0.55 + 0.35 * float(min(Decimal(1), excess / (total or Decimal(1))))
            facts = [line, total_fact]
            repaid = [f for f in _repayments(ctx, doc, reference) if (a := to_amount(f.value)) is not None and a >= excess]
            if repaid:
                text += f"; a later document naming {reference} records {money(to_amount(repaid[0].value))}"
                severity *= 0.5
                facts += repaid
            found.append(ctx.mismatch("claim_above_receipt", facts, text + ".", severity, [REVERSED, TYPO, MISSING],
                                      counterparties=[reference or "", merchant]))
    return found
