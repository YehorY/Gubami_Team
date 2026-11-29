"""Command line entry point: `python -m auditclue.run <command> ...`."""

import argparse
import builtins
import sys
from pathlib import Path

from auditclue.config import DATASETS, load_settings
from auditclue.ingest import ingest
from auditclue.pbc import PbcError, PbcGateway


_BUILTIN_INPUT = builtins.input


def _typed(prompt: str, *, given=None, flag: str) -> str:
    """Task 64: a typed confirmation. The flag's value when given; with no terminal (an agent, a background process)
    and no flag: exit 2 naming the flag, never block on input."""
    if given is not None:
        return str(given).strip()
    if builtins.input is _BUILTIN_INPUT and not (sys.stdin and sys.stdin.isatty()):
        _refuse(f"no terminal to answer {prompt.strip().rstrip(':')!r}: pass {flag}")
    return builtins.input(prompt).strip()


def cmd_ingest(args: argparse.Namespace) -> None:
    import json

    from auditclue.ingest import IngestStop

    try:
        counts = ingest(args.dataset)
    except IngestStop as exc:  # task 64: also in state/ingest_stop.json (`status` shows it)
        print(f"ingest stopped: {exc}", file=sys.stderr)
        print("ingest_stop.json: " + json.dumps(exc.stop, ensure_ascii=False))
        from auditclue import alerts

        alerts.raise_now(args.dataset, alerts.ingest_condition(args.dataset, exc.stop))
        print("the setting goes into .env; " + (f"recommended by the data: {exc.stop['setting']}={exc.stop['recommended']}"
                                                if exc.stop["recommended"] is not None
                                                else "no value is recommended: a human decides which"))
        sys.exit(2)
    for table, count in counts.items():
        print(table, count)
    from auditclue.ingest import open_db
    from auditclue.leads import books

    db = open_db(args.dataset)
    try:  # task 45: the detected fiscal calendar and its evidence, for a human to check before anything is bought
        print("fiscal calendar:", books.calendar_report(db)["evidence"])
    finally:
        db.close()


def _print_plan(gateway: PbcGateway) -> None:
    for entry_id in gateway.would_replay:
        print(entry_id, "would replay (pending)")
    for entry_id, key in gateway.would_block.items():
        print(entry_id, "blocked by pending intent", key)
    for entry_id in gateway.would_send:
        print(entry_id, "would request")


def _fail(exc: PbcError) -> None:
    print(f"pbc: {type(exc).__name__}: {exc}", file=sys.stderr)  # messages never contain the token
    sys.exit(2)


def cmd_pbc(args: argparse.Namespace) -> None:
    gateway = PbcGateway(
        args.dataset,
        load_settings(),
        unit_cap=args.unit_cap,
        dry_run=args.dry_run,
        allow_final=args.allow_final,
    )
    try:
        gateway.request(args.entry_ids)  # checks the cap for all new IDs, then sends one ID per call
        _print_plan(gateway)
        for entry_id in args.entry_ids:
            if not gateway.held(entry_id):
                continue
            documents = gateway.documents_for(entry_id)
            if not documents:
                print(entry_id, "no documents")
            for document in documents:
                print(entry_id, document.content_type, document.path)
    except PbcError as exc:
        _print_plan(gateway)  # a dry run over the cap still shows what is pending
        _fail(exc)
    print("units", gateway.units_used())


def cmd_pbc_resolve(args: argparse.Namespace) -> None:
    gateway = PbcGateway(args.dataset, load_settings(), unit_cap=0, allow_final=args.allow_final)
    try:
        report = gateway.resolve_intent(args.key, charged=args.charged)
    except PbcError as exc:
        _fail(exc)
    print("intent", report["key"], " ".join(report["entry_ids"]))
    logged = report["logged_server_units"]
    print("server units now", report["server_units"])
    print("server units at last logged request", "none" if logged is None else logged)
    print("local units", report["local_units"])
    print(report["outcome"])
    print("units", gateway.units_used())


# ---------------------------------------------------------------- investigation commands


def _llm(args: argparse.Namespace, settings):
    if getattr(args, "no_llm", False) or not settings.gemini_keys:
        return None
    from auditclue.gemini import GeminiClient

    return GeminiClient(settings)


def _investigation(args: argparse.Namespace, *, spend: bool = False):
    from auditclue.loop import Investigation

    settings = load_settings()
    if spend and args.dataset == "final" and not args.allow_final:
        print("refusing: dataset final needs --allow-final", file=sys.stderr)
        sys.exit(2)
    unit_cap = args.unit_cap if spend else 0
    dry_run = getattr(args, "dry_run", False) or not spend
    llm = _llm(args, settings) if spend else None
    return Investigation(args.dataset, settings, unit_cap=unit_cap, strategy=getattr(args, "strategy", "utility"),
                         llm=llm, dry_run=dry_run, allow_final=getattr(args, "allow_final", False),
                         seed=getattr(args, "seed", 0), batch=getattr(args, "batch", 1),
                         export_dir=_export_dir(args) if spend else None,
                         dry_batches=getattr(args, "dry_batches", 3), sweep_budget=getattr(args, "sweep_budget", 0),
                         cover_budget=getattr(args, "cover_budget", None), probe=getattr(args, "probe", False),
                         rest_budget=getattr(args, "rest_budget", None))


def _export_dir(args: argparse.Namespace) -> Path | None:
    """The run directory the loop writes after prepare and after every batch (None with --no-export)."""
    if getattr(args, "no_export", False):
        return None
    return getattr(args, "export_dir", None) or Path("out") / args.dataset


def cmd_export(args: argparse.Namespace) -> None:
    from auditclue import adapter

    try:
        result = adapter.export_dataset(args.dataset, args.out or Path("out") / args.dataset,
                                        secrets_from=load_settings(), approvals_path=args.approvals_file)
    except adapter.ExportError as exc:
        print(f"export refused: {exc}", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:  # noqa: BLE001 - chDB raises a plain RuntimeError
        from auditclue import serve

        if serve.db_held(exc):
            print(serve.held_message(args.dataset) + f" (`tell {args.dataset} export`)", file=sys.stderr)
            sys.exit(3)
        raise
    counts = " ".join(f"{k}={v}" for k, v in result.counts.items())
    print(f"exported to {result.out_dir} in {result.seconds:.2f}s (snapshot "
          f"{'written' if result.snapshot_written else 'unchanged'}, {result.events_appended} new events) {counts}")
    for note in result.notes:
        print("note:", note)


def _print_timing(timing: dict) -> None:
    print("timing " + " ".join(f"{k}={v:.2f}s" for k, v in timing.items()))


def cmd_coverage(args: argparse.Namespace) -> None:
    import json

    from auditclue.ingest import open_db
    from auditclue.leads import coverage

    db = open_db(args.dataset)
    try:
        print(json.dumps(coverage(db), indent=1, default=str))
    finally:
        db.close()


def cmd_leads(args: argparse.Namespace) -> None:
    from auditclue.ingest import open_db
    from auditclue.leads import run_all
    from auditclue.people import PeopleGraph

    db = open_db(args.dataset)
    try:
        leads, notes = run_all(db, PeopleGraph.load(db))
    finally:
        db.close()
    for lead in leads:
        print(f"{lead.strength:.3f} {lead.pattern} request {lead.request_entry_id} entries {len(lead.entry_ids)} "
              f"counterparties {', '.join(lead.counterparties) or '-'} candidates {', '.join(lead.candidate_person_ids) or '-'}")
        print(f"      {lead.summary}")
    for note in notes:
        print("note", note)
    print(f"{len(leads)} leads")


def _print_state(inv) -> None:
    state = inv.state()
    print(f"units {state['units_used']} (cap {state['unit_cap']}); leads {state['leads']}; facts {state['facts']}; "
          f"mismatches {state['mismatches']}; cases {state['cases']} {state['statuses']}")
    for row in state["ready"]:
        print(f"  ready: {row['person']} ({row['person_id']}) {row['scheme']} {row['hypothesis_id']}")
    if state["documents_missing"]:
        print(f"documents listed but not on disk (retried before every step): {state['documents_missing']}")
    if state["refused"]:
        print(f"entries the API refused: {state['refused']}")
    if state["stop_reason"]:
        print("stopped:", state["stop_reason"])
    paused = inv.paused() if hasattr(inv, "paused") else {}  # task 39: circuit breakers
    for why in sorted(paused.values()):
        print(why)


def cmd_prepare(args: argparse.Namespace) -> None:
    inv = _investigation(args)
    try:
        _print_timing(inv.prepare())
        _print_state(inv)
    finally:
        inv.close()


def _print_step(result) -> None:
    print(f"step {result.step}: {len(result.choices or [result.choice])} entr{'y' if len(result.choices) <= 1 else 'ies'}")
    for choice in result.choices or [result.choice]:
        tier = f"{choice['tier']} " if choice.get("tier") else ""
        print(f"  {tier}{choice['entry_id']} (score {choice['score']}) {choice['reason']}")
    for entry, problem in result.problems.items():
        print(f"  {entry}: {problem}")
    if result.dry_run:
        print("  dry run: nothing requested")
        return
    for doc in result.documents:
        print(f"  document {doc['document_id']} {doc['kind']} ({doc['parsed_by']})")
    print(f"  new facts {result.new_facts}; mismatches added {len(result.mismatches_added)}; units {result.units_used}")
    for change in result.status_changes:
        if change["to"] in ("ready", "strong_candidate", "held") or change["from"] in ("ready", "strong_candidate"):
            print(f"  {change['person']} ({change['person_id']}) {change['scheme']}: {change['from']} -> {change['to']}"
                  f" ({change['why'][:160]})")
    other = [c for c in result.status_changes if c["to"] not in ("ready", "strong_candidate", "held")
             and c["from"] not in ("ready", "strong_candidate")]
    if other:
        print(f"  {len(other)} other status changes " + str(dict(__import__('collections').Counter(
            f"{c['from']}->{c['to']}" for c in other))))
    _print_timing(result.timing)


def cmd_step(args: argparse.Namespace) -> None:
    from auditclue.pbc import PbcError

    inv = _investigation(args, spend=True)
    _unpause(inv, args)
    try:
        _print_timing(inv.prepare())
        result = inv.step()
        if result is None:
            print("no step:", inv.stop_reason)
        else:
            _print_step(result)
    except PbcError as exc:
        _fail(exc)
    except KeyboardInterrupt:
        print("interrupted: the PBC log is durable; run again to resume", file=sys.stderr)
        sys.exit(130)
    finally:
        inv.close()


def _serve_flags(args: argparse.Namespace, ask=None) -> None:
    """Task 56: the flag rules of `run --serve` (the same as `accuse --send` for sending); exits 2 on a violation.
    On final, letting the loop send needs the dataset name typed once at start (the human decision that this
    process may send whatever the UI authorises with its second factor)."""
    serve = getattr(args, "serve", False)
    for flag, name in ((args.no_buy, "--no-buy"), (args.send_approved, "--send-approved"),
                       (args.approvals is not None, "--approvals")):
        if flag and not serve:
            _refuse(f"{name} needs --serve")
    if args.send_approved and args.approvals is None:
        _refuse("--send-approved needs --approvals (the API server's approvals.jsonl)")
    if args.accept_offline_approval and not args.send_approved:
        _refuse("--accept-offline-approval goes with --send-approved")
    if getattr(args, "dry_run", False) and (args.send_approved or args.approvals is not None):
        _refuse("--dry-run sends and withdraws nothing: drop --send-approved / --approvals (or --dry-run)")
    if args.send_approved and args.dataset == "final":
        if not (args.allow_final and args.confirm):
            _refuse("sending on final needs --allow-final and --confirm")
        print(f"# FINAL: this loop will send, once each, every finding the UI authorises (review, SMS code, "
              f"Authorize) whose rebuilt text equals the authorised one" +
              (" (offline approvals accepted)" if args.accept_offline_approval else ""))
        question = "type the dataset name (final) to let this loop send: "
        given = getattr(args, "confirm_dataset", None)
        typed = ask(question).strip() if ask is not None and given is None else \
            _typed(question, given=given, flag="--confirm-dataset final")
        if typed != "final":
            _refuse("not confirmed; nothing started")


def cmd_run(args: argparse.Namespace) -> None:
    from auditclue.pbc import PbcError

    serving = getattr(args, "serve", False)
    _serve_flags(args)
    inv = _investigation(args, spend=True)
    print(f"verify server usage before raising the cap: the cap ({args.unit_cap}) is checked against the local log "
          f"only (GET /api/{args.dataset}/usage shows what the server counted)")
    _unpause(inv, args)
    server = None
    if serving:
        from auditclue import serve

        inv.approvals_path = args.approvals  # one approvals file per run: the sender and the export read the same
        server = serve.Serve(inv, approvals_path=args.approvals, run_id=args.run_id,
                             send_approved=args.send_approved, allow_final=args.allow_final, confirm=args.confirm,
                             accept_offline_approval=args.accept_offline_approval, buying=not args.no_buy,
                             max_steps=args.max_steps, poll=args.poll)
    from auditclue import status as status_module

    heartbeat = status_module.Heartbeat(inv).start()  # task 64: state/loop.json (pid, phase, last tick)
    inv.on_phase = lambda phase: heartbeat.set(phase)
    if server is not None:
        server.on_state = heartbeat.set
        heartbeat.set(serving=True, buying=server.buying)
    if getattr(inv, "export_dir", None) is not None:
        from auditclue import serve as views

        def after_export():
            views.write_views(inv, built=server.payloads() if server is not None else None,
                              state={"buying": server.state_line()} if server is not None else None)
            status_module.sync_quietly(inv.dataset, inv.export_dir)  # task 64: alerts after every export

        inv.after_export = after_export
    stopped = "ended"
    try:
        try:
            _print_timing(inv.prepare())
        except Exception as exc:  # noqa: BLE001 - chDB raises a plain RuntimeError
            from auditclue import serve as held

            if held.db_held(exc):  # review L1: a second loop on the same data
                print(held.held_message(args.dataset), file=sys.stderr)
                sys.exit(3)
            raise
        def on_step(result):
            _print_step(result)
            heartbeat.set(paused=inv.paused() if hasattr(inv, "paused") else {})

        if server is not None:
            server.serve(on_step=on_step)
        else:
            inv.run(max_steps=args.max_steps, on_step=on_step)
            stopped = getattr(inv, "stop_reason", "") or "done"
        _print_state(inv)
    except PbcError as exc:
        stopped = f"failed: {type(exc).__name__}"
        _fail(exc)
    except KeyboardInterrupt:
        stopped = "interrupted (Ctrl-C)"
        print("interrupted: the PBC log is durable and every finished step is logged; run again to resume",
              file=sys.stderr)
        sys.exit(130)
    except BaseException as exc:
        if not isinstance(exc, SystemExit):
            stopped = f"crashed: {type(exc).__name__}: {str(exc)[:160]}"
        raise
    finally:
        heartbeat.stop(stopped)
        inv.close()


def _prepare_free(inv, dataset: str) -> None:
    """prepare() for a free command; a database held by the running loop is a clear message, not a traceback."""
    from auditclue import serve

    try:
        inv.prepare()
    except Exception as exc:  # noqa: BLE001 - chDB raises a plain RuntimeError
        if serve.db_held(exc):
            print(serve.held_message(dataset), file=sys.stderr)
            sys.exit(3)
        raise


def cmd_tell(args: argparse.Namespace) -> None:
    """Task 56: one line into the running loop's inbox (never opens the database)."""
    from auditclue import serve

    fields = {"request": lambda: {"entry_id": args.entry_id, "reason": args.reason, "unit_cap": args.unit_cap},
              "resume-buying": lambda: {"unit_cap": args.unit_cap, "sweep_budget": args.sweep_budget},
              "unpause": lambda: {"key": args.key},
              "resend": lambda: {"person": args.person},
              "note": lambda: {"text": args.text, "by": args.by},
              "ack": lambda: {"alert_id": args.alert_id}}.get(args.tell_command, dict)()
    try:
        row = serve.tell(args.dataset, args.tell_command, **fields)
    except ValueError as exc:
        _refuse(str(exc))
    print(f"queued {row['command']} ({row['id']}) in {serve.inbox_path(args.dataset)}; the running loop (run --serve) "
          "acts on it after its current batch or within its poll interval and prints `# inbox ...`")


def cmd_status(args: argparse.Namespace) -> None:
    import json

    from auditclue import status

    report = status.collect(args.dataset, export_dir=args.export_dir)
    if args.json:
        print(json.dumps(report, indent=1, ensure_ascii=False, default=str))
    else:
        print(status.render(report), end="")


def cmd_accept_setting(args: argparse.Namespace) -> None:
    from auditclue import ingest as ingest_module

    try:
        old, new = ingest_module.accept_setting(args.dataset, args.name)
    except (ingest_module.SettingsChanged, OSError, ValueError) as exc:
        _refuse(str(exc))
    print(f"{args.name} recorded for {args.dataset}: was {'set' if old else 'unset'}, now {'set' if new else 'unset'}; "
          "restart the loop (or every pipeline process) so all read it")


def _justification_lines(choice) -> list[str]:
    j = choice.justification or {}
    lines = []
    for sig in j.get("signals") or []:
        extra = ", ".join(f"{k} {sig[k]}" for k in ("strength", "rank", "coinciding", "established") if sig.get(k))
        lines.append(f"      signal {sig.get('finder')}: {str(sig.get('reason') or '')[:150]}" + (f" ({extra})" if extra else ""))
    if j.get("expected_document_kinds"):
        lines.append(f"      expects {', '.join(j['expected_document_kinds'][:12])}")
    settles = sorted({f"{s['element']} for {s['hypothesis_id']}" for s in j.get("settles") or []})
    if settles:
        lines.append(f"      would settle {'; '.join(settles[:6])}")
    return lines


def _print_coverage(inv, signals) -> None:  # task 39
    strata = getattr(inv, "cover_strata", None) or []
    print(f"  coverage strata: {len(strata)}; budget {getattr(inv, 'cover_budget', 0)} "
          f"({getattr(inv, 'cover_used', 0)} used)" + "".join(f", {s['key']} {s['size']}" for s in strata))
    for note in getattr(inv, "cover_notes", None) or []:
        print(f"    note: {note}")
    for why in sorted(signals.paused.values()):
        print(f"  {why}")


def _print_people(inv) -> None:  # task 39: per-person rollup, for humans (the tiers do not read it)
    from auditclue.cover import people_rollup
    from auditclue.selector import Signals, _entry_flags

    rows = people_rollup(inv.db, inv.people, inv.leads, _entry_flags(inv.leads, Signals(
        entry_flags=inv.entry_flags, sweep=inv.sweep)))
    print(f"people ({len(rows)}; distinct weak signals, acts outside their department, senior journals):")
    for i, r in enumerate(rows, start=1):
        print(f"{i:2}. {r['name'] or r['person_id']} ({r['person_id']}, {r['title']}, {r['department']}) score "
              f"{r['score']}: {r['weak_flags']} finder(s) {', '.join(r['finders'][:6]) or '-'}; outside department "
              f"{r['outside_department']}; senior journals {r['senior_journals']}; best entry {r['best_entry'] or '-'}"
              f" ({r['why']})")


def _unpause(inv, args) -> None:
    keys = getattr(args, "unpause", None) or []
    if not keys or getattr(inv, "dry_run", True):
        return
    for key in keys:
        inv.unpause(key)
        print(f"unpaused {key}")


def cmd_plan(args: argparse.Namespace) -> None:
    from auditclue.selector import budget, plan, skipped

    inv = _investigation(args)
    try:
        _prepare_free(inv, args.dataset)
        signals = inv.signals()
        if getattr(args, "people", False):
            _print_people(inv)
        for strategy in args.strategy or ["utility", "static", "random"]:
            print(f"== {strategy}")
            chosen = plan(inv.leads, inv.cases, inv._held(), args.n, strategy=strategy, seed=args.seed,
                          held_kinds=inv.held_kinds(), person_entries=inv.person_entries, parked=inv.parked,
                          signals=signals, batch_size=args.batch, probe=getattr(args, "probe", False) and inv.probe_due())
            for i, choice in enumerate(chosen, start=1):
                tier = f"{choice.tier} " if choice.tier else ""
                print(f"{i:2}. {tier}{choice.entry_id} score {choice.score:.3f}: {choice.reason}")
                if strategy == "utility":
                    print("\n".join(_justification_lines(choice)))
            if strategy != "utility":
                continue
            print("budget (one unit per entry; T3 grows as documents arrive, T4 needs --sweep-budget):")
            for row in budget(chosen, cover=True):
                print(f"  {row['tier']} {row['name']}: {row['targets']} target(s), {row['units']} unit(s)")
            sweep = sum(1 for r in inv.sweep if r.get("lookalike") is None)
            print(f"  payee sweep list: {sweep} unexplained unregistered payee(s); budget {inv.sweep_budget} "
                  f"({inv.sweep_used} used)")
            _print_coverage(inv, signals)
            if args.show_skipped:
                rows = skipped(inv.leads, inv.cases, inv._held(), held_kinds=inv.held_kinds(), signals=signals,
                               planned=chosen)
                print(f"skipped ({len(rows)}; never bought without a second signal or a budget):")
                for row in rows:
                    print(f"  {row['finder']} {row['strength']:.3f} {row['entry_id']} {row['target']}: {row['reason']}")
    finally:
        inv.close()


def _case_lines(case) -> list[str]:
    from auditclue.accuse import component_entries

    lines = [f"{case.person_name or case.person_id} ({case.person_id}, {case.title}) | {case.hypothesis.scheme} "
             f"{case.hypothesis.subject_name or case.hypothesis.subject_id} {case.hypothesis_id} | {case.status}"]
    received = set(case.received)
    for comp in case.components:
        docs = ", ".join(d + ("" if d in received else " (not received)") for d in comp.document_ids)
        lines.append(f"    {comp.name}: {comp.summary[:300]} [documents: {docs}] [entries: {', '.join(component_entries(comp)[:6])}]")
    for counter in case.counter:
        answered = case.answers.get(counter.counter_id) or getattr(counter, "answer", "")
        state = "answered" if answered else ("clears" if getattr(counter, "clears", False) else "open")
        lines.append(f"    counter {counter.counter_id} {counter.kind} ({state}): {counter.question[:200]}")
    for gap in case.gaps:
        lines.append(f"    gap: {gap[:250]}")
    if case.not_to_blame:
        lines.append(f"    not to blame: {case.not_to_blame}")
    if getattr(case, "accomplice_of", None):  # task 37
        link = case.accomplice_of
        lines.append(f"    accomplice of {link['name']} ({link['person_id']}) on {link['hypothesis_id']} ({link['kind']}): "
                     f"promotable only by an auditor")
    for v in getattr(case, "accomplices", None) or []:
        lines.append(f"    pair: {v['name']} ({v['person_id']}) {v['classification']}"
                     + (f" ({v['kind']})" if v.get("kind") else "") + f": {v['reason'][:250]}"
                     + (f" [{v['source']}]" if v.get("source") and v["source"] != "gate" else "")
                     + "".join(f"\n        would settle it: {r['kind']}" + (f" for {r['entry_id']}" if r.get("entry_id")
                                                                           else "") + f" ({r['reason'][:120]})"
                               for r in v.get("settle") or []))
    for q in case.open_checks:
        if q.startswith("instruction from "):
            lines.append(f"    review: {q}")
    return lines


def cmd_cases(args: argparse.Namespace) -> None:
    inv = _investigation(args)
    try:
        _prepare_free(inv, args.dataset)
        cases = [c for c in inv.cases if not args.status or c.status == args.status]
        for case in sorted(cases, key=lambda c: (c.status != "ready", c.person_id, c.hypothesis_id)):
            print("\n".join(_case_lines(case)))
        print(f"{len(cases)} cases")
    finally:
        inv.close()


def ready_payloads(inv, *, llm=None, person: str | None = None, promotions: dict | None = None
                   ) -> list[tuple[list, dict]]:
    """(the person's ready cases, payload) for every person with a ready case (or only `person`), then
    ([the promoted case], payload) for every person with no ready case and exactly one standing auditor promotion
    (`promotions`, from `accuse.load_promotions`) that still holds for its strong-candidate case."""
    from auditclue import accuse
    from auditclue.cases import load_pbc_log

    received, _ = load_pbc_log(inv.state_dir / "pbc.jsonl")
    ledger = accuse.DbLedger(inv.db)
    facts = {f.fact_id: f for f in inv.facts}
    by_person: dict[str, list] = {}
    for case in inv.cases:
        if case.status == "ready" and (person is None or case.person_id == person):
            by_person.setdefault(case.person_id, []).append(case)
    out = []
    for pid, cases in by_person.items():
        hyps = {c.hypothesis_id for c in cases}
        around = [c for c in inv.cases if c.hypothesis_id in hyps and c.person_id != pid]
        try:
            reasoning = accuse.write_reasoning(cases[0], inv.people, llm, facts=facts, around=around, also=cases[1:],
                                               ledger=ledger, received=received)
            payload = accuse.build_payload(cases[0], inv.people, reasoning, facts=facts, received=received,
                                           also=cases[1:], ledger=ledger)
        except ValueError as exc:
            print(f"# {cases[0].person_name} ({pid}): no payload: {exc}")
            continue
        out.append((cases, payload))
    promoted: dict[str, list] = {}
    for case in inv.cases:
        if case.status != accuse.PROMOTABLE or case.person_id in by_person or (person is not None
                                                                              and case.person_id != person):
            continue
        holds = accuse.promotion_for(case, promotions, inv.people)
        if holds is not None:
            promoted.setdefault(case.person_id, []).append((case, holds))
    for pid, items in promoted.items():
        if len(items) != 1:
            print(f"# {pid}: {len(items)} standing promotions; none is used (one promoted case per person)")
            continue
        case, holds = items[0]
        around = [c for c in inv.cases if c.hypothesis_id == case.hypothesis_id and c.person_id != pid]
        try:
            reasoning = accuse.write_reasoning(case, inv.people, None, facts=facts, around=around, ledger=ledger,
                                               received=received, promotion=holds)
            payload = accuse.build_payload(case, inv.people, reasoning, facts=facts, received=received, ledger=ledger,
                                           promotion=holds)
        except ValueError as exc:
            print(f"# {case.person_name} ({pid}): promoted, but no payload: {exc}")
            continue
        out.append(([case], payload))
    from auditclue import authored  # task 78: auditor-authored findings, one per person with no other payload

    taken = {cases[0].person_id for cases, _ in out} | {c.person_id for c in inv.cases if c.status == "ready"} \
        | set(promoted)
    out += [(c, p) for c, p in authored.built(inv.state_dir, taken) if person is None or c[0].person_id == person]
    return out


def accuse_ready(inv, *, send: bool = False, allow_final: bool = False, confirm: bool = False, llm=None,
                 transport=None, approvals=None, accept_offline_approval: bool = False, person: str | None = None,
                 out: Path | None = None, ask=None, promotions: dict | None = None,
                 employee_nos: list[str] | None = None) -> list[dict]:
    """Print the payload for every person with a ready case (`out`: also write them as a preview file to
    approve; never together with `send`). With `send`, send only payloads whose exact fingerprint is approved;
    the payload is rebuilt without any LLM and compared, and `approvals` (an `ApprovalSource` or a list) is
    re-read immediately before each send. On final, an approval from a preview file (no second factor) also
    needs the operator to type the person's employee number for that accusation."""
    import json

    from auditclue import accuse

    if send and llm is not None:
        raise ValueError("no rewording at send time")
    if send and out is not None:
        raise ValueError("sending never writes a preview or approval file")
    built = ready_payloads(inv, llm=llm, person=person, promotions=promotions)
    previews, responses = [], []
    for cases, payload in built:
        record = accuse.preview_record(cases[0], payload, cases[1:])
        previews.append(record)
        why = accuse.entry_reasons(cases[0], inv.people, facts={f.fact_id: f for f in inv.facts}, also=cases[1:])
        print(f"# {payload['name']} ({cases[0].person_id}): {len(payload['transaction_ids'])} entries, "
              f"{len(payload['document_ids'])} documents, hypotheses {', '.join(record['hypothesis_ids'])}, "
              f"fingerprint {record['fingerprint']}")
        for entry in payload["transaction_ids"]:
            print(f"#   {entry}: {why.get(entry, '')[:160]}")
        print(json.dumps(payload, indent=1, ensure_ascii=False))
        if not send:
            continue
        if inv.dataset == "final":
            current = approvals.load() if isinstance(approvals, accuse.ApprovalSource) else list(approvals or [])
            approval = accuse.approved_for(payload, cases[0], cases[1:], current)
            if approval is not None and approval.source == "cli" and accept_offline_approval:
                first = payload["reasoning"].split(". ")[0][:200]
                print(f"# FINAL, approved by a preview file (not a second factor): {payload['name']}, "
                      f"{len(payload['transaction_ids'])} entries: {first}")
                question = f"type the employee number of {payload['name']} to send this accusation: "
                if ask is not None:
                    typed = ask(question).strip()
                elif employee_nos is not None:  # task 64: --employee-no (repeatable), one per person to send
                    typed = payload.get("employee_id") if payload.get("employee_id") in employee_nos else ""
                else:
                    typed = _typed(question, flag="--employee-no <N>")
                if typed != payload.get("employee_id"):
                    print(f"# not sent: {payload['name']} was not confirmed")
                    continue
        try:
            response = accuse.send(inv.dataset, payload, inv.settings, case=cases[0], also=cases[1:],
                                   approvals=approvals if isinstance(approvals, accuse.ApprovalSource)
                                   else list(approvals or []), allow_final=allow_final, confirm=confirm,
                                   accept_offline_approval=accept_offline_approval, transport=transport,
                                   promotions=promotions)
        except (accuse.AccuseRefused, accuse.AccuseError) as exc:
            print(f"# not sent: {exc}")
            continue
        print("# response:", json.dumps(response, ensure_ascii=False))
        responses.append(response)
    if out is not None:
        Path(out).write_text(json.dumps(previews, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"# preview written to {out}: approve it by passing it back with --approved")
    if not built:
        print("# no ready case")
    return responses


def execute_requested_withdrawals(dataset: str, settings, approvals_path: Path, *, transport=None) -> bool:
    """Withdraw at the organisers what the auditor asked to withdraw in the UI (task 34); runs before any send, so a
    withdrawn person is never re-sent in the same run. True when every request is settled (withdrawn or already)."""
    from auditclue import accuse

    try:
        results = accuse.execute_withdrawal_requests(dataset, settings, Path(approvals_path), allow_final=True,
                                                     confirm=True, transport=transport)
    except accuse.ApprovalsDamaged as exc:
        print(f"refusing everything: the approvals file is damaged ({exc})", file=sys.stderr)
        sys.exit(2)
    for r in results:
        print(f"# withdrawal requested at {r['requested_at']} for {r['accusation_id']} ({r['finding_id']}): "
              f"{r['status'].replace('_', ' ')}" + (f": {r['message']}" if r.get("message") else ""))
    if not results:
        print("# no withdrawal requested")
    return all(r["status"] in ("withdrawn", "already_withdrawn") for r in results)


def cmd_accuse(args: argparse.Namespace) -> None:
    from auditclue import accuse

    if args.send and args.dataset == "final" and not (args.allow_final and args.confirm):
        print("refusing: sending on final needs --allow-final and --confirm", file=sys.stderr)
        sys.exit(2)
    if (args.send or args.replace) and not (args.approved or args.approvals):
        print("refusing: sending needs an approval (--approved FILE from --preview, or --approvals approvals.jsonl)",
              file=sys.stderr)
        sys.exit(2)
    if args.mark_not_sent:
        open_ = [r for r in accuse.unresolved_unknowns(args.dataset)
                 if args.mark_not_sent in (r.get("person_id"), (r.get("payload") or {}).get("employee_id"),
                                           (r.get("payload") or {}).get("name"))]
        if args.dataset == "final" and open_:  # task 56: the human decision that it never arrived, typed
            if not (args.allow_final and args.confirm):
                _refuse("--mark-not-sent on final needs --allow-final and --confirm (after checking GET /accuse by "
                        "hand)")
            for r in open_:
                p = r.get("payload") or {}
                print(f"# not recorded, you say: {p.get('name')} (employee {p.get('employee_id')}, {r.get('person_id')}): "
                      f"{len(p.get('transaction_ids') or [])} entries, {len(p.get('document_ids') or [])} documents, "
                      f"{len(p.get('reasoning') or '')} characters, attempted at {r.get('at')}")
            name = (open_[0].get("payload") or {}).get("name")
            typed = _typed(f"type the employee number of {name} if GET /accuse does not list it: ",
                           given=(args.employee_no or [None])[0], flag="--employee-no <N>")
            if typed != str((open_[0].get("payload") or {}).get("employee_id") or ""):
                _refuse("not confirmed; nothing marked")
        count = accuse.mark_not_sent(args.dataset, args.mark_not_sent)
        if count:
            print(f"# sending it again: a running loop needs `uv run python -m auditclue.run tell {args.dataset} "
                  f"resend {open_[0].get('person_id') if open_ else args.mark_not_sent}`; loop stopped: accuse --send")
        print(f"{count} unknown attempt(s) for {args.mark_not_sent} marked as not recorded")
        return
    if args.withdraw or args.withdraw_requested:  # task 34
        if args.dataset != "final":
            print("refusing: only final accusations can be withdrawn", file=sys.stderr)
            sys.exit(2)
        if not (args.allow_final and args.confirm):
            print("refusing: withdrawing on final needs --allow-final and --confirm", file=sys.stderr)
            sys.exit(2)
        if args.withdraw and (args.send or args.replace or args.withdraw_requested):
            print("refusing: --withdraw runs on its own", file=sys.stderr)
            sys.exit(2)
        if args.withdraw_requested and not args.approvals:
            print("refusing: --withdraw-requested needs --approvals (the API server's approvals.jsonl)",
                  file=sys.stderr)
            sys.exit(2)
    if args.withdraw:
        try:
            results = accuse.withdraw_accusation(args.dataset, args.withdraw, load_settings(), allow_final=True,
                                                 confirm=True, authorised_by={"source": "cli",
                                                                              "by": "accuse --withdraw"})
        except (accuse.AccuseRefused, accuse.AccuseError) as exc:
            print(f"# not withdrawn: {exc}", file=sys.stderr)
            sys.exit(1)
        for r in results:
            print(f"# {r['accusation_id']}: {r['status'].replace('_', ' ')}"
                  + (f" (settled by {r['settled_by']})" if r.get("settled_by") else ""))
        return
    if args.out and (args.send or args.replace):
        print("refusing: --out never goes with --send or --replace (sending never writes an approval file)",
              file=sys.stderr)
        sys.exit(2)
    if args.reword and (args.send or args.out):
        print("refusing: a reworded text is never sendable (the rebuilt payload must equal the approved one)",
              file=sys.stderr)
        sys.exit(2)
    if args.replace and not (args.dataset == "final" and args.allow_final and args.confirm):
        print("refusing: --replace is final only and needs --allow-final and --confirm", file=sys.stderr)
        sys.exit(2)
    run_id = args.run_id
    if args.approvals and not run_id:
        snapshot = Path(args.approvals).with_name("snapshot.json")
        try:
            run_id = __import__("json").loads(snapshot.read_text(encoding="utf-8")).get("run_id")
        except (OSError, ValueError):
            run_id = None
        if not run_id:
            print("refusing: --approvals needs --run-id (or a snapshot.json next to it)", file=sys.stderr)
            sys.exit(2)
    approvals = accuse.ApprovalSource(approvals_path=args.approvals, approved_file=args.approved, run_id=run_id)
    try:
        if args.approved or args.approvals:
            approvals.load()  # fail early on damage; it is read again immediately before each send
        promotions = approvals.promotions()  # auditor promotions (server file only); re-read before each send
    except accuse.ApprovalsDamaged as exc:
        print(f"refusing everything: the approvals file is damaged ({exc})", file=sys.stderr)
        sys.exit(2)
    if args.approvals and args.dataset == "final" and (args.send or args.withdraw_requested):
        if not execute_requested_withdrawals(args.dataset, load_settings(), args.approvals) and \
                args.withdraw_requested and not args.send:
            sys.exit(1)
        if not args.send:
            return
    inv = _investigation(args)
    try:
        _prepare_free(inv, args.dataset)
        if args.replace:
            built = ready_payloads(inv, person=args.replace, promotions=promotions)
            if not built:
                print(f"# {args.replace} has no ready case")
                return
            cases, payload = built[0]
            # task 52: replacing withdraws a standing accusation: the operator types the employee number, as a
            # final send on a preview-file approval needs
            first = payload["reasoning"].split(". ")[0][:200]
            print(f"# FINAL REPLACE: {payload['name']}, {len(payload['transaction_ids'])} entries: {first}")
            typed = _typed(f"type the employee number of {payload['name']} to replace their accusation: ",
                           given=(args.employee_no or [None])[0], flag="--employee-no <N>")
            if typed != payload.get("employee_id"):
                print(f"# not replaced: {payload['name']} was not confirmed")
                return
            try:
                response = accuse.replace(inv.dataset, args.replace, payload, inv.settings, case=cases[0],
                                          also=cases[1:], approvals=approvals, allow_final=args.allow_final,
                                          confirm=args.confirm, accept_offline_approval=args.accept_offline_approval)
                print("# response:", response)
            except (accuse.AccuseRefused, accuse.AccuseError) as exc:
                print(f"# not replaced: {exc}")
                print("# the UI cannot approve a new text of an accused finding: correct it as withdraw "
                      "(accuse --withdraw) -> approve again in the UI -> accuse --send (RUNBOOK.md, Withdraw)")
            return
        llm = _llm(argparse.Namespace(no_llm=not args.reword), inv.settings) if not args.send else None
        accuse_ready(inv, send=args.send, allow_final=args.allow_final, confirm=args.confirm, llm=llm,
                     approvals=approvals, accept_offline_approval=args.accept_offline_approval, person=args.person,
                     out=args.out, promotions=promotions, employee_nos=args.employee_no or None)
    finally:
        inv.close()


# ---------------------------------------------------------------- auditor promotion (task 19a)


def _refuse(message: str) -> None:
    print(f"refusing: {message}", file=sys.stderr)
    sys.exit(2)


def _promotion_target(args: argparse.Namespace) -> tuple[Path, str]:
    """(the server's approvals file, the snapshot's run_id) for the run directory."""
    import json

    from auditclue import api

    run_dir = args.run_dir or Path("out") / args.dataset
    path = args.approvals_file or api.default_approvals_path(run_dir)
    if Path(path).resolve().is_relative_to(api.TESTS_DIR.resolve()):
        _refuse("the approvals file must not be inside the repository's tests/ directory")
    try:
        run_id = json.loads((run_dir / "snapshot.json").read_text(encoding="utf-8")).get("run_id")
    except (OSError, ValueError, AttributeError):
        run_id = None
    if not isinstance(run_id, str) or not run_id:
        _refuse(f"no snapshot.json with a run_id in {run_dir} (export the dataset first)")
    return Path(path), run_id


def _auditor_name(text: str) -> str:
    from auditclue import accuse

    name = (text or "").strip()
    if not name or len(name) > accuse.PROMOTED_BY_MAX or accuse.CONTROL_CHARS.search(name):
        _refuse(f"--by must name the auditor (1-{accuse.PROMOTED_BY_MAX} characters, one line)")
    return name


def cmd_cases_author(args: argparse.Namespace) -> None:
    """Task 78: record (or with --revoke, revoke) an auditor-authored finding in
    data/<dataset>/state/authored_findings.jsonl. Validated from files only (never opens the database). Sends nothing
    and authorises nothing: the next export shows it as a finding with a review note; it then needs review, the
    second factor and authorisation in the board like any finding."""
    from auditclue import authored

    if args.dataset == "final" and not args.allow_final:
        _refuse("dataset final needs --allow-final")
    by = _auditor_name(args.by)
    try:
        if args.revoke:
            authored.revoke(args.dataset, args.revoke, by=by)
            print(f"authored finding {args.revoke} revoked; the next export no longer shows it")
            return
        if not (args.person and args.employee_no and args.entries and args.documents and args.reasoning_file):
            _refuse("--person, --employee-no, --entries, --documents and --reasoning-file are required")
        reasoning = args.reasoning_file.read_text(encoding="utf-8").strip()
        split = lambda text: [t.strip() for t in text.split(",") if t.strip()]  # noqa: E731
        row = authored.make_row(args.dataset, person_id=args.person.strip(), employee_no=args.employee_no,
                                entry_ids=split(args.entries), document_ids=split(args.documents),
                                reasoning=reasoning, by=by)
        authored.author(args.dataset, row, snapshot=(args.run_dir or Path("out") / args.dataset) / "snapshot.json")
    except authored.AuthoringRefused as exc:
        _refuse(str(exc))
    print(f"authored finding {row['id']} recorded for {row['name']} ({row['person_id']}): "
          f"{len(row['entry_ids'])} entries, {len(row['document_ids'])} documents. Nothing was sent or authorised.")


def cmd_cases_promote(args: argparse.Namespace) -> None:
    """Promote one strong candidate by an explicit, recorded decision. Prints the case, every missing element and
    every check first, needs --ack-all and the person's employee number typed, then appends one `candidate_promoted`
    row to the server's approvals file. Sends nothing and authorises nothing."""
    import time

    from auditclue import accuse, api

    path, run_id = _promotion_target(args)
    problem = accuse.reason_problem(args.reason)
    if problem:
        _refuse(problem)
    by, reason = _auditor_name(args.by), args.reason.strip()
    inv = _investigation(args)
    try:
        _prepare_free(inv, args.dataset)
        case = next((c for c in inv.cases if c.hypothesis_id == args.hypothesis and c.person_id == args.person), None)
        if case is None:
            _refuse(f"{args.person} has no case on {args.hypothesis}")
        print("\n".join(_case_lines(case)))
        print("missing elements (the gate did not find them; with a promotion they rest on your judgement):")
        for label in accuse.missing_elements(case, inv.people) or ["(none named)"]:
            print(f"  - {label}")
        checks = accuse.promotion_checks(case)
        print("open checks and counter-facts you confirm having read (--ack-all):")
        for i, text in enumerate(checks, start=1):
            print(f"  {i}. {text}")
        if not checks:
            print("  (none)")
        for req in case.document_requests:
            if isinstance(req, dict):
                print(f"  document that would decide it: {req.get('kind') or 'document'}: {req.get('reason') or ''}")
        refusals = accuse.promotion_refusals(case, inv.people)
        if any(c.person_id == case.person_id and c.status == "ready" for c in inv.cases):
            refusals.append("the person already has a case that passed the evidence check (no promotion needed)")
        for text in refusals:
            print(f"never promotable as it stands: {text}")
        if refusals:
            _refuse("this case cannot be promoted")
        problem = accuse.reason_problem(args.reason, staff={p.person_id: p.name for p in inv.people.persons()},
                                        person_id=case.person_id)
        if problem:
            _refuse(problem)
        if not args.ack_all:
            _refuse("confirm with --ack-all that you read every check above")
        person = inv.people.by_id(case.person_id)
        if builtins.input is _BUILTIN_INPUT and not (sys.stdin and sys.stdin.isatty()):  # task 64: no flag, ever
            _refuse("promoting is a human decision typed at a terminal: there is no flag for it. Promote in the "
                    "board (Candidates, Promote to a finding), or a human runs this command in their own terminal")
        typed = input(f"type the employee number of {person.name} to promote this case: ").strip()
        if typed != person.employee_no:
            _refuse(f"{person.name} was not confirmed; nothing recorded")
        fingerprint = accuse.case_fingerprint(case)
        with api.ApprovalStore(path).session() as s:
            try:
                s.require_intact()
            except api.ApiError as exc:
                _refuse(exc.message)
            state = api._State(s.rows, run_id)
            standing = state.promotions.get((case.hypothesis_id, case.person_id))
            if standing is not None and standing.case_fingerprint == fingerprint:
                _refuse("this case is already promoted for its current evidence")
            if any(pid == case.person_id and hid != case.hypothesis_id for hid, pid in state.promotions):
                _refuse("this person already has a standing promotion on another hypothesis (one per person)")
            s.append(api.CandidatePromotedRow(
                v=1, at=api._iso(time.time()), run_id=run_id, type="candidate_promoted",
                hypothesis_id=case.hypothesis_id, person_id=case.person_id, case_fingerprint=fingerprint,
                promoted_by=by, reason=reason, acknowledged_checks=checks))
        print(f"promotion recorded in {path.name} for {person.name} ({case.person_id}) on {case.hypothesis_id}. "
              "Nothing was sent and nothing was authorised. The next export shows it as a finding flagged "
              "'promoted'; it then needs review, the second factor and authorisation like any finding, and "
              "`accuse --send --approvals` sends it only while this promotion still matches the evidence.")
    finally:
        inv.close()


def cmd_cases_revoke_promotion(args: argparse.Namespace) -> None:
    """Revoke a standing promotion (and any pending authorisation of its finding in the current snapshot)."""
    import time

    from auditclue import api

    path, run_id = _promotion_target(args)
    by, reason = _auditor_name(args.by), (args.reason or "").strip()
    if not reason or api.CONTROL_CHARS.search(reason):
        _refuse("--reason must say why (one line)")
    run_dir = args.run_dir or Path("out") / args.dataset
    try:
        snap = api._parse_snapshot((run_dir / "snapshot.json").read_bytes())
    except (OSError, ValueError):
        snap = None
    with api.ApprovalStore(path).session() as s:
        try:
            s.require_intact()
        except api.ApiError as exc:
            _refuse(exc.message)
        state = api._State(s.rows, run_id)
        if (args.hypothesis, args.person) not in state.promotions:
            _refuse(f"{args.person} has no standing promotion on {args.hypothesis}")
        # void every pending authorisation of the person's finding from the approvals rows alone (the adapter's
        # finding id is F-<person>), plus the snapshot's promoted finding when the snapshot validates
        finding_ids = {f"F-{args.person}"}
        for f in (snap.findings if snap is not None and snap.run_id == run_id else []):
            if f.promoted and f.hypothesis_id == args.hypothesis and f.person_id == args.person:
                finding_ids.add(f.finding_id)
        for fid in sorted(finding_ids):
            auth = state.auth.get(fid)
            if auth is not None:
                s.append(api.AuthorizationRevokedRow(v=1, at=api._iso(time.time()), run_id=run_id,
                                                     type="authorization_revoked", finding_id=fid,
                                                     fingerprint=auth.fingerprints[fid], batch_id=auth.batch_id,
                                                     reason=f"promotion revoked: {reason}"))
        s.append(api.CandidatePromotionRevokedRow(v=1, at=api._iso(time.time()), run_id=run_id,
                                                  type="candidate_promotion_revoked", hypothesis_id=args.hypothesis,
                                                  person_id=args.person, revoked_by=by, reason=reason))
    print(f"promotion of {args.person} on {args.hypothesis} revoked in {path.name}; the sender will not send it.")


def cmd_score(args: argparse.Namespace) -> None:
    from auditclue import accuse

    result = accuse.score(args.dataset, load_settings())
    print(f"found {result['found']} of {result['culprits']}; wrong {result['wrong']}; units {result['units']}")
    for row in result["accusations"]:
        mark = {True: "correct", False: "wrong", None: "pending"}[row["correct"]]
        matched = f" {row['entries_matched']}/{row['entries_cited']} entries" if row["entries_matched"] else ""
        print(f"  {row['at'] or '-'} {row['name'] or '?'}: {mark}{matched} ({row['entries']} entries cited, "
              f"{row['source']})")


def _investigation_parsers(commands) -> None:
    for name, func, text in (("coverage", cmd_coverage, "ledger coverage report (free)"),
                             ("leads", cmd_leads, "ledger leads (free)"),
                             ("prepare", cmd_prepare, "everything computable without spending"),
                             ("score", cmd_score, "practice score from both accusation logs")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("dataset", choices=DATASETS)
        sub.set_defaults(func=func)
    for name, func, text in (("step", cmd_step, "one selector choice, request, read and rebuild (metered)"),
                             ("run", cmd_run, "steps until the selector stops or the cap is reached (metered)")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("dataset", choices=DATASETS)
        sub.add_argument("--unit-cap", type=int, required=True, help="maximum total units ever spent on this dataset")
        sub.add_argument("--dry-run", action="store_true", help="choose but request nothing")
        sub.add_argument("--no-llm", action="store_true", help="read documents without Gemini (PDFs stay pending)")
        sub.add_argument("--allow-final", action="store_true", help="permit requests to dataset final")
        sub.add_argument("--strategy", choices=("utility", "static", "random"), default="utility")
        sub.add_argument("--seed", type=int, default=0)
        sub.add_argument("--batch", type=int, default=5, help="entries requested per step before one rebuild "
                                                               "(each for a different hypothesis; 1 = one at a time)")
        sub.add_argument("--export-dir", type=Path, help="run directory for the API server (default: out/<dataset>)")
        sub.add_argument("--cover-budget", type=int, default=None, help="coverage requests (tier T_COVER: entries no "
                                                                        "finder flags, per ledger stratum) allowed "
                                                                        "over the dataset's life, served last "
                                                                        "(default: automatic, 2 per stratum found, at "
                                                                        "most 12; 0 = off)")
        sub.add_argument("--probe", action="store_true", help="the first batch of the dataset buys one entry per "
                                                              "scheme family (at most 8)")
        sub.add_argument("--rest-budget", type=int, default=None, help="requests for the single signals T2 does not "
                                                                      "take (tier T5, after the sweep and before the "
                                                                      "cover, each finder's next lead by strength; "
                                                                      "default: automatic, one per finder with such a "
                                                                      "lead, 5 to a tenth of the unit cap; 0 = off)")
        sub.add_argument("--unpause", action="append", default=[], metavar="FINDER",
                         help="resume a finder or tier the circuit breaker paused (logged; repeatable)")
        sub.add_argument("--sweep-budget", type=int, default=0, help="payee-sweep requests allowed over the dataset's "
                                                                     "life (tier T4; default 0 = no sweep)")
        sub.add_argument("--no-export", action="store_true", help="do not write the run directory")
        if name == "run":
            sub.add_argument("--max-steps", type=int, default=None)
            sub.add_argument("--serve", action="store_true",
                             help="task 56: keep the prepared investigation after the loop stops buying and serve "
                                  "until Ctrl-C: UI withdrawals (final), --send-approved sends, promotions and the "
                                  "`tell` inbox, between batches and every --poll seconds")
            sub.add_argument("--no-buy", action="store_true", help="with --serve: start without buying "
                                                                    "(`tell <dataset> resume-buying` starts it)")
            sub.add_argument("--send-approved", action="store_true",
                             help="with --serve: send, once each, every finding the UI authorised whose rebuilt "
                                  "text equals the authorised one (final: also --allow-final --confirm and the "
                                  "dataset name typed at start)")
            sub.add_argument("--approvals", type=Path, help="with --serve: the API server's approvals.jsonl")
            sub.add_argument("--run-id", help="the snapshot run_id whose approvals count (default: snapshot.json "
                                              "next to the approvals file)")
            sub.add_argument("--confirm", action="store_true", help="confirm sending and withdrawing on final")
            sub.add_argument("--confirm-dataset", metavar="NAME",
                             help="task 64: the dataset name the operator would type at start to let this loop send "
                                  "(final: `--confirm-dataset final`; needed without a terminal)")
            sub.add_argument("--accept-offline-approval", action="store_true",
                             help="final: accept server approvals recorded without a real second factor")
            sub.add_argument("--poll", type=float, default=5.0, help="seconds between polls while serving idle")
            sub.add_argument("--dry-batches", type=int, default=3,
                             help="stop after this many consecutive batches with no case status change, no new "
                                  "mismatch and no new established person fact (0 = never; run again to continue)")
        sub.set_defaults(func=func)
    export_parser = commands.add_parser("export", help="write snapshot.json, run.jsonl, documents and records for "
                                                       "the API server (free, offline)")
    export_parser.add_argument("dataset", choices=DATASETS)
    export_parser.add_argument("--out", type=Path, help="run directory (default: out/<dataset>)")
    export_parser.add_argument("--approvals-file", type=Path, help="the approvals file the API server writes "
                                                                   "(default: <run directory>/approvals.jsonl)")
    export_parser.set_defaults(func=cmd_export)
    plan_parser = commands.add_parser("plan", help="the next choices per strategy, requesting nothing")
    plan_parser.add_argument("dataset", choices=DATASETS)
    plan_parser.add_argument("--n", type=int, default=10)
    plan_parser.add_argument("--strategy", choices=("utility", "static", "random"), action="append")
    plan_parser.add_argument("--seed", type=int, default=0)
    plan_parser.add_argument("--batch", type=int, default=5, help="plan in batches of this size (as `run --batch`)")
    plan_parser.add_argument("--sweep-budget", type=int, default=0, help="payee-sweep requests to plan (tier T4)")
    plan_parser.add_argument("--show-skipped", action="store_true", help="list the leads that are not bought, and why")
    plan_parser.add_argument("--cover-budget", type=int, default=None, help="coverage requests to plan (tier T_COVER; "
                                                                             "default automatic, 0 = off)")
    plan_parser.add_argument("--rest-budget", type=int, default=None, help="remaining single signals to plan (tier T5; "
                                                                            "default automatic, 0 = off)")
    plan_parser.add_argument("--probe", action="store_true", help="plan the first batch as the probe batch (one "
                                                                   "entry per scheme family, at most 8)")
    plan_parser.add_argument("--people", action="store_true", help="list the 15 people with the most distinct weak "
                                                                    "signals (free; not used by the tiers)")
    plan_parser.set_defaults(func=cmd_plan)
    cases_parser = commands.add_parser("cases", help="case files with components, counters, gaps (free)")
    cases_parser.add_argument("dataset", choices=DATASETS)
    cases_parser.add_argument("--status", choices=("open", "strong_candidate", "ready", "cleared", "held"))
    cases_parser.set_defaults(func=cmd_cases)
    for name, func, text in (("promote", cmd_cases_promote, "`cases promote`: an auditor promotes one strong candidate "
                                                            "by a recorded decision (sends nothing)"),
                             ("revoke-promotion", cmd_cases_revoke_promotion,
                              "`cases revoke-promotion`: revoke a standing promotion (sends nothing)")):
        sub = commands.add_parser(f"cases-{name}", help=text)
        sub.add_argument("dataset", choices=DATASETS)
        sub.add_argument("--hypothesis", required=True, help="hypothesis id (H-...)")
        sub.add_argument("--person", required=True, help="person id")
        sub.add_argument("--by", required=True, help="the auditor's name, as recorded")
        sub.add_argument("--reason", required=True, help="the auditor's own words (promote: at least 30 characters, "
                                                         "quoted verbatim in the accusation)")
        sub.add_argument("--run-dir", type=Path, help="the run directory the API serves (default: out/<dataset>)")
        sub.add_argument("--approvals-file", type=Path, help="default: the API server's default for the run dir")
        if name == "promote":
            sub.add_argument("--ack-all", action="store_true", help="confirm you read every open check printed")
        sub.set_defaults(func=func)
    sub = commands.add_parser("cases-author", help="`cases author`: record an auditor-authored finding (task 78; "
                                                   "sends nothing)")
    sub.add_argument("dataset", choices=DATASETS)
    sub.add_argument("--person", help="person id (p-...)")
    sub.add_argument("--employee-no", help="the person's employee number")
    sub.add_argument("--entries", help="comma-separated entry ids (bought, in the PBC log)")
    sub.add_argument("--documents", help="comma-separated held document ids of those entries")
    sub.add_argument("--reasoning-file", type=Path, help="the accusation text, sent exactly as written")
    sub.add_argument("--by", required=True, help="the auditor's name, as recorded")
    sub.add_argument("--revoke", metavar="ID", help="revoke the standing authored finding ID instead")
    sub.add_argument("--run-dir", type=Path, help="the run directory the API serves (default: out/<dataset>)")
    sub.add_argument("--allow-final", action="store_true", help="permit dataset final")
    sub.set_defaults(func=cmd_cases_author)
    accuse_parser = commands.add_parser("accuse", help="print (or with --send, send) payloads for ready cases")
    accuse_parser.add_argument("dataset", choices=DATASETS)
    accuse_parser.add_argument("--send", action="store_true", help="send them (final also needs both flags below)")
    accuse_parser.add_argument("--allow-final", action="store_true")
    accuse_parser.add_argument("--confirm", action="store_true", help="confirm sending on final")
    accuse_parser.add_argument("--reword", action="store_true", help="let Gemini reword the reasoning (preview only)")
    accuse_parser.add_argument("--preview", action="store_true", help="print the payloads (the default without --send)")
    accuse_parser.add_argument("--out", type=Path, help="with --preview: write the payloads to approve to this file")
    accuse_parser.add_argument("--approved", type=Path, help="a preview file the auditor approved")
    accuse_parser.add_argument("--approvals", type=Path, help="the API server's approvals.jsonl")
    accuse_parser.add_argument("--run-id", help="the snapshot run_id whose approvals count (default: snapshot.json "
                                                "next to the approvals file)")
    accuse_parser.add_argument("--accept-offline-approval", action="store_true",
                               help="final: accept server approvals recorded without a real second factor")
    accuse_parser.add_argument("--person", help="only this person ID")
    accuse_parser.add_argument("--employee-no", action="append", metavar="N",
                               help="task 64: the employee number the operator would type (--mark-not-sent, --replace, "
                                    "a send on an offline approval; repeatable, one per person); needed without a "
                                    "terminal")
    accuse_parser.add_argument("--mark-not-sent", metavar="PERSON",
                               help="after checking GET /accuse by hand: an unknown attempt for PERSON was not recorded")
    accuse_parser.add_argument("--replace", metavar="PERSON", help="final: withdraw PERSON's standing accusation and "
                                                                   "send the approved new one")
    accuse_parser.add_argument("--withdraw", metavar="ID_OR_PERSON",
                               help="final: withdraw the accusation we sent (accusation ID, person ID or employee "
                                    "number) at the organisers, without a replacement")
    accuse_parser.add_argument("--withdraw-requested", action="store_true",
                               help="final: withdraw at the organisers every accusation the auditor asked to "
                                    "withdraw in the UI (--approvals); --send does this first anyway")
    accuse_parser.set_defaults(func=cmd_accuse)


def cmd_clickhouse(args: argparse.Namespace) -> None:  # task 33: the embedded ClickHouse, made visible
    from auditclue.chlog import report

    print("\n".join(report(args.dataset)))


def _tell_parser(commands) -> None:
    sub = commands.add_parser("tell", help="task 56: queue a command for the running loop (run --serve); never "
                                           "opens the database")
    sub.add_argument("dataset", choices=DATASETS)
    which = sub.add_subparsers(dest="tell_command", required=True)
    request = which.add_parser("request", help="one targeted request through the PBC gateway (tier MANUAL)")
    request.add_argument("entry_id")
    request.add_argument("--reason", default="operator request", help="why (logged with the request)")
    request.add_argument("--unit-cap", type=int, default=None, help="raise the unit cap for this one request")
    which.add_parser("stop-buying", help="stop buying after the current batch; keep serving")
    resume = which.add_parser("resume-buying", help="buy again (optionally with a new cap or sweep budget)")
    resume.add_argument("--unit-cap", type=int, default=None)
    resume.add_argument("--sweep-budget", type=int, default=None)
    which.add_parser("export", help="export the run directory and the views now")
    resend = which.add_parser("resend", help="after `accuse --mark-not-sent`: let the loop send that person again")
    resend.add_argument("person", metavar="PERSON_ID")
    unpause = which.add_parser("unpause", help="resume a finder or tier the circuit breaker paused")
    unpause.add_argument("key", metavar="FINDER")
    note = which.add_parser("note", help="task 64: one line for the run log and the board: what the operator (agent) "
                                         "is doing and why")
    note.add_argument("text")
    note.add_argument("--by", default="agent", choices=("agent", "operator"), help="who writes it (default agent)")
    ack = which.add_parser("ack", help="task 64: mark an alert as seen (it stays open while its condition holds)")
    ack.add_argument("alert_id", metavar="ALERT_ID")
    sub.set_defaults(func=cmd_tell)
    status = commands.add_parser("status", help="task 64: what the loop is doing, from files only (never the "
                                                "database); raises and resolves alerts; exit 0 when readable")
    status.add_argument("dataset", choices=DATASETS)
    status.add_argument("--json", action="store_true", help="the full status as JSON")
    status.add_argument("--export-dir", type=Path, help="the run directory (default: the loop's, else out/<dataset>)")
    status.set_defaults(func=cmd_status)
    accept = commands.add_parser("accept-setting", help="task 56: record this shell's AUDIT_CLUE_REGISTER_COLUMNS "
                                                        "as the dataset's value (no database)")
    accept.add_argument("dataset", choices=DATASETS)
    accept.add_argument("name", metavar="SETTING")
    accept.set_defaults(func=cmd_accept_setting)


def _clickhouse_parser(commands) -> None:
    sub = commands.add_parser("clickhouse", help="chDB version, tables, and the query journal's totals (free)")
    sub.add_argument("dataset", choices=DATASETS)
    sub.set_defaults(func=cmd_clickhouse)


def cmd_opening(args: argparse.Namespace) -> None:  # task 36: which world we are in, before the first paid request
    from auditclue.opening import run

    run(args.dataset)


def _opening_parser(commands) -> None:
    sub = commands.add_parser("opening", help="the 09:15 opening report: which world we are in, how to split the "
                                              "first units (free, offline; writes state/opening.md and .json)")
    sub.add_argument("dataset", choices=DATASETS)
    sub.set_defaults(func=cmd_opening)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="auditclue")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest_parser = commands.add_parser("ingest", help="load ledger and records into chDB")
    ingest_parser.add_argument("dataset", choices=DATASETS)
    ingest_parser.set_defaults(func=cmd_ingest)
    pbc_parser = commands.add_parser("pbc", help="request PBC documents for ledger entries (metered)")
    pbc_parser.add_argument("dataset", choices=DATASETS)
    pbc_parser.add_argument("entry_ids", nargs="+", metavar="entry_id")
    pbc_parser.add_argument("--unit-cap", type=int, required=True, help="maximum total units ever spent on this dataset")
    pbc_parser.add_argument("--dry-run", action="store_true", help="show what would be requested; send nothing")
    pbc_parser.add_argument("--allow-final", action="store_true", help="permit requests to dataset final")
    pbc_parser.set_defaults(func=cmd_pbc)
    resolve_parser = commands.add_parser(
        "pbc-resolve", help="close a stuck pending PBC intent after comparing server and local units"
    )
    resolve_parser.add_argument("dataset", choices=DATASETS)
    resolve_parser.add_argument("key", help="the Idempotency-Key of the pending intent")
    resolve_parser.add_argument(
        "--charged", action="store_true", help="the server charged it: mark its IDs held with unknown documents"
    )
    resolve_parser.add_argument("--allow-final", action="store_true", help="permit dataset final")
    resolve_parser.set_defaults(func=cmd_pbc_resolve)
    _investigation_parsers(commands)
    _clickhouse_parser(commands)
    _opening_parser(commands)
    _tell_parser(commands)
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:2] in (["cases", "promote"], ["cases", "revoke-promotion"], ["cases", "author"]):  # `cases promote <dataset> ...`
        argv = [f"cases-{argv[1]}", *argv[2:]]
    args = parser.parse_args(argv)
    from auditclue.config import load_env_file
    from auditclue.ingest import SettingsChanged

    load_env_file()  # task 56: every process reads the same AUDIT_CLUE_* overrides (the shell still wins)
    try:
        args.func(args)
    except SettingsChanged as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
