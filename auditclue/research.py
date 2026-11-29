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
   the in-scope catalog first; only if nothing matches (or with `force_web`) is there one web search and a short
   summary with sources.
4. For the API (auditclue/api.py): `scheme_brief` (a hypothesis' scheme to its reviewed cluster: description,
   signals, documents, look-alikes, sources) and `summarise_lookup` for `POST /research/lookup`, which searches
   through `TavilySearch` like everything else here. Summaries use `ResearchLLM`, with its own instruction.

Low-quality domains (EXCLUDED_DOMAINS: social networks, homework sites, content farms) are excluded in every
search and dropped from every source list.

Query safety: a query must already be generic; `check_query` never scrubs it, it raises UnsafeQuery.
- Structure: after Unicode normalisation (NFKC, format characters such as zero-width spaces removed, accents
  folded; any remaining non-Latin letter is rejected) digits may appear only as a standalone integer of at most
  3 digits, a year 1900-2099, a percentage or an ordinal. Digits joined to letters, number groups joined by
  separators, longer numbers and hex-like runs are rejected, so no ID spelling needs to be listed.
- Names: any distinctive token of a staff, supplier or customer name, of the audited company's own name, or of a
  city or site (sites and cities also as whole phrases), in any case, spacing or punctuation; distinctive tokens
  of 6 or more letters also match inside fused or inflected words. Employee numbers are checked as well.
`research_anomaly` requires the case's terms (`CaseTerms`); the CLI loads them from the dataset's records and
refuses to run without them.

Every Tavily response is cached under research/cache/<sha256 of the normalised query>.json and a cached query
never hits the network again; uncached searches are capped per catalog run and per process for anomalies. Every
LLM reply used for the catalog is cached under research/extracted/, so the catalog rebuilds offline. The API key
is sent only in the Authorization header and is never written, printed or put in an exception message.

Live use:
    uv run python -m auditclue.research catalog <dataset>
    uv run python -m auditclue.research anomaly <dataset> "<generic description>" [--web]
"""

import csv
import functools
import hashlib
import json
import os
import re
import sys
import threading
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
_ANOMALY_LOCK = threading.Lock()
# Low-quality domains (social networks, homework and essay sites, content farms): sent to Tavily as
# `exclude_domains` and dropped from every result and every source list. A subdomain counts too.
EXCLUDED_DOMAINS = (
    "linkedin.com", "facebook.com", "instagram.com", "tiktok.com", "pinterest.com", "quizlet.com", "chegg.com",
    "studocu.com", "coursehero.com", "cliffsnotes.com", "scribd.com", "brainly.com", "wizedu.com", "fastercapital.com",
)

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
#
# Structural rule instead of a list of ID spellings: a generic description needs almost no numbers, so digits
# are allowed only as a standalone integer of at most 3 digits, a year 1900-2099, a percentage or an ordinal.
# Names are matched by distinctive tokens after Unicode normalisation.

_JOINERS = r"[\s.,/\-#:_]+"
_NUMBER_GROUP = re.compile(rf"\d+(?:{_JOINERS}\d+)*")
_LETTER_THEN_DIGIT = re.compile(r"[a-z][\-_#:./]?\d", re.IGNORECASE)
_DIGIT_THEN_LETTER = re.compile(r"\d[a-z]", re.IGNORECASE)
_ORDINAL = re.compile(r"(?<![\d.,/\-#:_])\d{1,3}(st|nd|rd|th)(?![a-z0-9])", re.IGNORECASE)
_HEX_RUN = re.compile(r"(?<![a-z0-9])[0-9a-f]{8,}(?![a-z0-9])", re.IGNORECASE)
MAX_PLAIN_DIGITS = 3
MAX_NUMBER_GROUPS = 2  # three or more numbers in one query raise, whatever separates them
SUBSTRING_MIN = 6  # distinctive tokens this long also match inside fused or inflected words
COMPACT_MIN = 5  # company tokens and surnames this long match in the compact (fused) form
MIN_TERMS = 3  # a usable term list has at least this many names, with one person and one company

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
    "works", "logistics", "hydraulics", "gaskets", "chemicals", "electric", "industrial", "estates",
    "properties", "capital", "finance", "bank", "foods", "transport", "construction", "design", "media",
    "fabrication", "leasing", "realty", "credit", "savings", "trust", "union", "mutual", "bancorp", "agency",
    "associates", "brothers", "sons", "studio", "clinic", "hotel", "airlines", "telecom", "utilities",
}
# Ordinary words in place and site names (cities and sites are matched as whole phrases; only their other words
# are distinctive on their own).
GENERIC_PLACE_WORDS = {
    "bay", "cross", "falls", "heights", "port", "north", "south", "east", "west", "upper", "lower", "new", "old",
    "saint", "st", "mount", "lake", "river", "hill", "hills", "park", "green", "city", "town", "village", "head",
    "office", "plant", "depot", "facility", "site", "final", "assembly", "spares", "integration", "hall", "yard",
    "store", "stores", "warehouse", "centre", "center", "main", "road", "street", "bridge", "field", "water",
    "wood", "dale", "vale", "beach", "harbor", "harbour", "island", "point", "valley", "springs", "rock",
    "ridge", "creek", "grove", "bay", "dock", "docks", "quay", "works", "campus", "unit", "state", "county",
    "province", "republic", "kingdom", "district", "lane", "avenue", "drive", "way", "court", "close", "place",
    "square", "terrace", "crescent", "boulevard", "row", "gardens", "mews", "walk",
}


_DICTIONARY: set[str] | None = None


def _ordinary_words() -> set[str]:
    """Lowercase English words from the system word list when there is one (else only the generic lists).

    Used to exempt ordinary words from the compact (fused) match and from document-derived organisation
    tokens; without a word list nothing is exempted, so the check only gets stricter.
    """
    global _DICTIONARY
    if _DICTIONARY is None:
        words: set[str] = set()
        for path in ("/usr/share/dict/words", "/usr/share/dict/american-english", "/usr/share/dict/british-english"):
            try:
                with open(path, encoding="utf-8", errors="ignore") as handle:
                    words |= {w.strip() for w in handle if w.strip().isalpha() and w.strip().islower()}
            except OSError:
                continue
        _DICTIONARY = words
    return _DICTIONARY | GENERIC_COMPANY_WORDS | GENERIC_PLACE_WORDS


def _normalise(query: str) -> str:
    """NFKC, drop format characters (zero-width space, soft hyphen), fold accents; reject other scripts."""
    text = unicodedata.normalize("NFKC", query)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    if any(ch.isalpha() and not ch.isascii() for ch in text):
        raise UnsafeQuery("query contains non-Latin letters; describe the finding in plain ASCII", "non_latin")
    return text


def _words(text: str) -> list[str]:
    """Case-, accent- and punctuation-insensitive words."""
    text = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    text = "".join(ch for ch in text if not unicodedata.combining(ch) and unicodedata.category(ch) != "Cf")
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).split()


def _digits_allowed(text: str) -> bool:
    """Digits only as a <=3-digit integer, a year 1900-2099, a percentage or an ordinal."""
    if _HEX_RUN.search(text) or len(re.findall(r"\d+", text)) > MAX_NUMBER_GROUPS:
        return False
    without_ordinals = _ORDINAL.sub(" ", text)
    if _LETTER_THEN_DIGIT.search(without_ordinals) or _DIGIT_THEN_LETTER.search(without_ordinals):
        return False
    for match in _NUMBER_GROUP.finditer(without_ordinals):
        groups = re.findall(r"\d+", match.group())
        digits = "".join(groups)
        if without_ordinals[match.end():match.end() + 1] == "%":
            if len(groups) <= 2 and len(groups[0]) <= MAX_PLAIN_DIGITS and len(digits) <= 5:
                continue
            return False
        if len(groups) != 1:
            return False
        if len(digits) <= MAX_PLAIN_DIGITS or (len(digits) == 4 and 1900 <= int(digits) <= 2099):
            continue
        return False
    return True


class CaseTerms(BaseModel):
    """Names, places and numbers from the case that must never appear in a web query."""

    persons: list[str] = Field(default_factory=list)
    companies: list[str] = Field(default_factory=list)  # includes the audited company itself
    places: list[str] = Field(default_factory=list)  # cities, sites, jurisdictions
    streets: list[str] = Field(default_factory=list)  # street names, matched as whole phrases only
    document_orgs: list[str] = Field(default_factory=list)  # organisations seen only in fetched documents
    employee_numbers: list[str] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.persons or self.companies or self.places or self.streets or self.document_orgs
                    or self.employee_numbers)

    def names(self) -> list[str]:
        return self.persons + self.companies + self.places + self.streets + self.document_orgs

    def merged(self, other: "CaseTerms") -> "CaseTerms":
        """Both term lists together (order kept, duplicates dropped)."""
        return CaseTerms(**{field: list(dict.fromkeys(getattr(self, field) + getattr(other, field)))
                            for field in ("persons", "companies", "places", "streets", "document_orgs",
                                          "employee_numbers")})

    @classmethod
    def from_names(cls, names: Iterable[str]) -> "CaseTerms":
        """Split plain names into companies (a legal form among the words) and persons."""
        persons, companies = [], []
        for name in names:
            (companies if LEGAL_FORMS & set(_words(name)) else persons).append(name)
        return cls(persons=persons, companies=companies)

    @classmethod
    def from_labels(cls, persons: Iterable[str], parties: Iterable[str]) -> "CaseTerms":
        """Display labels (the board's people, subjects and company): a party that reads like a person's
        name ("Mira K. Weswold") is a person, any other a company. Blank labels are dropped."""
        people = [p.strip() for p in persons if p and p.strip()]
        companies = []
        for party in (p.strip() for p in parties if p and p.strip()):
            (people if _PERSON_NAME.match(party) else companies).append(party)
        return cls(persons=list(dict.fromkeys(people)), companies=list(dict.fromkeys(companies)))

    @functools.cached_property
    def token_sets(self) -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
        words: set[str] = set()
        phrases: set[str] = set()
        compact: set[str] = set()
        generic = GENERIC_COMPANY_WORDS | GENERIC_PLACE_WORDS
        for name in self.persons:
            parts = [w for w in _words(name) if not w.isdigit()]
            words |= {w for w in parts if len(w) >= 2}  # skip initials
            # consecutive parts fused, for names like O'Dwyer written "ODwyer" (not a lone initial plus surname)
            words |= {a + b for a, b in zip(parts, parts[1:]) if len(a) == 1 and len(b) >= 3}
            if parts and len(parts[-1]) >= COMPACT_MIN:
                compact.add(parts[-1])  # surname
        for name, orgs_from_documents in [(n, False) for n in self.companies] + [(n, True) for n in self.document_orgs]:
            parts = _words(name)
            excluded = _ordinary_words() if orgs_from_documents else GENERIC_COMPANY_WORDS
            distinctive = {w for w in parts if len(w) >= 3 and w not in excluded and not w.isdigit()}
            words |= distinctive
            compact |= {w for w in distinctive if len(w) >= COMPACT_MIN}
            core = [w for w in parts if w not in LEGAL_FORMS]
            if not distinctive and len(core) >= 2 and not (orgs_from_documents and set(core) <= generic):
                # a listed supplier named only with ordinary words; task 31: also a party seen only in a document
                # ("Silver Oak Bank", or a person written without a middle initial, "Frank Miller"), unless every
                # word is generic ("Head Office")
                phrases.add(" ".join(core))
        for place in self.places:
            parts = [w for w in _words(place) if not w.isdigit()]
            distinctive = {w for w in parts if len(w) >= 4 and w not in generic}
            words |= distinctive
            if distinctive or len(parts) >= 3:  # an all-generic short site ("Head office") identifies nothing
                phrases.add(" ".join(parts))
        for street in self.streets:
            parts = [w for w in _words(street) if not w.isdigit()]
            if len(parts) >= 2:
                phrases.add(" ".join(parts))
        long_words = {w for w in words if len(w) >= SUBSTRING_MIN and w not in generic}
        compact = {w for w in compact if w not in _ordinary_words()} | long_words
        return frozenset(words), frozenset(phrases), frozenset(compact), frozenset(long_words)

    def tokens(self) -> tuple[set[str], set[str], set[str]]:
        """(distinctive words, multi-word phrases, tokens also matched in fused or inflected forms)."""
        words, phrases, compact, _ = self.token_sets
        return set(words), set(phrases), set(compact)


def check_query(query: str, terms: CaseTerms | None = None) -> None:
    """Raise UnsafeQuery if the query names a case party or place, or carries anything like an ID.

    The query is never echoed in the error and never scrubbed: the caller must describe the finding generically.
    The error's `rule` says which check fired: non_latin, number, case_identifier or case_name.
    """
    text = _normalise(query)
    if not _digits_allowed(text):
        raise UnsafeQuery("query contains a number that could identify something; only small counts, years, "
                          "percentages and ordinals are allowed", "number")
    if terms is None:
        return
    all_digits = re.sub(r"\D", "", text)
    if any(n and re.sub(r"\D", "", n) in all_digits for n in terms.employee_numbers if re.sub(r"\D", "", n)):
        raise UnsafeQuery("query contains a case identifier; describe the finding generically", "case_identifier")
    words, phrases, compact = terms.tokens()
    query_words = _words(text)
    joined = f" {' '.join(query_words)} "
    if (words & set(query_words) or any(f" {phrase} " in joined for phrase in phrases)
            or any(_fused_match(token, query_words) for token in compact)):
        raise UnsafeQuery("query contains a name from the case; describe the finding generically", "case_name")


def _fused_match(token: str, query_words: list[str]) -> bool:
    """`token` inside one word ("TaliaBrookfane", "Brookfanes"), or starting at a word start and running across
    the following words ("Brook fane", "B.r.o.o.k.f.a.n.e"); not from the middle of one word into the next."""
    fused = "".join(query_words)
    starts, ends, pos = [], [], 0
    for word in query_words:
        starts.append(pos)
        pos += len(word)
        ends.append(pos)
    begin = fused.find(token)
    while begin >= 0:
        end = begin + len(token)
        if begin in starts:
            return True
        if any(s <= begin and end <= e for s, e in zip(starts, ends)):
            return True
        begin = fused.find(token, begin + 1)
    return False


def _csv_rows(path: Path, key: str) -> tuple[list[str], list[dict[str, str]], list[str]]:
    """(header, rows, Source values) of a records CSV; the table header is the first row containing `key`."""
    try:
        rows = list(csv.reader(path.open(newline="", encoding="utf-8")))
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise RuntimeError(f"cannot read {path.name}: {type(error).__name__}") from None
    sources = [row[1].strip() for row in rows[:10] if len(row) >= 2 and row[0] == "Source" and row[1].strip()]
    start = next((i for i, row in enumerate(rows) if key in row), None)
    if start is None:
        return [], [], sources
    header = rows[start]
    data = [row for row in rows[start + 1:] if any(cell.strip() for cell in row)]
    if any(len(row) < len(header) for row in data):
        raise RuntimeError(f"cannot read {path.name}: a row has fewer fields than the header")
    return header, [dict(zip(header, row)) for row in data], sources


def _record_rows(path: Path, table: str) -> tuple[list[str], list[dict[str, str]], list[str]]:
    """Task 46: `_csv_rows` with the columns found by meaning, as ingest names them (`ingest.record_columns`:
    "Full name" is `name`, "Employee number" is `employee_no`, "City" is `city`); the table header is the first row
    that ingest takes for it (`ingest._parse_record_csv`: after the key,value preamble; task 52 - a preamble row such
    as "Company name,Acme" is never the header; a short row still refuses, fail closed)."""
    from auditclue.ingest import _parse_record_csv, _split_header, record_columns

    try:
        rows = list(csv.reader(path.open(newline="", encoding="utf-8-sig")))
        _, raw_header, data = _parse_record_csv(path)
        start = _split_header(rows, path)[1]
    except (OSError, UnicodeDecodeError, csv.Error, ValueError) as error:
        raise RuntimeError(f"cannot read {path.name}: {type(error).__name__}") from None
    if any(len(row) < len(raw_header) for row in rows[start + 1:] if any(cell.strip() for cell in row)):
        # fail closed (task 46): a short row may have lost the very cell (a site, a name) the firewall needs
        raise RuntimeError(f"cannot read {path.name}: a row has fewer fields than the header")
    sources = [row[1].strip() for row in rows[:10] if len(row) >= 2 and row[0] == "Source" and row[1].strip()]
    header = record_columns(table, raw_header)[0]
    if "name" not in header:
        return [], [], sources
    data = [row for row in data if any(cell.strip() for cell in row)]
    return header, [dict(zip(header, row)) for row in data], sources


def _record_sources(records: Path) -> list[str]:
    """Every `Source` value (the audited company, and others such as its bank) in the records CSVs."""
    found: list[str] = []
    for path in sorted(records.rglob("*.csv")):
        try:
            with path.open(newline="", encoding="utf-8") as handle:
                head = [row for _, row in zip(range(10), csv.reader(handle))]
        except (OSError, UnicodeDecodeError, csv.Error):
            continue
        found += [row[1].strip() for row in head if len(row) >= 2 and row[0] == "Source" and row[1].strip()]
    return list(dict.fromkeys(found))


def load_case_terms(dataset: str) -> CaseTerms:
    """Names, places and employee numbers from data/<dataset>/records/ (and the dataset's document facts) that
    must never reach a web query. See `load_case_terms_from`."""
    base = case_dir(dataset)
    return load_case_terms_from(base / "records", base / "state" / "facts", label=repr(dataset))


def load_case_terms_from(records: Path, facts_dir: Path | None, *, label: str) -> CaseTerms:
    """Names, places and employee numbers from a records directory and a document facts directory.

    Staff names and employee numbers, supplier and customer names (all required), the audited company's name
    (`Source` lines of the records files), every city and site value, and the parties named in the document
    facts (`facts_dir` None or missing: none read yet). Raises RuntimeError when a file, a needed column or a
    list is missing or empty; the message names `label` and file names, never a path.
    """
    from auditclue.ingest import NAMED_RECORD_FILES, _record_files

    dataset = label
    # task 46: the files ingest reads (a renamed staff, supplier or customer list is found by its file name)
    found = _record_files(records)[0] if records.is_dir() else {}
    files = {key: found[key] for key in ("staff", "suppliers", "customers") if key in found}
    missing = [Path(NAMED_RECORD_FILES[key]).name for key in ("staff", "suppliers", "customers") if key not in files]
    if missing:
        raise RuntimeError(f"cannot load case names for {dataset}: missing {', '.join(missing)}")
    tables = {key: _record_rows(path, key) for key, path in files.items()}
    for key, (header, rows, _) in tables.items():
        if "name" not in header or not [r for r in rows if r.get("name", "").strip()]:
            raise RuntimeError(f"cannot load case names for {dataset}: no names in {files[key].name}")
    staff_header, staff, _ = tables["staff"]
    if "employee_no" not in staff_header:
        raise RuntimeError(f"cannot load case names for {dataset}: no 'Employee no' column in staff directory")
    if not any(r.get("employee_no", "").strip() for r in staff):
        raise RuntimeError(f"cannot load case names for {dataset}: no employee numbers in staff directory")
    sources = list(dict.fromkeys([s for _, _, srcs in tables.values() for s in srcs] + _record_sources(records)))
    if not sources:
        raise RuntimeError(f"cannot load case names for {dataset}: no audited-company name (no Source line)")
    if not any(col in header for header, _, _ in tables.values() for col in ("city", "site")):
        raise RuntimeError(f"cannot load case names for {dataset}: no City or Site column")
    places = {r.get(col, "").strip() for _, rows, _ in tables.values() for r in rows for col in ("city", "site")}
    if not any(places):
        raise RuntimeError(f"cannot load case names for {dataset}: no City or Site value")
    companies = sources + [r["name"].strip() for key in ("suppliers", "customers") for r in tables[key][1]
                           if r.get("name", "").strip()]
    documents = _document_terms(facts_dir) if facts_dir is not None else \
        {"persons": [], "orgs": [], "places": [], "streets": []}
    return CaseTerms(
        persons=list(dict.fromkeys([r["name"].strip() for r in staff if r.get("name", "").strip()]
                                   + documents["persons"])),
        companies=list(dict.fromkeys(companies)),
        places=sorted({p for p in places if p} | set(documents["places"])),
        streets=sorted(set(documents["streets"])),
        document_orgs=sorted(set(documents["orgs"]) - set(companies)),
        employee_numbers=[r["employee_no"].strip() for r in staff if r.get("employee_no", "").strip()])


_PERSON_NAME = re.compile(r"^[A-Z][A-Za-z'\-]+ (?:[A-Z]\. )+[A-Z][A-Za-z'\-]+$")  # "Mira K. Weswold"
_BANK_LABELS = {"bank", "beneficiary bank", "payer bank", "bank name", "remitting bank"}
_PLACE_LABELS = {"jurisdiction", "city", "site", "town", "country"}


_FACTS_FILES: dict[Path, tuple[int, int, object]] = {}  # task 46: path -> (mtime_ns, size, parsed), per process


def _facts_file(path: Path) -> object:
    """One document facts file, parsed once per version (each research lookup re-reads the whole cache; a facts
    file is rewritten, never edited in place, so a new mtime or size is a new version)."""
    stat = path.stat()
    hit = _FACTS_FILES.get(path)
    if hit is not None and hit[:2] == (stat.st_mtime_ns, stat.st_size):
        return hit[2]
    document = json.loads(path.read_text(encoding="utf-8"))
    _FACTS_FILES[path] = (stat.st_mtime_ns, stat.st_size, document)
    return document


def _document_terms(facts_dir: Path) -> dict[str, list[str]]:
    """Persons, organisations, banks, jurisdictions, cities and streets named in the cached document facts.

    These are the parties an unusual finding is usually about (household contacts, registry owners and
    officers, account holders, banks). A facts directory that exists but cannot be read raises.
    """
    found: dict[str, list[str]] = {"persons": [], "orgs": [], "places": [], "streets": []}
    if not facts_dir.exists():
        return found
    try:
        paths = sorted(facts_dir.glob("*.json"))
        documents = [_facts_file(path) for path in paths]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"cannot read the document facts cache: {type(error).__name__}") from None

    def add_name(text: object, *, organisation_only: bool = False) -> None:
        if not isinstance(text, str):
            return
        name = re.sub(r"\s*\([^)]*\)", "", text).strip()
        if not name or name == "SYSTEM" or re.search(r"\d", name) or not re.search(r"[A-Za-z]{3}", name):
            return
        if _PERSON_NAME.match(name) and not organisation_only:
            found["persons"].append(name)
        elif name[:1].isupper() and len(name.split()) <= 8:
            found["orgs"].append(name)

    for document in documents:
        if not isinstance(document, dict):
            raise RuntimeError("cannot read the document facts cache: unexpected format")
        for fact in document.get("facts") or []:
            if not isinstance(fact, dict):
                continue
            label = (fact.get("label") or "").strip().casefold()
            kind = fact.get("kind") or ""
            add_name(fact.get("subject_name"))
            if kind in {"owner_of", "director", "party", "account_holder", "beneficiary", "payee_name",
                        "bank_counterparty", "issuer"}:
                add_name(fact.get("counterparty"), organisation_only=True)
            elif kind in {"sent_message", "received_message", "employee", "approved_by", "prepared_by",
                          "changed_by", "household_contact"}:
                add_name(fact.get("counterparty"))
            value = fact.get("value")
            if not isinstance(value, str):
                continue
            if label in _BANK_LABELS:
                add_name(value, organisation_only=True)
            elif label in _PLACE_LABELS:
                if re.search(r"[A-Za-z]{3}", value) and not re.search(r"\d", value):
                    found["places"].append(value.strip())
            elif "address" in label:
                parts = [p.strip() for p in value.split(";") if p.strip() and not p.strip().startswith("REG-")]
                if parts:
                    street = re.sub(r"^[\d\s\-/]+", "", parts[0]).strip()
                    if street:
                        found["streets"].append(street)
                found["places"] += [p for p in parts[1:] if not re.search(r"\d", p)]
    return found


def _as_terms(forbidden_terms: "CaseTerms | Iterable[str]") -> CaseTerms:
    """Usable case terms or ValueError: no bare string, no blank names, at least one name token."""
    if forbidden_terms is None or isinstance(forbidden_terms, (str, bytes)):
        raise ValueError("forbidden_terms must be CaseTerms or a list of names, not a single string or None")
    if isinstance(forbidden_terms, CaseTerms):
        terms = forbidden_terms
    else:
        names = list(forbidden_terms)
        if any(not isinstance(n, str) or not n.strip() for n in names):
            raise ValueError("forbidden_terms contains a blank name")
        terms = CaseTerms.from_names(names)
    if any(not n.strip() for n in terms.names()):
        raise ValueError("forbidden_terms contains a blank name")
    words, phrases, _ = terms.tokens()
    usable = [n for n in terms.names() if any(len(w) >= 3 for w in _words(n))]
    if (not (words or phrases) or len(usable) < MIN_TERMS or not terms.persons
            or not (terms.companies or terms.document_orgs)):
        raise ValueError("forbidden_terms is too weak: pass the case's staff, supplier and customer names "
                         f"(at least {MIN_TERMS} names, with a person and a company)")
    return terms


class UnsafeQuery(ValueError):
    """A web query that names someone or something from the case data. `rule`: which check fired."""

    def __init__(self, message: str, rule: str = "case_name") -> None:
        super().__init__(message)
        self.rule = rule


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
    web_searched: bool = False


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


class LookupSummary(BaseModel):
    summary: str


# --- Tavily ---------------------------------------------------------------------------------------


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def query_key(query: str) -> str:
    """Cache key of a query: case and whitespace do not matter."""
    return _sha256(" ".join(query.casefold().split()))


def _web_url(url: str) -> bool:
    """An http(s) URL with a host: a `javascript:` or `data:` link from a search result never reaches a page."""
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _domain_excluded(url: str, excluded: Iterable[str]) -> bool:
    if not _web_url(url):
        return True  # task 31: not a web page, so never a source
    domain = _domain(url)
    return any(domain == d or domain.endswith("." + d) for d in excluded)


def good_sources(urls: Iterable[str]) -> list[str]:
    """http(s) URLs without the EXCLUDED_DOMAINS, order kept."""
    return [u for u in urls if not _domain_excluded(u, EXCLUDED_DOMAINS)]


class TavilySearch:
    """Cached Tavily search. Cached queries are free; uncached ones count against `max_searches` (thread-safe).
    Results from `exclude_domains` (default EXCLUDED_DOMAINS) are asked away and dropped."""

    def __init__(self, key: str, cache_dir: Path, *, terms: "CaseTerms | Iterable[str]", max_searches: int,
                 transport: httpx.BaseTransport | None = None, exclude_domains: Iterable[str] = EXCLUDED_DOMAINS):
        self._terms = _as_terms(terms)  # required: every query is checked here, the one place that sends
        self._key = key
        self.cache_dir = cache_dir
        self.max_searches = max_searches
        self.searches = 0
        self._transport = transport
        self.exclude_domains = [d.casefold().removeprefix("www.") for d in exclude_domains]
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"TavilySearch(searches={self.searches}, max_searches={self.max_searches})"

    def _path(self, query: str) -> Path:
        return self.cache_dir / f"{query_key(query)}.json"

    def is_cached(self, query: str) -> bool:
        return self._path(query).exists()

    def _keep(self, results: list[dict]) -> list[dict]:
        return [r for r in results if not _domain_excluded(str(r.get("url") or ""), self.exclude_domains)]

    def search(self, query: str) -> list[dict]:
        check_query(query, self._terms)
        path = self._path(query)
        if path.exists():
            return self._keep(json.loads(path.read_text())["results"])
        if not self._key:
            raise RuntimeError("no Tavily API key configured (TAVILY_API_KEY)")
        with self._lock:  # check and count together, so concurrent searches never pass the cap
            if self.searches >= self.max_searches:
                raise SearchCapReached(f"Tavily search cap of {self.max_searches} reached")
            self.searches += 1
        body = {"query": query, "search_depth": "advanced", "max_results": 5, "include_answer": False,
                "exclude_domains": list(self.exclude_domains)}
        with httpx.Client(transport=self._transport, timeout=60) as client:
            response = client.post(TAVILY_URL, json=body, headers={"Authorization": f"Bearer {self._key}"})
        if response.status_code != 200:
            raise RuntimeError(f"Tavily search failed with HTTP {response.status_code}")
        results = [
            {k: item.get(k) for k in ("title", "url", "content", "score")}
            for item in response.json().get("results", [])
        ]
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # task 31: never a torn file
        tmp.write_text(json.dumps({"query": query, "results": results}, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        return self._keep(results)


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


def build_catalog(settings: Settings, llm: LLM, *, forbidden_terms: "CaseTerms | Iterable[str]",
                  max_searches: int = MAX_SEARCHES, queries: list[str] | None = None, root: Path = RESEARCH_DIR,
                  transport: httpx.BaseTransport | None = None) -> list[Scheme]:
    """Search, structure, de-duplicate, review and save the scheme catalog to <root>/catalog.json.

    `forbidden_terms` (required): the case's names; every query, fixed or custom, is checked before anything
    is searched (and again inside `TavilySearch.search`).
    """
    terms = _as_terms(forbidden_terms)
    queries = list(CATALOG_QUERIES if queries is None else queries)
    for query in queries:
        check_query(query, terms)
    tavily = TavilySearch(settings.tavily_key, root / "cache", terms=terms, max_searches=max_searches,
                          transport=transport)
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
        "Already checked line by line by claim_above_receipt.",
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
        "Already found by expense_claims (claims piling up under a threshold, round allowances told apart).",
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
        "Payroll payees with no manager, no timesheet rows or no HR actions; shared accounts, leaver pay and "
        "payroll outliers (not in the staff directory, pay above peers) are already checked.",
        ("ledger", "personnel_file", "timesheet", "payslip", "payroll_register", "free records: staff directory")),
    "payroll_inflation": Cluster(
        "Hours or pay rate inflated", "cross-check",
        "Payslip hours and rate against the timesheet and the personnel file; rate changes made by payroll "
        "staff in the change history; pay above peers is already flagged by payroll_outliers.",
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
        "Ownership, household and address links are checked; above-market prices are part of price drift.",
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
                    "possible_relative_or_alias", "requester_accepted_no_stores", "payee_account_held_by_other",
                    "manual_approval_band", "unregistered_payee", "self_accepted_tied_supplier",
                    "payee_account_tied_to_employee")
_PRICE_DETECTORS = ("price_drift", "invoice_price_above_standard")
_PRICE_NOTE = ("invoice unit prices against the item master and the supplier's earlier price, per requester; the ledger "
               "finder needs item and quantity in the memos")
_OWNER_DETECTORS = ("registry_owner_is_employee", "registry_owner_household_or_address", "possible_relative_or_alias",
                    "undisclosed_related_party")  # task 48
_REDIRECT_DETECTORS = ("payee_account_vs_master", "bank_change_before_payment", "payment_account_vs_bank")

# Statement schemes (books made to look better, task 16).
_TIMING_DETECTORS = ("period_shift", "revenue_before_delivery", "credit_after_period_no_return")
_TIMING_NOTE = "sales taken back just after a period end and end-of-period bunching per sales owner, against chance"
_WRITEOFF_DETECTORS = ("writeoffs", "writeoff_without_count", "scrapped_stock_issued_out")  # task 48
_WRITEOFF_NOTE = "write-offs followed by a sale or receipt, and concentration by item, site, customer or person"
_CAPITAL_DETECTORS = ("costs_as_assets", "costs_booked_as_asset", "capitalised_by_journal")  # task 48
_TIMING_ENTRY = ReviewEntry("revenue_timing", "sales_wrong_period", "partial", _TIMING_DETECTORS, _TIMING_NOTE)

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
        ("registry_owner_is_employee", "payee_account_held_by_other", "requester_accepted_no_stores",
         "manual_approval_band", "unregistered_payee"),
        "a contractor with no registry entry or no real address is not checked"),
    "duplicate-invoice-scheme": ReviewEntry(
        "duplicate_or_overpayment", "invoice_paid_twice", "full", ("duplicate_payment", "invoice_billed_twice")),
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
        "inflated_invoice", "", "partial", ("requester_accepted_no_stores", "self_accepted_tied_supplier"),
        "goods never received are flagged only when the requester also accepted them"),
    "invoice-fraud": ReviewEntry(
        "inflated_invoice", "", "partial", ("duplicate_payment",), "only the duplicate-invoice part is checked"),
    "vendor-kickbacks-and-procurement-collusion": ReviewEntry(
        "price_drift", "price_drift", "partial", ("fast_payment", *_PRICE_DETECTORS),
        "the kickback itself is off the books; " + _PRICE_NOTE),
    "contract-price-inflation": ReviewEntry("price_drift", "price_drift", "partial", _PRICE_DETECTORS, _PRICE_NOTE),
    "approving-inflated-invoices": ReviewEntry("price_drift", "price_drift", "partial", _PRICE_DETECTORS,
                                               _PRICE_NOTE),
    "personal-purchase-scheme": ReviewEntry("personal_spend"),
    "mischaracterized-personal-expenses": ReviewEntry("personal_spend"),
    "card-expense-misclassification-and-falsification": ReviewEntry("personal_spend"),
    "personal-purchases-on-corporate-card": ReviewEntry("corporate_card"),
    "cash-advances-and-cash-equivalents": ReviewEntry("corporate_card"),
    "purchase-structuring-to-bypass-approval-limits": ReviewEntry("corporate_card"),
    "post-employment-card-misuse": ReviewEntry("corporate_card"),
    "overstated-expenses": ReviewEntry("expense_overclaim", "expense_overclaim", "full", ("claim_above_receipt",)),
    "receipt-alteration-and-manipulation": ReviewEntry(
        "expense_overclaim", "expense_overclaim", "full", ("claim_above_receipt",),
        "remaining gap: a receipt altered to match the claim cannot be seen in the documents; nothing to build"),
    "duplicate-expense-reimbursements": ReviewEntry(
        "duplicate_expense", "expense_overclaim", "partial", ("receipt_claimed_twice",),
        "only a receipt held twice (same document, or same number, merchant, date and total) is checked"),
    "fictitious-expense-documentation": ReviewEntry("fictitious_expense"),
    "colluding-with-vendors": ReviewEntry("fictitious_expense"),
    "below-threshold-expense-manipulation": ReviewEntry(
        "below_threshold_expense", "", "full", ("expense_claims",),
        "round allowances under the line are told apart from receipted claims (a confirmed look-alike)"),
    "split-purchasing-and-invoice-splitting": ReviewEntry(
        "split_purchases", "split_under_limit", "full", ("split_under_limit", "split_orders_under_limit")),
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
        "ghost_employee", "ghost_payroll", "partial",
        ("payee_account_held_by_other", "leaver_paid_or_reactivated", "payroll_outliers"),
        "a payee with no manager or no time records is not checked"),
    "falsified-hours-and-overtime": ReviewEntry("payroll_inflation"),
    "pay-rate-alteration": ReviewEntry(
        "payroll_inflation", "", "partial", ("payroll_outliers",),
        "pay above peers with the same title is flagged; rate changes against the personnel file are not checked"),
    "unauthorized-benefit-claims": ReviewEntry("unauthorized_benefits"),
    "premature-revenue-recognition": _TIMING_ENTRY,
    "revenue-cut-off-manipulation-via-subsequent-credit-notes": _TIMING_ENTRY,
    "sales-posted-with-anticipated-subsequent-returns": _TIMING_ENTRY,
    "sales-recorded-with-unfulfilled-conditions-or-unpassed-risk-": _TIMING_ENTRY,
    "bill-and-hold-revenue-recognition-scheme": _TIMING_ENTRY,
    "channel-stuffing": _TIMING_ENTRY,
    "shifting-revenue-timing": _TIMING_ENTRY,
    "sandbagging-results-across-periods": _TIMING_ENTRY,
    "inflating-sales-numbers": ReviewEntry("revenue_timing"),
    "fictitious-revenue-and-sales": ReviewEntry("fictitious_revenue"),
    "phantom-revenue-posting": ReviewEntry("fictitious_revenue"),
    "inflated-customer-invoices": ReviewEntry("fictitious_revenue"),
    "fictitious-sales-to-related-parties": ReviewEntry("fictitious_revenue"),
    "fictitious-receivables-with-fixed-asset-offsetting": ReviewEntry("fictitious_revenue"),
    "commission-scheme": ReviewEntry("payroll_inflation"),
    "round-tripping": ReviewEntry(
        "round_tripping", "customer_funded_by_company", "partial", ("self_funded_customer",),
        "linked by identity, name or shared identifying columns; bank documents settle it"),
    "understated-sales": ReviewEntry("receipts_diverted"),
    "lapping-of-accounts-receivable": ReviewEntry("receipts_diverted"),
    "credit-note-diversion-concealment": ReviewEntry("receipts_diverted"),
    "overstatement-of-accounts-receivable-to-conceal-cash-thefts": ReviewEntry("receipts_diverted"),
    "cash-larceny": ReviewEntry("cash_larceny"),
    "cash-misappropriation": ReviewEntry("cash_larceny"),
    "unrecorded-cash-skimming": ReviewEntry("skimming_unrecorded"),
    "check-tampering-and-forgery": ReviewEntry(
        "check_tampering", "", "partial", ("amount_vs_bank_or_ledger", "payment_account_vs_bank",
                                           "payee_account_vs_master", "self_approval"),
        "forged signatures and endorsements are not checked"),
    "inventory-misappropriation-via-false-write-offs": ReviewEntry(
        "inventory_writeoff", "stock_assets_disappear", "partial", _WRITEOFF_DETECTORS, _WRITEOFF_NOTE),
    "outright-theft": ReviewEntry(
        "inventory_writeoff", "stock_assets_disappear", "partial", _WRITEOFF_DETECTORS, _WRITEOFF_NOTE),
    "falsified-shipments": ReviewEntry("falsified_shipments"),
    "phantom-inventory": ReviewEntry(
        "stock_count", "count_not_supported", "partial", ("count_not_supported",),
        "count gains above book that the held movements do not support; shortfalls are the write-off checks"),
    "fake-inventory-counts": ReviewEntry(
        "stock_count", "count_not_supported", "partial", ("count_not_supported",),
        "count gains above book that the held movements do not support; shortfalls are the write-off checks"),
    "fictitious-sales-or-phantom-dispatch-entries": ReviewEntry("stock_count", "count_not_supported"),
    "underreporting-inventory": ReviewEntry("stock_count"),
    "improper-expense-capitalization": ReviewEntry(
        "capitalisation", "costs_as_assets", "partial", _CAPITAL_DETECTORS,
        "asset postings out of the supplier's own history and expense-to-asset reclassifications at period end"),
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
        "price_drift", "employee_owned_supplier", "partial", _OWNER_DETECTORS,
        "the ownership link is checked; above-market prices paid to the related supplier are the price-drift gap"),
    "undisclosed-or-uncommercial-related-party-loans-and-advances": ReviewEntry("related_party_loans"),
    "fraudulent-vendor-debit-memos": ReviewEntry("vendor_debit_memos"),
    "management-override-via-manual-journal-entries": ReviewEntry(
        "management_override", "", "partial", ("manual_topside", "self_approval", "approval_over_limit",
                                                 "topside_without_support", "reserve_released_without_exposure"),
        "period-end manual journals raising profit outside the preparer's own pattern"),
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


def _web_search(description: str, settings: Settings, terms: CaseTerms, root: Path,
                transport: httpx.BaseTransport | None) -> list[dict]:
    """One anomaly web search under the per-process cap; a slot is reserved under a lock before searching."""
    global _anomaly_searches
    query = f"{description} fraud scheme red flags"
    check_query(query, terms)
    with _ANOMALY_LOCK:
        allowed = 1 if _anomaly_searches < ANOMALY_SEARCH_CAP else 0
        _anomaly_searches += allowed
    tavily = TavilySearch(settings.tavily_key, root / "cache", terms=terms, max_searches=allowed,
                          transport=transport)
    try:
        return tavily.search(query)
    finally:
        if allowed and not tavily.searches:  # answered from the cache, or failed before sending
            with _ANOMALY_LOCK:
                _anomaly_searches -= 1


def research_anomaly(description: str, settings: Settings, llm: LLM, *, catalog: list[Scheme],
                     forbidden_terms: "CaseTerms | Iterable[str]", root: Path = RESEARCH_DIR,
                     transport: httpx.BaseTransport | None = None, force_web: bool = False) -> AnomalyResearch:
    """Match a generic description of a finding against the in-scope catalog; else one web search. Cached.

    `forbidden_terms` (required, non-empty): the case's staff, supplier and customer names and employee numbers.
    `force_web`: search the web as well when the catalog matches (the summary then comes from the web sources,
    the catalog's matching schemes are kept).
    """
    terms = _as_terms(forbidden_terms)
    check_query(description, terms)
    cache = root / "anomalies" / f"{_sha256(description + (chr(0) + 'web' if force_web else ''))}.json"
    if cache.exists():
        return AnomalyResearch.model_validate_json(cache.read_text())

    candidates = [s for s in catalog if s.in_scope]
    by_id = {s.scheme_id: s for s in candidates}
    listing = "\n".join(
        f"{s.scheme_id} | {s.name} | {CLUSTERS[s.cluster_id].title if s.cluster_id in CLUSTERS else ''} | "
        f"{s.description} | {'; '.join(s.ledger_signals)}" for s in candidates)
    match = llm.extract([MATCH_PROMPT.format(description=description), listing], AnomalyMatch)
    ids = [i for i in dict.fromkeys(match.matching_scheme_ids) if i in by_id]
    catalog_sources = good_sources(_union(by_id[i].sources for i in ids))
    if ids and not force_web:
        result = AnomalyResearch(known=True, matching_scheme_ids=ids, summary=match.summary, sources=catalog_sources)
    else:
        results = _web_search(description, settings, terms, root, transport)
        allowed = {item["url"] for item in results}
        summary = llm.extract([SUMMARY_PROMPT.format(description=description), _format_results(results)],
                              AnomalySummary)
        web = [u for u in dict.fromkeys(summary.source_urls) if u in allowed]
        text = summary.summary if not ids else f"{summary.summary} Catalog: {match.summary}".strip()
        result = AnomalyResearch(known=bool(ids), matching_scheme_ids=ids, summary=text,
                                 sources=_union([web, catalog_sources]), web_searched=True)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"description": description, **result.model_dump()}, indent=2,
                                ensure_ascii=False) + "\n")
    return result


# --- live lookup for the API ----------------------------------------------------------------------

LOOKUP_SUMMARY_PROMPT = """An auditor describes, in generic words, something unusual in a company's records:
{description}
Using only the web sources that follow, write exactly three short, neutral sentences: which fraud schemes could
produce this, which legitimate situations look the same, and which documents would tell them apart. Background
only: do not assess any person or company."""

RESEARCH_SYSTEM_PROMPT = """You summarise public web sources about fraud schemes in company accounting for an
auditor. This is general background, never a judgement about a case.
Rules:
- Use only what the given sources and catalog lines say; do not invent facts, cases or statistics.
- Write generically and neutrally. Never name, assess or accuse any person or company, and never suggest that
  anyone did anything.
- Keep to the length asked for. When asked for URLs, copy them exactly as given."""


def summarise_lookup(description: str, results: list[dict], llm: LLM) -> str:
    """Three neutral sentences on what could produce a (safe, generic) finding, from the search results only."""
    out = llm.extract([LOOKUP_SUMMARY_PROMPT.format(description=description), _format_results(results)],
                      LookupSummary)
    return " ".join(out.summary.split())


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

# What the practice dataset confirmed (generic wording: no names), and the build order it suggests.
PRACTICE_FINDINGS = (
    "**What practice has confirmed.** Six confirmed culprits each arranged something in the records that routes "
    "money to themselves or their household: an own expense claim above its receipt; supplier bank details changed "
    "to a household account, with re-numbered invoice copies; ghost employee records paid into the creator's or "
    "his household's account; wires to an unregistered payee whose account is the employee's own former payroll "
    "account, prepared and approved by the employee; a supplier whose account sits at the employee's home address, "
    "with goods the employee requested and accepted; wires to a payee keyed at the employee's home address, with "
    "the approval recorded in a manager's name. The last three were found by the payee itself: not set up from the "
    "supplier list, its account or address tied to the employee, and the employee's own act on the approval or the "
    "receipt. Six confirmed decoys looked suspicious but were innocent: a passive household "
    "account holder; a requester who also accepted the goods and onboarded the supplier, with an outside owner; "
    "duplicate-check overrides on duplicates paid to the supplier itself; self-approval under a valid delegation; "
    "allowances just under a threshold with no contradicting document; a sales rep passing a bonus target "
    "narrowly with no document contradicting the sales. Given that pattern, the reviewer suggests building next "
    "(the payroll-outlier finder, payroll_outliers, is now built): same expense claimed twice; hours or rate inflated; "
    "refund of an overpayment diverted; customer receipts diverted; goods shipped to an employee."
)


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
    def counted(self) -> list[Scheme]:
        """Members whose sources count for the row: in scope and not fully covered (all members as a fallback)."""
        open_members = [s for s in self.in_scope if s.coverage != "full"]
        return open_members or self.in_scope or self.members

    @property
    def domain_names(self) -> list[str]:
        return sorted({_domain(u) for s in self.counted for u in good_sources(s.sources)})

    @property
    def domains(self) -> int:
        return len(self.domain_names)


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
    priority = [cid for cid, _ in PRIORITY] + [RUNNER_UP[0]]
    build = sorted((r for r in in_scope if r.detectable and r.coverage != "full"),
                   key=lambda r: (priority.index(r.cluster_id) if r.cluster_id in priority else len(priority),
                                  not r.organiser, r.coverage != "partial", -r.domains, r.title))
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
        PRACTICE_FINDINGS,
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
        "Order: the reviewed priority list first, then organiser-listed, then partly covered, then distinct source "
        "domains (of members not fully covered).",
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
            f"- Source domains: {', '.join(row.domain_names)}",
            "",
        ]

    lines += ["## Fully covered", ""]
    for r in covered:
        notes = _union([s.coverage_note] for s in r.in_scope if s.coverage_note)
        lines.append(f"- {r.title}: {', '.join(_union(s.covered_by for s in r.in_scope))}"
                     + (f" ({'; '.join(notes)})" if notes else ""))
    if not covered:
        lines.append("- none")
    lines += ["", "## Not detectable with available data", ""]
    lines += [f"- {r.title}: {r.cluster.reason or UNDETECTABLE}" for r in undetectable] or ["- none"]
    lines += ["", "## Out of scope", ""]
    lines += [f"- {r.title}: {'; '.join(s.name for s in r.members)}" for r in out_of_scope] or ["- none"]
    if unreviewed:
        lines += ["", "## Not reviewed yet", ""]
        lines += [f"- {s.name} (`{s.scheme_id}`)" for r in unreviewed for s in r.members]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


# --- schemes reference (research/SCHEMES.md) ------------------------------------------------------

SCHEMES_PATH = REPO_ROOT / "research" / "SCHEMES.md"

# What the organisers' answers on the practice case showed, per cluster (anything else: "not looked for").
PRACTICE_STATUS = {
    "expense_overclaim": "confirmed culprit",
    "vendor_bank_redirection": "confirmed culprit",
    "ghost_employee": "confirmed culprit; pay after leaving was looked for and explained by approved HR actions",
    "duplicate_or_overpayment": "confirmed look-alike: duplicates paid to the supplier itself, check overridden",
    "payroll_diversion": "confirmed look-alike: approved severance into a household account",
    "shell_vendor": "confirmed culprit: payees tied to the employee (former payroll account, home address); "
                    "confirmed look-alike: requester accepted and onboarded, outside owner",
    "check_tampering": "confirmed culprit: approval recorded in a manager's name; confirmed look-alike: own wires "
                       "approved under a valid delegation",
    "management_override": "confirmed look-alike: own wires approved under a valid delegation",
    "below_threshold_expense": "confirmed look-alike: round allowances under the line, no contradicting document",
    "fictitious_revenue": "confirmed look-alike: bonus target passed narrowly, no contradicting document",
    "revenue_timing": "confirmed look-alike: bonus target passed narrowly; wrong-period sales not found",
    "conflict_of_interest": "looked for, cleared by timely disclosures",
    "split_purchases": "looked for, not found",
    "price_drift": "looked for, not found",
    "capitalisation": "looked for, not found",
    "round_tripping": "looked for, not found",
    "stock_count": "looked for, not found",
    "inventory_writeoff": "looked for, not found",
}

SCHEMES_INTRO = [
    "# Fraud schemes: what the tool looks for",
    "",
    "Every kind of fraud scheme we know of, how it shows in a company's books, and whether the tool detects it. "
    "Ledger signals, innocent look-alikes and sources come from web research (39 Tavily searches, cached under "
    "research/cache), extracted by the model. Hand-written by the team: \"What it is\", \"Documents that settle "
    "it\" (picked from the documents the tool can request) and the grouping into schemes; \"Our detector\" is "
    "the hand review, checked against the finders and cross-checks in the code. Practice results come from the "
    "organisers' answers on the practice case. Generated by `auditclue.research`; the build order is in "
    "research/scheme_gaps.md.",
    "",
]

SCHEMES_PRACTICE = [
    "## What practice has confirmed",
    "",
    "Six confirmed culprits. Each one arranged something in the records that routes money to themselves or their "
    "household, while a document contradicts the booking:",
    "",
    "- an expense claim above its receipt, kept after being told about the difference;",
    "- supplier bank details changed to a household partner's account, with re-numbered copies of invoices paid "
    "there;",
    "- two ghost employee records created and paid into the creator's own former account and his partner's account;",
    "- wires to an unregistered payee whose account is the employee's own former payroll account, prepared and "
    "approved by the employee;",
    "- a supplier whose account sits at the employee's home address, with goods the employee requested and "
    "accepted;",
    "- wires to a payee keyed at the employee's home address, with the approval recorded in a manager's name.",
    "",
    "Six confirmed innocent look-alikes:",
    "",
    "- the passive holder of a household account that received a colleague's approved severance;",
    "- a buyer who requested, accepted and onboarded on a services order, with an outside owner;",
    "- a clerk overriding the duplicate check on duplicates that were paid to the supplier itself;",
    "- a manager approving his own wires under a valid delegation;",
    "- many round allowances just under an approval threshold, with no contradicting document;",
    "- a sales rep passing a bonus target narrowly, with no document contradicting the sales.",
    "",
    "The rule the tool applies before accusing anyone: a document contradicts the booking, the person benefits "
    "through something they arranged, and the person knew (was told and kept it, instructed it, or repeated it).",
    "",
]

# One plain sentence per detectable cluster, for research/SCHEMES.md (hand-written; no numbers, no names).
CLUSTER_SUMMARY = {
    "shell_vendor": "A supplier that does not really exist, or is secretly controlled by an employee, bills for goods "
                    "or services never delivered.",
    "duplicate_or_overpayment": "The same invoice is paid twice, or a supplier is overpaid, and the refund goes to "
                                "someone other than the company.",
    "inflated_invoice": "A supplier bills more than was ordered or delivered: padded quantities, hours or prices, or "
                        "charges for things never received.",
    "price_drift": "Prices from one supplier creep up over time, approved by the same person, often because that "
                   "person gets a kickback.",
    "personal_spend": "An employee gets the company to pay for personal purchases, through supplier invoices, expense "
                      "claims or a company card.",
    "expense_overclaim": "An expense claim states more than the receipt shows, or the receipt itself was altered to "
                         "show more.",
    "duplicate_expense": "The same expense is claimed more than once, in different claims or periods, so it is "
                         "reimbursed twice.",
    "fictitious_expense": "An employee claims expenses that never happened, backed by made-up receipts.",
    "below_threshold_expense": "Claims are kept just under the amount that would trigger a receipt check or a higher "
                               "approval.",
    "split_purchases": "One purchase is split into several smaller orders so each stays under an approval limit.",
    "vendor_bank_redirection": "A supplier's bank details are changed, by an insider or an impostor, so payments go "
                               "to someone else's account.",
    "payroll_diversion": "An employee's pay is redirected to another account by changing their bank details.",
    "ghost_employee": "Pay goes to someone who does not work there: a made-up person or a leaver still on the payroll.",
    "payroll_inflation": "An employee is paid for hours not worked, or at a higher rate than agreed.",
    "revenue_timing": "Sales are booked in the wrong period, usually just before year-end, and reversed or credited "
                      "just after.",
    "fictitious_revenue": "Sales are recorded that never happened, or customer invoices are inflated above what was "
                          "ordered.",
    "round_tripping": "Company money goes out through a third party and comes back as a customer payment, so fake "
                      "sales look paid.",
    "receipts_diverted": "Customer payments are stolen and the gap is hidden by shifting later payments, issuing "
                         "credit notes or under-recording sales.",
    "cash_larceny": "Cash or cheques are taken after they were recorded in the books, leaving a shortfall at the bank.",
    "check_tampering": "A payment instruction or cheque is altered or forged so money goes to a different payee or "
                       "in a different amount.",
    "inventory_writeoff": "Stock or equipment is taken and hidden by writing it off as scrapped, damaged or lost, "
                          "with thin paperwork.",
    "falsified_shipments": "Company goods are shipped to an address controlled by an employee instead of a real "
                           "customer.",
    "stock_count": "Stock counts are falsified, so the books show stock that the movement records do not support.",
    "capitalisation": "Everyday running costs are booked as equipment or projects, so profit looks higher than it is.",
    "reserves": "Provisions and accruals are built up in good years and released in weak years to smooth profit.",
    "concealed_liabilities": "Bills and obligations are left out of the books, or booked late, so costs and debts "
                             "look smaller.",
    "conflict_of_interest": "An employee steers business to a supplier they or their family own, without declaring "
                            "the interest.",
    "related_party_loans": "Company money is lent or advanced to entities linked to staff or management, without a "
                           "business reason or on soft terms.",
    "vendor_debit_memos": "Debit notes are raised against suppliers for rebates or allowances that were never agreed, "
                          "to boost income.",
    "management_override": "Senior staff post manual journal entries near period end that bypass normal controls to "
                           "change the results.",
}

MAX_CELL_WORDS = 25


def _safe(text: str) -> bool:
    try:
        check_query(text)
    except UnsafeQuery:
        return False
    return True


def _short(text: str, limit: int = MAX_CELL_WORDS) -> str:
    """First sentence, at most `limit` words, without table-breaking characters."""
    text = " ".join(text.replace("|", "/").split())
    sentence = re.split(r"(?<![ie]\.[eg]\.)(?<=[.!?])\s(?=[A-Z])", text, maxsplit=1)[0]
    words = sentence.split()
    return " ".join(words[:limit]).rstrip(",;:") + ("…" if len(words) > limit else "")


def _pick_signals(members: list[Scheme], budget: int = MAX_CELL_WORDS) -> str:
    """Two or three whole signals of 3 to 14 words, sourced ones first, from the best-sourced members first."""
    ordered = sorted(members, key=lambda s: -len({_domain(u) for u in good_sources(s.sources)}))
    sourced = [(x, s) for s in ordered for x in s.ledger_signals if x not in s.inferred_signals]
    inferred = [(x, s) for s in ordered for x in s.ledger_signals if x in s.inferred_signals]
    picked: list[str] = []
    seen: set[str] = set()

    def take(candidates, whole_only: bool) -> None:
        for signal, _ in candidates:
            text = " ".join(signal.replace("|", "/").split()).rstrip(".")
            if re.search(r"\b(i\.e|e\.g)\.?$", text) or (whole_only and not 3 <= len(text.split()) <= 14):
                continue
            text = text if whole_only else _short(text, 12)
            key = text.casefold()
            if key in seen or not _safe(text) or len(" ".join(picked + [text]).split()) > budget:
                continue
            picked.append(text[:1].upper() + text[1:])
            seen.add(key)
            if len(picked) == 3:
                return

    for candidates in (sourced, inferred):
        if len(picked) < 2:
            take(candidates, whole_only=True)
    if len(picked) < 2:
        take(sourced + inferred, whole_only=False)
    return "; ".join(picked) or "none given"


def _first_safe(texts: Iterable[str], limit: int, fallback: str) -> str:
    for text in texts:
        short = _short(text, limit)
        if short and _safe(short):
            return short
    return fallback


# Where a row's detectors cover only part of what the row is about.
DETECTOR_NOTES = {"price_drift": "ownership links only, not prices"}


def _registered_detectors() -> set[str] | None:
    """Names of the finders and cross-checks in the code, or None when they cannot be imported."""
    try:
        from auditclue.crosschecks import REGISTRY
        from auditclue.leads import FINDERS
    except Exception:  # noqa: BLE001 - the doc is still written, from the review map alone
        return None
    return set(FINDERS) | set(REGISTRY)


def _detector_cell(row: "_Row", registered: set[str] | None = None) -> str:
    detectors = _union(s.covered_by for s in row.in_scope)
    if registered is not None:
        detectors = [d for d in detectors if d in registered]
    if not detectors:
        return "none yet"
    note = f" ({DETECTOR_NOTES[row.cluster_id]})" if row.cluster_id in DETECTOR_NOTES else ""
    names = ", ".join(detectors)
    return names + note if row.coverage == "full" else f"partial: {names}{note}"


def write_schemes_doc(catalog: list[Scheme], path: Path) -> None:
    """Write research/SCHEMES.md: one plain-English table of every in-scope, detectable cluster."""
    rows = [r for r in _rows(catalog) if all(s.reviewed for s in r.members)]
    priority = [cid for cid, _ in PRIORITY] + [RUNNER_UP[0]]
    table = sorted((r for r in rows if r.in_scope and r.detectable),
                   key=lambda r: (not r.organiser,
                                  priority.index(r.cluster_id) if r.cluster_id in priority else len(priority),
                                  -r.domains, r.title))
    kinds = set(DOCUMENT_KINDS)
    registered = _registered_detectors()
    lines = SCHEMES_INTRO + SCHEMES_PRACTICE + [
        "## All schemes",
        "",
        "Organiser-listed patterns first. \"Our detector\" names the lead finders and document cross-checks that "
        "exist today.",
        "",
        "| Scheme | What it is | How it shows in the ledger | Documents that settle it | Typical innocent look-alike "
        "| Our detector | Practice |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in table:
        members = sorted(row.counted, key=lambda s: -len({_domain(u) for u in good_sources(s.sources)}))
        what = CLUSTER_SUMMARY.get(row.cluster_id) or _first_safe((s.description for s in members), MAX_CELL_WORDS,
                                                                  row.title)
        documents = ", ".join([k for k in row.cluster.needs if k in kinds][:5]) or "none"
        lookalikes = [x for s in members for x in s.innocent_lookalikes]
        lookalike = _first_safe([x for x in lookalikes if 3 <= len(x.split()) <= 20] + lookalikes, 20, "none given")
        lines.append(f"| {row.title} | {what} | {_pick_signals(members)} | {documents} | {lookalike} | "
                     f"{_detector_cell(row, registered)} | {PRACTICE_STATUS.get(row.cluster_id, 'not looked for')} |")
    lines += ["", "## Out of scope or not detectable with the data we have", ""]
    for row in (r for r in rows if r.in_scope and not r.detectable):
        lines.append(f"- {row.title}: not detectable, {row.cluster.reason or UNDETECTABLE}.")
    for row in (r for r in rows if not r.in_scope):
        reasons = _union([re.sub(r"\s*\(.*?\)", "", s.scope_note)] for s in row.members if s.scope_note)
        lines.append(f"- {row.title}: out of scope, {'; '.join(reasons)}.")
    lines += ["", "## Sources", ""]
    for row in table:
        urls = good_sources(_union(s.sources for s in sorted(row.counted, key=lambda s: -len(s.sources))))[:3]
        lines.append(f"- {row.title}: {' '.join(urls)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


# --- scheme briefs for the API -------------------------------------------------------------------

BRIEF_SOURCES = 5
BRIEF_SIGNALS = 6
BRIEF_LOOKALIKES = 4
BRIEF_BASIS = ("Ledger signals, innocent look-alikes and sources come from cached web research (Tavily), extracted "
               "by a model and reviewed by the team; the description and the documents are hand-written. Background "
               "only: it never changes a case.")


@functools.lru_cache(maxsize=4)
def _catalog_cached(path: Path) -> tuple[Scheme, ...]:
    return tuple(load_catalog(path))


@functools.lru_cache(maxsize=4)
def _source_titles(cache_dir: Path) -> dict[str, str]:
    titles: dict[str, str] = {}
    for path in sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []:
        for item in json.loads(path.read_text()).get("results", []):
            if item.get("url") and item.get("title"):
                titles.setdefault(item["url"], " ".join(str(item["title"]).split()))
    return titles


def _scheme_patterns(scheme: str) -> set[str]:
    """The detector names behind a hypothesis scheme (`cases.SCHEME_OF_PATTERN` read backwards)."""
    try:
        from auditclue.cases import SCHEME_OF_PATTERN
    except Exception:  # noqa: BLE001 - the brief then rests on the name alone
        SCHEME_OF_PATTERN = {}
    names = {scheme, scheme.removeprefix("crosscheck:")}
    names |= {p.removeprefix("crosscheck:") for p, s in SCHEME_OF_PATTERN.items() if s == scheme}
    return names


def _brief_clusters(scheme: str, catalog: Iterable[Scheme]) -> list[str]:
    """Clusters for a scheme: itself when it names a cluster or a catalog scheme, else the clusters whose
    reviewed schemes list one of its detectors, most such schemes first."""
    if scheme in CLUSTERS:
        return [scheme]
    by_id = {s.scheme_id: s for s in catalog}
    if scheme in by_id:
        return [by_id[scheme].cluster_id]
    patterns = _scheme_patterns(scheme)
    counts: dict[str, int] = {}
    for entry in REVIEW.values():
        if not entry.scope and patterns & set(entry.detectors):
            counts[entry.cluster] = counts.get(entry.cluster, 0) + 1
    order = list(CLUSTERS)
    return sorted(counts, key=lambda c: (-counts[c], order.index(c)))


def scheme_brief(scheme: str, *, root: Path = RESEARCH_DIR) -> dict | None:
    """The researched brief for a hypothesis' scheme (or pattern, cluster id or catalog scheme id), or None.

    Plain description, ledger signals, the documents that settle it, innocent look-alikes and up to
    BRIEF_SOURCES sources (title and URL, no EXCLUDED_DOMAINS), from research/catalog.json via REVIEW/CLUSTERS.
    Out-of-scope clusters have no brief. Every text passes the structural query check (no ID-like numbers).
    """
    if not scheme:
        return None
    catalog = _catalog_cached(root / "catalog.json")
    clusters = [c for c in _brief_clusters(scheme, catalog) if c in CLUSTERS]
    rows = {r.cluster_id: r for r in _rows(list(catalog))}
    clusters = [c for c in clusters if c in rows and rows[c].in_scope]
    if not clusters:
        return None
    row = rows[clusters[0]]
    members = sorted(row.in_scope, key=lambda s: -len({_domain(u) for u in good_sources(s.sources)}))
    signals: list[dict] = []
    seen: set[str] = set()
    for sourced in (True, False):
        for member in members:
            for text in member.ledger_signals:
                clean = " ".join(text.split()).rstrip(".")
                if (text in member.inferred_signals) == sourced or clean.casefold() in seen:
                    continue
                if not 3 <= len(clean.split()) <= 20 or not _safe(clean) or len(signals) >= BRIEF_SIGNALS:
                    continue
                seen.add(clean.casefold())
                signals.append({"text": clean[:1].upper() + clean[1:], "sourced": sourced})
    lookalikes: list[str] = []
    for text in (x for s in members for x in s.innocent_lookalikes):
        clean = " ".join(text.split()).rstrip(".")
        if 3 <= len(clean.split()) <= 25 and _safe(clean) and clean.casefold() not in {x.casefold() for x in lookalikes}:
            lookalikes.append(clean[:1].upper() + clean[1:])
        if len(lookalikes) >= BRIEF_LOOKALIKES:
            break
    titles = _source_titles(root / "cache")
    urls = good_sources(_union(s.sources for s in sorted(members, key=lambda s: -len(s.sources))))[:BRIEF_SOURCES]
    kinds = set(DOCUMENT_KINDS)
    return {
        "scheme": scheme,
        "cluster_id": row.cluster_id,
        "title": row.title,
        "description": CLUSTER_SUMMARY.get(row.cluster_id)
        or _first_safe((s.description for s in members), MAX_CELL_WORDS, row.title),
        "ledger_signals": signals,
        "documents": [k for k in row.cluster.needs if k in kinds],
        "free_records": [k.removeprefix("free records: ") for k in row.cluster.needs if k.startswith("free records: ")],
        "innocent_lookalikes": lookalikes,
        "sources": [{"title": titles.get(u) or _domain(u), "url": u} for u in urls],
        "detectors": _union(s.covered_by for s in row.in_scope),
        "coverage": row.coverage,
        "detectable": row.detectable,
        "practice": PRACTICE_STATUS.get(row.cluster_id, "not looked for"),
        "related": [{"cluster_id": c, "title": rows[c].title} for c in clusters[1:]],
        "basis": BRIEF_BASIS,
    }


# --- live -----------------------------------------------------------------------------------------


def _genai_client(api_key: str):
    from google import genai

    return genai.Client(api_key=api_key, http_options={"api_version": "v1beta", "timeout": 60_000})


class ResearchLLM:
    """Gemini for research summaries with its own system instruction (RESEARCH_SYSTEM_PROMPT).

    Not `auditclue.gemini.GeminiClient`: that client always sends the document-reading instruction ("quote
    verbatim"), which is wrong for summarising web sources, and offers no way to replace it. Same keys, same
    v1beta API; a key answering 429 hands over to the next one. `client_factory(api_key)` is for tests.
    """

    def __init__(self, settings: Settings, *, model: str = "", client_factory=None):
        if not settings.gemini_keys:
            raise ValueError("no Gemini API key configured (GEMINI_API_KEY)")
        self.model = model or LIVE_MODEL
        self._keys = list(settings.gemini_keys)
        self._factory = client_factory or _genai_client
        self._clients: dict[int, object] = {}
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"ResearchLLM(model={self.model!r}, keys={len(self._keys)})"

    def extract(self, parts: list, schema: type[BaseModel]) -> BaseModel:
        from google.genai import types

        config = types.GenerateContentConfig(system_instruction=RESEARCH_SYSTEM_PROMPT,
                                             response_mime_type="application/json", response_schema=schema,
                                             temperature=0.0)
        for index in range(len(self._keys)):
            with self._lock:
                if index not in self._clients:
                    self._clients[index] = self._factory(self._keys[index])
                client = self._clients[index]
            try:
                response = client.models.generate_content(model=self.model, contents=list(parts), config=config)
            except Exception as error:  # noqa: BLE001 - the SDK raises several error types
                if getattr(error, "code", None) == 429 or "RESOURCE_EXHAUSTED" in str(error):
                    continue
                raise
            parsed = getattr(response, "parsed", None)
            return parsed if isinstance(parsed, schema) else schema.model_validate_json(response.text or "{}")
        raise RuntimeError(f"all {len(self._keys)} Gemini key(s) hit their quota (HTTP 429)")


def live_llm(settings: Settings) -> LLM:
    """Gemini on the flash model with the research instruction (see ResearchLLM)."""
    return ResearchLLM(settings, model=LIVE_MODEL)


USAGE = ('usage: python -m auditclue.research catalog <dataset> | anomaly <dataset> "<generic description>" '
         '[--web]')


def main(argv: list[str]) -> int:
    if argv[:1] == ["catalog"] and len(argv) == 2:
        terms = load_case_terms(argv[1])  # refuses to run without the case's names
        settings = load_settings()
        catalog = build_catalog(settings, live_llm(settings), forbidden_terms=terms)
        write_scheme_gaps(catalog, GAPS_PATH)
        write_schemes_doc(catalog, SCHEMES_PATH)
        print(f"{len(catalog)} schemes; build list written to {GAPS_PATH.relative_to(REPO_ROOT)}")
        return 0
    force_web = argv[3:] == ["--web"]
    if argv[:1] == ["anomaly"] and (len(argv) == 3 or (len(argv) == 4 and force_web)):
        terms = load_case_terms(argv[1])  # refuses to run without the case's names
        check_query(argv[2], terms)
        settings = load_settings()
        result = research_anomaly(argv[2], settings, live_llm(settings), catalog=load_catalog(),
                                  forbidden_terms=terms, force_web=force_web)
        print(result.model_dump_json(indent=2))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
