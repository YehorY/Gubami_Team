"""The Context the cross-checks run on: the facts indexed once, plus derived records (payments, master-record
accounts, account holders, bank-detail changes) read from the fact kinds each document carries.

Person links: a person is identified only when the fact is established (not `needs_review`, not an
unverified LLM quote) and its `resolution` is `id` or `name`. A fact with no written ID is matched on the
staff list by exact name after case/whitespace normalisation; a name shared by several employees is
ambiguous and identifies no one. Anything else stays an unresolved name.
"""

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

from auditclue.crosschecks.base import (
    ACCOUNT_LIKE,
    ACTING_KINDS,
    NOT_TOTAL_WORDS,
    PAYMENT_DATE_WORDS,
    ROLE_KINDS,
    TOTAL_WORDS,
    Change,
    Holder,
    Ledger,
    MasterAccount,
    Mismatch,
    Payment,
    Severity,
    about,
    fact_date,
    has_word,
    row_key,
    to_amount,
    to_date,
)
from auditclue.facts import Fact
from auditclue.people import PeopleGraph, normalise, ref_id


def established(fact: Fact) -> bool:
    return not getattr(fact, "needs_review", False) and not getattr(fact, "unverified_quote", False)


class Context:
    def __init__(self, facts: list[Fact], db, people: PeopleGraph | None):
        self.facts = facts
        self.people = people
        self.ledger = Ledger(db) if db is not None else None
        self.by_id = {f.fact_id: f for f in facts}
        self.by_doc: dict[str, list[Fact]] = defaultdict(list)
        self.by_kind: dict[str, list[Fact]] = defaultdict(list)
        for f in facts:
            self.by_doc[f.document_id].append(f)
            if established(f):
                self.by_kind[f.kind].append(f)
        self.kinds = set(self.by_kind)
        # The shape of the ledger's entry IDs (digits masked), learnt from the facts: GJ-2025-0000006 -> GJ-0000-0000000
        self.entry_shapes = {re.sub(r"\d", "0", e) for f in facts for e in f.entry_ids}
        self.notes: dict[str, list[str]] = defaultdict(list)
        self._cache: dict[str, object] = {}
        self._staff_by_name: dict[str, list[str]] = defaultdict(list)
        if people is not None:
            for person in people.persons():
                self._staff_by_name[normalise(person.name)].append(person.person_id)

    def note(self, check: str, text: str) -> None:
        if text not in self.notes[check]:
            self.notes[check].append(text)

    def is_entry_id(self, value: str | None) -> bool:
        return bool(value) and re.sub(r"\d", "0", value) in self.entry_shapes

    # --- documents ---------------------------------------------------------------------------

    def doc_facts(self, doc: str) -> list[Fact]:
        return [f for f in self.by_doc.get(doc, []) if established(f)]

    def doc_kind(self, doc: str) -> str:
        return self.by_doc[doc][0].doc_kind if self.by_doc.get(doc) else ""

    def doc_entries(self, doc: str) -> list[str]:
        seen: dict[str, None] = {}
        for f in self.by_doc.get(doc, []):
            seen.update(dict.fromkeys(f.entry_ids))
        return list(seen)

    def doc_has(self, doc: str, kind: str) -> bool:
        return any(f.kind == kind for f in self.doc_facts(doc))

    def _named_entry(self, doc: str) -> str | None:
        named = {f.value for f in self.doc_facts(doc) if f.kind == "field" and not f.details
                 and self.is_entry_id(f.value)}
        return named.pop() if len(named) == 1 else None

    def doc_entry(self, doc: str) -> str | None:
        """The ledger entry a document is about: a field naming one entry; else its only requested entry;
        else the entry named by another document with the same reference (counterparty)."""
        named = self._named_entry(doc)
        if named:
            return named
        entries = self.doc_entries(doc)
        if len(entries) == 1:
            return entries[0]
        refs = {f.counterparty for f in self.doc_facts(doc) if f.counterparty}
        for other in self.by_doc:
            if other != doc and refs & {f.counterparty for f in self.doc_facts(other) if f.counterparty}:
                found = self._named_entry(other)
                if found and found in entries:
                    return found
        return None

    def payment_date(self, facts: list[Fact]) -> tuple[date | None, Fact | None]:
        """The labelled payment/value date among header dates; else the only date."""
        dated = [(d, f) for f in facts if f.kind == "date" and not f.details and (d := fact_date(f))]
        labelled = [(d, f) for d, f in dated if has_word(f.label, PAYMENT_DATE_WORDS)]
        pool = labelled or (dated if len({d for d, _ in dated}) == 1 else [])
        days = {d for d, _ in pool}
        return (pool[0][0], pool[0][1]) if len(days) == 1 else (None, None)

    def headline_amount(self, facts: list[Fact]) -> tuple[Decimal | None, Fact | None]:
        """A document's labelled total (net pay / total / amount), from header amounts; None if unclear."""
        header = [(a, f) for f in facts if f.kind == "amount" and not f.details and (a := to_amount(f.value)) is not None]
        for words in TOTAL_WORDS:
            found = [(a, f) for a, f in header if has_word(f.label, words) and not has_word(f.label, NOT_TOTAL_WORDS)]
            if found:
                values = {a for a, _ in found}
                return (found[0][0], found[0][1]) if len(values) == 1 else (None, None)
        return (header[0][0], header[0][1]) if len({a for a, _ in header}) == 1 else (None, None)

    def is_payment_doc(self, doc: str) -> bool:
        return any(f.kind == "payee_account" and not f.details for f in self.doc_facts(doc)) and self.doc_has(doc, "amount")

    def doc_subjects(self, doc: str) -> set[str]:
        """Staff IDs a document is about: its employee, the records its change log changed, its record list."""
        found = set()
        for f in self.doc_facts(doc):
            if f.kind in ("employee", "claimed_by") and self.resolve(f):
                found.add(self.resolve(f))
            if f.kind == "changed_by" and self.person_name(f.counterparty):
                found.add(f.counterparty)
            if f.kind == "field" and f.value and not f.details:
                found |= {t for t in re.split(r"[,\s]+", f.value) if self.person_name(t)}
        return found

    def actors(self, doc: str) -> list[Fact]:
        """Header facts naming who acted on the document (prepared, approved, keyed, ...)."""
        return [f for f in self.doc_facts(doc) if f.kind in ACTING_KINDS and not f.details and self.resolve(f)]

    # --- people ------------------------------------------------------------------------------

    def name_matches(self, name: str | None) -> list[str]:
        return list(self._staff_by_name.get(normalise(name or ""), []))

    def resolve(self, fact: Fact) -> str | None:
        """An established person link, or None (see the module docstring)."""
        if not established(fact):
            return None
        if fact.person_id:
            return fact.person_id if fact.resolution in ("id", "name") else None
        if fact.resolution is None and fact.subject_name:
            matches = self.name_matches(fact.subject_name)
            return matches[0] if len(matches) == 1 else None
        return None

    def by_name_only(self, fact: Fact) -> bool:
        return bool(self.resolve(fact)) and (fact.resolution == "name" or not fact.person_id)

    def link_problem(self, fact: Fact) -> str | None:
        """Why a named person on this fact is NOT identified, in words (None when nothing to say)."""
        if not established(fact):
            return f"the document's reading of {fact.subject_name or 'this name'} is flagged for review"
        if fact.person_id and fact.resolution not in ("id", "name"):
            return (f"the ID written next to {fact.subject_name} ({fact.person_id}) does not match the staff list, "
                    f"so no employee is identified")
        if not fact.person_id and len(self.name_matches(fact.subject_name)) > 1:
            ids = ", ".join(self.name_matches(fact.subject_name))
            return f"the name {fact.subject_name} matches several employees (ambiguous: {ids})"
        return None

    def person_name(self, pid: str | None) -> str | None:
        person = self.people.by_id(pid) if (self.people is not None and pid) else None
        return person.name if person else None

    def person(self, pid: str | None):
        return self.people.by_id(pid) if (self.people is not None and pid) else None

    def describe(self, pid: str) -> str:
        person = self.person(pid)
        if person is None:
            return pid
        extra = ", ".join(x for x in (person.title, person.department) if x)
        return f"{person.name} ({pid}{', ' + extra if extra else ''})"

    def address_facts_of(self, pid: str) -> list[Fact]:
        return [f for f in self.by_kind.get("address", []) if f.person_id == pid and f.value]

    # --- building a mismatch -----------------------------------------------------------------

    # --- knowledge: what statements and messages show a person was told, or said ----------------

    def _addressee(self, fact: Fact) -> str | None:
        """The person a statement or message is addressed to (its counterparty), when identified."""
        pid = ref_id(fact.counterparty or "")
        if pid and self.person_name(pid):
            return pid
        matches = self.name_matches(fact.counterparty)
        return matches[0] if len(matches) == 1 else None

    def told(self, pid: str, topic) -> list[Fact]:
        """Statements by someone else, addressed to this person, about the topic; with this person's replies."""
        found = []
        for f in self.by_kind.get("statement", []):
            teller = self.resolve(f)
            if teller and teller != pid and self._addressee(f) == pid and about(f.value, topic):
                found.append(f)
                found += [r for r in self.by_kind.get("statement", []) if self.resolve(r) == pid
                          and self._addressee(r) == teller and (r.date or "") >= (f.date or "") and r not in found]
        return sorted(found, key=lambda f: (f.date or "", f.locator))

    def said(self, pid: str, topic) -> list[Fact]:
        """Statements made by this person about the topic."""
        return [f for f in self.by_kind.get("statement", []) if self.resolve(f) == pid and about(f.value, topic)]

    def mismatch(self, check: str, facts: list[Fact], description: str, severity: Severity,
                 innocent: list[str], *, persons: list[tuple[str, str]] = (), context: list[tuple[str, str]] = (),
                 names: list[str] = (), counterparties: list[str] = (), entries: list[str] = (),
                 doc_context: bool = True, auto_persons: bool = True, context_facts: list[Fact] = ()) -> Mismatch:
        """Candidates: people the cited facts show acting (ACTING_KINDS) plus `persons`. Everyone else named
        on the cited facts, or in the header of the documents, is context."""
        facts = [f for f in facts if f is not None]
        context_facts = [f for f in context_facts if f is not None]
        context = list(context) + [(self.resolve(f), f.kind) for f in context_facts if self.resolve(f)]
        facts = facts + [f for f in context_facts if f not in facts]
        fact_ids = list(dict.fromkeys(f.fact_id for f in facts))
        docs = list(dict.fromkeys(f.document_id for f in facts))
        entry_ids: dict[str, None] = {}
        for doc in docs:
            entry_ids.update(dict.fromkeys(self.doc_entries(doc)))
        entry_ids.update(dict.fromkeys(e for e in entries if e))
        roles: dict[str, list[str]] = {}
        context_roles: dict[str, list[str]] = {}

        def add(target, pid, role):
            if pid and role not in target.setdefault(pid, []):
                target[pid].append(role)

        for pid, role in persons:
            add(roles, pid, role)
        for f in (facts if auto_persons else []):
            if f in context_facts:
                continue
            pid = self.resolve(f)
            if pid and f.kind in ACTING_KINDS:
                add(roles, pid, f.kind)
        for pid, role in context:
            add(context_roles, pid, role)
        for f in facts:
            pid = self.resolve(f)
            if pid and f.kind in ROLE_KINDS and (f.kind not in ACTING_KINDS or not auto_persons):
                add(context_roles, pid, f.kind)
        if doc_context:
            for doc in docs:
                for f in self.doc_facts(doc):
                    if f.kind in ROLE_KINDS and not f.details and (pid := self.resolve(f)):
                        add(context_roles, pid, f.kind)
        context_roles = {pid: r for pid, r in context_roles.items() if pid not in roles}
        return Mismatch(
            check=check, entry_ids=list(entry_ids), document_ids=docs,
            document_kinds=list(dict.fromkeys(self.doc_kind(d) for d in docs)), fact_ids=fact_ids,
            persons=list(roles), person_roles=roles, context_persons=list(context_roles), context_roles=context_roles,
            names=list(dict.fromkeys(n for n in names if n)),
            counterparties=list(dict.fromkeys(c for c in counterparties if c)),
            description=description, innocent_checks=list(dict.fromkeys(innocent)),
            severity_hint=severity.score(), severity_components=severity.components(),
        )

    # --- derived indexes (computed once) -----------------------------------------------------

    def _cached(self, name: str, build):
        if name not in self._cache:
            self._cache[name] = build()
        return self._cache[name]

    def known_accounts(self) -> set[str]:
        return self._cached("known_accounts", lambda: {
            f.value for k in ("bank_account", "payee_account") for f in self.by_kind.get(k, []) if f.value})

    def account_docs(self) -> dict[str, list[str]]:
        """Account -> documents about that account (their `bank_account` fact is their own reference)."""
        def build():
            found: dict[str, list[str]] = defaultdict(list)
            for f in self.by_kind.get("bank_account", []):
                if f.value and f.counterparty == f.value and not f.details and not self.doc_has(f.document_id, "amount"):
                    if f.document_id not in found[f.value]:
                        found[f.value].append(f.document_id)
            return found
        return self._cached("account_docs", build)

    def party_names(self) -> dict[str, str]:
        """Normalised name -> party key, from the master records that carry an account."""
        def build():
            names: dict[str, str] = {}
            for m in self.master_accounts():
                for f in self.doc_facts(m.fact.document_id):
                    if f.kind == "party" and f.subject_name:
                        names.setdefault(normalise(f.subject_name), m.key)
                    elif f.kind == "field" and (f.label or "").casefold() == "name" and f.value:
                        names.setdefault(normalise(f.value), m.key)
            return names
        return self._cached("party_names", build)

    def master_accounts(self) -> list[MasterAccount]:
        def build():
            found = []
            for f in self.by_kind.get("bank_account", []):
                if not f.value or f.details or f.counterparty == f.value:
                    continue
                pid = self.resolve(f)
                if pid:
                    found.append(MasterAccount(pid, f.value, f))
                    continue
                doc = f.document_id
                if self.doc_has(doc, "amount") or self.doc_has(doc, "payee_account") or any(
                        g.kind == "date" and has_word(g.label, PAYMENT_DATE_WORDS) for g in self.doc_facts(doc)):
                    continue  # a transaction document (it has a payment/value date): its reference is not a party
                if f.counterparty and any(g.kind == "field" and g.value == f.counterparty for g in self.doc_facts(doc)):
                    found.append(MasterAccount(f.counterparty, f.value, f))
            return found
        return self._cached("master_accounts", build)

    def masters_by_key(self) -> dict[str, list[MasterAccount]]:
        def build():
            grouped: dict[str, list[MasterAccount]] = defaultdict(list)
            for m in self.master_accounts():
                grouped[m.key].append(m)
            return grouped
        return self._cached("masters_by_key", build)

    def _payee_of(self, doc: str, account_fact: Fact) -> tuple[str | None, str | None, str | None, Fact | None]:
        """(key, name, person ID, fact) of the payee a payment document names."""
        pid = self.resolve(account_fact)
        if pid:
            return pid, account_fact.subject_name or self.person_name(pid), pid, None
        facts = self.doc_facts(doc)
        for f in facts:
            if f.kind == "party" and f.value and f.value != f.counterparty and not f.details:
                return f.value, f.subject_name, None, f
        for f in facts:
            if f.kind in ("beneficiary", "payee_name") and f.subject_name:
                pid = self.resolve(f)
                key = pid or self.party_names().get(normalise(f.subject_name)) or "name:" + normalise(f.subject_name)
                return key, f.subject_name, pid, f
        return None, None, None, None

    def payments(self) -> list[Payment]:
        return self._cached("payments", self._build_payments)

    def _build_payments(self) -> list[Payment]:
        found: list[Payment] = []
        for doc in self.by_doc:
            facts = self.doc_facts(doc)
            if self.is_payment_doc(doc):
                amount, amount_fact = self.headline_amount(facts)
                day, date_fact = self.payment_date(facts)
                for f in facts:
                    if f.kind == "payee_account" and f.value and not f.details:
                        key, name, pid, party = self._payee_of(doc, f)
                        found.append(Payment(f.value, day, self.doc_entry(doc), key, name, pid, amount, f,
                                             amount_fact, date_fact, party, doc, "document"))
            found.extend(self._bank_rows(doc, facts))
        for account, docs in self.account_docs().items():
            for doc in docs:
                facts = self.doc_facts(doc)
                day, date_fact = self.payment_date(facts)
                entry = next((f.value for f in facts if f.kind == "field" and self.is_entry_id(f.value)), None)
                if day is not None:
                    found.append(Payment(account, day, entry, None, None, None, None, None, None, date_fact, None,
                                         doc, "account_record"))
        return found

    def _bank_rows(self, doc: str, facts: list[Fact]) -> list[Payment]:
        """Statement rows: a row with a counterparty and an account."""
        rows: dict[str, list[Fact]] = defaultdict(list)
        for f in facts:
            if " col " in f.locator:
                rows[row_key(f)].append(f)
        found = []
        for row in rows.values():
            party = next((f for f in row if f.kind == "bank_counterparty"), None)
            account = next((f for f in row if f.kind == "bank_account" and f.details and f.value), None)
            if party is None or account is None:
                continue
            pid = self.resolve(party)
            name = party.subject_name
            key = pid or (self.party_names().get(normalise(name)) if name else None) or (
                "name:" + normalise(name) if name else None)
            entries = self.doc_entries(doc)
            entry = next((v for v in account.details.values() if v in entries), None) or next(
                (v for v in account.details.values() if self.is_entry_id(v)), None)
            amounts = [(a, f) for f in row if f.kind == "amount" and (a := to_amount(f.value)) not in (None, Decimal(0))]
            amount, amount_fact = amounts[0] if len(amounts) == 1 else (None, None)
            date_fact = next((f for f in row if f.kind == "date"), None)
            day = (fact_date(date_fact) if date_fact else None) or fact_date(party)
            found.append(Payment(account.value, day, entry, key, name, pid, amount, account, amount_fact,
                                 date_fact, party, doc, "bank"))
        return found

    def holders(self) -> list[Holder]:
        def build():
            found = []
            for kind in ("account_holder", "payee_name"):
                for f in self.by_kind.get(kind, []):
                    if not f.subject_name or not re.search(r"[A-Z]", f.subject_name):
                        continue  # placeholder text such as "name as keyed on the payment" is not a name
                    if f.counterparty in self.known_accounts() and not self.is_payment_doc(f.document_id):
                        address = next((g for g in self.doc_facts(f.document_id)
                                        if g.kind == "address" and g.counterparty == f.counterparty and g.value), None)
                        found.append(Holder(f.counterparty, f.subject_name, self.resolve(f), f, address))
            return found
        return self._cached("holders", build)

    def changes(self) -> list[Change]:
        return self._cached("changes", self._build_changes)

    def _old_new(self, details: dict[str, str]) -> tuple[str | None, str | None]:
        """The old/new account in a change row (columns named old/new holding an account value)."""
        known = self.known_accounts()
        old = new = None
        for key, value in details.items():
            if not value or not (value in known or ACCOUNT_LIKE.match(value)):
                continue
            low = key.casefold()
            if re.search(r"\bnew\b", low):
                new = value
            elif re.search(r"\bold\b", low):
                old = value
        return old, new

    def _build_changes(self) -> list[Change]:
        known = self.known_accounts()
        found: list[Change] = []
        for f in self.by_kind.get("changed_by", []):
            old, new = self._old_new(f.details)
            about_bank = has_word(f.value, ("bank", "account"))
            if not (new in known or old in known or (about_bank and (new or old))):
                continue
            found.append(Change(f.counterparty, new, old, fact_date(f), self.resolve(f), f.subject_name, f.value, [f]))
        seen = {(c.new, c.day) for c in found}
        for doc in self.by_doc:
            if self.doc_has(doc, "changed_by"):
                continue
            rows: dict[str, list[Fact]] = defaultdict(list)
            for f in self.doc_facts(doc):
                if f.details:
                    rows[row_key(f)].append(f)
            for row in rows.values():
                old, new = self._old_new(row[0].details)
                if not new or (old is None and new not in known):
                    continue
                days = [d for v in row[0].details.values() if (d := to_date(v))]
                day = min(days) if days else None
                if (new, day) in seen:
                    continue
                seen.add((new, day))
                record = next((f.person_id for f in row if f.person_id), None) or row[0].counterparty
                found.append(Change(record, new, old, day, None, None, None, row))
        return found
