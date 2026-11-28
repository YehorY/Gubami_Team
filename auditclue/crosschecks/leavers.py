"""Leaver cross-check: an employee the documents show as having left, who is paid after it, has activity
after it, or whose status was set back to active.

Leaving is read from a leave date (personnel file, a change log setting it) or an HR action that ends
employment; the words that mean leaving, active and re-hire are listed in base.py. One final payment that
equals an approved HR action (severance, final pay) is the innocent look-alike, and so is a documented
re-hire.
"""

from collections import defaultdict
from datetime import date

from auditclue.crosschecks.base import (
    ACTIVE_WORDS,
    LEAVING_WORDS,
    MISSING,
    REHIRE,
    REHIRE_WORDS,
    SETTLEMENT,
    Mismatch,
    crosscheck,
    fact_date,
    has_word,
    money,
    period_start,
    to_amount,
    to_date,
)
from auditclue.crosschecks.accounts import _old_new_text, hr_action_name
from auditclue.crosschecks.context import Context


def _hr_rows(ctx: Context) -> dict[str, list]:
    """HR action rows per employee: approval facts in table rows of documents about that employee."""
    rows = defaultdict(list)
    for f in ctx.by_kind.get("approved_by", []) + ctx.by_kind.get("line", []):
        if not f.details or hr_action_name(ctx, f.details) == "an HR action":
            continue  # a row with no plain-text action cell (timesheet, statement) is not an HR action
        subjects = ctx.doc_subjects(f.document_id) | ({f.person_id} if f.person_id and f.kind == "line" else set())
        for pid in subjects:
            rows[pid].append(f)
    return rows


def _row_day(details: dict[str, str]) -> date | None:
    days = [d for v in details.values() if (d := to_date(v))]
    return min(days) if days else None


def _row_amount(details: dict[str, str]):
    amounts = [a for v in details.values() if (a := to_amount(v)) is not None and "." in v]
    return amounts[0] if len(amounts) == 1 else None


def _leaving(ctx: Context, hr_rows: dict[str, list]) -> dict[str, tuple[date, list, list[str]]]:
    """Employee -> (leave date, facts, plain words) from leave dates, leave-date changes and HR actions."""
    found: dict[str, tuple[date, list, list[str]]] = {}

    def add(pid, day, fact, words):
        if not pid or day is None:
            return
        old = found.get(pid)
        if old is None:
            found[pid] = (day, [fact], [words])
        else:
            found[pid] = (min(old[0], day), old[1] + [fact], old[2] + [words])

    for f in ctx.by_kind.get("date", []):
        if has_word(f.label, LEAVING_WORDS) and not f.details and (pid := ctx.resolve(f)):
            add(pid, fact_date(f), f, f"{f.label} {f.value} ({ctx.doc_kind(f.document_id).replace('_', ' ')})")
    for f in ctx.by_kind.get("changed_by", []):
        if has_word(f.value, LEAVING_WORDS) and ctx.person_name(f.counterparty):
            _, new = _old_new_text(f.details)
            add(f.counterparty, to_date(new), f, f"{f.value} set to {new} by {f.subject_name} on {f.date}")
    for pid, rows in hr_rows.items():
        for f in rows:
            if any(has_word(v, LEAVING_WORDS) for v in f.details.values() if v and not to_date(v)):
                add(pid, _row_day(f.details), f, f"HR action {hr_action_name(ctx, f.details)} effective "
                                                 f"{_row_day(f.details)}")
    return found


@crosscheck("leaver_paid_or_reactivated", needs=(("date", "changed_by", "approved_by"),),
            summary="An employee shown as having left is paid, active or reactivated after leaving.")
def leaver_paid_or_reactivated(ctx: Context) -> list[Mismatch]:
    """An employee shown as having left is paid after it, has activity after it, or is set back to active."""
    hr_rows = _hr_rows(ctx)
    found = []
    for pid, (leave_day, leave_facts, leave_words) in _leaving(ctx, hr_rows).items():
        rows = hr_rows.get(pid, [])
        if any(has_word(v, REHIRE_WORDS) for f in rows for v in f.details.values() if v and not to_date(v)
               and (_row_day(f.details) or leave_day) > leave_day):
            continue  # a documented re-hire
        settlements = [(f, _row_amount(f.details)) for f in rows if f.kind == "approved_by" and ctx.resolve(f)
                       and (_row_amount(f.details) or 0) > 0]
        parts, facts, candidates, severity = [], list(leave_facts), [], 0.0
        explained = []
        paid = {}
        for p in ctx.payments():
            if p.payee_pid == pid and p.day and p.day > leave_day and p.source != "account_record":
                paid.setdefault((p.day, p.amount), p)
        for (day, amount), p in sorted(paid.items(), key=lambda kv: kv[0][0]):
            match = next((f for f, a in settlements if amount is not None and a == amount), None)
            if match is not None:
                explained.append(f"the {day.isoformat()} payment of {money(amount)} equals HR action "
                                 f"{hr_action_name(ctx, match.details)} approved by {match.subject_name} "
                                 f"(effective {_row_day(match.details)})")
                facts += [p.amount_fact or p.account_fact, match]
                continue
            parts.append(f"was paid {money(amount) if amount is not None else 'an amount'} on {day.isoformat()}"
                         f"{' (' + p.entry + ')' if p.entry else ''}, after leaving, with no approved HR action of "
                         f"that amount")
            facts += [p.amount_fact or p.account_fact, p.date_fact]
            severity = max(severity, 0.55)
        for f in ctx.by_kind.get("changed_by", []):
            if f.counterparty != pid:
                continue
            old, new = _old_new_text(f.details)
            day = fact_date(f)
            if has_word(new, ACTIVE_WORDS) and (has_word(old, LEAVING_WORDS) or (day and day > leave_day)):
                parts.append(f"had {f.value} changed from {old or '-'} to {new} by {f.subject_name} on {f.date}")
                facts.append(f)
                severity = max(severity, 0.65)
        for f in ctx.by_kind.get("line", []):
            if ctx.resolve(f) != pid or not f.details or ctx.is_payment_doc(f.document_id) or f in rows:
                continue
            period = next((v for v in f.details.values() if (d := period_start(v)) and d > leave_day), None)
            busy = [v for v in f.details.values() if (a := to_amount(v)) is not None and a > 0 and v != period]
            if period and busy:
                parts.append(f"has a {ctx.doc_kind(f.document_id).replace('_', ' ')} row for {period} "
                             f"({', '.join(f'{k} {v}' for k, v in f.details.items() if v in busy)})")
                facts.append(f)
                severity = max(severity, 0.45)
        if not parts:
            continue
        severity += 0.1 * (len(parts) - 1)
        acted = [f for f in facts if f.kind in ("changed_by",) and not has_word(f.value, LEAVING_WORDS)]
        candidates = [(ctx.resolve(f), "changed_by") for f in acted if ctx.resolve(f)]
        text = (f"{ctx.describe(pid)} left on {leave_day.isoformat()} ({'; '.join(dict.fromkeys(leave_words))}), but "
                + "; ".join(parts))
        if explained:
            text += "; " + "; ".join(explained)
        if not candidates:
            text += ("; who recorded the activity or payment after the leave date is not shown by the documents held "
                     "(a change log or an approval of the timesheet or payroll run would show it)")
        context = [(pid, "leaver")] + [(ctx.resolve(f), "set_leave_date") for f in leave_facts
                                       if f.kind == "changed_by" and ctx.resolve(f)]
        found.append(ctx.mismatch("leaver_paid_or_reactivated", facts, text + ".", severity,
                                  [SETTLEMENT, REHIRE, MISSING], persons=candidates, context=context,
                                  counterparties=[pid], doc_context=False, auto_persons=False))
    return found
