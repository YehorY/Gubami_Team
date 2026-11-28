"""Cross-checks for journal-only statement schemes (task 48): a manual journal that makes the books look better and
that nothing outside the journal supports. Nobody takes money; every finding is route B (no cash: cases.NO_CASH),
a strong candidate at most, never ready.

What an auditor compares, one sentence per check:
- capitalised_by_journal: a manual journal that credits an expense account and debits a fixed asset (an asset that is
  never relieved to an expense: not stock, not a prepayment) is compared with the documents the entry returns, which
  hold no supplier invoice, asset record or capital approval and do not correct an earlier entry.
- reserve_released_without_exposure: a manual journal that releases a liability (reserve, provision, accrual) into an
  expense account at a fiscal quarter or year end is compared with the ledger history of that liability, which was
  built by journals and never used against a cost (no invoice or payment ever debited it), and with the entry's
  documents, which hold no record of an exposure or of the reversal of one build.
- topside_without_support: a manual journal that raises profit in the close window of a quarter or year end, for a
  round amount far above the routine entries on its accounts, approved by nobody independent (self-approved, no
  approval, or approved by the person who instructed it), is compared with the entry's documents, which hold nothing
  but the journal itself.

The documents an entry returns (docs/cortea/document_kinds.md): a journal's own records are its journal_voucher
(Prepared by, Approved by, Reason, Reverses entry, account lines), entry_correspondence and entry_change_history;
any other kind (an invoice, a contract, a count sheet, an approval record ...) is support. The PBC endpoint returns
an entry's documents all at once, so a journal whose request came back with only its own records has no support.

Who: the voucher's preparer (the actor of record) and every person whose established written instruction on the
entry's own correspondence, dated on or before the posting, names the entry, its document or its amount and asks
for it (task 23's own-words rule, gate.own_assertions), when that person is the voucher's approver or a superior of
the preparer in the staff directory; plus the instructors periods._instructors finds by reference anywhere. An
approver who neither prepared nor instructed is context.

The contradiction: when such an instruction is held it is cited (the documents that show why the entry was made), so
the voucher, which records the booking, stays the document of the approver's own act (gate route B decision); with
no instruction the voucher's own lines and reason are cited. Severity contradiction 0.5 (0.4 without an
instruction). Speed: one pass over the held entries plus one pass over the cached ledger entry rows
(books.entry_rows) for the account histories, once per Context.
"""

from __future__ import annotations

import re
import statistics
from collections import defaultdict
from datetime import date, timedelta

from auditclue.crosschecks.base import MISSING, REVERSED, Severity, crosscheck, fact_date, to_date
from auditclue.crosschecks.context import Context
from auditclue.crosschecks.periods import ASSET_INSTRUCT, CAPITAL_WORDS, MESSAGE_KINDS, _guard, _index, _instructors

INTERNAL_KINDS = ("journal_voucher", "entry_correspondence", "entry_change_history")
REVERSES_LABEL = re.compile(r"revers|correct\w*|original entry|replaces", re.I)
REF_VALUE = re.compile(r"^[A-Za-z]{1,6}-[\w.-]*\d[\w.-]*$")
CLOSE_DAYS = 7  # the close window: a week either side of a fiscal quarter or year end
REVERSAL_DAYS = 62  # a release of a build's exact amount within two months is the build's routine reversal
ROUND_UNIT = 1000  # a round amount: whole thousands ...
ROUND_MIN_UNITS = 10  # ... of at least ten thousand
OUTLIER_MULTIPLE = 3.0  # far above the routine: three times the median entry on the same accounts
ROUTINE_MIN = 3  # entries on the accounts needed to know their routine
ROUTINE_SIDE = 0.75  # an account debited by this share of its other entries has debits as its routine
STRENGTH = 0.5
STRENGTH_UNINSTRUCTED = 0.4
SUPERIOR_DEPTH = 4

CAPITALISED = "capitalised_by_journal"
RESERVE = "reserve_released_without_exposure"
TOPSIDE = "topside_without_support"

CAPITAL_INNOCENT = [
    "a capital project approved elsewhere (board minutes, capital approval form) whose record was not attached",
    "the journal corrects an invoice for an asset first booked to an expense: check the original invoice",
    REVERSED,
]
RESERVE_INNOCENT = [
    "the exposure ended (claim withdrawn, warranty expired) and the record of it was not attached",
    "a reserve policy that releases unused provisions at the period end, applied to every reserve alike",
    REVERSED,
]
TOPSIDE_INNOCENT = [
    "a documented close adjustment (estimate review) whose working papers were not attached",
    "a standing delegation for the close covers the preparer as approver",
    MISSING,
]


def _amount_forms(x: float) -> list[str]:
    forms = {f"{x:,.2f}", f"{x:.2f}", f"{x:,.2f}".replace(",", "\0").replace(".", ",").replace("\0", ".")}
    if abs(x) >= 1000 and float(x).is_integer():
        forms |= {f"{x:,.0f}", f"{x:,.0f}".replace(",", ".")}
    return sorted(forms)


def _names_amount(text: str, x: float) -> bool:
    return any(re.search(r"(?<![\d.,])" + re.escape(form) + r"(?![\d]|[.,]\d)", text) for form in _amount_forms(x))


class _Journals:
    """The held manual journals and the ledger history of their accounts, read once per Context."""

    def __init__(self, ctx: Context, check: str):
        from auditclue.leads import books

        self.ix = ix = _index(ctx, check)  # periods' index: held entry rows, account types, calendar, docs per entry
        self.ctx = ctx
        _, relieved = ix._flows()
        self.fixed = ix.fixed - relieved  # stock and prepayments are relieved to an expense: not fixed assets
        self.liability = ix.types.of("liability")
        self.cash = ix.types.cash
        self.journals: dict[str, dict] = {}
        for entry in sorted(ix.held):
            row = ix.rows.get(entry)
            j = self._journal(entry, row) if row else None
            if j:
                self.journals[entry] = j
        self._history = None
        with books.pinned(ctx.ledger.db):
            self._all_rows = books.entry_rows(ctx.ledger.db)

    def _journal(self, entry: str, row: dict) -> dict | None:
        ctx, ix = self.ctx, self.ix
        docs = list(dict.fromkeys(ix.docs_of.get(entry, [])))
        vouchers = [d for d in docs if ctx.doc_kind(d) == "journal_voucher"
                    and any(entry in f.entry_ids for f in ctx.doc_facts(d))]
        if not vouchers:
            return None
        voucher = vouchers[0]
        facts = ctx.doc_facts(voucher)
        preparer = next((ctx.resolve(f) for f in facts if f.kind == "prepared_by" and ctx.resolve(f)), None)
        if not preparer:
            return None  # a SYSTEM or unnamed preparer: not a manual journal of a person
        approver = next((ctx.resolve(f) for f in facts if f.kind == "approved_by" and ctx.resolve(f)), None)
        support = [d for d in docs if ctx.doc_kind(d) not in INTERNAL_KINDS]
        reverses = [f for d in docs if ctx.doc_kind(d) == "journal_voucher" for f in ctx.doc_facts(d)
                    if f.kind in ("field", "line") and not f.details and REVERSES_LABEL.search(f.label or "")
                    and REF_VALUE.match((f.value or "").strip())]
        capital = [f for d in docs for f in ctx.doc_facts(d) if f.kind not in MESSAGE_KINDS
                   and CAPITAL_WORDS.search(f"{f.label or ''} {f.value or ''}")]
        reason = next((f.value for f in facts if f.kind == "field" and re.search(r"\breason\b", f.label or "", re.I)
                       and f.value and f.value.strip().lower() not in ("none recorded", "-")), "")
        lines = [f for f in facts if f.kind == "line" and f.details]
        return {"entry": entry, "row": row, "voucher": voucher, "voucher_facts": facts, "preparer": preparer,
                "approver": approver, "support": support, "reverses": reverses, "capital": capital,
                "reason": reason, "lines": lines, "docs": docs,
                "voucher_no": next((f.value for f in facts if f.kind == "field" and f.label == "Voucher"), voucher)}

    # ---------------------------------------------------------------- who
    def superiors(self, pid: str) -> list[str]:
        out, seen, current = [], {pid}, pid
        people = self.ctx.people
        for _ in range(SUPERIOR_DEPTH):
            person = people.by_id(current) if people is not None else None
            boss = person.manager_id if person else ""
            if not boss or boss in seen:
                break
            out.append(boss)
            seen.add(boss)
            current = boss
        return out

    def instructions(self, j: dict, amount: float) -> list:
        """Established written instructions on the entry's own documents that name it or its amount, by its approver
        or a superior of its preparer, dated on or before the posting (the person's own words: own_assertions)."""
        from auditclue.gate import own_assertions

        ctx, row = self.ctx, j["row"]
        refs = {r for r in (row["entry"], row["doc"], j["voucher_no"]) if r}
        ref_pattern = re.compile(r"(^|[^0-9A-Za-z])(" + "|".join(re.escape(r) for r in sorted(refs)) + r")($|[^0-9A-Za-z])")
        allowed = set(self.superiors(j["preparer"])) | ({j["approver"]} if j["approver"] else set())
        out = []
        for d in j["docs"]:
            for f in ctx.doc_facts(d):
                if f.kind not in ("sent_message", "statement"):
                    continue
                pid = ctx.resolve(f)
                if not pid or pid == j["preparer"] or pid not in allowed:
                    continue
                said = " ".join(own_assertions(f))
                if not said or not (ref_pattern.search(said) or _names_amount(said, amount)):
                    continue
                day = to_date((f.details or {}).get("At", "")[:10]) or fact_date(f)
                if day and row["date"] and day > row["date"]:
                    continue  # written after the posting: not the instruction for it
                out.append(f)
        return sorted(out, key=lambda f: (f.document_id, f.fact_id))

    def history(self) -> dict[str, list[dict]]:
        """account -> the ledger entry rows that touch it (one pass over the cached entry rows)."""
        if self._history is None:
            wanted = {a for j in self.journals.values() for a in j["row"]["debited"] | j["row"]["credited"]}
            hist = defaultdict(list)
            for r in self._all_rows:
                for a in (r["debited"] | r["credited"]) & wanted:
                    hist[a].append(r)
            self._history = hist
        return self._history

    def near_period_end(self, day: date) -> tuple[str, date, int] | None:
        """(period label, its end, days from it) of the fiscal quarter or year end within CLOSE_DAYS of the day."""
        cal = self.ix.cal
        best = None
        for probe in (day, day - timedelta(days=CLOSE_DAYS + 1)):
            try:
                p = cal.period_of(probe, "quarter")
            except ValueError:
                continue
            gap = (day - p.end).days
            if abs(gap) <= CLOSE_DAYS and (best is None or abs(gap) < abs(best[2])):
                level = "year" if p.end in cal.ends("year") else "quarter"
                best = (cal.period_of(p.end, level).label, p.end, gap)
        return best


def _journals(ctx: Context, check: str) -> _Journals:
    if "journals_index" not in ctx._cache:
        ctx._cache["journals_index"] = _Journals(ctx, check)
    return ctx._cache["journals_index"]


def _reported(ctx: Context, jx: _Journals, check: str, group: list[tuple[dict, float, str]], text: str,
              innocent: list[str], counterparties: list[str]):
    """One mismatch for a group of journals of one shape and one preparer: (journal, amount, per-entry clause). One
    finding holds them all, so a target the entries were needed for together is measured on all of them."""
    instructed, persons, context = [], [], []
    for j, amount, _ in group:
        instructed += jx.instructions(j, amount)
    told = {jx.ctx.resolve(f) for f in instructed}
    by_ref = {p for j, _, _ in group for p, _ in _instructors(ctx, j["row"], ASSET_INSTRUCT)
              if p in set(jx.superiors(j["preparer"])) | {j["approver"]}}
    for j, _, _ in group:
        persons.append((j["preparer"], "prepared the journal"))
        if j["approver"] and j["approver"] not in told | by_ref and j["approver"] != j["preparer"]:
            context.append((j["approver"], "approved the journal"))
    persons += [(p, "instructed it in writing") for p in sorted(told | by_ref)]
    entries = [j["entry"] for j, _, _ in group]
    clauses = "; ".join(c for _, _, c in group)
    if instructed:
        quotes = "; ".join(f"{jx.ctx.describe(jx.ctx.resolve(f))}: \"{(f.quote or '')[:160]}\"" for f in instructed[:3])
        text = f"{text}: {clauses}. Written instruction(s) on the entries' correspondence: {quotes}."
        # as revenue_before_delivery (task 44): one fact per entry that ties the cited documents to the booked entry,
        # from a document with no act on it (a message is no tie: the gate reads its From/To as a change row)
        acted = {f.document_id for j, _, _ in group for d in j["docs"] for f in ctx.doc_facts(d)
                 if f.kind in ("approved_by", "prepared_by", "approval_recorded_by")}
        tying = []
        for j, _, _ in group:
            ties = [f for d in dict.fromkeys(x.document_id for x in instructed) for f in ctx.doc_facts(d)
                    if f.kind == "field" and not f.details and j["entry"] in f.entry_ids and f.document_id not in acted]
            tying += ties[:1]
        cited = instructed + tying
        strength = STRENGTH
    else:
        text = f"{text}: {clauses}. No written instruction naming the entries is held."
        cited = [f for j, _, _ in group for f in j["lines"][:2]] + [
            f for j, _, _ in group for f in j["voucher_facts"] if f.kind == "field" and j["reason"]
            and f.value == j["reason"]][:2]
        strength = STRENGTH_UNINSTRUCTED
    m = ctx.mismatch(check, cited, text, Severity(contradiction=strength), innocent,
                     persons=list(dict.fromkeys(persons)), context=list(dict.fromkeys(context)), auto_persons=False,
                     doc_context=False, counterparties=counterparties, scheme_entries=entries)
    m.severity_components["route"] = "statement"
    return m


def _clean(j: dict) -> bool:
    """Nothing outside the journal: no support document, no capital record, no correction of an earlier entry."""
    return not (j["support"] or j["reverses"] or j["capital"])


def _capitalised(jx: _Journals, j: dict) -> float:
    row = j["row"]
    into = sum(d for a, d, _ in row["legs"] if a in jx.fixed)
    out_of = sum(c for a, _, c in row["legs"] if a in jx.ix.exp)
    return round(min(into, out_of), 2) if into > 0 and out_of > 0 else 0.0


def _released(jx: _Journals, j: dict) -> tuple[str, float] | None:
    """(liability, amount) when the journal debits a liability and credits an expense at a period end, and the
    liability was built by journals and never used against a cost, and the release is no routine reversal."""
    row = j["row"]
    if not row["date"] or not jx.near_period_end(row["date"]):
        return None
    out_of = sum(c for a, _, c in row["legs"] if a in jx.ix.exp)
    for account in sorted(row["debited"] & jx.liability):
        amount = round(min(sum(d for a, d, _ in row["legs"] if a == account), out_of), 2)
        if amount <= 0:
            continue
        hist = jx.history().get(account, [])
        used = [r for r in hist if account in r["debited"] and not (r["credited"] & jx.ix.exp)]
        if used:
            continue  # a cost or a payment was booked against it: an exposure the ledger shows
        builds = [r for r in hist if account in r["credited"] and r["debited"] & jx.ix.exp and r["date"] <= row["date"]
                  and r["entry_number"] != row["entry"]]
        if not builds:
            continue
        if any(abs(sum(c for a, _, c in r["legs"] if a == account) - amount) < 0.005
               and timedelta(0) <= row["date"] - r["date"] <= timedelta(days=REVERSAL_DAYS) for r in builds):
            continue  # the exact amount of a recent build: its routine reversal
        return account, amount
    return None


def _against_routine(jx: _Journals, row: dict, entry: str) -> float:
    """The amount credited to expense accounts the ledger otherwise (ROUTINE_SIDE of their entries) only debits: a
    journal against the account's routine direction lowers a cost even when the account types put both legs in profit
    and loss (an allowance read as an expense, say)."""
    total = 0.0
    for account in sorted(row["credited"] & jx.ix.exp):
        others = [r for r in jx.history().get(account, []) if r["entry_number"] != entry]
        debits = [r for r in others if account in r["debited"] and account not in r["credited"]]
        if len(others) >= ROUTINE_MIN and len(debits) >= ROUTINE_SIDE * len(others):
            total += sum(c for a, _, c in row["legs"] if a == account)
    return round(total, 2)


def _profit_raised(jx: _Journals, row: dict) -> float:
    rev = sum(c - d for a, d, c in row["legs"] if a in jx.ix.rev)
    exp = sum(c - d for a, d, c in row["legs"] if a in jx.ix.exp)
    return round(rev + exp, 2)


@crosscheck(CAPITALISED, needs=(("prepared_by",), ("ledger",)))
@_guard
def capitalised_by_journal(ctx: Context):
    """A manual journal moves an expense into a fixed asset; the entry's documents hold no capital support."""
    jx = _journals(ctx, CAPITALISED)
    groups = defaultdict(list)
    for entry, j in sorted(jx.journals.items()):
        amount = _capitalised(jx, j)
        if amount <= 0 or not _clean(j):
            continue
        row = j["row"]
        assets = sorted(row["debited"] & jx.fixed)
        expenses = sorted(row["credited"] & jx.ix.exp)
        clause = (f"{entry} on {row['date']} moves {amount:,.2f} from {', '.join(expenses)} to {', '.join(assets)} "
                  f"(voucher {j['voucher_no']}"
                  + (f", reason '{j['reason']}'" if j["reason"] else "") + ")")
        groups[(tuple(assets), tuple(expenses), j["preparer"])].append((j, amount, clause))
    out = []
    for (assets, expenses, _), group in sorted(groups.items()):
        out.append(_reported(ctx, jx, CAPITALISED, group,
                             "A manual journal moves running costs from an expense account to a fixed asset, and the "
                             "entry's documents hold no supplier invoice, asset record or capital approval for it",
                             CAPITAL_INNOCENT, list(assets)))
    return out


@crosscheck(RESERVE, needs=(("prepared_by",), ("ledger",)))
@_guard
def reserve_released_without_exposure(ctx: Context):
    """A reserve built by journals and never used is released into income at a period end, with no exposure record."""
    jx = _journals(ctx, RESERVE)
    groups = defaultdict(list)
    for entry, j in sorted(jx.journals.items()):
        if not _clean(j) or _capitalised(jx, j) > 0:
            continue
        found = _released(jx, j)
        if not found:
            continue
        account, amount = found
        row = j["row"]
        label, end, gap = jx.near_period_end(row["date"])
        hist = jx.history().get(account, [])
        built = [r for r in hist if account in r["credited"] and r["date"] <= row["date"] and r["entry_number"] != entry]
        built_total = sum(c for r in built for a, _, c in r["legs"] if a == account)
        clause = (f"{entry} on {row['date']} ({abs(gap)} day(s) {'before' if gap <= 0 else 'after'} the {label} end "
                  f"{end}) releases {amount:,.2f} of {account} into "
                  f"{', '.join(sorted(row['credited'] & jx.ix.exp))} (voucher {j['voucher_no']}"
                  + (f", reason '{j['reason']}'" if j["reason"] else "") + f"); {account} was built by "
                  f"{len(built)} journal(s) totalling {built_total:,.2f} ("
                  + ", ".join(r["entry_number"] for r in built[:4]) + ") and no invoice or payment ever used it")
        groups[(account, j["preparer"])].append((j, amount, clause))
    out = []
    for (account, _), group in sorted(groups.items()):
        out.append(_reported(ctx, jx, RESERVE, group,
                             "A reserve built by journals and never used against a cost is released into income at a "
                             "period end, and the entry's documents hold no record of an exposure",
                             RESERVE_INNOCENT, [account]))
    return out


@crosscheck(TOPSIDE, needs=(("prepared_by",), ("ledger",)))
@_guard
def topside_without_support(ctx: Context):
    """A round, unusually large journal raising profit at a period end, approved by nobody independent, unsupported."""
    jx = _journals(ctx, TOPSIDE)
    groups = defaultdict(list)
    for entry, j in sorted(jx.journals.items()):
        row = j["row"]
        if not _clean(j) or _capitalised(jx, j) > 0 or _released(jx, j) or not row["date"]:
            continue
        raised = _profit_raised(jx, row)
        amount = round(sum(d for _, d, _ in row["legs"]), 2)
        if raised <= 0:
            raised = _against_routine(jx, row, entry)
        if raised <= 0 or amount < ROUND_UNIT * ROUND_MIN_UNITS or amount % ROUND_UNIT:
            continue
        near = jx.near_period_end(row["date"])
        if not near:
            continue
        others = sorted({r["entry_number"]: r["amount"] for a in row["debited"] | row["credited"]
                         for r in jx.history().get(a, []) if r["entry_number"] != entry}.values())
        if len(others) < ROUTINE_MIN:
            continue
        routine = statistics.median(others)
        if amount < OUTLIER_MULTIPLE * routine:
            continue
        told = {ctx.resolve(f) for f in jx.instructions(j, amount)}
        independent = j["approver"] and j["approver"] != j["preparer"] and j["approver"] not in told
        if independent:
            continue
        label, end, gap = near
        how = ("approved by its own preparer" if j["approver"] == j["preparer"] else
               "approved by the person who instructed it" if j["approver"] else "with no approval recorded")
        clause = (f"{entry} on {row['date']} ({abs(gap)} day(s) {'before' if gap <= 0 else 'after'} the {label} end "
                  f"{end}) raises profit by {raised:,.2f} with a round {amount:,.2f}, {amount / routine:.1f} times the "
                  f"median entry on its accounts ({routine:,.2f}), {how} (voucher {j['voucher_no']}"
                  + (f", reason '{j['reason']}'" if j["reason"] else "") + ")")
        groups[(tuple(sorted(row["debited"])), tuple(sorted(row["credited"])), j["preparer"])].append((j, amount, clause))
    out = []
    for (debited, credited, _), group in sorted(groups.items()):
        out.append(_reported(ctx, jx, TOPSIDE, group,
                             "A round manual journal far above the routine of its accounts raises profit at a period "
                             "end with no independent approval, and the entry's documents hold nothing but the journal",
                             TOPSIDE_INNOCENT, list(credited)))
    return out
