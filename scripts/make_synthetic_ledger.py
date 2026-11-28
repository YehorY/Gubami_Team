"""Build a realistic synthetic company of about one million ledger lines from the practice company.

    uv run python scripts/make_synthetic_ledger.py OUT_ROOT [--dataset final] [--copies 9]
        [--variant practice|renamed-eu|signed] [--documents N] [--seed 7]

Writes OUT_ROOT/<dataset>/{raw/ledger.csv.gz, records/...} (and with --documents, documents/ and
state/ so the reader, cross-checks and case builder have work). Point the pipeline at it with
AUDIT_CLUE_DATA_DIR=OUT_ROOT. Nothing is written under the repository's data/.

The practice ledger is kept verbatim (so the practice documents still belong to their entries) and
`--copies` clones of every entry are added. Each clone gets its own entry number, line ids,
document and invoice numbers (digit runs shifted by a per-copy constant, so payment-to-invoice
links still hold inside a copy), its own supplier, customer and staff member (the staff, supplier
and customer lists grow by the same factor), an amount scaled by a per-entry factor (lines
rebalanced so the entry still balances) and a posting date moved by a per-entry offset.

Variants (same content, different export):
- practice: the practice column names, US dates (MM/DD/YYYY), plain amounts;
- renamed-eu: other column names, EU dates (DD.MM.YYYY), amounts as 1.234,56;
- signed: other column names, ISO dates, one signed Amount column (debit +, credit -).
"""

import argparse
import csv
import gzip
import hashlib
import io
import json
import random
import re
import shutil
import sys
import zipfile
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PRACTICE = REPO / "data" / "practice"

RENAMED = {
    "Entry number": "Journal No", "Line": "Line No", "Line ID": "Line Id", "Parent line ID": "Parent Line Id",
    "Posting date": "Entry Date", "Source": "Journal Source", "Document number": "Reference",
    "Memo": "Description", "Account": "GL Account", "Debit": "Debit Amount", "Credit": "Credit Amount",
    "Preparer": "Created By", "Approver": "Approved By", "Status": "Posting Status", "Company": "Entity",
    "Company code": "Entity Code", "Preparer ID": "Created By ID", "Approver ID": "Approved By ID",
}
CENT = Decimal("0.01")
ENTRY_RE = re.compile(r"\bGJ-(\d{4})-(\d{7})\b")
DIGITS_RE = re.compile(r"(?<![0-9])([0-9]{4,})(?![0-9])")
SYLLABLES = ["bar", "cal", "dun", "fen", "gar", "hol", "kel", "lor", "mar", "nor", "orl", "pel", "quor", "ran",
             "sel", "tor", "ul", "var", "wex", "yar", "zim", "brack", "crest", "dal", "ever", "ford", "glen",
             "hart", "ing", "jun", "kin", "lam", "mor", "nest", "ost", "pen", "rid", "stan", "thorn", "wick"]


def _read_records_csv(path: Path) -> tuple[list[list[str]], list[str], list[list[str]]]:
    rows = list(csv.reader(path.read_text(encoding="utf-8-sig").splitlines()))
    blank = rows.index([])
    return rows[:blank], rows[blank + 1], [r for r in rows[blank + 2:] if r]


def _write_records_csv(path: Path, preamble, header, data) -> None:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerows(preamble)
    writer.writerow([])
    writer.writerow(header)
    writer.writerows(data)
    path.write_text(out.getvalue(), encoding="utf-8")


def _coined(rng: random.Random, taken: set[str]) -> str:
    while True:
        word = "".join(rng.choice(SYLLABLES) for _ in range(rng.choice((2, 2, 3)))).capitalize()
        if word.lower() not in taken:
            taken.add(word.lower())
            return word


class Clones:
    """Per-copy maps from practice identities to their clones."""

    def __init__(self, records: Path, copies: int, rng: random.Random):
        self.copies = copies
        self.staff_pre, self.staff_head, self.staff = _read_records_csv(records / "company" / "staff-directory.csv")
        self.sup_pre, self.sup_head, self.suppliers = _read_records_csv(records / "company" / "supplier-list.csv")
        self.cus_pre, self.cus_head, self.customers = _read_records_csv(records / "company" / "customer-list.csv")
        taken = {w.lower() for row in self.suppliers + self.customers for w in row[1].split()}
        self.party_name: list[dict[str, str]] = [{} for _ in range(copies + 1)]
        self.new_suppliers, self.new_customers = [], []
        for rows, out in ((self.suppliers, self.new_suppliers), (self.customers, self.new_customers)):
            for k in range(1, copies + 1):
                for row in rows:
                    words = row[1].split()
                    name = " ".join([_coined(rng, taken), *words[1:]])
                    prefix, number = row[0].rsplit("-", 1)
                    new_id = f"{prefix}-{k}{number}"
                    self.party_name[k][row[1]] = name
                    out.append([new_id, name, *row[2:]])
        first = sorted({r[2].split()[0] for r in self.staff})
        last = sorted({r[2].split()[-1] for r in self.staff})
        names = {r[2] for r in self.staff}
        self.person: list[dict[str, str]] = [{} for _ in range(copies + 1)]
        self.employee: list[dict[str, str]] = [{} for _ in range(copies + 1)]
        self.person_name: list[dict[str, str]] = [{} for _ in range(copies + 1)]
        numbers = {r[1] for r in self.staff}
        self.new_staff = []
        for k in range(1, copies + 1):
            for row in self.staff:
                pid = f"p-{k}{row[0].split('-', 1)[1]}"
                self.person[k][row[0]] = pid
                while True:
                    name = f"{rng.choice(first)} {chr(65 + rng.randrange(26))}. {rng.choice(last)}"
                    if name not in names:
                        names.add(name)
                        break
                self.person_name[k][row[2]] = name
                while True:
                    number = f"{rng.randrange(100000, 1000000)}"
                    if number not in numbers:
                        numbers.add(number)
                        break
                if row[1]:
                    self.employee[k][row[1]] = number
            for row in self.staff:
                manager = self.person[k].get(row[6], row[6]) if len(row) > 6 else ""
                self.new_staff.append([self.person[k][row[0]], self.employee[k].get(row[1], row[1]),
                                       self.person_name[k][row[2]], *row[3:6], manager])
        all_names = sorted({*self.party_name[1]}, key=len, reverse=True)
        self.party_re = re.compile("|".join(re.escape(n) for n in all_names)) if all_names else None
        staff_names = sorted({r[2] for r in self.staff}, key=len, reverse=True)
        self.staff_re = re.compile("|".join(re.escape(n) for n in staff_names))

    def write_records(self, records: Path) -> None:
        company = records / "company"
        _write_records_csv(company / "staff-directory.csv", self.staff_pre, self.staff_head, self.staff + self.new_staff)
        _write_records_csv(company / "supplier-list.csv", self.sup_pre, self.sup_head,
                           self.suppliers + self.new_suppliers)
        _write_records_csv(company / "customer-list.csv", self.cus_pre, self.cus_head,
                           self.customers + self.new_customers)


def _shift(k: int):
    def entry(m: re.Match) -> str:
        return f"GJ-{m.group(1)}-{k * 100000 + int(m.group(2)):07d}"

    def digits(employee: dict[str, str]):
        def sub(m: re.Match) -> str:
            text = m.group(1)
            if text in employee:
                return employee[text]
            if len(text) == 4 and 1990 <= int(text) <= 2039:
                return text  # a year
            n = len(text)
            return f"{(int(text) + k * 7919) % 10 ** n:0{n}d}"
        return sub

    return entry, digits


def _clone_text(text: str, k: int, clones: Clones, cache: dict) -> str:
    key = (text, k)
    if key in cache:
        return cache[key]
    entry_sub, digits = _shift(k)
    out = ENTRY_RE.sub(lambda m: "\0" + entry_sub(m) + "\0", text)
    parts = out.split("\0")
    sub = digits(clones.employee[k])
    for i in range(0, len(parts), 2):
        piece = parts[i]
        names: list[str] = []

        def hide(m: re.Match) -> str:
            names.append(clones.party_name[k].get(m.group(0), m.group(0)))
            return f"\2{len(names) - 1}\2"

        piece = clones.party_re.sub(hide, piece) if clones.party_re is not None else piece
        piece = clones.staff_re.sub(lambda m: clones.person_name[k].get(m.group(0), m.group(0)), piece)
        piece = DIGITS_RE.sub(sub, piece)
        piece = re.sub("\2(\\d+)\2", lambda m: names[int(m.group(1))], piece)
        parts[i] = piece
    cache[key] = "".join(parts)
    return cache[key]


def _amount(text: str) -> Decimal:
    return Decimal(text) if text.strip() else Decimal(0)


def _scaled(lines: list[dict], factor: Decimal) -> list[tuple[Decimal, Decimal]]:
    out = [((_amount(r["Debit"]) * factor).quantize(CENT, ROUND_HALF_UP),
            (_amount(r["Credit"]) * factor).quantize(CENT, ROUND_HALF_UP)) for r in lines]
    delta = sum(d for d, _ in out) - sum(c for _, c in out)
    if delta:
        credits = [i for i, (_, c) in enumerate(out) if c]
        debits = [i for i, (d, _) in enumerate(out) if d]
        if credits:
            i = max(credits, key=lambda j: out[j][1])
            out[i] = (out[i][0], out[i][1] + delta)
        elif debits:
            i = max(debits, key=lambda j: out[j][0])
            out[i] = (out[i][0] - delta, out[i][1])
    return out


def _fmt_amount(value: Decimal, variant: str) -> str:
    if not value:
        return ""
    text = f"{value:.2f}"
    if variant != "renamed-eu":
        return text
    whole, cents = text.split(".")
    return f"{int(whole):,}".replace(",", ".") + "," + cents


def _fmt_date(day: date, variant: str) -> str:
    if variant == "renamed-eu":
        return day.strftime("%d.%m.%Y")
    if variant == "signed":
        return day.isoformat()
    return day.strftime("%m/%d/%Y")


def _parse_us(text: str) -> date:
    m, d, y = text.split("/")
    return date(int(y), int(m), int(d))


def build(out_root: Path, dataset: str, copies: int, variant: str, documents: int, seed: int) -> dict:
    rng = random.Random(seed)  # nosec B311 # reproducible test data, not security
    case = out_root / dataset
    if case.exists():
        shutil.rmtree(case)
    (case / "raw").mkdir(parents=True)
    records = case / "records"
    with zipfile.ZipFile(PRACTICE / "raw" / "records.zip") as zf:
        zf.extractall(records)
    clones = Clones(records, copies, rng)
    clones.write_records(records)

    with gzip.open(PRACTICE / "raw" / "ledger.csv.gz", "rt", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        header = reader.fieldnames
        entries: dict[str, list[dict]] = {}
        for row in reader:
            entries.setdefault(row["Entry number"], []).append(row)
    dates = [_parse_us(r["Posting date"]) for rows in entries.values() for r in rows[:1]]
    first, last = min(dates), max(dates)

    out_header = [RENAMED[h] for h in header] if variant != "practice" else list(header)
    if variant == "signed":
        i = out_header.index(RENAMED["Debit"])
        out_header = out_header[:i] + ["Amount"] + out_header[i + 2:]
    cache: dict = {}
    lines = 0
    with gzip.open(case / "raw" / "ledger.csv.gz", "wt", encoding="utf-8", newline="", compresslevel=3) as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(out_header)

        def emit(row: dict, day: date, debit: Decimal, credit: Decimal) -> None:
            nonlocal lines
            values = []
            for h in header:
                if h == "Posting date":
                    values.append(_fmt_date(day, variant))
                elif h == "Debit":
                    if variant == "signed":
                        values.append(f"{debit - credit:.2f}" if debit or credit else "")
                    else:
                        values.append(_fmt_amount(debit, variant))
                elif h == "Credit":
                    if variant != "signed":
                        values.append(_fmt_amount(credit, variant))
                else:
                    values.append(row[h])
            writer.writerow(values)
            lines += 1

        for rows in entries.values():
            for r in rows:
                emit(r, _parse_us(r["Posting date"]), _amount(r["Debit"]), _amount(r["Credit"]))
        for k in range(1, copies + 1):
            for number, rows in entries.items():
                factor = Decimal(str(round(rng.uniform(0.55, 1.8), 4)))
                offset = timedelta(days=rng.randint(-12, 12))
                amounts = _scaled(rows, factor)
                for r, (debit, credit) in zip(rows, amounts):
                    day = min(last, max(first, _parse_us(r["Posting date"]) + offset))
                    clone = dict(r)
                    for h in ("Entry number", "Line ID", "Parent line ID", "Document number", "Memo"):
                        clone[h] = _clone_text(r[h], k, clones, cache)
                    for h in ("Preparer", "Approver"):
                        clone[h] = clones.person_name[k].get(r[h], r[h])
                    for h in ("Preparer ID", "Approver ID"):
                        clone[h] = clones.person[k].get(r[h], r[h])
                    emit(clone, day, debit, credit)
    report = {"case": str(case), "variant": variant, "lines": lines, "entries": len(entries) * (copies + 1),
              "staff": len(clones.staff) + len(clones.new_staff),
              "suppliers": len(clones.suppliers) + len(clones.new_suppliers),
              "customers": len(clones.customers) + len(clones.new_customers)}
    if documents:
        report["documents"] = _copy_documents(case, documents, clones, cache)
    return report


def _copy_documents(case: Path, target: int, clones: Clones, cache: dict) -> int:
    """Practice documents, PBC log and facts cache; then clones of whole PBC requests (copy 1 entries,
    new document ids) until about `target` documents are held."""
    src_docs, src_state = PRACTICE / "documents", PRACTICE / "state"
    docs, state, facts = case / "documents", case / "state", case / "state" / "facts"
    shutil.copytree(src_docs, docs)
    facts.mkdir(parents=True)
    for p in (src_state / "facts").glob("*.json"):
        shutil.copy2(p, facts / p.name)
    log = [json.loads(line) for line in (src_state / "pbc.jsonl").read_text(encoding="utf-8").splitlines() if line]
    held = {d["document_id"] for r in log for d in r.get("documents") or []}
    by_id = {p.name.split("__", 1)[0]: p for p in docs.iterdir()}
    out = list(log)
    count = len(held)
    for record in log:
        if count >= target:
            break
        if not record.get("entry_ids") or not record.get("documents"):
            continue
        new_docs = []
        for d in record["documents"]:
            old = d["document_id"]
            if old not in by_id or not (src_state / "facts" / f"{old}.json").is_file():
                continue
            # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 (content id, not security)
            new = "doc-" + hashlib.sha1(f"clone1-{old}".encode(), usedforsecurity=False).hexdigest()[:20]
            shutil.copy2(by_id[old], docs / f"{new}__{d['filename']}")
            cached = (src_state / "facts" / f"{old}.json").read_text(encoding="utf-8")
            cached = cached.replace(old, new)
            cached = ENTRY_RE.sub(lambda m: f"GJ-{m.group(1)}-{100000 + int(m.group(2)):07d}", cached)
            cached = re.sub(r'"fact-([0-9a-f]{16})"',
                            # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 (content id, not security)
                            lambda m: '"fact-' + hashlib.sha1(f"{new}{m.group(1)}".encode(), usedforsecurity=False).hexdigest()[:16] + '"',
                            cached)
            (facts / f"{new}.json").write_text(cached, encoding="utf-8")
            new_docs.append({**d, "document_id": new, "download_path": d["download_path"].replace(old, new)})
            count += 1
        if new_docs:
            out.append({**record, "entry_ids": [ENTRY_RE.sub(
                lambda m: f"GJ-{m.group(1)}-{100000 + int(m.group(2)):07d}", e) for e in record["entry_ids"]],
                "documents": new_docs})
    (state / "pbc.jsonl").write_text("".join(json.dumps(r) + "\n" for r in out), encoding="utf-8")
    return count


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out_root", type=Path)
    parser.add_argument("--dataset", default="final", choices=("practice", "final"))
    parser.add_argument("--copies", type=int, default=9)
    parser.add_argument("--variant", default="practice", choices=("practice", "renamed-eu", "signed"))
    parser.add_argument("--documents", type=int, default=0, help="hold about this many documents (0: none)")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    root = args.out_root.resolve()
    if root == (REPO / "data").resolve() or (REPO / "data").resolve() in root.parents:
        sys.exit("refusing to write under the repository's data/")
    print(json.dumps(build(root, args.dataset, args.copies, args.variant, args.documents, args.seed), indent=1))


if __name__ == "__main__":
    main()
