"""Task 43: which documents the organiser's system returns for each kind of entry, with the organiser's field names
(docs/cortea/document_kinds.md section 1). Shared documents (supplier file, customer file, person file, payee account)
use one key per subject, so they get one document ID, as the organiser's do; correspondence and change history get
one per entry.

Scheme overrides live in `entry.ref` (documented per key below) and in `world.messages` / `world.changes`.
"""

from __future__ import annotations

from datetime import timedelta

from tests.training import render as R

NONE = "None recorded"


def for_entry(w, e):
    kind = e.kind
    out = []
    if kind == "ap_invoice":
        out += ap_invoice_docs(w, e)
        pay = e.ref.get("payment")
        if pay is not None:
            out += payment_docs(w, pay)
        out += supplier_file(w, w.parties[e.ref["supplier"]], e.ref.get("payment"))
    elif kind == "ap_payment":
        out += payment_docs(w, e) + supplier_file(w, w.parties[e.ref["supplier"]], e)
    elif kind == "sale":
        out += sale_docs(w, e) + customer_file(w, w.parties[e.ref["customer"]], e.ref.get("rep"))
    elif kind == "cogs":
        out += delivery_docs(w, e) + customer_file(w, w.parties[e.ref["customer"]], e.ref["sale"].ref.get("rep"))
    elif kind == "receipt":
        out += receipt_docs(w, e) + customer_file(w, w.parties[e.ref["customer"]], e.ref["sale"].ref.get("rep"))
    elif kind == "credit":
        out += credit_docs(w, e) + customer_file(w, w.parties[e.ref["customer"]], e.ref["sale"].ref.get("rep"))
    elif kind == "claim":
        out += claim_docs(w, e) + person_file(w, e.ref["person"], expense=True)
    elif kind == "payslip":
        out += payslip_docs(w, e) + person_file(w, e.ref["person"], payroll=True)
    elif kind == "wire":
        out += wire_docs(w, e)
    elif kind in ("jv", "count", "writeoff"):
        out += [journal_voucher(w, e)]
        if kind == "count":
            out += count_docs(w, e)
        if kind == "writeoff" or e.ref.get("movements"):
            out += [movements(w, e)]
        for extra in e.ref.get("extra_docs", []):
            out.append(extra)
    elif kind == "bank":
        out += [journal_voucher(w, e), bank_statement(w, e, None, "Bank service charge", "-", "-", paid_in=False)]
    out += [correspondence(w, e), change_history(w, e)]
    out += e.ref.get("more_docs", [])
    return out


# ------------------------------------------------------------------ purchasing


def ap_invoice_docs(w, e):
    co, sup = w.co, w.parties[e.ref["supplier"]]
    items = e.ref["items"]
    rows = [[i, d, f"{q} each", R.money(u), R.money(q * u)] for i, d, q, u in items]
    po_items = e.ref.get("po_items") or items
    po_rows = [[i, d, f"{q} each", R.money(u), R.money(q * u)] for i, d, q, u in po_items]
    po_total = sum(q * u for _, _, q, u in po_items)
    addr = sup.address.split("; ")
    po = R.commercial(co, "Purchase order", [("No.", e.ref["po"]), ("Order date", w.d(e.ref.get("po_day", e.day - timedelta(days=7))))],
                      [("Supplier", sup.name, addr + [sup.reg]), ("Ship to", e.ref.get("ship_to", "Central stores"), [co.street, co.city])],
                      [("Supplier ID", sup.sid), ("Category", sup.category),
                       ("Requested by", w.ref(e.ref["requester"]) if e.ref.get("requester") else NONE),
                       ("Payment terms", f"{sup.terms} days"), ("Delivery terms", "DAP buyer site" if sup.category == "goods" else NONE)],
                      ["Item", "Description", "Quantity", "Unit price", "Amount"], po_rows, ("Order total", R.money(po_total)),
                      kind="purchase_order")
    inv = R.commercial(co, "Invoice", [("Invoice no.", e.ref["inv"]), ("Date", w.d(e.day))],
                       [("Bill to", co.name, [co.street, co.city])],
                       [("Purchase order", e.ref["po"]), ("Payment terms", f"{e.ref.get('invoice_terms', sup.terms)} days")],
                       ["Item", "Description", "Quantity", "Unit price", "Amount"], rows, ("Total due", R.money(e.amount)),
                       issuer=(sup.name, addr[0], addr[-1], sup.reg), kind="invoice")
    adj = [[a["what"], a["entry"].number, w.d(a["entry"].day), R.money(a["entry"].amount)] for a in e.ref.get("adjustments", [])]
    voucher = R.erp_form(co, "Accounts payable voucher", "Journal entry", e.number, [
        ("Invoice date", w.d(e.day)), ("Supplier", f"{sup.name} ({sup.sid})"), ("Supplier invoice", e.ref["inv"]),
        ("Purchase order", e.ref["po"]), ("Invoice amount", R.money(e.amount)),
        ("Duplicate check result", e.ref.get("dup_result", "clear")),
        ("Duplicate check overridden by", w.ref(e.ref["dup_override"]) if e.ref.get("dup_override") else NONE)],
        [(None, ["Later adjustment", "Journal entry", "Posted on", "Amount"], adj)])
    goods = sup.category == "goods"
    logger = e.ref.get("logger")
    log_rows = [[f"SL-{e.key:05d}", w.ref(logger), "BAY-04", "Road", "Central stores"]] if (goods and logger) else []
    item_rows = [[i, d, str(q)] for i, d, q, _ in items] if log_rows else []
    gr = R.mono(co, f"Goods receipt and stores log extract {e.ref['po']}", [
        ("Purchase order", e.ref["po"]), ("Accepted on", w.d(e.ref.get("accepted_on", e.day - timedelta(days=2)))),
        ("Supplier", sup.name), ("Category", sup.category),
        ("Accepted by", w.ref(e.ref["acceptor"]) if e.ref.get("acceptor") else NONE)],
        [(None, ["Stores log entry", "Logged by", "Bay", "Carrier", "Site"], log_rows),
         ("Items logged by stores", ["Item", "Description", "Quantity"], item_rows)])
    s = e.short
    return [(f"po-{e.number}", f"purchase_order-{s}.html", po), (f"si-{e.number}", f"supplier_invoice-{s}.html", inv),
            (f"apv-{e.number}", f"ap_voucher-{s}.html", voucher), (f"gr-{e.number}", f"goods_receipt-{s}.html", gr)]


def payment_docs(w, pay):
    co, sup = w.co, w.parties[pay.ref["supplier"]]
    inv = pay.ref["invoice"]
    acct = pay.ref["account"]
    pi = R.erp_form(co, "Payment run instruction", "Payment reference", pay.ref["payref"], [
        ("Payment date", w.d(pay.day)), ("Journal entry", pay.number), ("Payment run", str(300 + pay.day.timetuple().tm_yday)),
        ("Supplier", f"{sup.name} ({sup.sid})"), ("Supplier invoice", pay.ref.get("memo_inv") or inv.ref["inv"]),
        ("Purchase order", inv.ref["po"]), ("Beneficiary account", acct),
        ("Beneficiary account keyed manually by", w.ref(pay.ref["keyed_by"]) if pay.ref.get("keyed_by") else NONE),
        ("Amount", R.money(pay.amount))])
    holder = holder_of(w, acct)
    pc = R.commercial(co, "Payment confirmation", [("Reference", pay.ref["payref"]), ("Value date", w.d(pay.day))], [],
                      [("Account holder", co.name), ("Debited account", co.cash_acct), ("Beneficiary name", holder[0]),
                       ("Beneficiary account", acct), ("Beneficiary bank", holder[2])], issuer=(co.bank, "1 Bank Square", co.city, ""),
                      kind="payment_confirmation")
    s = pay.short
    return [(f"pi-{pay.number}", f"payment_instruction-{s}.html", pi), (f"pc-{pay.number}", f"payment_confirmation-{s}.html", pc),
            bank_statement(w, pay, None, "Supplier payment", holder[0], acct), *account_docs(w, acct, pay)]


def holder_of(w, acct):
    """(holder name, holder address, bank) of an account: a party's own, a person's payroll/expense account, or an
    override in w.accounts."""
    extra = getattr(w, "accounts", {}).get(acct)
    if extra:
        return extra
    for p in w.parties.values():
        if p.account == acct:
            h = p.holder or (p.name, p.address)
            return (h[0], h[1], p.bank)
    for p in w.people.values():
        if acct in (p.payroll_acct, p.expense_acct):
            return (p.name, p.home, "Harlan Commercial Bank")
    return ("Unknown holder", "-", "Harlan Commercial Bank")


def paid_account(w, e):
    if e.kind in ("ap_payment", "claim", "payslip"):
        return e.ref.get("account")
    if e.kind == "wire":
        return e.ref.get("account_override") or w.parties[e.ref["payee"]].account
    return None


def account_docs(w, acct, pay):
    co = w.co
    holder = holder_of(w, acct)
    first = min((x for x in w.entries if paid_account(w, x) == acct), key=lambda x: x.number, default=pay)
    setup = getattr(w, "payee_setup", {}).get(acct, {})
    ps = R.erp_form(co, "Payee setup record", "Account", acct, [
        ("Payee name as keyed", setup.get("name", holder[0])), ("Address as keyed", setup.get("address", holder[1])),
        ("Set up from", setup.get("from", "supplier master")), ("First paid on", w.d(first.day)),
        ("First payment", first.number),
        ("Account entered on that payment by", w.ref(setup["entered_by"]) if setup.get("entered_by") else NONE)])
    ah = R.erp_form(co, "Bank details on file", "Account", acct, [("Account holder", holder[0]),
                                                                     ("Holder address", holder[1]), ("Bank", holder[2])])
    return [(f"payee-{acct}", f"payee_setup-{acct}.html", ps), (f"holder-{acct}", f"account_holder-{acct}.html", ah)]


def supplier_file(w, sup, pay):
    co = w.co
    vm = R.csv_doc("Supplier master data", co.name, [("Number", sup.sid)], [(None, [
        "Supplier ID", "Name", "Remittance account", "Category", "Registry no", "Registered address", "Invoicing address",
        "Onboarded on", "Terms (days)", "Delivery terms"], [[sup.sid, sup.name, sup.account, sup.category, sup.reg,
                                                             sup.address, "-", sup.onboarded_on, str(sup.terms),
                                                             "DAP buyer site" if sup.category == "goods" else "-"]])])
    vch = R.csv_doc("Supplier bank detail change notices", co.name,
                    [("Supplier ID", sup.sid), ("Supplier", sup.name), ("Onboarded on", sup.onboarded_on)],
                    [(None, ["Effective on", "New remittance account", "Reason given"], [list(n) for n in sup.bank_notices])])
    contract = R.erp_form(co, "Supplier contract file", "Party ID", sup.sid, [("Party", sup.name)], [
        (None, ["Reference", "Contract type", "Signed on", "Term start", "Term end", "Contract value"],
         [list(c) for c in sup.contracts])])
    return [(f"vm-{sup.sid}", f"vendor_master-{sup.sid}.csv", vm), (f"reg-{sup.reg}", f"registry_extract-{sup.reg}.html", registry_doc(w, sup)),
            (f"scf-{sup.sid}", f"supplier_contract_file-{sup.sid}.html", contract),
            (f"vch-{sup.sid}", f"vendor_change_history-{sup.sid}.csv", vch)]


def registry_doc(w, party):
    return R.registry(w.co.registrar, party.reg, party.name, "Limited liability company", "2014-06-02", party.address,
                      party.owners, party.officers, owner_title="Members" if "LLC" in party.name else "Shareholders")


# ------------------------------------------------------------------ sales


def sale_docs(w, e):
    co, cust = w.co, w.parties[e.ref["customer"]]
    so = R.erp_form(co, "Sales order release record", "Sales order", e.ref["so"], [
        ("Customer", f"{cust.name} ({cust.sid})"), ("Customer order reference", f"CPO-{e.key:06d}"), ("Order type", "goods"),
        ("Sales representative", w.ref(e.ref["rep"])),
        ("Billing release overridden by", w.ref(e.ref["override_by"]) if e.ref.get("override_by") else NONE)],
        [(None, ["Item", "Description", "Quantity", "Unit price", "Amount"],
          [["P-01", "Standard product", "1 lot", R.money(e.amount), R.money(e.amount)]])], ("Net order value", R.money(e.amount)))
    ci = R.commercial(co, "Invoice", [("Invoice no.", e.ref["inv"]), ("Date", w.d(e.day))],
                      [("Bill to", cust.name, cust.address.split("; "))],
                      [("Customer ID", cust.sid), ("Sales order", e.ref["so"]), ("Payment terms", f"{cust.terms} days")],
                      ["Item", "Description", "Quantity", "Unit price", "Amount"],
                      [["P-01", "Standard product", "1 lot", R.money(e.amount), R.money(e.amount)]],
                      ("Total", R.money(e.amount)), kind="invoice")
    cogs = e.ref["cogs"]
    dr = R.csv_doc("Warehouse dispatch log extract", co.name, [("Sales order", e.ref["so"]), ("Customer invoice", e.ref["inv"]),
                                                                ("Order type", "goods")],
                   [(None, ["Delivery note", "Shipped on", "Carrier", "Site", "Journal entry"],
                     [[e.ref["dn"], cogs.day.isoformat(), "Road", "Central stores", cogs.number]])])
    s = e.short
    out = [(f"so-{e.number}", f"sales_order-{s}.html", so), (f"ci-{e.number}", f"customer_invoice-{s}.html", ci),
           (f"dr-{e.number}", f"dispatch_record-{s}.csv", dr)]
    if e.ref.get("receipt") is not None:
        out += receipt_docs(w, e.ref["receipt"], with_file=False)
    return out


def delivery_docs(w, e):
    co, sale = w.co, e.ref["sale"]
    cust = w.parties[e.ref["customer"]]
    dn = R.commercial(co, "Delivery note", [("No.", e.ref["dn"]), ("Shipped on", w.d(e.day))],
                      [("Deliver to", e.ref.get("deliver_to_name", cust.name), e.ref.get("deliver_to", cust.address).split("; "))],
                      [("Dispatched from", ["Central stores", co.street, co.city]), ("Sales order", sale.ref["so"]),
                       ("Customer invoice", sale.ref["inv"]), ("Carrier", "Road"), ("Delivery terms", "DAP buyer site"),
                       ("Released by", w.ref(e.ref["releaser"]) if e.ref.get("releaser") else NONE)],
                      ["Item", "Description", "Quantity"], [["P-01", "Standard product", "1 lot"]], kind="delivery_note")
    return [(f"dn-{e.number}", f"delivery_note-{e.short}.html", dn)]


def receipt_docs(w, e, with_file=True):
    co, cust = w.co, w.parties[e.ref["customer"]]
    acct = e.ref.get("payer_account") or cust.account
    payer = e.ref.get("payer_name") or cust.name
    ra = R.commercial(co, f"Bank credit advice {e.ref['rcpt']}", [("Reference", e.ref["rcpt"]), ("Value date", w.d(e.day))], [],
                      [("Credited account", co.cash_acct), ("Payer", f"{cust.name} ({cust.sid})"), ("Payer account", acct),
                       ("Payer bank", e.ref.get("payer_bank", cust.bank)), ("Customer invoice", e.ref["sale"].ref["inv"])],
                      issuer=(co.bank, "1 Bank Square", co.city, ""), kind="receipt_advice")
    return [(f"ra-{e.number}", f"receipt_advice-{e.short}.html", ra),
            bank_statement(w, e, None, "Customer receipt", payer, acct, paid_in=True)]


def credit_docs(w, e):
    co, cust = w.co, w.parties[e.ref["customer"]]
    cn = R.commercial(co, "Credit note", [("Credit note no.", e.ref["cn"]), ("Date", w.d(e.day))],
                      [("Bill to", cust.name, cust.address.split("; "))],
                      [("Customer ID", cust.sid), ("Customer invoice", e.ref["sale"].ref["inv"]), ("Reason", e.ref["reason"]),
                       ("Amount credited", R.money(e.amount))], kind="credit_note")
    return [(f"cn-{e.number}", f"credit_note-{e.short}.html", cn)]


def customer_file(w, cust, rep):
    co = w.co
    cm = R.csv_doc("Customer master data", co.name, [("Number", cust.sid)], [(None, [
        "Customer ID", "Name", "Bank account", "Terms (days)", "Registry no", "Registered address", "Billing address",
        "Delivery terms", "Account rep"], [[cust.sid, cust.name, cust.account, str(cust.terms), cust.reg, cust.address,
                                           cust.address, "DAP buyer site", w.ref(cust.rep) if cust.rep else "-"]])])
    contract = R.erp_form(co, "Customer contract file", "Party ID", cust.sid, [("Party", cust.name)], [
        (None, ["Reference", "Contract type", "Signed on", "Term start", "Term end", "Contract value"],
         [list(c) for c in cust.contracts])])
    out = [(f"cm-{cust.sid}", f"customer_master-{cust.sid}.csv", cm), (f"reg-{cust.reg}", f"registry_extract-{cust.reg}.html", registry_doc(w, cust)),
           (f"cf-{cust.sid}", f"contract_file-{cust.sid}.html", contract)]
    for pid in dict.fromkeys(x for x in (rep, cust.rep) if x):
        p = w.people[pid]
        if p.incentive:
            out.append((f"inc-{pid}", f"incentive_statement-{pid}.csv", incentive(w, p)))
    return out


def incentive(w, p):
    i = p.incentive
    return R.csv_doc("Incentive statement with credited invoices", w.co.name,
                     [("Employee number", p.empno), ("Employee", p.name), ("Person ID", p.pid), ("Title", p.title),
                      ("Department", p.dept)],
                     [(None, ["Period", "Prior year booked", "Target", "Booked", "Payout", "Paid in", "Credited after the period",
                              "Clawback due", "Clawback period"],
                       [[i["period"], f"{i['prior']:.2f}", f"{i['target']:.2f}", f"{i['booked']:.2f}", f"{i['payout']:.2f}",
                         i["paid_in"], f"{i['credited']:.2f}", f"{i['clawback']:.2f}", i.get("clawback_period", NONE)]]),
                      ("Invoices credited after the period", ["Period", "Invoice", "Net amount", "Credit note journal", "Credited on"],
                       [[i["period"], s.ref["inv"], f"{c.amount:.2f}", c.number, c.day.isoformat()] for s, c in i.get("rows", [])])])


# ------------------------------------------------------------------ people


def claim_docs(w, e):
    co, p = w.co, w.people[e.ref["person"]]
    lines = e.ref["claim_lines"]
    approver = e.approver
    cf = R.commercial(co, "Expense claim form", [("Claim", e.ref["claim"]), ("Submitted on", w.d(e.day - timedelta(days=3)))], [],
                      [("Claimant", p.name), ("Employee number", p.empno), ("Person ID", p.pid), ("Department", p.dept),
                       ("Approved by", w.ref(approver) if approver else NONE),
                       ("Reimbursed on", w.d(e.day)), ("Reimbursed to account", e.ref["account"]),
                       ("Later adjustments", NONE)],
                      ["Line", "Category", "Merchant", "Expense date", "Claimed", "Note"],
                      [[str(n), cat, m, w.d(e.day - timedelta(days=8)), R.money(c), "-"] for n, (cat, m, c, _) in enumerate(lines, 1)],
                      ("Total claimed", R.money(sum(c for _, _, c, _ in lines))), kind="claim_form")
    out = [(f"cf-{e.number}", f"claim_form-{e.short}.html", cf)]
    for n, (cat, m, c, rt) in enumerate(lines, 1):
        tax = round(rt * 0.06, 2)
        out.append((f"rc-{e.number}-{n}", f"expense_receipt-{e.short}.{n}.html",
                    R.receipt(m, "12 Market Street", w.co.city, f"R{e.key:05d}{n}", w.d(e.day - timedelta(days=8)), cat,
                              R.money(rt - tax), R.money(tax), R.money(rt))))
    out += account_docs(w, e.ref["account"], e)
    out.append(bank_statement(w, e, None, "Expense reimbursement", f"{p.name} ({p.pid})", e.ref["account"]))
    return out


def payslip_docs(w, e):
    co, p = w.co, w.people[e.ref["person"]]
    ps = R.commercial(co, "Payslip", [("No.", f"PAYSLIP-{e.ref['period']}-{p.empno}"), ("Pay date", w.d(e.day))],
                      [("Employee", p.name, p.home.split("; "))],
                      [("Employee number", p.empno), ("Person ID", p.pid), ("Title", p.title), ("Department", p.dept),
                       ("Pay period", e.ref["period"]), ("Pay type", e.ref["pay_type"]), ("Paid to account", e.ref["account"])],
                      ["Earnings", "Amount"], [["Basic pay", R.money(e.ref["gross"])]], ("Net pay", R.money(e.ref["net"])),
                      kind="payslip")
    return [(f"ps-{e.number}", f"payslip-{e.short}.html", ps), *account_docs(w, e.ref["account"], e),
            bank_statement(w, e, co.payroll_acct, "Salary payment", f"{p.name} ({p.pid})", e.ref["account"])]


def person_file(w, pid, expense=False, payroll=False):
    co, p = w.co, w.people[pid]
    pf = R.commercial(co, "Personnel file", [("Employee number", p.empno)], [],
                      [("Employee", p.name), ("Person ID", p.pid), ("Title", p.title), ("Department", p.dept), ("Role", p.role),
                       ("Site", p.site), ("Manager", w.ref(p.manager) if p.manager in w.people else NONE),
                       ("Hire date", p.hire), ("Leave date", p.leave or NONE), ("Approval limit", p.limit),
                       ("Home address", p.home), ("Payroll account", p.payroll_acct or NONE),
                       ("Expense reimbursement account", p.expense_acct or NONE), ("Monthly gross pay", R.money(p.gross))],
                      kind="personnel_file")
    pf = pf.replace("</body>", R._section("Emergency contacts and household", ["Contact", "Relationship", "Address"],
                                          [list(h) for h in p.household])
                    + R._section("HR actions", ["HR action", "Effective on", "Amount", "Approved by", "Reference"],
                                 [[a, eff, amt, w.ref(by) if by in w.people else by, ref] for a, eff, amt, by, ref in p.hr_actions])
                    + "</body>")
    out = [(f"pf-{pid}", f"personnel_file-{pid}.html", pf)]
    if expense:
        claims = [e for e in w.entries if e.kind == "claim" and e.ref["person"] == pid]
        out.append((f"ecl-{pid}", f"expense_claims_list-{pid}.csv", R.csv_doc(
            "Expense claims by employee", co.name, [("Employee number", p.empno), ("Name", p.name), ("Person ID", pid),
                                                    ("Page", "1"), ("Further pages", "no")],
            [(None, ["Claim", "Submitted on", "Amount", "Approved by", "Reimbursed on", "Journal entry"],
              [[c.ref["claim"], (c.day - timedelta(days=3)).isoformat(), f"{c.amount:.2f}",
                w.ref(c.approver) if c.approver else NONE, c.day.isoformat(), c.number] for c in claims])])))
    if payroll:
        slips = [e for e in w.entries if e.kind == "payslip" and e.ref["person"] == pid]
        rows = []
        for s in slips:
            if s.ref["period"] in p.no_timesheet:
                continue
            rows.append([s.ref["period"], str(p.timesheet.get(s.ref["period"], 160)), "0", "0", s.number])
        out.append((f"ts-{pid}", f"timesheet-{pid}.csv", R.csv_doc(
            "Timesheet and attendance summary", co.name, [("Employee number", p.empno), ("Name", p.name), ("Person ID", pid)],
            [(None, ["Period", "Regular hours", "Overtime hours", "Days absent", "Payslip journal"], rows)])))
        out.append((f"bch-{pid}", f"bank_change_history-{pid}.csv", R.csv_doc(
            "Payroll bank detail change history", co.name, [("Employee number", p.empno), ("Name", p.name), ("Person ID", pid)],
            [(None, ["Changed on", "Old account", "New account", "Request"], [list(b) for b in p.bank_changes])])))
    return out


# ------------------------------------------------------------------ general, wires, stock


def journal_voucher(w, e):
    co = w.co
    rows = [[a, f"{dr:.2f}" if dr else "", f"{cr:.2f}" if cr else ""] for a, dr, cr in e.lines]
    rows.append(["Total", f"{e.amount:.2f}", f"{e.amount:.2f}"])
    rev = e.ref.get("reverses")
    jv = R.csv_doc("Journal voucher", co.name, [
        ("Voucher", f"JV-{e.key:06d}"), ("Posting date", e.day.isoformat()), ("Journal entry", e.number),
        ("Journal type", e.ref.get("jtype", "payment" if e.kind == "wire" else "accrual")),
        ("Purpose", e.ref.get("purpose") or e.memo), ("Reason", e.ref.get("reason") or NONE),
        ("Prepared by", w.ref(e.preparer) if e.preparer in w.people else "SYSTEM"),
        ("Approved by", w.ref(e.approver) if e.approver in w.people else NONE), ("Approval route", "workflow"),
        ("Approval recorded by", w.ref(e.ref["recorded_by"]) if e.ref.get("recorded_by") else NONE),
        ("Reverses entry", rev.number if rev is not None else NONE)],
        [(None, ["Account", "Debit", "Credit"], rows)])
    return (f"jv-{e.number}", f"journal_voucher-{e.short}.csv", jv)


def wire_docs(w, e):
    co, payee = w.co, w.parties[e.ref["payee"]]
    acct = e.ref.get("account_override") or payee.account
    holder = holder_of(w, acct)
    wi = R.wire(co, e.ref["wref"], w.d(e.day), R.money(e.amount), [
        ("Journal entry", e.number), ("Voucher", f"JV-{e.key:06d}"), ("Debit account", co.cash_acct),
        ("Beneficiary name", payee.name), ("Beneficiary account", acct), ("Beneficiary bank", holder[2]),
        ("Purpose", e.ref["purpose"]), ("Prepared by", w.ref(e.preparer) if e.preparer else NONE),
        ("Approved by", w.ref(e.approver) if e.approver else NONE)], co.bank)
    # as on practice: a General wire returns payee setup and account holder but no registry extract; Property and
    # Treasury wires return the counterparty's registry extract and payee setup but no account holder
    docs = account_docs(w, acct, e)
    if e.source in ("Property", "Treasury"):
        docs = [docs[0], (f"reg-{payee.reg}", f"registry_extract-{payee.reg}.html", registry_doc(w, payee))]
    out = [journal_voucher(w, e), (f"wi-{e.number}", f"wire_instruction-{e.short}.html", wi), *docs,
           bank_statement(w, e, None, "Wire payment", holder[0], acct)]
    if e.ref.get("rent"):
        r = e.ref["rent"]
        out.append((f"ri-{e.number}", f"rent_invoice-{e.short}.html", R.commercial(
            co, "Rent invoice", [("No.", r["no"]), ("Date", w.d(e.day))], [("Bill to", co.name, [co.street, co.city])],
            [("Lease", r["lease"]), ("Premises", r["premises"]), ("Rent period", r["period"])], None, None,
            ("Total due", R.money(e.amount)), issuer=(payee.name, payee.address.split("; ")[0], payee.city, payee.reg),
            kind="rent_invoice")))
    return out


def count_docs(w, e):
    c = e.ref["count"]
    co = w.co
    rows = [[i, d, str(b), str(n), f"{u:.2f}", R.money((n - b) * u)] for i, d, b, n, u in c["lines"]]
    sheet = R.erp_form(co, "Stock count sheet", "Count", c["ref"], [
        ("Counted on", w.d(c["day"])), ("Site", c["site"]), ("Counted by", w.ref(c["by"])), ("Adjustment journal", e.number)],
        [(None, ["Item", "Description", "Book quantity", "Counted quantity", "Unit cost", "Variance"], rows)],
        ("Net variance", R.money(sum((n - b) * u for _, _, b, n, u in c["lines"]))))
    return [(f"sc-{c['ref']}", f"stock_count_sheet-{c['ref']}.html", sheet), movements(w, e)]


def movements(w, e):
    items = e.ref.get("items_filter") or sorted({m[3] for m in w.stock_moves})
    rows = [[d.isoformat(), mv, site, item, str(q), doc, (ent.number if ent is not None else "-")]
            for d, mv, site, item, q, doc, ent in sorted(w.stock_moves, key=lambda m: (m[0], m[3], m[1])) if item in items]
    start, end = w.start.isoformat(), w.end().isoformat()
    text = R.csv_doc("Stock movement listing", w.co.name, [("Period", f"{start}..{end}"), ("Period from", start),
                                                           ("Period to", end), ("Filter", "item=" + ",".join(items)),
                                                           ("Page", "1"), ("Further pages", "no")],
                     [(None, ["Date", "Movement", "Site", "Item", "Quantity", "Document", "Journal entry"], rows)])
    return (f"mv-{e.number}", f"stock_movements-{start}..{end}_item_{'_'.join(items)[:90]}.csv", text)


def bank_statement(w, e, account, description, counterparty, cp_account, paid_in=False):
    co = w.co
    account = account or co.cash_acct
    start, end = w.start.isoformat(), w.end().isoformat()
    row = [e.day.isoformat(), e.number, description, "-" if paid_in else f"{e.amount:.2f}", f"{e.amount:.2f}" if paid_in else "-",
           "-", counterparty, cp_account]
    text = R.csv_doc("Account statement extract", co.bank, [("Period", f"{start}..{end}"), ("Account", account),
                                                             ("Period from", start), ("Period to", end),
                                                             ("Filter", f"entry={e.short}"), ("Items shown", "all 1"),
                                                             ("Opening balance", "-")],
                     [(None, ["Date", "Journal entry", "Description", "Paid out", "Paid in", "Balance", "Counterparty", "Account"],
                       [row])])
    return (f"bs-{e.number}", f"bank_statement-{start}..{end}_entry_{e.short}.csv", text)


def correspondence(w, e):
    msgs = [(w.ref(f), w.ref(t), when, subj, body) for f, t, when, subj, body in w.messages.get(e.key, [])]
    searched = [e.number] + [str(v) for k, v in sorted(e.ref.items()) if k in ("inv", "po", "supplier", "customer", "claim", "so")]
    return (f"co-{e.number}", f"entry_correspondence-{e.short}.html", R.mail(w.co, e.number, searched, msgs))


def change_history(w, e):
    kv = [("Journal entry", e.number), ("Records", e.number), ("Further changes", "no")]
    sup = w.parties.get(e.ref.get("supplier") or e.ref.get("payee") or "")
    if sup is not None and sup.sid.startswith("sup-"):
        kv += [("Supplier onboarded on", sup.onboarded_on),
               ("Supplier onboarded by", w.ref(sup.onboarded_by) if sup.onboarded_by else NONE)]
    rows = [[when, w.ref(by), rec, rtype, fld, old, new] for when, by, rec, rtype, fld, old, new in w.changes.get(e.key, [])]
    tables = [(None, ["Changed at", "Changed by", "Record", "Record type", "Field", "Old value", "New value"], rows)]
    pid = e.ref.get("person")
    if pid and w.people[pid].hr_actions:
        tables.append(("HR actions on the employee record", ["HR action", "Effective on", "Amount", "Approved by", "Reference"],
                       [[a, eff, amt, w.ref(by) if by in w.people else by, ref] for a, eff, amt, by, ref in w.people[pid].hr_actions]))
    return (f"ch-{e.number}", f"entry_change_history-{e.short}.csv",
            R.csv_doc("Change history about a ledger entry", w.co.name, kv, tables))
