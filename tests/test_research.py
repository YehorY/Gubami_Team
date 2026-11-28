"""Scheme research: Tavily searches (fake transport) structured by an LLM (fake); no network."""

import hashlib
import json

import httpx
import pytest

from auditclue.config import Settings
from auditclue.research import (
    AnomalyMatch,
    AnomalySummary,
    DedupPlan,
    MergeGroup,
    Scheme,
    SchemeBatch,
    SchemeDraft,
    Suggestion,
    SuggestionList,
    UnsafeQuery,
    build_catalog,
    check_query,
    coverage_for,
    load_catalog,
    research_anomaly,
    write_scheme_gaps,
)

KEY = "tvly-secret-key"
SETTINGS = Settings(token="", gemini_keys=["g"], tavily_key=KEY)


def url_for(query: str, n: int) -> str:
    return f"https://example.org/{hashlib.sha1(query.encode()).hexdigest()[:8]}/{n}"


class FakeTavily:
    """Answers every search with two results whose URLs depend on the query."""

    def __init__(self):
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        query = json.loads(request.content)["query"]
        results = [
            {"title": f"t{n}", "url": url_for(query, n), "content": f"about {query}", "score": 0.9}
            for n in (1, 2)
        ]
        return httpx.Response(200, json={"query": query, "results": results, "request_id": "r"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    @property
    def queries(self) -> list[str]:
        return [json.loads(r.content)["query"] for r in self.requests]


def no_network(request):
    raise AssertionError(f"unexpected network call: {request.url}")


class FakeLLM:
    """Returns canned objects per schema; records every call."""

    def __init__(self, **handlers):
        self.handlers = handlers
        self.calls: list[tuple[type, list]] = []

    def extract(self, parts, schema):
        self.calls.append((schema, parts))
        handler = self.handlers[schema.__name__]
        return handler(parts) if callable(handler) else handler

    def count(self, schema) -> int:
        return sum(1 for s, _ in self.calls if s is schema)


def urls_in(parts) -> list[str]:
    text = "\n".join(p for p in parts if isinstance(p, str))
    return [line.split("URL: ", 1)[1].strip() for line in text.splitlines() if line.startswith("URL: ")]


def batch_from(parts) -> SchemeBatch:
    """Two schemes per batch: a shared 'Shell company' (same meaning everywhere) and one unique."""
    urls = urls_in(parts)
    tag = urls[0].split("/")[3]
    return SchemeBatch(schemes=[
        SchemeDraft(name="Shell company billing", description="fake vendor invoices",
                    ledger_signals=["payments to new vendor"], proving_documents=["vendor_master"],
                    innocent_lookalikes=["new genuine supplier"], source_urls=[urls[0]]),
        SchemeDraft(name=f"Scheme {tag}", description="unique", ledger_signals=["s"],
                    proving_documents=["registry_extract"], innocent_lookalikes=[],
                    source_urls=[urls[1], "https://invented.example/not-in-results"]),
        SchemeDraft(name="No sources", description="dropped", ledger_signals=[], proving_documents=[],
                    innocent_lookalikes=[], source_urls=["https://invented.example/x"]),
    ])


def no_merges(parts) -> DedupPlan:
    return DedupPlan(groups=[])


# --- query safety -------------------------------------------------------------------------------


@pytest.mark.parametrize("query", [
    "payment approved by p-00294",
    "invoices from supplier-00031 paid early",
    "customer-000641 refunds",
    "wire to ACCT-680687177429",
    "entry GJ-2025-0000874 reversed",
    "employee 541303 claims",
    "money sent to emil k. merwood",
    "Belley Seals invoices",
])
def test_check_query_rejects_case_names_and_ids(query):
    with pytest.raises(UnsafeQuery):
        check_query(query, forbidden_terms=["Emil K. Merwood", "Belley Seals Co", "Belley Seals"])


def test_check_query_accepts_generic_description():
    check_query("severance paid to an account held by another employee", forbidden_terms=["Emil K. Merwood"])


def test_unsafe_message_does_not_echo_the_query():
    with pytest.raises(UnsafeQuery) as info:
        check_query("money sent to Emil K. Merwood", forbidden_terms=["Emil K. Merwood"])
    assert "Merwood" not in str(info.value)


# --- catalog ------------------------------------------------------------------------------------


QUERIES = ["billing schemes shell companies", "ghost employee payroll fraud", "channel stuffing"]


def test_build_catalog_structures_dedups_saves_and_caches(tmp_path):
    tavily = FakeTavily()
    llm = FakeLLM(SchemeBatch=batch_from, DedupPlan=no_merges)

    catalog = build_catalog(SETTINGS, llm, root=tmp_path, queries=QUERIES, transport=tavily.transport)

    assert tavily.queries == QUERIES
    names = [s.name for s in catalog]
    assert names.count("Shell company billing") == 1  # exact-name duplicates merged
    assert "No sources" not in names  # a scheme without a source from the results is dropped
    shell = next(s for s in catalog if s.name == "Shell company billing")
    assert shell.sources == [url_for(q, 1) for q in QUERIES]
    for scheme in catalog:
        assert scheme.sources and all(u.startswith("https://example.org/") for u in scheme.sources)
    assert len({s.scheme_id for s in catalog}) == len(catalog)

    request = tavily.requests[0]
    assert request.url == "https://api.tavily.com/search"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body == {"query": QUERIES[0], "search_depth": "advanced", "max_results": 5, "include_answer": False}

    cache = tmp_path / "cache" / f"{hashlib.sha256(QUERIES[0].encode()).hexdigest()}.json"
    assert cache.exists()
    for path in (tmp_path / "cache").iterdir():
        assert KEY not in path.read_text()

    assert load_catalog(tmp_path / "catalog.json") == catalog

    # second build: every query is cached, the network is never touched, extractions are reused
    llm_calls = len(llm.calls)
    again = build_catalog(SETTINGS, llm, root=tmp_path, queries=QUERIES, transport=httpx.MockTransport(no_network))
    assert again == catalog
    assert len(llm.calls) == llm_calls


def test_dedup_pass_merges_schemes_with_the_same_meaning(tmp_path):
    def merge_unique(parts):
        text = "\n".join(parts)
        ids = [line.split(" | ")[0].strip() for line in text.splitlines() if " | Scheme " in line]
        return DedupPlan(groups=[MergeGroup(ids=ids, name="Merged scheme", description="one meaning")])

    llm = FakeLLM(SchemeBatch=batch_from, DedupPlan=merge_unique)
    catalog = build_catalog(SETTINGS, llm, root=tmp_path, queries=QUERIES, transport=FakeTavily().transport)

    assert sorted(s.name for s in catalog) == ["Merged scheme", "Shell company billing"]
    merged = next(s for s in catalog if s.name == "Merged scheme")
    assert merged.description == "one meaning"
    assert merged.sources == [url_for(q, 2) for q in QUERIES]
    assert merged.proving_documents == ["registry_extract"]


def test_dedup_pass_drops_out_of_scope_schemes(tmp_path):
    def drop_unique(parts):
        text = "\n".join(parts)
        ids = [line.split(" | ")[0].strip() for line in text.splitlines() if " | Scheme " in line]
        return DedupPlan(groups=[], out_of_scope_ids=ids)

    llm = FakeLLM(SchemeBatch=batch_from, DedupPlan=drop_unique)
    catalog = build_catalog(SETTINGS, llm, root=tmp_path, queries=QUERIES, transport=FakeTavily().transport)

    assert [s.name for s in catalog] == ["Shell company billing"]


def test_search_cap_stops_further_searches(tmp_path):
    tavily = FakeTavily()
    llm = FakeLLM(SchemeBatch=batch_from, DedupPlan=no_merges)

    build_catalog(SETTINGS, llm, root=tmp_path, queries=QUERIES[:1], transport=tavily.transport)
    catalog = build_catalog(SETTINGS, llm, root=tmp_path, queries=QUERIES, max_searches=1,
                            transport=tavily.transport)

    # first query came from the cache (free), only one more network search allowed
    assert tavily.queries == [QUERIES[0], QUERIES[1]]
    assert any(url_for(QUERIES[1], 1) in s.sources for s in catalog)
    assert not any(url_for(QUERIES[2], 1) in s.sources for s in catalog)


def test_catalog_queries_are_fixed_safe_and_within_cap():
    from auditclue.research import CATALOG_QUERIES

    assert 20 <= len(CATALOG_QUERIES) <= 40
    assert len(set(CATALOG_QUERIES)) == len(CATALOG_QUERIES)
    for query in CATALOG_QUERIES:
        check_query(query)


def test_build_catalog_rejects_unsafe_query_before_searching(tmp_path):
    tavily = FakeTavily()
    llm = FakeLLM(SchemeBatch=batch_from, DedupPlan=no_merges)
    with pytest.raises(UnsafeQuery):
        build_catalog(SETTINGS, llm, root=tmp_path, queries=["fraud by p-00001"], transport=tavily.transport)
    assert tavily.requests == []


def test_coverage_mapping():
    assert coverage_for("Duplicate payment of invoices") == ["duplicate_payment"]
    assert coverage_for("Split purchases to avoid approval limits") == ["split_under_limit"]
    assert "fast_payment" in coverage_for("Shell company (fictitious vendor) billing")
    assert coverage_for("Channel stuffing") == []
    # document cross-checks count as detectors too
    assert "payee_account_held_by_other" in coverage_for("Ghost Employee Scheme")
    assert "claim_above_receipt" in coverage_for("Overstated expenses")
    assert "registry_owner_is_employee" in coverage_for("Procurement Conflict of Interest")
    assert "bank_change_before_payment" in coverage_for("Vendor Bank Account Change Fraud")
    assert "amount_vs_bank_or_ledger" in coverage_for("Altered Check / Check Washing")


# --- anomaly lookup -----------------------------------------------------------------------------


def make_catalog() -> list[Scheme]:
    return [
        Scheme(scheme_id="ghost-employee", name="Ghost employee", description="pay to a fake worker",
               ledger_signals=["pay after leave date"], proving_documents=["personnel_file", "payslip"],
               innocent_lookalikes=["final pay"], sources=["https://a.example/1", "https://b.example/2"]),
        Scheme(scheme_id="channel-stuffing", name="Channel stuffing", description="x", ledger_signals=[],
               proving_documents=[], innocent_lookalikes=[], sources=["https://c.example/3"]),
    ]


def test_research_anomaly_uses_catalog_without_searching(tmp_path):
    llm = FakeLLM(AnomalyMatch=AnomalyMatch(matching_scheme_ids=["ghost-employee", "made-up"],
                                            summary="Matches a ghost employee scheme."))
    description = "salary paid after the leave date to an account of another employee"

    result = research_anomaly(description, SETTINGS, llm, catalog=make_catalog(), root=tmp_path,
                              transport=httpx.MockTransport(no_network))

    assert result.known is True
    assert result.matching_scheme_ids == ["ghost-employee"]
    assert result.sources == ["https://a.example/1", "https://b.example/2"]
    assert result.summary == "Matches a ghost employee scheme."
    cached = tmp_path / "anomalies" / f"{hashlib.sha256(description.encode()).hexdigest()}.json"
    assert cached.exists()

    # cached: no LLM call the second time
    again = research_anomaly(description, SETTINGS, FakeLLM(), catalog=make_catalog(), root=tmp_path,
                             transport=httpx.MockTransport(no_network))
    assert again == result


def test_research_anomaly_searches_once_when_nothing_matches(tmp_path):
    tavily = FakeTavily()

    def summarise(parts):
        urls = urls_in(parts)
        return AnomalySummary(summary="Looks like a known wire tampering pattern.",
                              source_urls=[urls[0], "https://invented.example/x"])

    llm = FakeLLM(AnomalyMatch=AnomalyMatch(matching_scheme_ids=[], summary=""), AnomalySummary=summarise)
    description = "wire amount on the instruction differs from the bank statement"

    result = research_anomaly(description, SETTINGS, llm, catalog=make_catalog(), root=tmp_path,
                              transport=tavily.transport)

    assert len(tavily.requests) == 1
    assert description in tavily.queries[0]
    assert result.known is False
    assert result.matching_scheme_ids == []
    assert result.summary == "Looks like a known wire tampering pattern."
    assert result.sources == [url_for(tavily.queries[0], 1)]


def test_research_anomaly_rejects_unsafe_description(tmp_path):
    llm = FakeLLM()
    with pytest.raises(UnsafeQuery):
        research_anomaly("severance sent to Freya B. Winley", SETTINGS, llm, catalog=make_catalog(),
                         root=tmp_path, forbidden_terms=["Freya B. Winley"],
                         transport=httpx.MockTransport(no_network))
    with pytest.raises(UnsafeQuery):
        research_anomaly("payment GJ-2025-0012322 to ACCT-630742710076", SETTINGS, llm, catalog=make_catalog(),
                         root=tmp_path, transport=httpx.MockTransport(no_network))
    assert llm.calls == []
    assert not (tmp_path / "anomalies").exists()


# --- gaps report --------------------------------------------------------------------------------


def test_write_scheme_gaps_lists_uncovered_by_source_count(tmp_path):
    catalog = [
        Scheme(scheme_id="a", name="Few sources", description="d", ledger_signals=["la"],
               proving_documents=["pa"], innocent_lookalikes=[], sources=["https://x/1"]),
        Scheme(scheme_id="b", name="Many sources", description="d", ledger_signals=["lb"],
               proving_documents=["pb"], innocent_lookalikes=[],
               sources=["https://x/1", "https://x/2", "https://x/2"]),
        Scheme(scheme_id="c", name="Covered", description="d", ledger_signals=[], proving_documents=[],
               innocent_lookalikes=[], sources=["https://x/1", "https://x/2", "https://x/3"],
               covered_by=["duplicate_payment"]),
    ]
    llm = FakeLLM(SuggestionList=SuggestionList(suggestions=[
        Suggestion(scheme_id="a", approach="document cross-check", reason="needs receipts"),
        Suggestion(scheme_id="b", approach="ledger finder", reason="visible in amounts"),
    ]))
    out = tmp_path / "scheme_gaps.md"

    write_scheme_gaps(catalog, out, llm, cache_dir=tmp_path / "extracted")
    write_scheme_gaps(catalog, out, FakeLLM(), cache_dir=tmp_path / "extracted")  # suggestions cached

    text = out.read_text()
    assert "Covered" not in text
    assert text.index("Many sources") < text.index("Few sources")
    assert "2 sources" in text and "1 source" in text
    assert "lb" in text and "pb" in text
    assert "ledger finder: visible in amounts" in text
    assert "document cross-check: needs receipts" in text
