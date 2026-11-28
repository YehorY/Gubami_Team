"""Scheme research: Tavily searches (fake transport) structured by an LLM (fake); no network.

All names, IDs and employee numbers here are synthetic.
"""

import hashlib
import json

import httpx
import pytest

from auditclue import research
from auditclue.config import Settings
from auditclue.research import (
    CLUSTERS,
    REVIEW,
    UNDETECTABLE,
    AnomalyMatch,
    AnomalySummary,
    CaseTerms,
    DedupPlan,
    MergeGroup,
    Scheme,
    SchemeBatch,
    SchemeDraft,
    SearchCapReached,
    UnsafeQuery,
    apply_review,
    build_catalog,
    check_query,
    load_case_terms,
    load_catalog,
    query_key,
    research_anomaly,
    write_scheme_gaps,
)

KEY = "tvly-secret-key"
SETTINGS = Settings(token="", gemini_keys=["g"], tavily_key=KEY)
TERMS = CaseTerms(persons=["Talia R. Brookfane"], companies=["Quillmont Gaskets LLC"], employee_numbers=["739124"])


def url_for(query: str, n: int) -> str:
    return f"https://site{n}.example.org/{hashlib.sha1(query.encode()).hexdigest()[:8]}"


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
    tag = urls[0].rsplit("/", 1)[1]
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
    # names, in any spelling (Important 1)
    "Talia Brookfane severance",
    "Brookfane severance to other account",
    "Brookfane, Talia",
    "Talia R Brookfane",
    "Talia  R.  Brookfane",
    "severance for Talia paid elsewhere",
    "BROOKFANE expense claims",
    "Quillmont Gaskets paid fast",
    "Quillmont invoices",
    "Quillmont-Gaskets-LLC",
    "quillmont gaskets llc",
    # IDs, exact and variants (Important 3)
    "payment approved by p-04242",
    "p 04242", "p_04242", "p–04242", "_p-04242",
    "supplier-09216", "supplier 09216", "supplier09216",
    "customer-007641", "customer 007641",
    "wire to ACCT-987654321012", "ACCT987654321012", "acct 987654321012",
    "account 987654321012",
    "entry GJ-2025-0000874 reversed", "GJ 2025 00123", "gj_2025_00123",
    "document doc-1a2b3c4d5e6f", "doc 1a2b3c4d5e6f",
    "employee 739124 claims", "employee 739 124", "739-124",
])
def test_check_query_rejects_case_names_and_ids(query):
    with pytest.raises(UnsafeQuery):
        check_query(query, TERMS)


@pytest.mark.parametrize("query", [
    "severance paid to an account held by another employee",
    "payments in 202504",
    "payment of 100000",
    "amount 123456.78",
    "tier p-1 supplier",
    "gaskets paid fast",  # a generic word from a company name is not identifying
    "invoices from a supplier paid within days",
])
def test_check_query_accepts_generic_description(query):
    check_query(query, TERMS)


def test_unsafe_message_does_not_echo_the_query():
    with pytest.raises(UnsafeQuery) as info:
        check_query("money sent to Talia Brookfane", TERMS)
    assert "Brookfane" not in str(info.value) and "Talia" not in str(info.value)


def test_case_terms_from_names_splits_people_and_companies():
    terms = CaseTerms.from_names(["Talia R. Brookfane", "Quillmont Gaskets LLC"])
    assert terms.persons == ["Talia R. Brookfane"] and terms.companies == ["Quillmont Gaskets LLC"]
    with pytest.raises(UnsafeQuery):
        check_query("Quillmont paid", terms)


def test_load_case_terms_reads_dataset_records(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    company = tmp_path / "final" / "records" / "company"
    company.mkdir(parents=True)
    (company / "staff-directory.csv").write_text(
        "Record,Staff directory\nNumber,Staff directory\n\nPerson ID,Employee no,Name,Title\n"
        "p-04242,739124,Talia R. Brookfane,Clerk\n")
    (company / "supplier-list.csv").write_text("Record,Supplier list\n\nSupplier ID,Name,City\n"
                                               "supplier-09216,Quillmont Gaskets LLC,Nowhere\n")
    (company / "customer-list.csv").write_text("Record,Customer list\n\nCustomer ID,Name,City\n"
                                               "customer-007641,Varnhollow Ores Inc,Nowhere\n")

    terms = load_case_terms("final")

    assert terms.persons == ["Talia R. Brookfane"]
    assert terms.companies == ["Quillmont Gaskets LLC", "Varnhollow Ores Inc"]
    assert terms.employee_numbers == ["739124"]


def test_load_case_terms_refuses_without_records(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    with pytest.raises(RuntimeError):
        load_case_terms("final")


def test_cli_anomaly_refuses_without_case_names(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(research, "live_llm", lambda settings: pytest.fail("LLM must not be built"))
    with pytest.raises(RuntimeError):
        research.main(["anomaly", "final", "severance paid to another employee's account"])
    assert research.main(["anomaly", "severance paid to another employee's account"]) == 2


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
        assert scheme.sources and all(".example.org/" in u for u in scheme.sources)
        assert scheme.documents_basis == "suggested_by_model"
        assert scheme.reviewed is False  # synthetic schemes are not in the review map
    assert len({s.scheme_id for s in catalog}) == len(catalog)

    request = tavily.requests[0]
    assert request.url == "https://api.tavily.com/search"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body == {"query": QUERIES[0], "search_depth": "advanced", "max_results": 5, "include_answer": False}

    cache = tmp_path / "cache" / f"{query_key(QUERIES[0])}.json"
    assert cache.exists()
    for path in (tmp_path / "cache").iterdir():
        assert KEY not in path.read_text()

    saved = json.loads((tmp_path / "catalog.json").read_text())
    assert "suggested" in saved["about"]["proving_documents"]
    assert load_catalog(tmp_path / "catalog.json") == catalog

    # second build: every query is cached, the network is never touched, LLM replies are reused
    llm_calls = len(llm.calls)
    again = build_catalog(SETTINGS, llm, root=tmp_path, queries=QUERIES, transport=httpx.MockTransport(no_network))
    assert again == catalog
    assert len(llm.calls) == llm_calls


def test_cache_key_ignores_case_and_whitespace(tmp_path):
    tavily = FakeTavily()
    search = research.TavilySearch(KEY, tmp_path, max_searches=1, transport=tavily.transport)
    search.search("ghost employee payroll fraud")
    again = research.TavilySearch(KEY, tmp_path, max_searches=0, transport=httpx.MockTransport(no_network))
    assert again.search("  Ghost   EMPLOYEE payroll fraud ") == search.search("ghost employee payroll fraud")
    assert query_key("A  b") == query_key("a b")


def test_load_catalog_reads_the_old_list_format(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps([{"scheme_id": "x", "name": "X", "description": "", "ledger_signals": [],
                                 "proving_documents": [], "innocent_lookalikes": [], "sources": ["https://a/1"]}]))
    assert [s.scheme_id for s in load_catalog(path)] == ["x"]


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
    assert 20 <= len(research.CATALOG_QUERIES) <= 40
    assert len({query_key(q) for q in research.CATALOG_QUERIES}) == len(research.CATALOG_QUERIES)
    for query in research.CATALOG_QUERIES:
        check_query(query)


def test_build_catalog_rejects_unsafe_query_before_searching(tmp_path):
    tavily = FakeTavily()
    llm = FakeLLM(SchemeBatch=batch_from, DedupPlan=no_merges)
    with pytest.raises(UnsafeQuery):
        build_catalog(SETTINGS, llm, root=tmp_path, queries=["fraud by p-04242"], transport=tavily.transport)
    assert tavily.requests == []


# --- review: clusters, scope, coverage, grounding -----------------------------------------------


def scheme(scheme_id, *, signals=(), sources=("https://a.example/1",), **extra) -> Scheme:
    return Scheme(scheme_id=scheme_id, name=scheme_id.replace("-", " "), description="d",
                  ledger_signals=list(signals), proving_documents=["claim_form"], innocent_lookalikes=[],
                  sources=list(sources), **extra)


def test_review_map_names_only_detectors_that_exist():
    from auditclue.crosschecks import REGISTRY
    from auditclue.leads import FINDERS

    existing = set(FINDERS) | set(REGISTRY)
    named = {d for entry in REVIEW.values() for d in entry.detectors}
    assert named and named <= existing, named - existing


def test_review_map_is_consistent():
    kinds = set(research.DOCUMENT_KINDS)
    for scheme_id, entry in REVIEW.items():
        assert entry.cluster in CLUSTERS, scheme_id
        assert (entry.coverage == "none") == (not entry.detectors), scheme_id
        if entry.organiser:
            assert entry.organiser in research.ORGANISER_PATTERNS, scheme_id
    for cluster_id, cluster in CLUSTERS.items():
        for need in cluster.needs:
            assert need in kinds or need == "ledger" or need.startswith("free records: ") or need == UNDETECTABLE, \
                (cluster_id, need)


def test_review_map_covers_the_committed_catalog_exactly():
    catalog = load_catalog()
    assert {s.scheme_id for s in catalog} == set(REVIEW)
    assert all(s.reviewed for s in catalog)


def test_apply_review_sets_cluster_scope_coverage_and_organiser():
    reviewed = apply_review(scheme("ghost-employee-scheme"), {})
    assert reviewed.cluster_id == "ghost_employee"
    assert reviewed.in_scope and reviewed.organiser_listed and reviewed.reviewed
    assert reviewed.coverage == "partial"
    assert set(reviewed.covered_by) == {"payee_account_held_by_other", "leaver_paid_or_reactivated"}
    assert "ledger" in reviewed.detectable_with

    out = apply_review(scheme("lien-and-fake-lien-claims"), {})
    assert not out.in_scope and "construction" in out.scope_note

    unknown = apply_review(scheme("something-new"), {})
    assert not unknown.reviewed and unknown.cluster_id == "something-new" and unknown.covered_by == []


def test_apply_review_grounds_signals_in_cited_text_and_drops_anecdotes():
    text = {"https://a.example/1": "Watch for employees paid after their termination date by payroll."}
    grounded = apply_review(scheme("x", signals=["Employees paid after termination date"]), text)
    assert grounded.signals_basis == "from_sources"
    inferred = apply_review(scheme("x", signals=["Employees paid after termination date",
                                                 "Round amounts posted on weekends by managers"]), text)
    assert inferred.signals_basis == "inferred"
    anecdote = apply_review(scheme("x", signals=["In March 2025, Company A sells goods to Company B",
                                                 "money left the bank Wirecard owned in Germany for Hong Kong",
                                                 "Employees paid after termination date"]), text)
    assert anecdote.ledger_signals == ["Employees paid after termination date"]
    kept = ["The same account is used twice. Multiple accounts for one employee, Wilder said.",
            "Booking next-period revenue in the current period (e.g., January revenue in December)"]
    assert apply_review(scheme("x", signals=kept), text).ledger_signals == kept
    assert apply_review(scheme("x"), text).signals_basis == "none"


# --- anomaly lookup -----------------------------------------------------------------------------


def make_catalog() -> list[Scheme]:
    return [
        Scheme(scheme_id="ghost-employee", name="Ghost employee", description="pay to a fake worker",
               cluster_id="ghost_employee",
               ledger_signals=["pay after leave date"], proving_documents=["personnel_file", "payslip"],
               innocent_lookalikes=["final pay"], sources=["https://a.example/1", "https://b.example/2"]),
        Scheme(scheme_id="channel-stuffing", name="Channel stuffing", description="x", ledger_signals=[],
               proving_documents=[], innocent_lookalikes=[], sources=["https://c.example/3"]),
        Scheme(scheme_id="lien-claims", name="Lien claims", description="construction", ledger_signals=[],
               proving_documents=[], innocent_lookalikes=[], sources=["https://d.example/4"], in_scope=False),
    ]


def test_research_anomaly_uses_catalog_without_searching(tmp_path):
    llm = FakeLLM(AnomalyMatch=AnomalyMatch(matching_scheme_ids=["ghost-employee", "made-up"],
                                            summary="Matches a ghost employee scheme."))
    description = "salary paid after the leave date to an account of another employee"

    result = research_anomaly(description, SETTINGS, llm, catalog=make_catalog(), forbidden_terms=TERMS,
                              root=tmp_path, transport=httpx.MockTransport(no_network))

    assert result.known is True
    assert result.matching_scheme_ids == ["ghost-employee"]
    assert result.sources == ["https://a.example/1", "https://b.example/2"]
    assert result.summary == "Matches a ghost employee scheme."
    listing = "\n".join(llm.calls[0][1])
    assert "lien-claims" not in listing  # out-of-scope schemes are not offered for matching
    assert CLUSTERS["ghost_employee"].title in listing  # the reviewed cluster title helps the match
    cached = tmp_path / "anomalies" / f"{hashlib.sha256(description.encode()).hexdigest()}.json"
    assert cached.exists()

    # cached: no LLM call the second time
    again = research_anomaly(description, SETTINGS, FakeLLM(), catalog=make_catalog(), forbidden_terms=TERMS,
                             root=tmp_path, transport=httpx.MockTransport(no_network))
    assert again == result


def unmatched_llm() -> FakeLLM:
    def summarise(parts):
        urls = urls_in(parts)
        return AnomalySummary(summary="Looks like a known wire tampering pattern.",
                              source_urls=[urls[0], "https://invented.example/x"])

    return FakeLLM(AnomalyMatch=AnomalyMatch(matching_scheme_ids=[], summary=""), AnomalySummary=summarise)


def test_research_anomaly_searches_once_when_nothing_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(research, "_anomaly_searches", 0)
    tavily = FakeTavily()
    description = "wire amount on the instruction differs from the bank statement"

    result = research_anomaly(description, SETTINGS, unmatched_llm(), catalog=make_catalog(), forbidden_terms=TERMS,
                              root=tmp_path, transport=tavily.transport)

    assert len(tavily.requests) == 1
    assert description in tavily.queries[0]
    assert result.known is False
    assert result.matching_scheme_ids == []
    assert result.summary == "Looks like a known wire tampering pattern."
    assert result.sources == [url_for(tavily.queries[0], 1)]


def test_research_anomaly_caps_uncached_searches_per_process(tmp_path, monkeypatch):
    monkeypatch.setattr(research, "_anomaly_searches", 0)
    monkeypatch.setattr(research, "ANOMALY_SEARCH_CAP", 1)
    tavily = FakeTavily()
    research_anomaly("first unusual finding", SETTINGS, unmatched_llm(), catalog=make_catalog(),
                     forbidden_terms=TERMS, root=tmp_path, transport=tavily.transport)
    with pytest.raises(SearchCapReached):
        research_anomaly("second unusual finding", SETTINGS, unmatched_llm(), catalog=make_catalog(),
                         forbidden_terms=TERMS, root=tmp_path, transport=tavily.transport)
    assert len(tavily.requests) == 1


def test_research_anomaly_requires_case_names(tmp_path):
    llm = FakeLLM()
    with pytest.raises(TypeError):
        research_anomaly("severance to another account", SETTINGS, llm, catalog=make_catalog(), root=tmp_path)
    with pytest.raises(ValueError):
        research_anomaly("severance to another account", SETTINGS, llm, catalog=make_catalog(),
                         forbidden_terms=CaseTerms(), root=tmp_path)
    with pytest.raises(ValueError):
        research_anomaly("severance to another account", SETTINGS, llm, catalog=make_catalog(),
                         forbidden_terms=[], root=tmp_path)
    assert llm.calls == []


def test_research_anomaly_rejects_unsafe_description(tmp_path):
    llm = FakeLLM()
    for description in ("severance sent to Brookfane", "payment GJ 2025 00123 to account 987654321012"):
        with pytest.raises(UnsafeQuery):
            research_anomaly(description, SETTINGS, llm, catalog=make_catalog(), forbidden_terms=TERMS,
                             root=tmp_path, transport=httpx.MockTransport(no_network))
    assert llm.calls == []
    assert not (tmp_path / "anomalies").exists()


# --- build list ---------------------------------------------------------------------------------


def test_write_scheme_gaps_is_a_clustered_build_list(tmp_path):
    def reviewed(scheme_id, sources):
        return apply_review(scheme(scheme_id, signals=["same receipt claimed twice"], sources=sources), {})

    catalog = [
        reviewed("duplicate-expense-reimbursements", ["https://x.example/1", "https://x.example/2"]),
        reviewed("check-tampering-and-forgery", ["https://a.example/1", "https://b.example/1", "https://c.example/1"]),
        reviewed("management-override-via-manual-journal-entries",
                 ["https://a.example/1", "https://b.example/1", "https://c.example/1", "https://d.example/1"]),
        reviewed("duplicate-invoice-scheme", ["https://a.example/1"]),
        reviewed("bid-rigging", ["https://a.example/1"]),
        reviewed("lien-and-fake-lien-claims", ["https://a.example/1"]),
    ]
    out = tmp_path / "scheme_gaps.md"

    write_scheme_gaps(catalog, out)

    text = out.read_text()
    top, rest = text.split("## Build list", 1)
    assert "Reviewed priority list" in top and "duplicate expense reimbursements" in top.lower()
    build, tail = rest.split("## Fully covered", 1)
    # organiser-listed first, then partial coverage, then source domains
    order = [build.index(CLUSTERS[c].title) for c in ("duplicate_expense", "check_tampering", "management_override")]
    assert order == sorted(order)
    assert "1 domain" in build  # two URLs on one domain count once
    assert CLUSTERS["duplicate_or_overpayment"].title not in build
    assert CLUSTERS["duplicate_or_overpayment"].title in tail
    assert CLUSTERS["bid_rigging"].title in tail.split("## Not detectable", 1)[1]
    assert "lien" in tail.split("## Out of scope", 1)[1].lower()
    assert "suggested by the model" in top
