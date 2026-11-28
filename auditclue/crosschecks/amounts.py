"""Amount cross-checks: what a document says was paid or claimed against the bank, the ledger and receipts.

Amounts are compared label to label: a payment document's labelled total (net pay / total / amount) with
the bank rows for the same entry (one row, or the sum of several), and a claim line's claimed amount with
the receipt's labelled total. When a label is missing the pair is skipped and reported in the run notes.
"""

from collections import defaultdict
from decimal import Decimal

from auditclue.crosschecks.base import (
    MISSING,
    NOT_TOTAL_WORDS,
    REVERSED,
    SPLIT,
    TYPO,
    Mismatch,
    Severity,
    crosscheck,
    fact_date,
    has_word,
    money,
    quoted,
    row_key,
    to_amount,
)
from auditclue.crosschecks.context import Context
from auditclue.people import normalise


def _gap(stated: Decimal, reference: Decimal) -> float:
    """Contradiction strength for two amounts: 0.5 for any difference, up to 1.0 for a large one."""
    base = max(abs(stated), abs(reference)) or Decimal(1)
    return 0.5 + 0.5 * float(min(Decimal(1), abs(stated - reference) / base))


def _benefit(ctx: Context, actors: list, payment) -> bool:
    """An actor on the payment document is its payee, or holds the account it went to."""
    return any(v["benefit"] for v in _personal_benefit(ctx, actors, payment).values())


def _personal_benefit(ctx: Context, actors: list, payment) -> dict:
    holders = {h.pid for h in ctx.holders() if h.account == payment.account and h.pid}
    return {pid: {"benefit": pid in ({payment.payee_pid} | holders)} for a in actors if (pid := ctx.resolve(a))}


def _kind_text(ctx: Context, doc: str) -> str:
    return ctx.doc_kind(doc).replace("_", " ").capitalize()


def _document_payments(ctx: Context):
    seen = set()
    for p in ctx.payments():
        if p.source == "document" and p.entry and p.document_id not in seen:
            seen.add(p.document_id)
            yield p


def _bank_by_entry(ctx: Context):
    """Bank rows per entry; the same row shown in two statement extracts counts once."""
    rows = defaultdict(list)
    seen = set()
    for p in ctx.payments():
        key = (p.entry, p.day, p.amount, p.account)
        if p.source == "bank" and p.entry and key not in seen:
            seen.add(key)
            rows[p.entry].append(p)
    return rows


@crosscheck("amount_vs_bank_or_ledger", needs=(("payee_account",), ("amount",), ("bank_counterparty", "ledger")),
            summary="The labelled total on a payment document differs from the bank statement or the ledger.")
def amount_vs_bank_or_ledger(ctx: Context) -> list[Mismatch]:
    """A payment document's labelled total matches neither the bank rows for its entry nor the ledger."""
    bank_by_entry = _bank_by_entry(ctx)
    found = []
    for p in _document_payments(ctx):
        if p.amount is None:
            ctx.note("amount_vs_bank_or_ledger", f"{ctx.doc_kind(p.document_id)} {p.document_id}: no single labelled "
                                                 f"total, amount not compared")
            continue
        rows = [r for r in bank_by_entry.get(p.entry, []) if r.amount is not None]
        ledger_row = ctx.ledger.entry(p.entry) if ctx.ledger is not None else None
        later = ctx.ledger.later_references(p.entry) if ctx.ledger is not None else []
        actors = ctx.actors(p.document_id)
        twice = False
        if rows:
            bank = [r.amount for r in rows]
            same = [r for r in rows if r.amount == p.amount]
            if len(same) >= 2:
                twice = True
                days = ", ".join(r.day.isoformat() for r in same if r.day)
                text = (f"{_kind_text(ctx, p.document_id)} for {p.entry} states {p.amount_fact.label} {money(p.amount)}, "
                        f"and the bank statement shows that amount paid {len(same)} times ({days}): paid twice")
                reference = sum(bank)
            elif p.amount in bank or p.amount == sum(bank):
                continue
            else:
                reference = bank[0] if len(bank) == 1 else sum(bank)
                shown = money(reference) if len(bank) == 1 else f"{' + '.join(money(b) for b in bank)} = {money(reference)}"
                text = (f"{_kind_text(ctx, p.document_id)} for {p.entry} states {p.amount_fact.label} "
                        f"{money(p.amount)}, but the bank statement shows {shown} paid for that entry")
            facts = [p.amount_fact] + [f for r in rows for f in (r.amount_fact, r.account_fact)]
        else:
            if ledger_row is None or ledger_row.get("amount") is None:
                continue
            credits = {c for _, _, c in ledger_row["lines"] if c}
            reference = ledger_row["amount"]
            if p.amount in credits | {reference}:
                continue
            text = (f"{_kind_text(ctx, p.document_id)} for {p.entry} states {p.amount_fact.label} {money(p.amount)}, "
                    f"but the ledger entry totals {money(reference)}")
            facts = [p.amount_fact]
        severity = Severity(contradiction=1.0 if twice else _gap(p.amount, reference),
                            benefit=_benefit(ctx, actors, p))
        if ledger_row is not None and not twice and ledger_row.get("amount") not in (None, p.amount):
            lines = [acct for acct, debit, credit in ledger_row["lines"] if p.amount in (debit, credit)]
            if lines:
                text += (f"; the stated amount equals exactly the ledger line {', '.join(lines)} of the "
                         f"{money(ledger_row['amount'])} entry, so the document may show one part of the payment")
                severity.adjust -= 0.1
        if later:
            text += f"; later ledger entr{'ies' if len(later) > 1 else 'y'} {', '.join(later)} refer to it"
            severity.adjust -= 0.15
        innocent = [TYPO, REVERSED, MISSING] if twice else [SPLIT, REVERSED, MISSING]
        found.append(ctx.mismatch("amount_vs_bank_or_ledger", facts + actors, text + ".", severity, innocent,
                                  counterparties=[p.entry, p.account],
                                  person_components=_personal_benefit(ctx, actors, p)))
    return found


@crosscheck("payment_account_vs_bank", needs=(("payee_account",), ("bank_counterparty",)),
            summary="The account on a payment document differs from the account on the bank row for that entry.")
def payment_account_vs_bank(ctx: Context) -> list[Mismatch]:
    """The beneficiary account on a payment document is not the account the bank row for its entry shows."""
    bank_by_entry = _bank_by_entry(ctx)
    found = []
    for p in _document_payments(ctx):
        rows = bank_by_entry.get(p.entry, [])
        accounts = sorted({r.account for r in rows})
        if not rows or p.account in accounts:
            continue
        actors = ctx.actors(p.document_id)
        text = (f"{_kind_text(ctx, p.document_id)} for {p.entry} names beneficiary account {p.account}, but the bank "
                f"statement row for that entry shows account {', '.join(accounts)}")
        holders = {h.pid for h in ctx.holders() if h.account in accounts}
        personal = {pid: {"benefit": pid in holders} for a in actors if (pid := ctx.resolve(a))}
        severity = Severity(contradiction=0.8)
        found.append(ctx.mismatch("payment_account_vs_bank", [p.account_fact] + [r.account_fact for r in rows] + actors,
                                  text + ".", severity, [TYPO, REVERSED, MISSING], person_components=personal,
                                  counterparties=[p.entry, p.account, *accounts]))
    return found


# --- claim line above its receipt -------------------------------------------------------------


def _line_amounts(ctx: Context, doc: str) -> list:
    """(claimed amount, fact) per claim line: the row's only amount, or its amount labelled as claimed."""
    rows = defaultdict(list)
    for f in ctx.doc_facts(doc):
        if f.kind == "amount" and f.details:
            if to_amount(f.value) is None:
                ctx.note("claim_above_receipt", f"{doc} {row_key(f)}: amount '{f.value}' is not a plain decimal, "
                                                f"line not compared")
                continue
            rows[row_key(f)].append(f)
    found = []
    for facts in rows.values():
        chosen = facts if len(facts) == 1 else [f for f in facts if has_word(f.label, ("claim",))]
        if len(chosen) != 1:
            ctx.note("claim_above_receipt", f"{doc} {row_key(facts[0])}: no single claimed amount, line not compared")
            continue
        found.append(chosen[0])
    return found


def _receipt_candidates(ctx: Context, claim_doc: str, line) -> list[str]:
    """Receipts for a line: documents of the same entries whose issuer is the line's merchant (same date if several)."""
    merchant = line.counterparty
    values = {normalise(v) for v in [merchant, *line.details.values()] if v}
    entries = set(ctx.doc_entries(claim_doc))
    candidates = [f.document_id for f in ctx.by_kind.get("issuer", [])
                  if f.document_id != claim_doc and f.subject_name and normalise(f.subject_name) in values
                  and entries & set(ctx.doc_entries(f.document_id)) and ctx.doc_has(f.document_id, "amount")]
    day = fact_date(line)
    if len(set(candidates)) > 1 and day:
        candidates = [d for d in candidates if any(fact_date(f) == day for f in ctx.doc_facts(d) if f.kind == "date")]
    return list(dict.fromkeys(candidates))


def _pair_receipts(ctx: Context, claim_doc: str, lines: list) -> list[tuple[object, str]]:
    """Pair claim lines with receipts one-to-one: exact matches first; a leftover pairs only when it is the single
    line left for the single receipt left; any other leftover is reported as unpaired."""
    groups: dict[tuple, list] = defaultdict(list)
    for line in lines:
        groups[tuple(_receipt_candidates(ctx, claim_doc, line))].append(line)
    pairs = []
    for receipts, group in groups.items():
        receipts = list(receipts)
        if not receipts:
            continue  # a line without its receipt is missing paperwork, not a contradiction
        for line in list(group):
            exact = next((r for r in receipts if _receipt_total(ctx, r)[0] == to_amount(line.value)), None)
            if exact is not None:
                pairs.append((line, exact))
                receipts.remove(exact)
                group.remove(line)
        if len(group) == 1 and len(receipts) == 1:
            pairs.append((group[0], receipts[0]))
        else:
            for line in group:
                ctx.note("claim_above_receipt", f"{claim_doc} {row_key(line)}: no receipt can be paired with this line "
                                                f"one-to-one (receipt not held, not read, or ambiguous)")
    return pairs


def _receipt_total(ctx: Context, receipt: str):
    totals = [(a, f) for f in ctx.doc_facts(receipt) if f.kind == "amount" and not f.details
              and has_word(f.label, ("total",)) and not has_word(f.label, NOT_TOTAL_WORDS)
              and (a := to_amount(f.value)) is not None]
    return totals[0] if len({a for a, _ in totals}) == 1 else (None, None)


def _repayments(ctx: Context, claim_doc: str, reference: str | None) -> list:
    """Other documents that name the claim and carry an amount (adjustments, repayments)."""
    if not reference:
        return []
    found = []
    for doc in ctx.by_doc:
        facts = ctx.doc_facts(doc)
        if doc != claim_doc and any(f.kind == "field" and f.value == reference for f in facts):
            found += [f for f in facts if f.kind == "amount"]
    return found


@crosscheck("claim_above_receipt", needs=(("claimed_by",), ("amount",), ("issuer",)),
            summary="A claim line states more than the labelled total of the receipt for it.")
def claim_above_receipt(ctx: Context) -> list[Mismatch]:
    """A claim line states more than the labelled total of the receipt for it."""
    found = []
    seen_docs = set()
    for claimant in ctx.by_kind.get("claimed_by", []):
        doc = claimant.document_id
        if doc in seen_docs:
            continue  # a claimant named twice on one form
        seen_docs.add(doc)
        reference = claimant.counterparty
        actors = ctx.actors(doc)
        for line, receipt in _pair_receipts(ctx, doc, _line_amounts(ctx, doc)):
            claimed = to_amount(line.value)
            total, total_fact = _receipt_total(ctx, receipt)
            if total is None:
                ctx.note("claim_above_receipt", f"receipt {receipt}: no single labelled total, line not compared")
                continue
            if claimed <= total:
                continue
            excess = claimed - total
            merchant = next((f.subject_name for f in ctx.doc_facts(receipt) if f.kind == "issuer"), "the merchant")
            number = line.details.get("Line") or next(iter(line.details.values()), "?")
            text = (f"Claim {reference} line {number} ({merchant}) claims {money(claimed)}, but this receipt shows a "
                    f"total of {money(total)}: {money(excess)} more than this receipt shows")
            claimant_pid = ctx.resolve(claimant)
            # materiality: below max(1.00, 2% of the claimed line) the difference is rounding, not an overclaim
            material = excess >= max(Decimal("1.00"), claimed * Decimal("0.02"))
            pairs = ctx.told_about_claim(claimant_pid, doc, reference, claimed, total) if (claimant_pid and material) \
                else []
            told = sorted({f.fact_id: f for pair in pairs for f in pair}.values(),
                          key=lambda f: (f.date or "", f.locator, f.document_id, f.fact_id))
            contradiction = (0.5 + 0.5 * float(min(Decimal(1), excess / (total or Decimal(1))))) if material else 0.1
            severity = Severity(contradiction=contradiction)
            facts = [line, total_fact, *actors, *told]
            if not material:
                text += (f"; the difference is below max(1.00, 2% of the claimed line), so it is treated as rounding, "
                         f"not an overclaim")
            if told:
                said = "; ".join(f"on {f.date} {f.subject_name} wrote: {quoted(f)}" for f in told)
                text += f"; the correspondence shows the claimant was told of the difference and maintained the claim: {said}"
            repaid = [f for f in _repayments(ctx, doc, reference) if (a := to_amount(f.value)) is not None and a >= excess]
            if repaid:
                text += f"; a later document naming {reference} records {money(to_amount(repaid[0].value))}"
                severity.explained = True
                facts += repaid
            personal = {claimant_pid: {"benefit": bool(material), "knowledge": bool(pairs)}} if claimant_pid else {}
            found.append(ctx.mismatch("claim_above_receipt", facts, text + ".", severity,
                                      [REVERSED, MISSING, "second receipt: check whether another receipt covers the rest"],
                                      counterparties=[reference or "", merchant], person_components=personal))
    return found
