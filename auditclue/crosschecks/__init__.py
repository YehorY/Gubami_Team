"""Document cross-checks: facts from different documents (and the ledger) that contradict each other.

Each check compares what one document states with what another states, e.g. the account a payment went
to against the account in the payee's master record and against who the bank says holds it. A cross-check
never accuses anyone: it returns a `Mismatch` naming what disagrees with what, in which documents, and
the persons those documents name; `mismatches_to_leads` turns them into new leads to investigate.

Checks are generic over fact kinds: each declares the fact kinds it needs and is skipped (and reported
as skipped) when they are absent. Windows and thresholds come from the data, never from constants.

Package layout (split from one module once it passed ~400 lines):
- base.py      Mismatch, registry, value helpers, derived records, Ledger (ledger + access rights)
- context.py   Context: indexes (payments, master accounts, holders, changes) and person links
- accounts.py  payee_account_vs_master, payee_account_held_by_other, bank_change_before_payment
- amounts.py   amount_vs_bank_or_ledger, payment_account_vs_bank, claim_above_receipt
- leavers.py   leaver_paid_or_reactivated
- parties.py   requester_accepted_no_stores, registry_owner_is_employee,
               registry_owner_household_or_address, possible_relative_or_alias

    python -m auditclue.crosschecks practice      # offline: cached facts + local ledger, no API calls
"""

import hashlib
import sys
from dataclasses import dataclass, field

from auditclue.crosschecks.base import REGISTRY, Mismatch, crosscheck
from auditclue.crosschecks.context import Context
from auditclue.facts import Fact
from auditclue.models import Lead
from auditclue.people import PeopleGraph

from auditclue.crosschecks import accounts, amounts, leavers, parties  # noqa: E402,F401  (registers the checks)
from auditclue.crosschecks import periods  # noqa: E402,F401  (statement-scheme checks, task 16)
from auditclue.crosschecks import purchasing  # noqa: E402,F401  (orders, prices, receipts, counts: task 19b)
from auditclue.crosschecks import journals, related, stock  # noqa: E402,F401  (task 48: journal-only schemes, scrapped stock, billed twice, related party)

__all__ = ["REGISTRY", "CrosscheckRun", "Mismatch", "crosscheck", "mismatches_to_leads", "run_crosschecks",
           "run_crosschecks_report"]


@dataclass
class CrosscheckRun:
    mismatches: list[Mismatch] = field(default_factory=list)
    ran: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # check -> why it was skipped
    notes: dict[str, list[str]] = field(default_factory=dict)  # check -> pairs not compared, and why


def _missing(needs: tuple[tuple[str, ...], ...], kinds: set[str], has_ledger: bool) -> list[str]:
    missing = []
    for options in needs:
        present = any(k in kinds or (k == "ledger" and has_ledger) for k in options)
        if not present:
            missing.append(" or ".join(options))
    return missing


def run_crosschecks_report(facts: list[Fact], db, people: PeopleGraph | None) -> CrosscheckRun:
    """Run every registered check; report which ran and which were skipped (and why)."""
    ctx = Context(facts, db, people)
    run = CrosscheckRun()
    for name, spec in REGISTRY.items():
        missing = _missing(spec.needs, ctx.kinds, db is not None)
        if missing:
            run.skipped[name] = "needs fact kind(s) " + "; ".join(missing) + ": none in the facts"
            continue
        run.ran.append(name)
        merged: dict[tuple[str, str], Mismatch] = {}
        for m in spec.func(ctx):  # the same finding read from two rows or two copies of a document: one mismatch
            key = (m.check, m.description)
            if key in merged:
                kept = merged[key]
                for field_name in ("fact_ids", "document_ids", "entry_ids"):
                    values = getattr(kept, field_name)
                    values += [v for v in getattr(m, field_name) if v not in values]
            else:
                merged[key] = m
        run.mismatches.extend(merged.values())
    run.notes = {k: v for k, v in ctx.notes.items() if v}
    run.mismatches.sort(key=lambda m: (-m.severity_hint, m.check, m.document_ids, m.description, m.fact_ids))
    return run


def run_crosschecks(facts: list[Fact], db, people: PeopleGraph | None) -> list[Mismatch]:
    """All mismatches, strongest first. `db` (the case's chDB session) may be None: ledger parts are skipped."""
    return run_crosschecks_report(facts, db, people).mismatches


def mismatches_to_leads(mismatches: list[Mismatch]) -> list[Lead]:
    leads = []
    for m in mismatches:
        # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 (content id, not security)
        digest = hashlib.sha1(",".join(sorted(m.fact_ids)).encode(), usedforsecurity=False).hexdigest()[:10]
        pattern = f"crosscheck:{m.check}"
        leads.append(Lead(
            lead_id=f"{pattern}-{digest}", pattern=pattern, entry_ids=list(m.entry_ids),
            counterparties=list(m.counterparties), candidate_person_ids=list(m.persons),
            proving_document_kinds=list(m.document_kinds), strength=m.severity_hint,
            innocent_checks=list(m.innocent_checks), summary=m.description,
        ))
    return leads


def main(argv: list[str] | None = None) -> int:
    from auditclue.ingest import open_db
    from auditclue.reader import StaffDirectory, read_all
    from auditclue.config import case_dir

    dataset = (argv or sys.argv[1:] or ["practice"])[0]
    staff = StaffDirectory.load(case_dir(dataset) / "records" / "company" / "staff-directory.csv")
    facts = read_all(dataset, staff, llm=None)
    db = open_db(dataset)
    try:
        people = PeopleGraph.load(db)
        run = run_crosschecks_report(facts, db, people)
    finally:
        db.close()
    print(f"{len(facts)} facts; checks run: {len(run.ran)}; skipped: {len(run.skipped)}")
    for name, why in run.skipped.items():
        print(f"  skipped {name}: {why}")
    for m in run.mismatches:
        print(f"\n[{m.severity_hint:.2f}] {m.check}: {m.description}")
        print(f"  components {m.severity_components}")
        print(f"  entries {m.entry_ids}  documents {m.document_ids}")
        print(f"  candidates {m.person_roles}  context {m.context_roles}  names {m.names}")
        print(f"  innocent checks: {m.innocent_checks}")
    for name, notes in run.notes.items():
        for note in notes:
            print(f"  note {name}: {note}")
    return 0
