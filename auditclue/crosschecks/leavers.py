"""Leaver cross-check: an employee the documents show as having left, who is paid after it, has activity
after it, or whose status was set back from a leaving status to active on or after the leave date.

Leaving is read only from a leave/termination date (not a leave of absence) or an HR action that ends
employment. HR actions are rows of a table with an action column, an effective date and an approver.
Status values and action types are matched as whole words (base.py vocabularies). The ledger is asked
whether anything naming the employee number was booked after the last payment; one approved settlement
run through payroll, with nothing booked after, is the innocent look-alike and is capped as explained.
"""

from datetime import date, timedelta
from decimal import Decimal

from auditclue.crosschecks.base import (
    ACTIVE_STATUS,
    LEAVING_ACTIONS,
    LEAVING_STATUS,
    MISSING,
    NEGATIONS,
    PAY_SOURCE_WORDS,
    STATUS_FIELDS,
    REHIRE,
    REHIRE_ACTIONS,
    SETTLEMENT,
    SETTLEMENT_RUN,
    Mismatch,
    Severity,
    crosscheck,
    fact_date,
    leaving_action,
    leaving_label,
    median_or_none,
    money,
    period_start,
    to_amount,
    to_date,
    words,
)
from auditclue.crosschecks.accounts import _old_new_text
from auditclue.crosschecks.context import Context


def _cell(details: dict[str, str], word: str) -> str | None:
    """The value of the first column whose header contains the word."""
    return next((v for k, v in details.items() if word in words(k)), None)


def hr_rows(ctx: Context) -> dict[str, list]:
    """HR action rows per employee: approvals in a table with an action column and an effective date."""
    rows: dict[str, list] = {}
    for f in ctx.by_kind.get("approved_by", []):
        if not f.details or _cell(f.details, "action") is None or _effective(f) is None:
            continue
        for pid in sorted(ctx.doc_subjects(f.document_id)):
            rows.setdefault(pid, []).append(f)
    return rows


def _action(f) -> set[str]:
    return words(_cell(f.details, "action"))


def _effective(f) -> date | None:
    return to_date(_cell(f.details, "effective"), f.document_id)


def _hr_amount(f) -> Decimal | None:
    return to_amount(_cell(f.details, "amount"))


def _hr_text(f) -> str:
    amount = _hr_amount(f)
    return (f"HR action {_cell(f.details, 'action')}{' of ' + money(amount) if amount else ''} effective "
            f"{_effective(f)} approved by {f.subject_name}")


def _leaving(ctx: Context, rows: dict[str, list]) -> dict[str, tuple[date, list, list[str]]]:
    found: dict[str, tuple[date, list, list[str]]] = {}

    def add(pid, day, fact, text):
        if pid and day is not None:
            old = found.get(pid)
            found[pid] = (day, [fact], [text]) if old is None else (min(old[0], day), old[1] + [fact], old[2] + [text])

    for f in ctx.by_kind.get("date", []):
        if leaving_label(f.label) and not f.details and (pid := ctx.resolve(f)):
            add(pid, fact_date(f), f, f"{f.label} {f.value} in the {ctx.doc_kind(f.document_id).replace('_', ' ')}")
    for f in ctx.by_kind.get("changed_by", []):
        if leaving_label(f.value) and ctx.person_name(f.counterparty):
            _, new = _old_new_text(f.details)
            add(f.counterparty, to_date(new, f.document_id), f, f"{f.value} set to {new} by {f.subject_name} on {f.date}")
    for pid, fs in rows.items():
        for f in fs:
            # leaving only when the action type as a whole means leaving, or when a leave date / leaving status
            # on the record corroborates an action that names leaving (never when negated)
            corroborated = pid in found and _action(f) & LEAVING_ACTIONS and not _action(f) & NEGATIONS
            if leaving_action(_cell(f.details, "action")) or corroborated:
                add(pid, _effective(f), f, _hr_text(f))
    return found


def _rights_text(ctx: Context, change) -> str:
    rights = ctx.ledger.rights() if ctx.ledger is not None else {}
    if not rights:
        return ""
    field = words(change.value) - {"ref", "id"}
    allowed = sorted({title for title, held in rights.items() for r in held if field and field <= words(r)})
    person = ctx.person(ctx.resolve(change))
    title = person.title if person else "?"
    right = " ".join(sorted(field))
    if allowed:
        return (f"the access rights allow {', '.join(allowed)} to change {right} "
                f"({change.subject_name} is a {title})")
    return f"no access right naming {right} was found ({change.subject_name} is a {title})"


def _cycle(days: list[date]) -> float:
    """Typical days between this person's payments (needs three dates); else a calendar month."""
    days = sorted(set(days))
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    return median_or_none(gaps) if len(days) >= 3 else 31


@crosscheck("leaver_paid_or_reactivated", needs=(("date", "changed_by", "approved_by"),),
            summary="An employee shown as having left is paid, active or reactivated after leaving.")
def leaver_paid_or_reactivated(ctx: Context) -> list[Mismatch]:
    """An employee shown as having left is paid after it, has activity after it, or is set back to active."""
    rows = hr_rows(ctx)
    found = []
    for pid, (leave_day, leave_facts, leave_words) in _leaving(ctx, rows).items():
        hr = rows.get(pid, [])
        if any(_action(f) & REHIRE_ACTIONS and (_effective(f) or leave_day) > leave_day for f in hr):
            continue  # a documented re-hire
        settlements = [f for f in hr if (_hr_amount(f) or 0) > 0 and ctx.resolve(f)]
        payments = {}
        for p in ctx.payments():
            if p.payee_pid == pid and p.day and p.source != "account_record":
                payments.setdefault((p.day, p.amount), p)
        all_days = [d for d, _ in payments]
        after = sorted(((d, a), p) for (d, a), p in payments.items() if d > leave_day)
        problems, explained_parts, facts = [], [], list(leave_facts)
        severity = Severity()
        settled_entries, settled_months, last_paid = set(), set(), None
        unexplained_pay = []
        for (day, amount), p in after:
            match = next((f for f in settlements if amount is not None and _hr_amount(f) == amount), None)
            last_paid = max(last_paid or day, day)
            if match is not None:
                explained_parts.append(f"the {day.isoformat()} payment of {money(amount)}"
                                       f"{' (' + p.entry + ')' if p.entry else ''} equals the {_hr_text(match)}")
                facts += [p.amount_fact or p.account_fact, match]
                settled_entries.add(p.entry)
                settled_months.add(day.strftime("%Y-%m"))
            else:
                unexplained_pay.append(((day, amount), p))
        if (len(unexplained_pay) == 1 and not explained_parts
                and (unexplained_pay[0][0][0] - leave_day) <= timedelta(days=_cycle(all_days))):
            (day, amount), p = unexplained_pay.pop()
            explained_parts.append(f"the only payment after leaving ({money(amount) if amount is not None else '?'} on "
                                   f"{day.isoformat()}) falls within one pay cycle of the leave date (final pay)")
            facts += [p.amount_fact or p.account_fact, p.date_fact]
            settled_entries.add(p.entry)
            settled_months.add(day.strftime("%Y-%m"))
        for (day, amount), p in unexplained_pay:
            facts += [p.amount_fact or p.account_fact, p.date_fact]
            problems.append(f"was paid {money(amount) if amount is not None else 'an amount'} on {day.isoformat()}"
                            f"{' (' + p.entry + ')' if p.entry else ''}, after leaving, with no approved HR action "
                            f"of that amount")
            severity.contradiction = max(severity.contradiction, 0.8)
        # status set back from a leaving status to active, on or after the leave date
        reactivations = []
        for f in ctx.by_kind.get("changed_by", []):
            field = words(f.value)
            if f.counterparty != pid or "status" not in field or not (field - {"status"}) or not (
                    field - {"status"} <= STATUS_FIELDS):  # payroll_status / employment_status, not parking_status
                continue
            old, new = _old_new_text(f.details)
            day = fact_date(f)
            if (day and day >= leave_day and words(old) & LEAVING_STATUS and words(new) & ACTIVE_STATUS
                    and not words(new) & NEGATIONS):
                reactivations.append(f)
                facts.append(f)
                problems.append(f"had {f.value} changed from {old} to {new} by {f.subject_name} on {f.date}")
                severity.contradiction = max(severity.contradiction, 0.5)
        # activity rows dated after leaving (timesheets): the settlement month is part of the settlement
        for f in ctx.by_kind.get("line", []):
            if ctx.resolve(f) != pid or not f.details or ctx.is_payment_doc(f.document_id):
                continue
            period = next((v for v in f.details.values() if (d := period_start(v)) and d > leave_day), None)
            busy = [v for v in f.details.values() if (a := to_amount(v)) is not None and a > 0 and v != period]
            if not (period and busy):
                continue
            facts.append(f)
            shown = ", ".join(f"{k} {v}" for k, v in f.details.items() if v in busy)
            kind = ctx.doc_kind(f.document_id).replace("_", " ")
            if set(f.details.values()) & settled_entries or period[:7] in settled_months:
                explained_parts.append(f"the {kind} row for {period} ({shown}) belongs to the settlement payment")
            else:
                problems.append(f"has a {kind} row for {period} ({shown})")
                severity.contradiction = max(severity.contradiction, 0.6)
        # the ledger: anything booked naming the employee number after the last payment held
        person = ctx.person(pid)
        ledger_text = ""
        if ctx.ledger is not None and person is not None and person.employee_no:
            since = last_paid or leave_day
            seen_entries = {p.entry for p in payments.values()}
            # only entries in the ledger source of the employee's own pay count as pay after leaving
            pay_sources = {r["source"] for e in seen_entries if e and (r := ctx.ledger.entry(e)) and r.get("source")}
            if not pay_sources:  # the pay entries are not in the ledger: only a source named as pay can stand in
                pay_sources = {src for src in ctx.ledger.sources_naming(person.employee_no, leave_day)
                               if words(src) & PAY_SOURCE_WORDS}
            later = [r for r in ctx.ledger.entries_mentioning(person.employee_no, since)
                     if r["entry_number"] not in seen_entries]
            pay_later = [r for r in later if r.get("source") in pay_sources]
            other_later = [r for r in later if r.get("source") not in pay_sources]
            listed = lambda rows: "; ".join(f"{r['entry_number']} on {r['posting_date']} ('{r['memo']}')" for r in rows)
            if pay_later:
                problems.append(f"the ledger shows later {', '.join(sorted(pay_sources))} entries naming employee number "
                                f"{person.employee_no}: {listed(pay_later)}")
                severity.contradiction = max(severity.contradiction, 0.8)
            elif not later:
                ledger_text = (f"the ledger shows no later entry naming employee number {person.employee_no} "
                               f"after {since.isoformat()}")
            elif pay_sources:
                ledger_text = (f"the ledger shows no later {', '.join(sorted(pay_sources))} entry naming employee "
                               f"number {person.employee_no} after {since.isoformat()}")
            else:
                ledger_text = (f"the ledger names employee number {person.employee_no} in later entries "
                               f"({listed(later)}), but the employee's pay entries are not in the ledger, so whether "
                               f"these are pay cannot be told")
                other_later = []
            if other_later:
                ledger_text += (f"{'; ' if ledger_text else ''}the ledger also names employee number "
                                f"{person.employee_no} later outside its pay entries (not pay after leaving): "
                                f"{listed(other_later)}")
        elif person is not None:
            ledger_text = "the ledger was not available to confirm that nothing was paid after"
        hard = [p for p in problems if not p.startswith("had ")]
        if not hard and not reactivations:
            continue  # only approved settlements or a final pay run: the innocent look-alike
        confirmed = ledger_text.startswith("the ledger shows no later")
        explained = not hard and bool(explained_parts) and confirmed
        severity.explained = explained
        candidates = [(ctx.resolve(f), "changed_by") for f in reactivations if ctx.resolve(f)]
        holders = {h.pid for (_, _), p in unexplained_pay for h in ctx.holders() if h.account == p.account and h.pid}
        personal = {c: {"benefit": c in holders} for c, _ in candidates}
        text = (f"{ctx.describe(pid)} left on {leave_day.isoformat()} ({'; '.join(dict.fromkeys(leave_words))}), but "
                + "; ".join(problems))
        if explained_parts:
            text += "; " + "; ".join(explained_parts)
        if ledger_text:
            text += f"; {ledger_text}"
        for f in reactivations:
            rights = _rights_text(ctx, f)
            if rights:
                text += f"; {rights}"
        if explained and reactivations:
            text += ("; every payment after leaving is explained by an approved settlement, so the status change "
                     "may only have been needed to run that settlement through payroll")
        if not candidates:
            text += ("; who recorded the activity or payment after the leave date is not shown by the documents held "
                     "(a change log or an approval of the timesheet or payroll run would show it)")
        innocent = ([SETTLEMENT_RUN] if reactivations else []) + [SETTLEMENT, REHIRE, MISSING]
        context = [(pid, "leaver")] + [(ctx.resolve(f), "set_leave_date" if f.kind == "changed_by" else f.kind)
                                       for f in leave_facts if ctx.resolve(f) and f.kind in ("changed_by", "approved_by")]
        context += [(ctx.resolve(f), "approved_by") for f in settlements]
        found.append(ctx.mismatch("leaver_paid_or_reactivated", facts, text + ".", severity, innocent,
                                  persons=candidates, context=context, counterparties=[pid], doc_context=False,
                                  auto_persons=False, person_components=personal))
    return found
