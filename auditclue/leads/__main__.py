"""python -m auditclue.leads <dataset> [top]: lead counts per pattern and the strongest leads of each."""

import sys
import time
from collections import Counter

from auditclue.ingest import open_db
from auditclue.leads import FINDERS, coverage, prepared, run_all
from auditclue.people import PeopleGraph


def _pct(value) -> str:
    return "-" if value is None else f"{value:.0%}"


def print_coverage(report: dict) -> None:
    roles = report["roles"]
    print(f"Coverage ({roles['method']} roles: invoices {roles['invoice_sources']}, "
          f"payments {roles['payment_sources']}; approvers with a limit {_pct(report['approver_with_limit'])})")
    print(f"  {'source':<24}{'entries':>9}{'supplier':>10}{'customer':>10}{'emp no':>8}{'inv no':>8}{'linked':>8}{'refd':>8}")
    for source, row in report["sources"].items():
        print(f"  {source:<24}{row['entries']:>9}{_pct(row['supplier_matched']):>10}"
              f"{_pct(row['customer_matched']):>10}{_pct(row['employee_no_matched']):>8}"
              f"{_pct(row['invoice_number']):>8}{_pct(row['payments_linked']):>8}"
              f"{_pct(row['payments_referenced']):>8}")


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m auditclue.leads <dataset> [top]", file=sys.stderr)
        return 2
    top = int(argv[1]) if len(argv) > 1 else 5
    started = time.perf_counter()
    db = open_db(argv[0])
    try:
        people = PeopleGraph.load(db)
        with prepared(db):  # build the shared tables once for coverage and the finders
            try:
                report = coverage(db)
            except Exception as exc:  # the report is a diagnostic; never let it stop the run
                report, report_error = None, f"{type(exc).__name__}: {exc}"
            leads, skipped = run_all(db, people, coverage_report=report)
    finally:
        db.close()
    elapsed = time.perf_counter() - started
    counts = Counter(lead.pattern for lead in leads)
    if report is None:
        print(f"Coverage: failed — {report_error}")
    else:
        print_coverage(report)
    print(f"{len(leads)} leads in {elapsed:.1f}s; skipped: {', '.join(skipped) or 'none'}")
    for name in FINDERS:
        if name in skipped:
            continue
        print(f"\n== {name}: {counts.get(name, 0)} leads")
        for lead in [lead for lead in leads if lead.pattern == name][:top]:
            print(f"- [{lead.strength:.2f}] {lead.lead_id} request={lead.request_entry_id} "
                  f"entries={len(lead.entry_ids)} "
                  f"persons={','.join(lead.candidate_person_ids)}\n  {lead.summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
