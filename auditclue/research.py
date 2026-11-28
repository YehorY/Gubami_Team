"""Fraud scheme research with Tavily: a catalog of known schemes, and a lookup for unusual findings.

Two uses, both background for the auditor only (research never changes a case file or who is accused):
1. `build_catalog`: a fixed list of generic web searches about occupational and financial-statement fraud;
   an LLM turns each batch of results into `Scheme` records using only what the sources say (every scheme
   keeps at least one source URL from the results), then a de-duplication pass merges schemes with the same
   meaning. `covered_by` names the existing lead finders that address a scheme. Saved to research/catalog.json.
2. `research_anomaly`: an unusual finding that no finder explains, described generically, is matched against
   the catalog first; only if nothing matches is there one web search and a short summary with sources.

Query safety: a query must already be generic. `check_query` rejects any query naming a person, supplier or
customer from the case (the caller passes those names) or carrying a case ID (p-…, supplier-…, customer-…,
ACCT-…, GJ-…, a 6-digit employee number). It never tries to scrub a query.

Every Tavily response is cached under research/cache/<sha256 of query>.json and a cached query never hits the
network again; uncached searches are capped per run. Each per-query LLM extraction is cached under
research/extracted/ (by hash of prompt and results), so an interrupted build resumes without repeating work. The API key is sent only in the Authorization header and
is never written, printed or put in an exception message.

Live use: `uv run python -m auditclue.research catalog` and `uv run python -m auditclue.research anomaly "..."`.
"""

import hashlib
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, Field

from auditclue.config import REPO_ROOT, Settings, load_settings

RESEARCH_DIR = REPO_ROOT / "research"
GAPS_PATH = REPO_ROOT / "research" / "scheme_gaps.md"
TAVILY_URL = "https://api.tavily.com/search"
LIVE_MODEL = "gemini-3.8-flash"  # "gemini-flash-latest" returns 404 for this API key (checked 28 Nov)
MAX_SEARCHES = 40

# Tokens that identify something in the case data. Never allowed in a web query.
ID_PATTERNS = [
    re.compile(r"\bp-\d+", re.IGNORECASE),
    re.compile(r"\bsupplier-\d+", re.IGNORECASE),
    re.compile(r"\bcustomer-\d+", re.IGNORECASE),
    re.compile(r"\bACCT-\d+", re.IGNORECASE),
    re.compile(r"\bGJ-\d{4}-\d+", re.IGNORECASE),
    re.compile(r"(?<!\d)\d{6}(?!\d)"),  # employee number
]

# The fixed catalog searches: generic topics only. At most MAX_SEARCHES.
CATALOG_QUERIES = [
    # asset misappropriation
    "billing schemes occupational fraud shell company invoices red flags",
    "fictitious vendor fraud employee owned supplier red flags accounts payable",
    "personal purchases on company invoices non-accomplice vendor fraud schemes",
    "duplicate invoice payment fraud accounts payable red flags",
    "vendor bank account change fraud diverted supplier payments",
    "ghost employee payroll fraud red flags",
    "payroll fraud falsified hours overtime commission schemes",
    "severance and terminated employee payroll fraud continued salary",
    "expense reimbursement fraud overstated mischaracterized fictitious expenses",
    "duplicate expense claims receipts manipulation fraud detection",
    "check tampering forged altered cheque payment fraud schemes",
    "wire transfer payment instruction tampering internal fraud",
    "skimming fraud unrecorded sales receivables lapping",
    "cash larceny fraud schemes red flags",
    "refund and credit note fraud fictitious customer refunds",
    "inventory theft fraud concealment write-offs scrap red flags",
    "inventory count manipulation fictitious inventory audit red flags",
    "fixed asset misappropriation fraud disposal theft red flags",
    "company credit card purchasing card fraud employee",
    # corruption
    "conflict of interest undisclosed supplier ownership procurement fraud",
    "kickback schemes procurement inflated prices vendor overbilling",
    "bid rigging procurement fraud red flags",
    "purchases split to avoid approval threshold fraud red flags",
    "price inflation same supplier procurement fraud approval",
    # financial statement fraud
    "revenue recognition fraud premature fictitious revenue red flags",
    "sales cut-off manipulation year-end revenue reversed credit notes",
    "channel stuffing bill and hold fraud",
    "round-tripping transactions fraud customer funded by company",
    "improper capitalization of expenses fraud",
    "cookie jar reserves manipulation accruals earnings management fraud",
    "fictitious assets overstated receivables fraud",
    "concealed liabilities unrecorded expenses fraud",
    "related party transactions undisclosed fraud red flags",
    "sales incentive bonus target manipulation fraud",
    # journal-entry testing and false positives
    "journal entry testing fraud red flags manual entries auditing",
    "management override of controls journal entries fraud",
    "segregation of duties violations approval outside authority fraud",
    "legitimate anomalies false positives in fraud detection accounts payable",
    "false positives fraud detection honest errors reversed entries",
]

# Detectors that exist (lead finders in auditclue/leads/, document cross-checks in auditclue/crosschecks/) and
# the scheme names (regex) each addresses. Matched on the scheme name only; update when a detector is added.
_VENDOR_OWNED = (r"shell|fictitious (vendor|supplier)|(ghost|phantom|fake|sham) (vendor|supplier)|"
                 r"conflicts? of interest|undisclosed (supplier|vendor|ownership|interest)|employee.owned")
_RELATED = _VENDOR_OWNED + r"|related.party"
_ACCOUNT_DIVERTED = (r"bank account change|bank detail|diverted|diversion|redirect|vendor (email|phishing)|"
                     r"email spoofing|compromised vendor email")
DETECTOR_COVERAGE: dict[str, re.Pattern] = {
    # lead finders
    "fast_payment": re.compile(_VENDOR_OWNED, re.IGNORECASE),
    "duplicate_payment": re.compile(r"duplicate (invoice|payment|billing)|double (payment|billing)|paid twice",
                                    re.IGNORECASE),
    "split_under_limit": re.compile(r"split|approval (threshold|limit)|under (the )?(approval )?limit|"
                                    r"below (the )?(approval )?(threshold|limit)", re.IGNORECASE),
    # document cross-checks
    "payee_account_vs_master": re.compile(_ACCOUNT_DIVERTED, re.IGNORECASE),
    "bank_change_before_payment": re.compile(_ACCOUNT_DIVERTED, re.IGNORECASE),
    "payee_account_held_by_other": re.compile(
        r"ghost employee|direct deposit|" + _VENDOR_OWNED, re.IGNORECASE),
    "amount_vs_bank_or_ledger": re.compile(
        r"(check|cheque) (tampering|washing)|altered (check|cheque|payment|wire)|wire (transfer )?tampering|"
        r"payment instruction", re.IGNORECASE),
    "claim_above_receipt": re.compile(r"overstated expense|inflated expense|receipt alteration|altered receipt",
                                      re.IGNORECASE),
    "requester_accepted_no_stores": re.compile(_VENDOR_OWNED + r"|goods not received|fictitious purchase",
                                               re.IGNORECASE),
    "registry_owner_is_employee": re.compile(_RELATED, re.IGNORECASE),
    "registry_owner_household_or_address": re.compile(_RELATED, re.IGNORECASE),
}

# Document kinds the tool can obtain (docs/cortea/document_kinds.md); used in `proving_documents`.
DOCUMENT_KINDS = [
    "purchase_order", "supplier_invoice", "ap_voucher", "ap_adjustment_note", "goods_receipt", "delivery_note",
    "payment_instruction", "payment_confirmation", "payee_setup", "account_holder", "vendor_master",
    "vendor_change_history", "registry_extract", "supplier_contract_file", "bank_statement",
    "entry_correspondence", "entry_change_history", "sales_order", "customer_invoice", "dispatch_record",
    "receipt_advice", "customer_master", "contract_file", "credit_note", "bonus_plan_statement",
    "incentive_statement", "claim_form", "expense_receipt", "expense_claims_list", "claim_adjustment_note",
    "personnel_file", "payslip", "timesheet", "bank_change_history", "payroll_register", "journal_voucher",
    "wire_instruction", "stock_count_sheet", "stock_movements", "loan_notice", "property_purchase_file",
    "rent_invoice",
]


class UnsafeQuery(ValueError):
    """A web query that names someone or something from the case data."""


class SearchCapReached(RuntimeError):
    """The per-run cap on uncached Tavily searches was reached."""


class LLM(Protocol):
    def extract(self, parts: list, schema: type[BaseModel]) -> BaseModel: ...


class Scheme(BaseModel):
    scheme_id: str
    name: str
    description: str
    ledger_signals: list[str]
    proving_documents: list[str]
    innocent_lookalikes: list[str]
    sources: list[str]
    covered_by: list[str] = Field(default_factory=list)


class AnomalyResearch(BaseModel):
    known: bool
    matching_scheme_ids: list[str]
    summary: str
    sources: list[str]


# --- LLM response schemas -------------------------------------------------------------------------


class SchemeDraft(BaseModel):
    name: str
    description: str
    ledger_signals: list[str]
    proving_documents: list[str]
    innocent_lookalikes: list[str]
    source_urls: list[str]


class SchemeBatch(BaseModel):
    schemes: list[SchemeDraft]


class MergeGroup(BaseModel):
    ids: list[str]
    name: str
    description: str


class DedupPlan(BaseModel):
    groups: list[MergeGroup]
    out_of_scope_ids: list[str] = Field(default_factory=list)


class AnomalyMatch(BaseModel):
    matching_scheme_ids: list[str]
    summary: str


class AnomalySummary(BaseModel):
    summary: str
    source_urls: list[str]


class Suggestion(BaseModel):
    scheme_id: str
    approach: Literal["ledger finder", "document cross-check"]
    reason: str


class SuggestionList(BaseModel):
    suggestions: list[Suggestion]


# --- query safety ---------------------------------------------------------------------------------


def check_query(query: str, forbidden_terms: Iterable[str] = ()) -> None:
    """Raise UnsafeQuery if the query names a case party or carries a case ID. The query is not echoed."""
    for pattern in ID_PATTERNS:
        if pattern.search(query):
            raise UnsafeQuery("query contains a case identifier; describe the finding generically")
    lowered = query.casefold()
    for term in forbidden_terms:
        term = term.strip().casefold()
        if term and re.search(rf"(?<!\w){re.escape(term)}(?!\w)", lowered):
            raise UnsafeQuery("query contains a name from the case; describe the finding generically")


# --- Tavily ---------------------------------------------------------------------------------------


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class TavilySearch:
    """Cached Tavily search. Cached queries are free; uncached ones count against `max_searches`."""

    def __init__(self, key: str, cache_dir: Path, *, max_searches: int,
                 transport: httpx.BaseTransport | None = None):
        self._key = key
        self.cache_dir = cache_dir
        self.max_searches = max_searches
        self.searches = 0
        self._transport = transport

    def __repr__(self) -> str:
        return f"TavilySearch(searches={self.searches}, max_searches={self.max_searches})"

    def is_cached(self, query: str) -> bool:
        return (self.cache_dir / f"{_sha256(query)}.json").exists()

    def search(self, query: str) -> list[dict]:
        path = self.cache_dir / f"{_sha256(query)}.json"
        if path.exists():
            return json.loads(path.read_text())["results"]
        if self.searches >= self.max_searches:
            raise SearchCapReached(f"Tavily search cap of {self.max_searches} reached")
        if not self._key:
            raise RuntimeError("no Tavily API key configured (TAVILY_API_KEY)")
        self.searches += 1
        body = {"query": query, "search_depth": "advanced", "max_results": 5, "include_answer": False}
        with httpx.Client(transport=self._transport, timeout=60) as client:
            response = client.post(TAVILY_URL, json=body, headers={"Authorization": f"Bearer {self._key}"})
        if response.status_code != 200:
            raise RuntimeError(f"Tavily search failed with HTTP {response.status_code}")
        results = [
            {k: item.get(k) for k in ("title", "url", "content", "score")}
            for item in response.json().get("results", [])
        ]
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"query": query, "results": results}, indent=2, ensure_ascii=False) + "\n")
        return results


def _format_results(results: list[dict]) -> str:
    blocks = []
    for n, item in enumerate(results, 1):
        blocks.append(f"Source {n}\nURL: {item['url']}\nTitle: {item.get('title') or ''}\n"
                      f"Content: {item.get('content') or ''}")
    return "\n\n".join(blocks)


# --- catalog --------------------------------------------------------------------------------------

EXTRACT_PROMPT = """These are public web articles about fraud schemes in company accounting (general background,
not about any person or company). List every distinct fraud scheme the sources describe.
For each scheme, using only what the sources say:
- name: a short generic name; description: one or two sentences on how it works.
- ledger_signals: what it looks like in a general ledger (entries, amounts, dates, timing, accounts, counterparties).
- proving_documents: documents that would confirm or rule it out. Use these document kind names where one fits:
  {kinds}; otherwise a short plain name.
- innocent_lookalikes: legitimate situations that look similar (empty if the sources give none).
- source_urls: the URL(s) of the sources above that describe this scheme, copied exactly. At least one.
Do not add schemes the sources do not describe. Search topic: {query}"""

DEDUP_PROMPT = """Below is a list of fraud schemes, one per line as `id | name | description`.
1. Find groups of two or more schemes that describe the same mechanism, whatever they are called: for example
   "Shell company scheme", "Fictitious vendor scheme" and "Ghost vendors" are one scheme; three wordings of
   bill-and-hold are one scheme. Keep schemes apart when the mechanism differs (a personal purchase on a real
   vendor's invoice is not a shell company; skimming is not cash larceny). For each group return the ids, a
   short generic name and a one- or two-sentence description. A scheme without duplicates gets no group.
2. List in out_of_scope_ids the schemes that are not committed through a company's own books by its employees,
   managers or business partners: consumer or retail customer fraud (returns, chargebacks, wardrobing), scams on
   individuals, personal tax fraud, cybercrime with no insider or book entry."""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")[:60] or "scheme"


def _union(lists: Iterable[list[str]]) -> list[str]:
    seen: dict[str, None] = {}
    for items in lists:
        for item in items:
            if item.strip():
                seen.setdefault(item.strip(), None)
    return list(seen)


def coverage_for(name: str) -> list[str]:
    """Names of existing lead finders that address a scheme with this name."""
    return [detector for detector, pattern in DETECTOR_COVERAGE.items() if pattern.search(name)]


def _merge(schemes: list[Scheme], scheme_id: str, name: str, description: str) -> Scheme:
    return Scheme(
        scheme_id=scheme_id, name=name, description=description,
        ledger_signals=_union(s.ledger_signals for s in schemes),
        proving_documents=_union(s.proving_documents for s in schemes),
        innocent_lookalikes=_union(s.innocent_lookalikes for s in schemes),
        sources=_union(s.sources for s in schemes),
    )


def _assign_ids(schemes: list[Scheme]) -> list[Scheme]:
    used: set[str] = set()
    out = []
    for scheme in schemes:
        base = _slug(scheme.name)
        scheme_id, n = base, 2
        while scheme_id in used:
            scheme_id, n = f"{base}-{n}", n + 1
        used.add(scheme_id)
        out.append(scheme.model_copy(update={"scheme_id": scheme_id}))
    return out


def _merge_by_name(schemes: list[Scheme]) -> list[Scheme]:
    groups: dict[str, list[Scheme]] = {}
    for scheme in schemes:
        groups.setdefault(_slug(scheme.name), []).append(scheme)
    return [_merge(group, group[0].scheme_id, group[0].name, max((s.description for s in group), key=len))
            for group in groups.values()]


def _dedup(schemes: list[Scheme], llm: LLM, cache_dir: Path) -> list[Scheme]:
    schemes = _assign_ids(_merge_by_name(schemes))
    if len(schemes) < 2:
        return schemes
    listing = "\n".join(f"{s.scheme_id} | {s.name} | {s.description}" for s in schemes)
    plan = _cached_extract(llm, [DEDUP_PROMPT, listing], DedupPlan, cache_dir)
    dropped = set(plan.out_of_scope_ids)
    schemes = [s for s in schemes if s.scheme_id not in dropped]
    by_id = {s.scheme_id: s for s in schemes}
    group_of: dict[str, MergeGroup] = {}
    for group in plan.groups:
        ids = [i for i in dict.fromkeys(group.ids) if i in by_id and i not in group_of]
        if len(ids) >= 2:
            group_of.update({i: group.model_copy(update={"ids": ids}) for i in ids})
    out: list[Scheme] = []
    for scheme in schemes:
        group = group_of.get(scheme.scheme_id)
        if group is None:
            out.append(scheme)
        elif group.ids[0] == scheme.scheme_id:
            members = [s for s in schemes if s.scheme_id in group.ids]
            out.append(_merge(members, scheme.scheme_id, group.name, group.description))
    return _assign_ids(_merge_by_name(out))


def _cached_extract(llm: LLM, parts: list[str], schema: type[BaseModel], cache_dir: Path) -> BaseModel:
    """llm.extract, cached on disk by the hash of the prompt and inputs (a rerun repeats no LLM call)."""
    path = cache_dir / f"{_sha256(schema.__name__ + chr(0) + chr(0).join(parts))}.json"
    if path.exists():
        return schema.model_validate_json(path.read_text())
    result = llm.extract(parts, schema)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(result.model_dump_json(indent=2) + "\n")
    return result


def build_catalog(settings: Settings, llm: LLM, *, max_searches: int = MAX_SEARCHES,
                  queries: list[str] | None = None, root: Path = RESEARCH_DIR,
                  transport: httpx.BaseTransport | None = None) -> list[Scheme]:
    """Search, structure, de-duplicate and save the scheme catalog to <root>/catalog.json."""
    queries = list(CATALOG_QUERIES if queries is None else queries)
    for query in queries:
        check_query(query)
    tavily = TavilySearch(settings.tavily_key, root / "cache", max_searches=max_searches, transport=transport)
    drafts: list[Scheme] = []
    for query in queries:
        if not tavily.is_cached(query) and tavily.searches >= max_searches:
            continue  # cap reached; later cached queries are still used
        results = tavily.search(query)
        if not results:
            continue
        allowed = {item["url"] for item in results}
        parts = [EXTRACT_PROMPT.format(kinds=", ".join(DOCUMENT_KINDS), query=query), _format_results(results)]
        batch = _cached_extract(llm, parts, SchemeBatch, root / "extracted")
        for draft in batch.schemes:
            sources = [u for u in dict.fromkeys(draft.source_urls) if u in allowed]
            if not sources or not draft.name.strip():
                continue
            drafts.append(Scheme(
                scheme_id="", name=draft.name.strip(), description=draft.description.strip(),
                ledger_signals=draft.ledger_signals, proving_documents=draft.proving_documents,
                innocent_lookalikes=draft.innocent_lookalikes, sources=sources,
            ))
    catalog = [s.model_copy(update={"covered_by": coverage_for(s.name)}) for s in _dedup(drafts, llm, root / "extracted")]
    save_catalog(catalog, root / "catalog.json")
    return catalog


def save_catalog(catalog: list[Scheme], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([s.model_dump() for s in catalog], indent=2, ensure_ascii=False) + "\n")


def load_catalog(path: Path = RESEARCH_DIR / "catalog.json") -> list[Scheme]:
    return [Scheme.model_validate(item) for item in json.loads(path.read_text())]


# --- anomaly lookup -------------------------------------------------------------------------------

MATCH_PROMPT = """An auditor found something unusual in a company's records that no existing check explains.
Finding (generic description): {description}
Below is a catalog of known fraud schemes, one per line as `id | name | description | ledger signals`.
Return the ids of the schemes this finding is a typical sign of (empty if none fits well), and a two- or
three-sentence summary of how the matching schemes would explain it and what innocent explanations exist.
This is background only; do not assess any person."""

SUMMARY_PROMPT = """An auditor found something unusual in a company's records that no known scheme in their
catalog explains. Finding (generic description): {description}
Using only the web sources below, summarise in three or four sentences which fraud schemes or legitimate
situations could produce this finding and what documents would tell them apart. Return the URLs of the sources
you used, copied exactly. This is background only; do not assess any person."""


def research_anomaly(description: str, settings: Settings, llm: LLM, *, catalog: list[Scheme],
                     forbidden_terms: Iterable[str] = (), root: Path = RESEARCH_DIR,
                     transport: httpx.BaseTransport | None = None) -> AnomalyResearch:
    """Match a generic description of a finding against the catalog; else one web search. Cached."""
    forbidden = list(forbidden_terms)
    check_query(description, forbidden)
    cache = root / "anomalies" / f"{_sha256(description)}.json"
    if cache.exists():
        return AnomalyResearch.model_validate_json(cache.read_text())

    by_id = {s.scheme_id: s for s in catalog}
    listing = "\n".join(f"{s.scheme_id} | {s.name} | {s.description} | {'; '.join(s.ledger_signals)}"
                        for s in catalog)
    match = llm.extract([MATCH_PROMPT.format(description=description), listing], AnomalyMatch)
    ids = [i for i in dict.fromkeys(match.matching_scheme_ids) if i in by_id]
    if ids:
        result = AnomalyResearch(known=True, matching_scheme_ids=ids, summary=match.summary,
                                 sources=_union(by_id[i].sources for i in ids))
    else:
        query = f"{description} fraud scheme red flags"
        check_query(query, forbidden)
        tavily = TavilySearch(settings.tavily_key, root / "cache", max_searches=1, transport=transport)
        results = tavily.search(query)
        allowed = {item["url"] for item in results}
        summary = llm.extract([SUMMARY_PROMPT.format(description=description), _format_results(results)],
                              AnomalySummary)
        result = AnomalyResearch(known=False, matching_scheme_ids=[], summary=summary.summary,
                                 sources=[u for u in dict.fromkeys(summary.source_urls) if u in allowed])
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"description": description, **result.model_dump()}, indent=2,
                                ensure_ascii=False) + "\n")
    return result


# --- gaps report ----------------------------------------------------------------------------------

SUGGEST_PROMPT = """For each fraud scheme below (`id | name | ledger signals | proving documents`), say whether
an audit tool should detect it with a "ledger finder" (a query over general-ledger entries: dates, amounts,
accounts, counterparties, who keyed them) or a "document cross-check" (comparing fields across requested
documents, because the ledger alone cannot show it). Give a one-line reason. Return one item per id."""


def write_scheme_gaps(catalog: list[Scheme], path: Path, llm: LLM, *, cache_dir: Path | None = None) -> None:
    """Write the schemes with no finder, most-sourced first, with signals, documents and a suggestion.

    With `cache_dir`, the suggestion call is cached there like the catalog extractions.
    """
    gaps = sorted((s for s in catalog if not s.covered_by), key=lambda s: (-len(set(s.sources)), s.name))
    suggestions: dict[str, Suggestion] = {}
    if gaps:
        listing = "\n".join(f"{s.scheme_id} | {s.name} | {'; '.join(s.ledger_signals)} | "
                            f"{', '.join(s.proving_documents)}" for s in gaps)
        parts = [SUGGEST_PROMPT, listing]
        reply = _cached_extract(llm, parts, SuggestionList, cache_dir) if cache_dir else llm.extract(parts, SuggestionList)
        suggestions = {x.scheme_id: x for x in reply.suggestions}
    covered = sorted({d for s in catalog for d in s.covered_by})
    lines = [
        "# Fraud schemes with no detector yet",
        "",
        f"Generated by `auditclue.research` from research/catalog.json ({len(catalog)} schemes, "
        f"{len(gaps)} without one). Existing detectors (lead finders and document cross-checks): {', '.join(covered) or 'none'}.",
        "Ordered by the number of distinct sources that describe each scheme. Background only: this informs",
        "which finders and cross-checks to build; it never decides anything about a case.",
        "",
    ]
    for n, scheme in enumerate(gaps, 1):
        count = len(set(scheme.sources))
        suggestion = suggestions.get(scheme.scheme_id)
        lines += [
            f"## {n}. {scheme.name} ({count} source{'s' if count != 1 else ''})",
            "",
            f"`{scheme.scheme_id}`: {scheme.description}",
            "",
            f"- Ledger signals: {'; '.join(scheme.ledger_signals) or 'none given'}",
            f"- Proving documents: {', '.join(scheme.proving_documents) or 'none given'}",
            f"- Innocent look-alikes: {'; '.join(scheme.innocent_lookalikes) or 'none given'}",
            f"- Suggestion: {f'{suggestion.approach}: {suggestion.reason}' if suggestion else 'none'}",
            f"- Sources: {' '.join(dict.fromkeys(scheme.sources))}",
            "",
        ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines))


# --- live -----------------------------------------------------------------------------------------


def live_llm(settings: Settings) -> LLM:
    """The project's GeminiClient on the flash model."""
    from auditclue.gemini import GeminiClient

    return GeminiClient(settings, model=LIVE_MODEL)


def main(argv: list[str]) -> int:
    settings = load_settings()
    llm = live_llm(settings)
    if argv[:1] == ["catalog"]:
        catalog = build_catalog(settings, llm)
        write_scheme_gaps(catalog, GAPS_PATH, llm, cache_dir=RESEARCH_DIR / "extracted")
        print(f"{len(catalog)} schemes, {sum(1 for s in catalog if not s.covered_by)} without a finder")
        return 0
    if argv[:1] == ["anomaly"] and len(argv) == 2:
        result = research_anomaly(argv[1], settings, llm, catalog=load_catalog())
        print(result.model_dump_json(indent=2))
        return 0
    print('usage: python -m auditclue.research catalog | anomaly "<generic description>"', file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
