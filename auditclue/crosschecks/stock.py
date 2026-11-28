"""Stock written off as scrapped that the movement records show leaving the warehouse (task 48).

scrapped_stock_issued_out: an auditor compares the reason a write-off journal gives (scrapped, damaged, lost,
obsolete) with the stock movement listing of the same goods, which records them leaving by an issue or a shipment
against a delivery note instead of a scrapping, and with that delivery note, which sends the goods to an address with
no sales order or customer invoice behind it (to the home address of the person who wrote them off or released them,
when that person's personnel file is held).

The write-off: an entry that credits a stock or asset account and debits neither cash nor a receivable (account
classes from books.account_types; the loss account's own class is not relied on, it is often read as an asset), whose own journal voucher (held, with a named preparer) states a disposal reason (DISPOSAL_WORDS,
a short documented list: scrap, damage, obsolete, lost, destroyed, expired, broken, write-off). The movement: a row of
a held stock movement listing (Movement, Item, Quantity, Document, Journal entry) that names the write-off entry in
its journal entry column, or names a delivery note held with the entry, and whose movement is not a disposal
(DISPOSAL_MOVES). Honest twin: a write-off whose movement row is a scrapping (with a count sheet signed by someone
else) is not reported.

Route (the gate's existing definitions, no new route): the goods are company property taken out of the warehouse,
a cash-equivalent diversion, but route A cannot carry it: its own benefit is defined only for money (an account tied
to the person, an overclaim, an undisclosed ownership), never for goods sent to an address, and its scheme entries
(R5) are only entries a payment, claim or receipt fact ties, which a write-off never has. So the finding takes the
judgement route (`severity_components["route"] = "judgement"`, as the purchasing checks): a documented contradiction
by the person's own act (they wrote off and released the goods), at most a strong candidate for an auditor
(gate.judged_contradiction), never ready. For the gate to read it at all, its scheme is in cases.NO_CASH (the
hypotheses whose contradictions are read from any fact kind); the private delivery address is named in the
description and its personnel file cited, never set as benefit. A mismatch that attaches to a cash finder's
hypothesis sharing its entries (self_approval, say) is read there under route A and lost: reported to the gate's
owner (task 48 report).

Candidates: the person who released the goods on the delivery note, and the voucher's preparer. An approver who did
neither is context. The voucher's reason is cited: it is the statement the listing contradicts (so it can never
"explain" the booking). Speed: one pass over the held journals and the listing rows (indexes of journals.py and
purchasing.py, built once per Context).
"""

from __future__ import annotations

import re

from auditclue.crosschecks.base import Severity, crosscheck
from auditclue.crosschecks.context import Context
from auditclue.crosschecks.journals import _journals
from auditclue.crosschecks.periods import _guard
from auditclue.crosschecks.purchasing import _index as _purchasing_index
from auditclue.crosschecks.purchasing import _route

CHECK = "scrapped_stock_issued_out"
DISPOSAL_WORDS = re.compile(r"\b(scrap\w*|damag\w*|obsolete|lost|loss|destroy\w*|expired|broken|spoil\w*|"
                            r"write-?off|written off|shrinkage|theft)\b", re.I)
DISPOSAL_MOVES = re.compile(r"scrap|dispos|destroy|write|loss|damag|shrink|adjust", re.I)
REASON_LABEL = re.compile(r"\b(reason|purpose|memo|description)\b", re.I)
SALE_REF_LABEL = re.compile(r"sales order|customer invoice|invoice|customer order", re.I)
INNOCENT = [
    "the goods were sent out for repair, return to the supplier or destruction by a contractor (check the delivery "
    "note's purpose and the contractor's certificate)",
    "the listing's movement code for scrapping differs at this site: check the movement codes in use",
    "the delivery address is a disposal or recycling site, not a private address",
]


def _entry_of(ctx: Context, details: dict) -> str | None:
    return next((v.strip() for v in details.values() if v and ctx.is_entry_id(v.strip())), None)


@crosscheck(CHECK, needs=(("prepared_by",), ("line",), ("ledger",)))
@_guard
def scrapped_stock_issued_out(ctx: Context):
    """A write-off whose reason says scrapped while the movement listing shows the goods leaving on a delivery note."""
    from auditclue.gate import address_key

    jx = _journals(ctx, CHECK)
    ix = jx.ix
    stock = ix.types.of("asset") - ix.types.cash - ix.types.receivable
    rows, *_ = _purchasing_index(ctx).movements()
    by_entry, by_ref = {}, {}
    for r in rows:
        e = _entry_of(ctx, r["fact"].details or {})
        if e:
            by_entry.setdefault(e, []).append(r)
        if r["ref"]:
            by_ref.setdefault(r["ref"].upper(), []).append(r)
    out = []
    for entry, j in sorted(jx.journals.items()):
        row = j["row"]
        if not (row["credited"] & stock) or row["debited"] & (ix.types.cash | ix.types.receivable):
            continue  # goods taken out of stock against a loss (the loss account's class is not relied on), not a sale
        reasons = [f for f in j["voucher_facts"] if f.kind == "field" and not f.details
                   and REASON_LABEL.search(f.label or "") and DISPOSAL_WORDS.search(f.value or "")]
        if not reasons:
            continue
        reasons.sort(key=lambda f: (not re.search(r"\breason\b", f.label or "", re.I), f.fact_id))
        notes = [d for d in j["docs"] if ctx.doc_kind(d) == "delivery_note"
                 or any(f.kind == "released_by" for f in ctx.doc_facts(d))]
        note_refs = {f.value.strip().upper() for d in notes for f in ctx.doc_facts(d)
                     if f.kind == "field" and not f.details and f.value and re.match(r"^(no\.?|number|delivery note)",
                                                                                   f.label or "", re.I)}
        moved = [r for r in by_entry.get(entry, []) if not DISPOSAL_MOVES.search(r["kind"])]
        moved += [r for ref in sorted(note_refs) for r in by_ref.get(ref, []) if not DISPOSAL_MOVES.search(r["kind"])
                  and r not in moved]
        if not moved:
            continue
        seen, unique = set(), []
        for r in moved:  # the same listing row held in several copies (each write-off returns the listing)
            key = (r["day"], r["kind"], r["item"], r["qty"], r["ref"])
            if key not in seen:
                seen.add(key)
                unique.append(r)
        moved = unique
        refs = sorted({r["ref"] for r in moved if r["ref"]})
        notes = [d for d in notes if not refs or any(f.value and f.value.strip() in refs for f in ctx.doc_facts(d))] \
            or notes
        releasers = sorted({ctx.resolve(f) for d in notes for f in ctx.doc_facts(d)
                            if f.kind == "released_by" and ctx.resolve(f)})
        sold = [f for d in notes for f in ctx.doc_facts(d) if f.kind == "field" and not f.details
                and SALE_REF_LABEL.search(f.label or "") and f.value and re.search(r"\d", f.value)]
        if sold:
            continue  # the goods went out on a sale: a different question (a sale booked as a loss), not this one
        addresses = [f for d in notes for f in ctx.doc_facts(d) if f.kind == "address" and f.value]
        acting = list(dict.fromkeys([j["preparer"], *releasers]))
        homes = []
        for pid in acting:
            for home in ctx.address_facts_of(pid):
                if any(address_key(home.value) and address_key(home.value) == address_key(a.value) for a in addresses):
                    homes.append((pid, home))
        persons = [(j["preparer"], "wrote off the goods" + (" and approved it" if j["approver"] == j["preparer"]
                                                             else ""))]
        persons += [(p, "released the goods") for p in releasers]
        context = [(j["approver"], "approved the write-off")] if j["approver"] and j["approver"] not in acting else []
        listed = "; ".join(f"{r['day']} {r['kind']} of {r['qty']} {r['item']}" + (f" on {r['ref']}" if r["ref"] else "")
                           for r in moved[:4])
        text = (f"{entry} on {row['date']} writes off {sum(c for a, _, c in row['legs'] if a in stock):,.2f} of stock, the voucher {j['voucher_no']} "
                f"giving the reason '{reasons[0].value}'; the held stock movement listing records the goods leaving: "
                f"{listed}, not a scrapping")
        if notes:
            text += (f"; the delivery note sends them to {addresses[0].value if addresses else 'an address'} with no "
                     f"sales order or customer invoice" + (", released by " + ", ".join(ctx.describe(p) for p in releasers)
                                                            if releasers else ""))
        if homes:
            text += "; that is the home address of " + ", ".join(
                f"{ctx.describe(p)} ({h.doc_kind} {h.document_id})" for p, h in homes)
        cited = reasons[:1] + [r["fact"] for r in moved[:3]] + addresses[:1] + [h for _, h in homes[:1]]
        m = ctx.mismatch(CHECK, cited, text + ".", Severity(contradiction=0.6), INNOCENT, persons=persons,
                         context=context, auto_persons=False, doc_context=False, scheme_entries=[entry],
                         counterparties=refs[:1])
        if not homes:  # what would decide the private address: the personnel files of the people who acted
            m.document_requests = [{"kind": "personnel_file", "subject_person": p, "for_person": p,
                                    "reason": f"home address of {p}, against the delivery address of the written-off "
                                              f"goods of {entry}"} for p in acting
                                   if not ctx.address_facts_of(p)]
        out.append(_route(m))
    return out
