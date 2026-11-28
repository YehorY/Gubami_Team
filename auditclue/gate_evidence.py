"""Evidence items for the frontend contract, display points, and the not-to-blame sentence."""

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:  # pragma: no cover
    from auditclue.cases import CaseFile

LEVEL_POINTS = {1: 1, 2: 3, 3: 9, 4: 27}
LEVEL_CAPS = {1: 2, 2: 6}
COMPONENT_LEVEL = {"contradiction": 4, "own_benefit": 3, "knowledge": 3, "motive": 3, "decision": 2}
VERBS = {"requester": "requested the order", "receiver": "accepted the goods", "onboarder": "onboarded the counterparty",
         "changed_master_data": "changed master data", "overrode": "overrode a control",
         "pressed_for_payment": "chased payment", "instructed": "instructed a booking",
         "account_holder": "holds the account the money went to", "payee": "is named as payee"}
ROLE_TEXT = {**VERBS, "owner_or_director": "is named as owner or director of the counterparty"}


class EvidenceItem(BaseModel):
    kind: Literal["supporting", "counter"]
    source: Literal["registry", "history", "document"]
    level: int = Field(ge=1, le=4)
    summary: str
    ref: dict = Field(default_factory=dict)


def evidence_points(items: list[EvidenceItem]) -> int:
    """1/3/9/27 per supporting item by level; level 1 capped at 2 points, level 2 at 6. Display only."""
    totals = {level: 0 for level in LEVEL_POINTS}
    for item in items:
        if item.kind == "supporting":
            totals[item.level] += LEVEL_POINTS[item.level]
    return sum(min(v, LEVEL_CAPS.get(level, v)) for level, v in totals.items())


def evidence_items(case: "CaseFile") -> list[EvidenceItem]:
    hyp = case.hypothesis
    subject = hyp.subject_name or hyp.subject_id or "the counterparty"
    facts = {f.fact_id: f for f in case.supporting + case.component_facts}
    who = case.person_name or case.person_id
    items: list[EvidenceItem] = []
    for lr in hyp.leads:
        items.append(EvidenceItem(kind="supporting", source="history", level=1,
                                  ref={"type": "entries", "entry_ids": lr.entry_ids},
                                  summary=f"Ledger signal {lr.pattern} on {len(lr.entry_ids)} entries for {subject} "
                                          f"(strength {lr.strength:.2f})."))
    for c in case.components:
        doc = c.document_ids[0] if c.document_ids else None
        label = {"routed_account": "Routed to the arranger's account", "arranged_routing": "Arranged by this person",
                 "self_dealing": "Knowing by its nature", "told_or_asserted": "Told and maintained",
                 "repetition": "Repeated", "own_claim": "Own claim", "ownership": "Undisclosed ownership"}.get(c.route,
                                                                                                   c.route)
        items.append(EvidenceItem(
            kind="supporting", source="document" if doc else "history", level=COMPONENT_LEVEL[c.name],
            ref={"type": "document", "document_id": doc, "document_ids": c.document_ids, "fact_ids": c.fact_ids,
                 "entry_ids": c.scheme_entry_ids, "route": c.route,
                 "locator": next((facts[i].locator for i in c.fact_ids if i in facts), "")}
            if doc else {"type": "entries", "entry_ids": c.scheme_entry_ids, "route": c.route},
            summary=f"{c.name.replace('_', ' ').capitalize()} ({label}): {c.summary}."))
    for role in case.roles:
        if role.role in ("preparer", "approver", "declared_interest", "undeclared_interest"):
            continue
        for fid in role.fact_ids[:1]:
            f = facts.get(fid)
            if f is None or f.person_id != case.person_id:
                continue
            items.append(EvidenceItem(kind="supporting", source="document", level=2,
                                      ref={"type": "document", "document_id": f.document_id, "locator": f.locator,
                                           "entry_ids": f.entry_ids},
                                      summary=f"{f.doc_kind} {f.document_id}: {who} {ROLE_TEXT.get(role.role, role.role)}: "
                                              f"\"{f.quote}\"."))
    for m in case.motive_facts:
        items.append(EvidenceItem(kind="supporting", source="document", level=3,
                                  ref={"type": "document", "document_id": m.document_id, "locator": m.locator},
                                  summary=f"{m.doc_kind} {m.document_id} states a motive: \"{m.quote}\"."))
    for c in case.counter:
        items.append(EvidenceItem(kind="counter", source=c.source, level=max(1, min(4, c.level)), ref=c.ref,
                                  summary=c.question + (f" (answered: {c.answer})" if c.answered_by else "")))
    return items


def not_to_blame(case: "CaseFile") -> str | None:
    from auditclue.gate import present, unanswered

    if case.status in ("ready", "held", "strong_candidate"):
        return None
    clearing = [c for c in unanswered(case) if c.clears]
    if case.status == "cleared" and clearing:
        return "; ".join(dict.fromkeys(c.because or c.question for c in clearing[:2]))
    if "own_benefit" in present(case):
        return None  # an unproven benefit is not a reason to call anyone innocent
    names = case.role_names()
    if "approver" in names and case.hypothesis.control_violation:
        return None
    parts = []
    keyed, approved = _entry_count(case, "preparer"), _entry_count(case, "approver")
    if keyed:
        parts.append(f"keyed {keyed} entr{'y' if keyed == 1 else 'ies'}")
    if approved:
        parts.append(f"approved {approved} entr{'y' if approved == 1 else 'ies'}")
    parts += [VERBS[r.role] for r in case.roles if r.role in VERBS]
    subject = case.hypothesis.subject_name or case.hypothesis.subject_id or "the counterparty"
    did = ", ".join(dict.fromkeys(parts)) if parts else f"appears on the ledger lines for {subject}"
    as_title = f" as {case.title}" if case.title else ""
    missing = "an interest, request, receipt or instruction" if names <= {"preparer", "approver"} else \
        "money owed to someone else routed to them, or an own benefit in a contradicted amount"
    return f"{did}{as_title}; no document shows {missing}"


def _entry_count(case: "CaseFile", role_name: str) -> int:
    role = next((r for r in case.roles if r.role == role_name), None)
    if role is None:
        return 0
    entries = set(role.entry_ids)
    facts = {f.fact_id: f for f in case.supporting}
    for fid in role.fact_ids:
        if fid in facts:
            entries |= set(facts[fid].entry_ids) & set(case.hypothesis.entry_ids)
    return len(entries)
