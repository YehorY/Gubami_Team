"""price_drift: one supplier's price for an item rising over time beyond what peers pay, on one approver's entries.

Item-level signal: an invoice-source entry carries an item when its memo names exactly one item of the item
master (as a whole token) and one quantity ("qty 12", "x 12", "12 each|pcs|units|kg|box|lot"); its unit value is
the entry amount over that quantity. When fewer than DEGRADED_BELOW of the invoice entries carry such a signal the
finder returns nothing and says so in a note: the ledger alone cannot show price drift, and the document check
invoice_price_above_standard compares held invoices with the item master instead.

Per (supplier, item) with at least MIN_SERIES priced entries: the baseline is the median unit value of the
earliest third (at least two entries); rising entries are later ones at least PRICE_FLOOR_SHARE above it. The
peers are the same item's entries from other suppliers, or from this supplier approved by someone else; their own
rise over the same dates is taken off (a market increase moves everyone). A lead needs at least MIN_RISING
rising entries, a net rise of at least PRICE_FLOOR_SHARE, and CONCENTRATION of the rising entries approved (or,
without approvers, prepared) by one person - the person a reviewer would look at first.

strength = strength(extremity = min(1, net rise / 0.5), excess paid, typical invoice amount, rising entries);
no personal gain is shown by the ledger, so these leads are route B (strong candidate for a human) at most. At
most MAX_LEADS leads, the rest counted in a note.
"""

import re
import statistics

from auditclue.leads import (
    COUNTERPARTY_REQUIRES, DEGRADED_BELOW, candidate_hints, counterparty_cte, counterparty_label, finder, make_lead,
    money, query_rows, source_roles, sql_list, strength,
)
from auditclue.people import PeopleGraph, table_columns

PATTERN = "price_drift"
PRICE_FLOOR_SHARE = 0.05
MIN_SERIES = 5
MIN_RISING = 3
CONCENTRATION = 0.6
MAX_LEADS = 40
QTY = re.compile(r"\b(?:qty|quantity|x)\s*[:=]?\s*(\d+(?:\.\d+)?)\b|\b(\d+(?:\.\d+)?)\s*(?:each|pcs|pieces|units?|kg|"
                 r"boxe?s?|lots?)\b", re.I)
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-/]*[A-Za-z0-9]|[A-Za-z0-9]")

PROVING = ["supplier_invoice", "purchase_order", "supplier_contract_file", "goods_receipt", "entry_correspondence"]
INNOCENT = [
    "A price increase agreed with the supplier (contract amendment, indexation clause, new price list).",
    "A change of specification or pack size under the same item code.",
    "Small orders priced higher than bulk orders (check the quantities).",
]


def _items(db) -> set[str]:
    cols = table_columns(db).get("item_master", set())
    column = next((c for c in ("item", "item_no", "item_id", "item_code") if c in cols), None)
    if column is None:
        return set()
    return {r["i"].strip().upper() for r in query_rows(db, f"SELECT toString(`{column}`) AS i FROM item_master")
            if r["i"].strip()}


def _signal(memo: str, items: set[str]) -> tuple[str, float] | None:
    named = {t.upper() for t in TOKEN.findall(memo or "")} & items
    quantities = [float(a or b) for a, b in QTY.findall(memo or "")]
    if len(named) != 1 or len(quantities) != 1 or quantities[0] <= 0:
        return None
    return named.pop(), quantities[0]


def _median(values):
    return statistics.median(values) if values else None


@finder(PATTERN, requires=COUNTERPARTY_REQUIRES + ["item_master.item"])
def find(db, people: PeopleGraph):
    """A supplier's unit price for an item rising beyond its peers, concentrated on one approver."""
    items = _items(db)
    roles = source_roles(db)
    if not items or roles.method == "none":
        return [], [f"{PATTERN}: no item master or no invoice source identified, nothing compared"]
    rows = query_rows(db, f"""
WITH {counterparty_cte(db)}
SELECT entry_number, toString(posting_date) AS day, supplier_id, supplier_name, memo, toFloat64(amount) AS amount,
       preparer_id, approver_id
FROM cp_entries WHERE source IN {sql_list(roles.invoice_sources)} AND amount > 0""")
    priced = []
    for r in rows:
        sig = _signal(r["memo"], items)
        if sig:
            priced.append({**r, "item": sig[0], "unit": r["amount"] / sig[1]})
    share = len(priced) / len(rows) if rows else 0.0
    if not rows or share < DEGRADED_BELOW:
        return [], [f"{PATTERN}: no item-level signal in the ledger ({len(priced)} of {len(rows)} invoice entries name "
                    f"one item-master item with a quantity), so price drift per item is not computed from the ledger; "
                    f"the document check invoice_price_above_standard covers held invoices"]
    typical = _median([r["amount"] for r in rows]) or 1.0
    by_item: dict[str, list[dict]] = {}
    for r in priced:
        by_item.setdefault(r["item"], []).append(r)
    leads = []
    for item, entries in sorted(by_item.items()):
        by_supplier: dict[str, list[dict]] = {}
        for r in entries:
            by_supplier.setdefault(r["supplier_id"], []).append(r)
        for supplier, series in sorted(by_supplier.items()):
            series.sort(key=lambda r: (r["day"], r["entry_number"]))
            if len(series) < MIN_SERIES:
                continue
            early = series[:max(2, len(series) // 3)]
            base = _median([r["unit"] for r in early])
            rising = [r for r in series[len(early):] if r["unit"] >= base * (1 + PRICE_FLOOR_SHARE)]
            if len(rising) < MIN_RISING:
                continue
            key = "approver_id" if any(r["approver_id"] for r in rising) else "preparer_id"
            counts: dict[str, int] = {}
            for r in rising:
                counts[r[key]] = counts.get(r[key], 0) + 1
            person, n = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
            if not person or n < CONCENTRATION * len(rising):
                continue
            first, last = rising[0]["day"], rising[-1]["day"]
            peers = [r for r in entries if r["supplier_id"] != supplier or r[key] != person]
            peer_early = _median([r["unit"] for r in peers if r["day"] < first])
            peer_late = _median([r["unit"] for r in peers if first <= r["day"] <= last])
            peer_rise = max(0.0, peer_late / peer_early - 1) if peer_early and peer_late else 0.0
            own_rise = _median([r["unit"] for r in rising]) / base - 1
            net = own_rise - peer_rise
            if net < PRICE_FLOOR_SHARE:
                continue  # peers' prices rose as much: a market increase
            excess = sum(r["amount"] - r["amount"] / (1 + net) for r in rising)
            score = strength(min(1.0, net / 0.5), excess, typical, len(rising))
            name = series[0]["supplier_name"]
            ids, hint = candidate_hints(people, supplier, name, {
                f"{'approved' if key == 'approver_id' else 'prepared'} {n} of the {len(rising)} higher-priced entries":
                    [person]})
            summary = (f"{name} ({supplier}), item {item}: unit value {money(base)} on its first {len(early)} entries, "
                       f"then {len(rising)} entries at a median {money(base * (1 + own_rise))} (+{own_rise:.1%}) between "
                       f"{first} and {last}; peers for the item rose {peer_rise:.1%} over those dates, net +{net:.1%}, "
                       f"about {money(excess)} paid above the earlier level. {n} of the {len(rising)} were "
                       f"{'approved' if key == 'approver_id' else 'prepared'} by {people.describe(person)}. No personal "
                       f"gain is shown by the ledger: a reviewer decides. {hint}")
            largest = max(rising, key=lambda r: r["amount"])["entry_number"]
            leads.append(make_lead(PATTERN, [r["entry_number"] for r in rising], request_entry_id=largest,
                                   counterparties=[counterparty_label(supplier, name)], candidate_person_ids=ids,
                                   proving_document_kinds=PROVING, strength=round(score, 4), innocent_checks=INNOCENT,
                                   summary=summary))
    leads.sort(key=lambda lead: (-lead.strength, lead.lead_id))
    notes = []
    if len(leads) > MAX_LEADS:
        notes.append(f"{PATTERN}: {len(leads) - MAX_LEADS} further leads below strength "
                     f"{leads[MAX_LEADS - 1].strength} not reported (cap {MAX_LEADS})")
        leads = leads[:MAX_LEADS]
    return leads, notes
