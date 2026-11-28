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
    APPROVAL_NOTE,
    CLAIM_OBJECT,
    CONCESSION,
    MAINTAIN,
    SUPPLYING,
    DISCREPANCY,
    NEGATED_DISCREPANCY,
    RECEIPT_WORD,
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
        if db is not None:
            from auditclue.registers import adopt_ledger_order

            adopt_ledger_order(db)  # task 44: document dates follow the ledger's detected day/month order
        self.by_id = {f.fact_id: f for f in facts}
        self.by_doc: dict[str, list[Fact]] = defaultdict(list)
        self.by_kind: dict[str, list[Fact]] = defaultdict(list)
        for f in facts:
            self.by_doc[f.document_id].append(f)
            if established(f):
                self.by_kind[f.kind].append(f)
        from auditclue.crosschecks.base import DOC_DAY_ORDER
        from auditclue.registers import doc_day_order

        for doc, doc_facts in self.by_doc.items():  # task 44: the day/month order each document's dates show
            order = doc_day_order([v for f in doc_facts for v in (f.value, f.date, *f.details.values())])
            if order is not None:
                DOC_DAY_ORDER[doc] = order
        self.kinds = set(self.by_kind)
        # The shape of the ledger's entry IDs (digits masked), learnt from the facts: AB-2031-0000123 -> AB-0000-0000000
        self.entry_shapes = {re.sub(r"\d", "0", e) for f in facts for e in f.entry_ids}
        self.notes: dict[str, list[str]] = defaultdict(list)
        self._cache: dict[str, object] = {}
        # per-document indexes (performance only): established facts, the entry a field names, the counterparty
        # references, and reference -> documents in document order
        self._established: dict[str, list[Fact]] = {}
        self._named: dict[str, str | None] = {}
        self._refs: dict[str, set[str]] = {}
        self._docs_by_ref: dict[str, list[str]] | None = None
        self._doc_pos = {doc: i for i, doc in enumerate(self.by_doc)}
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
        found = self._established.get(doc)
        if found is None:
            found = self._established[doc] = [f for f in self.by_doc.get(doc, []) if established(f)]
        return list(found)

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
        if doc not in self._named:
            named = {f.value for f in self.doc_facts(doc) if f.kind == "field" and not f.details
                     and self.is_entry_id(f.value)}
            self._named[doc] = named.pop() if len(named) == 1 else None
        return self._named[doc]

    def _doc_refs(self, doc: str) -> set[str]:
        if doc not in self._refs:
            self._refs[doc] = {f.counterparty for f in self.doc_facts(doc) if f.counterparty}
        return self._refs[doc]

    def _docs_sharing_refs(self, doc: str) -> list[str]:
        """Other documents sharing a counterparty reference with `doc`, in document order."""
        if self._docs_by_ref is None:
            index: dict[str, list[str]] = defaultdict(list)
            for other in self.by_doc:
                for ref in self._doc_refs(other):
                    index[ref].append(other)
            self._docs_by_ref = index
        found = {other for ref in self._doc_refs(doc) for other in self._docs_by_ref.get(ref, ())}
        found.discard(doc)
        return sorted(found, key=self._doc_pos.__getitem__)

    def doc_entry(self, doc: str) -> str | None:
        """The ledger entry a document is about: a field naming one entry; else its only requested entry;
        else the entry named by another document with the same reference (counterparty)."""
        named = self._named_entry(doc)
        if named:
            return named
        entries = self.doc_entries(doc)
        if len(entries) == 1:
            return entries[0]
        for other in self._docs_sharing_refs(doc):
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
        """The person a statement or message is addressed to: its counterparty when that is a person; otherwise
        the `received_message` fact of the same message (the reader sometimes puts the subject's party there)."""
        pid = ref_id(fact.counterparty or "")
        if pid and self.person_name(pid):
            return pid
        matches = self.name_matches(fact.counterparty)
        if len(matches) == 1:
            return matches[0]
        message = fact.locator.replace(" body", "")
        for f in self.doc_facts(fact.document_id):
            if f.kind == "received_message" and f.locator == message and self.resolve(f):
                return self.resolve(f)
        return None

    def reply_window(self) -> float:
        """Typical days between a message and the answer to it (B writes to A after A wrote to B, same document),
        over all correspondence held; with fewer than five such pairs, two weeks."""
        def build():
            gaps = []
            for doc in self.by_doc:
                dated = [(d, f) for f in self.doc_facts(doc) if f.kind == "statement" and (d := fact_date(f))]
                rows = [(d, self.resolve(f), self._addressee(f))
                        for d, f in sorted(dated, key=lambda r: (r[0], r[1].locator, r[1].fact_id))]
                for (d1, a1, b1), (d2, a2, b2) in zip(rows, rows[1:]):
                    if a1 and b1 and a2 == b1 and b2 == a1:
                        gaps.append((d2 - d1).days)
            return float(sorted(gaps)[len(gaps) // 2]) if len(gaps) >= 5 else 14.0
        return self._cached("reply_window", build)

    def told_about_claim(self, pid: str, claim_doc: str, ref: str | None, claimed=None, total=None
                         ) -> list[tuple[Fact, Fact]]:
        """(tell, reply) pairs showing the claimant knew: a message TO the claimant that states, in its verbatim
        text, a difference between the receipt and the claim for this claim (a discrepancy phrase with the words
        receipt and amount/claim, not negated; or both figures), followed by the claimant maintaining the claim:
        the claimant's next message to that sender in the same document, before the sender writes again, within
        the typical reply time, that reasserts the amounts or refuses a correction. An approval note or a negated
        sentence is not a tell. When in doubt, no pair."""
        entries = set(self.doc_entries(claim_doc))
        shape = re.sub(r"\d", "0", ref) if ref else None
        figures = {f"{a:.2f}" for a in (claimed, total) if a is not None}
        statements = self.by_kind.get("statement", [])
        pairs = []
        for f in statements:
            teller, day, text = self.resolve(f), fact_date(f), (f.quote or "")
            if not teller or teller == pid or self._addressee(f) != pid or day is None:
                continue
            stated = (DISCREPANCY.search(text) and RECEIPT_WORD.search(text) and CLAIM_OBJECT.search(text))
            both = len(figures) == 2 and all(re.search(rf"(?<![\d.]){re.escape(x)}(?![\d])", text) for x in figures)
            if not (stated or both) or NEGATED_DISCREPANCY.search(text) or APPROVAL_NOTE.search(text):
                continue
            refs = {t for t in re.findall(r"\b[A-Z]{1,5}-\d+\b", text) if shape and re.sub(r"\d", "0", t) == shape}
            if (refs and ref not in refs) or not (set(f.entry_ids) & entries or (ref and ref in text)):
                continue
            again = [d for g in statements if g.document_id == f.document_id and self.resolve(g) == teller
                     and self._addressee(g) == pid and (d := fact_date(g)) and d > day]
            cutoff = min(again, default=None)
            answers = sorted((g for g in statements if g.document_id == f.document_id and self.resolve(g) == pid
                              and self._addressee(g) == teller and (d := fact_date(g)) and d >= day
                              and (cutoff is None or d < cutoff)), key=lambda g: (fact_date(g), g.locator))
            if not answers:
                continue
            reply = answers[0]
            reply_text = reply.quote or ""
            # maintaining = reasserting the amounts or refusing a correction; a document, a question or an
            # acknowledgement is not; when in doubt, no knowledge
            maintains = (MAINTAIN.search(reply_text) and "?" not in reply_text and not SUPPLYING.search(reply_text)
                         and not CONCESSION.search(reply_text))
            if (fact_date(reply) - day).days <= self.reply_window() and maintains:
                pairs.append((f, reply))
        return pairs

    def said(self, pid: str, topic, docs: set[str] = frozenset(), refs: set[str] = frozenset()) -> list[Fact]:
        """Statements by this person about the topic, in correspondence tied to the given documents (sharing an
        entry with them) or naming one of the references; matched on the verbatim quote and the summary."""
        entries = {e for d in docs for e in self.doc_entries(d)}
        found = []
        for f in self.by_kind.get("statement", []):
            text = f"{f.quote} {f.value}"
            tied = bool(set(f.entry_ids) & entries) or any(r and r in text for r in refs)
            if self.resolve(f) == pid and tied and about(text, topic):
                found.append(f)
        return found

    def mismatch(self, check: str, facts: list[Fact], description: str, severity: Severity,
                 innocent: list[str], *, persons: list[tuple[str, str]] = (), context: list[tuple[str, str]] = (),
                 names: list[str] = (), counterparties: list[str] = (), entries: list[str] = (),
                 doc_context: bool = True, auto_persons: bool = True, context_facts: list[Fact] = (),
                 person_components: dict[str, dict] | None = None, scheme_entries: list[str] | None = None
                 ) -> Mismatch:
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
        context_entries: list[str] = []
        if scheme_entries is not None:  # only the scheme's entries; the rest is context
            scheme = list(dict.fromkeys(e for e in scheme_entries if e))
            context_entries = [e for e in entry_ids if e not in scheme]
            entry_ids = dict.fromkeys(scheme)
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
        components = {pid: {"contradiction": round(severity.contradiction, 3), "benefit": False, "knowledge": False,
                            "explained": severity.explained} for pid in roles}
        for pid, values in (person_components or {}).items():
            if pid in components:
                components[pid].update(values)
        for values in components.values():
            if severity.explained:  # explained (repaid, approved, timely): no one benefits or knew, per person
                values.update(benefit=False, knowledge=False, explained=True)
        # the mismatch-level components agree with the people: benefit or knowledge only when someone has it
        severity.benefit = any(v["benefit"] for v in components.values())
        severity.knowledge = any(v["knowledge"] for v in components.values())
        return Mismatch(
            check=check, entry_ids=list(entry_ids), context_entry_ids=context_entries, document_ids=docs,
            document_kinds=list(dict.fromkeys(self.doc_kind(d) for d in docs)), fact_ids=fact_ids,
            persons=list(roles), person_roles=roles, context_persons=list(context_roles), context_roles=context_roles,
            names=list(dict.fromkeys(n for n in names if n)),
            counterparties=list(dict.fromkeys(c for c in counterparties if c)),
            description=description, innocent_checks=list(dict.fromkeys(innocent)),
            severity_hint=severity.score(), severity_components=severity.components(), person_components=components,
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
                    if f.kind == "party" and f.subject_name and "signatory_for" not in f.details:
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
                    if not f.subject_name:
                        continue
                    if f.counterparty in self.known_accounts() and not self.is_payment_doc(f.document_id):
                        address = next((g for g in self.doc_facts(f.document_id)
                                        if g.kind == "address" and g.counterparty == f.counterparty and g.value), None)
                        # placeholder text (no capital letter, e.g. "see payment file") is kept, flagged as not a name
                        placeholder = not re.search(r"[A-Z]", f.subject_name)
                        found.append(Holder(f.counterparty, f.subject_name, None if placeholder else self.resolve(f),
                                            f, address, placeholder))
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
                days = [d for v in row[0].details.values() if (d := to_date(v, doc))]
                day = min(days) if days else None
                if (new, day) in seen:
                    continue
                seen.add((new, day))
                record = next((f.person_id for f in row if f.person_id), None) or row[0].counterparty
                found.append(Change(record, new, old, day, None, None, None, row))
        return found
