"""Party cross-checks: who requested, accepted and owns, against who the staff list and registry say they are."""

from collections import defaultdict
from datetime import date

from auditclue.crosschecks.base import (
    DECLARED,
    DECLARED_LATE,
    DELEGATION,
    MISSING,
    NOT_LATE,
    SAME_NAME,
    PAYMENT_SOURCE_WORDS,
    SIGNED_TOPIC,
    Mismatch,
    Severity,
    crosscheck,
    fact_date,
    has_word,
    quoted,
    to_date,
    words,
)
from auditclue.crosschecks.context import Context
from auditclue.people import normalise, ref_id

# --- requester accepted the goods, and stores logged nothing ----------------------------------


def _category(ctx: Context, doc: str) -> str | None:
    return next((f.value for f in ctx.doc_facts(doc) if f.kind == "field" and f.value
                 and "category" in (f.label or "").casefold()), None)


@crosscheck("requester_accepted_no_stores", needs=(("requested_by",), ("received_by",)),
            summary="The person who requested an order also accepted it, and stores logged no entry.")
def requester_accepted_no_stores(ctx: Context) -> list[Mismatch]:
    """The person who requested an order also accepted the delivery, and stores logged no entry."""
    requests = defaultdict(list)
    for f in ctx.by_kind.get("requested_by", []):
        if f.counterparty:
            requests[f.counterparty].append(f)
    receipt_docs = {f.document_id for f in ctx.by_kind.get("received_by", [])}
    found = []
    for accepted in ctx.by_kind.get("received_by", []):
        pid = ctx.resolve(accepted)
        if not pid or accepted.counterparty not in requests:
            continue
        same = [r for r in requests[accepted.counterparty] if ctx.resolve(r) == pid]
        doc = accepted.document_id
        if not same or ctx.doc_has(doc, "logged_by"):
            continue
        severity = Severity(conduct=0.35)
        facts = same + [accepted]
        entries = set(ctx.doc_entries(doc))
        onboarded = [f for f in ctx.by_kind.get("onboarded_by", []) if set(f.entry_ids) & entries and ctx.resolve(f) == pid]
        text = (f"Order {accepted.counterparty} was requested and accepted by the same person, {ctx.describe(pid)}, "
                f"and the receipt carries no stores log entry")
        if onboarded:
            severity.conduct += 0.05
            facts += onboarded
            text += "; the same person also onboarded the supplier"
        category = _category(ctx, doc)
        peers = [d for d in receipt_docs if d != doc and _category(ctx, d) == category] if category else []
        if peers:
            logged = sum(1 for d in peers if ctx.doc_has(d, "logged_by"))
            if logged:
                severity.conduct += 0.05
                text += f"; {logged} of {len(peers)} other '{category}' receipts do carry a stores entry"
            else:
                severity.conduct -= 0.1
                text += f"; no other '{category}' receipt carries a stores entry either, so this may be normal"
        elif category:
            text += f" (category '{category}': no other receipt of that category to compare with)"
        innocent = [DELEGATION, MISSING, "non-stock purchase: services or direct deliveries may have no stores log"]
        if ctx.people is not None and any(ctx.people.delegations_to(pid, d) for d in
                                          filter(None, (fact_date(f) for f in ctx.doc_facts(doc)))):
            text += "; a delegation to this person was valid on the receipt date"
            severity.explained = True
        order_docs = {doc} | {r.document_id for r in same}
        said = ctx.said(pid, SIGNED_TOPIC, docs=order_docs, refs={accepted.counterparty})
        if said:
            severity.knowledge = True
            facts += said
            text += "; the correspondence shows: " + "; ".join(f"on {f.date} {f.subject_name} wrote: {quoted(f)}"
                                                               for f in said)
        owned = _owned_supplier(ctx, pid, doc, [r.document_id for r in same])
        if owned:
            severity.benefit = True
            facts += owned
            text += (f"; the registry names {ctx.person_name(pid) or pid} as {_role_text(owned[0])} of "
                     f"{owned[0].counterparty}")
        found.append(ctx.mismatch("requester_accepted_no_stores", facts, text + ".", severity, innocent,
                                  counterparties=[accepted.counterparty],
                                  person_components={pid: {"benefit": severity.benefit,
                                                           "knowledge": severity.knowledge}}))
    return found


def _owned_supplier(ctx: Context, pid: str, *docs) -> list:
    """Registry owner/director facts naming this person for a party the order documents name."""
    names = set()
    for doc in docs:
        for d in ([doc] if isinstance(doc, str) else doc):
            names |= {normalise(f.subject_name) for f in ctx.doc_facts(d) if f.kind == "party" and f.subject_name and "signatory_for" not in f.details}
    return [f for f in _owner_facts(ctx) if ctx.resolve(f) == pid and normalise(f.counterparty or "") in names]


# --- registry owner or director is an employee ------------------------------------------------


def _entity_ids(ctx: Context, registry_doc: str) -> set[str]:
    """IDs of the party a registry extract is about: master records quoting its registration number (computed once per
    registry document and run)."""
    cache = ctx._cached("entity_ids", dict)
    if registry_doc not in cache:
        cache[registry_doc] = _entity_ids_uncached(ctx, registry_doc)
    return set(cache[registry_doc])


def _entity_ids_uncached(ctx: Context, registry_doc: str) -> set[str]:
    facts = ctx.doc_facts(registry_doc)
    refs = {f.counterparty for f in facts if f.counterparty}
    numbers = {f.value for f in facts if f.kind == "field" and not f.details and f.value in refs}
    ids = set()
    for doc in ctx.by_doc:
        if doc == registry_doc:
            continue
        for f in ctx.doc_facts(doc):
            if f.kind == "field" and not f.details and f.value in numbers and f.counterparty and f.counterparty not in numbers:
                ids.add(f.counterparty)
    return ids


def _first_payment(ctx: Context, entity: str, ids: set[str]) -> tuple[date | None, str]:
    """The earliest payment to the entity in the documents held or the ledger, and where it was seen (computed once per
    entity and ids per run)."""
    cache = ctx._cached("first_payment", dict)
    key = (entity, frozenset(ids))
    if key not in cache:
        cache[key] = _first_payment_uncached(ctx, entity, ids)
    return cache[key]


def _first_payment_uncached(ctx: Context, entity: str, ids: set[str]) -> tuple[date | None, str]:
    wanted = normalise(entity)
    found = [(p.day, f"the first payment in the documents held ({p.entry or p.document_id})") for p in ctx.payments()
             if p.day and p.source != "account_record" and (p.payee_key in ids or normalise(p.payee_name or "") == wanted)]
    if ctx.ledger is not None and entity:
        # payment-type ledger sources: those of the payment entries the documents show for this party; else the
        # sources whose name says they record payables or payments
        sources = {r["source"] for p in ctx.payments() if p.entry and p.source != "account_record"
                   and (p.payee_key in ids or normalise(p.payee_name or "") == wanted)
                   and (r := ctx.ledger.entry(p.entry)) and r.get("source")}
        if not sources:
            sources = {s for s in ctx.ledger.sources() if words(s) & PAYMENT_SOURCE_WORDS}
        row = ctx.ledger.first_entry_naming(entity, sources)
        if row and to_date(row["posting_date"]):
            found.append((to_date(row["posting_date"]), f"the first ledger entry naming {entity} ({row['entry_number']}: "
                                                         f"{row['memo']})"))
    return min(found, key=lambda x: (x[0], x[1])) if found else (None, "")


def _onboarding(ctx: Context, ids: set[str]) -> date | None:
    """The earliest onboarding date on documents about these party IDs (computed once per ids per run)."""
    cache = ctx._cached("onboarding", dict)
    key = frozenset(ids)
    if key not in cache:
        cache[key] = _onboarding_uncached(ctx, ids)
    return cache[key]


def _onboarding_uncached(ctx: Context, ids: set[str]) -> date | None:
    days = []
    for doc in ctx.by_doc:
        facts = ctx.doc_facts(doc)
        if any(f.counterparty in ids for f in facts):
            days += [d for f in facts if f.kind == "date" and has_word(f.label, ("onboard",)) and (d := fact_date(f))]
    return min(days) if days else None


def _disclosures(ctx: Context, pid: str, entity: str, ids: set[str]) -> list[tuple[str, date | None, object]]:
    """(text, filed on, source) for disclosures by this person about this entity (register or facts)."""
    wanted = normalise(entity)
    found = []
    if ctx.people is not None:
        for row in ctx.people.disclosures_of(pid):
            supplier_id = (row.get("supplier_id") or "").strip()
            if (supplier_id and supplier_id in ids) or normalise(row.get("supplier", "")) == wanted:
                found.append((f"disclosure filed {row.get('filed_on') or 'on an unknown date'}",
                              to_date(row.get("filed_on")), row))
    for f in ctx.by_kind.get("declared_interest", []):
        if ctx.resolve(f) == pid and (normalise(f.counterparty or "") == wanted or normalise(f.value or "") == wanted
                                      or f.counterparty in ids or f.value in ids):
            found.append(("declared interest in the documents", fact_date(f), f))
    return found


def _owner_facts(ctx: Context) -> list:
    return ctx.by_kind.get("owner_of", []) + ctx.by_kind.get("director", [])


def _role_text(fact) -> str:
    if fact.kind == "owner_of":
        return f"owner ({fact.value})" if fact.value else "owner"
    return fact.value or "director"


def _timing(disclosures, first_payment: date | None, onboarded: date | None) -> str:
    """'timely' (filed by onboarding, or no date to compare), 'before_payment' (after onboarding but before any
    payment), 'late' (after payments began) or 'none'. The best disclosure counts."""
    if not disclosures:
        return "none"
    kinds = set()
    for _, filed, _ in disclosures:
        if filed is None:
            kinds.add("timely")
        elif first_payment is not None and filed > first_payment:
            kinds.add("late")
        elif onboarded is not None and filed > onboarded:
            kinds.add("before_payment")
        else:
            kinds.add("timely")
    return next(k for k in ("timely", "before_payment", "late") if k in kinds)


def _timely(disclosures, first: date | None, onboarded: date | None = None) -> bool:
    return _timing(disclosures, first, onboarded) in ("timely", "before_payment")


@crosscheck("registry_owner_is_employee", needs=(("owner_of", "director"),),
            summary="A registry owner or officer has exactly an employee's name, with no timely disclosure.")
def registry_owner_is_employee(ctx: Context) -> list[Mismatch]:
    """A registry owner or officer has exactly an employee's name, with no disclosure filed in time."""
    found = []
    for f in _owner_facts(ctx):
        entity = f.counterparty or "the registered entity"
        ids = _entity_ids(ctx, f.document_id)
        first, first_where = _first_payment(ctx, entity, ids)
        onboarded = _onboarding(ctx, ids)
        pid = ctx.resolve(f)
        if pid:
            disclosures = _disclosures(ctx, pid, entity, ids)
            timing = _timing(disclosures, first, onboarded)
            if timing == "timely":
                continue  # a declared interest is a counter-fact: the look-alike, not a mismatch
            text = (f"The registry extract for {entity} names {f.subject_name} as {_role_text(f)}, exactly the name "
                    f"of employee {ctx.describe(pid)}")
            filed = ", ".join(t for t, _, _ in disclosures)
            if timing == "before_payment":
                text += (f"; the disclosure ({filed}) came after onboarding on {onboarded.isoformat()} but before any "
                         f"payment" + (f" ({first_where}, {first.isoformat()})" if first else " (no payment seen)"))
                found.append(ctx.mismatch("registry_owner_is_employee", [f], text + ".", Severity(conduct=0.15),
                                          [NOT_LATE, DECLARED], persons=[(pid, f.kind)], counterparties=[entity]))
                continue
            innocent = [DECLARED, SAME_NAME]
            severity = Severity(benefit=True, conduct=0.45 if f.kind == "owner_of" else 0.4)
            if timing == "late":
                text += f"; the only disclosure ({filed}) came after payments began: {first_where} on {first.isoformat()}"
                innocent.insert(0, DECLARED_LATE)
                severity.conduct -= 0.15
            else:
                text += f", and no declared interest in {entity} was found"
            found.append(ctx.mismatch("registry_owner_is_employee", [f], text + ".", severity, innocent,
                                      persons=[(pid, f.kind)], counterparties=[entity],
                                      person_components={pid: {"benefit": True}}))
            continue
        matches = ctx.name_matches(f.subject_name) if f.resolution is None and not f.person_id else []
        if len(matches) > 1:
            if any(_timely(_disclosures(ctx, m, entity, ids), first, onboarded) for m in matches):
                continue
            listed = ", ".join(ctx.describe(m) for m in matches)
            text = (f"The registry extract for {entity} names {f.subject_name} as {_role_text(f)}; that name matches "
                    f"several employees ({listed}), so which one, if any, is not established.")
            found.append(ctx.mismatch("registry_owner_is_employee", [f], text, Severity(conduct=0.3), [SAME_NAME, DECLARED],
                                      persons=[(m, "same_name_unconfirmed") for m in matches], names=[f.subject_name],
                                      counterparties=[entity]))
    return found


@crosscheck("registry_owner_household_or_address", needs=(("owner_of", "director"), ("household_contact", "address")),
            summary="A registry owner is an employee's household contact, or the entity sits at an employee's home.")
def registry_owner_household_or_address(ctx: Context) -> list[Mismatch]:
    """A registry owner is listed in an employee's household, or the entity is at an employee's home address."""
    contacts = defaultdict(list)
    for f in ctx.by_kind.get("household_contact", []):
        if f.subject_name:
            contacts[normalise(f.subject_name)].append(f)
    homes = defaultdict(list)
    for f in ctx.by_kind.get("address", []):
        if f.person_id and ctx.resolve(f) and f.value:
            homes[normalise(f.value)].append(f)
    found = []
    for f in _owner_facts(ctx):
        entity = f.counterparty or "the registered entity"
        ids = _entity_ids(ctx, f.document_id)
        first, _ = _first_payment(ctx, entity, ids)
        onboarded = _onboarding(ctx, ids)
        for contact in contacts.get(normalise(f.subject_name or ""), []):
            employee = next((ctx.resolve(g) for g in ctx.doc_facts(contact.document_id)
                             if g.kind == "employee" and ctx.resolve(g)), None)
            employee = employee or (contact.counterparty if ctx.person_name(contact.counterparty) else None)
            if not employee:
                continue
            if _timely(_disclosures(ctx, employee, entity, ids), first, onboarded):
                continue
            text = (f"The registry extract for {entity} names {f.subject_name} as {_role_text(f)}, and the personnel "
                    f"file of {ctx.describe(employee)} lists {contact.subject_name} as household contact "
                    f"({contact.value or 'relationship not stated'}); no timely declared interest was found.")
            found.append(ctx.mismatch("registry_owner_household_or_address", [f, contact], text, Severity(conduct=0.4),
                                      [DECLARED, SAME_NAME], persons=[(employee, "household_of_owner")],
                                      names=[f.subject_name], counterparties=[entity], doc_context=False))
    for doc in sorted({f.document_id for f in _owner_facts(ctx)}):
        entity = next((f.counterparty for f in _owner_facts(ctx) if f.document_id == doc), "the registered entity")
        ids = _entity_ids(ctx, doc)
        first, _ = _first_payment(ctx, entity, ids)
        onboarded = _onboarding(ctx, ids)
        for address in (f for f in ctx.doc_facts(doc) if f.kind == "address" and f.value):
            for home in homes.get(normalise(address.value), []):
                if _timely(_disclosures(ctx, home.person_id, entity, ids), first, onboarded):
                    continue
                text = (f"{entity} is registered at {address.value}, the address on file for employee "
                        f"{ctx.describe(home.person_id)}; no timely declared interest was found.")
                found.append(ctx.mismatch("registry_owner_household_or_address", [address, home], text,
                                          Severity(conduct=0.35),
                                          [DECLARED, "shared building or business park: check the full address"],
                                          persons=[(home.person_id, "address_match")], counterparties=[entity],
                                          doc_context=False))
    return found


# --- near name matches: a lead, never evidence -------------------------------------------------

NEAR_KINDS = ("owner_of", "director", "account_holder", "payee_name", "beneficiary", "bank_counterparty")


@crosscheck("possible_relative_or_alias", needs=(NEAR_KINDS,),
            summary="An outside name shares a surname (and maybe given name) with an employee: weak lead.")
def possible_relative_or_alias(ctx: Context) -> list[Mismatch]:
    """An outside name that matches no employee exactly shares the surname (and perhaps given name) of one."""
    if ctx.people is None:
        return []
    staff = defaultdict(list)
    for person in ctx.people.persons():
        tokens = normalise(person.name).split()
        if len(tokens) >= 2:
            staff[tokens[-1]].append((tokens[0], person.person_id))
    by_name = defaultdict(list)
    for kind in NEAR_KINDS:
        for f in ctx.by_kind.get(kind, []):
            if (f.subject_name and not f.person_id and not ctx.name_matches(f.subject_name)
                    and not ref_id(f.subject_name) and len(normalise(f.subject_name).split()) >= 2):
                by_name[normalise(f.subject_name)].append(f)
    contacts = defaultdict(list)
    for f in ctx.by_kind.get("household_contact", []):
        if f.subject_name:
            contacts[normalise(f.subject_name)].append(f)
    found = []
    for name, facts in by_name.items():
        tokens = name.split()
        if contacts.get(name):
            # the run shows who this person is to an employee: say that, never a surname bystander list
            contact = contacts[name][0]
            employee = next((ctx.resolve(g) for g in ctx.doc_facts(contact.document_id)
                             if g.kind == "employee" and ctx.resolve(g)), None) or (
                contact.counterparty if ctx.person_name(contact.counterparty) else None)
            if employee:
                roles = sorted({f.kind for f in facts})
                text = (f"{facts[0].subject_name} ({', '.join(roles)}) matches no employee but is listed as "
                        f"{contact.value or 'household contact'} (household contact) in the personnel file of "
                        f"{ctx.describe(employee)}.")
                found.append(ctx.mismatch("possible_relative_or_alias", facts + [contact], text, Severity(conduct=0.1),
                                          [DECLARED], context=[(employee, "lists_household_contact")],
                                          names=[facts[0].subject_name], doc_context=False))
                continue
        candidates = staff.get(tokens[-1], [])
        if not candidates:
            continue
        given = [pid for first, pid in candidates if first == tokens[0]]
        pids = given or [pid for _, pid in candidates]
        severity = (0.25 if given else 0.1) / len(pids)
        written = facts[0].subject_name
        roles = sorted({f.kind for f in facts})
        listed = ", ".join(ctx.describe(p) for p in pids)
        text = (f"{written} ({', '.join(roles)}) matches no employee exactly but shares the "
                f"{'given name and surname' if given else 'surname'} of {listed}: a possible relative or alias, "
                f"to be confirmed before it means anything.")
        found.append(ctx.mismatch("possible_relative_or_alias", facts, text, Severity(conduct=min(severity, 0.3)),
                                  ["same surname is common: confirm any family or identity link first", DECLARED],
                                  persons=[(p, "near_name_match") for p in pids], names=[written],
                                  counterparties=list(dict.fromkeys(f.counterparty for f in facts if f.counterparty)),
                                  doc_context=False))
    return found
