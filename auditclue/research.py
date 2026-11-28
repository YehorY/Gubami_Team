"""Fraud scheme research with Tavily: a catalog of known schemes, a detector build list, and a lookup for
unusual findings. Background for the auditor only: research never changes a case file or who is accused.

1. `build_catalog`: a fixed list of generic web searches about occupational and financial-statement fraud.
   What each part of a `Scheme` rests on:
   - name, description, sources: an LLM reads each batch of cached search results and lists the schemes the
     sources describe; every scheme keeps only source URLs that were in the results.
   - ledger_signals: extracted by the LLM from those sources, but often paraphrased or generalised. A scheme's
     `signals_basis` is "from_sources" only when every signal's content words (at least 60%) occur in the cited
     cached text; otherwise "inferred", with the failing signals in `inferred_signals`. Narrative anecdotes
     (dated case stories, named companies) are dropped.
   - proving_documents: suggested by the LLM from our list of requestable document kinds, not taken from the
     sources (`documents_basis` = "suggested_by_model").
   - cluster_id, in_scope / scope_note, detectable_with, organiser_listed, coverage / covered_by: hand-reviewed
     in this module (`REVIEW`, `CLUSTERS`); a scheme missing from `REVIEW` is marked `reviewed=False`.
   A de-duplication pass (LLM) merges schemes with the same meaning; clusters then group near-duplicates.
2. `write_scheme_gaps`: research/scheme_gaps.md, a build list with one row per cluster that is in scope,
   detectable with the data the tool can get, and not fully covered by an existing detector.
3. `research_anomaly`: an unusual finding that no detector explains, described generically, is matched against
   the in-scope catalog first; only if nothing matches is there one web search and a short summary with sources.

Query safety: a query must already be generic. `check_query` rejects a query that contains any distinctive
token of a staff, supplier or customer name from the case (first names and surnames; company name words that
are not generic company or industry words), in any case, spacing or punctuation, or any case identifier in any
spelling (p-, supplier-, customer-, ACCT-, GJ-, doc- and document numbers with any or no separator, a digit run
of 9 or more, an employee number of the dataset even with a separator inside). It never tries to scrub a query.
`research_anomaly` requires the case's names (`CaseTerms`); the CLI loads them from the dataset's records.

Every Tavily response is cached under research/cache/<sha256 of the normalised query>.json and a cached query
never hits the network again; uncached searches are capped per catalog run and per process for anomalies. Every
LLM reply used for the catalog is cached under research/extracted/, so the catalog rebuilds offline. The API key
is sent only in the Authorization header and is never written, printed or put in an exception message.

Live use:
    uv run python -m auditclue.research catalog
    uv run python -m auditclue.research anomaly <dataset> "<generic description>"
"""

import csv
import hashlib
import json
import re
import sys
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from auditclue.config import REPO_ROOT, Settings, case_dir, load_settings

RESEARCH_DIR = REPO_ROOT / "research"
GAPS_PATH = REPO_ROOT / "research" / "scheme_gaps.md"
TAVILY_URL = "https://api.tavily.com/search"
LIVE_MODEL = "gemini-3.8-flash"  # "gemini-flash-latest" returns 404 for this API key (checked 28 Nov)
MAX_SEARCHES = 40
ANOMALY_SEARCH_CAP = 10  # uncached anomaly searches per process
_anomaly_searches = 0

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



# --- query safety ---------------------------------------------------------------------------------

_SEP = r"[\s_\-‐-―−]?"  # optional space, underscore or any dash
_START = r"(?<![a-z0-9])"
_DOC_PREFIXES = "inv|po|payref|ec|cn|so|reg|bcr|hr|rcpt|dn|cpo|sc|br|ce"
ID_PATTERNS = [
    re.compile(rf"{_START}(p|supplier|customer|acct){_SEP}\d{{3,}}", re.IGNORECASE),
    re.compile(rf"{_START}gj{_SEP}\d{{4}}{_SEP}\d+", re.IGNORECASE),
    re.compile(rf"{_START}doc{_SEP}(?=[0-9a-f]*\d)[0-9a-f]{{6,}}", re.IGNORECASE),
    re.compile(rf"{_START}({_DOC_PREFIXES}){_SEP}\d{{4,}}", re.IGNORECASE),
]
_DIGIT_RUN = re.compile(r"\d(?:[\s_\-‐-―−]?\d)*")
MIN_ACCOUNT_DIGITS = 9

LEGAL_FORMS = {
    "llc", "ltd", "limited", "inc", "incorporated", "co", "corp", "corporation", "company", "plc", "gmbh", "ag",
    "sa", "bv", "nv", "lp", "llp", "pty", "srl", "spa", "oy", "ab", "as",
}
# Words that do not identify a company: legal forms, connectives, and ordinary industry words (the ordinary
# English words found in the practice supplier and customer names, plus common ones). Anything else in a
# company name (a coined name such as "Quillmont") is distinctive.
GENERIC_COMPANY_WORDS = LEGAL_FORMS | {
    "and", "of", "the", "for", "group", "holdings", "partners", "international", "global", "national",
    "actuators", "alloys", "automation", "bearings", "belt", "brokers", "castings", "chambers", "cleaning",
    "composites", "consortium", "consulting", "deep", "electronics", "energy", "extraction", "facilities",
    "fasteners", "freight", "insurance", "labs", "launch", "legal", "lumbar", "machine", "materials", "metals",
    "minerals", "mining", "optics", "orbital", "ore", "power", "processing", "propellant", "prospecting",
    "radiation", "resources", "rigs", "seals", "security", "services", "software", "space", "staffing", "survey",
    "systems", "test", "thermal", "tools", "vacuum", "supply", "supplies", "manufacturing", "industries",
    "solutions", "technologies", "technology", "engineering", "trading", "components", "equipment", "products",
    "works", "logistics", "hydraulics", "gaskets", "chemicals", "electric", "industrial", "partners", "estates",
    "properties", "capital", "finance", "bank", "foods", "transport", "construction", "design", "media",
}


def _words(text: str) -> list[str]:
    """Case-, accent- and punctuation-insensitive words."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    return re.sub(r"[^a-z0-9]+", " ", text).split()


class CaseTerms(BaseModel):
    """Names and numbers from the case that must never appear in a web query."""

    persons: list[str] = Field(default_factory=list)
    companies: list[str] = Field(default_factory=list)
    employee_numbers: list[str] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.persons or self.companies or self.employee_numbers)

    @classmethod
    def from_names(cls, names: Iterable[str]) -> "CaseTerms":
        """Split plain names into companies (a legal form among the words) and persons."""
        persons, companies = [], []
        for name in names:
            (companies if LEGAL_FORMS & set(_words(name)) else persons).append(name)
        return cls(persons=persons, companies=companies)

    def tokens(self) -> tuple[set[str], set[str]]:
        """(distinctive single words, multi-word phrases for names made only of generic words)."""
        words: set[str] = set()
        phrases: set[str] = set()
        for name in self.persons:
            words |= {w for w in _words(name) if len(w) >= 2 and not w.isdigit()}  # skip initials
        for name in self.companies:
            parts = _words(name)
            distinctive = {w for w in parts if len(w) >= 3 and w not in GENERIC_COMPANY_WORDS and not w.isdigit()}
            words |= distinctive
            core = [w for w in parts if w not in LEGAL_FORMS]
            if not distinctive and core:
                phrases.add(" ".join(core))
        return words, phrases


def check_query(query: str, terms: CaseTerms | None = None) -> None:
    """Raise UnsafeQuery if the query names a case party or carries a case ID. The query is not echoed."""
    for pattern in ID_PATTERNS:
        if pattern.search(query):
            raise UnsafeQuery("query contains a case identifier; describe the finding generically")
    employee_numbers = {re.sub(r"\D", "", n) for n in (terms.employee_numbers if terms else [])} - {""}
    for run in _DIGIT_RUN.findall(query):
        digits = re.sub(r"\D", "", run)
        if len(digits) >= MIN_ACCOUNT_DIGITS or digits in employee_numbers:
            raise UnsafeQuery("query contains a case identifier; describe the finding generically")
    if terms is None:
        return
    words, phrases = terms.tokens()
    query_words = _words(query)
    joined = f" {' '.join(query_words)} "
    if words & set(query_words) or any(f" {phrase} " in joined for phrase in phrases):
        raise UnsafeQuery("query contains a name from the case; describe the finding generically")


def _csv_rows(path: Path, key: str) -> list[dict[str, str]]:
    """Rows of a records CSV whose table header contains `key` (the files start with a few metadata lines)."""
    rows = list(csv.reader(path.open(newline="", encoding="utf-8")))
    start = next((i for i, row in enumerate(rows) if key in row), None)
    if start is None:
        return []
    header = rows[start]
    return [dict(zip(header, row)) for row in rows[start + 1:] if len(row) >= len(header)]


def load_case_terms(dataset: str) -> CaseTerms:
    """Staff, supplier and customer names and employee numbers from data/<dataset>/records/company/."""
    folder = case_dir(dataset) / "records" / "company"
    files = {"staff": "staff-directory.csv", "suppliers": "supplier-list.csv", "customers": "customer-list.csv"}
    missing = [name for name in files.values() if not (folder / name).exists()]
    if missing:
        raise RuntimeError(f"cannot load case names for {dataset!r}: missing {', '.join(missing)}")
    staff = _csv_rows(folder / files["staff"], "Name")
    companies = [r["Name"] for f in ("suppliers", "customers") for r in _csv_rows(folder / files[f], "Name")]
    terms = CaseTerms(persons=[r["Name"] for r in staff if r.get("Name")],
                      companies=[c for c in companies if c],
                      employee_numbers=[r["Employee no"] for r in staff if r.get("Employee no")])
    if not terms.persons or not terms.companies:
        raise RuntimeError(f"cannot load case names for {dataset!r}: empty staff or supplier/customer list")
    return terms


def _as_terms(forbidden_terms: "CaseTerms | Iterable[str]") -> CaseTerms:
    terms = forbidden_terms if isinstance(forbidden_terms, CaseTerms) else CaseTerms.from_names(forbidden_terms)
    if terms.is_empty():
        raise ValueError("forbidden_terms is empty: pass the case's staff, supplier and customer names")
    return terms


class UnsafeQuery(ValueError):
    """A web query that names someone or something from the case data."""


class SearchCapReached(RuntimeError):
    """The cap on uncached Tavily searches was reached."""


class LLM(Protocol):
    def extract(self, parts: list, schema: type[BaseModel]) -> BaseModel: ...


# --- models ---------------------------------------------------------------------------------------


class Scheme(BaseModel):
    scheme_id: str
    name: str
    description: str
    ledger_signals: list[str]
    proving_documents: list[str]
    innocent_lookalikes: list[str]
    sources: list[str]
    covered_by: list[str] = Field(default_factory=list)
    coverage: Literal["full", "partial", "none"] = "none"
    coverage_note: str = ""
    cluster_id: str = ""
    in_scope: bool = True
    scope_note: str = ""
    detectable_with: list[str] = Field(default_factory=list)
    organiser_listed: bool = False
    organiser_pattern: str = ""
    documents_basis: Literal["suggested_by_model"] = "suggested_by_model"
    signals_basis: Literal["from_sources", "inferred", "none"] = "inferred"
    inferred_signals: list[str] = Field(default_factory=list)
    reviewed: bool = False


class AnomalyResearch(BaseModel):
    known: bool
    matching_scheme_ids: list[str]
    summary: str
    sources: list[str]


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


# --- Tavily ---------------------------------------------------------------------------------------


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def query_key(query: str) -> str:
    """Cache key of a query: case and whitespace do not matter."""
    return _sha256(" ".join(query.casefold().split()))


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

    def _path(self, query: str) -> Path:
        return self.cache_dir / f"{query_key(query)}.json"

    def is_cached(self, query: str) -> bool:
        return self._path(query).exists()

    def search(self, query: str) -> list[dict]:
        path = self._path(query)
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


def _source_texts(cache_dir: Path) -> dict[str, str]:
    """URL -> all cached text (title and content) for that URL."""
    texts: dict[str, list[str]] = {}
    for path in sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []:
        for item in json.loads(path.read_text()).get("results", []):
            texts.setdefault(item["url"], []).append(f"{item.get('title') or ''} {item.get('content') or ''}")
    return {url: "\n".join(parts) for url, parts in texts.items()}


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
    """Search, structure, de-duplicate, review and save the scheme catalog to <root>/catalog.json."""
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
    texts = _source_texts(root / "cache")
    catalog = [apply_review(s, texts) for s in _dedup(drafts, llm, root / "extracted")]
    save_catalog(catalog, root / "catalog.json")
    return catalog


CATALOG_ABOUT = {
    "generated_by": "auditclue.research.build_catalog from the cached Tavily results in research/cache",
    "name_description_sources": "extracted by an LLM from the cached search results; every URL was in the results",
    "ledger_signals": "extracted by an LLM from those sources, often paraphrased; signals_basis is 'from_sources' "
                      "only when every signal's content words (60%) occur in the cited text, else 'inferred' "
                      "(failing signals in inferred_signals); dated or named case anecdotes are dropped",
    "proving_documents": "suggested by the model from the tool's requestable document kinds, not by the sources",
    "review": "cluster_id, in_scope, scope_note, detectable_with, organiser_listed, coverage and covered_by are "
              "hand-reviewed in auditclue/research.py (REVIEW, CLUSTERS)",
}


def save_catalog(catalog: list[Scheme], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"about": CATALOG_ABOUT, "schemes": [s.model_dump() for s in catalog]}
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def load_catalog(path: Path = RESEARCH_DIR / "catalog.json") -> list[Scheme]:
    data = json.loads(path.read_text())
    items = data["schemes"] if isinstance(data, dict) else data
    return [Scheme.model_validate(item) for item in items]


# --- review: organiser patterns, clusters, scope and coverage -------------------------------------

# The "Other patterns" (and the worked example) of docs/cortea/field_guide.txt, as generic phrases.
ORGANISER_PATTERNS = {
    "employee_owned_supplier": "a supplier secretly owned by an employee, paid fast, deliveries signed by the owner",
    "invoice_paid_twice": "the same invoice paid twice, sometimes into a different account",
    "expense_overclaim": "expense claims for more than was spent, or the same receipt claimed twice",
    "unfindable_supplier": "a supplier with no real address, or bank details that match an employee",
    "ghost_payroll": "salary to someone with no manager, no time records or a shared bank account",
    "split_under_limit": "several orders just below an approval threshold, same supplier, same week",
    "price_drift": "prices that drift up for one supplier, approved by the same person",
    "sales_wrong_period": "revenue just before year-end that is reversed or credited just after",
    "stock_assets_disappear": "write-offs, scrapping or lost stock and assets with thin paperwork",
    "count_not_supported": "a signed stock count that the movement records do not support",
    "costs_as_assets": "everyday spending booked as equipment or projects, so profit looks higher",
    "customer_funded_by_company": "a customer whose payments are funded by the company itself",
}

UNDETECTABLE = "not detectable with available data"
Build = Literal["ledger finder", "cross-check", "ledger finder + cross-check", ""]


@dataclass(frozen=True)
class Cluster:
    title: str
    build: Build = ""
    what: str = ""
    needs: tuple[str, ...] = ()  # "ledger", "free records: …", document kinds, or (UNDETECTABLE,)
    reason: str = ""  # why it is not detectable, when needs is (UNDETECTABLE,)


@dataclass(frozen=True)
class ReviewEntry:
    cluster: str
    organiser: str = ""
    coverage: Literal["full", "partial", "none"] = "none"
    detectors: tuple[str, ...] = ()
    note: str = ""
    scope: str = ""  # empty = in scope; else why it is out of scope


def _undetectable(title: str, reason: str) -> Cluster:
    return Cluster(title, needs=(UNDETECTABLE,), reason=reason)


CLUSTERS: dict[str, Cluster] = {
    # in scope, detectable
    "shell_vendor": Cluster(
        "Shell or fictitious supplier", "cross-check",
        "Supplier with no registry entry, a registered address that is no business address, or never a stores "
        "receipt; owner or address matching staff is already checked.",
        ("ledger", "vendor_master", "registry_extract", "goods_receipt", "payee_setup",
         "free records: supplier list", "free records: staff directory")),
    "duplicate_or_overpayment": Cluster(
        "Invoice paid twice or overpaid, refund diverted", "ledger finder",
        "Payments above the invoice amount, and supplier refunds received into an account that is not the "
        "company's; exact and re-keyed duplicates are already found.",
        ("ledger", "payment_instruction", "bank_statement", "receipt_advice", "ap_adjustment_note")),
    "inflated_invoice": Cluster(
        "Inflated or false supplier invoices", "cross-check",
        "Invoice total, quantities or unit prices above the purchase order and the goods receipt.",
        ("ledger", "purchase_order", "supplier_invoice", "goods_receipt", "delivery_note")),
    "price_drift": Cluster(
        "Prices drifting up for one supplier under one approver (kickbacks)", "ledger finder + cross-check",
        "Per supplier and item, unit prices rising over time on orders approved by the same person; compare "
        "with the item master price.",
        ("ledger", "purchase_order", "supplier_invoice", "free records: item master",
         "free records: authority matrix")),
    "personal_spend": Cluster(
        "Personal spending charged to the company", "cross-check",
        "Receipt merchant and items against the claimed business category; orders delivered to a non-company "
        "address.",
        ("claim_form", "expense_receipt", "purchase_order", "goods_receipt", "personnel_file")),
    "expense_overclaim": Cluster(
        "Claim higher than the receipt", "cross-check",
        "Already checked line by line; altered receipts that match the claim remain.",
        ("claim_form", "expense_receipt")),
    "duplicate_expense": Cluster(
        "Same expense claimed twice", "ledger finder + cross-check",
        "Same amount, date and merchant across one employee's claims and claim lines; the same receipt number "
        "claimed twice.",
        ("ledger", "expense_claims_list", "claim_form", "expense_receipt")),
    "fictitious_expense": Cluster(
        "Fabricated receipts", "cross-check",
        "Receipt numbering, merchant details and templates inconsistent across an employee's receipts.",
        ("claim_form", "expense_receipt")),
    "below_threshold_expense": Cluster(
        "Expense claims just below a threshold", "ledger finder",
        "Share of an employee's claims in a band just below the receipt or approval threshold of the expense "
        "policy, and who approved them.",
        ("ledger", "expense_claims_list", "free records: expense policy")),
    "split_purchases": Cluster(
        "Purchases split to stay under a limit", "ledger finder", "Already found by split_under_limit.",
        ("ledger", "purchase_order", "free records: authority matrix")),
    "vendor_bank_redirection": Cluster(
        "Supplier bank details redirected", "cross-check",
        "Account changes and payee accounts are checked; falsified onboarding papers and fabricated invoices "
        "paid to the real account remain.",
        ("payment_instruction", "payee_setup", "account_holder", "vendor_master", "vendor_change_history",
         "bank_statement", "entry_change_history")),
    "payroll_diversion": Cluster(
        "Pay diverted to another account", "cross-check", "Already checked (bank change, account holder).",
        ("payslip", "bank_change_history", "account_holder", "personnel_file")),
    "ghost_employee": Cluster(
        "Pay to someone who isn't there", "ledger finder + cross-check",
        "Payroll payees with no manager, no timesheet rows or no HR actions; shared account and leaver pay are "
        "already checked.",
        ("ledger", "personnel_file", "timesheet", "payslip", "payroll_register", "free records: staff directory")),
    "payroll_inflation": Cluster(
        "Hours or pay rate inflated", "cross-check",
        "Payslip hours and rate against the timesheet and the personnel file; rate changes made by payroll "
        "staff in the change history.",
        ("payslip", "timesheet", "personnel_file", "entry_change_history", "payroll_register")),
    "revenue_timing": Cluster(
        "Sales booked in the wrong period", "ledger finder",
        "Revenue in the last days before period end credited or reversed in the first weeks after, by customer "
        "and sales rep; invoices before dispatch (bill-and-hold).",
        ("ledger", "customer_invoice", "credit_note", "dispatch_record", "sales_order", "incentive_statement")),
    "fictitious_revenue": Cluster(
        "Fictitious sales or inflated customer invoices", "cross-check",
        "Customer invoice without a matching sales order, dispatch record or receipt; invoice above the sales "
        "order.",
        ("ledger", "customer_invoice", "sales_order", "dispatch_record", "receipt_advice", "customer_master")),
    "round_tripping": Cluster(
        "Customer funded by the company", "ledger finder + cross-check",
        "A customer's receipts coming from an account the company paid out to shortly before (supplier, loan, "
        "advance).",
        ("ledger", "receipt_advice", "bank_statement", "payment_instruction", "registry_extract")),
    "receipts_diverted": Cluster(
        "Customer receipts diverted and concealed (lapping, credit notes, understated sales)", "cross-check",
        "Receipt payer different from the invoice customer; credit notes without a return against paid "
        "invoices; sales order value above the posted invoice.",
        ("ledger", "receipt_advice", "customer_invoice", "credit_note", "sales_order", "dispatch_record",
         "bank_statement")),
    "cash_larceny": Cluster(
        "Recorded cash taken", "ledger finder",
        "Receipts recorded in the ledger missing from the bank statement, or banked late or short.",
        ("ledger", "bank_statement", "receipt_advice")),
    "check_tampering": Cluster(
        "Altered or forged payments", "cross-check",
        "Amount and account are checked; preparer and approver on the wire instruction against the authority "
        "matrix remain.",
        ("wire_instruction", "payment_instruction", "payment_confirmation", "bank_statement",
         "free records: authority matrix")),
    "inventory_writeoff": Cluster(
        "Stock or assets written off with thin paperwork", "ledger finder + cross-check",
        "Write-off, scrap and disposal entries by preparer and approver, without a count sheet or disposal "
        "paperwork.",
        ("ledger", "journal_voucher", "stock_count_sheet", "stock_movements", "entry_change_history")),
    "falsified_shipments": Cluster(
        "Goods shipped to an employee", "cross-check",
        "Dispatch or delivery address matching an employee's home address.",
        ("dispatch_record", "delivery_note", "customer_master", "personnel_file")),
    "stock_count": Cluster(
        "Count not supported by movements", "cross-check",
        "Stock count sheet quantities against the stock movements for the same items, and who counted.",
        ("ledger", "stock_count_sheet", "stock_movements")),
    "capitalisation": Cluster(
        "Costs recorded as assets", "ledger finder",
        "Postings to asset or project accounts from expense-type suppliers or with expense memos, manual, near "
        "period end.",
        ("ledger", "journal_voucher", "supplier_invoice", "free records: chart of accounts")),
    "reserves": Cluster(
        "Reserves and allowances managed (cookie jar)", "ledger finder",
        "Reserve and accrual entries built up and released in a later period, manual, near period end.",
        ("ledger", "journal_voucher", "free records: trial balance")),
    "concealed_liabilities": Cluster(
        "Unrecorded liabilities and expenses", "cross-check",
        "Supplier invoices dated in the period but posted after period end; missing accruals.",
        ("ledger", "supplier_invoice", "ap_voucher", "journal_voucher")),
    "conflict_of_interest": Cluster(
        "Undisclosed interest in a supplier", "cross-check",
        "Ownership, household and address links are checked; above-market prices to such suppliers remain.",
        ("registry_extract", "personnel_file", "purchase_order", "free records: disclosures register")),
    "related_party_loans": Cluster(
        "Related-party loans and advances", "cross-check",
        "Loans or advances to entities whose registry owners or officers are staff; terms below market.",
        ("ledger", "loan_notice", "registry_extract", "free records: loan agreements")),
    "vendor_debit_memos": Cluster(
        "Fictitious supplier debit memos", "cross-check",
        "AP adjustment notes and claims against suppliers without a contract basis.",
        ("ledger", "ap_adjustment_note", "supplier_contract_file", "entry_correspondence")),
    "management_override": Cluster(
        "Manual journal entries near period end", "ledger finder",
        "Manual entries by senior staff near period end: round amounts, unusual account pairs, approval "
        "recorded by SYSTEM or by nobody.",
        ("ledger", "journal_voucher", "entry_change_history", "free records: authority matrix")),
    # in scope, not detectable with the data the tool can get
    "corporate_card": _undetectable("Corporate card misuse (cash advances, split card purchases, use after leaving)",
                                    "no card statements among the requestable document kinds"),
    "unauthorized_benefits": _undetectable("Unauthorised benefit claims",
                                           "no benefits records among the requestable document kinds"),
    "skimming_unrecorded": _undetectable("Cash skimmed before it is recorded",
                                         "the cash never reaches the books; no till or point-of-sale data"),
    "off_balance": _undetectable("Off-balance-sheet and undisclosed liabilities",
                                 "needs affiliates' books or warranty records, which cannot be requested"),
    "bid_rigging": _undetectable("Bid rigging", "no tender or bid documents among the requestable kinds"),
    "product_substitution": _undetectable("Product substitution by a supplier",
                                          "no quality inspection records among the requestable kinds"),
    # out of scope (title only; the reason is on each scheme)
    "oos_construction": Cluster("Construction-contract schemes"),
    "oos_retail": Cluster("Retail banking and sales-practice misconduct"),
    "oos_outside": Cluster("Not in the company's own books"),
    "oos_control": Cluster("Control weaknesses rather than schemes"),
    "oos_stripping": Cluster("Listed-company asset stripping"),
    "oos_tenders": Cluster("Government tender specifications"),
}

_CONSTRUCTION = "construction-contract specific"
_RETAIL = "retail banking or sales-practice misconduct, not a fraud in the company's own books"
_OUTSIDE = "not committed through the company's own books"
_CONTROL = "a control weakness (segregation of duties), not a scheme"

_SHELL_DETECTORS = ("fast_payment", "registry_owner_is_employee", "registry_owner_household_or_address",
                    "possible_relative_or_alias", "requester_accepted_no_stores", "payee_account_held_by_other")
_OWNER_DETECTORS = ("registry_owner_is_employee", "registry_owner_household_or_address", "possible_relative_or_alias")
_REDIRECT_DETECTORS = ("payee_account_vs_master", "bank_change_before_payment", "payment_account_vs_bank")

# Hand-reviewed, one entry per catalog scheme. A scheme missing here is unreviewed and counts as uncovered.
REVIEW: dict[str, ReviewEntry] = {
    "shell-company-and-fictitious-vendor-scheme": ReviewEntry(
        "shell_vendor", "employee_owned_supplier", "partial", _SHELL_DETECTORS,
        "a supplier with no registry entry or no real address is not checked"),
    "pass-through-scheme": ReviewEntry(
        "shell_vendor", "employee_owned_supplier", "partial", _OWNER_DETECTORS,
        "the mark-up over the real supplier's price is not checked"),
    "phantom-contractor-scheme": ReviewEntry(
        "shell_vendor", "unfindable_supplier", "partial",
        ("registry_owner_is_employee", "payee_account_held_by_other", "requester_accepted_no_stores"),
        "a contractor with no registry entry or no real address is not checked"),
    "duplicate-invoice-scheme": ReviewEntry(
        "duplicate_or_overpayment", "invoice_paid_twice", "full", ("duplicate_payment",)),
    "duplicate-or-split-billing": ReviewEntry(
        "duplicate_or_overpayment", "invoice_paid_twice", "full", ("duplicate_payment", "split_under_limit")),
    "non-accomplice-vendor-scheme": ReviewEntry(
        "duplicate_or_overpayment", "invoice_paid_twice", "partial", ("duplicate_payment",),
        "overpayments that are not duplicates are not checked"),
    "pay-and-return-scheme": ReviewEntry(
        "duplicate_or_overpayment", "", "partial", ("duplicate_payment",),
        "the diverted refund of an overpayment is not checked"),
    "inflated-invoice-scheme": ReviewEntry("inflated_invoice"),
    "overbilling-and-false-billing": ReviewEntry("inflated_invoice"),
    "fake-invoice-scheme": ReviewEntry("inflated_invoice"),
    "billing-schemes": ReviewEntry(
        "inflated_invoice", "", "partial", ("requester_accepted_no_stores",),
        "goods never received are flagged only when the requester also accepted them"),
    "invoice-fraud": ReviewEntry(
        "inflated_invoice", "", "partial", ("duplicate_payment",), "only the duplicate-invoice part is checked"),
    "vendor-kickbacks-and-procurement-collusion": ReviewEntry(
        "price_drift", "price_drift", "partial", ("fast_payment",),
        "the kickback is off the books; only unusually fast payment is checked, not rising prices"),
    "contract-price-inflation": ReviewEntry("price_drift", "price_drift"),
    "approving-inflated-invoices": ReviewEntry("price_drift", "price_drift"),
    "personal-purchase-scheme": ReviewEntry("personal_spend"),
    "mischaracterized-personal-expenses": ReviewEntry("personal_spend"),
    "card-expense-misclassification-and-falsification": ReviewEntry("personal_spend"),
    "personal-purchases-on-corporate-card": ReviewEntry("corporate_card"),
    "cash-advances-and-cash-equivalents": ReviewEntry("corporate_card"),
    "purchase-structuring-to-bypass-approval-limits": ReviewEntry("corporate_card"),
    "post-employment-card-misuse": ReviewEntry("corporate_card"),
    "overstated-expenses": ReviewEntry("expense_overclaim", "expense_overclaim", "full", ("claim_above_receipt",)),
    "receipt-alteration-and-manipulation": ReviewEntry(
        "expense_overclaim", "expense_overclaim", "partial", ("claim_above_receipt",),
        "a receipt altered to match the claim is not detected"),
    "duplicate-expense-reimbursements": ReviewEntry("duplicate_expense", "expense_overclaim"),
    "fictitious-expense-documentation": ReviewEntry("fictitious_expense"),
    "colluding-with-vendors": ReviewEntry("fictitious_expense"),
    "below-threshold-expense-manipulation": ReviewEntry("below_threshold_expense"),
    "split-purchasing-and-invoice-splitting": ReviewEntry(
        "split_purchases", "split_under_limit", "full", ("split_under_limit",)),
    "vendor-impersonation-and-bank-details-redirection": ReviewEntry(
        "vendor_bank_redirection", "", "full", _REDIRECT_DETECTORS),
    "vendor-phishing-scheme": ReviewEntry("vendor_bank_redirection", "", "full", _REDIRECT_DETECTORS),
    "fake-or-altered-invoice-fraud": ReviewEntry(
        "vendor_bank_redirection", "", "partial",
        ("payee_account_vs_master", "payment_account_vs_bank", "duplicate_payment"),
        "a fabricated invoice paid to the supplier's real account is not checked"),
    "fraudulent-vendor-onboarding": ReviewEntry(
        "vendor_bank_redirection", "", "partial", ("payee_account_vs_master", "payee_account_held_by_other"),
        "falsified onboarding papers are not checked"),
    "diverted-direct-deposits": ReviewEntry(
        "payroll_diversion", "", "full", ("bank_change_before_payment", "payee_account_held_by_other")),
    "ghost-employee-scheme": ReviewEntry(
        "ghost_employee", "ghost_payroll", "partial", ("payee_account_held_by_other", "leaver_paid_or_reactivated"),
        "a payee with no manager or no time records is not checked"),
    "falsified-hours-and-overtime": ReviewEntry("payroll_inflation"),
    "pay-rate-alteration": ReviewEntry("payroll_inflation"),
    "unauthorized-benefit-claims": ReviewEntry("unauthorized_benefits"),
    "premature-revenue-recognition": ReviewEntry("revenue_timing", "sales_wrong_period"),
    "revenue-cut-off-manipulation-via-subsequent-credit-notes": ReviewEntry("revenue_timing", "sales_wrong_period"),
    "sales-posted-with-anticipated-subsequent-returns": ReviewEntry("revenue_timing", "sales_wrong_period"),
    "sales-recorded-with-unfulfilled-conditions-or-unpassed-risk-": ReviewEntry("revenue_timing", "sales_wrong_period"),
    "bill-and-hold-revenue-recognition-scheme": ReviewEntry("revenue_timing", "sales_wrong_period"),
    "channel-stuffing": ReviewEntry("revenue_timing", "sales_wrong_period"),
    "shifting-revenue-timing": ReviewEntry("revenue_timing", "sales_wrong_period"),
    "sandbagging-results-across-periods": ReviewEntry("revenue_timing", "sales_wrong_period"),
    "inflating-sales-numbers": ReviewEntry("revenue_timing"),
    "fictitious-revenue-and-sales": ReviewEntry("fictitious_revenue"),
    "phantom-revenue-posting": ReviewEntry("fictitious_revenue"),
    "inflated-customer-invoices": ReviewEntry("fictitious_revenue"),
    "fictitious-sales-to-related-parties": ReviewEntry("fictitious_revenue"),
    "fictitious-receivables-with-fixed-asset-offsetting": ReviewEntry("fictitious_revenue"),
    "commission-scheme": ReviewEntry("fictitious_revenue"),
    "round-tripping": ReviewEntry("round_tripping", "customer_funded_by_company"),
    "understated-sales": ReviewEntry("receipts_diverted"),
    "lapping-of-accounts-receivable": ReviewEntry("receipts_diverted"),
    "credit-note-diversion-concealment": ReviewEntry("receipts_diverted"),
    "overstatement-of-accounts-receivable-to-conceal-cash-thefts": ReviewEntry("receipts_diverted"),
    "cash-larceny": ReviewEntry("cash_larceny"),
    "cash-misappropriation": ReviewEntry("cash_larceny"),
    "unrecorded-cash-skimming": ReviewEntry("skimming_unrecorded"),
    "check-tampering-and-forgery": ReviewEntry(
        "check_tampering", "", "partial", ("amount_vs_bank_or_ledger", "payment_account_vs_bank",
                                           "payee_account_vs_master"),
        "forged signatures and endorsements are not checked"),
    "inventory-misappropriation-via-false-write-offs": ReviewEntry("inventory_writeoff", "stock_assets_disappear"),
    "outright-theft": ReviewEntry("inventory_writeoff", "stock_assets_disappear"),
    "falsified-shipments": ReviewEntry("falsified_shipments"),
    "phantom-inventory": ReviewEntry("stock_count", "count_not_supported"),
    "fake-inventory-counts": ReviewEntry("stock_count", "count_not_supported"),
    "fictitious-sales-or-phantom-dispatch-entries": ReviewEntry("stock_count", "count_not_supported"),
    "underreporting-inventory": ReviewEntry("stock_count"),
    "improper-expense-capitalization": ReviewEntry("capitalisation", "costs_as_assets"),
    "cookie-jar-accounting": ReviewEntry("reserves"),
    "failure-to-account-for-uncollectible-customer-accounts": ReviewEntry("reserves"),
    "liability-and-expense-omission": ReviewEntry("concealed_liabilities"),
    "understating-expenses": ReviewEntry("concealed_liabilities"),
    "off-balance-sheet-liabilities": ReviewEntry("off_balance"),
    "failure-to-disclose-warranty-costs-and-liabilities": ReviewEntry("off_balance"),
    "conflict-of-interest": ReviewEntry(
        "conflict_of_interest", "employee_owned_supplier", "full", _OWNER_DETECTORS + ("fast_payment",)),
    "conflict-of-interest-and-related-party-transactions": ReviewEntry(
        "conflict_of_interest", "employee_owned_supplier", "full", _OWNER_DETECTORS + ("fast_payment",)),
    "undisclosed-related-party-purchases-and-inflated-vendor-paym": ReviewEntry(
        "conflict_of_interest", "employee_owned_supplier", "partial", _OWNER_DETECTORS,
        "above-market prices paid to the related supplier are not checked"),
    "undisclosed-or-uncommercial-related-party-loans-and-advances": ReviewEntry("related_party_loans"),
    "fraudulent-vendor-debit-memos": ReviewEntry("vendor_debit_memos"),
    "management-override-via-manual-journal-entries": ReviewEntry("management_override"),
    "bid-rigging": ReviewEntry("bid_rigging"),
    "product-substitution": ReviewEntry("product_substitution"),
    # out of scope
    "change-order-fraud": ReviewEntry("oos_construction", scope=_CONSTRUCTION),
    "progress-over-billing-scheme": ReviewEntry("oos_construction", scope=_CONSTRUCTION),
    "lien-and-fake-lien-claims": ReviewEntry("oos_construction", scope=_CONSTRUCTION),
    "certified-payroll-fraud": ReviewEntry("oos_construction", scope=_CONSTRUCTION),
    "retainage-manipulation": ReviewEntry("oos_construction", scope=_CONSTRUCTION),
    "unauthorized-and-faux-account-openings": ReviewEntry("oos_retail", scope=_RETAIL),
    "partners-in-profit-promotional-account-manipulation": ReviewEntry("oos_retail", scope=_RETAIL),
    "carrot-and-stick-benefit-swapping": ReviewEntry("oos_retail", scope=_RETAIL),
    "misleading-customer-routing-for-referral-bonuses": ReviewEntry("oos_retail", scope=_RETAIL),
    "colluding-to-overcharge-customers": ReviewEntry("oos_retail", scope=_RETAIL),
    "ghost-employer-scheme": ReviewEntry("oos_outside", scope=_OUTSIDE + " (payroll tax filings)"),
    "multiple-job-reporting": ReviewEntry("oos_outside", scope=_OUTSIDE + " (pay from other employers)"),
    "fictitious-product-returns-via-historical-order-data": ReviewEntry(
        "oos_outside", scope=_OUTSIDE + " (external attackers on an online shop)"),
    "manipulating-performance-metrics": ReviewEntry("oos_outside", scope=_OUTSIDE + " (operational metrics)"),
    "timesheet-approval-and-payroll-distribution-violation": ReviewEntry("oos_control", scope=_CONTROL),
    "procurement-initiation-recording-and-payment-manipulation": ReviewEntry("oos_control", scope=_CONTROL),
    "check-writing-and-bank-reconciliation-overlap": ReviewEntry("oos_control", scope=_CONTROL),
    "siphoning-of-capital-through-opaque-related-entities-and-she": ReviewEntry(
        "oos_stripping", scope="listed-company asset stripping through opaque group structures"),
    "rigged-specifications": ReviewEntry("oos_tenders", scope="government tender specifications"),
}

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "than", "then", "are", "was", "were", "has",
    "have", "had", "not", "but", "its", "their", "there", "which", "who", "whom", "such", "any", "all", "can",
    "may", "might", "more", "most", "other", "same", "over", "under", "after", "before", "within", "without",
    "between", "through", "where", "when", "while", "being", "been", "also", "only", "very", "one", "two",
    "each", "per", "via", "out", "off", "made", "make", "use", "used", "using", "show", "shows", "showing",
    "appear", "appears", "appearing",
}
_ALLOWED_CAPS = {"Social", "Security", "Days", "Sales", "Outstanding", "General", "Ledger", "Accounts",
                 "Payable", "Receivable", "Purchase", "Order", "Orders", "Vendor", "Master", "Journal", "Entry",
                 "Entries", "Excel", "Benford", "Law", "Form", "Forms", "Internal", "Revenue", "Service",
                 "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                 "November", "December", "Monday", "Friday", "Saturday", "Sunday"}


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def _content_words(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z]{3,}", text.casefold()) if w not in _STOPWORDS]


def _is_anecdote(signal: str) -> bool:
    """A dated or named case story rather than a generic signal."""
    if re.search(r"\b(19|20)\d{2}\b", signal) or re.search(r"\bCompany [A-Z]\b", signal):
        return True
    # capitalised words that do not start a sentence
    words = re.findall(r"(?<![.!?:;]\s)(?<!^)\b[A-Z][a-z]+\b", signal.strip())
    return sum(1 for w in words if w not in _ALLOWED_CAPS) >= 2


def _grounded(signal: str, cited: set[str]) -> bool:
    words = _content_words(signal)
    return bool(words) and sum(1 for w in words if w in cited) / len(words) >= 0.6


def apply_review(scheme: Scheme, source_texts: dict[str, str]) -> Scheme:
    """Drop anecdotes, mark how well signals are grounded, and attach the hand review of the scheme."""
    signals = [s for s in scheme.ledger_signals if not _is_anecdote(s)]
    cited = set(_content_words(" ".join(source_texts.get(url, "") for url in scheme.sources)))
    inferred = [s for s in signals if not _grounded(s, cited)]
    basis = "none" if not signals else ("inferred" if inferred else "from_sources")
    update: dict = {"ledger_signals": signals, "inferred_signals": inferred, "signals_basis": basis,
                    "documents_basis": "suggested_by_model"}
    entry = REVIEW.get(scheme.scheme_id)
    if entry is None:
        update |= {"reviewed": False, "cluster_id": scheme.scheme_id, "in_scope": True,
                   "scope_note": "not reviewed yet", "detectable_with": [], "covered_by": [], "coverage": "none",
                   "coverage_note": "", "organiser_listed": False, "organiser_pattern": ""}
    else:
        update |= {"reviewed": True, "cluster_id": entry.cluster, "in_scope": not entry.scope,
                   "scope_note": entry.scope, "detectable_with": list(CLUSTERS[entry.cluster].needs),
                   "covered_by": list(entry.detectors), "coverage": entry.coverage, "coverage_note": entry.note,
                   "organiser_listed": bool(entry.organiser), "organiser_pattern": entry.organiser}
    return scheme.model_copy(update=update)


# --- anomaly lookup -------------------------------------------------------------------------------

MATCH_PROMPT = """An auditor found something unusual in a company's records that no existing check explains.
Finding (generic description): {description}
Below is a catalog of known fraud schemes, one per line as `id | name | reviewed cluster | description | ledger
signals`; the reviewed cluster says what family of schemes it belongs to.
Return the ids of the schemes this finding is a typical sign of (empty if none fits well), preferring the most
specific schemes whose mechanism produces exactly this finding over broad categories, and a two- or
three-sentence summary of how the matching schemes would explain it and what innocent explanations exist.
This is background only; do not assess any person."""

SUMMARY_PROMPT = """An auditor found something unusual in a company's records that no known scheme in their
catalog explains. Finding (generic description): {description}
Using only the web sources below, summarise in three or four sentences which fraud schemes or legitimate
situations could produce this finding and what documents would tell them apart. Return the URLs of the sources
you used, copied exactly. This is background only; do not assess any person."""


def research_anomaly(description: str, settings: Settings, llm: LLM, *, catalog: list[Scheme],
                     forbidden_terms: "CaseTerms | Iterable[str]", root: Path = RESEARCH_DIR,
                     transport: httpx.BaseTransport | None = None) -> AnomalyResearch:
    """Match a generic description of a finding against the in-scope catalog; else one web search. Cached.

    `forbidden_terms` (required, non-empty): the case's staff, supplier and customer names and employee numbers.
    """
    global _anomaly_searches
    terms = _as_terms(forbidden_terms)
    check_query(description, terms)
    cache = root / "anomalies" / f"{_sha256(description)}.json"
    if cache.exists():
        return AnomalyResearch.model_validate_json(cache.read_text())

    candidates = [s for s in catalog if s.in_scope]
    by_id = {s.scheme_id: s for s in candidates}
    listing = "\n".join(
        f"{s.scheme_id} | {s.name} | {CLUSTERS[s.cluster_id].title if s.cluster_id in CLUSTERS else ''} | "
        f"{s.description} | {'; '.join(s.ledger_signals)}" for s in candidates)
    match = llm.extract([MATCH_PROMPT.format(description=description), listing], AnomalyMatch)
    ids = [i for i in dict.fromkeys(match.matching_scheme_ids) if i in by_id]
    if ids:
        result = AnomalyResearch(known=True, matching_scheme_ids=ids, summary=match.summary,
                                 sources=_union(by_id[i].sources for i in ids))
    else:
        query = f"{description} fraud scheme red flags"
        check_query(query, terms)
        tavily = TavilySearch(settings.tavily_key, root / "cache",
                              max_searches=max(0, ANOMALY_SEARCH_CAP - _anomaly_searches), transport=transport)
        try:
            results = tavily.search(query)
        finally:
            _anomaly_searches += tavily.searches
        allowed = {item["url"] for item in results}
        summary = llm.extract([SUMMARY_PROMPT.format(description=description), _format_results(results)],
                              AnomalySummary)
        result = AnomalyResearch(known=False, matching_scheme_ids=[], summary=summary.summary,
                                 sources=[u for u in dict.fromkeys(summary.source_urls) if u in allowed])
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"description": description, **result.model_dump()}, indent=2,
                                ensure_ascii=False) + "\n")
    return result


# --- build list -----------------------------------------------------------------------------------

# Reviewed priority (task 14 review, round 1): organiser-listed patterns the tool does not cover yet.
PRIORITY = [
    ("duplicate_expense", "Duplicate expense reimbursements (same receipt claimed twice)"),
    ("price_drift", "Price drift for one supplier under one approver"),
    ("revenue_timing", "Year-end sales reversed or credited just after"),
    ("inventory_writeoff", "Write-offs and scrapping with thin paperwork (stock and fixed-asset disposals)"),
    ("stock_count", "Count sheet not supported by movements"),
    ("capitalisation", "Costs recorded as assets"),
    ("round_tripping", "Customer funded by the company (round-tripping)"),
    ("ghost_employee", "Payroll to someone who isn't there, beyond the shared account (no manager, no time records)"),
]
RUNNER_UP = ("management_override", "Manual journal entries near period end")


def _domain(url: str) -> str:
    return urlparse(url).netloc.casefold().removeprefix("www.")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


@dataclass
class _Row:
    cluster_id: str
    title: str
    members: list[Scheme]

    @property
    def cluster(self) -> Cluster:
        return CLUSTERS.get(self.cluster_id, Cluster(self.title))

    @property
    def in_scope(self) -> list[Scheme]:
        return [s for s in self.members if s.in_scope]

    @property
    def coverage(self) -> str:
        members = self.in_scope or self.members
        if all(s.coverage == "full" for s in members):
            return "full"
        return "partial" if any(s.covered_by for s in members) else "none"

    @property
    def organiser(self) -> bool:
        return any(s.organiser_listed for s in self.members)

    @property
    def detectable(self) -> bool:
        return bool(self.cluster.needs) and UNDETECTABLE not in self.cluster.needs

    @property
    def domains(self) -> int:
        return len({_domain(u) for s in self.members for u in s.sources})


def _rows(catalog: list[Scheme]) -> list[_Row]:
    rows: dict[str, _Row] = {}
    for scheme in catalog:
        cluster_id = scheme.cluster_id or scheme.scheme_id
        title = CLUSTERS[cluster_id].title if cluster_id in CLUSTERS else scheme.name
        rows.setdefault(cluster_id, _Row(cluster_id, title, [])).members.append(scheme)
    return list(rows.values())


def write_scheme_gaps(catalog: list[Scheme], path: Path) -> None:
    """Write research/scheme_gaps.md: the reviewed priority list, then one build-list row per cluster."""
    rows = _rows(catalog)
    reviewed = [r for r in rows if all(s.reviewed for s in r.members)]
    unreviewed = [r for r in rows if r not in reviewed]
    in_scope = [r for r in reviewed if r.in_scope]
    out_of_scope = [r for r in reviewed if not r.in_scope]
    build = sorted((r for r in in_scope if r.detectable and r.coverage != "full"),
                   key=lambda r: (not r.organiser, r.coverage != "partial", -r.domains, r.title))
    covered = [r for r in in_scope if r.coverage == "full"]
    undetectable = [r for r in in_scope if not r.detectable and r.coverage != "full"]
    inferred = sum(1 for s in catalog if s.signals_basis == "inferred")
    row_of = {r.cluster_id: n for n, r in enumerate(build, 1)}

    def ref(cluster_id: str) -> str:
        return f"build list row {row_of[cluster_id]}" if cluster_id in row_of else "not in the build list"

    lines = [
        "# Detector build list",
        "",
        "Background only: this informs which finders and cross-checks to build; it never decides anything about a "
        "case. Generated by `auditclue.research` from research/catalog.json (no new web searches).",
        "",
        "**What is sourced and what is suggested.** Scheme names, descriptions and source URLs come from cached "
        "web search results. Ledger signals were extracted from those sources by the model and are often "
        f"paraphrased: {inferred} of {len(catalog)} schemes have at least one signal whose words are mostly not "
        "in the cited text (marked *inferred* below). Proving documents are suggested by the model from the "
        "tool's document kinds, not by the sources. Clusters, scope, coverage, the organiser flag and *what to "
        "build* are a hand review (`REVIEW` and `CLUSTERS` in auditclue/research.py).",
        "",
        f"{len(catalog)} schemes in {len(rows)} clusters. In scope: {len(in_scope)} clusters "
        f"({sum(len(r.members) for r in in_scope)} schemes): {len(build)} to build, {len(covered)} fully covered, "
        f"{len(undetectable)} not detectable with available data. Out of scope: {len(out_of_scope)} clusters "
        f"({sum(len(r.members) for r in out_of_scope)} schemes)"
        + (f". Not reviewed yet: {sum(len(r.members) for r in unreviewed)} schemes." if unreviewed else "."),
        "",
        "## Reviewed priority list",
        "",
        "Organiser-listed patterns (docs/cortea/field_guide.txt) that the tool does not cover yet, in build order:",
        "",
    ]
    lines += [f"{n}. {text}: {ref(cid)}" for n, (cid, text) in enumerate(PRIORITY, 1)]
    lines += [f"- Runner-up: {RUNNER_UP[1]}: {ref(RUNNER_UP[0])}", ""]

    lines += [
        "## Build list",
        "",
        "In scope, detectable with the ledger, free records or requestable documents, and not fully covered. "
        "Order: organiser-listed first, then partly covered, then distinct source domains.",
        "",
        "| # | Cluster | Build | Organiser | Covered now | Sources | What to build |",
        "|---|---------|-------|-----------|-------------|---------|---------------|",
    ]
    for n, row in enumerate(build, 1):
        lines.append(f"| {n} | {row.title} | {row.cluster.build} | {'yes' if row.organiser else ''} | "
                     f"{row.coverage} | {_plural(row.domains, 'domain')} | {row.cluster.what} |")
    lines += ["", "### Details", ""]
    for n, row in enumerate(build, 1):
        members = row.in_scope
        signals = list({x.casefold().rstrip("."): x for s in reversed(members) for x in reversed(s.ledger_signals)}
                       .values())[::-1]  # case-insensitive de-duplication, first wording kept
        inferred_signals = {x for s in members for x in s.inferred_signals}
        helpers = _union(s.covered_by for s in members)
        notes = _union([s.coverage_note] for s in members if s.coverage_note)
        lines += [
            f"#### {n}. {row.title}",
            "",
            f"- Schemes: {'; '.join(f'{s.name} (`{s.scheme_id}`)' for s in members)}",
            f"- Needs: {', '.join(row.cluster.needs)}",
            "- Ledger signals: " + ("; ".join(f"{x} *(inferred)*" if x in inferred_signals else x
                                              for x in signals[:10]) or "none given")
            + (f"; … {len(signals) - 10} more in catalog.json" if len(signals) > 10 else ""),
            f"- Documents (suggested by the model): {', '.join(_union(s.proving_documents for s in members)[:10])}",
            f"- Existing detectors that partly help: {', '.join(helpers) or 'none'}"
            + (f" ({'; '.join(notes)})" if notes else ""),
            f"- Source domains: {', '.join(sorted({_domain(u) for s in members for u in s.sources}))}",
            "",
        ]

    lines += ["## Fully covered", ""]
    lines += [f"- {r.title}: {', '.join(_union(s.covered_by for s in r.in_scope))}" for r in covered] or ["- none"]
    lines += ["", "## Not detectable with available data", ""]
    lines += [f"- {r.title}: {r.cluster.reason or UNDETECTABLE}" for r in undetectable] or ["- none"]
    lines += ["", "## Out of scope", ""]
    lines += [f"- {r.title}: {'; '.join(s.name for s in r.members)}" for r in out_of_scope] or ["- none"]
    if unreviewed:
        lines += ["", "## Not reviewed yet", ""]
        lines += [f"- {s.name} (`{s.scheme_id}`)" for r in unreviewed for s in r.members]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


# --- live -----------------------------------------------------------------------------------------


def live_llm(settings: Settings) -> LLM:
    """The project's GeminiClient on the flash model."""
    from auditclue.gemini import GeminiClient

    return GeminiClient(settings, model=LIVE_MODEL)


USAGE = 'usage: python -m auditclue.research catalog | anomaly <dataset> "<generic description>"'


def main(argv: list[str]) -> int:
    if argv[:1] == ["catalog"] and len(argv) == 1:
        settings = load_settings()
        catalog = build_catalog(settings, live_llm(settings))
        write_scheme_gaps(catalog, GAPS_PATH)
        print(f"{len(catalog)} schemes; build list written to {GAPS_PATH.relative_to(REPO_ROOT)}")
        return 0
    if argv[:1] == ["anomaly"] and len(argv) == 3:
        terms = load_case_terms(argv[1])  # refuses to run without the case's names
        check_query(argv[2], terms)
        settings = load_settings()
        result = research_anomaly(argv[2], settings, live_llm(settings), catalog=load_catalog(),
                                  forbidden_terms=terms)
        print(result.model_dump_json(indent=2))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
