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

from auditclue.gate import REPAY, HypContext, _amount, _cid, read_mismatch
from auditclue.people import normalise
from auditclue.roles import resolved

if TYPE_CHECKING:  # pragma: no cover
    from auditclue.cases import CaseFile

HR_WORDS = re.compile(r"severance|final pay|settlement|re-?hire|reinstat|withdrawn resignation|resignation withdrawn",
                      re.IGNORECASE)
REVERSAL_DOC_WORDS = re.compile(r"revers|void|cancel", re.IGNORECASE)
ADMIT = re.compile(r"in error|my mistake|will repay|repay the|refund|will return", re.IGNORECASE)
REASON_KEY = re.compile(r"reason|justification|comment|grund", re.IGNORECASE)
EMPTY = {"", "-", "none", "none recorded", "n/a"}


class CounterFact(BaseModel):
    counter_id: str
    kind: Literal["declared_interest", "delegation", "override_reason", "explained", "repayment", "reversal",
                  "hr_action", "household", "outside_owner", "stores_present", "admission", "llm_explanation"]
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
    try:
        return date.fromisoformat(str(text)[:10])
    except (TypeError, ValueError):
        return None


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
    # declared interest: timely clears; late or undated holds
    for role in case.roles:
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
    approver = next((r for r in case.roles if r.role == "approver"), None)
    if approver and (hyp.control_violation or names & {"preparer", "overrode"}):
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
    # approved HR action explaining the payment
    for f in ctx.related:
        text = " ".join([f.quote, *f.details.values()])
        if f.kind == "approved_by" and set(f.entry_ids) & set(hyp.entry_ids) and HR_WORDS.search(text):
            action = f.details.get("HR action") or HR_WORDS.search(text).group(0)
            out.append(CounterFact(
                counter_id=_cid("hr", hyp.hypothesis_id, f.fact_id), kind="hr_action", clears=True, fact_ids=[f.fact_id],
                ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                because=f"the payment is explained by an approved HR action ({action}, approved by {f.subject_name})",
                question=f"Approved HR action {action} ({f.doc_kind} {f.document_id}) explains the payment"))
    # R8: household link between a payee and the account holder, raised on both sides; answered for the
    # arranger only by the third-party routing facts (R1)
    routing = comps.get("own_benefit") if comps.get("own_benefit") and comps["own_benefit"].route == "arranged_routing" \
        else None
    accounts = {idx.account(ctx.facts[i].value) for i in {x for c in case.components for x in c.fact_ids}
                if i in ctx.facts and ctx.facts[i].kind == "payee_account"}
    accounts |= {idx.account(ctx.facts[i].counterparty) for r in case.roles if r.role in ("account_holder", "payee")
                 for i in r.fact_ids if i in ctx.facts}
    accounts |= {acc for acc, pays in idx.payments.items() if any(set(p.entry_ids) & set(hyp.entry_ids) for p in pays)}
    for account in sorted(a for a in accounts if a):
        payees = {r for p in idx.payments.get(account, []) for r in idx.payment_records(p) if idx.is_staff(r)}
        for h in idx.holders.get(account, []):
            holder_id = normalise(h.person_id) if resolved(h) else None
            for payee in payees:
                if payee == holder_id:
                    continue
                hh_names, hh_streets, _ = idx.household(payee)
                linked = normalise(h.subject_name or "") in hh_names or bool(idx.holder_streets.get(account, set()) & hh_streets)
                if not linked or normalise(pid) not in {payee, holder_id}:
                    continue
                counter = CounterFact(
                    counter_id=_cid("household", pid, account, payee), kind="household", clears=True, fact_ids=[h.fact_id],
                    ref={"type": "document", "document_id": h.document_id, "locator": h.locator},
                    because=f"account {account} is the household account of payee {payee} and holder {h.subject_name} "
                            f"(household contact or same home address); no document shows {case.person_name or pid} "
                            f"routed someone else's money there",
                    question=f"Account {account} is shared openly by payee {payee} and holder {h.subject_name} (same household)")
                if routing:
                    counter.answered_by = routing.fact_ids
                    counter.answer = "the money routed there was owed to a third party, by this person's own change"
                out.append(counter)
    # outside owner with no link to any employee (only relevant when the person has no own benefit)
    owners = [f for f in ctx.related if f.kind in ("owner_of", "director") and hyp.subject_name
              and normalise(f.counterparty or "") == normalise(hyp.subject_name)]
    if owners and not any(resolved(f) for f in owners) and "owner_or_director" not in names and "own_benefit" not in comps:
        owner_names = {normalise(f.subject_name or "") for f in owners}
        linked = any(owner_names & {normalise(n) for n in m.names} for m in ctx.all_mismatches
                     if m.check.startswith(("registry_owner", "possible_relative")))
        if not linked:
            out.append(CounterFact(
                counter_id=_cid("outside", hyp.hypothesis_id), kind="outside_owner", clears=True,
                fact_ids=[f.fact_id for f in owners], ref={"type": "document", "document_id": owners[0].document_id,
                                                           "locator": owners[0].locator},
                because=f"{subject}'s owners per the registry ({', '.join(sorted({f.subject_name or '' for f in owners}))}) "
                        f"are not staff and no document links them to an employee",
                question=f"{subject}'s owners are not staff and no document links them to an employee"))
    receiver = next((r for r in case.roles if r.role == "receiver"), None)
    if receiver and receiver.note.startswith("receipt confirmed by"):
        out.append(CounterFact(counter_id=_cid("stores", pid, hyp.hypothesis_id), kind="stores_present", clears=True,
                               fact_ids=receiver.fact_ids, because=receiver.note,
                               question=f"Stores record confirms the receipt: {receiver.note}"))
    for f in ctx.related:  # an admission and promise to repay holds (a promise is not a refund)
        if resolved(f) and f.person_id == pid and f.kind in ("statement", "sent_message") and ADMIT.search(f.quote):
            out.append(CounterFact(counter_id=_cid("admit", pid, f.fact_id), kind="admission", fact_ids=[f.fact_id],
                                   ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                                   question=f"{pid} called it an error and offered to correct it: \"{f.quote}\""))
            break
    return list({c.counter_id: c for c in out}.values())


def _repayments(case: "CaseFile", ctx: HypContext) -> list[CounterFact]:
    """Repayment, refund, void or reversal of a contradicted amount, from facts of any document kind and from
    ledger rows (memo wording + the same amount + the claim reference, the person's employee number or name)."""
    pid, out = case.person_id, []
    for m in ctx.mismatches:
        reading = read_mismatch(m, pid, ctx.facts, ctx.index)
        if not reading or reading.excess is None:
            continue
        refs = {normalise(f.counterparty or "") for f in reading.claim_facts} - {""}
        person = ctx.people.by_id(pid)
        refs |= {normalise(x) for x in (getattr(person, "employee_no", ""), getattr(person, "name", "")) if x}
        for f in ctx.facts.values():
            if not (resolved(f) or not f.person_id) or f.kind != "amount" or not set(f.entry_ids) & set(m.entry_ids):
                continue
            if REPAY.search(f"{f.label or ''} {f.quote}") and _amount(f.value) == reading.excess:
                out.append(CounterFact(
                    counter_id=_cid("repay", pid, f.fact_id), kind="repayment", clears=True, fact_ids=[f.fact_id],
                    ref={"type": "document", "document_id": f.document_id, "locator": f.locator, "entry_ids": f.entry_ids},
                    because=f"the overclaim of {reading.excess} was repaid ({f.doc_kind} {f.document_id})",
                    question=f"{f.doc_kind} {f.document_id}: \"{f.quote}\" repays the contradicted {reading.excess}"))
        for row in ctx.ledger_rows:
            memo = normalise(str(row.get("memo", "")))
            amount = _amount(row.get("amount"))
            if amount is not None and abs(amount) == reading.excess and REPAY.search(memo) \
                    and any(r and r in memo for r in refs):
                out.append(CounterFact(
                    counter_id=_cid("repay-ledger", pid, row.get("entry_number")), kind="repayment", clears=True,
                    source="history", ref={"type": "entries", "entry_ids": [row.get("entry_number")]},
                    because=f"the overclaim of {reading.excess} was repaid (ledger {row.get('entry_number')})",
                    question=f"Ledger {row.get('entry_number')} '{row.get('memo')}' repays {amount}"))
    for f in ctx.related:  # documents that void or reverse an entry of the scheme
        if set(f.entry_ids) & set(case.scheme_entry_ids or []) and f.label and re.search("status", f.label, re.IGNORECASE) \
                and REVERSAL_DOC_WORDS.search(f.value or ""):
            out.append(CounterFact(
                counter_id=_cid("reversal", case.hypothesis_id, f.fact_id), kind="reversal", clears=True,
                fact_ids=[f.fact_id], ref={"type": "document", "document_id": f.document_id, "entry_ids": f.entry_ids},
                because=f"the entry was reversed or voided ({f.doc_kind} {f.document_id})",
                question=f"{f.doc_kind} {f.document_id}: status {f.value}"))
    return out


def open_checks(case: "CaseFile", ctx: HypContext) -> list[str]:
    """Innocent checks from the cross-checks involving this person and the leads: questions for the reviewer."""
    pid = case.person_id
    checks = list(case.hypothesis.innocent_checks)
    for m in ctx.mismatches:
        if pid in m.persons or pid in m.context_persons or pid in m.person_components:
            checks += m.innocent_checks
    return list(dict.fromkeys(checks))


__all__ = ["CounterFact", "counters", "first_payment", "open_checks", "timely_disclosure"]
