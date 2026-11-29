"""Counter-facts: documented innocent explanations that clear or hold a case (rulings R2, R8).

A counter-fact is raised only from an established fact or register row that supports an innocent
explanation relevant to the case, and is answered only by a cited established fact that directly negates
it (`answered_by`) or by an auditor (`CaseFile.answers`). Absence of a document never answers anything.
The innocent checks a cross-check or lead lists are kept in `CaseFile.open_checks` for the reviewer: they
are questions, not facts, and neither clear nor hold a case.
"""

import re
from datetime import date
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from auditclue.gate import HypContext, _cid, read_mismatch, repayments, voided
from auditclue.people import normalise
from auditclue.registers import to_day
from auditclue.roles import established, resolved

if TYPE_CHECKING:  # pragma: no cover
    from auditclue.cases import CaseFile

HR_WORDS = re.compile(r"severance|final pay|settlement|re-?hire|reinstat|withdrawn resignation|resignation withdrawn",
                      re.IGNORECASE)
ROUTE_B_EXPLAINS = re.compile(r"return(ed)?[ _](note|goods|by customer)|goods[ _]return|\brma\b|capital[^.;]{0,80}approv|"
                              r"approv[^.;]{0,40}capital|capex approv|board[ _]resolution|count[ _]sheet|scrap approv|"
                              r"stock[ _]count", re.IGNORECASE)
ADMIT = re.compile(r"in error|my mistake|will repay|repay the|refund|will return", re.IGNORECASE)
REASON_KEY = re.compile(r"reason|justification|comment|grund", re.IGNORECASE)
EMPTY = {"", "-", "none", "none recorded", "n/a"}
REF_LIKE = re.compile(r"^[A-Za-z]{2,8}-[A-Za-z0-9-]*\d")  # a document reference (RCPT-22830), not a party


class CounterFact(BaseModel):
    counter_id: str
    kind: Literal["declared_interest", "delegation", "override_reason", "explained", "repayment", "reversal",
                  "hr_action", "household", "outside_owner", "stores_present", "admission", "same_name",
                  "llm_explanation", "unreadable_register"]
    question: str
    clears: bool = False  # a documented innocent explanation (not just a question)
    because: str = ""  # one clause for the not-to-blame sentence when it clears
    source: Literal["registry", "history", "document"] = "document"
    level: int = 1
    ref: dict = Field(default_factory=dict)
    fact_ids: list[str] = Field(default_factory=list)
    answered_by: list[str] = Field(default_factory=list)  # established fact ids that directly negate it
    answer: str = ""


def _day(text) -> date | None:
    return to_day(text)  # the one shared parser (ISO, written or numeric dates)


def first_payment(case: "CaseFile", ctx: HypContext) -> date | None:
    entries = case.scheme_entry_ids or case.hypothesis.entry_ids
    days = [_day(ctx.entry_people[e].posting_date) for e in entries if e in ctx.entry_people]
    days = [d for d in days if d]
    return min(days) if days else None


def timely_disclosure(case: "CaseFile", ctx: HypContext) -> bool:
    """A DATED declaration by this person naming the subject, filed on or before the first payment. An
    undated declaration is not timely (it is an open counter-fact)."""
    first = first_payment(case, ctx)
    for role in case.roles:
        if role.role != "declared_interest":
            continue
        dates = [_day(ref.get("filed_on")) for ref in role.registry_refs]
        dates += [_day(ctx.facts[i].date) for i in role.fact_ids if i in ctx.facts]
        if any(d is not None and (first is None or d <= first) for d in dates):
            return True
    return False


def counters(case: "CaseFile", ctx: HypContext) -> list[CounterFact]:
    hyp, pid, people, idx = case.hypothesis, case.person_id, ctx.people, ctx.index
    subject = hyp.subject_name or hyp.subject_id or "the counterparty"
    names = case.role_names()
    comps = {c.name: c for c in case.components}
    out: list[CounterFact] = []
    first = first_payment(case, ctx)
    # task 49: an explanation of an ownership, account or authority link never touches a scheme in which nobody takes
    # money (no-cash / statement schemes): those counter-facts are not raised there at all
    ownership_scheme = not hyp.no_cash
    # declared interest: timely clears; late or undated holds
    for role in case.roles if ownership_scheme else []:
        if role.role != "declared_interest":
            continue
        for ref in role.registry_refs:
            filed = _day(ref.get("filed_on"))
            timely = filed is not None and (first is None or filed <= first)
            state = "" if timely else (" (undated: when it was filed is unknown)" if filed is None
                                       else f", after the first payment on {first}: declared late")
            out.append(CounterFact(
                counter_id=_cid("declared", pid, hyp.hypothesis_id, ref.get("row")), kind="declared_interest",
                clears=timely, source="registry", level=3, ref={"type": "row", **ref},
                because=f"declared an interest in {subject} on the disclosures register (filed {ref.get('filed_on')}), "
                        f"as the rules require; a declared interest is the innocent look-alike",
                question=f"{pid} declared an interest in {subject} ({ref.get('note') or 'nature not given'}){state}"))
        for fid in role.fact_ids:
            f = ctx.facts[fid]
            filed = _day(f.date)
            timely = filed is not None and (first is None or filed <= first)
            out.append(CounterFact(
                counter_id=_cid("declared", pid, fid), kind="declared_interest", clears=timely, level=3, fact_ids=[fid],
                ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                because=f"declared an interest in {subject} ({f.doc_kind} {f.document_id})",
                question=f"{f.doc_kind} {f.document_id} records an interest declared by {pid} in {subject}"
                         + ("" if timely else " (undated or late)")))
    # delegation covering a self-approval, an override or a control-violating approval
    # task 49 (ruling): a delegation authorises approving in place of someone; it never explains why company money went
    # to an account, address or business of the approver or their household, so it neither clears nor holds a case
    # whose benefit element is one of those
    approver = next((r for r in case.roles if r.role == "approver"), None)
    benefit = "own_benefit" in comps or bool(names & BENEFIT_ROLES)
    if approver and ownership_scheme and not benefit and (hyp.control_violation or names & {"preparer", "overrode"}):
        days = {ctx.entry_people[e].posting_date for e in approver.entry_ids if e in ctx.entry_people}
        days |= {ctx.facts[i].date[:10] for i in approver.fact_ids if i in ctx.facts and ctx.facts[i].date}
        covered: dict[int, tuple[dict, list[str]]] = {}
        for day in sorted(d for d in days if d):
            parsed = _day(day)
            for row in people.delegations_to(pid, parsed) if parsed else []:
                covered.setdefault(people.delegations.index(row) + 1, (row, []))[1].append(day)
        for index, (row, on) in covered.items():
            out.append(CounterFact(
                counter_id=_cid("delegation", pid, hyp.hypothesis_id, index), kind="delegation", clears=True,
                source="registry", level=2, ref={"type": "row", "file": "delegations", "row": index},
                because=f"approved under a delegation from {row.get('from')} valid on {len(on)} of {len(days)} approval "
                        f"date(s) ({row.get('scope') or 'scope not given'})",
                question=f"A delegation from {row.get('from')} to {pid} (scope: {row.get('scope') or 'not given'}) was "
                         f"valid on {', '.join(on[:3])}{'…' if len(on) > 3 else ''}"))
    # override with a recorded reason
    for f in ctx.related:
        if f.kind == "overridden_by" and resolved(f) and f.person_id == pid:
            reason = next((v for k, v in f.details.items() if REASON_KEY.search(k)), "")
            if normalise(reason) not in EMPTY:
                out.append(CounterFact(
                    counter_id=_cid("override", pid, f.fact_id), kind="override_reason", clears=True, fact_ids=[f.fact_id],
                    ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                    because=f"recorded a reason for the override ({reason})",
                    question=f"{f.doc_kind} {f.document_id}: override with recorded reason \"{reason}\""))
    # R2: the cross-check explains it (approved action, recorded reason, delegation, timely disclosure)
    for m in ctx.mismatches:
        pc = m.components_for(pid) or {}
        if (pid in m.persons or pid in m.context_persons or pid in m.person_components) and (m.explained or
                                                                                               pc.get("explained")):
            out.append(CounterFact(
                counter_id=_cid("explained", pid, m.check, *m.fact_ids[:3]), kind="explained", clears=True,
                fact_ids=list(m.fact_ids), ref={"type": "entries", "entry_ids": list(m.entry_ids)},
                because=f"the cross-check finds it explained: {m.description[:160]}",
                question=f"Explained by the cross-check ({m.check}): {m.description[:200]}"))
    # R2: repaid, refunded, voided or reversed (facts of any document kind, and the ledger)
    out += _repayments(case, ctx)
    # route B: a held document explaining the booking (return note, capital approval, count sheet / scrap approval)
    if hyp.no_cash:
        tie = set(case.scheme_entry_ids)
        # task 26: a document the person's own contradiction rests on (the disputed count sheet) never explains it
        disputed = {d for c in case.components if c.name == "contradiction" for d in c.document_ids}
        for f in ctx.related:
            text = f"{f.doc_kind} {f.label or ''} {f.quote} {f.value or ''}"
            if set(f.entry_ids) & tie and ROUTE_B_EXPLAINS.search(text) and f.document_id not in disputed:
                out.append(CounterFact(
                    counter_id=_cid("explains-b", hyp.hypothesis_id, f.document_id), kind="explained", clears=True,
                    fact_ids=[f.fact_id], ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                    because=f"a held document explains the booking ({f.doc_kind} {f.document_id}: \"{f.quote}\")",
                    question=f"{f.doc_kind} {f.document_id} explains the booking: \"{f.quote}\""))
    # approved HR action explaining the payment. Task 44: an HR action explains pay to the employee it concerns, never
    # pay that went into an account held by someone else
    elsewhere = _paid_to_another_holder(ctx, frozenset(hyp.entry_ids))
    for f in ctx.related:
        text = " ".join([f.quote, *f.details.values()])
        if f.kind == "approved_by" and set(f.entry_ids) & set(hyp.entry_ids) and HR_WORDS.search(text) and not elsewhere:
            action = f.details.get("HR action") or HR_WORDS.search(text).group(0)
            out.append(CounterFact(
                counter_id=_cid("hr", hyp.hypothesis_id, f.fact_id), kind="hr_action", clears=True, fact_ids=[f.fact_id],
                ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                because=f"the payment is explained by an approved HR action ({action}, approved by {f.subject_name})",
                question=f"Approved HR action {action} ({f.doc_kind} {f.document_id}) explains the payment"))
    # R8 / review 2 C1: a household link between a payee and the holder is raised for both and never answered by
    # inference; a person who keyed a household member's record gets a blocking conflict-of-interest counter
    accounts = {idx.account(ctx.facts[i].value) for i in {x for c in case.components for x in c.fact_ids}
                if i in ctx.facts and ctx.facts[i].kind == "payee_account"}
    accounts |= {idx.account(ctx.facts[i].counterparty) for r in case.roles if r.role in ("account_holder", "payee")
                 for i in r.fact_ids if i in ctx.facts}
    accounts |= _accounts_paid_on(ctx, frozenset(hyp.entry_ids))
    for account in sorted(a for a in accounts if a and ownership_scheme):
        payees = {r for p in idx.payments.get(account, []) for r in idx.payment_records(p) if idx.is_staff(r)}
        for h in idx.holders.get(account, []):
            holder_id = normalise(h.person_id) if resolved(h) else None
            for payee in sorted(payees):
                if payee == holder_id:
                    continue
                names, homes, _ = idx.household(payee)
                linked = normalise(h.subject_name or "") in names or bool(idx.holder_streets.get(account, set()) & homes)
                if not linked or normalise(pid) not in {payee, holder_id}:
                    continue
                out.append(CounterFact(
                    counter_id=_cid("household", pid, account, payee), kind="household", clears=True, fact_ids=[h.fact_id],
                    ref={"type": "document", "document_id": h.document_id, "locator": h.locator},
                    because=f"account {account} is the household account of payee {payee} and holder {h.subject_name} "
                            f"(household contact or same full home address); no document shows {case.person_name or pid} "
                            f"routed someone else's money there",
                    question=f"Account {account} is shared openly by payee {payee} and holder {h.subject_name} (same household)"))
    for arr in idx.arrangements(pid):
        link = idx.is_household(pid, arr.record) if arr.record != normalise(pid) else []
        if link:
            out.append(CounterFact(
                counter_id=_cid("household-keyed", pid, arr.record), kind="household", clears=False,
                fact_ids=[arr.fact.fact_id, *[f.fact_id for f in link[:1]]],
                ref={"type": "document", "document_id": arr.fact.document_id, "locator": arr.fact.locator},
                question=f"{case.person_name or pid} {arr.how} for {arr.record}, a member of their own household: the pay "
                         f"is the payee's own (payee-is-holder household); a conflict of interest for the auditor, not a "
                         f"benefit"))
    out += _tied_counters(case, ctx, accounts) if ownership_scheme else []
    for arr in idx.arrangements(pid) if ownership_scheme else []:  # review 1, I1: a declared household business keyed by the household member
        declared = idx.declared_household_business(pid, arr.record) if not idx.is_staff(arr.record) else None
        if declared and set(hyp.entry_ids) & {e for p in idx.payments_for(arr.account, arr.record) for e in idx.entries_of(p)}:
            owner, row = declared
            out.append(CounterFact(
                counter_id=_cid("declared-household", pid, arr.record), kind="declared_interest", clears=True,
                source="registry", level=3, ref={"type": "row", "file": "disclosures",
                                                 "row": people.disclosures.index(row) + 1, "filed_on": row.get("filed_on")},
                because=f"{arr.record} is the registered business of {owner}, declared on the disclosures register "
                        f"(filed {row.get('filed_on')}); its money went to its owner",
                question=f"{arr.record} is the declared business of {owner} (filed {row.get('filed_on')})"))
    # review 2 I7: a link by exact name only to an owner or holder needs an ID or a second attribute
    for c in case.components:
        if c.name != "own_benefit":
            continue
        if c.route == "household_ownership":  # task 49 (review 2): the same hold for a household member's name
            link = next((ctx.facts[i] for i in c.fact_ids if i in ctx.facts and ctx.facts[i].kind == "owner_of"), None)
            contact = next((ctx.facts[i] for i in c.fact_ids if i in ctx.facts
                            and ctx.facts[i].kind == "household_contact"), None)
            if link and contact and not idx.owner_identity_confirmed(link, contact, pid):
                out.append(CounterFact(
                    counter_id=_cid("same-name", pid, link.fact_id), kind="same_name", clears=False,
                    fact_ids=[link.fact_id, contact.fact_id],
                    ref={"type": "document", "document_id": link.document_id, "locator": link.locator},
                    question=f"{link.doc_kind} {link.document_id} names '{link.subject_name}' as an owner, and "
                             f"{case.person_name or pid}'s household contact has that name; same name, different person? "
                             f"An ID or a second attribute (the owner's address) must confirm the identity"))
            continue
        for fid in c.fact_ids:
            f = ctx.facts.get(fid)
            if f is None or f.person_id != pid or f.resolution != "name" or f.kind not in ("owner_of", "director",
                                                                                          "account_holder", "payee_name"):
                continue
            if _confirmed_identity(f, pid, idx):
                continue
            out.append(CounterFact(
                counter_id=_cid("same-name", pid, fid), kind="same_name", clears=False, fact_ids=[fid],
                ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                question=f"{f.doc_kind} {f.document_id} names '{f.subject_name}' and links it to {pid} by exact name only; "
                         f"same name, different person? An ID or a second attribute (address, account, date of birth) "
                         f"must confirm the identity"))
    # outside owner with no link to any employee (only relevant when the person has no own benefit)
    owners = [f for f in ctx.related if f.kind in ("owner_of", "director") and hyp.subject_name
              and normalise(f.counterparty or "") == normalise(hyp.subject_name)]
    if owners and ownership_scheme and not any(resolved(f) for f in owners) and "owner_or_director" not in names \
            and "own_benefit" not in comps:
        owner_names = {normalise(f.subject_name or "") for f in owners}
        linked = any(owner_names & {normalise(n) for n in m.names} for m in ctx.all_mismatches
                     if m.check.startswith(("registry_owner", "possible_relative")))
        if not linked and not _round_trip_party(hyp.subject_name, owner_names, ctx):
            out.append(CounterFact(
                counter_id=_cid("outside", hyp.hypothesis_id), kind="outside_owner", clears=True,
                fact_ids=[f.fact_id for f in owners], ref={"type": "document", "document_id": owners[0].document_id,
                                                           "locator": owners[0].locator},
                because=f"{subject}'s owners per the registry ({', '.join(sorted({f.subject_name or '' for f in owners}))}) "
                        f"are not staff and no document links them to an employee",
                question=f"{subject}'s owners are not staff and no document links them to an employee"))
    receiver = next((r for r in case.roles if r.role == "receiver"), None)
    if receiver and receiver.note.startswith("receipt confirmed by"):
        # task 57: the ref is the stores record named in the note (roles._receipt_strength), so the export can cite it
        doc = receiver.note.rsplit(" ", 1)[-1]
        held = next((f for f in ctx.related if f.document_id == doc), None)
        out.append(CounterFact(counter_id=_cid("stores", pid, hyp.hypothesis_id), kind="stores_present", clears=True,
                               fact_ids=receiver.fact_ids, because=receiver.note,
                               ref={"type": "document", "document_id": doc, "locator": held.locator} if held else {},
                               question=f"Stores record confirms the receipt: {receiver.note}"))
    for f in ctx.related:  # an admission and promise to repay holds (a promise is not a refund)
        if resolved(f) and f.person_id == pid and f.kind in ("statement", "sent_message") and ADMIT.search(f.quote):
            out.append(CounterFact(counter_id=_cid("admit", pid, f.fact_id), kind="admission", fact_ids=[f.fact_id],
                                   ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                                   question=f"{pid} called it an error and offered to correct it: \"{f.quote}\""))
            break
    out += _unreadable_registers(case, ctx)
    return list({c.counter_id: c for c in out}.values())


BENEFIT_ROLES = {"owner_or_director", "undeclared_interest", "account_holder"}


def _round_trip_party(subject: str, owner_names: set[str], ctx: HypContext) -> str:
    """Task 49: another party the same outside owner owns or directs, tied to the subject's money (a cross-check that
    names both, or one account held or used by both): the shared outsider IS the scheme of a round trip, so the
    outside-owner explanation does not apply. Empty when there is none."""
    key = normalise(subject)
    others = {normalise(f.counterparty or ""): f.counterparty for f in ctx.index.registry_links()
              if normalise(f.subject_name or "") in owner_names and normalise(f.counterparty or "") not in ("", key)}
    if not others:
        return ""
    for m in ctx.all_mismatches:
        said = {normalise(x) for x in [*m.names, *m.counterparties]}
        text = normalise(m.description)
        if key in said | ({key} if key in text else set()):
            for other, name in sorted(others.items()):
                if other in said or other in text:
                    return name
    for parties in _account_parties(ctx).values():
        if key in parties:
            for other, name in sorted(others.items()):
                if other in parties:
                    return name
    return ""


OWN_ACCOUNT_LABEL = re.compile(r"payer|remit|beneficiar|holder|payee|customer|supplier|vendor|bank account", re.IGNORECASE)
GENERIC_PARTIES = 2  # an account more parties than this hold or use is the company's own or a clearing account


def _account_parties(ctx: HypContext) -> dict[str, set[str]]:
    """Account -> the normalised names (and ids) of the parties a held record shows holding it or paying from it as
    their own (an account-holder record, a master record's account, a receipt's payer account); an account shown for
    more than GENERIC_PARTIES parties (the company's own paying account) is left out. Listed once per index."""
    idx = ctx.index
    cached = idx.__dict__.get("_account_parties_cache")
    if cached is not None:
        return cached
    found: dict[str, dict[str, set[str]]] = {}
    for f in ctx.facts.values():
        if f.kind not in ("bank_account", "payee_account", "account_holder") or not established(f):
            continue
        account = idx.account(f.value) or idx.account(f.counterparty)
        if not account:
            continue
        if f.kind == "account_holder":
            parties = {normalise(f.subject_name or "")}
        elif not idx.account(f.counterparty) and (normalise(f.counterparty or "") in idx.record_names
                                                  or not REF_LIKE.match(f.counterparty or "")):
            parties = {normalise(f.counterparty or "")}  # a master record keyed by the party
        elif OWN_ACCOUNT_LABEL.search(f.label or "") and "credit" not in (f.label or "").casefold():
            # a bank document's payer/beneficiary account: the party is that document's own payer/payee row
            parties = {normalise(x.subject_name or "") for x in idx.by_doc.get(f.document_id, [])
                       if x.kind in ("payer", "payee_name", "beneficiary") and x.subject_name}
        else:
            continue
        for party in parties - {""}:
            found.setdefault(account, {})[party] = {party, *idx.party_names(party)}
    out = {a: set().union(*by.values()) for a, by in found.items() if len(by) <= GENERIC_PARTIES}
    idx.__dict__["_account_parties_cache"] = out
    return out


def _accounts_paid_on(ctx: HypContext, entries: frozenset[str]) -> set[str]:
    """Accounts with a payment fact on any of these entries (task 49, speed: one answer per entry set and index)."""
    idx = ctx.index
    cache = idx.__dict__.setdefault("_accounts_paid_on_cache", {})
    if entries not in cache:
        by_entry = idx.__dict__.get("_accounts_by_entry_cache")
        if by_entry is None:
            by_entry = {}
            for acc, pays in idx.payments.items():
                for p in pays:
                    for e in p.entry_ids:
                        by_entry.setdefault(e, set()).add(acc)
            idx.__dict__["_accounts_by_entry_cache"] = by_entry
        cache[entries] = {a for e in entries for a in by_entry.get(e, ())}
    return set(cache[entries])


def _paid_to_another_holder(ctx: HypContext, entries: frozenset[str]) -> bool:
    """Memoised per entry set and index (task 49, speed); see `_another_holder`."""
    cache = ctx.index.__dict__.setdefault("_another_holder_cache", {})
    if entries not in cache:
        cache[entries] = _another_holder(ctx, entries)
    return cache[entries]


def _another_holder(ctx: HypContext, entries: frozenset[str]) -> bool:
    """A payment on these entries went into an account an established holder record names someone other than the
    person or party the payment is for (pay of one employee into another person's account). Task 49 (review 2): the
    holder may be an outsider the bank names only by name (a culprit's partner); the payee is read from the payment's
    own documents, never from a bank-statement row that names the receiving holder; a holder in the payee's own
    household (a joint account with their partner) is not someone else."""
    idx = ctx.index
    for account in sorted(_accounts_paid_on(ctx, entries)):
        pays = idx.payments.get(account, [])
        mine = [p for p in pays if idx.is_payment_fact(p) and set(p.entry_ids) & entries]
        if not mine:
            continue
        own_docs = [p for p in mine if p.doc_kind != "bank_statement"] or mine
        payees = {r for p in own_docs for r in idx.payment_records(p)}
        if not payees:
            continue
        household = {n for r in payees for n in idx.household(r)[0]}
        for h in idx.holders.get(account, []):
            if h.kind != "account_holder":
                continue
            names = {normalise(h.subject_name or "")} - {""}
            if resolved(h):
                names.add(normalise(h.person_id))
            if names and not names & payees and not names & household:
                return True
    return False


RIGHTS_CHECKS = ("bank_change_before_payment", "leaver_paid_or_reactivated")  # the cross-checks reading access rights
OWN_PAY = re.compile(r"expense_claim|ghost_payroll|payroll|allowance", re.IGNORECASE)  # the person's own claim or pay
INTEREST_ROLES = {"owner_or_director", "declared_interest", "undeclared_interest", "account_holder"}


def _unreadable_registers(case: "CaseFile", ctx: HypContext) -> list[CounterFact]:
    """A clearing register that is present but cannot be read is never "no delegation" or "no disclosure": every
    case it could clear holds, with the register and the problem named (task 23). Delegations and disclosures can
    clear any case; the authority matrix an approval; the access rights a bank-detail change or a leaver's pay."""
    people, pid, hyp = ctx.people, case.person_id, case.hypothesis
    problems = getattr(people, "register_problems", None) or {}
    out = []
    for register, problem in sorted(problems.items()):
        if register == "authority_matrix" and not (hyp.control_violation or "approver" in case.role_names()):
            continue
        if register == "access_rights" and not any(m.check in RIGHTS_CHECKS for m in ctx.mismatches):
            continue
        # task 44: a person's own claim or pay is cleared by no disclosure, nor by a delegation unless they approved
        # task 49 (review 2): holding the account one's own claim or pay is reimbursed into is no interest; only a holder
        # who shares the counterparty's account is
        interest = {r.role for r in case.roles if r.role in INTEREST_ROLES and (
            r.role != "account_holder" or r.note.startswith("shares"))}
        own_pay = bool(OWN_PAY.search(hyp.scheme)) and not interest
        if register == "disclosures" and own_pay:
            continue
        if register == "delegations" and own_pay and "approver" not in case.role_names():
            continue
        name = register.replace("_", " ")
        out.append(CounterFact(
            counter_id=_cid("register", pid, hyp.hypothesis_id, register), kind="unreadable_register", clears=False,
            source="registry", level=2, ref={"type": "row", "file": register, "row": None, "note": problem},
            question=f"The {name} register is present but could not be read ({problem}); whether it clears "
                     f"{case.person_name or pid} is unknown until someone reads it"))
    return out


def _repayments(case: "CaseFile", ctx: HypContext) -> list[CounterFact]:
    """Repaid, recovered, voided or reversed items (review 2, I1, I2): certain ones clear, uncertain ones hold."""
    pid, out = case.person_id, []
    found = []
    for m in ctx.mismatches:
        reading = read_mismatch(m, pid, ctx.facts, ctx.index)
        if reading and reading.facts:
            found += repayments(m, reading, pid, ctx.facts, ctx.index, ctx.ledger_rows, ctx.people)
    found += voided(set(case.scheme_entry_ids), ctx.facts, ctx.index, ctx.ledger_rows)
    for r in found:
        kind = r.kind
        out.append(CounterFact(
            counter_id=_cid(kind, pid, r.summary), kind=kind, clears=r.certain, fact_ids=r.fact_ids,
            source="document" if r.fact_ids else "history",
            ref={"type": "entries", "entry_ids": r.entry_ids},
            because=r.summary, question=r.summary if r.certain else f"{r.summary}: was it repaid?"))
    return out


def _tied_links(case: "CaseFile", ctx: HypContext, accounts: set[str]) -> set[tuple[str, str]]:
    """(record, account) of non-employee payees paid into an account tied to the person (L1/L2), through an own act
    of theirs or passively (an account of theirs on this hypothesis' payments)."""
    pid, idx = case.person_id, ctx.index
    links = {(a.record, a.account) for a in idx.arrangements(pid) if not idx.is_staff(a.record)}
    for account in accounts:
        for p in idx.payments.get(account, []):
            if idx.is_payment_fact(p):
                records = idx.payee_of(p)
                if records and normalise(pid) not in idx.payment_records(p):
                    links.add((idx.record_of(records), account))
    return {(r, a) for r, a in links if r and idx.tied(pid, a, r)}


def _tied_counters(case: "CaseFile", ctx: HypContext, accounts: set[str]) -> list[CounterFact]:
    """Task 17 counter-facts for an account tied to the person: a disclosure of the interest in that payee filed
    before its first payment clears (filed later or undated: holds); a document issued by the payee itself naming
    the account (factoring notice, bank letter) explains it when its issuer is established, else holds."""
    pid, idx, people = case.person_id, ctx.index, ctx.people
    out: list[CounterFact] = []
    first = first_payment(case, ctx)
    for record, account in sorted(_tied_links(case, ctx, accounts)):
        names = idx.party_names(record)
        # the payee's own first payment (its held payment documents); the hypothesis' entries may include the
        # person's own pay into the account
        days = [d for p in idx.payments.get(account, []) if idx.is_payment_fact(p) and idx.payment_records(p) & names
                and (d := idx.payment_day(p.document_id))]
        if case.scheme_entry_ids and first:  # the earliest scheme entry in the ledger counts too (stricter)
            days.append(first)
        first_day = min(days) if days else None
        rows = [row for row in (people.disclosures_of(pid) if people else [])
                if normalise(row.get("supplier_id") or "") in names or normalise(row.get("supplier") or "") in names]
        facts = [f for f in idx.by_person.get(pid, []) if f.kind == "declared_interest"
                 and (normalise(f.counterparty or "") in names or normalise(f.value or "") in names)]
        for filed, ref, fact_ids, where in ([(_day(r.get("filed_on")), {"type": "row", "file": "disclosures",
                                              "row": people.disclosures.index(r) + 1, "filed_on": r.get("filed_on")}, [],
                                              "the disclosures register") for r in rows]
                                            + [(_day(f.date), {"type": "document", "document_id": f.document_id,
                                                               "locator": f.locator}, [f.fact_id],
                                                f"{f.doc_kind} {f.document_id}") for f in facts]):
            timely = filed is not None and (first_day is None or filed <= first_day)
            out.append(CounterFact(
                counter_id=_cid("tied-declared", pid, record, where, filed), kind="declared_interest", clears=timely,
                source="registry" if ref["type"] == "row" else "document", level=3, ref=ref, fact_ids=fact_ids,
                because=f"declared an interest in {record} ({where}, filed {filed}) before its first payment; the "
                        f"account {account} tied to them is the declared look-alike",
                question=f"{pid} declared an interest in {record} ({where}, filed {filed or 'undated'})"
                         + ("" if timely else f": after the first payment ({first_day}) or undated")))
        payee_docs = {f.document_id for f in idx.issuer_facts if normalise(f.subject_name or "") in names}
        for doc in sorted(payee_docs):
            if any(idx.is_payment_fact(x) for x in idx.by_doc.get(doc, [])):
                continue  # a payment document or bank statement is not the payee's own letter
            if not any(idx.account(x.value) == account for x in idx.by_doc.get(doc, []) if x.kind in
                       ("bank_account", "payee_account", "field")):
                continue
            issuer = next(f for f in idx.issuer_facts if f.document_id == doc and normalise(f.subject_name or "") in names)
            firm = not issuer.needs_review and not issuer.unverified_quote
            out.append(CounterFact(
                counter_id=_cid("tied-own-doc", pid, record, doc), kind="explained", clears=firm, fact_ids=[issuer.fact_id],
                ref={"type": "document", "document_id": doc, "locator": issuer.locator},
                because=f"the payee {issuer.subject_name} itself names account {account} in its own document "
                        f"({issuer.doc_kind} {doc})",
                question=f"{issuer.doc_kind} {doc}, issued by {issuer.subject_name}, names account {account}"
                         + ("" if firm else " (the issuer reading is not established)")))
    return out


def _confirmed_identity(f, pid: str, idx) -> bool:
    """A name-only link confirmed by an ID-resolved fact on the same account, or by the same full home address."""
    account = idx.account(f.counterparty)
    if account and any(x.resolution == "id" for x in idx.own.get(pid, {}).get(account, [])):
        return True
    return bool(account and idx.holder_streets.get(account, set()) & idx.homes.get(normalise(pid), set()))


def open_checks(case: "CaseFile", ctx: HypContext) -> list[str]:
    """Innocent checks from the cross-checks involving this person and the leads: questions for the reviewer."""
    pid = case.person_id
    checks = list(case.hypothesis.innocent_checks)
    for m in ctx.mismatches:
        if pid in m.persons or pid in m.context_persons or pid in m.person_components:
            checks += m.innocent_checks
    return list(dict.fromkeys(checks))


__all__ = ["CounterFact", "counters", "first_payment", "open_checks", "timely_disclosure"]
