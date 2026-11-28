"""Two cash schemes the field guide names, as contradictions between documents (task 48, controller's addition).

- invoice_billed_twice: an auditor compares a supplier invoice with the supplier's earlier invoices: the same supplier
  and amount booked again (the ledger's earlier entry for the invoice its own duplicate check names, or a held earlier
  invoice with the same goods lines or the same order), and the second invoice's goods receipt is not confirmed by
  stores. Field guide: "An invoice paid twice: the same supplier, order and amount paid a second time." Honest twins:
  the earlier or the later invoice credited, voided or reversed (a later ledger entry naming it), or a genuine second
  delivery whose own goods receipt stores logged.
- undisclosed_related_party: an auditor compares the registry extract of a payee (lease, property, loan or service
  counterparty) with the personnel file and the disclosures register: the registry names the employee, or a member
  of their household by the exact name the personnel file lists, as owner or officer; the register holds no timely
  declaration; and the employee's own act sits on the payment's documents (approved, requested or brought in the
  party). The worked example's shape (owner per registry + "she declared no interest" + she brought the supplier in).
  Honest twins: declared on time (the worked example's look-alike); the employee has no act on the payments; an owner
  who is only a namesake (resolved by a bare name, not by an ID or the household list) is not used.

Persons. invoice_billed_twice: the requester and the acceptor on the second invoice's order and receipt, and the
person who overrode the duplicate check unless another person's established message to them, before the override,
named the invoice or order (they acted on a written request: context). Knowledge for a person who was told in writing
that the delivery was not received (a message to them naming the order or invoice) and then wrote, in their own words
(gate.own_assertions), about the same order or invoice: told and maintained. undisclosed_related_party: the employee;
one finding per payment entry (each cites that payment's own facts), so the gate's repetition rule can see the act on
several entries. Neither check sets benefit: the gate decides it (household or own ownership of the counterparty).

Speed: indexes by supplier and amount, by document and by person, built once per Context; one ledger query for the
invoice numbers the duplicate checks name.
"""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

from auditclue.crosschecks.base import DECLARED, REVERSED, SAME_NAME, Severity, crosscheck, fact_date, to_amount, to_date
from auditclue.crosschecks.context import Context
from auditclue.crosschecks.parties import _disclosures, _entity_ids, _first_payment, _onboarding, _timely
from auditclue.people import normalise

BILLED_TWICE = "invoice_billed_twice"
RELATED = "undisclosed_related_party"
DUP_LABEL = re.compile(r"duplicate", re.I)
REF_TOKEN = re.compile(r"\b[A-Za-z]{1,6}-[\w.-]*\d[\w.-]*\b")
INVOICE_LABEL = re.compile(r"(supplier )?invoice( no\.?| number)?$|^invoice no", re.I)
ORDER_LABEL = re.compile(r"purchase order|^po\b|order no", re.I)
VOID_MEMO = re.compile(r"void|cancel|revers|credit note|credited|refund|returned", re.I)
DUP_WINDOW_DAYS = 120
ACT_KINDS = ("approved_by", "requested_by", "onboarded_by", "overridden_by", "received_by")
TWICE_INNOCENT = [
    "a genuine second delivery of the same goods: check for its own goods receipt logged by stores",
    "the second invoice was credited or voided later: check the supplier's statement and later credit notes",
    REVERSED,
]


def _one(facts, kind, label=None):
    return next((f for f in facts if f.kind == kind and (label is None or label.search(f.label or ""))), None)


class _Invoices:
    """Held AP invoice entries: supplier, amount, invoice and order numbers, goods lines, receipts, acts."""

    def __init__(self, ctx: Context):
        self.ctx = ctx
        self.by_entry: dict[str, dict] = {}
        docs_of = defaultdict(list)
        for doc, facts in ctx.by_doc.items():
            for e in {e for f in facts for e in f.entry_ids}:
                docs_of[e].append(doc)
        for entry, docs in sorted(docs_of.items()):
            own = [d for d in docs if ctx.doc_entries(d) == [entry] or len(ctx.doc_entries(d)) == 1]
            facts = [f for d in own for f in ctx.doc_facts(d)]
            inv = next((f for f in facts if f.kind == "field" and not f.details and INVOICE_LABEL.search(f.label or "")
                        and f.value), None)
            amount = next((f for f in facts if f.kind == "amount" and re.search(r"invoice amount|total due|total",
                                                                                  f.label or "", re.I)), None)
            supplier = next((f for f in facts if f.kind == "party" and re.search(r"supplier", f.label or "", re.I)), None)
            if not inv or not amount or not supplier or to_amount(amount.value) is None:
                continue
            lines = sorted({tuple(sorted((k, v) for k, v in f.details.items() if not re.search(r"amount", k, re.I)))
                            for f in facts if f.kind == "line" and f.details and any(
                    re.search(r"item|description", k, re.I) for k in f.details)
                            and f.doc_kind not in ("purchase_order",)})
            self.by_entry[entry] = {
                "entry": entry, "docs": own, "facts": facts, "invoice": inv.value.strip(), "invoice_fact": inv,
                "amount": to_amount(amount.value), "amount_fact": amount,
                "supplier": normalise(supplier.subject_name or supplier.value or ""), "supplier_fact": supplier,
                "orders": {f.value.strip() for f in facts if f.kind == "field" and not f.details
                           and ORDER_LABEL.search(f.label or "") and f.value},
                "day": next((fact_date(f) for f in facts if f.kind == "date" and re.search(r"invoice date|^date$",
                                                                                          f.label or "", re.I)), None),
                "lines": lines,
                "dup": next((f for f in facts if f.kind == "field" and DUP_LABEL.search(f.label or "") and f.value
                             and REF_TOKEN.search(f.value)), None),
                "receipts": [f for f in facts if f.kind == "received_by"],
                "logged": [f for f in facts if f.kind == "logged_by"],
            }


def _messages_to(ctx: Context, pid: str, refs: set[str], docs: list[str]):
    out = []
    for d in docs:
        for f in ctx.doc_facts(d):
            if f.kind not in ("sent_message", "statement") or ctx.resolve(f) == pid:
                continue
            if pid not in (f.counterparty or "") and pid not in (f.details or {}).get("To", ""):
                continue
            text = f"{f.quote or ''} {(f.details or {}).get('Subject', '')}"
            if any(r in text for r in refs):
                out.append(f)
    return out


def _day(f):
    return to_date(((f.details or {}).get("At") or "")[:10]) or fact_date(f)


@crosscheck(BILLED_TWICE, needs=(("party",), ("amount",)))
def invoice_billed_twice(ctx: Context):
    """The same supplier and amount invoiced again for goods stores never received a second time."""
    from auditclue.gate import own_assertions

    ix = _Invoices(ctx)
    by_key = defaultdict(list)
    for x in ix.by_entry.values():
        by_key[(x["supplier"], x["amount"])].append(x)
    named = sorted({m.group(0) for x in ix.by_entry.values() if x["dup"] for m in REF_TOKEN.finditer(x["dup"].value)})
    earlier_rows = {}
    if ctx.ledger is not None and named:
        listed = ", ".join(ctx.ledger._q(r) for r in named)
        for r in ctx.ledger._query(f"SELECT entry_number, toString(posting_date) AS d, document_number, memo, "
                                   f"toString(amount) AS amount FROM entries WHERE document_number IN ({listed}) "
                                   f"ORDER BY posting_date, entry_number"):
            earlier_rows.setdefault(r["document_number"], r)
    out = []
    for entry, x in sorted(ix.by_entry.items()):
        if x["logged"]:
            continue  # stores logged this delivery: a genuine receipt of its own
        first, why, cited_first = None, "", []
        if x["dup"]:
            for ref in REF_TOKEN.findall(x["dup"].value):
                row = earlier_rows.get(ref)
                if row and row["entry_number"] != entry and to_amount(row["amount"]) == x["amount"]:
                    first, why = row["entry_number"], (f"its own duplicate check names {ref}, booked as "
                                                       f"{row['entry_number']} on {row['d']} for the same amount")
                    cited_first = [x["dup"]]
                    break
        if first is None:
            for y in by_key[(x["supplier"], x["amount"])]:
                if y["entry"] == entry or not (y["day"] and x["day"]) or not (0 < (x["day"] - y["day"]).days
                                                                            <= DUP_WINDOW_DAYS):
                    continue
                if (x["lines"] and x["lines"] == y["lines"]) or (x["orders"] & y["orders"]):
                    first = y["entry"]
                    why = (f"the held invoice {y['invoice']} ({y['entry']}, {y['day']}) bills "
                           + ("the same order " + ", ".join(sorted(x["orders"] & y["orders"])) if x["orders"] & y["orders"]
                              else "the same goods lines") + " for the same amount")
                    cited_first = [y["amount_fact"], y["invoice_fact"]]
                    break
        if first is None:
            continue
        if ctx.ledger is not None and any(VOID_MEMO.search((ctx.ledger.entry(e) or {}).get("memo", ""))
                                          for e in ctx.ledger.later_references(first) + ctx.ledger.later_references(entry)
                                          if e not in (first, entry)):
            continue  # one of the two was voided, credited or reversed
        refs = {x["invoice"], *x["orders"]}
        persons, context, knowing = [], [], {}
        for f in x["facts"]:
            pid = ctx.resolve(f)
            if not pid:
                continue
            if f.kind in ("requested_by", "received_by"):
                persons.append((pid, "requested the order" if f.kind == "requested_by" else "accepted the goods"))
            elif f.kind == "overridden_by":
                asked = [m for m in _messages_to(ctx, pid, refs, x["docs"]) if ctx.resolve(m) != pid]
                (context if asked else persons).append((pid, "overrode the duplicate check"))
        persons = list(dict.fromkeys(persons))
        cited = [x["amount_fact"], x["invoice_fact"], x["supplier_fact"], *cited_first, *x["receipts"]]
        for pid in dict.fromkeys(p for p, _ in persons):
            told = _messages_to(ctx, pid, refs, x["docs"])
            replies = [f for d in x["docs"] for f in ctx.doc_facts(d) if f.kind in ("sent_message", "statement")
                       and ctx.resolve(f) == pid and own_assertions(f)
                       and any(r in f"{f.quote or ''} {(f.details or {}).get('Subject', '')}" for r in refs)]
            replies = [r for r in replies if any(_day(t) and _day(r) and _day(t) <= _day(r) for t in told)]
            if told and replies:
                knowing[pid] = {"knowledge": True}
                cited += told[:1] + replies[:2]
        text = (f"{entry}: invoice {x['invoice']} of {x['supplier_fact'].subject_name or x['supplier']} for "
                f"{x['amount']:,.2f} bills again what {first} billed: {why}; no stores record confirms a second "
                f"delivery (goods receipt accepted by "
                + (", ".join(ctx.describe(ctx.resolve(f)) for f in x["receipts"] if ctx.resolve(f)) or "nobody named")
                + ")" + (". Told in writing that the goods were not received and kept to it: "
                         + ", ".join(ctx.describe(p) for p in knowing) if knowing else "") + ".")
        m = ctx.mismatch(BILLED_TWICE, cited, text, Severity(contradiction=0.7), TWICE_INNOCENT, persons=persons,
                         context=context, auto_persons=False, doc_context=False, person_components=knowing,
                         counterparties=[x["supplier_fact"].subject_name or x["supplier"]], scheme_entries=[entry],
                         entries=[first])
        out.append(m)
    return out


# --------------------------------------------------------------------------------- related party


@crosscheck(RELATED, needs=(("owner_of", "director"),))
def undisclosed_related_party(ctx: Context):
    """A payee owned or directed by an employee or their household, undeclared, paid on the employee's own act."""
    contacts = defaultdict(list)  # normalised name -> (employee, contact fact)
    for f in ctx.by_kind.get("household_contact", []):
        employee = next((ctx.resolve(g) for g in ctx.doc_facts(f.document_id) if g.kind == "employee" and ctx.resolve(g)),
                        None) or (f.counterparty if ctx.person_name(f.counterparty) else None)
        if employee and f.subject_name:
            contacts[normalise(f.subject_name)].append((employee, f))
    acts = defaultdict(list)  # (person, entry) -> own act facts
    for kind in ACT_KINDS:
        for f in ctx.by_kind.get(kind, []):
            if (pid := ctx.resolve(f)):
                for e in f.entry_ids:
                    acts[(pid, e)].append(f)
    out = []
    seen = set()
    for f in sorted(ctx.by_kind.get("owner_of", []) + ctx.by_kind.get("director", []), key=lambda g: g.fact_id):
        entity = f.counterparty or ""
        if not entity:
            continue
        links = []
        if f.person_id and f.resolution == "id":
            links.append((f.person_id, None, "the employee themself"))
        for employee, contact in contacts.get(normalise(f.subject_name or ""), []):
            links.append((employee, contact, f"{contact.subject_name}, listed as {contact.value or 'household contact'} "
                                             f"in their personnel file"))
        ids = _entity_ids(ctx, f.document_id) if links else set()
        for employee, contact, who in links:
            first, _ = _first_payment(ctx, entity, ids)
            if _timely(_disclosures(ctx, employee, entity, ids), first, _onboarding(ctx, ids)):
                continue  # declared on time: the worked example's innocent look-alike
            for entry in sorted(f.entry_ids):
                own = acts.get((employee, entry), [])
                if not own or (employee, entity, entry) in seen:
                    continue
                pays = [g for d in {g.document_id for g in own} for g in ctx.doc_facts(d)
                        if g.kind in ("amount", "payee_account", "beneficiary") and entry in g.entry_ids]
                if not pays:
                    continue
                seen.add((employee, entity, entry))
                amount = next((g.value for g in pays if g.kind == "amount"), "")
                text = (f"{entry}: {entity} is paid" + (f" {Decimal(amount):,.2f}" if to_amount(amount) else "")
                        + f" on {ctx.describe(employee)}'s own act ({own[0].label or own[0].kind} on the "
                        f"{own[0].doc_kind.replace('_', ' ')}); the registry extract names {f.subject_name} as "
                        f"{'owner' if f.kind == 'owner_of' else (f.value or 'officer')} of {entity}, who is {who}; the "
                        f"disclosures register holds no timely declaration of that interest.")
                cited = [f, *([contact] if contact else []), *own[:1], *pays[:2]]
                out.append(ctx.mismatch(RELATED, cited, text, Severity(contradiction=0.6), [DECLARED, SAME_NAME],
                                        persons=[(employee, "acted for a party their household owns")],
                                        auto_persons=False, doc_context=False, counterparties=[entity],
                                        scheme_entries=[entry]))
    return out
