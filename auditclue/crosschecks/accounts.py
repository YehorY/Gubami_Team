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
    crosscheck,
    has_word,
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
        if p.source == "account_record" or not p.payee_key or p.payee_key not in masters:
            continue
        on_file = {m.account for m in masters[p.payee_key]}
        if p.account in on_file:
            later = [c for c in ctx.changes() if c.new == p.account and c.record == p.payee_key
                     and c.day and p.day and p.day < c.day]
            if later:
                early.append((p, min(later, key=lambda c: c.day)))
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
        found.append(ctx.mismatch(
            "payee_account_vs_master", facts, text + ".", 0.6 + (0.15 if keyed else 0.0), [TYPO, MISSING, REVERSED],
            context=[(key, "payee")] if ctx.person_name(key) else [], counterparties=[account, key],
            entries=[p.entry for p in payments]))
    for p, change in early:
        who = ctx.describe(change.changer_pid) if change.changer_pid else "an unrecorded person"
        text = (f"{_who(ctx, p.payee_key, p.payee_name)} was paid into account {p.account} on {p.day.isoformat()}, "
                f"but the record was changed to {p.account} only on {change.day.isoformat()} (by {who}): the payment "
                f"went to the account before it was on file.")
        found.append(ctx.mismatch(
            "payee_account_vs_master", [p.account_fact, p.date_fact, *change.facts], text, 0.65,
            [CHANGE_REQUEST, MISSING, REVERSED], context=[(p.payee_key, "payee")] if ctx.person_name(p.payee_key) else [],
            counterparties=[p.account, p.payee_key], entries=[p.entry]))
    return found


# --- payee account held by someone else -------------------------------------------------------


def arrangers(ctx: Context, payee: str, account: str) -> list[tuple[object, str]]:
    """Facts showing who acted on the payee's record for this payment: (fact, plain words)."""
    found = []
    for c in ctx.changes():
        if c.record == payee and account in (c.new, c.old):
            for f in c.facts:
                if f.kind == "changed_by":
                    found.append((f, f"{c.changer_name} changed {c.field_name or 'the bank details'} to {c.new} "
                                     f"on {c.day.isoformat() if c.day else '?'}"))
    for f in ctx.by_kind.get("changed_by", []):
        if f.counterparty == payee and has_word(f.value, ("status",)):
            old, new = _old_new_text(f.details)
            found.append((f, f"{f.subject_name} changed {f.value} from {old or '-'} to {new or '-'} "
                             f"on {f.date or '?'}"))
    for f in _account_doc_facts(ctx, account, "entered_by"):
        found.append((f, f"{f.subject_name} keyed the account by hand"))
    for f in hr_approvals(ctx, payee):
        action = hr_action_name(ctx, f.details)
        found.append((f, f"{f.subject_name} approved the HR action {action} on {f.date or '?'}"))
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


def _own_account_note(ctx: Context, account: str, holder_pid: str | None) -> tuple[str | None, list]:
    """The account's first payment, when the ledger memo names the holder's employee number."""
    person = ctx.person(holder_pid)
    if ctx.ledger is None or person is None or not person.employee_no:
        return None, []
    for p in ctx.payments():
        if p.source == "account_record" and p.account == account and p.entry:
            row = ctx.ledger.entry(p.entry)
            if row and re.search(rf"(^|\D){re.escape(person.employee_no)}(\D|$)", row.get("memo") or ""):
                return (f"the account's first payment ({p.entry} on {p.day.isoformat()}, ledger memo "
                        f"'{row['memo']}') names the holder's employee number {person.employee_no}, so it appears to "
                        f"be the holder's own long-standing account"), [p.date_fact]
    return None, []


def _same_party(ctx: Context, holder_pid: str | None, holder_name: str, key: str, names: set[str]) -> bool:
    if holder_pid and ctx.person_name(key):
        return holder_pid == key
    if holder_pid:  # an employee holds an account claimed for a non-employee party
        return False
    return normalise(holder_name) in names


@crosscheck("payee_account_held_by_other",
            needs=(("account_holder", "payee_name"), ("payee_account", "bank_account")),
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
        for key, facts in by_key.items():
            for group in groups.values():
                h = group[0]
                if _same_party(ctx, h.pid, h.name, key, claim_names[key]):
                    continue
                found.append(_holder_mismatch(ctx, account, key, display.get(key), facts, group))
        if not groups and len(by_key) > 1 and not _all_same_party(list(by_key), claim_names):
            found.append(_shared_mismatch(ctx, account, by_key, display))
    return found


def _all_same_party(keys: list[str], claim_names: dict[str, set[str]]) -> bool:
    first = keys[0]
    return all(k == first or (claim_names[k] & claim_names[first]) for k in keys[1:])


def _shared_mismatch(ctx: Context, account: str, by_key: dict, display: dict) -> Mismatch:
    keys = list(by_key)
    facts = [f for k in keys for f in by_key[k]]
    acted = [pair for k in keys if ctx.person_name(k) for pair in arrangers(ctx, k, account)]
    names = " and ".join(_who(ctx, k, display.get(k)) for k in keys)
    text = f"Account {account} is on file or paid for {names}, and no bank details on file say who holds it"
    text += ("; " + "; ".join(t for _, t in acted)) if acted else (
        "; who put it on these records is not shown by the documents held (bank-detail change history or a payee "
        "setup 'entered by' would show it)")
    return ctx.mismatch("payee_account_held_by_other", facts + [f for f, _ in acted], text + ".", 0.5,
                        [HOUSEHOLD, NOT_ARRANGED, MISSING],
                        context=[(k, "payee") for k in keys if ctx.person_name(k)], counterparties=[account, *keys])


def _holder_mismatch(ctx: Context, account: str, key: str, name: str | None, facts: list, group: list) -> Mismatch:
    h = group[0]
    payee_is_person = bool(ctx.person_name(key))
    payee = _who(ctx, key, name)
    problem = next((p for g in group if (p := ctx.link_problem(g.fact))), None)
    innocent = [NOT_ARRANGED, MISSING]
    if h.pid:
        holder = ctx.describe(h.pid)
        by_name = any(ctx.by_name_only(g.fact) for g in group)
        what = "an employee, linked to the staff list by name only" if by_name else "an employee"
        if by_name:
            innocent.append(SAME_NAME)
        severity = 0.55
    elif problem:
        holder, what, severity = h.name, problem, 0.45
        innocent.append(SAME_NAME)
    else:
        holder, what = h.name, "a name not on the staff list"
        severity = 0.5 if payee_is_person else 0.4
    cited = facts + [g.fact for g in group]
    text = f"Account {account} is on file or paid for {payee}, but the bank details on file name {holder} ({what}) as the account holder"
    if payee_is_person:
        innocent.insert(0, HOUSEHOLD)
        homes = ctx.address_facts_of(key)
        address = next((g.address_fact for g in group if g.address_fact), None)
        home = next((a for a in homes if address and normalise(a.value) == normalise(address.value)), None)
        if home:
            text += f", at the payee's own home address ({address.value}), which points to a shared household"
            severity -= 0.2
            cited += [address, home]
    own, own_facts = _own_account_note(ctx, account, h.pid)
    if own:
        text += f"; {own}"
        severity -= 0.15
        cited += own_facts
    acted = arrangers(ctx, key, account) if payee_is_person else []
    acted += [(f, f"{f.subject_name} keyed the account by hand") for f in _account_doc_facts(ctx, account, "entered_by")
              if not payee_is_person]
    if acted:
        text += "; the documents show: " + "; ".join(t for _, t in acted)
        cited += [f for f, _ in acted]
    else:
        text += (f"; who put {account} on {name or 'the payee'}'s record is not shown by the documents held "
                 f"(a bank-detail change history row or a payee setup 'entered by' for the account would show it)")
    context = [(key, "payee")] if payee_is_person else []
    if h.pid:
        context += [(h.pid, g.fact.kind) for g in group]
    return ctx.mismatch("payee_account_held_by_other", cited, text + ".", severity, innocent, context=context,
                        names=[] if h.pid else [h.name], counterparties=[account, key])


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


def _allowed(ctx: Context, change: Change) -> bool | None:
    """Do the access-rights records allow the changer's title to make this change? None if no records."""
    rights = ctx.ledger.rights() if ctx.ledger is not None else {}
    person = ctx.person(change.changer_pid)
    if not rights or person is None:
        return None
    words = {w for w in re.split(r"[^a-z]+", (change.field_name or "").casefold()) if w} - GENERIC_FIELD_WORDS
    own = change.changer_pid == change.record
    for right in rights.get(normalise(person.title), []):
        low = right.casefold()
        if not has_word(low, ("bank", "account")) or not any(w in low for w in words):
            continue
        if "own" in low.split() and not own:
            continue
        return True
    return False


@crosscheck("bank_change_before_payment", needs=(("changed_by", "payee_account", "bank_account"),),
            summary="Bank details changed by someone the records do not show as allowed, before a payment.")
def bank_change_before_payment(ctx: Context) -> list[Mismatch]:
    """Bank details changed by someone unusual (own record, no access right, unrecorded) before a payment into them."""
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
        held_by_self = bool(change.record) and any(h.account == change.new and h.pid == change.record
                                                   for h in ctx.holders())
        allowed = _allowed(ctx, change)
        person = ctx.person(change.changer_pid)
        baseline = _departments(ctx, [c for c in changes if c is not change])
        if change.changer_pid is None:
            reason, severity = "the change log does not say who made it", 0.35
        elif allowed is True:
            if (own and held_by_self) or not short:
                continue
            reason, severity = f"the access rights allow a {person.title} to make it", 0.3
        elif allowed is False:
            reason, severity = (f"the access rights records give the title {person.title} no right to change "
                                f"{change.field_name or 'these details'}"), 0.6
        elif own:
            reason, severity = "the change was made by the person on the record (own record)", 0.5
        elif baseline:
            if person and person.department not in baseline:
                reason, severity = (f"it was made from {person.department or 'an unknown department'}, while the other "
                                    f"bank-detail changes held were made from {' or '.join(sorted(baseline))}"), 0.5
            elif short:
                reason, severity = "the department matches the other bank-detail changes held", 0.3
            else:
                continue
        else:
            reason, severity = ("no other bank-detail changes and no access-rights records in the documents held show "
                                "who normally makes such changes"), 0.35
        if short:
            severity += 0.15
        if held_by_self:
            reason += "; the new account is held by that same person according to the bank details on file"
            severity -= 0.2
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
