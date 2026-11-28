"""python -m auditclue.leads <dataset> [top]: lead counts per pattern and the strongest leads of each."""

import sys
import time
from collections import Counter

from auditclue.ingest import open_db
from auditclue.leads import FINDERS, run_all
from auditclue.people import PeopleGraph


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m auditclue.leads <dataset> [top]", file=sys.stderr)
        return 2
    top = int(argv[1]) if len(argv) > 1 else 5
    started = time.perf_counter()
    db = open_db(argv[0])
    try:
        people = PeopleGraph.load(db)
        leads, skipped = run_all(db, people)
    finally:
        db.close()
    elapsed = time.perf_counter() - started
    counts = Counter(lead.pattern for lead in leads)
    print(f"{len(leads)} leads in {elapsed:.1f}s; skipped: {', '.join(skipped) or 'none'}")
    for name in FINDERS:
        if name in skipped:
            continue
        print(f"\n== {name}: {counts.get(name, 0)} leads")
        for lead in [lead for lead in leads if lead.pattern == name][:top]:
            print(f"- [{lead.strength:.2f}] {lead.lead_id} entries={len(lead.entry_ids)} "
                  f"persons={','.join(lead.candidate_person_ids)}\n  {lead.summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
