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
TERMS = CaseTerms(persons=["Talia R. Brookfane"], companies=["Quillmont Gaskets LLC"], places=["Tarnham"],
                  employee_numbers=["739124"])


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

PLACES_TERMS = CaseTerms(persons=["Talia R. Brookfane"], companies=["Quillmont Gaskets LLC", "Vorlund Fabrication, Inc."],
                         places=["Pellwick Bay", "Tarnham", "Spares depot", "Launch-site integration bay"],
                         employee_numbers=["739124"])

# The 55 generic descriptions of the round-1 reviewer (fp.py): all must pass.
GENERIC_DESCRIPTIONS = """expense claim line higher than its receipt
supplier bank details changed to an account held by an employee's household member
ghost employee paid above grade
grace period on a loan
bill and hold sale at year end
will call pickup
rose gold
mark-up
may be reversed in January
two ghost employee records paid into a former employee's own account
supplier invoice copies re-numbered and paid to a changed bank account
allowances paid just under an approval threshold
clerk overrides the duplicate invoice check
self-approval under a delegation of authority
requester also accepted the goods and onboarded the supplier
severance payment sent to a bank account held by a different employee
wire payment amount on the instruction differs from the bank statement and the ledger
same receipt claimed twice by one employee
unit prices drifting up for one supplier approved by the same manager
year-end sales credited in the first week of January
stock write-off approved without a count sheet
scrapped equipment with no disposal paperwork
repairs and maintenance booked to a fixed asset project account
customer receipts funded by a company payment to a third party a few days earlier
manual journal entry posted by the finance director on the last day of the period
payroll payee with no manager and no timesheet
overtime hours on payslip exceed the timesheet
pay rate changed by a payroll clerk without a personnel file note
bonus paid above the plan statement to a sales rep
credit note issued against a paid invoice with no return
receipt posted to a different customer than the payer on the bank statement
supplier registered at a residential address shared with an employee
supplier owner has the same surname as the purchasing manager
purchase orders split just below the approval limit in the same week
invoice paid within one day of receipt with no goods receipt
duplicate payment refunded by the supplier into a private account
reserve released in the fourth quarter to meet the earnings target
petty cash top-ups in round amounts with no vouchers
mileage claim for a trip on a public holiday
hotel bill claimed in full although the receipt shows a shared room
dispatch record address matches an employee home address
freight charges billed twice on one delivery note
bank account change requested by e-mail the day before a large payment
dormant supplier reactivated and paid in the same week
intercompany loan to an entity owned by a director's spouse
the frank explanation is a keying error or a legitimate rush order
penny rounding differences on foreign currency invoices
dean of faculty style sign-off: one person signs as preparer and approver
mark down of slow-moving stock before a sale to a related buyer
price list changed by the buyer after the bill was received
early payment discount not taken although paid early
payment run on a Sunday by a user with admin rights
vendor master record created and deleted within a day
cash advance never cleared against expense claims
sales commission paid on orders later cancelled""".splitlines()


@pytest.mark.parametrize("query", [
    # names, in any spelling
    "Talia Brookfane severance", "Brookfane severance to other account", "Brookfane, Talia", "Talia R Brookfane",
    "Talia  R.  Brookfane", "severance for Talia paid elsewhere", "BROOKFANE expense claims",
    "Quillmont Gaskets paid fast", "Quillmont invoices", "Quillmont-Gaskets-LLC", "quillmont gaskets llc",
    # fused, plural, split, dotted names (round 2, Minor)
    "TaliaBrookfane", "Brookfanes", "Brookfane's severance", "Brook-fane severance", "Brook fane severance",
    "B.r.o.o.k.f.a.n.e", "Brookfane.Talia", "talia_brookfane", "Quillmont's", "QUILLMONT", "Quill mont invoices",
    # non-ASCII look-alikes and invisible characters
    "Вrookfane severance", "Brookfаne severance", "Ｂｒｏｏｋｆａｎｅ",
    "Brook\u200bfane", "Brook\u00adfane", "Bröökfâne severance",
    # the audited company, cities and sites (round 2, Important 3)
    "Vorlund Fabrication invoices", "Vorlund", "supplier in Tarnham paid fast", "Pellwick Bay supplier",
    "supplier in Pellwick paid fast", "Launch-site integration bay engineer severance",
    # IDs, every spelling (rounds 1 and 2)
    "payment approved by p-04242", "p 04242", "p_04242", "p–04242", "_p-04242", "p  04242", "p - 04242",
    "p.04242", "p/04242", "p#04242", "p:04242", "tier p-1 supplier", "Z1mgate",
    "supplier-09216", "supplier 09216", "supplier09216", "supplier #09216", "supplier no. 09216",
    "supplier id 09216", "supplier/09216", "suppliers 09216", "customer-007641", "customer number 007641",
    "wire to ACCT-987654321012", "ACCT987654321012", "acct 987654321012", "account 987654321012",
    "8722.2347.0767", "8722,2347,0767", "account 8722 2347 0767",
    "entry GJ-2025-0000874 reversed", "GJ 2025 00123", "gj_2025_00123", "GJ/2025/00123", "GJ.2025.00123",
    "PO#39355", "INV-5", "document doc-1a2b3c4d5e6f", "doc 1a2b3c4d5e6f", "doc:1a2b3c4d5e6f",
    "doc-abcdefabcdef", "0e40ab12cd34ef567890",
    # bare entry and document numbers of 4 or more digits
    "invoice 41762", "entry 39355", "voucher 41762", "registry 71407773", "87222347",
    "payments in 202504", "payment of 100000", "amount 123456.78", "1,000 claims",
    # employee numbers, alone or next to other numbers (round 2, Important 1)
    "employee 739124 claims", "employee 739 124", "739-124", "739124 3 claims", "employee 739124 12 claims",
    "claims 3 739124", "739124-01", "739.124", "739,124", "739/124", "0739124",
    "７３９１２４", "#739124", "739124th", "73 91 24",
])
def test_check_query_rejects_case_names_and_ids(query):
    with pytest.raises(UnsafeQuery):
        check_query(query, PLACES_TERMS)


@pytest.mark.parametrize("query", GENERIC_DESCRIPTIONS + [
    "severance paid to an account held by another employee",
    "gaskets paid fast",  # a generic word from a company name is not identifying
    "invoices from a supplier paid within days",
    "3 claims in one week", "30-day terms", "claims just below a 500 threshold", "prices 12% above list",
    "12.5% discount", "4th quarter revenue", "1st payment run", "year-end 2025 sales reversed in 2026",
    "a supplier in a bay area", "fabrication costs capitalised", "head office approves payments for a plant",
    "severance at the spares depot", "3 claims in 2 weeks",
])
def test_check_query_accepts_generic_description(query):
    check_query(query, PLACES_TERMS)


def test_catalog_queries_pass_the_structure_rule():
    for query in research.CATALOG_QUERIES:
        check_query(query, PLACES_TERMS)


def test_fused_match_does_not_run_from_inside_one_word_into_the_next():
    terms = CaseTerms(persons=["Talia R. Brookfane"], companies=["Lorpoint Gaskets LLC"])
    check_query("no till or point-of-sale data", terms)  # "til|l or point" is an accident, not a name
    for query in ("Lorpoint", "Lor point invoices", "XLorpoint", "Lorpoints"):
        with pytest.raises(UnsafeQuery):
            check_query(query, terms)


def test_name_with_apostrophe_or_initial_prefix_matches_fused():
    terms = CaseTerms(persons=["Mira O'Dwyer-Kast"], companies=["Quillmont Gaskets LLC"])
    for query in ("ODwyer severance", "Odwyer payments", "O'Dwyer", "Dwyer", "Kast"):
        with pytest.raises(UnsafeQuery):
            check_query(query, terms)
    check_query("a few odd payments", terms)


def test_unsafe_message_does_not_echo_the_query():
    with pytest.raises(UnsafeQuery) as info:
        check_query("money sent to Talia Brookfane", TERMS)
    assert "Brookfane" not in str(info.value) and "Talia" not in str(info.value)


def test_case_terms_from_names_splits_people_and_companies():
    terms = CaseTerms.from_names(["Talia R. Brookfane", "Quillmont Gaskets LLC"])
    assert terms.persons == ["Talia R. Brookfane"] and terms.companies == ["Quillmont Gaskets LLC"]
    with pytest.raises(UnsafeQuery):
        check_query("Quillmont paid", terms)


def write_records(root, *, staff=None, suppliers=None, customers=None):
    company = root / "final" / "records" / "company"
    company.mkdir(parents=True)
    staff = staff if staff is not None else (
        'Record,Staff directory\nSource,"Vorlund Fabrication, Inc."\n\nPerson ID,Employee no,Name,Title,Site\n'
        "p-04242,739124,Talia R. Brookfane,Clerk,Spares depot\n")
    suppliers = suppliers if suppliers is not None else (
        'Record,Supplier list\nSource,"Vorlund Fabrication, Inc."\n\nSupplier ID,Name,City\n'
        "supplier-09216,Quillmont Gaskets LLC,Tarnham\n")
    customers = customers if customers is not None else (
        "Record,Customer list\n\nCustomer ID,Name,City\ncustomer-007641,Varnhollow Ores Inc,Pellwick Bay\n")
    for name, text in (("staff-directory.csv", staff), ("supplier-list.csv", suppliers),
                       ("customer-list.csv", customers)):
        (company / name).write_text(text)


def test_load_case_terms_reads_dataset_records(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    write_records(tmp_path)

    terms = load_case_terms("final")

    assert terms.persons == ["Talia R. Brookfane"]
    assert terms.companies == ["Vorlund Fabrication, Inc.", "Quillmont Gaskets LLC", "Varnhollow Ores Inc"]
    assert sorted(terms.places) == ["Pellwick Bay", "Spares depot", "Tarnham"]
    assert terms.employee_numbers == ["739124"]
    with pytest.raises(UnsafeQuery):
        check_query("Vorlund invoices paid in Tarnham", terms)


def test_load_case_terms_refuses_without_records(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    with pytest.raises(RuntimeError):
        load_case_terms("final")


@pytest.mark.parametrize("broken", [
    {"staff": ""},
    {"staff": "Record,Staff directory\n\nPerson ID,Employee no,Name\n"},  # header only
    {"staff": "Person ID,Name\np-04242,Talia R. Brookfane\n"},  # no employee numbers
    {"staff": "id,full_name\n1,Talia R. Brookfane\n"},  # no Name column
    {"suppliers": "Supplier ID,Name\n"},
    {"customers": "Customer ID,Name\n"},
    {"customers": "id,nm\n1,Varnhollow Ores Inc\n"},
])
def test_load_case_terms_refuses_incomplete_lists(tmp_path, monkeypatch, broken):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    write_records(tmp_path, **broken)
    with pytest.raises(RuntimeError):
        load_case_terms("final")


@pytest.mark.parametrize("terms", [None, "", "Brookfane", [""], ["   "], ["Talia R. Brookfane", " "], [], (),
                                   CaseTerms(), CaseTerms(employee_numbers=["739124"]), CaseTerms(persons=["R."]),
                                   ["zz"], CaseTerms(places=["Head office"]),
                                   CaseTerms(persons=["Talia R. Brookfane"], places=["Tarnham"]),  # no company
                                   CaseTerms(persons=["Talia R. Brookfane"], companies=["Quillmont Gaskets LLC"])])
def test_research_anomaly_rejects_unusable_terms(tmp_path, terms):
    llm = FakeLLM()
    with pytest.raises(ValueError):
        research_anomaly("severance to another account", SETTINGS, llm, catalog=[], forbidden_terms=terms,
                         root=tmp_path, transport=httpx.MockTransport(no_network))
    assert llm.calls == []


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

    catalog = build_catalog(SETTINGS, llm, forbidden_terms=TERMS, root=tmp_path, queries=QUERIES, transport=tavily.transport)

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
    assert body == {"query": QUERIES[0], "search_depth": "advanced", "max_results": 5, "include_answer": False,
                    "exclude_domains": list(research.EXCLUDED_DOMAINS)}

    cache = tmp_path / "cache" / f"{query_key(QUERIES[0])}.json"
    assert cache.exists()
    for path in (tmp_path / "cache").iterdir():
        assert KEY not in path.read_text()

    saved = json.loads((tmp_path / "catalog.json").read_text())
    assert "suggested" in saved["about"]["proving_documents"]
    assert load_catalog(tmp_path / "catalog.json") == catalog

    # second build: every query is cached, the network is never touched, LLM replies are reused
    llm_calls = len(llm.calls)
    again = build_catalog(SETTINGS, llm, forbidden_terms=TERMS, root=tmp_path, queries=QUERIES, transport=httpx.MockTransport(no_network))
    assert again == catalog
    assert len(llm.calls) == llm_calls


def test_cache_key_ignores_case_and_whitespace(tmp_path):
    tavily = FakeTavily()
    search = research.TavilySearch(KEY, tmp_path, terms=TERMS, max_searches=1, transport=tavily.transport)
    search.search("ghost employee payroll fraud")
    again = research.TavilySearch(KEY, tmp_path, terms=TERMS, max_searches=0, transport=httpx.MockTransport(no_network))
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
    catalog = build_catalog(SETTINGS, llm, forbidden_terms=TERMS, root=tmp_path, queries=QUERIES, transport=FakeTavily().transport)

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
    catalog = build_catalog(SETTINGS, llm, forbidden_terms=TERMS, root=tmp_path, queries=QUERIES, transport=FakeTavily().transport)

    assert [s.name for s in catalog] == ["Shell company billing"]


def test_search_cap_stops_further_searches(tmp_path):
    tavily = FakeTavily()
    llm = FakeLLM(SchemeBatch=batch_from, DedupPlan=no_merges)

    build_catalog(SETTINGS, llm, forbidden_terms=TERMS, root=tmp_path, queries=QUERIES[:1], transport=tavily.transport)
    catalog = build_catalog(SETTINGS, llm, forbidden_terms=TERMS, root=tmp_path, queries=QUERIES, max_searches=1,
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
        build_catalog(SETTINGS, llm, forbidden_terms=TERMS, root=tmp_path, queries=["fraud by p-04242"], transport=tavily.transport)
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


def test_every_detectable_cluster_has_a_plain_summary():
    for cluster_id, cluster in CLUSTERS.items():
        if cluster.needs and UNDETECTABLE not in cluster.needs:
            summary = research.CLUSTER_SUMMARY[cluster_id]
            check_query(summary, PLACES_TERMS)
            assert len(summary.split()) <= 25, cluster_id


def test_review_map_covers_the_committed_catalog_exactly():
    catalog = load_catalog()
    assert {s.scheme_id for s in catalog} == set(REVIEW)
    assert all(s.reviewed for s in catalog)


def test_apply_review_sets_cluster_scope_coverage_and_organiser():
    reviewed = apply_review(scheme("ghost-employee-scheme"), {})
    assert reviewed.cluster_id == "ghost_employee"
    assert reviewed.in_scope and reviewed.organiser_listed and reviewed.reviewed
    assert reviewed.coverage == "partial"
    assert set(reviewed.covered_by) == {"payee_account_held_by_other", "leaver_paid_or_reactivated", "payroll_outliers"}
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
        reviewed("check-tampering-and-forgery", ["https://a.example/1", "https://b.example/1", "https://c.example/1"]),
        reviewed("management-override-via-manual-journal-entries",
                 ["https://a.example/1", "https://b.example/1", "https://c.example/1", "https://d.example/1"]),
        reviewed("duplicate-expense-reimbursements", ["https://x.example/1", "https://x.example/2"]),
        reviewed("contract-price-inflation", ["https://p.example/1"]),
        reviewed("undisclosed-related-party-purchases-and-inflated-vendor-paym", ["https://q.example/1"]),
        # a fully covered member's sources do not count for its cluster
        reviewed("vendor-phishing-scheme", ["https://m1.example/1", "https://m2.example/1", "https://m3.example/1"]),
        reviewed("fraudulent-vendor-onboarding", ["https://n.example/1"]),
        reviewed("duplicate-invoice-scheme", ["https://a.example/1"]),
        reviewed("overstated-expenses", ["https://e.example/1"]),
        reviewed("receipt-alteration-and-manipulation", ["https://e.example/2"]),
        reviewed("bid-rigging", ["https://a.example/1"]),
        reviewed("lien-and-fake-lien-claims", ["https://a.example/1"]),
    ]
    out = tmp_path / "scheme_gaps.md"

    write_scheme_gaps(catalog, out)

    text = out.read_text()
    top, rest = text.split("## Build list", 1)
    assert "Reviewed priority list" in top and "duplicate expense reimbursements" in top.lower()
    assert "What practice has confirmed" in top and "decoy" in top.lower()
    assert "suggested by the model" in top
    build, tail = rest.split("## Fully covered", 1)
    table = build.split("### Details", 1)[0]
    # the table follows the reviewed priority list first (priority 1 first), then the rest
    order = [table.index(CLUSTERS[c].title) for c in
             ("duplicate_expense", "price_drift", "management_override", "check_tampering")]
    assert order == sorted(order)
    assert "1 domain" in table  # two URLs on one domain count once
    price_row = next(line for line in table.splitlines() if CLUSTERS["price_drift"].title in line)
    assert "2 domains" in price_row  # the related-party remainder is folded into price drift
    assert CLUSTERS["conflict_of_interest"].title not in table
    redirect_row = next(line for line in table.splitlines() if CLUSTERS["vendor_bank_redirection"].title in line)
    assert "| 1 domain |" in redirect_row
    # claim above receipt has nothing left to build: fully covered, with the remaining gap noted
    covered, rest_tail = tail.split("## Not detectable", 1)
    assert CLUSTERS["expense_overclaim"].title in covered and "altered" in covered
    assert CLUSTERS["expense_overclaim"].title not in table
    assert CLUSTERS["duplicate_or_overpayment"].title in covered
    assert CLUSTERS["bid_rigging"].title in rest_tail.split("## Out of scope", 1)[0]
    assert "lien" in rest_tail.split("## Out of scope", 1)[1].lower()


# --- schemes reference doc ----------------------------------------------------------------------


def _table_rows(text: str) -> list[list[str]]:
    table = text.split("## All schemes", 1)[1].split("\n## ", 1)[0]
    return [[c.strip() for c in line.strip("|").split("|")] for line in table.splitlines()
            if line.startswith("| ") and not line.startswith("| Scheme")]


def test_write_schemes_doc_from_a_synthetic_catalog(tmp_path):
    catalog = [apply_review(scheme(sid, signals=["Employees paid after termination date", "claims of $5,000"],
                                   sources=[f"https://{sid}.example/1"]), {"https://x/1": ""})
               for sid in ("ghost-employee-scheme", "contract-price-inflation", "check-tampering-and-forgery",
                           "bid-rigging", "lien-and-fake-lien-claims")]
    out = tmp_path / "SCHEMES.md"

    research.write_schemes_doc(catalog, out)

    text = out.read_text()
    assert "What practice has confirmed" in text and "confirmed culprit" in text
    assert "innocent look-alike" in text.lower() and "the person knew" in text.lower()
    rows = _table_rows(text)
    titles = [r[0] for r in rows]
    assert titles == [CLUSTERS[c].title for c in ("price_drift", "ghost_employee", "check_tampering")]  # organiser first
    assert rows[1][1] == research.CLUSTER_SUMMARY["ghost_employee"]
    ghost = rows[1]
    assert ghost[5].startswith("partial:") and "confirmed culprit" in ghost[6]
    assert rows[0][6] == "looked for, not found" and rows[2][6].startswith("confirmed culprit") and "confirmed look-alike" in rows[2][6]
    assert "$5,000" not in text  # a cell that the safety check would reject is not used
    tail = text.split("## Out of scope or not detectable", 1)[1]
    assert CLUSTERS["bid_rigging"].title in tail and "construction" in tail.lower()
    assert "https://ghost-employee-scheme.example/1" in text.split("## Sources", 1)[1]


def test_schemes_doc_for_the_committed_catalog_is_complete_and_safe(tmp_path):
    catalog = load_catalog()
    out = tmp_path / "SCHEMES.md"
    research.write_schemes_doc(catalog, out)
    text = out.read_text()

    rows = _table_rows(text)
    titles = [r[0] for r in rows]
    detectable = {CLUSTERS[s.cluster_id].title for s in catalog
                  if s.in_scope and UNDETECTABLE not in CLUSTERS[s.cluster_id].needs}
    assert sorted(titles) == sorted(detectable)  # every in-scope detectable cluster exactly once
    tail = text.split("## Out of scope or not detectable", 1)[1].split("\n## ", 1)[0]
    for cluster_id in {s.cluster_id for s in catalog if s.in_scope and UNDETECTABLE in CLUSTERS[s.cluster_id].needs}:
        assert tail.count(CLUSTERS[cluster_id].title) == 1
    for row in rows:
        cluster_id = next(c for c, cl in CLUSTERS.items() if cl.title == row[0])
        assert row[1] == research.CLUSTER_SUMMARY[cluster_id]  # a plain sentence written for the cluster
        assert len(row) == 7
        for cell in row:
            check_query(cell, PLACES_TERMS)  # no digit sequence or name the safety check would reject
            assert len(cell.split()) <= 30, cell
    assert sum("\u2026" in r[2] for r in rows) <= 3  # whole signals, rarely truncated
    out_lines = tail.splitlines()
    assert all(line.count("not committed through") <= 1 for line in out_lines)
    prose = text.split("## Sources", 1)[0]
    for line in prose.splitlines():
        if line and not line.startswith("|"):
            check_query(line.replace("research/cache", "the cache"), PLACES_TERMS)


# --- round 3: document names, compact forms, fail closed, choke point, separators ---------------


def write_facts(root, facts, dataset="final"):
    folder = root / dataset / "state" / "facts"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "doc-0001.json").write_text(json.dumps({"document_id": "doc-0001", "facts": facts}))


DOCUMENT_FACTS = [
    {"kind": "household_contact", "label": "Contact", "subject_name": "Mira K. Weswold", "counterparty": None,
     "value": "spouse"},
    {"kind": "owner_of", "label": "Name", "subject_name": "Corin T. Draybeck", "counterparty": "Kelmoor Leasing",
     "value": "100 percent"},
    {"kind": "field", "label": "Bank", "subject_name": None, "counterparty": None, "value": "Vexmoor Bank"},
    {"kind": "field", "label": "Jurisdiction", "subject_name": None, "counterparty": None, "value": "State of Brannick"},
    {"kind": "address", "label": "Holder address", "subject_name": None, "counterparty": None,
     "value": "6007 Quarrel Lane; Tarnham"},
    {"kind": "sent_message", "label": "From", "subject_name": "Talia R. Brookfane",
     "counterparty": "Talia R. Brookfane (p-04242)", "value": "Payment status for the supplier"},
    {"kind": "statement", "label": None, "subject_name": None, "counterparty": "The supplier", "value": "States it"},
]


@pytest.mark.parametrize("query", [
    "Weswold account holder shares address with manager", "Draybeck owns consulting supplier",
    "Kelmoor shareholder", "Vexmoor Bank account", "State of Brannick registry", "Quarrel Lane address",
])
def test_names_found_only_in_fetched_documents_are_forbidden(tmp_path, monkeypatch, query):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    write_records(tmp_path)
    write_facts(tmp_path, DOCUMENT_FACTS)
    terms = load_case_terms("final")
    with pytest.raises(UnsafeQuery):
        check_query(query, terms)


def test_document_names_do_not_forbid_generic_words(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    write_records(tmp_path)
    write_facts(tmp_path, DOCUMENT_FACTS + [
        {"kind": "issuer", "label": "Issuer", "subject_name": "Head office", "counterparty": None, "value": None}])
    terms = load_case_terms("final")
    for query in ("supplier bank account changed before a payment", "leasing costs capitalised",
                  "a statement from the supplier", "registry extract shows a sole owner",
                  "head office approves payments for a plant"):
        check_query(query, terms)


def test_unreadable_facts_cache_refuses(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    write_records(tmp_path)
    folder = tmp_path / "final" / "state" / "facts"
    folder.mkdir(parents=True)
    (folder / "doc-0001.json").write_text("{not json")
    with pytest.raises(RuntimeError):
        load_case_terms("final")


COMPACT_TERMS = CaseTerms(persons=["Talia R. Kemby"], companies=["Anrox Manufacturing, Inc."], places=["Tarnham"])


@pytest.mark.parametrize("query", [
    "anroxmanufacturing.com invoices", "AnroxManufacturing", "anroxmfg", "anroxinc", "Anroxs suppliers",
    "Kembys claims", "tkemby claims",
])
def test_five_letter_company_tokens_and_surnames_match_fused(query):
    with pytest.raises(UnsafeQuery):
        check_query(query, COMPACT_TERMS)


def test_compact_match_does_not_run_across_words():
    check_query("paid in cash by an employee", CaseTerms(persons=["Talia R. Ashby"], companies=["Anrox Inc"],
                                                         places=["Tarnham"]))


@pytest.mark.parametrize("broken", [
    {"staff": "Record,Staff directory\n\nPerson ID,Employee no,Name,Title,Site\np-04242,739124,Talia R. Brookfane,"
              "Clerk,Spares depot\n",
     "suppliers": "Record,Supplier list\n\nSupplier ID,Name,City\nsupplier-09216,Quillmont Gaskets LLC,Tarnham\n"},
    {"staff": 'Record,Staff directory\nSource,"Vorlund Fabrication, Inc."\n\nPerson ID,Employee no,Name,Title,Place\n'
              "p-04242,739124,Talia R. Brookfane,Clerk,Spares depot\n",
     "suppliers": 'Source,"Vorlund Fabrication, Inc."\n\nSupplier ID,Name,Town\nsupplier-09216,Quillmont Gaskets LLC,Tarnham\n',
     "customers": "Customer ID,Name,Town\ncustomer-007641,Varnhollow Ores Inc,Pellwick Bay\n"},
    {"staff": 'Source,"Vorlund Fabrication, Inc."\n\nPerson ID,Employee no,Name,Title,Site\n'
              "p-04242,739124,Talia R. Brookfane,Clerk,Spares depot\np-04243,739125,Ana B. Cole\n"},
    {"staff": 'Source,"Vorlund Fabrication, Inc."\n\nPerson ID,Employee no,Name,Title,Site\n'
              "p-04242,,Talia R. Brookfane,Clerk,Spares depot\n"},  # employee numbers all blank
])
def test_load_case_terms_fails_closed_without_company_places_or_with_short_rows(tmp_path, monkeypatch, broken):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    write_records(tmp_path, **broken)
    with pytest.raises(RuntimeError):
        load_case_terms("final")


def test_tavily_search_is_the_choke_point(tmp_path):
    tavily = FakeTavily()
    with pytest.raises(TypeError):
        research.TavilySearch(KEY, tmp_path, max_searches=1, transport=tavily.transport)
    with pytest.raises(ValueError):
        research.TavilySearch(KEY, tmp_path, terms=["zz"], max_searches=1, transport=tavily.transport)
    search = research.TavilySearch(KEY, tmp_path, terms=TERMS, max_searches=5, transport=tavily.transport)
    for query in ("Talia Brookfane p-00002", "Brookfane expense fraud", "Quillmont fraud"):
        with pytest.raises(UnsafeQuery):
            search.search(query)
    with pytest.raises(UnsafeQuery):
        build_catalog(SETTINGS, FakeLLM(SchemeBatch=batch_from, DedupPlan=no_merges), forbidden_terms=TERMS,
                      root=tmp_path, queries=["Brookfane expense fraud"], transport=tavily.transport)
    with pytest.raises(TypeError):
        build_catalog(SETTINGS, FakeLLM(), root=tmp_path, queries=["ghost employee"], transport=tavily.transport)
    assert tavily.requests == []


@pytest.mark.parametrize("query", [
    "785; 719; 231; 206", "785+719+231+206", "785|719|231|206", "785 (719) 231 (206)", "785–719–231",
    "785 and 719 and 231 and 206", "663 then 057 then 388 then 408", "12345%", "785% 719% 231% 206%",
    "785th 719th 231st 206th", "1st 2nd 3rd 4th",
])
def test_three_or_more_number_groups_raise_whatever_separates_them(query):
    with pytest.raises(UnsafeQuery):
        check_query(query, TERMS)


def test_every_registered_detector_is_named_in_the_review_map():
    from auditclue.crosschecks import REGISTRY
    from auditclue.leads import FINDERS

    named = {d for entry in REVIEW.values() for d in entry.detectors}
    assert set(FINDERS) | set(REGISTRY) <= named, (set(FINDERS) | set(REGISTRY)) - named


def test_schemes_doc_marks_every_confirmed_lookalike_and_built_finders(tmp_path):
    catalog = load_catalog()
    out = tmp_path / "SCHEMES.md"
    research.write_schemes_doc(catalog, out)
    rows = {r[0]: r for r in _table_rows(out.read_text())}
    for cluster_id in ("payroll_diversion", "shell_vendor", "check_tampering", "management_override",
                       "below_threshold_expense", "fictitious_revenue", "revenue_timing", "duplicate_or_overpayment"):
        assert "confirmed look-alike" in rows[CLUSTERS[cluster_id].title][6], cluster_id
    assert "expense_claims" in rows[CLUSTERS["below_threshold_expense"].title][5]
    assert "payroll_outliers" in rows[CLUSTERS["ghost_employee"].title][5]
    assert "not prices" in rows[CLUSTERS["price_drift"].title][5]
    intro = out.read_text().split("## What practice", 1)[0]
    assert "hand-written" in intro.lower()

    gaps = tmp_path / "gaps.md"
    write_scheme_gaps(catalog, gaps)
    text = gaps.read_text()
    table = text.split("## Build list", 1)[1].split("### Details", 1)[0]
    assert CLUSTERS["below_threshold_expense"].title not in table  # built by expense_claims
    assert "payroll payee outliers" not in text.split("## Build list", 1)[0]
    assert "Six confirmed" in text


# --- task 29: rules, choke point fixes, force_web, research LLM, scheme briefs ------------------

import threading
import time

from auditclue.research import (
    EXCLUDED_DOMAINS,
    LookupSummary,
    ResearchLLM,
    load_case_terms_from,
    scheme_brief,
    summarise_lookup,
)


@pytest.mark.parametrize("query,rule,term", [
    ("payments to Brookfane", "case_name", "brookfane"),
    ("supplier in Tarnham", "case_name", "tarnham"),
    ("invoice 2025-00123 paid twice", "number", "00123"),
    ("account ACCT 99881234", "number", "99881234"),
    ("заявка on expenses", "non_latin", "заявка"),
])
def test_unsafe_query_names_the_rule_without_echo(query, rule, term):
    with pytest.raises(UnsafeQuery) as exc:
        check_query(query, TERMS)
    assert exc.value.rule == rule
    assert term not in str(exc.value).casefold()


def test_case_identifier_rule():
    terms = TERMS.model_copy(update={"employee_numbers": ["739"]})
    with pytest.raises(UnsafeQuery) as exc:
        check_query("payroll item 739 duplicated", terms)
    assert exc.value.rule == "case_identifier"


def test_load_case_terms_from_paths_matches_dataset_loader(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    write_records(tmp_path)
    write_facts(tmp_path, DOCUMENT_FACTS)
    by_dataset = load_case_terms("final")
    by_path = load_case_terms_from(tmp_path / "final" / "records", tmp_path / "final" / "state" / "facts",
                                   label="the served run")
    assert by_path == by_dataset
    (tmp_path / "final" / "records" / "company" / "customer-list.csv").unlink()
    with pytest.raises(RuntimeError) as exc:
        load_case_terms_from(tmp_path / "final" / "records", None, label="the served run")
    assert "the served run" in str(exc.value) and str(tmp_path) not in str(exc.value)


def test_case_terms_merge():
    merged = TERMS.merged(CaseTerms(persons=["Mira K. Weswold"], companies=["Kelmoor Leasing Ltd"]))
    for query in ("Weswold claims", "Kelmoor invoices", "Brookfane claims"):
        with pytest.raises(UnsafeQuery):
            check_query(query, merged)


class DomainTavily(FakeTavily):
    def handler(self, request):
        self.requests.append(request)
        query = json.loads(request.content)["query"]
        results = [{"title": "good", "url": "https://good.example.org/a", "content": "x", "score": 0.9},
                   {"title": "bad", "url": "https://www.linkedin.com/pulse/x", "content": "y", "score": 0.8},
                   {"title": "bad2", "url": "https://de.quizlet.com/z", "content": "z", "score": 0.7}]
        return httpx.Response(200, json={"query": query, "results": results})


def test_tavily_excludes_low_quality_domains(tmp_path):
    tavily = DomainTavily()
    search = research.TavilySearch(KEY, tmp_path, terms=TERMS, max_searches=5, transport=tavily.transport)
    results = search.search("ghost employee payroll fraud")
    assert [r["url"] for r in results] == ["https://good.example.org/a"]
    body = json.loads(tavily.requests[0].content)
    assert set(EXCLUDED_DOMAINS) <= set(body["exclude_domains"]) and "linkedin.com" in body["exclude_domains"]
    custom = research.TavilySearch(KEY, tmp_path / "c", terms=TERMS, max_searches=5, transport=tavily.transport,
                                   exclude_domains=["good.example.org"])
    assert [r["url"] for r in custom.search("ghost employee payroll fraud")] == [
        "https://www.linkedin.com/pulse/x", "https://de.quizlet.com/z"]


def test_tavily_search_counter_is_thread_safe(tmp_path):
    class Slow(FakeTavily):
        def handler(self, request):
            time.sleep(0.02)
            return super().handler(request)

    tavily = Slow()
    search = research.TavilySearch(KEY, tmp_path, terms=TERMS, max_searches=3, transport=tavily.transport)
    errors = []

    def run(n):
        try:
            search.search(f"payroll fraud variant number {n}")
        except SearchCapReached:
            errors.append(n)

    threads = [threading.Thread(target=run, args=(n,)) for n in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(tavily.requests) == 3 and search.searches == 3 and len(errors) == 9


def test_research_anomaly_force_web_searches_even_when_the_catalog_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(research, "_anomaly_searches", 0)
    tavily = FakeTavily()
    catalog = make_catalog()
    first_id = next(s.scheme_id for s in catalog if s.in_scope)

    def summarise(parts):
        return AnomalySummary(summary="Web view.", source_urls=urls_in(parts)[:1])

    llm = FakeLLM(AnomalyMatch=AnomalyMatch(matching_scheme_ids=[first_id], summary="Catalog view."),
                  AnomalySummary=summarise)
    description = "wire amount on the instruction differs from the bank statement"
    plain = research_anomaly(description, SETTINGS, llm, catalog=catalog, forbidden_terms=TERMS, root=tmp_path,
                             transport=tavily.transport)
    assert plain.known and not plain.web_searched and tavily.requests == []
    forced = research_anomaly(description, SETTINGS, llm, catalog=catalog, forbidden_terms=TERMS, root=tmp_path,
                              transport=tavily.transport, force_web=True)
    assert len(tavily.requests) == 1
    assert forced.known and forced.web_searched and forced.matching_scheme_ids == [first_id]
    assert url_for(tavily.queries[0], 1) in forced.sources and "Web view." in forced.summary
    again = research_anomaly(description, SETTINGS, llm, catalog=catalog, forbidden_terms=TERMS, root=tmp_path,
                             transport=tavily.transport, force_web=True)
    assert again == forced and len(tavily.requests) == 1  # cached


def test_anomaly_search_cap_holds_under_threads(tmp_path, monkeypatch):
    monkeypatch.setattr(research, "_anomaly_searches", 0)
    monkeypatch.setattr(research, "ANOMALY_SEARCH_CAP", 2)

    class Slow(FakeTavily):
        def handler(self, request):
            time.sleep(0.02)
            return super().handler(request)

    tavily = Slow()
    capped = []

    def run(n):
        try:
            research_anomaly(f"unusual finding variant {n}", SETTINGS, unmatched_llm(), catalog=make_catalog(),
                             forbidden_terms=TERMS, root=tmp_path, transport=tavily.transport)
        except SearchCapReached:
            capped.append(n)

    threads = [threading.Thread(target=run, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(tavily.requests) == 2 and len(capped) == 6 and research._anomaly_searches == 2


def test_cli_anomaly_web_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    write_records(tmp_path)
    seen = {}

    def fake(description, settings, llm, **kw):
        seen.update(kw, description=description)
        return research.AnomalyResearch(known=False, matching_scheme_ids=[], summary="s", sources=[])

    monkeypatch.setattr(research, "research_anomaly", fake)
    monkeypatch.setattr(research, "live_llm", lambda settings: FakeLLM())
    monkeypatch.setattr(research, "load_settings", lambda *a: SETTINGS)
    assert research.main(["anomaly", "final", "severance paid to another account", "--web"]) == 0
    assert seen["force_web"] is True
    assert research.main(["anomaly", "final", "severance paid to another account"]) == 0
    assert seen["force_web"] is False


class FakeGenai:
    """Stands in for google.genai.Client: records model, contents and config; can answer 429 first."""

    def __init__(self, key, fail_first=False):
        self.key, self.calls, self.fail_first = key, [], fail_first
        self.models = self

    def generate_content(self, *, model, contents, config):
        self.calls.append((model, contents, config))
        if self.fail_first and len(self.calls) == 1:
            error = RuntimeError("429 RESOURCE_EXHAUSTED")
            error.code = 429
            raise error
        return type("R", (), {"parsed": LookupSummary(summary="Three neutral sentences."), "text": ""})()


def test_research_llm_uses_its_own_instruction_not_the_document_reader_prompt():
    from auditclue.gemini import SYSTEM_PROMPT

    clients = {}

    def factory(key):
        clients[key] = FakeGenai(key, fail_first=(key == "k1"))
        return clients[key]

    llm = ResearchLLM(Settings(token="", gemini_keys=["k1", "k2"]), client_factory=factory)
    out = llm.extract(["summarise this"], LookupSummary)
    assert out.summary == "Three neutral sentences."
    config = clients["k2"].calls[0][2]
    instruction = config.system_instruction
    assert instruction != SYSTEM_PROMPT and "verbatim" not in instruction.lower()
    assert "never name" in instruction.lower() or "do not name" in instruction.lower()
    assert clients["k2"].calls[0][0] == research.LIVE_MODEL
    assert "k1" not in repr(llm) and "k2" not in repr(llm)
    assert isinstance(research.live_llm(Settings(token="", gemini_keys=["k"])), ResearchLLM)
    with pytest.raises(ValueError):
        ResearchLLM(Settings(token="", gemini_keys=[]))


def test_summarise_lookup_prompt_and_result():
    calls = []

    class LLM:
        def extract(self, parts, schema):
            calls.append((parts, schema))
            return LookupSummary(summary="  One. Two. Three.  ")

    results = [{"title": "T", "url": "https://a.example/1", "content": "body text"}]
    assert summarise_lookup("payments to a vendor with no registered address", results, LLM()) == "One. Two. Three."
    parts, schema = calls[0]
    assert schema is LookupSummary and "payments to a vendor with no registered address" in parts[0]
    assert "three" in parts[0].lower() and "https://a.example/1" in parts[1]


@pytest.mark.parametrize("scheme,cluster", [
    ("phantom_supplier", "shell_vendor"), ("expense_claims", "expense_overclaim"),
    ("ghost_payroll", "ghost_employee"), ("duplicate_payments", "duplicate_or_overpayment"),
    ("split_purchases", "split_purchases"), ("unregistered_payee", "shell_vendor"),
    ("crosscheck:claim_above_receipt", "expense_overclaim"), ("shell_vendor", "shell_vendor"),
    ("ghost-employee-scheme", "ghost_employee"), ("payee_account_vs_master", "vendor_bank_redirection"),
])
def test_scheme_brief_maps_hypothesis_schemes_to_clusters(scheme, cluster):
    brief = scheme_brief(scheme)
    assert brief is not None and brief["cluster_id"] == cluster, brief and brief["cluster_id"]
    assert brief["title"] == CLUSTERS[cluster].title
    assert brief["description"] == research.CLUSTER_SUMMARY[cluster]
    assert brief["ledger_signals"] and all(set(s) == {"text", "sourced"} for s in brief["ledger_signals"])
    assert brief["documents"] and set(brief["documents"]) <= set(research.DOCUMENT_KINDS)
    assert 1 <= len(brief["sources"]) <= 5
    for source in brief["sources"]:
        assert set(source) == {"title", "url"} and source["url"].startswith("http")
        assert not any(research._domain(source["url"]).endswith(d) for d in EXCLUDED_DOMAINS)
    for text in [brief["description"]] + [s["text"] for s in brief["ledger_signals"]] + brief["innocent_lookalikes"]:
        check_query(text, PLACES_TERMS)
    assert cluster not in [r["cluster_id"] for r in brief["related"]]


def test_scheme_brief_unknown_is_none():
    assert scheme_brief("no_such_scheme") is None
    assert scheme_brief("oos_retail") is None  # out of scope: no brief
    assert scheme_brief("") is None


def test_practice_findings_name_six_confirmed_culprits(tmp_path):
    for text in (research.PRACTICE_FINDINGS, "\n".join(research.SCHEMES_PRACTICE)):
        assert "Six confirmed culprits" in text
        for phrase in ("expense claim above", "household", "ghost employee", "former payroll account",
                       "home address", "manager's name"):
            assert phrase in text, phrase
        check_query(text.replace("research/cache", "the cache"), PLACES_TERMS)
    assert "confirmed culprit" in research.PRACTICE_STATUS["shell_vendor"]
    assert "confirmed culprit" in research.PRACTICE_STATUS["check_tampering"]
    committed = (research.RESEARCH_DIR / "SCHEMES.md").read_text()
    assert "Six confirmed culprits" in committed and "Three confirmed culprits" not in committed
    assert "Six confirmed culprits" in (research.RESEARCH_DIR / "scheme_gaps.md").read_text()


def test_committed_docs_cite_no_excluded_domain():
    for name in ("SCHEMES.md", "scheme_gaps.md"):
        text = (research.RESEARCH_DIR / name).read_text()
        for domain in EXCLUDED_DOMAINS:
            assert f"/{domain}" not in text and f".{domain}" not in text and f" {domain}" not in text, (name, domain)
