"""The investigation loop: every stage chained; each step requests a batch of entries and rebuilds once.

`prepare()` computes everything that costs nothing: the database (ingested only if missing), the people
graph, ledger leads, facts from documents already held, cross-checks and case files. `step()` then asks the
selector for one entry, requests it through the PBC gateway (the only metered call), reads the new
documents, re-runs the cross-checks, rebuilds the case files and logs what changed to
`data/<dataset>/state/steps.jsonl`. `run()` repeats until the selector stops, the unit cap is reached or
`max_steps` is done, or after `dry_batches` consecutive batches without progress (no existing case changed
status, no new mismatch of severity MISMATCH_PROGRESS or more, no established fact linking a person to a
hypothesis they were not yet linked to): that stop ("no progress", or "downloads pending" while paid documents
are not on disk) is logged in steps.jsonl with the counts, and a later `run()` may continue (a human decision).
ALL_REFUSED_BATCHES consecutive batches whose every entry was refused stop the run as "all refused". Nothing here ever calls the accuse endpoint.

Paid work is never lost: listed documents missing on disk are downloaded (free) before every step and in
`prepare()`, and an entry counts as held only when its documents are on disk; an intent line goes to
steps.jsonl before any request and a completion line after, and an intent without completion is finished on
restart without a new request; an entry the API refuses (unknown, too broad, no evidence) is recorded in
state/refused.jsonl and never chosen again.

Caching: ledger leads are computed once in `prepare()`; the reader keeps one cache file per document, so a
step reads only new documents; ledger preparers/approvers are queried once per entry. Cross-check findings
reach the selector through the case files (each mismatch attaches to a hypothesis or becomes its own).
"""

import inspect
import json
import re
import time
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from auditclue import cases as _cases_module
from auditclue.cases import CaseFile, build_cases, group_leads, load_entry_people, load_pbc_log
from auditclue.config import Settings, case_dir
from auditclue.models import Lead
from auditclue.people import PeopleGraph
from auditclue.roles import established, resolved
from auditclue.selector import Choice, Signals, Strategy, batch as select_batch, ranking, subject_key, why_stopped
from auditclue.selector import BREAKER_UNITS, batch_ranked, breaker_state, choice_breaker_key, unit_productive
from auditclue.selector import _link_gap, choice_pair

STEPS_LOG = "steps.jsonl"
REFUSED_LOG = "refused.jsonl"
RANKING_TOP = 10
DRY_BATCHES = 3  # consecutive batches without progress before run() stops (0 disables)
ALL_REFUSED_BATCHES = 2  # consecutive batches whose every entry was refused before run() stops
MISMATCH_PROGRESS = 0.3  # a new mismatch at least this severe is progress
# automatic budgets of the tiers that spend when the reasons above run out (task 39, training suite: companies with few
# leads left 70-100% of the units unspent): up to two coverage picks per ledger stratum found (at most AUTO_COVER_MAX)
# and one look at every finder's best lead T2 does not take (task 51: at least AUTO_REST, at most a tenth of the unit
# cap). They are served after T1-T3 and the explicit sweep, T5 (a signal) before T_COVER (a blind look); an explicit
# `cover_budget` / `rest_budget` is authoritative (0 turns a tier off).
AUTO_COVER_PER_STRATUM = 2
AUTO_COVER_MAX = 12
AUTO_REST = 5
AUTO_REST_CAP_SHARE = 0.1
# task 51: T1 requests of one finder pair over the run, at most max(BREAKER_UNITS, T1_PAIR_BATCHES * batch)
T1_PAIR_BATCHES = 2
BLIND_TIERS = ("T4", "T5", "T_COVER")  # budgeted looks without a case reason: a dry batch of only these is not counted


class StepResult(BaseModel):
    step: int
    choice: dict
    choices: list[dict] = Field(default_factory=list)
    requested: list[str] = Field(default_factory=list)
    problems: dict[str, str] = Field(default_factory=dict)
    download_errors: dict[str, str] = Field(default_factory=dict)
    units_before: int = 0
    meta: dict = Field(default_factory=dict)
    documents: list[dict] = Field(default_factory=list)
    new_facts: int = 0
    mismatches_added: list[dict] = Field(default_factory=list)
    ranking_before: list[dict] = Field(default_factory=list)
    ranking_after: list[dict] = Field(default_factory=list)
    status_changes: list[dict] = Field(default_factory=list)
    units_used: int = 0
    timing: dict[str, float] = Field(default_factory=dict)
    progress: dict[str, int] = Field(default_factory=dict)  # status_changes, mismatches_added, person_links_added
    unit_outcomes: list[dict] = Field(default_factory=list)  # task 39: {entry_id, key, productive} per requested unit
    probe: bool = False  # task 39: this batch was the probe batch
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
                 transport=None, extra_leads: list[Lead] | None = None, batch: int = 1,
                 export_dir: Path | None = None, dry_batches: int = DRY_BATCHES, sweep_budget: int = 0,
                 prune_cases: bool = True, cover_budget: int | None = None, probe: bool = False,
                 rest_budget: int | None = None,
                 breaker_units: int = BREAKER_UNITS):
        from auditclue.pbc import PbcGateway

        if dataset == "final" and not allow_final and not dry_run:
            raise PermissionError("dataset final needs allow_final (a dry run may prepare it without)")
        self.dataset, self.settings, self.strategy, self.seed = dataset, settings, strategy, seed
        self.llm, self.dry_run, self.batch = llm, dry_run, max(1, batch)
        self.dry_batches = max(0, int(dry_batches))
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
        self._missing: dict[str, list[str]] = {}  # held entry -> documents listed but not on disk
        self.state_dir = case_dir(dataset) / "state"
        self.steps_path = self.state_dir / STEPS_LOG
        self.refused_path = self.state_dir / REFUSED_LOG
        self.refused: dict[str, str] = self._load_refused()
        self.parked: dict[str, int] = self._load_parked()  # case gap key -> requests made for it
        self.notes: list[str] = []
        self.motives: list = []
        self.motive_links: list = []
        self._person_entries: dict[str, list[str]] = {}
        self.export_dir = Path(export_dir) if export_dir is not None else None  # run directory for the API server
        self.prune_cases = prune_cases
        self.case_notes: list[str] = []
        self.sweep_budget = max(0, int(sweep_budget))  # payee-sweep requests allowed over the dataset's life (T4)
        self.sweep_used = self._load_sweep_used()
        self.entry_flags: list[dict] = []  # per-entry flags a finder raises without a lead (task 21)
        self.sweep: list[dict] = []  # unregistered payees that are no lead (`sweep_candidates`)
        self.entry_family: dict[str, str] = {}
        self.entry_date: dict[str, str] = {}
        # task 39: coverage tier, reversal netting, circuit breakers, probe
        # T_COVER and T5 requests allowed over the dataset's life; None = automatic (task 39: AUTO_* below, set once the
        # strata are known), 0 = off
        self._cover_auto = cover_budget is None
        self.cover_budget = 0 if cover_budget is None else max(0, int(cover_budget))
        self.cover_used = self._load_tier_used("T_COVER")
        self._rest_auto = rest_budget is None
        self.rest_budget = AUTO_REST if rest_budget is None else max(0, int(rest_budget))
        self.rest_used = self._load_tier_used("T5")
        self.cover_strata: list[dict] = []
        self.cover_notes: list[str] = []
        self.reversed: dict[str, str] = {}
        self.companions: dict[str, list[str]] = {}
        self.probe = probe
        self._probing = False
        self._last_rank: list[dict] = []
        self.breaker_units = int(breaker_units)
        self.after_export = None  # task 56: called after every successful export (the read-only views)
        self.approvals_path: Path | None = None  # task 56: the run's approvals file (default: <export_dir>/approvals.jsonl)
        self.on_phase = None  # task 64: called with the phase name (the heartbeat in state/loop.json)

    def _phase(self, name: str) -> None:
        if self.on_phase is not None:
            try:
                self.on_phase(name)
            except Exception:  # noqa: BLE001 - a heartbeat is never a reason to lose a step
                pass

    # ------------------------------------------------------------ helpers

    def export(self) -> None:
        """Write the run directory (`auditclue.adapter`) when `export_dir` is set; a failure is a note, never a
        reason to lose a step."""
        if self.export_dir is None:
            return
        try:
            from auditclue.adapter import export

            result = export(self, self.export_dir)
            self.notes.append(f"export: {result.events_appended} events, {result.seconds:.1f}s")
            if self.after_export is not None:
                self.after_export()
        except Exception as exc:  # noqa: BLE001 - the paid work is logged already; the export can be rerun
            self.notes.append(f"export failed: {type(exc).__name__}: {str(exc)[:300]}")
            print(f"export failed (run `python -m auditclue.run export {self.dataset}` again): "
                  f"{type(exc).__name__}: {str(exc)[:300]}", file=__import__("sys").stderr)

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

        return read_all(self.dataset, self.people, self.llm, llm_workers=getattr(self.settings, "llm_workers", None),
                        llm_max_attempts=getattr(self.settings, "llm_max_attempts", None))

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
        if "ledger_rows" in inspect.signature(_cases_module.build_cases).parameters:  # newer case builders read repayments
            if self.ledger_rows is None:
                from auditclue import cases as cases_module

                loader = getattr(cases_module, "load_ledger_rows", None)
                self.ledger_rows = loader(self.db) if loader else []
            extra["ledger_rows"] = self.ledger_rows
        params = inspect.signature(_cases_module.build_cases).parameters
        if "motives" in params:
            extra["motives"] = self.motives
        if "motive_links" in params:
            extra["motive_links"] = self.motive_links
        if "prune" in params:  # task 21: no empty open files for weak hypotheses (speed); the count is a note
            self.case_notes = []
            extra["prune"], extra["notes"] = self.prune_cases, self.case_notes
        return build_cases(self.leads, self.facts, self.people, mismatches=self.mismatches, received=received,
                           entry_people=self.entry_people, unavailable=unavailable, **extra)

    def _load_motives(self) -> None:
        """Motives from the free records and held documents, linked to the leads; a failure is a note only."""
        try:
            from auditclue import motives as motives_module

            self.motives, notes = motives_module.case_motives(self.db, case_dir(self.dataset))
            self.motive_links, more = motives_module.link_leads(self.leads, self.motives, self.db)
            self.notes += [f"motives: {n}" for n in [*notes, *more]]
        except Exception as exc:  # noqa: BLE001 - the case files stand without motives
            self.motives, self.motive_links = [], []
            self.notes.append(f"motives: not loaded ({type(exc).__name__}: {str(exc)[:200]})")

    def _reload_motives(self, new_documents: list[dict]) -> bool:
        """Task 39: motives arrive as documents too (an incentive or target statement): after a batch that brought a
        statement-like document, motives are read again and the new ones linked to the leads (the ones linked before
        are not linked twice), so a person tied to a target is seen in the same run. True when any was added."""
        try:
            from auditclue import motives as motives_module

            if not any(motives_module.STATEMENT_FILE.search(str(d.get("filename") or "") + " " + str(d.get("kind")))
                       for d in new_documents):
                return False
            found, notes = motives_module.case_motives(self.db, case_dir(self.dataset))
            known = {m.motive_id for m in self.motives}
            fresh = [m for m in found if m.motive_id not in known]
            if not fresh:
                return False
            links, more = motives_module.link_leads(self.leads, fresh, self.db)
            self.motives += fresh
            self.motive_links += links
            self.notes += [f"motives: {n}" for n in [*notes, *more]]
            return True
        except Exception as exc:  # noqa: BLE001 - the case files stand without the new motives
            self.notes.append(f"motives: not reloaded ({type(exc).__name__}: {str(exc)[:200]})")
            return False

    def person_entries(self, person_id: str) -> list[str]:
        """A person's own ledger entries (their pay and claims name their employee number), newest first: what
        returns their personnel file. Free (the ledger)."""
        if person_id not in self._person_entries:
            from auditclue.accuse import DbLedger

            person = self.people.by_id(person_id) if self.people else None
            rows = DbLedger(self.db).naming(person.employee_no) if person and person.employee_no else []
            rows.sort(key=lambda r: (str(r.get("posting_date", "")), r["entry_number"]), reverse=True)
            self._person_entries[person_id] = [r["entry_number"] for r in rows if r["entry_number"] not in self.refused]
        return self._person_entries[person_id]

    def _load_sweep_used(self) -> int:
        """Payee-sweep (T4) requests made so far, from the step log."""
        used = 0
        for row in self._log_lines():
            if row.get("type", "step") != "step":
                continue
            requested = set(row.get("requested") or [])
            used += sum(1 for c in row.get("choices") or [] if c.get("tier") == "T4" and c.get("entry_id") in requested)
        return used

    def _load_tier_used(self, tier: str) -> int:
        """Requests of one tier made so far, from the step log (task 39: T_COVER)."""
        used = 0
        for row in self._log_lines():
            if row.get("type", "step") != "step":
                continue
            requested = set(row.get("requested") or [])
            used += sum(1 for c in row.get("choices") or [] if c.get("tier") == tier and c.get("entry_id") in requested)
        return used

    def _load_coverage(self) -> None:
        """Task 39: the ledger strata for T_COVER and the clean reversal pairs (`auditclue.cover`); a failure is a
        note (the tiers then work without coverage or netting)."""
        try:
            from auditclue import cover

            found = cover.coverage_inputs(self.db, self.people)
            self.cover_strata, self.reversed = found["strata"], found["reversed"]
            if self._cover_auto:
                self.cover_budget = min(AUTO_COVER_MAX, AUTO_COVER_PER_STRATUM * len(self.cover_strata))
            self._auto_rest()
            entries = sorted({e for lead in self.leads for e in lead.entry_ids})
            self.companions = cover.companions(self.db, entries)
            self.cover_notes = list(found["notes"]) + [
                f"{len(found['reversed'])} entries cleanly reversed are not requested by T2/T_COVER; "
                f"{len(found['kept'])} profit-raising reversal(s) across a period end kept (cut-off)"]
        except Exception as exc:  # noqa: BLE001
            self.cover_strata, self.reversed = [], {}
            self.notes.append(f"selector: coverage strata not loaded ({type(exc).__name__}: {str(exc)[:160]})")

    def _auto_rest(self) -> None:
        """Task 51: the automatic T5 budget is one look at every finder that has a lead T2 does not take, at least
        AUTO_REST and at most AUTO_REST_CAP_SHARE of the unit cap (never below AUTO_REST)."""
        if not self._rest_auto:
            return
        from auditclue.cases import ledger_finder, strong_leads

        strong = strong_leads(self.leads)
        finders = {lead.pattern for lead in self.leads if ledger_finder(lead.pattern) and lead.lead_id not in strong}
        cap = int(AUTO_REST_CAP_SHARE * self.gateway.unit_cap) if self.gateway.unit_cap else len(finders)
        self.rest_budget = max(AUTO_REST, min(len(finders), cap))

    def pair_cap(self) -> int:
        return max(BREAKER_UNITS, T1_PAIR_BATCHES * self.batch)

    def pair_used(self) -> dict[str, int]:
        """T1 requests per finder pair so far, from the step log (task 51)."""
        used: dict[str, int] = {}
        for row in self._log_lines():
            if row.get("type", "step") != "step":
                continue
            requested = set(row.get("requested") or [])
            for c in row.get("choices") or []:
                if c.get("tier") == "T1" and c.get("entry_id") in requested:
                    used[choice_pair(c)] = used.get(choice_pair(c), 0) + 1
        return used

    def reload_counts(self) -> None:
        """Budgets used and gap requests, again from the step log (after `finish_open_steps` wrote the steps a crash
        left open; review neon 5 / carbon 5)."""
        self.parked = self._load_parked()
        self.sweep_used = self._load_sweep_used()
        self.cover_used = self._load_tier_used("T_COVER")
        self.rest_used = self._load_tier_used("T5")

    def unit_events(self) -> list[dict]:
        """Task 39: per requested unit {key, productive, entry_id} in order, and {unpause: key} lines."""
        out = []
        for row in self._log_lines():
            if row.get("type") == "unpause":
                out.append({"unpause": row.get("key")})
            elif row.get("type", "step") == "step":
                out += [dict(u) for u in row.get("unit_outcomes") or []]
        return out

    def paused(self) -> dict[str, str]:
        return breaker_state(self.unit_events(), self.breaker_units, credited=self._credited())

    def _credited(self) -> set[str]:
        """Task 51: requested entries whose documents a case's components or roles cite now (a unit judged dry when its
        documents arrived - the first hop of a two-step link - that a later document made count)."""
        cited = {d for c in self.cases for comp in c.components for d in comp.document_ids}
        facts = {f.fact_id: f.document_id for f in self.facts}
        cited |= {facts[fid] for c in self.cases for comp in c.components for fid in comp.fact_ids if fid in facts}
        cited |= {facts[fid] for c in self.cases for r in c.roles for fid in r.fact_ids if fid in facts}
        if not cited:
            return set()
        return {e for record in self.gateway.log() for e in record.get("entry_ids") or []
                if any(d.get("document_id") in cited for d in record.get("documents") or [])}

    def unpause(self, key: str) -> None:
        """Resume a paused finder or tier (a human decision, logged)."""
        self._append_line({"type": "unpause", "key": key, "at": _now()})

    def _load_signals(self) -> None:
        """The free inputs of the selector beyond the leads: per-entry flags below a finder's lead threshold, the payee
        sweep list and each entry's ledger source and date. A failure is a note; the tiers then work on the leads."""
        from auditclue.leads import query_rows
        from auditclue.people import table_columns

        try:
            from auditclue.leads import manual_approval_band

            self.entry_flags = manual_approval_band.entry_flags(self.db, self.people)
        except Exception as exc:  # noqa: BLE001
            self.entry_flags = []
            self.notes.append(f"selector: per-entry approval flags not loaded ({type(exc).__name__}: {str(exc)[:160]})")
        try:
            from auditclue.leads.unregistered_payee import sweep_candidates

            rows = sweep_candidates(self.db, self.people)
            for row in rows:
                row["person_prepared"] = any(self.people.by_id(p) for p in row.get("preparers") or [])
            self.sweep = rows
        except Exception as exc:  # noqa: BLE001
            self.sweep = []
            self.notes.append(f"selector: payee sweep list not loaded ({type(exc).__name__}: {str(exc)[:160]})")
        try:
            columns = table_columns(self.db).get("entries", set())
            if {"entry_number", "source"} <= columns:
                date = "toString(min(posting_date))" if "posting_date" in columns else "''"
                for r in query_rows(self.db, f"SELECT entry_number, min(source) AS s, {date} AS d FROM entries "
                                             f"GROUP BY entry_number ORDER BY entry_number"):
                    self.entry_family[r["entry_number"]] = str(r["s"])
                    self.entry_date[r["entry_number"]] = str(r["d"])[:10]
        except Exception as exc:  # noqa: BLE001
            self.notes.append(f"selector: entry sources not loaded ({type(exc).__name__}: {str(exc)[:160]})")

    def family_kinds(self) -> tuple[dict[str, list[str]], list[str]]:
        """(entry family -> document kinds its entries return, families learned from documents held in this run).
        Learned: the kinds each requested entry returned, by the entry's ledger source. Otherwise what the leads whose
        request entries are of that family expect (their proving kinds)."""
        learned: dict[str, set[str]] = {}
        kind_of = {f.document_id: f.doc_kind for f in self.facts}
        for record in self.gateway.log():
            entries = record.get("entry_ids") or []
            if len(entries) != 1 or entries[0] not in self.entry_family:
                continue
            kinds = {kind_of.get(d.get("document_id")) or _doc_kind(d.get("filename", ""))
                     for d in record.get("documents") or []}
            if kinds:
                learned.setdefault(self.entry_family[entries[0]], set()).update(kinds)
        prior: dict[str, set[str]] = {}
        for lead in self.leads:
            family = self.entry_family.get(lead.request_entry_id or "")
            if family:
                prior.setdefault(family, set()).update(lead.proving_document_kinds)
        out = {f: sorted(k) for f, k in sorted(prior.items())}
        out.update({f: sorted(k) for f, k in sorted(learned.items())})
        return out, sorted(learned)

    def signals(self) -> Signals:
        kinds, learned = self.family_kinds()
        return Signals(entry_flags=self.entry_flags, sweep=self.sweep,
                       sweep_budget=max(0, self.sweep_budget - self.sweep_used), entry_family=self.entry_family,
                       entry_date=self.entry_date, family_kinds=kinds, learned_families=learned,
                       companions=self.companions,
                       cover=self.cover_strata, cover_budget=max(0, self.cover_budget - self.cover_used),
                       rest_budget=max(0, self.rest_budget - self.rest_used),
                       reversed=self.reversed, paused=self.paused(), pair_cap=self.pair_cap(),
                       pair_used=self.pair_used())

    def _load_parked(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in self._log_lines():
            if row.get("type", "step") != "step":
                continue
            requested = set(row.get("requested") or [])
            for choice in row.get("choices") or []:
                key = choice.get("gap_key")
                if key and choice.get("entry_id") in requested:
                    counts[key] = counts.get(key, 0) + 1
        return counts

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
        lead_map = {lead.lead_id: lead for lead in self.leads}
        for h in hyps.values():
            kinds = set().union(*(by_entry.get(e, set()) for e in h.entry_ids)) if h.entry_ids else set()
            if kinds:
                out.setdefault(subject_key(h, lead_map), set()).update(kinds)
        for f in self.facts:  # a document about one employee (its own Person ID row) is part of their file
            if f.kind == "field" and (f.label or "").strip().lower() == "person id" and f.value:
                out.setdefault(f"person:{f.value.strip()}", set()).add(f.doc_kind)
        if self.people is not None:  # a lead's subject "employee 123456" is that employee's file
            by_number = {p.employee_no: p.person_id for p in self.people.persons() if p.employee_no}
            for lead in self.leads:
                subject = getattr(lead, "subject", None)
                number = re.search(r"\b(\d{3,})\b", subject or "")
                pid = by_number.get(number.group(1)) if number else None
                if pid and out.get(f"person:{pid}"):
                    out.setdefault(f"subject:{subject}", set()).update(out[f"person:{pid}"])
        return out

    def _held(self):
        """What the selector treats as held: logged with every document on disk, refused by the API, or
        planned in this dry run. A charged entry whose documents are missing is offered again (re-asking it
        is answered from the log, uncharged, and retries the free download)."""
        inv = self

        class Held:
            def held(self, entry_id: str) -> bool:
                if entry_id in inv._dry_held or entry_id in inv.refused:
                    return True
                return inv.gateway.held(entry_id) and entry_id not in inv._missing

        return Held()

    # ------------------------------------------------------------ paid work is never lost

    def missing_documents(self) -> dict[str, list[str]]:
        """Held entry -> documents a charged request listed that are not on disk."""
        from auditclue.pbc import PbcGateway

        probe = PbcGateway(self.dataset, Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)  # nosec B106
        missing: dict[str, list[str]] = {}
        for entry in dict.fromkeys(e for record in probe.log() for e in record.get("entry_ids") or []):
            gone = [d.document_id for d in probe.documents_for(entry) if not d.path.exists()]
            if gone:
                missing[entry] = gone
        return missing

    def fetch_missing(self) -> dict[str, str]:
        """Download (free) every listed document that is not on disk; entry -> error for those still missing."""
        from auditclue.pbc import PbcError

        self._missing = self.missing_documents()
        errors = {}
        if self.dry_run:
            return {e: "dry run: not downloaded" for e in self._missing}
        for entry in list(self._missing):
            try:
                self.gateway.documents_for(entry)
            except PbcError as exc:
                errors[entry] = str(exc)[:200]
        self._missing = self.missing_documents()
        return errors

    def _load_refused(self) -> dict[str, str]:
        out = {}
        if self.refused_path.exists():
            for line in self.refused_path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    out[row["entry_id"]] = row.get("reason", "refused")
                except (ValueError, KeyError, TypeError):
                    continue
        return out

    def _refuse(self, entry_id: str, reason: str) -> None:
        self.refused[entry_id] = reason
        self.refused_path.parent.mkdir(parents=True, exist_ok=True)
        with self.refused_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"entry_id": entry_id, "reason": reason, "at": _now()}) + "\n")

    def _meta(self) -> dict:
        return {"dataset": self.dataset, "strategy": self.strategy, "seed": self.seed, "unit_cap": self.gateway.unit_cap,
                "sweep_budget": self.sweep_budget, "cover_budget": self.cover_budget, "rest_budget": self.rest_budget,
                "llm": self.llm is not None}

    def _log_lines(self) -> list[dict]:
        if not self.steps_path.exists():
            return []
        out = []
        for line in self.steps_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                out.append(row)
        return out

    def replay_pending(self) -> list[str]:
        """Task 51 (review neon 7 / carbon 8): a crash mid-request leaves an open intent in pbc.pending.jsonl; it is
        replayed (same key, free if it was served) before the step log closes the crashed step, so that step records
        what it bought. A failure is a note: the gateway replays it before its next request anyway."""
        from auditclue.pbc import PbcError

        if self.dry_run or not hasattr(self.gateway, "replay_pending"):
            return []
        try:
            return self.gateway.replay_pending()
        except PbcError as exc:
            self.notes.append(f"pending request not replayed on restart: {str(exc)[:200]}")
            return []

    def finish_open_steps(self) -> list[int]:
        """Steps with an intent line but no completion (a crash or interrupt after choosing): finish them from
        the logs without a new request. Their documents were read by `prepare()`."""
        lines = self._log_lines()
        done = {r.get("step") for r in lines if r.get("type", "step") == "step"}
        finished = []
        for intent in (r for r in lines if r.get("type") == "intent" and r.get("step") not in done):
            entries = [c["entry_id"] for c in intent.get("choices") or [intent.get("choice", {})] if c]
            held = [e for e in entries if self.gateway.held(e)]
            self._append_line({"type": "step", "step": intent["step"], "at": _now(), **self._meta(),
                               "choice": intent.get("choice", {}), "choices": intent.get("choices", []),
                               "requested": held, "not_requested": [e for e in entries if e not in held],
                               "finished_on_restart": True, "units_before": intent.get("units_before"),
                               "units_used": self.gateway.units_used(), "documents": [], "new_facts": 0,
                               "mismatches_added": [], "status_changes": [],
                               "ranking_before": intent.get("ranking_before", []), "ranking_after": [],
                               "timing": {}, "note": "completed after a restart: its documents were read by prepare(), "
                                                     "so its status changes are merged into the prepared state"})
            finished.append(intent["step"])
        return finished

    def _append_line(self, row: dict) -> None:
        self.steps_path.parent.mkdir(parents=True, exist_ok=True)
        with self.steps_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _rank(self) -> list[dict]:
        return ranking(self.leads, self.cases, self._held(), top=RANKING_TOP, held_kinds=self.held_kinds(),
                       person_entries=self.person_entries, parked=self.parked, signals=self.signals())

    def _statuses(self) -> dict[tuple[str, str], CaseFile]:
        return {(c.person_id, c.hypothesis_id): c for c in self.cases}

    # ------------------------------------------------------------ stages

    def prepare(self) -> dict[str, float]:
        """Everything computable without spending. Returns the time per stage in seconds."""
        from auditclue.leads import run_all

        from auditclue.ingest import check_settings

        check_settings(self.dataset)  # task 56: the overrides ingest used, or stop naming both values
        timing: dict[str, float] = {}
        self._phase("preparing")
        with self._timed(timing, "db"):
            if self.db is None:
                self.db = self._open_db()
        with self._timed(timing, "people"):
            self.people = PeopleGraph.load(self.db)
        with self._timed(timing, "leads"):
            self.leads, self.lead_notes = run_all(self.db, self.people)
            self.leads += self.extra_leads
        with self._timed(timing, "signals"):
            self._load_signals()
        with self._timed(timing, "coverage"):
            self._load_coverage()
        with self._timed(timing, "motives"):
            self._load_motives()
        with self._timed(timing, "download"):
            self.replay_pending()
            self.download_errors = self.fetch_missing()
        self._phase("preparing: reading documents")
        with self._timed(timing, "read"):
            self.facts = self._read()
        self._phase("preparing: rebuilding")
        with self._timed(timing, "crosschecks"):
            self.mismatches = self._crosscheck()
        with self._timed(timing, "cases"):
            self.cases = self._build()
        if not self.dry_run and self.finish_open_steps():
            self.reload_counts()  # the finished steps' requests count against the budgets and gap limits
        self.prepared = True
        self.timing = timing
        self._phase("exporting")
        with self._timed(timing, "export"):
            self.export()
        return timing

    def next_choice(self) -> Choice | None:
        if not self.prepared:
            self.prepare()
        found = self._choose(1)
        return found[0] if found else None

    def probe_due(self) -> bool:
        """Task 39: the probe batch is due when asked for and no batch of this dataset was a probe or bought yet."""
        return self.probe and not any(r.get("probe") or r.get("requested") for r in self._log_lines()
                                      if r.get("type", "step") == "step")

    def _choose(self, n: int) -> list[Choice]:
        """Up to n choices, each for a different hypothesis, in tier order (`auditclue.selector.batch`)."""
        self._probing = self.probe_due() and not self._dry_held
        held = self._held()
        kinds = self.held_kinds()
        signals = self.signals()
        # one pass over the tiers gives the batch and the ranking before it (step logs both)
        out, self._last_rank = batch_ranked(self.leads, self.cases, held, n, top=RANKING_TOP, strategy=self.strategy,
                                            seed=self.seed, held_kinds=kinds, person_entries=self.person_entries,
                                            parked=dict(self.parked), signals=signals, probe=self._probing)
        if not out:
            self.stop_reason = why_stopped(self.leads, self.cases, held, held_kinds=kinds,
                                           person_entries=self.person_entries, parked=self.parked, signals=signals)
        return out

    def _request(self, entries: list[str]) -> tuple[list, list[str], dict[str, str]]:
        """Request each entry (one ID per call, so documents keep their entry). Returns (documents, requested,
        problems): refusals are recorded and skipped; a charged entry whose download failed stays pending."""
        from auditclue.pbc import PbcError, UnitCapExceeded, UnknownTransaction

        documents, requested, problems = [], [], {}
        for entry in entries:
            try:
                documents += self.gateway.request([entry])
                requested.append(entry)
            except UnitCapExceeded as exc:  # what was bought so far stands; the rest of the batch waits
                if not requested:
                    raise
                self.stop_reason = f"unit cap: {exc}"
                for rest in entries[entries.index(entry):]:
                    problems[rest] = "not requested: unit cap reached"
                break
            except UnknownTransaction as exc:
                self._refuse(entry, f"unknown transaction: {str(exc)[:160]}")
                problems[entry] = "refused: unknown transaction"
            except PbcError as exc:
                if self.gateway.held(entry):  # charged, but a download failed: retried before the next step
                    requested.append(entry)
                    problems[entry] = f"download pending: {str(exc)[:160]}"
                elif "more than 50 documents" in str(exc):
                    self._refuse(entry, "too broad: more than 50 documents")
                    problems[entry] = "refused: too broad"
                elif re.match(r"HTTP (400|403|404|422) from POST", str(exc)):  # a plain refusal of this one entry
                    self._refuse(entry, f"refused: {str(exc)[:160]}")
                    problems[entry] = f"refused: {str(exc)[:120]}"
                else:
                    raise
            record = next((r for r in reversed(self.gateway.log()) if entry in r.get("entry_ids", [])), None)
            if record is not None and record.get("status") == "no_evidence" and entry not in self.refused:
                self._refuse(entry, "no evidence for this entry")
                problems[entry] = "no evidence"
        return documents, requested, problems

    def step(self, batch: int | None = None, *, forced: list[Choice] | None = None) -> StepResult | None:
        """Up to `batch` choices -> request -> read -> cross-checks -> cases -> diff. None when stopped.

        An intent line (choices, units before) is written before anything is requested and a completion line
        after; a step found with an intent and no completion is finished on restart without a new request.
        `forced` (task 56, `tell request`): these choices instead of the selector's (tier MANUAL), same logging."""
        from auditclue.pbc import UnitCapExceeded

        if not self.prepared:
            self.prepare()
        timing: dict[str, float] = {}
        if not self.dry_run:
            with self._timed(timing, "download"):
                download_errors = self.fetch_missing()
        else:
            download_errors = {}
        with self._timed(timing, "select"):
            if forced is not None:
                self._probing = False
                choices, before_rank = list(forced), []
            else:
                choices = self._choose(max(1, batch or self.batch))
                before_rank = self._last_rank if choices else []
        if not choices:
            return None
        number = self._next_step_number()
        choice_rows = [self._choice_dict(c) for c in choices]
        if self.dry_run:
            self._dry_held.update(c.entry_id for c in choices)
            try:
                self.gateway.request([c.entry_id for c in choices])
            except UnitCapExceeded as exc:
                self.stop_reason = f"unit cap: {exc}"
                return None
            return StepResult(step=number, choice=choice_rows[0], choices=choice_rows, ranking_before=before_rank,
                              units_used=self.gateway.units_used(), timing=timing, dry_run=True, at=_now(),
                              meta=self._meta())
        units_before = self.gateway.units_used()
        self._append_line({"type": "intent", "step": number, "at": _now(), **self._meta(), "choice": choice_rows[0],
                           "choices": choice_rows, "units_before": units_before, "ranking_before": before_rank})
        before = self._statuses()
        cases_before = list(self.cases)
        links_before = self._link_asks()
        known_docs = {f.document_id for f in self.facts}
        known_facts = {f.fact_id for f in self.facts}
        known_mismatches = {(m.check, m.description) for m in self.mismatches}
        self._phase(f"buying batch {number}")
        with self._timed(timing, "request"):
            try:
                documents, requested, problems = self._request([c.entry_id for c in choices])
            except UnitCapExceeded as exc:
                self.stop_reason = f"unit cap: {exc}"
                self._append_line({"type": "step", "step": number, "at": _now(), **self._meta(),
                                   "choice": choice_rows[0], "choices": choice_rows, "requested": [],
                                   "not_requested": [c.entry_id for c in choices], "stopped": self.stop_reason,
                                   "units_before": units_before, "units_used": self.gateway.units_used()})
                return None
        if not self.dry_run:
            self._missing = self.missing_documents()
        self._phase(f"reading batch {number}")
        with self._timed(timing, "read"):
            self.facts = self._read()
        sources: dict[str, set[str]] = {}
        for f in self.facts:
            sources.setdefault(f.document_id, set()).add(f.source)
        names = {frozenset({"parser"}): "parser", frozenset({"llm"}): "llm", frozenset({"parser", "llm"}): "parser+llm"}
        kind_of = {f.document_id: f.doc_kind for f in self.facts}
        docs = [{"document_id": d.document_id, "kind": kind_of.get(d.document_id) or _doc_kind(d.filename),
                 "filename": d.filename, "entry_ids": list(d.entry_ids), "new": d.document_id not in known_docs,
                 "on_disk": d.path.exists(),
                 "parsed_by": names.get(frozenset(sources.get(d.document_id, set())), "none")}
                for d in documents]
        self._phase(f"rebuilding after batch {number}")
        with self._timed(timing, "motives"):
            self._reload_motives([d for d in docs if d["new"]])
        with self._timed(timing, "crosschecks"):
            self.mismatches = self._crosscheck()
        with self._timed(timing, "cases"):
            self.cases = self._build()
        for c in choices:
            if c.gap_key and c.entry_id in requested:
                self.parked[c.gap_key] = self.parked.get(c.gap_key, 0) + 1
            if c.tier == "T4" and c.entry_id in requested:
                self.sweep_used += 1
            if c.tier == "T5" and c.entry_id in requested:
                self.rest_used += 1
            if c.tier == "T_COVER" and c.entry_id in requested:
                self.cover_used += 1
        outcomes = self._unit_outcomes(choices, requested, cases_before, self._followups(links_before, requested))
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
        for change in changes:  # a case that moved gets its gaps back
            prefix = f"{change['person_id']}|{change['hypothesis_id']}|"
            self.parked = {k: v for k, v in self.parked.items() if not k.startswith(prefix)}
        with self._timed(timing, "rank"):
            after_rank = self._rank()
        added = [{"check": m.check, "description": m.description, "entry_ids": list(m.entry_ids),
                  "persons": list(getattr(m, "persons", []))}
                 for m in self.mismatches if (m.check, m.description) not in known_mismatches]
        progress = self._progress(before, after, changes, known_facts, known_mismatches)
        result = StepResult(step=number, choice=choice_rows[0], choices=choice_rows, requested=requested,
                            problems=problems, download_errors=download_errors, documents=docs,
                            new_facts=len({f.fact_id for f in self.facts} - known_facts), mismatches_added=added,
                            ranking_before=before_rank, ranking_after=after_rank, status_changes=changes,
                            units_before=units_before, units_used=self.gateway.units_used(), timing=timing, at=_now(),
                            meta=self._meta(), progress=progress, unit_outcomes=outcomes,
                            probe=self._probing)
        self._log_step(result)
        self._phase(f"exporting batch {number}")
        with self._timed(result.timing, "export"):
            self.export()
        return result

    def _link_asks(self) -> set[tuple[str, str]]:
        """(person, hypothesis) of every case whose L1/L2 link check (`selector._link_gap`) is open now."""
        held, kinds = self._held(), self.held_kinds()
        lead_map = {lead.lead_id: lead for lead in self.leads}
        return {(c.person_id, c.hypothesis_id) for c in self.cases if c.roles
                and _link_gap(c, c.hypothesis, held, kinds, lead_map) is not None}

    def _followups(self, links_before: set[tuple[str, str]], requested: list[str]) -> set[str]:
        """Task 51: requested entries of a hypothesis whose L1/L2 link check this batch opened (a T3 follow-up)."""
        opened = self._link_asks() - links_before
        if not opened:
            return set()
        hyps = {h for _, h in opened}
        wanted = set(requested)
        return {e for c in self.cases if c.hypothesis_id in hyps for e in c.hypothesis.entry_ids if e in wanted}

    def _unit_outcomes(self, choices: list[Choice], requested: list[str], cases_before: list[CaseFile],
                       followups: set[str] | None = None) -> list[dict]:
        """Task 39: per requested unit, whether its documents produced an established contradiction, a new own-act
        fact or a follow-up request on any case (`auditclue.selector.unit_productive`), keyed for the circuit breaker.
        Task 51: a unit with a document not on disk or not read yet is pending (`productive` None), never dry."""
        docs: dict[str, set[str]] = {}
        for record in self.gateway.log():
            entries = record.get("entry_ids") or []
            if len(entries) == 1:
                docs.setdefault(entries[0], set()).update(d.get("document_id") for d in record.get("documents") or [])
        facts = {f.fact_id: f for f in self.facts}
        read = {f.document_id for f in self.facts}
        out = []
        for c in choices:
            if c.entry_id not in requested:
                continue
            mine = docs.get(c.entry_id, set())
            productive = unit_productive(mine, cases_before, self.cases, facts, entry_id=c.entry_id,
                                         followups=followups)
            if not productive and (c.entry_id in self._missing or any(d not in read for d in mine)):
                productive = None
            out.append({"entry_id": c.entry_id, "key": choice_breaker_key(c), "productive": productive})
        return out

    def _progress(self, before: dict, after: dict, changes: list[dict], known_facts: set[str],
                  known_mismatches: set) -> dict[str, int]:
        """What a batch moved: existing cases that changed status, new mismatches of severity MISMATCH_PROGRESS or
        more, and (person, hypothesis) links made by a new established fact naming that person. A new fact
        about a person already linked to the hypothesis is no progress."""
        new_facts = {f.fact_id: f for f in self.facts if f.fact_id not in known_facts and established(f)}
        links = 0
        for key, case in after.items():
            if key in before:
                continue
            cited = {i for comp in case.components for i in comp.fact_ids}
            cited |= {f.fact_id for f in getattr(case, "component_facts", [])}
            if any(fid in new_facts and resolved(new_facts[fid]) and new_facts[fid].person_id == case.person_id
                   for fid in cited):
                links += 1
        severe = sum(1 for m in self.mismatches if (m.check, m.description) not in known_mismatches
                     and float(getattr(m, "severity_hint", 0.0) or 0.0) >= MISMATCH_PROGRESS)

        def asked(cases: dict) -> set:
            return {(k, str(r.get("kind")), str(r.get("subject_person") or r.get("subject_party") or ""))
                    for k, c in cases.items() for r in getattr(c, "document_requests", None) or []}

        # a case file first built after a batch (pruning keeps none for empty weak hypotheses) that is already decided
        # moved as much as an existing one; a new document request is a gap one document could settle (review carbon 6)
        moved = sum(1 for c in changes if c["from"] != "new" or c["to"] in ("cleared", "strong_candidate", "ready",
                                                                             "held"))
        return {"status_changes": moved, "mismatches_added": severe, "person_links_added": links,
                "requests_added": len(asked(after) - asked(before))}

    def _stop(self, reason: str, text: str, batches: list[dict]) -> None:
        self.stop_reason = f"{reason}: {text}"
        row = {"type": "stop", "at": _now(), **self._meta(), "reason": reason, "dry_batches": self.dry_batches,
               "batches": batches, "units_before": self.gateway.units_used(), "units_used": self.gateway.units_used(),
               "note": "a later run continues from here (an explicit human decision)"}
        if self._missing:
            row["documents_missing"] = {e: len(d) for e, d in self._missing.items()}
        self._append_line(row)

    def manual_step(self, entry_id: str, reason: str) -> StepResult | None:
        """Task 56: one targeted request an operator asked for (`tell <dataset> request`), through the gateway and its
        unit cap, logged as a step of tier MANUAL with the operator's reason."""
        choice = Choice(entry_id=entry_id, hypothesis_id="", lead_ids=[], score=0.0,
                        reason=f"operator request: {reason}", tier="MANUAL",
                        justification={"manual": True, "reason": reason})
        return self.step(forced=[choice])

    def run(self, max_steps: int | None = None, on_step=None, should_stop=None) -> list[StepResult]:
        """Steps until the selector stops, the unit cap is reached, `max_steps` are done, `dry_batches`
        consecutive batches made no progress or ALL_REFUSED_BATCHES consecutive batches were refused entirely
        (each logged as a `stop` line; calling run() again continues)."""
        results = []
        dry: list[dict] = []
        refused: list[dict] = []
        if self.stop_reason.startswith(("no progress", "downloads pending", "all refused")):
            self.stop_reason = ""
        while max_steps is None or len(results) < max_steps:
            result = self.step(self.batch)
            if result is None:
                break
            results.append(result)
            if on_step is not None:
                on_step(result)
            if self.stop_reason.startswith("unit cap"):
                break
            if should_stop is not None and should_stop():  # task 56: `tell stop-buying`, between batches
                self.stop_reason = "stopped buying: operator (tell stop-buying)"
                break
            if result.dry_run or not self.dry_batches:
                continue
            all_refused = (not result.requested and bool(result.problems)
                           and all(str(v).startswith("refused") for v in result.problems.values()))
            if all_refused:
                refused.append({"step": result.step, "refused": sorted(result.problems)})
                if len(refused) >= ALL_REFUSED_BATCHES:
                    self._stop("all refused", f"{len(refused)} consecutive batches in which every entry was "
                                              f"refused", refused)
                    break
                continue
            refused = []
            tiers = [c.get("tier") for c in result.choices if c.get("entry_id") in result.requested]
            blind = bool(tiers) and all(t in BLIND_TIERS for t in tiers)
            if any(result.progress.values()):
                dry = []
            elif not blind:  # task 51: a batch of budgeted blind looks only is bounded by its budgets, not counted
                dry = dry + [{"step": result.step, **result.progress}]
            if len(dry) >= self.dry_batches:
                if self._missing:
                    self._stop("downloads pending", f"{len(dry)} consecutive batches without progress while "
                                                    f"{len(self._missing)} paid entr(ies) still have documents "
                                                    f"missing on disk (retried before every step)", dry)
                else:
                    self._stop("no progress", f"{len(dry)} consecutive batches without a case status change, a new "
                                              f"mismatch or a new person linked to a hypothesis", dry)
                break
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
                "documents_missing": {e: len(d) for e, d in self._missing.items()}, "refused": dict(self.refused),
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
        return {"entry_id": choice.entry_id, "hypothesis_id": choice.hypothesis_id,
                "hypothesis_ids": list(choice.hypothesis_ids or [choice.hypothesis_id]), "lead_ids": choice.lead_ids,
                "reason": choice.reason, "score": choice.score,
                "expected_document_kinds": choice.expected_document_kinds, "finishing": choice.finishing,
                "gap_key": choice.gap_key, "tier": choice.tier, "justification": choice.justification}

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
        row = result.model_dump(mode="json")
        meta = row.pop("meta", {})
        self._append_line({"type": "step", **row, **meta})
