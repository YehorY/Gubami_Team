"""Account cross-checks: where money went against whose account the records say it is."""

from collections import Counter, defaultdict
from datetime import date

from auditclue.crosschecks.base import (
    DELEGATION,
    MISSING,
    REVERSED,
    TYPO,
    Change,
    Mismatch,
    Payment,
    crosscheck,
    median_or_none,
)
from auditclue.crosschecks.context import Context
from auditclue.people import normalise


def _who(ctx: Context, key: str | None, name: str | None) -> str:
    if key and ctx.person_name(key):
        return ctx.describe(key)
    if key and not key.startswith("name:"):
        return f"{name} ({key})" if name else key
    return name or "an unnamed payee"


def _paid_before_change(ctx: Context, payment: Payment) -> bool:
    """The account was the payee's account at the time: a later recorded change replaced it."""
    return any(c.old == payment.account and c.day and payment.day and payment.day <= c.day
               and (c.record in (None, payment.payee_key)) for c in ctx.changes())


def _entered_by(ctx: Context, account: str) -> list:
    doc = ctx.account_docs().get(account)
    return [f for f in ctx.by_doc.get(doc, []) if f.kind == "entered_by"] if doc else []


@crosscheck("payee_account_vs_master", needs=(("payee_account", "bank_counterparty"), ("bank_account",)),
            summary="The account a payment went to is not an account on file for that payee.")
def payee_account_vs_master(ctx: Context) -> list[Mismatch]:
    """The account a payment went to is not an account on file for that payee."""
    masters = ctx.masters_by_key()
    grouped: dict[tuple[str, str], list[Payment]] = defaultdict(list)
    for p in ctx.payments():
        if p.source == "account_record" or not p.payee_key or p.payee_key not in masters:
            continue
        if p.account in {m.account for m in masters[p.payee_key]} or _paid_before_change(ctx, p):
            continue
        grouped[(p.payee_key, p.account)].append(p)
    found = []
    for (key, account), payments in grouped.items():
        on_file = masters[key]
        keyed = _entered_by(ctx, account)
        facts = [f for p in payments for f in p.facts if f.kind in ("payee_account", "bank_account", "amount",
                                                                     "bank_counterparty")]
        facts += [m.fact for m in on_file] + keyed
        listed = ", ".join(sorted({m.account for m in on_file}))
        days = sorted({p.day.isoformat() for p in payments if p.day})
        who = _who(ctx, key, payments[0].payee_name)
        text = (f"Payment{'s' if len(payments) > 1 else ''} to {who}"
                f"{' on ' + ', '.join(days) if days else ''} went to account {account}, but the payee's "
                f"{'record' if len(on_file) == 1 else 'records'} on file list{'s' if len(on_file) == 1 else ''} "
                f"{listed}")
        if keyed:
            text += f"; the account was keyed by hand by {', '.join(f.subject_name or '?' for f in keyed)}"
        found.append(ctx.mismatch(
            "payee_account_vs_master", facts, text + ".", 0.6 + (0.15 if keyed else 0.0),
            [TYPO, MISSING, REVERSED], persons=[(key, "payee")] if ctx.person_name(key) else [],
            counterparties=[account, key]))
    return found


def _same_party(ctx: Context, holder_pid: str | None, holder_name: str, key: str, names: set[str]) -> bool:
    if holder_pid and ctx.person_name(key):
        return holder_pid == key
    if holder_pid:  # an employee holds an account claimed for a non-employee party
        return False
    return normalise(holder_name) in names


@crosscheck("payee_account_held_by_other",
            needs=(("account_holder", "payee_name"), ("payee_account", "bank_account")),
            summary="The holder of the account a payee is paid into is someone else, or another party uses it.")
def payee_account_held_by_other(ctx: Context) -> list[Mismatch]:
    """The holder of the account a payee is paid into is someone else (often another employee)."""
    claims: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))  # account -> key -> facts
    claim_names: dict[str, set[str]] = defaultdict(set)
    display: dict[str, str] = {}  # key -> a name as written
    for p in ctx.payments():
        if p.source != "account_record" and p.payee_key:
            claims[p.account][p.payee_key] += [f for f in p.facts if f.kind != "amount"]
            if p.payee_name:
                claim_names[p.payee_key].add(normalise(p.payee_name))
                display.setdefault(p.payee_key, p.payee_name)
    for m in ctx.master_accounts():
        claims[m.account][m.key].append(m.fact)
    for key in list(claim_names) + [k for c in claims.values() for k in c]:
        if ctx.person_name(key):
            claim_names[key].add(normalise(ctx.person_name(key)))
    for name, key in ctx.party_names().items():
        claim_names[key].add(name)

    holders_by_account: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for h in ctx.holders():  # one group per holder identity (account holder and payee name often agree)
        holders_by_account[h.account][h.pid or normalise(h.name)].append(h)

    found = []
    for account, by_key in claims.items():
        for key, facts in by_key.items():
            for group in holders_by_account.get(account, {}).values():
                h = group[0]
                if _same_party(ctx, h.pid, h.name, key, claim_names[key]):
                    continue
                found.append(_holder_mismatch(ctx, account, key, display.get(key), facts, group))
        employees = [k for k in by_key if ctx.person_name(k)]
        if len(by_key) > 1 and not _all_same_party(ctx, list(by_key), claim_names):
            keys = list(by_key)
            facts = [f for k in keys for f in by_key[k]]
            names = " and ".join(_who(ctx, k, display.get(k)) for k in keys)
            found.append(ctx.mismatch(
                "payee_account_held_by_other", facts,
                f"Account {account} is used for {names}: one account on file or paid for more than one party.",
                0.9 if employees else 0.7, [TYPO, MISSING, REVERSED],
                persons=[(k, "account_on_file") for k in employees], counterparties=[account, *keys]))
    return found


def _all_same_party(ctx: Context, keys: list[str], claim_names: dict[str, set[str]]) -> bool:
    """Different keys for one party (a supplier ID and its exact name) are not different parties."""
    first = keys[0]
    return all(k == first or (claim_names[k] & claim_names[first]) for k in keys[1:])


def _holder_mismatch(ctx: Context, account: str, key: str, name: str | None, facts: list, group: list) -> Mismatch:
    h = group[0]
    address = next((g.address for g in group if g.address), None)
    payee_is_person = bool(ctx.person_name(key))
    payee = _who(ctx, key, name)
    holder = ctx.describe(h.pid) if h.pid else h.name
    same_home = payee_is_person and address and normalise(address) in ctx.addresses_of(key)
    if h.pid:
        severity = 0.9
        what = "an employee"
    else:
        severity = 0.6 if payee_is_person else 0.45
        what = "a name not on the staff list"
    text = (f"Account {account} is on file or paid for {payee}, but the bank details name {holder} "
            f"({what}) as the account holder")
    if same_home:
        text += f", at the payee's home address ({address})"
        severity += 0.05
    persons = [(key, "payee")] if payee_is_person else []
    if h.pid:
        for g in group:
            persons.append((h.pid, g.fact.kind))
    return ctx.mismatch("payee_account_held_by_other", facts + [g.fact for g in group], text + ".", severity,
                        [TYPO, MISSING, REVERSED], persons=persons, names=[] if h.pid else [h.name],
                        counterparties=[account, key])


# --- bank details changed shortly before a payment -------------------------------------------


def _cycle(ctx: Context) -> tuple[dict[str, float], float | None]:
    """Typical days between payments into each account, and the median over accounts (data-derived)."""
    days: dict[str, set[date]] = defaultdict(set)
    for p in ctx.payments():
        if p.day:
            days[p.account].add(p.day)
    per_account = {}
    for account, seen in days.items():
        ordered = sorted(seen)
        gaps = [(b - a).days for a, b in zip(ordered, ordered[1:])]
        if gaps:
            per_account[account] = median_or_none(gaps)
    return per_account, median_or_none(list(per_account.values()))


def _next_payment(ctx: Context, change: Change) -> Payment | None:
    later = [p for p in ctx.payments() if p.account == change.new and p.day and change.day and p.day >= change.day]
    return min(later, key=lambda p: (p.day, p.source != "document", p.source != "bank")) if later else None


def _usual_departments(ctx: Context, changes: list[Change]) -> set[str]:
    """Departments that most often change bank details on someone else's record (data-derived)."""
    counts = Counter()
    for c in changes:
        if c.changer_pid and c.changer_pid != c.record and ctx.people is not None:
            person = ctx.people.by_id(c.changer_pid)
            if person and person.department:
                counts[person.department] += 1
    if not counts:
        return set()
    top = max(counts.values())
    return {d for d, n in counts.items() if n == top}


@crosscheck("bank_change_before_payment", needs=(("changed_by", "payee_account", "bank_account"),),
            summary="Bank details changed by an unusual person, or shortly before the next payment.")
def bank_change_before_payment(ctx: Context) -> list[Mismatch]:
    """Bank details changed by someone unusual (self, other department, unrecorded) or just before a payment."""
    changes = [c for c in ctx.changes() if c.new and c.day]
    if not changes:
        return []
    usual = _usual_departments(ctx, changes)
    per_account, overall = _cycle(ctx)
    pairs = [(c, p) for c in changes if (p := _next_payment(ctx, c))]
    gaps = [(p.day - c.day).days for c, p in pairs]
    fallback = overall if overall is not None else median_or_none(gaps)
    found = []
    for change, payment in pairs:
        gap = (payment.day - change.day).days
        window = per_account.get(change.new, fallback)
        short = window is not None and gap <= window
        department = None
        if change.changer_pid and ctx.people is not None and ctx.people.by_id(change.changer_pid):
            department = ctx.people.by_id(change.changer_pid).department
        own = bool(change.changer_pid) and change.changer_pid == change.record
        if change.changer_pid is None:
            reason, severity = "the change log does not say who made it", 0.35
        elif own:
            reason, severity = "the change was made by the person on the record (own record)", 0.65
        elif usual and department not in usual:
            reason, severity = (f"it was made from {department or 'an unknown department'}, not "
                                f"{' or '.join(sorted(usual))} where such changes are usually made"), 0.55
        elif short:
            reason, severity = "it was made by the department that usually does so", 0.25
        else:
            continue  # usual department, long before the payment: routine
        if short:
            severity += 0.15
        if change.record and any(h.account == change.new and h.pid == change.record for h in ctx.holders()):
            reason += "; the new account is held by that same person according to the bank details on file"
            severity -= 0.3
        who = ctx.describe(change.changer_pid) if change.changer_pid else "an unrecorded person"
        record = ctx.describe(change.record) if change.record and ctx.person_name(change.record) else change.record
        timing = (f"{gap} day(s) before the next payment into it on {payment.day.isoformat()}"
                  + (f" (payments into it are typically {window:g} days apart)" if window is not None else ""))
        text = (f"Bank details on the record of {record} were changed to {change.new} on {change.day.isoformat()} "
                f"by {who}, {timing}; {reason}.")
        facts = change.facts + [f for f in payment.facts if f.kind not in ("amount",)]
        persons = [(change.changer_pid, "changed_by")] if change.changer_pid else []
        if change.record and ctx.person_name(change.record):
            persons.append((change.record, "record_subject"))
        found.append(ctx.mismatch("bank_change_before_payment", facts, text, severity, [DELEGATION, MISSING, REVERSED],
                                  persons=persons, counterparties=[change.new, change.record or ""]))
    return found
