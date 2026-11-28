"""self_approval and approval_over_limit: approvals the person was not allowed to give.

self_approval: entries whose Preparer ID and Approver ID name the same person (a staff member, not SYSTEM)
posted on a date outside every delegation window made to that person (the delegations table of the free
records, read by its own columns: see `unregistered_payee.delegation_windows`). Self-approval inside a valid
delegation window is the known innocent pattern and gives no lead. One lead per (person, payee), where the payee
is the name the payment memo carries (unregistered payees come from `unregistered_payee`), else the registered
supplier, customer or staff member the memo names, else "no named payee" per ledger source.

Strength = strength(extremity, total outside delegation, median self-approved amount, number outside), where
extremity = outside share x (0.6 + 0.2 x share above the person's limit + 0.2 if the payee is unregistered).
Capped at CAP (with the reason in the summary):
- a senior officer (unlimited authority, or the highest finite limit) approving own entries to a registered or
  unnamed payee;
- a single entry with no unregistered payee;
- a payee the free records explain (statutory, tax, lease, loan, insurance, agreement or intercompany);
- self-approval routine in the source: at least half of the source's person-approved entries are self-approved
  outside delegation, by at least ROUTINE_PEOPLE different people (a policy, not one person's act), unless the
  payee is unregistered or the amounts exceed the person's limit (a note names the sources);
- every lead when no delegation register can be read (then also a note).

approval_over_limit: entries above the approver's approval limit (the authority matrix, by the approver's
title in the staff directory) with no delegation to the approver covering the date; self-approved entries are
left to self_approval, so one act gives one lead. One lead per approver (all their over-limit entries, the
largest few listed). Strength = strength(extremity, total, median over-limit amount, count), extremity =
min(1, 0.5 + 0.5 x log10(largest amount / limit)) (1 when the limit is zero), capped at OVER_CAP (OVER_CAP_PAYEE
when a payee is unregistered): approving above the matrix is often an approval routing gap, not a scheme.

Both: candidate_person_ids = the person; subject = the payee only when it is in no list (a registered party is
known by its id in `counterparties`). Caps and order use the unclipped score (ties: larger total, then more
entries); at most MAX_LEADS leads per finder. The request entry is the largest flagged entry (most recent on ties).
"""

import math
import statistics

from auditclue.leads import finder, make_lead, money, query_rows, sql_str, strength
from auditclue.leads.unregistered_payee import (
    Registry, covered, delegation_windows, is_person, norm, over_limit, payments, rank_and_cap,
)
from auditclue.people import PeopleGraph, table_columns

CAP = 0.3
OVER_CAP = 0.35
OVER_CAP_PAYEE = 0.5
ROUTINE_PEOPLE = 3
REQUIRES = ["entries.entry_number", "entries.posting_date", "entries.source", "entries.memo", "entries.amount",
            "entries.preparer_id", "entries.approver_id"]
PROVING = ["payment_instruction", "payment_confirmation", "bank_statement", "entry_change_history",
           "entry_correspondence", "account_holder"]
INNOCENT = [
    "A delegation covering the date exists on paper but is missing from the register.",
    "The person is a senior officer whose own routine entries the policy lets them approve.",
    "The entry was approved through the normal workflow and only recorded under one name by the system.",
]


def _payee_index(db, people: PeopleGraph) -> tuple[dict, Registry, list[str]]:
    """entry -> (payee as written or None, registered party or None, why the records explain it or None)."""
    try:
        data = payments(db, people)
    except Exception as exc:  # noqa: BLE001 - the approval finders stand without payee names
        return {}, Registry(db, people), [f"payees not read ({type(exc).__name__}: {str(exc)[:120]})"]
    return ({r["entry_number"]: (r["payee"], r["registered"], r.get("explained")) for r in data["rows"]},
            data["registry"], [])


def _counterparty(row: dict, index: dict, registry: Registry) -> tuple[str, str, bool, str | None]:
    """(group key, label, unregistered, explained) of an entry's payee."""
    payee, reg, explained = index.get(row["entry_number"], (None, None, None))
    if payee and reg is None:
        return "u:" + norm(payee), payee, explained is None, explained
    reg = reg or registry.find_in(str(row["memo"] or ""))
    if reg is not None and reg[1]:
        return f"r:{reg[1]}", f"{reg[2]} ({reg[1]})", False, None
    return f"s:{row['source']}", f"no named payee (source {row['source']})", False, None


def _limit(people: PeopleGraph, person_id: str) -> float | None:
    person = people.by_id(person_id)
    limit = people.approval_limit(person.title) if person else None
    return None if limit is None else float(limit)


def _senior(people: PeopleGraph, person_id: str) -> bool:
    limit = _limit(people, person_id)
    if limit is None:
        return False
    finite = people.limits()
    return math.isinf(limit) or (bool(finite) and limit >= float(finite[-1]))


def _rows(db, where: str) -> list[dict]:
    return query_rows(db, f"""
SELECT entry_number, toString(posting_date) AS posting_date, toString(source) AS source, memo,
       toFloat64(amount) AS amount, preparer_id, approver_id
FROM entries WHERE {where} ORDER BY posting_date, entry_number""")


def _person_approved(db, people: PeopleGraph) -> dict[str, int]:
    """Source -> number of entries approved by a person."""
    if people.persons() and "person_id" in table_columns(db).get("staff", set()):
        cond = "approver_id IN (SELECT trimBoth(person_id) FROM staff)"
    else:
        cond = "approver_id != '' AND NOT match(approver_id, '^[A-Z_]+$')"
    rows = query_rows(db, f"SELECT toString(source) AS source, count() AS n FROM entries WHERE {cond} GROUP BY source")
    return {r["source"]: int(r["n"]) for r in rows}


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
                     f"leads are capped at {CAP}")
    rows = [r for r in _rows(db, "preparer_id != '' AND preparer_id = approver_id") if is_person(people, r["preparer_id"])]
    if not people.persons():
        notes.append(f"{pattern}: degraded — no staff directory: any id other than one upper-case word counts as "
                     f"a person")
    if not rows:
        return [], notes + [f"{pattern}: note — no entry is prepared and approved by the same person"]
    index, registry, more = _payee_index(db, people)
    notes += [f"{pattern}: note — {m}" for m in more]
    typical = statistics.median(float(r["amount"]) for r in rows) or 1.0
    # the base rate: in which sources is self-approval outside delegation what most person approvals are?
    approved = _person_approved(db, people)
    outside_by_source: dict[str, list[dict]] = {}
    for r in rows:
        if not covered(windows, r["preparer_id"], r["posting_date"]):
            outside_by_source.setdefault(r["source"], []).append(r)
    routine = {s for s, items in outside_by_source.items()
               if 2 * len(items) >= approved.get(s, 0) and len({r["preparer_id"] for r in items}) >= ROUTINE_PEOPLE}
    if routine:
        notes.append(f"{pattern}: note — self-approval is routine in source(s) {', '.join(sorted(routine))} (at least "
                     f"half of the person-approved entries, by {ROUTINE_PEOPLE} or more people): their leads are "
                     f"capped at {CAP} unless the payee is unregistered or the amounts exceed the person's limit")
    groups: dict[tuple[str, str], list[dict]] = {}
    labels: dict[tuple[str, str], tuple] = {}
    for r in rows:
        key, label, unreg, explained = _counterparty(r, index, registry)
        groups.setdefault((r["preparer_id"], key), []).append(r)
        labels[(r["preparer_id"], key)] = (label, unreg, explained)
    inside_only = 0
    scored = []
    for (pid, key), items in groups.items():
        outside = [r for r in items if not covered(windows, pid, r["posting_date"])]
        if not outside:
            inside_only += 1
            continue
        label, unreg, explained = labels[(pid, key)]
        limit = _limit(people, pid)
        over = sum(1 for r in outside if limit is not None and float(r["amount"]) > limit) / len(outside)
        extremity = len(outside) / len(items) * (0.6 + 0.2 * over + 0.2 * unreg)
        total = sum(float(r["amount"]) for r in outside)
        raw = strength(extremity, total, typical, len(outside))
        senior = _senior(people, pid)
        caps = []
        if senior and not unreg:
            caps.append("a senior officer approving own entries to a registered or unnamed payee")
        if len(outside) == 1 and not unreg:
            caps.append("a single entry")
        if explained:
            caps.append(f"the payee is {explained}")
        if not unreg and not over and 2 * sum(r["source"] in routine for r in outside) > len(outside):
            caps.append("self-approval is routine in this source")
        if windows is None:
            caps.append("no delegation register could be read")
        score = min(raw, CAP) if caps else raw
        outside.sort(key=lambda r: (float(r["amount"]), r["posting_date"], r["entry_number"]), reverse=True)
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
            + (f" Capped at {CAP}: {'; '.join(caps)}." if caps else "")
            + f" The entry's change history and payment confirmation show who keyed and released it. Candidate "
            f"(hint, not an accusation): {who}."
        )
        named = not key.startswith("s:")
        lead = make_lead(
            pattern, [r["entry_number"] for r in outside], request_entry_id=outside[0]["entry_number"],
            counterparties=[label] if named else [],
            candidate_person_ids=[pid] if people.by_id(pid) else [], proving_document_kinds=PROVING,
            strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
            subject=label if key.startswith("u:") else None,
            tags=(["payee_unregistered"] if unreg else []) + (["senior_officer"] if senior else [])
            + (["explained"] if explained else []))
        scored.append((lead, raw, total))
    if inside_only:
        notes.append(f"{pattern}: note — {inside_only} person/payee group(s) self-approved only inside a valid "
                     f"delegation window: no lead")
    return rank_and_cap(scored, notes, pattern), notes


@finder("approval_over_limit", requires=REQUIRES + ["staff.person_id", "staff.title", "authority_matrix.title",
                                                     "authority_matrix.approval_limit"], needs_prepared=False)
def find_over_limit(db, people: PeopleGraph):
    """Entries above the approver's authority-matrix limit with no delegation covering the date, per approver."""
    pattern = "approval_over_limit"
    notes: list[str] = []
    windows, reason = delegation_windows(db, people)
    if reason:
        notes.append(f"{pattern}: degraded — {reason}; no approval is excused by a delegation")
    limits = {p.person_id: _limit(people, p.person_id) for p in people.persons()}
    finite = {pid: v for pid, v in limits.items() if v is not None and not math.isinf(v)}
    approvers = query_rows(db, "SELECT DISTINCT approver_id AS a FROM entries WHERE approver_id != '' "
                               "AND preparer_id != approver_id")
    unknown = {r["a"] for r in approvers if is_person(people, r["a"]) and limits.get(r["a"]) is None}
    flagged = []
    ids = "[" + ", ".join(sql_str(i) for i in finite) + "]"
    values = "[" + ", ".join(repr(float(v)) for v in finite.values()) + "]"
    where = (f"approver_id != '' AND preparer_id != approver_id AND has(CAST({ids} AS Array(String)), approver_id) "
             f"AND toFloat64(amount) > transform(approver_id, CAST({ids} AS Array(String)), "
             f"CAST({values} AS Array(Float64)), inf)") if finite else "0"
    for r in _rows(db, where):
        limit = over_limit(people, r, windows)
        if limit is not None:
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
    groups: dict[str, list[dict]] = {}
    for r in flagged:
        groups.setdefault(r["approver_id"], []).append(r)
    scored = []
    for pid, items in groups.items():
        items.sort(key=lambda r: (float(r["amount"]), r["posting_date"], r["entry_number"]), reverse=True)
        parties: dict[str, tuple[str, bool]] = {}
        for r in items:
            key, label, unreg, _ = _counterparty(r, index, registry)
            parties.setdefault(key, (label, unreg))
        unreg_any = any(u for _, u in parties.values())
        limit = items[0]["limit"]
        extremity = 1.0 if limit <= 0 else min(1.0, 0.5 + 0.5 * math.log10(float(items[0]["amount"]) / limit))
        total = sum(float(r["amount"]) for r in items)
        raw = strength(extremity, total, typical, len(items))
        score = min(OVER_CAP_PAYEE if unreg_any else OVER_CAP, raw)
        who = people.describe(pid)
        named = [label for key, (label, _) in parties.items() if not key.startswith("s:")]
        preparers = sorted({r["preparer_id"] for r in items if r["preparer_id"]})
        unlisted = [label for label, u in parties.values() if u]
        summary = (
            f"{who} approved {len(items)} entr{'y' if len(items) == 1 else 'ies'} above their approval limit of "
            f"{money(limit)} (authority matrix, by title), with no delegation to them covering the date"
            + (" (no delegation register could be read)" if windows is None else "")
            + f". Total {money(total)}, largest {money(float(items[0]['amount']))}; payees: "
            f"{', '.join(label for label, _ in list(parties.values())[:10])}; prepared by {', '.join(preparers) or '-'}"
            + (f"; {', '.join(unlisted)} in none of the supplier, customer or staff lists" if unlisted else "")
            + f". Largest entries: {_listed(items)}. Approvals above the matrix are often a routing gap; the change "
            f"history and correspondence show whether a higher approver signed off. Candidate (hint, not an "
            f"accusation): {who}."
        )
        only = list(parties.items())
        subject = only[0][1][0] if len(only) == 1 and only[0][0].startswith("u:") else None
        lead = make_lead(
            pattern, [r["entry_number"] for r in items], request_entry_id=items[0]["entry_number"],
            counterparties=named[:10], candidate_person_ids=[pid] if people.by_id(pid) else [],
            proving_document_kinds=PROVING, strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
            subject=subject, tags=["payee_unregistered"] if unreg_any else [])
        scored.append((lead, raw, total))
    return rank_and_cap(scored, notes, pattern), notes

