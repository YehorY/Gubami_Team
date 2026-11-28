"""self_approval and approval_over_limit: approvals the person was not allowed to give.

self_approval: entries whose Preparer ID and Approver ID name the same person (a staff member, not SYSTEM)
posted on a date outside every delegation window made to that person (the delegations table of the free
records, read by its own columns: see `unregistered_payee.delegation_windows`). Self-approval inside a valid
delegation window is the known innocent pattern and gives no lead.

approval_over_limit: entries above the approver's approval limit (the authority matrix, by the approver's
title in the staff directory) with no delegation to the approver covering the date. Self-approved entries are
left to self_approval (the limit is one of its factors), so one act gives one lead.

Both: one lead per (person, payee), where the payee is the name the payment memo carries (unregistered payees
come from `unregistered_payee`), else the registered supplier, customer or staff member the memo names, else
"no named payee" per ledger source. candidate_person_ids = that person; subject = the payee.

self_approval strength = strength(extremity, total outside delegation, median self-approved amount, number
outside), where extremity = outside share x (0.6 + 0.2 x share above the person's limit + 0.2 if the payee is
unregistered). Caps at SENIOR_CAP: a senior officer (unlimited authority, or the highest finite limit) approving
own entries to a registered or unnamed payee, a single entry with no unregistered payee, and every lead when no
delegation register can be read (then also a note).

approval_over_limit strength = strength(extremity, total, median over-limit amount, count) with extremity =
min(1, 0.5 + 0.5 x log10(largest amount / limit)) (1 when the limit is zero), capped at OVER_CAP (OVER_CAP_PAYEE
for an unregistered payee): a person approving above the matrix is often an approval routing gap, not a scheme.
At most MAX_LEADS leads per finder (the rest counted in a note). The request entry is the largest flagged entry
(most recent on ties).
"""

import math
import statistics

from auditclue.leads import finder, make_lead, money, query_rows, strength
from auditclue.leads.unregistered_payee import (
    Registry, covered, delegation_windows, is_person, norm, payments,
)
from auditclue.models import Lead
from auditclue.people import PeopleGraph

SENIOR_CAP = 0.3
OVER_CAP = 0.35
OVER_CAP_PAYEE = 0.5
MAX_LEADS = 40
REQUIRES = ["entries.entry_number", "entries.posting_date", "entries.source", "entries.memo", "entries.amount",
            "entries.preparer_id", "entries.approver_id"]
PROVING = ["payment_instruction", "payment_confirmation", "bank_statement", "entry_change_history",
           "entry_correspondence", "account_holder"]
INNOCENT = [
    "A delegation covering the date exists on paper but is missing from the register.",
    "The person is a senior officer whose own routine entries the policy lets them approve.",
    "The entry was approved through the normal workflow and only recorded under one name by the system.",
]


def _payee_index(db, people: PeopleGraph) -> tuple[dict[str, tuple[str | None, tuple | None]], Registry, list[str]]:
    """entry -> (payee as written or None, registered party or None) for payment entries."""
    try:
        data = payments(db, people)
    except Exception as exc:  # noqa: BLE001 - the approval finders stand without payee names
        return {}, Registry(db, people), [f"payees not read ({type(exc).__name__}: {str(exc)[:120]})"]
    return {r["entry_number"]: (r["payee"], r["registered"]) for r in data["rows"]}, data["registry"], []


def _counterparty(row: dict, index: dict, registry: Registry) -> tuple[str, str, bool]:
    """(group key, label, unregistered) of an entry's payee."""
    payee, reg = index.get(row["entry_number"], (None, None))
    if payee and reg is None:
        return "u:" + norm(payee), payee, True
    reg = reg or registry.find_in(str(row["memo"] or ""))
    if reg is not None and reg[1]:
        return f"r:{reg[1]}", f"{reg[2]} ({reg[1]})", False
    return f"s:{row['source']}", f"no named payee (source {row['source']})", False


def _senior(people: PeopleGraph, person_id: str) -> bool:
    person = people.by_id(person_id)
    limit = people.approval_limit(person.title) if person else None
    if limit is None:
        return False
    finite = people.limits()
    return not limit.is_finite() or (bool(finite) and limit >= finite[-1])


def _limit(people: PeopleGraph, person_id: str) -> float | None:
    person = people.by_id(person_id)
    limit = people.approval_limit(person.title) if person else None
    return None if limit is None else float(limit)


def _rows(db, where: str) -> list[dict]:
    return query_rows(db, f"""
SELECT entry_number, toString(posting_date) AS posting_date, toString(source) AS source, memo,
       toFloat64(amount) AS amount, preparer_id, approver_id
FROM entries WHERE {where}""")


def _cap(leads: list[Lead], notes: list[str], pattern: str) -> list[Lead]:
    leads.sort(key=lambda lead: (-lead.strength, lead.lead_id))
    if len(leads) > MAX_LEADS:
        notes.append(f"{pattern}: note — {len(leads) - MAX_LEADS} weaker lead(s) dropped (cap {MAX_LEADS})")
        leads = leads[:MAX_LEADS]
    return leads


def _listed(rows: list[dict]) -> str:
    return "; ".join(f"{r['entry_number']} {r['posting_date']} {money(float(r['amount']))}" for r in rows[:10])


@finder("self_approval", requires=REQUIRES, needs_prepared=False)
def find_self_approval(db, people: PeopleGraph):
    """Entries prepared and approved by the same person outside every delegation to them."""
    pattern = "self_approval"
    notes: list[str] = []
    windows, reason = delegation_windows(db, people)
    if reason:
        notes.append(f"{pattern}: degraded — {reason}; every self-approval counts as outside delegation and "
                     f"leads are capped at {SENIOR_CAP}")
    rows = [r for r in _rows(db, "preparer_id != '' AND preparer_id = approver_id") if is_person(people, r["preparer_id"])]
    if not people.persons():
        notes.append(f"{pattern}: degraded — no staff directory: any id other than one upper-case word counts as "
                     f"a person")
    if not rows:
        return [], notes + [f"{pattern}: note — no entry is prepared and approved by the same person"]
    index, registry, more = _payee_index(db, people)
    notes += [f"{pattern}: note — {m}" for m in more]
    typical = statistics.median(float(r["amount"]) for r in rows) or 1.0
    groups: dict[tuple[str, str], list[dict]] = {}
    labels: dict[tuple[str, str], tuple[str, bool]] = {}
    for r in rows:
        key, label, unreg = _counterparty(r, index, registry)
        groups.setdefault((r["preparer_id"], key), []).append(r)
        labels[(r["preparer_id"], key)] = (label, unreg)
    inside_only = 0
    leads = []
    for (pid, key), items in groups.items():
        outside = [r for r in items if not covered(windows, pid, r["posting_date"])]
        if not outside:
            inside_only += 1
            continue
        label, unreg = labels[(pid, key)]
        limit = _limit(people, pid)
        over = sum(1 for r in outside if limit is not None and float(r["amount"]) > limit) / len(outside)
        extremity = len(outside) / len(items) * (0.6 + 0.2 * over + 0.2 * unreg)
        total = sum(float(r["amount"]) for r in outside)
        score = strength(extremity, total, typical, len(outside))
        senior = _senior(people, pid)
        caps = []
        if senior and not unreg:
            caps.append("a senior officer approving own entries to a registered or unnamed payee")
        if len(outside) == 1 and not unreg:
            caps.append("a single entry")
        if windows is None:
            caps.append("no delegation register could be read")
        if caps:
            score = min(score, SENIOR_CAP)
        outside.sort(key=lambda r: (float(r["amount"]), r["posting_date"]), reverse=True)
        who = people.describe(pid)
        limit_text = ("no limit in the authority matrix for their title" if limit is None else
                      "unlimited authority" if math.isinf(limit) else f"an approval limit of {money(limit)}")
        summary = (
            f"{who} prepared and approved {len(outside)} of {len(items)} entries to {label} themselves: the "
            f"entries' Preparer ID and Approver ID both name them (an act shown by two ledger fields, not by the "
            f"Preparer field alone), on dates outside every delegation made to them"
            + (" (no delegation register could be read)" if windows is None else "")
            + f". Total {money(total)}; {over:.0%} of them above {limit_text}"
            + (f"; {label} is in none of the supplier, customer or staff lists" if unreg else "")
            + f". Entries: {_listed(outside)}."
            + (f" Weak ({'; '.join(caps)})." if caps else "")
            + f" The entry's change history and payment confirmation show who keyed and released it. Candidate "
            f"(hint, not an accusation): {who}."
        )
        leads.append(make_lead(
            pattern, [r["entry_number"] for r in outside], request_entry_id=outside[0]["entry_number"],
            counterparties=[label] if not key.startswith("s:") else [],
            candidate_person_ids=[pid] if people.by_id(pid) else [], proving_document_kinds=PROVING,
            strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
            subject=label if not key.startswith("s:") else None,
            tags=(["payee_unregistered"] if unreg else []) + (["senior_officer"] if senior else [])))
    if inside_only:
        notes.append(f"{pattern}: note — {inside_only} person/payee group(s) self-approved only inside a valid "
                     f"delegation window: no lead")
    return _cap(leads, notes, pattern), notes


@finder("approval_over_limit", requires=REQUIRES + ["staff.person_id", "staff.title", "authority_matrix.title",
                                                     "authority_matrix.approval_limit"], needs_prepared=False)
def find_over_limit(db, people: PeopleGraph):
    """Entries above the approver's authority-matrix limit with no delegation covering the date."""
    pattern = "approval_over_limit"
    notes: list[str] = []
    windows, reason = delegation_windows(db, people)
    if reason:
        notes.append(f"{pattern}: degraded — {reason}; no approval is excused by a delegation")
    rows = _rows(db, "approver_id != '' AND preparer_id != approver_id")
    flagged, unknown = [], set()
    for r in rows:
        if not is_person(people, r["approver_id"]):
            continue
        limit = _limit(people, r["approver_id"])
        if limit is None:
            unknown.add(r["approver_id"])
            continue
        if float(r["amount"]) > limit and not covered(windows, r["approver_id"], r["posting_date"]):
            r["limit"] = limit
            flagged.append(r)
    if unknown:
        notes.append(f"{pattern}: note — {len(unknown)} approver(s) have a title with no limit in the authority "
                     f"matrix and were not tested")
    if not flagged:
        return [], notes
    index, registry, more = _payee_index(db, people)
    notes += [f"{pattern}: note — {m}" for m in more]
    typical = statistics.median(float(r["amount"]) for r in flagged) or 1.0
    groups: dict[tuple[str, str], list[dict]] = {}
    labels: dict[tuple[str, str], tuple[str, bool]] = {}
    for r in flagged:
        key, label, unreg = _counterparty(r, index, registry)
        groups.setdefault((r["approver_id"], key), []).append(r)
        labels[(r["approver_id"], key)] = (label, unreg)
    leads = []
    for (pid, key), items in groups.items():
        label, unreg = labels[(pid, key)]
        items.sort(key=lambda r: (float(r["amount"]), r["posting_date"]), reverse=True)
        limit = items[0]["limit"]
        extremity = 1.0 if limit <= 0 else min(1.0, 0.5 + 0.5 * math.log10(float(items[0]["amount"]) / limit))
        total = sum(float(r["amount"]) for r in items)
        score = min(OVER_CAP_PAYEE if unreg else OVER_CAP, strength(extremity, total, typical, len(items)))
        who = people.describe(pid)
        preparers = sorted({r["preparer_id"] for r in items if r["preparer_id"]})
        summary = (
            f"{who} approved {len(items)} entr{'y' if len(items) == 1 else 'ies'} to {label} above their approval "
            f"limit of {money(limit)} (authority matrix, by title), with no delegation to them covering the date"
            + (" (no delegation register could be read)" if windows is None else "")
            + f". Total {money(total)}, largest {money(float(items[0]['amount']))}; prepared by "
            f"{', '.join(preparers) or '-'}"
            + (f"; {label} is in none of the supplier, customer or staff lists" if unreg else "")
            + f". Entries: {_listed(items)}. Approvals above the matrix are often a routing gap; the change "
            f"history and correspondence show whether a higher approver signed off. Candidate (hint, not an "
            f"accusation): {who}."
        )
        leads.append(make_lead(
            pattern, [r["entry_number"] for r in items], request_entry_id=items[0]["entry_number"],
            counterparties=[label] if not key.startswith("s:") else [],
            candidate_person_ids=[pid] if people.by_id(pid) else [], proving_document_kinds=PROVING,
            strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
            subject=label if not key.startswith("s:") else None,
            tags=["payee_unregistered"] if unreg else []))
    return _cap(leads, notes, pattern), notes

