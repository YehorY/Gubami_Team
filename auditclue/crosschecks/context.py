"""The Context the cross-checks run on: the facts indexed once, plus derived records (payments, master-record
accounts, account holders, bank-detail changes) read from the fact kinds each document carries."""

import re
from collections import defaultdict
from datetime import date

from auditclue.crosschecks.base import (
    ACCOUNT_LIKE,
    ROLE_KINDS,
    Change,
    Holder,
    Ledger,
    MasterAccount,
    Mismatch,
    Payment,
    fact_date,
    row_key,
    to_amount,
    to_date,
)
from auditclue.facts import Fact
from auditclue.people import PeopleGraph, normalise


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
            self.by_kind[f.kind].append(f)
        self.kinds = set(self.by_kind)
        # The shape of the ledger's entry IDs (digits masked), learnt from the facts: GJ-2025-0000006 -> GJ-0000-0000000
        self.entry_shapes = {re.sub(r"\d", "0", e) for f in facts for e in f.entry_ids}
        self._cache: dict[str, object] = {}

    def is_entry_id(self, value: str | None) -> bool:
        return bool(value) and re.sub(r"\d", "0", value) in self.entry_shapes

    # --- documents ---------------------------------------------------------------------------

    def doc_kind(self, doc: str) -> str:
        return self.by_doc[doc][0].doc_kind if self.by_doc.get(doc) else ""

    def doc_entries(self, doc: str) -> list[str]:
        seen: dict[str, None] = {}
        for f in self.by_doc.get(doc, []):
            seen.update(dict.fromkeys(f.entry_ids))
        return list(seen)

    def doc_has(self, doc: str, kind: str) -> bool:
        return any(f.kind == kind for f in self.by_doc.get(doc, []))

    def _named_entry(self, doc: str) -> str | None:
        named = {f.value for f in self.by_doc.get(doc, []) if f.kind == "field" and self.is_entry_id(f.value)}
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
        refs = {f.counterparty for f in self.by_doc.get(doc, []) if f.counterparty}
        for other, facts in self.by_doc.items():
            if other != doc and refs & {f.counterparty for f in facts if f.counterparty}:
                found = self._named_entry(other)
                if found and found in entries:
                    return found
        return None

    def doc_latest_date(self, doc: str, facts: list[Fact] | None = None) -> date | None:
        days = [d for f in (facts if facts is not None else self.by_doc.get(doc, []))
                if f.kind == "date" and (d := fact_date(f))]
        return max(days) if days else None

    def is_payment_doc(self, doc: str) -> bool:
        return self.doc_has(doc, "payee_account") and self.doc_has(doc, "amount") and not self.is_row_doc(doc)

    def is_row_doc(self, doc: str) -> bool:
        """A document whose payee accounts all sit in table rows (change logs), not in a payment's header."""
        payees = [f for f in self.by_doc.get(doc, []) if f.kind == "payee_account"]
        return bool(payees) and all(f.details for f in payees)

    # --- people ------------------------------------------------------------------------------

    def resolve(self, fact: Fact) -> str | None:
        """The fact's person ID, or an exact (normalised) staff-name match; never a guess."""
        if fact.person_id:
            return fact.person_id
        if self.people is not None and fact.subject_name:
            person = self.people.by_name(fact.subject_name)
            return person.person_id if person else None
        return None

    def person_name(self, pid: str | None) -> str | None:
        person = self.people.by_id(pid) if (self.people is not None and pid) else None
        return person.name if person else None

    def describe(self, pid: str) -> str:
        person = self.people.by_id(pid) if self.people is not None else None
        if person is None:
            return pid
        extra = ", ".join(x for x in (person.title, person.department) if x)
        return f"{person.name} ({pid}{', ' + extra if extra else ''})"

    def addresses_of(self, pid: str) -> set[str]:
        return {normalise(f.value) for f in self.by_kind.get("address", []) if f.person_id == pid and f.value}

    # --- building a mismatch -----------------------------------------------------------------

    def mismatch(self, check: str, facts: list[Fact], description: str, severity: float,
                 innocent: list[str], *, persons: list[tuple[str, str]] = (), names: list[str] = (),
                 counterparties: list[str] = (), doc_actors: bool = True) -> Mismatch:
        """Assemble a Mismatch: documents and entries from the facts; persons named in those documents."""
        fact_ids = list(dict.fromkeys(f.fact_id for f in facts))
        docs = list(dict.fromkeys(f.document_id for f in facts))
        entries: dict[str, None] = {}
        for doc in docs:
            entries.update(dict.fromkeys(self.doc_entries(doc)))
        roles: dict[str, list[str]] = {}

        def add(pid: str, role: str) -> None:
            if role not in roles.setdefault(pid, []):
                roles[pid].append(role)

        for pid, role in persons:
            add(pid, role)
        unresolved = list(dict.fromkeys(n for n in names if n))
        if doc_actors:
            chosen = set(fact_ids)
            for doc in docs:
                for f in self.by_doc[doc]:
                    # a table row (change log, statement, HR actions) names people for that row only
                    if f.kind not in ROLE_KINDS or (f.details and f.fact_id not in chosen):
                        continue
                    pid = self.resolve(f)
                    if pid:
                        add(pid, f.kind)
        return Mismatch(
            check=check, entry_ids=list(entries), document_ids=docs,
            document_kinds=list(dict.fromkeys(self.doc_kind(d) for d in docs)), fact_ids=fact_ids, persons=list(roles),
            person_roles=roles, names=unresolved, counterparties=list(dict.fromkeys(c for c in counterparties if c)),
            description=description, innocent_checks=list(dict.fromkeys(innocent)),
            severity_hint=round(max(0.0, min(1.0, severity)), 3),
        )

    # --- derived indexes (computed once) -----------------------------------------------------

    def _cached(self, name: str, build):
        if name not in self._cache:
            self._cache[name] = build()
        return self._cache[name]

    def known_accounts(self) -> set[str]:
        return self._cached("known_accounts", lambda: {
            f.value for k in ("bank_account", "payee_account") for f in self.by_kind.get(k, []) if f.value})

    def account_docs(self) -> dict[str, str]:
        """Account -> a document about that account (its `bank_account` fact is its own reference)."""
        def build():
            found = {}
            for f in self.by_kind.get("bank_account", []):
                if f.value and f.counterparty == f.value and not f.details and not self.doc_has(f.document_id, "amount"):
                    found.setdefault(f.value, f.document_id)
            return found
        return self._cached("account_docs", build)

    def party_names(self) -> dict[str, str]:
        """Normalised name -> party key, from the master records that carry an account."""
        def build():
            names: dict[str, str] = {}
            for m in self.master_accounts():
                doc = m.fact.document_id
                for f in self.by_doc[doc]:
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
                if f.person_id:
                    found.append(MasterAccount(f.person_id, f.value, f))
                    continue
                doc = f.document_id
                if self.doc_has(doc, "amount") or self.doc_has(doc, "payee_account"):
                    continue
                if f.counterparty and any(g.kind == "field" and g.value == f.counterparty for g in self.by_doc[doc]):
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

    def _payee_of(self, doc: str, account_fact: Fact) -> tuple[str | None, str | None, str | None]:
        """(key, name, person ID) of the payee a payment document names."""
        if account_fact.person_id:
            pid = account_fact.person_id
            return pid, account_fact.subject_name or self.person_name(pid), pid
        facts = self.by_doc[doc]
        for f in facts:
            if f.kind == "party" and f.value and f.value != f.counterparty:
                return f.value, f.subject_name, None
        for f in facts:
            if f.kind in ("beneficiary", "payee_name") and f.subject_name:
                pid = self.resolve(f)
                key = pid or self.party_names().get(normalise(f.subject_name)) or "name:" + normalise(f.subject_name)
                return key, f.subject_name, pid
        return None, None, None

    def payments(self) -> list[Payment]:
        return self._cached("payments", self._build_payments)

    def _build_payments(self) -> list[Payment]:
        found: list[Payment] = []
        for doc, facts in self.by_doc.items():
            if self.is_payment_doc(doc):
                amounts = [a for f in facts if f.kind == "amount" and (a := to_amount(f.value)) is not None]
                for f in facts:
                    if f.kind == "payee_account" and f.value:
                        key, name, pid = self._payee_of(doc, f)
                        support = [f] + [g for g in facts if g.kind == "amount"]
                        found.append(Payment(f.value, self.doc_latest_date(doc), self.doc_entry(doc), key, name, pid,
                                             amounts, support, doc, "document"))
            found.extend(self._bank_rows(doc, facts))
        for account, doc in self.account_docs().items():
            day = self.doc_latest_date(doc)
            dated = [f for f in self.by_doc[doc] if f.kind == "date"]
            if day is not None:
                found.append(Payment(account, day, None, None, None, None, [], dated, doc, "account_record"))
        return found

    def _bank_rows(self, doc: str, facts: list[Fact]) -> list[Payment]:
        """Statement rows: a row with a counterparty and an account."""
        rows: dict[str, list[Fact]] = defaultdict(list)
        for f in facts:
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
            amounts = [a for f in row if f.kind == "amount" and (a := to_amount(f.value)) is not None]
            day = fact_date(party) or self.doc_latest_date(doc, row)
            found.append(Payment(account.value, day, entry, key, name, pid, amounts, row, doc, "bank"))
        return found

    def holders(self) -> list[Holder]:
        def build():
            found = []
            for kind in ("account_holder", "payee_name"):
                for f in self.by_kind.get(kind, []):
                    if f.subject_name and f.counterparty in self.known_accounts() and not self.is_payment_doc(f.document_id):
                        address = next((g.value for g in self.by_doc[f.document_id]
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
            about_bank = any(w in (f.value or "").casefold() for w in ("bank", "account"))
            if not (new in known or old in known or (about_bank and (new or old))):
                continue
            found.append(Change(f.counterparty, new, old, fact_date(f), self.resolve(f), f.subject_name, [f]))
        seen = {(c.new, c.day) for c in found}
        for doc, facts in self.by_doc.items():
            if self.doc_has(doc, "changed_by"):
                continue
            rows: dict[str, list[Fact]] = defaultdict(list)
            for f in facts:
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
                found.append(Change(record, new, old, day, None, None, row))
        return found

