"""Task 31: security checks that belong to no single module's tests."""
import json
import re
import subprocess
from pathlib import Path

import pytest

from auditclue.research import CaseTerms, TavilySearch, UnsafeQuery, check_query, good_sources
from tests.test_research import PLACES_TERMS

REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("url", ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<script>x</script>",
                                 "vbscript:x", "file:///etc/passwd", "//evil.example/x", "https://", "ftp://x.example/a"])
def test_search_results_that_are_not_web_pages_are_dropped(tmp_path, url):
    assert good_sources([url, "https://www.acfe.com/x"]) == ["https://www.acfe.com/x"]
    search = TavilySearch("k", tmp_path, terms=PLACES_TERMS, max_searches=0)
    assert search._keep([{"url": url}, {"url": "https://example.org/a"}]) == [{"url": "https://example.org/a"}]


# The research firewall after NFKC, format-character removal and accent folding, and against other scripts
# (tests/test_research.py has the first set); every spelling of a case name must stay blocked.
@pytest.mark.parametrize("query", [
    "Brook‍fane", "Brook⁠fane", "Brook͏fane", "Brookfáne", "Brοokfane",
    "Brook\U000e0020fane", "‮Brookfane‬", "Brook᠎fane", "Brookᅟfane", "Brookㅤfane",
    "Brook⠀fane", "Bʀookfane", "Brookfanе", "Brookfɑne", "Quill​mont",
    "Brook︀fane", "Brook\U000e0100fane", "Brook fane", "Brook fane", "ℬrookfane",
    "Brookfane\x00", "Tarn​ham", "7391​24",
])
def test_firewall_blocks_unicode_spellings_of_case_names(query):
    with pytest.raises(UnsafeQuery):
        check_query(query, PLACES_TERMS)


DOC_TERMS = PLACES_TERMS.merged(CaseTerms(document_orgs=["Frank Miller", "Silver Oak Bank", "Grace Baker",
                                                         "Head Office", "Northwind Holdings Ltd"]))


@pytest.mark.parametrize("query", ["Frank Miller severance", "payments to grace baker", "Silver Oak Bank loan",
                                   "silver-oak bank", "Northwind invoices"])
def test_firewall_blocks_document_parties_named_with_ordinary_words(query):
    with pytest.raises(UnsafeQuery):
        check_query(query, DOC_TERMS)


@pytest.mark.parametrize("query", ["supplier paid from head office account", "bank loan covenant breach",
                                   "severance paid to a second account"])
def test_firewall_still_lets_generic_words_through(query):
    check_query(query, DOC_TERMS)


def test_env_example_has_placeholders_only():
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    for line in example.splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        name, _, value = line.partition("=")
        assert re.fullmatch(r"[A-Z0-9_]+", name.strip()), line
        assert re.fullmatch(r"(your|generate)-[a-z-]+|\+440+|", value.strip()), f"{name} is not a placeholder"


def test_gitignore_covers_env_state_and_journals():
    def ignored(path: str) -> bool:
        return subprocess.run(["git", "check-ignore", "-q", "--no-index", path], cwd=REPO).returncode == 0

    for path in (".env", ".env.local", ".env.production", "web/.env.local", "data/practice/db/x",
                 "data/practice/state/clickhouse_queries.jsonl", "data/practice/state/clickhouse_stats.json",
                 "data/final/state/x.json", "data/final/raw/ledger.csv.gz", "data/final/documents/doc-1__x.pdf",
                 "out/approvals.jsonl", "data/practice/state/approvals.jsonl", "runs/x/research_lookups.jsonl"):
        assert ignored(path), path
    assert not ignored(".env.example")


def test_journal_lines_hold_only_query_metadata(tmp_path, monkeypatch):
    from chdb import session as chs

    from auditclue import chlog

    monkeypatch.setenv("AUDIT_CLUE_TOKEN", "tok-should-never-appear-0123456789")
    db = chlog.wrap(chs.Session(), tmp_path)
    try:
        db.query("SELECT 1", "CSV")
    finally:
        db.close()
    rows = [json.loads(x) for x in (tmp_path / chlog.JOURNAL).read_text().splitlines()]
    assert rows and all(set(r) <= {"ts", "pid", "label", "sql", "ms", "rows", "rows_read", "bytes_read", "error"}
                        for r in rows)
    assert "tok-should-never-appear" not in (tmp_path / chlog.JOURNAL).read_text()
