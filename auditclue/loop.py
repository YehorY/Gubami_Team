"""The investigation loop: every stage chained, one metered request per step.

`prepare()` computes everything that costs nothing: the database (ingested only if missing), the people
graph, ledger leads, facts from documents already held, cross-checks and case files. `step()` then asks the
selector for one entry, requests it through the PBC gateway (the only metered call), reads the new
documents, re-runs the cross-checks, rebuilds the case files and logs what changed to
`data/<dataset>/state/steps.jsonl`. `run()` repeats until the selector stops, the unit cap is reached or
`max_steps` is done. Nothing here ever calls the accuse endpoint.

Caching: ledger leads are computed once in `prepare()`; the reader keeps one cache file per document, so a
step reads only new documents; ledger preparers/approvers are queried once per entry. Cross-check findings
reach the selector through the case files (each mismatch attaches to a hypothesis or becomes its own).
"""

import inspect
import json
import time
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from auditclue.cases import CaseFile, build_cases, group_leads, load_entry_people, load_pbc_log
from auditclue.config import Settings, case_dir
from auditclue.models import Lead
from auditclue.people import PeopleGraph
from auditclue.selector import Choice, Strategy, next_request, ranking, subject_key, why_stopped

STEPS_LOG = "steps.jsonl"
RANKING_TOP = 10


class StepResult(BaseModel):
    step: int
    choice: dict
    documents: list[dict] = Field(default_factory=list)
    new_facts: int = 0
    mismatches_added: list[dict] = Field(default_factory=list)
    ranking_before: list[dict] = Field(default_factory=list)
    ranking_after: list[dict] = Field(default_factory=list)
    status_changes: list[dict] = Field(default_factory=list)
    units_used: int = 0
    timing: dict[str, float] = Field(default_factory=dict)
    dry_run: bool = False
    at: str = ""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _doc_kind(filename: str) -> str:
    stem = Path(filename).stem
    return stem.split("-", 1)[0] if "-" in stem else stem


class Investigation:
    """One dataset's investigation. `unit_cap` is the gateway's lifetime ceiling for the dataset."""

    def __init__(self, dataset: str, settings: Settings, *, unit_cap: int, strategy: Strategy = "utility",
                 llm=None, dry_run: bool = False, allow_final: bool = False, seed: int = 0, db=None,
                 transport=None, extra_leads: list[Lead] | None = None):
        from auditclue.pbc import PbcGateway

        if dataset == "final" and not allow_final and not dry_run:
            raise PermissionError("dataset final needs allow_final (a dry run may prepare it without)")
        self.dataset, self.settings, self.strategy, self.seed = dataset, settings, strategy, seed
        self.llm, self.dry_run = llm, dry_run
        self.gateway = PbcGateway(dataset, settings, unit_cap=unit_cap, dry_run=dry_run, allow_final=allow_final,
                                  transport=transport)
        self.db = db
        self._own_db = db is None
        self.extra_leads = list(extra_leads or [])
        self.people: PeopleGraph | None = None
        self.leads: list[Lead] = []
        self.lead_notes: list[str] = []
        self.facts: list = []
        self.mismatches: list = []
        self.cases: list[CaseFile] = []
        self.entry_people: dict = {}
        self.ledger_rows: list[dict] | None = None
        self.prepared = False
        self.timing: dict[str, float] = {}
        self.stop_reason = ""
        self._dry_held: set[str] = set()
        self.state_dir = case_dir(dataset) / "state"
        self.steps_path = self.state_dir / STEPS_LOG

    # ------------------------------------------------------------ helpers

    @contextmanager
    def _timed(self, timing: dict, name: str):
        start = time.perf_counter()
        try:
            yield
        finally:
            timing[name] = round(timing.get(name, 0.0) + time.perf_counter() - start, 3)

    def _open_db(self):
        from auditclue.ingest import ingest, open_db
        from auditclue.people import table_columns

        db = open_db(self.dataset)
        if "entries" in table_columns(db):
            return db
        db.close()
        ingest(self.dataset)  # the database is missing: build it (ingest drops and reloads every table)
        return open_db(self.dataset)

    def close(self) -> None:
        if self._own_db and self.db is not None:
            self.db.close()
            self.db = None

    def _read(self) -> list:
        from auditclue.reader import read_all

        return read_all(self.dataset, self.people, self.llm)

    def _crosscheck(self) -> list:
        from auditclue.crosschecks import run_crosschecks

        return run_crosschecks(self.facts, self.db, self.people)

    def _build(self) -> list[CaseFile]:
        received, unavailable = load_pbc_log(self.state_dir / "pbc.jsonl")
        entries = {e for lead in self.leads for e in lead.entry_ids}
        entries |= {e for m in self.mismatches for e in getattr(m, "entry_ids", [])}
        missing = sorted(entries - set(self.entry_people))
        if missing:
            self.entry_people.update(load_entry_people(self.db, missing))
        extra = {}
        if "ledger_rows" in inspect.signature(build_cases).parameters:  # newer case builders read repayments
            if self.ledger_rows is None:
                from auditclue import cases as cases_module

                loader = getattr(cases_module, "load_ledger_rows", None)
                self.ledger_rows = loader(self.db) if loader else []
            extra["ledger_rows"] = self.ledger_rows
        return build_cases(self.leads, self.facts, self.people, mismatches=self.mismatches, received=received,
                           entry_people=self.entry_people, unavailable=unavailable, **extra)

    def held_kinds(self) -> dict[str, set[str]]:
        """Subject key -> document kinds held about it (see `auditclue.selector.subject_key`)."""
        kind_of = {f.document_id: f.doc_kind for f in self.facts}
        by_entry: dict[str, set[str]] = {}
        for record in self.gateway.log():
            for raw in record.get("documents") or []:
                kind = kind_of.get(raw.get("document_id")) or _doc_kind(raw.get("filename", ""))
                for e in record.get("entry_ids") or []:
                    by_entry.setdefault(e, set()).add(kind)
        out: dict[str, set[str]] = {}
        hyps = {c.hypothesis_id: c.hypothesis for c in self.cases}
        for h in group_leads(self.leads, self.people):
            hyps.setdefault(h.hypothesis_id, h)
        for h in hyps.values():
            kinds = set().union(*(by_entry.get(e, set()) for e in h.entry_ids)) if h.entry_ids else set()
            if kinds:
                out.setdefault(subject_key(h), set()).update(kinds)
        for f in self.facts:  # a document about one employee (its own Person ID row) is part of their file
            if f.kind == "field" and (f.label or "").strip().lower() == "person id" and f.value:
                out.setdefault(f"person:{f.value.strip()}", set()).add(f.doc_kind)
        return out

    def _held(self):
        inv = self

        class Held:
            def held(self, entry_id: str) -> bool:
                return entry_id in inv._dry_held or inv.gateway.held(entry_id)

        return Held()

    def _rank(self) -> list[dict]:
        return ranking(self.leads, self.cases, self._held(), top=RANKING_TOP, held_kinds=self.held_kinds())

    def _statuses(self) -> dict[tuple[str, str], CaseFile]:
        return {(c.person_id, c.hypothesis_id): c for c in self.cases}

    # ------------------------------------------------------------ stages

    def prepare(self) -> dict[str, float]:
        """Everything computable without spending. Returns the time per stage in seconds."""
        from auditclue.leads import run_all

        timing: dict[str, float] = {}
        with self._timed(timing, "db"):
            if self.db is None:
                self.db = self._open_db()
        with self._timed(timing, "people"):
            self.people = PeopleGraph.load(self.db)
        with self._timed(timing, "leads"):
            self.leads, self.lead_notes = run_all(self.db, self.people)
            self.leads += self.extra_leads
        with self._timed(timing, "read"):
            self.facts = self._read()
        with self._timed(timing, "crosschecks"):
            self.mismatches = self._crosscheck()
        with self._timed(timing, "cases"):
            self.cases = self._build()
        self.prepared = True
        self.timing = timing
        return timing

    def next_choice(self) -> Choice | None:
        if not self.prepared:
            self.prepare()
        choice = next_request(self.leads, self.cases, self._held(), strategy=self.strategy, seed=self.seed,
                              held_kinds=self.held_kinds())
        if choice is None:
            self.stop_reason = why_stopped(self.leads, self.cases, self._held(), held_kinds=self.held_kinds())
        return choice

    def step(self) -> StepResult | None:
        """One selector choice -> request -> read -> cross-checks -> cases -> diff. None when stopped."""
        from auditclue.pbc import UnitCapExceeded

        if not self.prepared:
            self.prepare()
        timing: dict[str, float] = {}
        with self._timed(timing, "select"):
            choice = self.next_choice()
            before_rank = self._rank() if choice is not None else []
        if choice is None:
            return None
        number = self._next_step_number()
        if self.dry_run:
            self._dry_held.add(choice.entry_id)
            try:
                self.gateway.request([choice.entry_id])
            except UnitCapExceeded as exc:
                self.stop_reason = f"unit cap: {exc}"
                return None
            return StepResult(step=number, choice=self._choice_dict(choice), ranking_before=before_rank,
                              units_used=self.gateway.units_used(), timing=timing, dry_run=True, at=_now())
        before = self._statuses()
        known_docs = {f.document_id for f in self.facts}
        known_facts = {f.fact_id for f in self.facts}
        known_mismatches = {(m.check, m.description) for m in self.mismatches}
        with self._timed(timing, "request"):
            try:
                documents = self.gateway.request([choice.entry_id])
            except UnitCapExceeded as exc:
                self.stop_reason = f"unit cap: {exc}"
                return None
        with self._timed(timing, "read"):
            self.facts = self._read()
        sources: dict[str, set[str]] = {}
        for f in self.facts:
            sources.setdefault(f.document_id, set()).add(f.source)
        names = {frozenset({"parser"}): "parser", frozenset({"llm"}): "llm", frozenset({"parser", "llm"}): "parser+llm"}
        kind_of = {f.document_id: f.doc_kind for f in self.facts}
        docs = [{"document_id": d.document_id, "kind": kind_of.get(d.document_id) or _doc_kind(d.filename),
                 "filename": d.filename, "new": d.document_id not in known_docs,
                 "parsed_by": names.get(frozenset(sources.get(d.document_id, set())), "none")}
                for d in documents]
        with self._timed(timing, "crosschecks"):
            self.mismatches = self._crosscheck()
        with self._timed(timing, "cases"):
            self.cases = self._build()
        after = self._statuses()
        changes = []
        for key, case in after.items():
            old = before.get(key)
            old_status = old.status if old else "new"
            if old_status != case.status:
                changes.append({"person_id": case.person_id, "person": case.person_name,
                                "hypothesis_id": case.hypothesis_id, "scheme": case.hypothesis.scheme,
                                "from": old_status, "to": case.status, "why": self._why(case)})
        for key, old in before.items():
            if key not in after:
                changes.append({"person_id": old.person_id, "person": old.person_name, "hypothesis_id": old.hypothesis_id,
                                "scheme": old.hypothesis.scheme, "from": old.status, "to": "gone",
                                "why": "the hypothesis no longer exists after the new documents"})
        with self._timed(timing, "rank"):
            after_rank = self._rank()
        added = [{"check": m.check, "description": m.description, "entry_ids": list(m.entry_ids),
                  "persons": list(getattr(m, "persons", []))}
                 for m in self.mismatches if (m.check, m.description) not in known_mismatches]
        result = StepResult(step=number, choice=self._choice_dict(choice), documents=docs,
                            new_facts=len({f.fact_id for f in self.facts} - known_facts), mismatches_added=added,
                            ranking_before=before_rank, ranking_after=after_rank, status_changes=changes,
                            units_used=self.gateway.units_used(), timing=timing, at=_now())
        self._log_step(result)
        return result

    def run(self, max_steps: int | None = None, on_step=None) -> list[StepResult]:
        """Steps until the selector stops, the unit cap is reached or `max_steps` are done."""
        results = []
        while max_steps is None or len(results) < max_steps:
            result = self.step()
            if result is None:
                break
            results.append(result)
            if on_step is not None:
                on_step(result)
        if max_steps is not None and len(results) >= max_steps and not self.stop_reason:
            self.stop_reason = f"max steps ({max_steps}) done"
        return results

    def state(self) -> dict:
        statuses = Counter(c.status for c in self.cases)
        return {"dataset": self.dataset, "units_used": self.gateway.units_used(), "unit_cap": self.gateway.unit_cap,
                "leads": len(self.leads), "facts": len(self.facts), "mismatches": len(self.mismatches),
                "cases": len(self.cases), "statuses": dict(statuses),
                "ready": [{"person_id": c.person_id, "person": c.person_name, "hypothesis_id": c.hypothesis_id,
                           "scheme": c.hypothesis.scheme} for c in self.cases if c.status == "ready"],
                "steps_logged": self._next_step_number() - 1, "stop_reason": self.stop_reason,
                "timing": self.timing}

    # ------------------------------------------------------------ log

    def _why(self, case: CaseFile) -> str:
        if case.status == "ready":
            names = ", ".join(sorted({c.name.replace("_", " ") for c in case.components}))
            return f"all three shown in held documents ({names})"
        if case.status == "cleared" and case.not_to_blame:
            return case.not_to_blame
        return case.reasons[0] if case.reasons else (case.gaps[0] if case.gaps else case.status)

    @staticmethod
    def _choice_dict(choice: Choice) -> dict:
        return {"entry_id": choice.entry_id, "hypothesis_id": choice.hypothesis_id, "lead_ids": choice.lead_ids,
                "reason": choice.reason, "score": choice.score,
                "expected_document_kinds": choice.expected_document_kinds, "finishing": choice.finishing}

    def _next_step_number(self) -> int:
        if not self.steps_path.exists():
            return 1
        count = 0
        for line in self.steps_path.read_text(encoding="utf-8").splitlines():
            try:
                count = max(count, int(json.loads(line).get("step", 0)))
            except (ValueError, AttributeError):
                continue
        return count + 1

    def _log_step(self, result: StepResult) -> None:
        self.steps_path.parent.mkdir(parents=True, exist_ok=True)
        with self.steps_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(result.model_dump(mode="json"), ensure_ascii=False) + "\n")
