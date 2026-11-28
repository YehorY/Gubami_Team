"""Party cross-checks: who requested, accepted and owns, against who the staff list and registry say they are."""

from collections import defaultdict

from auditclue.crosschecks.base import DECLARED, DELEGATION, MISSING, Mismatch, crosscheck, fact_date
from auditclue.crosschecks.context import Context
from auditclue.people import normalise

# --- requester accepted the goods, and stores logged nothing ----------------------------------


def _category(ctx: Context, doc: str) -> str | None:
    return next((f.value for f in ctx.by_doc[doc] if f.kind == "field" and f.value
                 and "category" in (f.label or "").casefold()), None)


@crosscheck("requester_accepted_no_stores", needs=(("requested_by",), ("received_by",)),
            summary="The person who requested an order also accepted it, and stores logged no entry.")
def requester_accepted_no_stores(ctx: Context) -> list[Mismatch]:
    """The person who requested an order also accepted the delivery, and stores logged no entry."""
    requests = defaultdict(list)
    for f in ctx.by_kind.get("requested_by", []):
        if f.counterparty:
            requests[f.counterparty].append(f)
    receipts = [f for f in ctx.by_kind.get("received_by", []) if f.counterparty in requests]
    receipt_docs = {f.document_id for f in ctx.by_kind.get("received_by", [])}
    found = []
    for accepted in receipts:
        pid = ctx.resolve(accepted)
        same = [r for r in requests[accepted.counterparty]
                if (pid and ctx.resolve(r) == pid)
                or (not pid and r.subject_name and normalise(r.subject_name) == normalise(accepted.subject_name or ""))]
        doc = accepted.document_id
        if not same or ctx.doc_has(doc, "logged_by"):
            continue
        name = accepted.subject_name or "?"
        severity = 0.55
        facts = same + [accepted]
        persons = [(pid, "requested_by"), (pid, "received_by")] if pid else []
        entries = set(ctx.doc_entries(doc))
        onboarded = [f for f in ctx.by_kind.get("onboarded_by", []) if set(f.entry_ids) & entries
                     and ((pid and ctx.resolve(f) == pid) or normalise(f.subject_name or "") == normalise(name))]
        text = (f"Order {accepted.counterparty} was requested and accepted by the same person, "
                f"{ctx.describe(pid) if pid else name}, and the receipt carries no stores log entry")
        if onboarded:
            severity += 0.15
            facts += onboarded
            text += "; the same person also onboarded the supplier"
        category = _category(ctx, doc)
        peers = [d for d in receipt_docs if d != doc and _category(ctx, d) == category] if category else []
        if peers:
            logged = sum(1 for d in peers if ctx.doc_has(d, "logged_by"))
            if logged:
                severity += 0.1
                text += f"; {logged} of {len(peers)} other '{category}' receipts do carry a stores entry"
            else:
                severity -= 0.15
                text += f"; no other '{category}' receipt carries a stores entry either, so this may be normal"
        elif category:
            text += f" (category '{category}': no other receipt of that category to compare with)"
        innocent = [DELEGATION, MISSING, "non-stock purchase: services or direct deliveries may have no stores log"]
        if pid and ctx.people is not None and any(ctx.people.delegations_to(pid, d) for d in
                                                   filter(None, (fact_date(f) for f in ctx.by_doc[doc]))):
            text += "; a delegation to this person was valid on the receipt date"
            severity -= 0.15
        found.append(ctx.mismatch("requester_accepted_no_stores", facts, text + ".", severity, innocent,
                                  persons=persons, counterparties=[accepted.counterparty]))
    return found


# --- registry owner or director is an employee ------------------------------------------------


def _entity_ids(ctx: Context, registry_doc: str) -> set[str]:
    """IDs of the party a registry extract is about: master records quoting its registration number."""
    numbers = {f.value for f in ctx.by_doc[registry_doc] if f.kind == "field" and f.value}
    ids = set()
    for doc, facts in ctx.by_doc.items():
        if doc != registry_doc and any(f.kind == "field" and f.value in numbers for f in facts):
            ids |= {f.counterparty for f in facts if f.counterparty and f.counterparty not in numbers}
    return ids


def _declared(ctx: Context, pid: str, entity: str, ids: set[str]) -> list:
    """Disclosures (register rows or declared_interest facts) by this person about this entity."""
    wanted = normalise(entity)
    rows = []
    if ctx.people is not None:
        for row in ctx.people.disclosures_of(pid):
            supplier_id = (row.get("supplier_id") or "").strip()
            if (supplier_id and supplier_id in ids) or normalise(row.get("supplier", "")) == wanted:
                rows.append(row)
    facts = [f for f in ctx.by_kind.get("declared_interest", []) if ctx.resolve(f) == pid
             and (normalise(f.counterparty or "") == wanted or normalise(f.value or "") == wanted
                  or f.counterparty in ids or f.value in ids)]
    return rows + facts


def _owner_facts(ctx: Context) -> list:
    return ctx.by_kind.get("owner_of", []) + ctx.by_kind.get("director", [])


def _role_text(fact) -> str:
    if fact.kind == "owner_of":
        return f"owner ({fact.value})" if fact.value else "owner"
    return fact.value or "director"


@crosscheck("registry_owner_is_employee", needs=(("owner_of", "director"),),
            summary="A registry owner or officer has exactly an employee's name and no matching disclosure.")
def registry_owner_is_employee(ctx: Context) -> list[Mismatch]:
    """A registry owner or officer has exactly an employee's name, with no matching declared interest."""
    found = []
    for f in _owner_facts(ctx):
        pid = ctx.resolve(f)
        if not pid:
            continue
        entity = f.counterparty or "the registered entity"
        if _declared(ctx, pid, entity, _entity_ids(ctx, f.document_id)):
            continue  # a declared interest is a counter-fact: the look-alike, not a mismatch
        text = (f"The registry extract for {entity} names {f.subject_name} as {_role_text(f)}, exactly the name of "
                f"employee {ctx.describe(pid)}, and no declared interest in {entity} was found.")
        found.append(ctx.mismatch("registry_owner_is_employee", [f], text, 0.85 if f.kind == "owner_of" else 0.7,
                                  [DECLARED, "same name, different person: confirm identity (address, ID)"],
                                  persons=[(pid, f.kind)], counterparties=[entity]))
    return found


@crosscheck("registry_owner_household_or_address", needs=(("owner_of", "director"), ("household_contact", "address")),
            summary="A registry owner is an employee's household contact, or the entity sits at an employee's home.")
def registry_owner_household_or_address(ctx: Context) -> list[Mismatch]:
    """A registry owner is listed in an employee's household, or the entity is at an employee's home address."""
    contacts = defaultdict(list)  # normalised contact name -> household facts (subject: the employee's file)
    for f in ctx.by_kind.get("household_contact", []):
        if f.subject_name:
            contacts[normalise(f.subject_name)].append(f)
    homes = defaultdict(list)  # normalised address -> address facts of an employee
    for f in ctx.by_kind.get("address", []):
        if f.person_id and f.value:
            homes[normalise(f.value)].append(f)
    found = []
    for f in _owner_facts(ctx):
        entity = f.counterparty or "the registered entity"
        ids = _entity_ids(ctx, f.document_id)
        for contact in contacts.get(normalise(f.subject_name or ""), []):
            employee = next((g.person_id for g in ctx.by_doc[contact.document_id]
                             if g.kind == "employee" and g.person_id), None)
            employee = employee or (contact.counterparty if ctx.person_name(contact.counterparty) else None)
            if not employee or _declared(ctx, employee, entity, ids):
                continue
            text = (f"The registry extract for {entity} names {f.subject_name} as {_role_text(f)}, and the personnel "
                    f"file of {ctx.describe(employee)} lists {contact.subject_name} as household contact "
                    f"({contact.value or 'relationship not stated'}); no declared interest was found.")
            found.append(ctx.mismatch("registry_owner_household_or_address", [f, contact], text, 0.7,
                                      [DECLARED, "same name, different person: confirm identity"],
                                      persons=[(employee, "household_of_owner")], names=[f.subject_name],
                                      counterparties=[entity], doc_actors=False))
    for doc in {f.document_id for f in _owner_facts(ctx)}:
        entity = next((f.counterparty for f in _owner_facts(ctx) if f.document_id == doc), "the registered entity")
        for address in (f for f in ctx.by_doc[doc] if f.kind == "address" and f.value):
            for home in homes.get(normalise(address.value), []):
                if _declared(ctx, home.person_id, entity, _entity_ids(ctx, doc)):
                    continue
                text = (f"{entity} is registered at {address.value}, the address on file for employee "
                        f"{ctx.describe(home.person_id)}; no declared interest was found.")
                found.append(ctx.mismatch("registry_owner_household_or_address", [address, home], text, 0.6,
                                          [DECLARED, "shared building or business park: check the full address"],
                                          persons=[(home.person_id, "address_match")], counterparties=[entity],
                                          doc_actors=False))
    return found


# --- near name matches: a lead, never evidence -------------------------------------------------

NEAR_KINDS = ("owner_of", "director", "account_holder", "payee_name", "beneficiary", "bank_counterparty")


@crosscheck("possible_relative_or_alias", needs=(NEAR_KINDS,),
            summary="An outside name shares a surname (and maybe given name) with an employee: weak lead.")
def possible_relative_or_alias(ctx: Context) -> list[Mismatch]:
    """An unresolved outside name shares the surname (and perhaps given name) of an employee."""
    if ctx.people is None:
        return []
    staff = defaultdict(list)  # surname -> persons
    for person in ctx.people.persons():
        tokens = normalise(person.name).split()
        if len(tokens) >= 2:
            staff[tokens[-1]].append((tokens[0], person.person_id))
    by_name = defaultdict(list)
    for kind in NEAR_KINDS:
        for f in ctx.by_kind.get(kind, []):
            if f.subject_name and not ctx.resolve(f) and len(normalise(f.subject_name).split()) >= 2:
                by_name[normalise(f.subject_name)].append(f)
    found = []
    for name, facts in by_name.items():
        tokens = name.split()
        candidates = staff.get(tokens[-1], [])
        if not candidates:
            continue
        given = [pid for first, pid in candidates if first == tokens[0]]
        pids = given or [pid for _, pid in candidates]
        severity = (0.25 if given else 0.1) / len(pids)
        written = facts[0].subject_name
        roles = sorted({f.kind for f in facts})
        listed = ", ".join(ctx.describe(p) for p in pids)
        text = (f"{written} ({', '.join(roles)}) is not on the staff list but shares the "
                f"{'given name and surname' if given else 'surname'} of {listed}: a possible relative or alias, "
                f"to be confirmed before it means anything.")
        found.append(ctx.mismatch("possible_relative_or_alias", facts, text, min(severity, 0.3),
                                  ["same surname is common: confirm any family or identity link first", DECLARED],
                                  persons=[(p, "near_name_match") for p in pids], names=[written],
                                  counterparties=list(dict.fromkeys(f.counterparty for f in facts if f.counterparty)),
                                  doc_actors=False))
    return found
