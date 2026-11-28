"""Account cross-checks: where money went against whose account the records say it is, and who changed it.

Candidates are the people the documents show acting (changed, keyed, approved); the payee and the account
holder are context. When the documents held do not show who arranged something, the description says so
and names the document kind that would show it.
"""

import re
from collections import Counter, defaultdict
from datetime import date

from auditclue.crosschecks.base import (
    CHANGE_REQUEST,
    HOUSEHOLD,
    MISSING,
    NOT_ARRANGED,
    REVERSED,
    SAME_NAME,
    TYPO,
    Change,
    Mismatch,
    Payment,
    Severity,
    crosscheck,
    words,
    median_or_none,
    to_amount,
    to_date,
)
from auditclue.crosschecks.context import Context
from auditclue.people import normalise

GENERIC_FIELD_WORDS = {"ref", "id", "no", "number", "bank", "account", "details"}


def _who(ctx: Context, key: str | None, name: str | None) -> str:
    if key and ctx.person_name(key):
        return ctx.describe(key)
    if key and not key.startswith("name:"):
        return f"{name} ({key})" if name else key
    return name or "an unnamed payee"


def _account_doc_facts(ctx: Context, account: str, kind: str) -> list:
    return [f for doc in ctx.account_docs().get(account, []) for f in ctx.doc_facts(doc) if f.kind == kind]


def _paid_before_change(ctx: Context, payment: Payment) -> bool:
    """The account was the payee's account at the time: a later recorded change replaced it."""
    return any(c.old == payment.account and c.day and payment.day and payment.day <= c.day
               and (c.record in (None, payment.payee_key)) for c in ctx.changes())


def _dates(changes: list[Change]) -> str:
    return ", ".join(f"{c.changer_name or 'an unrecorded person'} on {c.day.isoformat() if c.day else '?'}"
                     for c in changes)


# --- payee account vs master record -----------------------------------------------------------


@crosscheck("payee_account_vs_master", needs=(("payee_account", "bank_counterparty"), ("bank_account",)),
            summary="A payment went to an account not on file for the payee, or before it was put on file.")
def payee_account_vs_master(ctx: Context) -> list[Mismatch]:
    """A payment went to an account not on file for the payee, or before the change that put it on file."""
    masters = ctx.masters_by_key()
    grouped: dict[tuple[str, str], list[Payment]] = defaultdict(list)
    early: list[tuple[Payment, Change]] = []
    for p in ctx.payments():
        if p.source == "account_record" or not p.payee_key:
            continue
        # a payment into an account before the change that put it on the record: needs only the change row
        later = [c for c in ctx.changes() if c.new == p.account and c.record == p.payee_key
                 and c.day and p.day and p.day < c.day]
        if later:
            early.append((p, min(later, key=lambda c: c.day)))
            continue
        if p.payee_key not in masters or p.account in {m.account for m in masters[p.payee_key]}:
            continue
        if not _paid_before_change(ctx, p):
            grouped[(p.payee_key, p.account)].append(p)
    found = []
    for (key, account), payments in grouped.items():
        on_file = masters[key]
        keyed = _account_doc_facts(ctx, account, "entered_by")
        actors = [a for p in payments for a in ctx.actors(p.document_id)]
        facts = [f for p in payments for f in (p.account_fact, p.date_fact)] + [m.fact for m in on_file] + keyed + actors
        listed = ", ".join(sorted({m.account for m in on_file}))
        days = sorted({p.day.isoformat() for p in payments if p.day})
        text = (f"Payment{'s' if len(payments) > 1 else ''} to {_who(ctx, key, payments[0].payee_name)}"
                f"{' on ' + ', '.join(days) if days else ''} went to account {account}, but the payee's record on "
                f"file lists {listed}")
        if keyed:
            text += f"; the account was keyed by hand by {', '.join(f.subject_name or '?' for f in keyed)}"
        else:
            text += ("; who keyed the account on the payment is not shown by the documents held (a payee setup "
                     "'entered by' or a payment instruction would show it)")
        holders = {h.pid for h in ctx.holders() if h.account == account and h.pid}
        acting = {ctx.resolve(f) for f in keyed + actors}
        severity = Severity(contradiction=0.7, benefit=bool(acting & holders))
        found.append(ctx.mismatch(
            "payee_account_vs_master", facts, text + ".", severity, [TYPO, MISSING, REVERSED],
            context=[(key, "payee")] if ctx.person_name(key) else [], counterparties=[account, key],
            entries=[p.entry for p in payments]))
    for p, change in early:
        who = ctx.describe(change.changer_pid) if change.changer_pid else "an unrecorded person"
        text = (f"{_who(ctx, p.payee_key, p.payee_name)} was paid into account {p.account} on {p.day.isoformat()}, "
                f"but the record was changed to {p.account} only on {change.day.isoformat()} (by {who}): the payment "
                f"went to the account before it was on file.")
        holders = {h.pid for h in ctx.holders() if h.account == p.account and h.pid}
        severity = Severity(contradiction=0.7, benefit=bool(change.changer_pid and change.changer_pid in holders))
        found.append(ctx.mismatch(
            "payee_account_vs_master", [p.account_fact, p.date_fact, *change.facts], text, severity,
            [CHANGE_REQUEST, MISSING, REVERSED], context=[(p.payee_key, "payee")] if ctx.person_name(p.payee_key) else [],
            counterparties=[p.account, p.payee_key], entries=[p.entry]))
    return found


# --- payee account held by someone else -------------------------------------------------------


def arrangers(ctx: Context, payee: str, account: str) -> list[tuple[object, str]]:
    """Facts showing who put THIS account on the payee's record or on the payment: a bank-detail change row
    for the account, or a payee setup 'entered by'. These are the only candidates of a holder mismatch."""
    found = []
    for c in ctx.changes():
        if c.record == payee and c.new == account:
            for f in c.facts:
                if f.kind == "changed_by":
                    found.append((f, f"{c.changer_name} changed {c.field_name or 'the bank details'} to {c.new} "
                                     f"on {c.day.isoformat() if c.day else '?'}"))
    for f in _account_doc_facts(ctx, account, "entered_by"):
        found.append((f, f"{f.subject_name} keyed the account by hand"))
    if account in {m.account for m in ctx.masters_by_key().get(payee, [])}:
        for f in ctx.by_kind.get("changed_by", []):  # creating the record that carries the account puts it there
            _, new = _old_new_text(f.details)
            if f.counterparty == payee and "created" in words(new) and ctx.resolve(f):
                found.append((f, f"{f.subject_name} created the record of {ctx.person_name(payee) or payee}, which "
                                 f"carries the account, on {f.date or '?'}"))
    return found


def record_context(ctx: Context, payee: str) -> list[tuple[object, str]]:
    """Other acts on the payee's record, mentioned with dates as context (never candidates): payroll or
    employment status changes and approvals of pay-bearing HR actions."""
    found = []
    for f in ctx.by_kind.get("changed_by", []):
        if f.counterparty == payee and "status" in words(f.value) and words(f.value) & {"payroll", "employment", "pay"}:
            old, new = _old_new_text(f.details)
            found.append((f, f"{f.subject_name} changed {f.value} from {old or '-'} to {new or '-'} on {f.date or '?'}"))
    for f in hr_approvals(ctx, payee):
        found.append((f, f"{f.subject_name} approved the HR action {hr_action_name(ctx, f.details)} on {f.date or '?'}"))
    return found


def _old_new_text(details: dict[str, str]) -> tuple[str, str]:
    old = next((v for k, v in details.items() if re.search(r"\bold\b", k.casefold())), "")
    new = next((v for k, v in details.items() if re.search(r"\bnew\b", k.casefold())), "")
    return old, new


def hr_action_name(ctx: Context, details: dict[str, str]) -> str:
    """The first plain-text cell of an HR action row (not an amount, date, person or reference)."""
    for value in details.values():
        if value and to_amount(value) is None and to_date(value) is None and "(" not in value \
                and not ctx.person_name(value) and not re.search(r"\d", value):
            return value
    return "an HR action"


def hr_approvals(ctx: Context, payee: str) -> list:
    """Approvals in table rows about the payee's record that carry a positive amount (pay-bearing HR actions)."""
    found = []
    for f in ctx.by_kind.get("approved_by", []):
        if not f.details or payee not in ctx.doc_subjects(f.document_id) or not ctx.resolve(f):
            continue
        if any((a := to_amount(v)) is not None and a > 0 for v in f.details.values()):
            found.append(f)
    return found


def _own_account_note(ctx: Context, account: str, holder_pid: str | None) -> tuple[str | None, list, str | None]:
    """The account's first payment, when the ledger memo names the holder's employee number."""
    person = ctx.person(holder_pid)
    if ctx.ledger is None or person is None or not person.employee_no:
        return None, [], None
    for p in ctx.payments():
        if p.source == "account_record" and p.account == account and p.entry:
            row = ctx.ledger.entry(p.entry)
            if row and re.search(rf"(^|\D){re.escape(person.employee_no)}(\D|$)", row.get("memo") or ""):
                return (f"the account's first payment ({p.entry} on {p.day.isoformat()}, ledger memo "
                        f"'{row['memo']}') names the holder's employee number {person.employee_no}, so it appears to "
                        f"be the holder's own long-standing account"), [p.date_fact], p.entry
    return None, [], None


def _same_party(ctx: Context, holder_pid: str | None, holder_name: str, key: str, names: set[str]) -> bool:
    if holder_pid and ctx.person_name(key):
        return holder_pid == key
    if holder_pid:  # an employee holds an account claimed for a non-employee party
        return False
    return normalise(holder_name) in names


@crosscheck("payee_account_held_by_other",
            needs=(("payee_account", "bank_account"),),
            summary="The account a payee is paid into is, per the bank details, held by someone else.")
def payee_account_held_by_other(ctx: Context) -> list[Mismatch]:
    """The bank details name someone other than the payee as holder of the account the payee is paid into."""
    claims: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))  # account -> key -> facts
    claim_names: dict[str, set[str]] = defaultdict(set)
    display: dict[str, str] = {}
    for p in ctx.payments():
        if p.source != "account_record" and p.payee_key:
            claims[p.account][p.payee_key] += [f for f in (p.account_fact, p.party_fact) if f]
            if p.payee_name:
                claim_names[p.payee_key].add(normalise(p.payee_name))
                display.setdefault(p.payee_key, p.payee_name)
    for m in ctx.master_accounts():
        claims[m.account][m.key].append(m.fact)
    for key in [k for c in claims.values() for k in c]:
        if ctx.person_name(key):
            claim_names[key].add(normalise(ctx.person_name(key)))
    for name, key in ctx.party_names().items():
        claim_names[key].add(name)

    holders_by_account: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for h in ctx.holders():  # one group per holder identity (account holder and payee name often agree)
        holders_by_account[h.account][h.pid or normalise(h.name)].append(h)

    found = []
    for account, by_key in claims.items():
        groups = holders_by_account.get(account, {})
        parties = _parties(list(by_key), claim_names)
        for party in parties:
            key = next((k for k in party if not k.startswith("name:")), party[0])
            facts = [f for k in party for f in by_key[k]]
            others = [_who(ctx, p[0], display.get(p[0])) for p in parties if p is not party]
            for group in groups.values():
                h = group[0]
                if any(_same_party(ctx, h.pid, h.name, k, claim_names[k]) for k in party):
                    continue
                found.append(_holder_mismatch(ctx, account, key, display.get(key) or display.get(party[0]), facts,
                                              group, others))
        if not groups and len(parties) > 1:
            found.append(_shared_mismatch(ctx, account, {p[0]: [f for k in p for f in by_key[k]] for p in parties},
                                          display))
    return found


def _parties(keys: list[str], claim_names: dict[str, set[str]]) -> list[list[str]]:
    """Group keys that name the same party (a supplier ID and its exact name)."""
    parties: list[list[str]] = []
    for key in keys:
        home = next((p for p in parties if any(claim_names[key] & claim_names[k] for k in p)), None)
        if home is None:
            parties.append([key])
        else:
            home.append(key)
    return parties


def _shared_mismatch(ctx: Context, account: str, by_key: dict, display: dict) -> Mismatch:
    keys = list(by_key)
    facts = [f for k in keys for f in by_key[k]]
    acted = [pair for k in keys for pair in arrangers(ctx, k, account)]
    names = " and ".join(_who(ctx, k, display.get(k)) for k in keys)
    text = f"Account {account} is on file or paid for {names}, and no bank details on file say who holds it"
    text += ("; " + "; ".join(dict.fromkeys(t for _, t in acted))) if acted else (
        "; who put it on these records is not shown by the documents held (bank-detail change history or a payee "
        "setup 'entered by' would show it)")
    # benefit: someone who put the account on another party's record is themselves paid into that account
    severity = Severity(contradiction=0.5, benefit=any(ctx.resolve(f) in keys for f, _ in acted))
    if severity.benefit:
        text += "; the person who put it there is also paid into the same account"
    return ctx.mismatch("payee_account_held_by_other", facts + [f for f, _ in acted], text + ".", severity,
                        [HOUSEHOLD, NOT_ARRANGED, MISSING],
                        context=[(k, "payee") for k in keys if ctx.person_name(k)], counterparties=[account, *keys])


def _household_contact(ctx: Context, payee: str, holder_name: str):
    """A household contact listed for the payee whose name is exactly the holder's."""
    for f in ctx.by_kind.get("household_contact", []):
        if f.subject_name and normalise(f.subject_name) == normalise(holder_name) and (
                f.counterparty == payee or payee in ctx.doc_subjects(f.document_id)):
            return f
    return None


def _holder_mismatch(ctx: Context, account: str, key: str, name: str | None, facts: list, group: list,
                     others: list[str] = ()) -> Mismatch:
    h = group[0]
    payee_is_person = bool(ctx.person_name(key))
    payee = _who(ctx, key, name)
    problem = next((p for g in group if (p := ctx.link_problem(g.fact))), None)
    innocent = [NOT_ARRANGED, MISSING]
    severity = Severity(contradiction=0.6)
    contact = _household_contact(ctx, key, h.name) if payee_is_person else None
    if h.pid:
        holder = ctx.describe(h.pid)
        by_name = any(ctx.by_name_only(g.fact) for g in group)
        what = "an employee, linked to the staff list by name only" if by_name else "an employee"
        if by_name:
            innocent.append(SAME_NAME)
            severity.adjust -= 0.05
    elif contact is not None:
        holder, what = h.name, f"listed as the payee's household contact ({contact.value or 'relationship not stated'})"
    elif problem:
        holder, what = h.name, problem
        innocent.append(SAME_NAME)
    else:
        holder, what = h.name, "a name not on the staff list"
    cited = facts + [g.fact for g in group]
    text = f"Account {account} is on file or paid for {payee}, but the bank details on file name {holder} ({what}) as the account holder"
    if payee_is_person:
        innocent.insert(0, HOUSEHOLD)
        homes = ctx.address_facts_of(key)
        address = next((g.address_fact for g in group if g.address_fact), None)
        home = next((a for a in homes if address and normalise(a.value) == normalise(address.value)), None)
        if home:
            text += f", at the payee's own home address ({address.value}), which points to a shared household"
            severity.adjust -= 0.2
            cited += [address, home]
        elif contact is not None:
            severity.adjust -= 0.2
            cited.append(contact)
    if others:
        text += f"; the same account is also on file or paid for {', '.join(others)}"
        severity.contradiction = 0.8  # one account for several parties
    own, own_facts, own_entry = _own_account_note(ctx, account, h.pid)
    if own:
        text += f"; {own}"
        severity.adjust -= 0.15
        cited += own_facts
    acted = arrangers(ctx, key, account)
    if acted:
        text += "; the documents show who put the account there: " + "; ".join(dict.fromkeys(t for _, t in acted))
        cited += [f for f, _ in acted]
        severity.benefit = bool(h.pid) and any(ctx.resolve(f) == h.pid for f, _ in acted)
    else:
        text += (f"; who put {account} on {name or 'the payee'}'s record is not shown by the documents held "
                 f"(a bank-detail change history row or a payee setup 'entered by' for the account would show it)")
    around = record_context(ctx, key) if payee_is_person else []
    if around:
        text += "; also on the payee's record (context, not shown arranging the account): " + "; ".join(t for _, t in around)
    context = [(key, "payee")] if payee_is_person else []
    if h.pid:
        context += [(h.pid, g.fact.kind) for g in group]
    return ctx.mismatch("payee_account_held_by_other", cited, text + ".", severity, innocent, context=context,
                        context_facts=[f for f, _ in around], names=[] if h.pid else [h.name],
                        counterparties=[account, key], entries=[own_entry])


# --- bank details changed before a payment -----------------------------------------------------


def _payment_dates(ctx: Context, account: str) -> list[date]:
    return sorted({p.day for p in ctx.payments() if p.account == account and p.day})


def _cycle(days: list[date]) -> float | None:
    """The typical gap between payments into an account; needs at least three payment dates."""
    if len(days) < 3:
        return None
    return median_or_none([(b - a).days for a, b in zip(days, days[1:])])


def _next_payment(ctx: Context, change: Change) -> Payment | None:
    later = [p for p in ctx.payments() if p.account == change.new and p.day and change.day and p.day >= change.day]
    return min(later, key=lambda p: (p.day, p.source != "document", p.source != "bank")) if later else None


def _departments(ctx: Context, changes: list[Change]) -> set[str]:
    counts = Counter()
    for c in changes:
        person = ctx.person(c.changer_pid)
        if person and c.changer_pid != c.record and person.department:
            counts[person.department] += 1
    top = max(counts.values(), default=0)
    return {d for d, n in counts.items() if n == top} if top else set()


def _allowed(ctx: Context, change: Change) -> tuple[bool | None, str | None]:
    """(True, None) when an access right of the changer's title names this change; (None, words) when the
    records hold rights for the title but none names the field (stated, never scored as a violation);
    (None, None) when there are no access-rights records for the title."""
    rights = ctx.ledger.rights() if ctx.ledger is not None else {}
    person = ctx.person(change.changer_pid)
    if not rights or person is None:
        return None, None
    field_words = words(change.field_name) - GENERIC_FIELD_WORDS
    own = change.changer_pid == change.record
    held = rights.get(normalise(person.title), [])
    for right in held:
        right_words = words(right)
        if not right_words & {"bank", "account"} or not right_words & field_words:
            continue
        if "own" in right_words and not own:
            continue
        return True, None
    listed = "; ".join(held) if held else "none"
    return None, (f"in the access rights records no right naming this field was found for a {person.title} "
                  f"(rights held: {listed})")


@crosscheck("bank_change_before_payment", needs=(("changed_by", "payee_account", "bank_account"),),
            summary="Bank details changed by someone the records do not show as allowed, before a payment.")
def bank_change_before_payment(ctx: Context) -> list[Mismatch]:
    """Bank details changed by someone unusual (own record, unrecorded, outside the usual department) before a
    payment into them. A conduct pattern: no contradiction, so capped unless the changer benefits."""
    changes = [c for c in ctx.changes() if c.new and c.day]
    found = []
    for change in changes:
        payment = _next_payment(ctx, change)
        if payment is None:
            continue
        gap = (payment.day - change.day).days
        days = _payment_dates(ctx, change.new)
        cycle = _cycle(days)
        short = cycle is not None and gap <= cycle / 4
        own = bool(change.changer_pid) and change.changer_pid == change.record
        holders = {h.pid for h in ctx.holders() if h.account == change.new and h.pid}
        held_by_self = bool(change.record) and change.record in holders
        allowed, rights_note = _allowed(ctx, change)
        person = ctx.person(change.changer_pid)
        baseline = _departments(ctx, [c for c in changes if c is not change])
        severity = Severity(benefit=bool(change.changer_pid) and not own and change.changer_pid in holders)
        if change.changer_pid is None:
            reason, severity.conduct = "the change log does not say who made it", 0.3
        elif allowed is True:
            if (own and held_by_self) or not (short or severity.benefit):
                continue
            reason, severity.conduct = f"the access rights allow a {person.title} to make it", 0.25
        elif own:
            reason, severity.conduct = "the change was made by the person on the record (own record)", 0.35
        elif baseline:
            if person and person.department not in baseline:
                reason, severity.conduct = (f"it was made from {person.department or 'an unknown department'}, while "
                                            f"the other bank-detail changes held were made from "
                                            f"{' or '.join(sorted(baseline))}"), 0.35
            elif short or severity.benefit:
                reason, severity.conduct = "the department matches the other bank-detail changes held", 0.25
            else:
                continue
        else:
            reason, severity.conduct = ("no other bank-detail changes and no access-rights records in the documents "
                                        "held show who normally makes such changes"), 0.3
        if rights_note:
            reason += f"; {rights_note}"
        if short:
            severity.conduct += 0.05
        if severity.benefit:
            reason += "; the bank details on file name the person who made the change as holder of the new account"
        if held_by_self:
            reason += "; the new account is held by that same person according to the bank details on file"
            severity.adjust -= 0.2
        who = ctx.describe(change.changer_pid) if change.changer_pid else "an unrecorded person"
        record = ctx.describe(change.record) if ctx.person_name(change.record) else change.record
        if change.old:
            what = (f"Bank details on the record of {record} were changed from {change.old} to {change.new} on "
                    f"{change.day.isoformat()} by {who}")
        else:
            what = f"Account {change.new} was set up on the record of {record} on {change.day.isoformat()} by {who}"
        timing = f"the next payment into it was on {payment.day.isoformat()}"
        timing += f" ({payment.entry})" if payment.entry else ""
        timing += f", {gap} day(s) later"
        if cycle is not None:
            timing += f" (payments into it are typically {cycle:g} days apart over {len(days)} payment dates)"
        text = f"{what}; {timing}; {reason}."
        context = [(change.record, "record_subject")] if ctx.person_name(change.record) else []
        found.append(ctx.mismatch("bank_change_before_payment", change.facts + [payment.account_fact, payment.date_fact],
                                  text, severity, [CHANGE_REQUEST, MISSING], context=context,
                                  counterparties=[change.new, change.record or ""], entries=[payment.entry]))
    return found
