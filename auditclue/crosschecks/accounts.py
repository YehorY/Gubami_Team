"""Account cross-checks: where money went against whose account the records say it is, and who changed it.

Candidates are the people the documents show acting (changed, keyed, approved); the payee and the account
holder are context. When the documents held do not show who arranged something, the description says so
and names the document kind that would show it.
"""

import re
from collections import Counter, defaultdict
from datetime import date

from auditclue.crosschecks.base import (
    BANK_TOPIC,
    fact_date,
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
    quoted,
    row_key,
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
        acting = {ctx.resolve(f) for f in keyed + actors} - {None}
        personal = {pid: {"benefit": pid in holders} for pid in acting}
        severity = Severity(contradiction=0.7)
        found.append(ctx.mismatch(
            "payee_account_vs_master", facts, text + ".", severity, [TYPO, MISSING, REVERSED],
            context=[(key, "payee")] if ctx.person_name(key) else [], counterparties=[account, key],
            entries=[p.entry for p in payments], person_components=personal))
    for p, change in early:
        who = ctx.describe(change.changer_pid) if change.changer_pid else "an unrecorded person"
        text = (f"{_who(ctx, p.payee_key, p.payee_name)} was paid into account {p.account} on {p.day.isoformat()}, "
                f"but the record was changed to {p.account} only on {change.day.isoformat()} (by {who}): the payment "
                f"went to the account before it was on file.")
        holders = {h.pid for h in ctx.holders() if h.account == p.account and h.pid}
        personal = {change.changer_pid: {"benefit": change.changer_pid in holders}} if change.changer_pid else {}
        severity = Severity(contradiction=0.7)
        found.append(ctx.mismatch(
            "payee_account_vs_master", [p.account_fact, p.date_fact, *change.facts], text, severity,
            [CHANGE_REQUEST, MISSING, REVERSED], context=[(p.payee_key, "payee")] if ctx.person_name(p.payee_key) else [],
            counterparties=[p.account, p.payee_key], entries=[p.entry], person_components=personal))
    return found


# --- payee account held by someone else -------------------------------------------------------


def _named_person(ctx: Context, text: str | None) -> str | None:
    """A staff member a text names: by written ID, else by exactly one full staff name in the text."""
    if not text:
        return None
    for m in re.finditer(r"\bp-\d+\b", text):
        if ctx.person_name(m.group(0)):
            return m.group(0)
    if ctx.people is None:
        return None
    low = normalise(text)
    hits = {p.person_id for p in ctx.people.persons()
            if re.search(r"(^|[^a-z])" + re.escape(normalise(p.name)) + r"($|[^a-z])", low)}
    return hits.pop() if len(hits) == 1 else None


REQUEST_SPAN = re.compile(r"(?:request(?:ed)?\s+(?:of|by)|(?:on\s+)?behalf\s+of)\s+([^;,]+)", re.I)
BANK_STRICT = re.compile(r"\b(bank|remittance|new account|account details|account number)\b", re.I)


def _typed_requester(ctx: Context, fact) -> str | None:
    """A staff member a row names directly after 'request of/by' or 'behalf of' (typed by someone else)."""
    texts = list(fact.details.values()) + [_old_new_text(fact.details)[1]]
    for value in texts:
        for m in REQUEST_SPAN.finditer(value or ""):
            pid = _named_person(ctx, m.group(1))
            if pid and pid != ctx.resolve(fact):
                return pid
    return None


def _own_request(ctx: Context, fact, account: str, party_words: list[str]):
    """A message by someone else to the person who entered the change, shortly before it, asking about THIS
    change: it names the account, or names the party together with its bank details."""
    clerk, day = ctx.resolve(fact), fact_date(fact)
    if not clerk or not day:
        return None, None
    window = max(ctx.reply_window(), 14.0)
    for f in ctx.by_kind.get("sent_message", []) + ctx.by_kind.get("statement", []):
        sender, sent = ctx.resolve(f), fact_date(f)
        text = f"{f.value or ''} {f.quote or ''}"
        if not sender or sender == clerk or ctx._addressee(f) != clerk or not sent or not (0 <= (day - sent).days <= window):
            continue
        names_party = any(w and w.casefold() in text.casefold() for w in party_words)
        if account in text or (names_party and BANK_STRICT.search(text)):
            return sender, f
    return None, None


def arrangers(ctx: Context, payee: str, account: str, party_words: list[str] = ()) -> tuple[list[tuple], list[tuple]]:
    """Who the documents show put THIS account on the payee's record or on the payment:
    ([(fact, plain words, person ID, inferred, payee key)], [(person ID, role, fact)] context).

    The person who entered a bank-detail change row (or keyed the account on a payee setup) is always a
    candidate. Someone who asked for it by their own message to that person, shortly before, about this change
    joins as a second candidate ('requested_change'). A name typed into the row by someone else ('at request of
    X') is context only ('named_as_requester'): no benefit, no knowledge. Only when no change row for the account
    is held does the creator of the record that carries the account count, as an inference; a requester named
    in the creation row is again context only."""
    found, context = [], []
    words_for_party = list(party_words) + [payee]
    rows = [c for c in ctx.changes() if c.record == payee and c.new == account]
    for c in rows:
        for f in c.facts:
            if f.kind != "changed_by":
                continue
            when = c.day.isoformat() if c.day else "?"
            text = f"{c.changer_name} changed {c.field_name or 'the bank details'} to {c.new} on {when}"
            typed = _typed_requester(ctx, f)
            if typed:
                text += (f" ({ctx.person_name(typed)} is named by {c.changer_name} as requester, not confirmed by any "
                         f"document of their own)")
                context.append((typed, "named_as_requester", f))
            found.append((f, text, ctx.resolve(f), False, payee))
            sender, message = _own_request(ctx, f, account, words_for_party)
            if sender:
                found.append((message, f"{ctx.person_name(sender)} asked {c.changer_name} for it by message on "
                                       f"{message.date}: {quoted(message)}", sender, False, payee))
    for f in _account_doc_facts(ctx, account, "entered_by"):
        found.append((f, f"{f.subject_name} keyed the account by hand", ctx.resolve(f), False, payee))
    if not rows and account in {m.account for m in ctx.masters_by_key().get(payee, [])}:
        for f in ctx.by_kind.get("changed_by", []):
            _, new = _old_new_text(f.details)
            if f.counterparty != payee or "created" not in words(new) or not ctx.resolve(f):
                continue
            record = ctx.person_name(payee) or payee
            text = (f"{f.subject_name} created the record of {record}, which carries the account, on {f.date or '?'} "
                    f"(inferred: no change row putting the account there is held, so the record's creator is taken "
                    f"to have entered it)")
            typed = _typed_requester(ctx, f)
            if typed:
                text += (f"; {ctx.person_name(typed)} is named by {f.subject_name} as requester, not confirmed by any "
                         f"document of their own")
                context.append((typed, "named_as_requester", f))
            found.append((f, text, ctx.resolve(f), True, payee))
    return found, context


def _home(ctx: Context, pid: str) -> set[str]:
    return {normalise(a.value) for a in ctx.address_facts_of(pid) if not a.details}


def _household_link(ctx: Context, pid: str, key: str) -> str | None:
    """How held personnel files link two people as one household: 'contact' (listed contact name, either way)
    or 'address' (the same full home address, street and town); None when they show no link."""
    other = ctx.person_name(key)
    if not other:
        return None
    for a, b in ((pid, key), (key, pid)):
        names = {normalise(f.subject_name) for f in ctx.by_kind.get("household_contact", [])
                 if f.subject_name and (f.counterparty == a or a in ctx.doc_subjects(f.document_id))}
        if normalise(ctx.person_name(b) or "") in names:
            return "contact"
    if _home(ctx, pid) & _home(ctx, key):
        return "address"
    return None


def _owns_party(ctx: Context, pid: str, key: str, labels: dict | None) -> object:
    """A held registry fact naming the arranger as owner/director of the party the record belongs to."""
    names = {n for n, k in ctx.party_names().items() if k == key}
    if labels and labels.get(key):
        names.add(normalise(labels[key]))
    for f in ctx.by_kind.get("owner_of", []) + ctx.by_kind.get("director", []):
        if ctx.resolve(f) == pid and normalise(f.counterparty or "") in names:
            return f
    return None


def _another_party(ctx: Context, pid: str, key: str) -> bool:
    """The record the account was put on belongs to someone else than the arranger and their household."""
    return key != pid and not _household_link(ctx, pid, key)


def _arranger_benefit(ctx: Context, pid: str, account: str, holder_name: str | None, holder_address,
                      holder_pid: str | None) -> tuple[list[str], list, list]:
    """Why the account is the arranger's own or household's, with the facts that show it: the holder is the
    arranger, is listed in the arranger's household, lives at the arranger's home address, or the account is the
    arranger's own current or former account. Returns (texts, cited facts, context facts)."""
    name = ctx.person_name(pid) or pid
    texts, cited, around = [], [], []
    if holder_pid and holder_pid == pid:
        texts.append(f"the bank details name {name} as the holder")
    if holder_name:
        for f in ctx.by_kind.get("household_contact", []):
            if f.subject_name and normalise(f.subject_name) == normalise(holder_name) and (
                    f.counterparty == pid or pid in ctx.doc_subjects(f.document_id)):
                texts.append(f"the holder {holder_name} is listed as {f.value or 'household contact'} in the "
                             f"personnel file of {name}")
                cited += [f] + [g for g in ctx.doc_facts(f.document_id) if g.kind == "address" and g.details
                                and row_key(g) == row_key(f)]
    if holder_address is not None:
        home = next((a for a in ctx.address_facts_of(pid)
                     if normalise(a.value) == normalise(holder_address.value)), None)
        if home is not None:
            texts.append(f"the holder address {holder_address.value} is {name}'s home address")
            cited += [holder_address, home]
    if account in {m.account for m in ctx.masters_by_key().get(pid, [])}:
        texts.append(f"{account} is on {name}'s own record")
    for c in ctx.changes():
        if c.record == pid and c.old == account and c.day:
            texts.append(f"{account} is {name}'s former payroll account ({name}'s record was changed from it on "
                         f"{c.day.isoformat()} by {c.changer_name or 'an unrecorded person'})")
            around += c.facts
    own_pay = [p for p in ctx.payments() if p.payee_pid == pid and p.account == account and p.day]
    if own_pay:
        texts.append(f"{name} was paid into this account ({', '.join(sorted({p.day.isoformat() for p in own_pay}))})")
        around += [p.account_fact for p in own_pay if p.account_fact]
    return list(dict.fromkeys(texts)), cited, around


def _instructions(ctx: Context, pid: str, party_words: list[str]) -> list:
    """Messages or statements by the person telling others to use the account for these parties (verbatim)."""
    cited, seen = [], set()
    for f in ctx.by_kind.get("sent_message", []) + ctx.by_kind.get("statement", []):
        text = f"{f.value or ''} {f.quote or ''}"
        message = (f.document_id, f.locator.replace(" body", ""))
        if (ctx.resolve(f) == pid and message not in seen and BANK_TOPIC.search(text)
                and any(w and w.casefold() in text.casefold() for w in party_words)):
            seen.add(message)
            cited.append(f)
    return sorted(cited, key=lambda f: (f.date or "", f.locator))


def _score_arrangers(ctx: Context, acted, account, holder_name, holder_address, holder_pid, party_words,
                     labels: dict | None = None):
    """Benefit and knowledge per arranger, only when money owed to ANOTHER party went to the arranger's own,
    household or former account; then knowledge is inherent in that arrangement (plus any verbatim instruction to
    use the account). A clerk with no such link gets neither, whatever they wrote.
    Returns (person components, texts, cited facts, context facts)."""
    components, texts, cited, around = {}, [], [], []
    for _, _, pid, _, key in acted:
        if not pid or pid in components and components[pid]["benefit"]:
            continue
        components.setdefault(pid, {"benefit": False, "knowledge": False})
        if key == pid:
            continue  # own pay or own reimbursements to one's own, joint or partner's account: ordinary banking
        link = _household_link(ctx, pid, key)
        if link == "address":
            texts.append(f"{ctx.person_name(pid)} and {ctx.person_name(key)} have the same address: household or "
                         f"fabricated record - the personnel file and time records decide")
        if link:
            continue  # a household member's pay to their own or a household account
        owned = _owns_party(ctx, pid, key, labels)
        if owned is not None:
            texts.append(f"the registry names {ctx.person_name(pid)} as {owned.kind.replace('_of', '')} of "
                         f"{owned.counterparty}, so the money went to their own firm: see the ownership and disclosure "
                         f"check (registry_owner_is_employee) rather than routing")
            cited.append(owned)
            continue
        b_texts, b_cited, b_around = _arranger_benefit(ctx, pid, account, holder_name, holder_address, holder_pid)
        if not b_texts:
            continue
        name = ctx.person_name(pid) or pid
        said = _instructions(ctx, pid, party_words + [key])
        components[pid] = {"benefit": True, "knowledge": True}
        texts += b_texts
        owed = (labels or {}).get(key) or ctx.person_name(key) or key
        texts.append(f"so money owed to {owed} went to an account that belongs to {name} or {name}'s household, and "
                     f"{name} arranged it; the arrangement itself shows {name} knew")
        texts += [f"on {f.date} {f.subject_name} wrote{' (' + f.value + ')' if f.kind == 'sent_message' and f.value else ''}: "
                  f"{quoted(f)}" for f in said]
        cited += b_cited + said
        around += b_around
    return components, list(dict.fromkeys(texts)), cited, around


def _acted_persons(ctx: Context, acted) -> list[tuple[str, str]]:
    """Candidates of a routing mismatch with their role: who changed, keyed, requested or (inferred) created."""
    out = []
    for f, _, pid, inferred, _ in acted:
        if not pid:
            continue
        if inferred:
            role = "created_record"
        elif f.kind == "entered_by":
            role = "entered_by"
        elif ctx.resolve(f) == pid and f.kind == "changed_by":
            role = "changed_by"
        else:
            role = "requested_change"
        out.append((pid, role))
    return out


def _not_held_note(ctx: Context, acted) -> str:
    """For arrangers without a shown link: name the document that would show one."""
    missing = []
    for _, _, pid, _, _ in acted:
        held = ctx.address_facts_of(pid) or any(f.counterparty == pid for f in ctx.by_kind.get("household_contact", []))
        if pid and not held:
            missing.append(ctx.person_name(pid) or pid)
    if not missing:
        return ""
    return ("; the personnel file of " + ", ".join(dict.fromkeys(missing)) + " (household contacts, home address) is "
            "not held, so whether the holder is linked to them is not shown")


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
    placeholders: dict[str, list] = defaultdict(list)
    for h in ctx.holders():  # one group per holder identity (account holder and payee name often agree)
        if h.placeholder:
            placeholders[h.account].append(h)
        else:
            holders_by_account[h.account][h.pid or normalise(h.name)].append(h)

    found = []
    for account, by_key in claims.items():
        groups = holders_by_account.get(account, {})
        parties = _parties(list(by_key), claim_names)
        names = [display.get(k) or ctx.person_name(k) or "" for p in parties for k in p]
        before = len(found)
        for party in parties:
            key = next((k for k in party if not k.startswith("name:")), party[0])
            facts = [f for k in party for f in by_key[k]]
            others = [_who(ctx, p[0], display.get(p[0])) for p in parties if p is not party]
            for group in groups.values():
                h = group[0]
                if any(_same_party(ctx, h.pid, h.name, k, claim_names[k]) for k in party):
                    continue
                found.append(_holder_mismatch(ctx, account, key, display.get(key) or display.get(party[0]), facts,
                                              group, others, len(parties), names))
        if not groups and len(parties) > 1:
            found.append(_shared_mismatch(ctx, account, {p[0]: [f for k in p for f in by_key[k]] for p in parties},
                                          display, placeholders.get(account, []), names))
        if len(found) == before:
            found += _former_account_mismatches(ctx, account, by_key, display, placeholders.get(account, []), names)
    return found


def _scheme_entries(ctx: Context, account: str, arranger_pids: set[str]) -> list[str]:
    """Entries of payments into the account to someone other than the arrangers (the scheme's money)."""
    return [p.entry for p in ctx.payments() if p.account == account and p.entry and p.source != "account_record"
            and p.payee_pid not in arranger_pids]


def _former_account_mismatches(ctx: Context, account: str, by_key: dict, display: dict, placeholders: list,
                               names: list[str]) -> list[Mismatch]:
    """A payee record carrying an account that a held change row shows was another person's former account."""
    found = []
    for key, facts in by_key.items():
        if not ctx.person_name(key):
            continue
        for c in ctx.changes():
            if c.old != account or not c.record or c.record == key or not ctx.person_name(c.record) or not c.day:
                continue
            acted, context_extra = arrangers(ctx, key, account, names)
            components, b_texts, b_cited, around = _score_arrangers(ctx, acted, account, None, None, None, names,
                                                                    display)
            text = (f"Account {account} is on file or paid for {_who(ctx, key, display.get(key))}, but a change row "
                    f"shows it was the payroll account of {ctx.describe(c.record)} until {c.day.isoformat()} "
                    f"(changed by {c.changer_name or 'an unrecorded person'})")
            if placeholders:
                text += f"; the holder is given as '{placeholders[0].name}', which is not a name"
            if acted:
                text += "; the documents show who put it there: " + "; ".join(dict.fromkeys(t for _, t, _, _, _ in acted))
            else:
                text += ("; who put it on this record is not shown by the documents held (bank-detail change history "
                         "or a payee setup 'entered by' would show it)")
            text += "".join(f"; {t}" for t in b_texts)
            if acted and not any(v["benefit"] for v in components.values()):
                text += _not_held_note(ctx, acted)
            context = [(key, "payee"), (c.record, "former_holder")] + [(p, r) for p, r, _ in context_extra if p]
            arranged = {pid for _, _, pid, _, _ in acted if pid}
            found.append(ctx.mismatch(
                "payee_account_held_by_other", facts + [f for f, _, _, _, _ in acted] + b_cited, text + ".",
                Severity(contradiction=0.5), [NOT_ARRANGED, HOUSEHOLD, MISSING], context=context,
                persons=_acted_persons(ctx, acted), auto_persons=False,
                context_facts=around + c.facts + [f for _, _, f in context_extra],
                names=[h.name for h in placeholders][:1], counterparties=[account, key, c.record],
                person_components=components, scheme_entries=_scheme_entries(ctx, account, arranged)))
            break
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


def _shared_mismatch(ctx: Context, account: str, by_key: dict, display: dict, placeholders: list,
                     names: list[str]) -> Mismatch:
    keys = list(by_key)
    facts = [f for k in keys for f in by_key[k]] + [h.fact for h in placeholders]
    acted, context_extra = [], []
    for k in keys:
        a, c = arrangers(ctx, k, account, names)
        acted += a
        context_extra += c
    listed = " and ".join(_who(ctx, k, display.get(k)) for k in keys)
    text = f"Account {account} is on file or paid for {listed}, and no bank details on file give its holder's name"
    if placeholders:
        text += f" (the holder is given as '{placeholders[0].name}', which is not a name)"
    components, b_texts, b_cited, around = _score_arrangers(ctx, acted, account, None, None, None, names, display)
    if acted:
        text += "; the documents show who put it there: " + "; ".join(dict.fromkeys(t for _, t, _, _, _ in acted))
    else:
        text += ("; who put it on these records is not shown by the documents held (bank-detail change history or a "
                 "payee setup 'entered by' would show it)")
    text += "".join(f"; {t}" for t in b_texts)
    if acted and not any(v["benefit"] for v in components.values()):
        text += _not_held_note(ctx, acted)
    context = [(k, "payee") for k in keys if ctx.person_name(k)] + [(p, r) for p, r, _ in context_extra if p]
    arranged = {pid for _, _, pid, _, _ in acted if pid}
    return ctx.mismatch("payee_account_held_by_other", facts + [f for f, _, _, _, _ in acted] + b_cited, text + ".",
                        Severity(contradiction=0.5), [HOUSEHOLD, NOT_ARRANGED, MISSING], context=context,
                        persons=_acted_persons(ctx, acted), auto_persons=False,
                        context_facts=around + [f for _, _, f in context_extra],
                        names=[h.name for h in placeholders][:1], counterparties=[account, *keys],
                        person_components=components, scheme_entries=_scheme_entries(ctx, account, arranged))


def _household_contact(ctx: Context, payee: str, holder_name: str):
    """A household contact listed for the payee whose name is exactly the holder's."""
    for f in ctx.by_kind.get("household_contact", []):
        if f.subject_name and normalise(f.subject_name) == normalise(holder_name) and (
                f.counterparty == payee or payee in ctx.doc_subjects(f.document_id)):
            return f
    return None


def _holder_mismatch(ctx: Context, account: str, key: str, name: str | None, facts: list, group: list,
                     others: list[str] = (), n_records: int = 1, party_names: list[str] = ()) -> Mismatch:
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
    acted, context_extra = arrangers(ctx, key, account, list(party_names))
    holder_address = next((g.address_fact for g in group if g.address_fact), None)
    components, b_texts, b_cited, around_b = _score_arrangers(ctx, acted, account, h.name, holder_address, h.pid,
                                                              list(party_names), {key: name or ctx.person_name(key)})
    if acted:
        text += "; the documents show who put the account there: " + "; ".join(dict.fromkeys(t for _, t, _, _, _ in acted))
        cited += [f for f, _, _, _, _ in acted] + b_cited
        text += "".join(f"; {t}" for t in b_texts)
        if not any(v["benefit"] for v in components.values()):
            text += _not_held_note(ctx, acted)
    else:
        text += (f"; who put {account} on {name or 'the payee'}'s record is not shown by the documents held "
                 f"(a bank-detail change history row or a payee setup 'entered by' for the account would show it)")
    around = record_context(ctx, key) if payee_is_person else []
    if around:
        text += "; also on the payee's record (context, not shown arranging the account): " + "; ".join(t for _, t in around)
    context = [(key, "payee")] if payee_is_person else []
    if h.pid:
        context += [(h.pid, g.fact.kind) for g in group]
    context += [(p, r) for p, r, _ in context_extra if p]
    return ctx.mismatch("payee_account_held_by_other", cited, text + ".", severity, innocent, context=context,
                        context_facts=[f for f, _ in around] + around_b + [f for _, _, f in context_extra],
                        names=[] if h.pid else [h.name], counterparties=[account, key], entries=[own_entry],
                        persons=_acted_persons(ctx, acted), auto_persons=False, person_components=components,
                        scheme_entries=_scheme_entries(ctx, account, {pid for _, _, pid, _, _ in acted if pid}))


# --- bank details changed before a payment -----------------------------------------------------


def _payment_dates(ctx: Context, account: str) -> list[date]:
    return sorted({p.day for p in ctx.payments() if p.account == account and p.day})


def _cycle(days: list[date]) -> float | None:
    """The typical gap between payments into an account; needs at least three payment dates."""
    if len(days) < 3:
        return None
    return median_or_none([(b - a).days for a, b in zip(days, days[1:])])


def _next_payment(ctx: Context, change: Change) -> Payment | None:
    """The next payment into the new account after the change: to the payee whose record changed when the
    documents show one, otherwise to anyone (the description then names that payee)."""
    later = [p for p in ctx.payments() if p.account == change.new and p.day and change.day and p.day >= change.day]
    own = [p for p in later if p.payee_key == change.record]
    pool = own or later
    return min(pool, key=lambda p: (p.day, p.source != "document", p.source != "bank")) if pool else None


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
        elif rights_note:
            reason, severity.conduct = "no other bank-detail changes are held to compare with", 0.3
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
        to_whom = "" if payment.payee_key == change.record else (
            f", to {_who(ctx, payment.payee_key, payment.payee_name)}" if payment.payee_key else "")
        timing = f"the next payment into it{to_whom} was on {payment.day.isoformat()}"
        timing += f" ({payment.entry})" if payment.entry else ""
        timing += f", {gap} day(s) later"
        if cycle is not None:
            timing += f" (payments into it are typically {cycle:g} days apart over {len(days)} payment dates)"
        text = f"{what}; {timing}; {reason}."
        context = [(change.record, "record_subject")] if ctx.person_name(change.record) else []
        personal = {change.changer_pid: {"benefit": severity.benefit}} if change.changer_pid else {}
        found.append(ctx.mismatch("bank_change_before_payment", change.facts + [payment.account_fact, payment.date_fact],
                                  text, severity, [CHANGE_REQUEST, MISSING], context=context,
                                  counterparties=[change.new, change.record or ""], entries=[payment.entry],
                                  person_components=personal))
    return found
