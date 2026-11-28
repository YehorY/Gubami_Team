"""Task 43: web research on public fraud cases for the training suite, through auditclue.research.TavilySearch.

Every query goes through `check_query` with the practice case's names as the firewall (`load_case_terms`), is cached
under research/cache/ (a cached query is free and offline) and is appended to research/training_queries.jsonl with the
result URLs. The API key comes from the environment or .env via `load_settings` and is never printed.

    uv run python scripts/training_research.py "<generic query about a public case or mechanics>" [...]
    uv run python scripts/training_research.py --list            # the queries made so far

Prints title, URL and the first characters of each result. At most MAX_LIVE uncached searches per process.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime

from auditclue.config import REPO_ROOT, load_settings
from auditclue.research import RESEARCH_DIR, TavilySearch, UnsafeQuery, load_case_terms

LOG = RESEARCH_DIR / "training_queries.jsonl"
MAX_LIVE = 40  # task 43 budget over the whole task; the log is checked so a rerun cannot exceed it
SNIPPET = 900


def live_used() -> int:
    if not LOG.exists():
        return 0
    return sum(1 for line in LOG.read_text(encoding="utf-8").splitlines() if line and json.loads(line).get("live"))


def main(argv: list[str]) -> int:
    if argv == ["--list"]:
        for line in LOG.read_text(encoding="utf-8").splitlines() if LOG.exists() else []:
            row = json.loads(line)
            print(("LIVE " if row["live"] else "cache"), row["query"])
        print(f"live searches used: {live_used()} of {MAX_LIVE}")
        return 0
    settings = load_settings()
    terms = load_case_terms("practice")  # the firewall: no practice name, place or number may reach a query
    left = MAX_LIVE - live_used()
    search = TavilySearch(settings.tavily_key, RESEARCH_DIR / "cache", terms=terms, max_searches=max(0, left))
    for query in argv:
        cached = search.is_cached(query)
        try:
            results = search.search(query)
        except UnsafeQuery as exc:
            print(f"REFUSED by the firewall ({exc.rule}): rephrase generically", file=sys.stderr)
            continue
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.now(UTC).isoformat(timespec="seconds"), "query": query,
                                 "live": not cached, "urls": [r.get("url") for r in results]}) + "\n")
        print(f"=== {query}  ({'cache' if cached else 'live'})")
        for r in results:
            print(f"--- {r.get('title')}\n    {r.get('url')}\n    {(r.get('content') or '')[:SNIPPET]}")
    print(f"live searches used: {live_used()} of {MAX_LIVE}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(REPO_ROOT))
    raise SystemExit(main(sys.argv[1:]))
