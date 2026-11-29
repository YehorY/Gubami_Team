"""S2 rules: signals computable from the ledger and the free records, before any document is bought.

Each rule is one SELECT returning (entry_number, subject_id, detail). A rule runs only when the tables,
company policies and rule parameters it needs exist; otherwise it is listed as disabled with the reason.
Rules only flag. They never decide who is responsible; that needs documents (S5-S7).

    level 1  statistical oddity            (points 1, at most 2 per hypothesis)
    level 2  control or policy violation   (points 3, at most 6)
    level 3  pattern indicating intent     (points 9, no cap)
    source   registry (free company records) | history (the ledger) -- independence is by source
"""

from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
import re

from chdb import session as chs

from auditclue.case_config import CaseConfig
from auditclue.checks import CheckList
from auditclue.config import case_dir
from auditclue.sql import quote, rows, table_exists

WEEKDAYS = {"monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4, "friday": 5, "saturday": 6, "sunday": 7}
OUTPUT_TABLES = ("flags",)


def _in(values) -> str:
    return "(" + ", ".join(quote(str(v)) for v in values) + ")"


def _parties(patterns_key: str, cfg: CaseConfig, rule_id: str) -> str:
    """entry_parties joined to entries, limited to the rule's pattern ids."""
    patterns = cfg.rule(rule_id)[patterns_key]
    return (
        "SELECT p.entry_number AS en, p.subject_key AS k, p.invoice AS i, p.employee_no AS n, p.ref AS ref, "
        "e.amount AS a, e.posting_date AS d, e.memo AS memo, e.accounts AS accounts "
        f"FROM entry_parties AS p INNER JOIN entries AS e ON e.entry_number = p.entry_number WHERE p.pattern_id IN {_in(patterns)}"
    )


def _person_of_employee_no(column: str) -> str:
    return f"if(ps.person_id != '', ps.person_id, concat('employee_no:', {column}))"


@dataclass(frozen=True)
class Rule:
    id: str
    scheme: str
    level: int
    source: str
    subject_type: str  # person | counterparty
    sql: Callable[[CaseConfig, chs.Session], str]
    needs_tables: tuple[str, ...] = ()
    needs_policies: tuple[str, ...] = ()
    needs_params: tuple[str, ...] = ()


def _self_approved() -> str:
    return ("SELECT entry_number AS en, preparer_id AS approver, posting_date AS d FROM entries "
            "WHERE preparer_id != '' AND preparer_id = approver_id")


def _self_approval(cfg, db):
    """Preparer approved their own entry. Entries inside a written delegation to that person are excluded
    respecting delegation scope (explicit whole-word whitelist):
    - broad scopes matching `broad_delegation_scopes` (default: standing journal, standing, full authority, all entries)
      as whole words cover all entries in window;
    - narrow or unknown scopes (including 'period-end close', 'general ledger close', 'small adjustments') cover
      internal closing journals only, NEVER third-party wires;
    set `exclude_delegated = false` in [rules.self_approval] to flag them anyway."""
    rule_cfg = cfg.rule("self_approval")
    if not rule_cfg.get("exclude_delegated", True):
        return f"SELECT en AS entry_number, approver AS subject_id, 'preparer approved their own entry' AS detail FROM ({_self_approved()})"
    broad_scopes = [str(s).strip().lower() for s in rule_cfg.get("broad_delegation_scopes", ["standing journal", "standing", "full authority", "all entries"]) if str(s).strip()]
    if broad_scopes:
        pattern = "(^|[^a-z0-9])(" + "|".join(re.escape(tok) for tok in broad_scopes) + ")($|[^a-z0-9])"
        broad_cond = f"match(lowerUTF8(dl.scope), {quote(pattern)})"
    else:
        broad_cond = "0"
    return (
        "SELECT s.en AS entry_number, s.approver AS subject_id, "
        "'preparer approved their own entry, outside any applicable delegation window' AS detail "
        f"FROM ({_self_approved()}) AS s WHERE s.en NOT IN ("
        f"SELECT s2.en FROM ({_self_approved()}) AS s2 INNER JOIN ({_delegations(db)}) AS dl ON dl.to_id = s2.approver "
        "LEFT ANY JOIN entry_parties AS ep ON ep.entry_number = s2.en "
        "WHERE s2.d BETWEEN dl.d1 AND dl.d2 "
        f"AND (({broad_cond}) OR ep.subject_kind = 'internal'))"
    )


def _payroll_fixed_above_norm(cfg, db):
    """New hires paid the same amount every month, well above established colleagues with the same title
    (practice: exactly the two ghost employees behind a correct accusation). Norm = median monthly pay of
    colleagues paid since the ledger's first payroll month."""
    p = cfg.rule("payroll_fixed_above_norm")
    return (
        f"WITH pr AS ({_parties('payroll_patterns', cfg, 'payroll_fixed_above_norm')}), "
        "first AS (SELECT min(ref) AS m FROM pr), "
        "emp AS (SELECT n, min(ref) AS start, uniqExact(a) AS amounts, count() AS months, avg(toFloat64(a)) AS pay FROM pr GROUP BY n), "
        "norm AS (SELECT ps.title AS title, median(emp.pay) AS med, count() AS peers FROM emp "
        "  INNER JOIN persons AS ps ON ps.employee_no = emp.n WHERE emp.start = (SELECT m FROM first) GROUP BY ps.title) "
        f"SELECT pr.en AS entry_number, {_person_of_employee_no('pr.n')} AS subject_id, "
        "concat('fixed pay ', toString(round(emp.pay, 2)), ' every month since ', emp.start, ', ', "
        "toString(round(emp.pay / norm.med, 2)), 'x the median of ', toString(norm.peers), ' ', norm.title, ' colleagues') AS detail "
        "FROM pr INNER JOIN emp ON emp.n = pr.n INNER JOIN persons AS ps ON ps.employee_no = pr.n "
        "INNER JOIN norm ON norm.title = ps.title "
        f"WHERE emp.start > (SELECT m FROM first) AND emp.amounts = 1 AND emp.months >= {int(p['min_months'])} "
        f"AND norm.peers >= {int(p['min_peers'])} AND emp.pay >= norm.med * {float(p['ratio'])}"
    )


def _delegations(db) -> str:
    if table_exists(db, "delegations"):
        return "SELECT extract(`to`, 'p-[0-9]+') AS to_id, toDate(valid_from) AS d1, toDate(valid_to) AS d2, scope FROM delegations"
    return "SELECT '' AS to_id, toDate('1970-01-01') AS d1, toDate('1970-01-01') AS d2, '' AS scope WHERE 0"


def _over_limit_entries() -> str:
    return (
        "SELECT e.entry_number AS en, e.approver_id AS approver, e.posting_date AS d, e.amount AS a, "
        "pr.approval_limit AS lim, pr.authority_role AS role FROM entries AS e INNER JOIN persons AS pr "
        "ON pr.person_id = e.approver_id WHERE e.approver_id != '' AND isNotNull(toFloat64OrNull(pr.approval_limit)) "
        "AND toFloat64(e.amount) > toFloat64OrNull(pr.approval_limit)"
    )


def _approval_over_limit(cfg, db):
    return (
        f"SELECT o.en AS entry_number, o.approver AS subject_id, "
        "format('amount {} above approver limit {} ({}); no delegation valid on {}', toString(o.a), o.lim, o.role, toString(o.d)) AS detail "
        f"FROM ({_over_limit_entries()}) AS o WHERE o.en NOT IN ("
        f"SELECT o2.en FROM ({_over_limit_entries()}) AS o2 INNER JOIN ({_delegations(db)}) AS dl ON dl.to_id = o2.approver "
        "WHERE o2.d BETWEEN dl.d1 AND dl.d2)"
    )


def _unregistered_payee(cfg, db):
    statutory = cfg.rule("unregistered_payee").get("statutory_refs", [])
    exclude = f" AND p.ref NOT IN {_in(statutory)}" if statutory else ""
    return (
        "SELECT p.entry_number AS entry_number, p.subject_key AS subject_id, "
        "format('{} ({}) is not in the supplier, customer or staff list', s.subject_name, toString(p.source)) AS detail "
        "FROM entry_parties AS p INNER JOIN subjects AS s ON s.subject_key = p.subject_key AND s.subject_kind = p.subject_kind "
        f"WHERE s.in_registry = 0 AND p.subject_kind IN ('supplier', 'payee'){exclude}"
    )


def _invoice_payment_pairs(cfg, rule_id):
    return (
        f"inv AS (SELECT k, i, min(d) AS d, any(en) AS inv_en FROM ({_parties('invoice_patterns', cfg, rule_id)}) GROUP BY k, i), "
        f"pay AS ({_parties('payment_patterns', cfg, rule_id)})"
    )


def _fast_payment(cfg, db):
    q = float(cfg.rule("fast_payment")["quantile"])
    return (
        f"WITH {_invoice_payment_pairs(cfg, 'fast_payment')}, "
        "m AS (SELECT pay.k AS k, pay.i AS i, inv.inv_en AS inv_en, pay.en AS pay_en, dateDiff('day', inv.d, pay.d) AS days "
        "FROM pay INNER JOIN inv ON pay.k = inv.k AND pay.i = inv.i) "
        # Only the payment entry is flagged (the invoice entry is named in the detail), so exposure counts it once.
        "SELECT m.pay_en AS entry_number, m.k AS subject_id, "
        f"format('invoice {{}} (entry {{}}) paid after {{}} days; company {q} quantile is {{}} days', "
        "m.i, m.inv_en, toString(m.days), toString(th.t)) AS detail "
        f"FROM m CROSS JOIN (SELECT quantileExact({q})(days) AS t FROM m) AS th WHERE m.days <= th.t"
    )


def _payment_without_invoice(cfg, db):
    return (
        f"WITH {_invoice_payment_pairs(cfg, 'payment_without_invoice')} "
        "SELECT pay.en AS entry_number, pay.k AS subject_id, "
        "format('payment for invoice {} with no AP invoice entry and no settled opening item', pay.i) AS detail "
        "FROM pay LEFT ANTI JOIN inv ON pay.k = inv.k AND pay.i = inv.i "
        "WHERE pay.en NOT IN (SELECT settled_by FROM opening_items WHERE settled_by != '')"
    )


def _duplicate_amount(cfg, db):
    p = cfg.rule("duplicate_amount")
    excluded_patterns = list(p.get("void_patterns", [])) + list(p.get("refund_patterns", []))
    excluded = (
        f"SELECT subject_key, invoice FROM entry_parties WHERE pattern_id IN {_in(excluded_patterns)}" if excluded_patterns
        else "SELECT '' AS subject_key, '' AS invoice WHERE 0"
    )
    return (
        f"WITH ap AS ({_parties('invoice_patterns', cfg, 'duplicate_amount')}) "
        "SELECT x.en AS entry_number, x.k AS subject_id, "
        "format('same amount {} as invoice {} of the same supplier, {} days apart', toString(x.a), y.i, "
        "toString(abs(dateDiff('day', x.d, y.d)))) AS detail "
        "FROM ap AS x INNER JOIN ap AS y ON x.k = y.k AND x.a = y.a "
        f"WHERE x.en != y.en AND abs(dateDiff('day', x.d, y.d)) <= {int(p['window_days'])} "
        f"AND (x.k, x.i) NOT IN ({excluded}) AND (y.k, y.i) NOT IN ({excluded})"
    )


def _payroll_after_final_pay(cfg, db):
    markers = "[" + ", ".join(quote(m) for m in cfg.rule("payroll_after_final_pay")["final_markers"]) + "]"
    return (
        f"WITH pr AS ({_parties('payroll_patterns', cfg, 'payroll_after_final_pay')}), "
        f"fin AS (SELECT n, min(ref) AS fm FROM pr WHERE multiSearchAnyCaseInsensitive(memo, {markers}) GROUP BY n) "
        f"SELECT pr.en AS entry_number, {_person_of_employee_no('pr.n')} AS subject_id, "
        "format('payroll for {} after final pay in {}', pr.ref, fin.fm) AS detail "
        "FROM pr INNER JOIN fin ON pr.n = fin.n LEFT ANY JOIN persons AS ps ON ps.employee_no = pr.n WHERE pr.ref > fin.fm"
    )


def _payroll_new_hire(cfg, db):
    """Employees whose payroll starts after the ledger's first payroll month and who never get a final pay:
    possible ghost employees (learned from practice feedback). Level 1: documents must confirm."""
    markers = "[" + ", ".join(quote(m) for m in cfg.rule("payroll_new_hire")["final_markers"]) + "]"
    return (
        f"WITH pr AS ({_parties('payroll_patterns', cfg, 'payroll_new_hire')}), "
        "first AS (SELECT min(ref) AS m FROM pr), "
        "emp AS (SELECT n, min(ref) AS start, countIf(multiSearchAnyCaseInsensitive(memo, " + markers + ")) AS finals "
        "FROM pr GROUP BY n) "
        f"SELECT pr.en AS entry_number, {_person_of_employee_no('pr.n')} AS subject_id, "
        "format('payroll since {} (ledger payroll starts {}), no final pay', emp.start, (SELECT m FROM first)) AS detail "
        "FROM pr INNER JOIN emp ON emp.n = pr.n LEFT ANY JOIN persons AS ps ON ps.employee_no = pr.n "
        "WHERE emp.start > (SELECT m FROM first) AND emp.finals = 0"
    )


def _expense_below_second_approval(cfg, db):
    p = cfg.rule("expense_below_second_approval")
    limit = float(cfg.policy("expense_second_approval_from"))
    low = limit * float(p["band_share"])
    band = f"toFloat64(c.a) >= {low} AND toFloat64(c.a) < {limit}"
    return (
        f"WITH c AS ({_parties('claim_patterns', cfg, 'expense_below_second_approval')}), "
        f"b AS (SELECT n FROM c WHERE {band} GROUP BY n HAVING count() >= {int(p['min_claims'])}) "
        f"SELECT c.en AS entry_number, {_person_of_employee_no('c.n')} AS subject_id, "
        f"format('claim {{}} just below the second-approval limit {limit}', toString(c.a)) AS detail "
        f"FROM c INNER JOIN b ON c.n = b.n LEFT ANY JOIN persons AS ps ON ps.employee_no = c.n WHERE {band}"
    )


def _expense_repeated_amounts(cfg, db):
    """Employees submitting repeated identical expense claim amounts (review finding: Leslie K. Dunman
    had 46 repeated amounts across 103 claims). Flags the repeated-amount claims once repeats >= min_repeats."""
    p = cfg.rule("expense_repeated_amounts")
    least = int(p["min_repeats"])
    return (
        f"WITH c AS ({_parties('claim_patterns', cfg, 'expense_repeated_amounts')}), "
        "emp AS (SELECT n, count() - uniqExact(a) AS repeats, count() AS total FROM c GROUP BY n HAVING repeats >= "
        f"{least}), "
        "dup_amt AS (SELECT n, a, count() AS k FROM c GROUP BY n, a HAVING k >= 2) "
        f"SELECT c.en AS entry_number, {_person_of_employee_no('c.n')} AS subject_id, "
        "concat('repeated claim amount ', toString(c.a), ' (', toString(dup_amt.k), 'x; ', "
        "toString(emp.repeats), ' repeated claims of ', toString(emp.total), ' total)') AS detail "
        "FROM c INNER JOIN emp ON emp.n = c.n INNER JOIN dup_amt ON dup_amt.n = c.n AND dup_amt.a = c.a "
        "LEFT ANY JOIN persons AS ps ON ps.employee_no = c.n"
    )


def _sales_without_shipment(cfg, db):
    p = cfg.rule("sales_without_shipment")
    return (
        f"WITH s AS ({_parties('sales_patterns', cfg, 'sales_without_shipment')}) "
        "SELECT s.en AS entry_number, s.k AS subject_id, format('goods invoice {} has no shipment entry', s.i) AS detail "
        f"FROM s WHERE arrayExists(x -> x LIKE {quote(p['goods_account_like'])}, s.accounts) "
        f"AND s.i NOT IN (SELECT invoice FROM entry_parties WHERE pattern_id IN {_in(p['shipment_patterns'])})"
    )


def _staff_paid_outside_payroll(cfg, db):
    return (
        "SELECT p.entry_number AS entry_number, s.registry_id AS subject_id, "
        "format('{} paid as {} via {} ({})', s.subject_name, toString(p.subject_kind), toString(p.source), p.ref) AS detail "
        "FROM entry_parties AS p INNER JOIN subjects AS s ON s.subject_key = p.subject_key AND s.subject_kind = p.subject_kind "
        "WHERE s.registry_kind = 'staff' AND p.subject_kind != 'employee'"
    )


def _capitalised_from_repair_supplier(cfg, db):
    p = cfg.rule("capitalised_from_repair_supplier")
    ap = _parties("invoice_patterns", cfg, "capitalised_from_repair_supplier")
    return (
        f"WITH ap AS ({ap}), "
        f"rep AS (SELECT DISTINCT k FROM ap WHERE arrayExists(x -> x LIKE {quote(p['repair_account_like'])}, accounts)) "
        "SELECT ap.en AS entry_number, ap.k AS subject_id, "
        "format('invoice {} capitalised; the same supplier also bills repairs', ap.i) AS detail "
        f"FROM ap WHERE arrayExists(x -> x LIKE {quote(p['asset_account_like'])}, ap.accounts) AND ap.k IN (SELECT k FROM rep)"
    )


def _off_cycle_payment(cfg, db):
    days = [WEEKDAYS[str(d).lower()] for d in cfg.policy("payment_run_weekdays")]
    return (
        f"WITH pay AS ({_parties('payment_patterns', cfg, 'off_cycle_payment')}) "
        "SELECT pay.en AS entry_number, pay.k AS subject_id, "
        "format('payment posted on weekday {} outside the payment runs', toString(toDayOfWeek(pay.d))) AS detail "
        f"FROM pay WHERE toDayOfWeek(pay.d) NOT IN ({', '.join(map(str, days))})"
    )


def _split_purchases(cfg, db):
    """Invoices from one supplier, approved by one person within a rolling `window_days` window, each below
    that approver's limit (and >= `min_share` x limit) but together at or above it (portal: "several orders
    just below an approval threshold, same supplier, same week")."""
    p = cfg.rule("split_purchases")
    days, least = int(p["window_days"]), int(p.get("min_invoices", 2))
    share = float(p.get("min_share", 0.0))  # each invoice at least this share of the limit ("just below" it)
    ap = _parties("invoice_patterns", cfg, "split_purchases")
    return (
        f"WITH ap AS (SELECT x.en AS en, x.k AS k, toFloat64(x.a) AS amt, x.d AS d, e.approver_id AS appr "
        f"  FROM ({ap}) AS x INNER JOIN entries AS e ON e.entry_number = x.en WHERE e.approver_id != ''), "
        "lim AS (SELECT person_id, toFloat64OrNull(approval_limit) AS l FROM persons "
        "  WHERE isNotNull(toFloat64OrNull(approval_limit)) AND toFloat64OrNull(approval_limit) > 0), "
        f"base AS (SELECT ap.en AS en, ap.k AS k, ap.appr AS appr, ap.d AS d, ap.amt AS amt, lim.l AS l "
        f"  FROM ap INNER JOIN lim ON lim.person_id = ap.appr WHERE ap.amt < lim.l AND ap.amt >= lim.l * {share}), "
        "anchors AS (SELECT DISTINCT k, appr, d, l FROM base), "
        f"g AS (SELECT a.k AS k, a.appr AS appr, a.d AS w, any(a.l) AS l, "
        "  uniqExact(b.en) AS n, sum(b.amt) AS total, groupUniqArray(b.en) AS ens "
        f"  FROM anchors AS a INNER JOIN base AS b ON b.k = a.k AND b.appr = a.appr "
        f"  AND b.d >= a.d AND b.d <= a.d + {days} GROUP BY a.k, a.appr, a.d "
        f"  HAVING n >= {least} AND total >= l) "
        "SELECT arrayJoin(g.ens) AS entry_number, g.k AS subject_id, "
        f"concat(toString(g.n), ' invoices within {days} days total ', toString(round(g.total, 2)), "
        "', each below approver ', g.appr, ' limit ', toString(g.l)) AS detail FROM g"
    )


def _period_end_reversal(cfg, db):
    """Sales booked just before year end that the same customer is credited for just after
    (portal: "revenue just before year-end that is reversed or credited just after")."""
    p = cfg.rule("period_end_reversal")
    ye, before, after = quote(str(p["year_end"])), int(p["days_before"]), int(p["days_after"])
    return (
        f"WITH s AS ({_parties('sales_patterns', cfg, 'period_end_reversal')}), "
        f"c AS ({_parties('credit_patterns', cfg, 'period_end_reversal')}), "
        f"late AS (SELECT k, groupArray(en) AS ens, sum(toFloat64(a)) AS amt FROM s "
        f"  WHERE d > toDate({ye}) - {before} AND d <= toDate({ye}) GROUP BY k), "
        f"rev AS (SELECT k, groupArray(en) AS ens, sum(toFloat64(a)) AS amt FROM c "
        f"  WHERE d > toDate({ye}) AND d <= toDate({ye}) + {after} GROUP BY k) "
        "SELECT arrayJoin(arrayConcat(late.ens, rev.ens)) AS entry_number, late.k AS subject_id, "
        f"concat('sales ', toString(round(late.amt, 2)), ' in the last {before} days before ', {ye}, "
        f"', credited ', toString(round(rev.amt, 2)), ' within {after} days after') AS detail "
        "FROM late INNER JOIN rev ON rev.k = late.k"
    )


RULES = (
    Rule("self_approval", "self_or_over_limit", 2, "history", "person", _self_approval),
    Rule("split_purchases", "split_purchases", 2, "history", "counterparty", _split_purchases, ("persons",),
         needs_params=("invoice_patterns", "window_days")),
    Rule("period_end_reversal", "period_end_sales", 2, "history", "counterparty", _period_end_reversal,
         needs_params=("sales_patterns", "credit_patterns", "year_end", "days_before", "days_after")),
    Rule("approval_over_limit", "self_or_over_limit", 2, "registry", "person", _approval_over_limit, ("persons",)),
    Rule("unregistered_payee", "phantom_supplier", 2, "registry", "counterparty", _unregistered_payee, ("subjects",)),
    Rule("fast_payment", "fast_payment", 1, "history", "counterparty", _fast_payment,
         needs_params=("invoice_patterns", "payment_patterns", "quantile")),
    Rule("payment_without_invoice", "unsupported_payment", 2, "history", "counterparty", _payment_without_invoice,
         ("opening_items",), needs_params=("invoice_patterns", "payment_patterns")),
    Rule("duplicate_amount", "duplicate_payments", 2, "history", "counterparty", _duplicate_amount,
         needs_params=("invoice_patterns", "window_days")),
    Rule("payroll_after_final_pay", "ghost_payroll", 3, "history", "person", _payroll_after_final_pay,
         needs_params=("payroll_patterns", "final_markers")),
    Rule("payroll_new_hire", "ghost_payroll", 1, "history", "person", _payroll_new_hire,
         needs_params=("payroll_patterns", "final_markers")),
    Rule("payroll_fixed_above_norm", "ghost_payroll", 2, "history", "person", _payroll_fixed_above_norm, ("persons",),
         needs_params=("payroll_patterns", "min_months", "min_peers", "ratio")),
    Rule("expense_below_second_approval", "expense_claims", 2, "history", "person", _expense_below_second_approval,
         needs_policies=("expense_second_approval_from",), needs_params=("claim_patterns", "band_share", "min_claims")),
    Rule("expense_repeated_amounts", "expense_claims", 1, "history", "person", _expense_repeated_amounts,
         needs_params=("claim_patterns", "min_repeats")),
    Rule("sales_without_shipment", "revenue_without_shipment", 1, "history", "counterparty", _sales_without_shipment,
         needs_policies=("goods_revenue_on_shipment",), needs_params=("sales_patterns", "shipment_patterns", "goods_account_like")),
    Rule("staff_paid_outside_payroll", "staff_payment", 2, "registry", "person", _staff_paid_outside_payroll, ("subjects",)),
    Rule("capitalised_from_repair_supplier", "costs_as_assets", 1, "history", "counterparty", _capitalised_from_repair_supplier,
         needs_params=("invoice_patterns", "asset_account_like", "repair_account_like")),
    Rule("off_cycle_payment", "off_cycle_payment", 1, "history", "counterparty", _off_cycle_payment,
         needs_policies=("payment_run_weekdays",), needs_params=("payment_patterns",)),
)


def _why_disabled(rule: Rule, cfg: CaseConfig, db: chs.Session) -> str | None:
    if rule.id not in cfg.rules:
        return "not enabled in the case config [rules]"
    missing_tables = [t for t in rule.needs_tables if not table_exists(db, t)]
    if missing_tables:
        return f"missing table(s) {missing_tables}"
    missing_policies = [p for p in rule.needs_policies if cfg.policy(p) is None]
    if missing_policies:
        return f"company policy not stated: {missing_policies}"
    missing_params = [p for p in rule.needs_params if p not in cfg.rule(rule.id)]
    if missing_params:
        return f"missing rule parameter(s) {missing_params}"
    return None


class _PolicyHtml(HTMLParser):
    """Extract visible `<h3>heading</h3>` -> section body text from policy HTMLs, ignoring `<style>`/`<script>`."""

    def __init__(self):
        super().__init__()
        self.skip = 0
        self.in_h3 = False
        self.h3_buf: list[str] = []
        self.current = ""
        self.sections: dict[str, list[str]] = {}

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script"):
            self.skip += 1
        elif not self.skip and tag == "h3":
            self.in_h3 = True
            self.h3_buf = []

    def handle_endtag(self, tag):
        if tag in ("style", "script"):
            self.skip = max(0, self.skip - 1)
        elif not self.skip and tag == "h3" and self.in_h3:
            self.in_h3 = False
            self.current = re.sub(r"\s+", " ", "".join(self.h3_buf)).strip().lower()
            self.sections.setdefault(self.current, [])

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_h3:
            self.h3_buf.append(data)
        elif self.current:
            self.sections[self.current].append(data)


POLICY_SECTION_HINTS = {
    "expense_second_approval_from": "second approval",
    "expense_receipt_required_from": "receipt required",
    "payment_run_weekdays": "payment runs",
    "goods_revenue_on_shipment": "goods",
}


def _parse_policy_sections(html: str) -> dict[str, str]:
    parser = _PolicyHtml()
    parser.feed(html)
    parser.close()
    return {k: re.sub(r"\s+", " ", " ".join(v)).strip().lower() for k, v in parser.sections.items()}


def _verify_policies_against_records(cfg: CaseConfig, checks: CheckList) -> None:
    """Verify `[policies.*]` against visible `<h3>` sections of `records/policy/POL-*.html` (ignoring CSS `<style>`).

    - Missing/renamed policy HTML files emit a warning (`policy_files_present`) rather than stopping S2.
    - Stale numbers, added/changed payment weekdays, or altered shipment rules raise an error (`policies_match_records`).
    """
    mismatches = []
    missing_files = []
    unknown_headings = []
    rec_root = case_dir(cfg.dataset) / "records"
    if (rec_root / "policy").is_dir():
        for key, entry in (cfg.policies or {}).items():
            ref = str(entry.ref if hasattr(entry, "ref") else entry.get("ref", ""))
            rel = ref.split(":", 1)[0].strip()
            if not rel or not rel.endswith(".html"):
                continue
            html_path = rec_root / rel
            if not html_path.is_file():
                missing_files.append(f"{key}: {rel}")
                continue
            sections = _parse_policy_sections(html_path.read_text(encoding="utf-8", errors="replace"))
            hint = POLICY_SECTION_HINTS.get(key, key.replace("_", " ").lower())
            matched_passages = [body for h, body in sections.items() if hint in h]
            if not matched_passages:
                unknown_headings.append(f"{key}: section matching {hint!r} not found in {rel} (found: {sorted(sections)[:6]})")
                continue
            passage = " ".join(matched_passages)
            val = entry.value if hasattr(entry, "value") else entry.get("value")
            if isinstance(val, (int, float)):
                nums = [float(x.replace(",", "")) for x in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", passage)]
                if not any(abs(n - float(val)) < 1e-6 for n in nums):
                    mismatches.append(f"{key}={val!r} does not match {rel} ({passage!r})")
            elif isinstance(val, list):
                expected_days = {str(item).strip().lower() for item in val}
                if expected_days <= set(WEEKDAYS):
                    found_days = set(re.findall(r"[a-z]+", passage)) & set(WEEKDAYS)
                    if found_days != expected_days:
                        mismatches.append(f"{key}={sorted(expected_days)} does not match {rel} ({sorted(found_days)})")
                else:
                    missing_items = [str(item) for item in val if str(item).lower() not in passage]
                    if missing_items:
                        mismatches.append(f"{key} items {missing_items} not found in {rel}")
            elif key == "goods_revenue_on_shipment" and str(val).lower() == "yes":
                if "on shipment" not in passage:
                    mismatches.append(f"{key}='yes' ('on shipment') does not match {rel} ({passage!r})")
    checks.warn("policy_files_present", not missing_files, "; ".join(missing_files), missing_files)
    checks.warn("policy_headings_recognized", not unknown_headings, "; ".join(unknown_headings), unknown_headings)
    checks.error("policies_match_records", not mismatches, "; ".join(mismatches), mismatches)


def run_rules(db: chs.Session, cfg: CaseConfig) -> dict:
    checks = CheckList("S2")
    _verify_policies_against_records(cfg, checks)
    summary: dict = {"status": "running", "tables": {}, "metrics": {}}
    db.query("DROP TABLE IF EXISTS flags")
    db.query(
        "CREATE TABLE flags (flag_key String, rule_id LowCardinality(String), scheme LowCardinality(String), "
        "level UInt8, source LowCardinality(String), subject_type LowCardinality(String), subject_id String, "
        "entry_number String, detail String) ENGINE = MergeTree ORDER BY (subject_type, subject_id, rule_id, entry_number)"
    )
    report = []
    for rule in RULES:
        reason = _why_disabled(rule, cfg, db)
        if reason:
            report.append({"rule_id": rule.id, "status": "disabled", "reason": reason})
            continue
        db.query(
            f"INSERT INTO flags SELECT concat({quote(rule.id + ':')}, subject_id, ':', entry_number), "
            f"{quote(rule.id)}, {quote(rule.scheme)}, {rule.level}, {quote(rule.source)}, {quote(rule.subject_type)}, "
            f"subject_id, entry_number, any(detail) FROM ({rule.sql(cfg, db)}) GROUP BY subject_id, entry_number"
        )
        stats = rows(
            db,
            f"SELECT count() AS flags, uniqExact(entry_number) AS entries, uniqExact(subject_id) AS subjects "
            f"FROM flags WHERE rule_id = {quote(rule.id)}",
        )[0]
        report.append({"rule_id": rule.id, "status": "active", "scheme": rule.scheme, "level": rule.level,
                       "source": rule.source, **stats})

    if table_exists(db, "persons"):
        covered = rows(
            db,
            f"SELECT count() AS n FROM ({_over_limit_entries()}) AS o2 INNER JOIN ({_delegations(db)}) AS dl "
            "ON dl.to_id = o2.approver WHERE o2.d BETWEEN dl.d1 AND dl.d2",
        )[0]["n"]
        summary["metrics"]["over_limit_covered_by_delegation"] = covered
        summary["metrics"]["self_approval_covered_by_delegation"] = rows(
            db,
            f"SELECT count() AS n FROM ({_self_approved()}) AS s2 INNER JOIN ({_delegations(db)}) AS dl ON dl.to_id = s2.approver "
            "WHERE s2.d BETWEEN dl.d1 AND dl.d2",
        )[0]["n"]

    total = rows(db, "SELECT count() AS flags, uniqExact(flag_key) AS keys FROM flags")[0]
    dangling = rows(db, "SELECT count() AS n FROM flags LEFT ANTI JOIN entries ON flags.entry_number = entries.entry_number")[0]["n"]
    checks.error("flag_keys_unique", total["flags"] == total["keys"], f"{total['flags']} flags, {total['keys']} keys")
    checks.error("flags_reference_entries", dangling == 0, f"{dangling} flags cite unknown entries")
    disabled = [r for r in report if r["status"] == "disabled"]
    checks.warn("all_rules_active", not disabled, f"{len(disabled)} rule(s) disabled", disabled)
    silent = [r["rule_id"] for r in report if r["status"] == "active" and r["flags"] == 0]
    checks.warn("every_active_rule_flagged_something", not silent, f"no flags from {silent}" if silent else "")

    summary["tables"] = {"flags": total["flags"]}
    summary["metrics"].update(
        rules=report,
        flagged_entries=rows(db, "SELECT uniqExact(entry_number) AS n FROM flags")[0]["n"],
        flags_by_level={str(r["level"]): r["n"] for r in rows(db, "SELECT level, count() AS n FROM flags GROUP BY level ORDER BY level")},
    )
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    summary["status"] = "ok"
    return summary
