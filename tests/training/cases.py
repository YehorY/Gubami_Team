"""Task 43: twelve training cases modelled on public fraud cases (docs/TRAINING_CASES.md), as small synthetic companies.

Each `case_Txx()` returns a finalised `World`: ordinary activity from `World.background`, the scheme, its honest twin
where the real case had one, at least two innocent look-alikes, and the ground truth (`world.truth`,
`world.innocents`). Every company, person, supplier and place is invented (not the real case's, not practice's).
The scheme mechanics follow the public case; the ledger shapes follow the organiser's practice conventions (sources,
memo styles, document kinds and field names) because that is what the Final company is generated with. The finders
were NOT read while writing these cases, so the shapes are not tuned to them.
"""

from __future__ import annotations

from datetime import date, timedelta

from tests.training import render as R
from tests.training.world import ACC, Co, Fmt, Innocent, Rnd, Truth, World

FIRST = ["Alma", "Bruno", "Celia", "Dario", "Edda", "Fabian", "Greta", "Hugo", "Ilse", "Jonas", "Kaja", "Linus", "Maren",
         "Nils", "Oda", "Piet", "Runa", "Sven", "Tilda", "Ulrik", "Vera", "Wim", "Xenia", "Yannick", "Zora", "Anouk",
         "Bastian", "Clio", "Dorian", "Elin"]
LAST = ["Quennell", "Abernathy", "Strickland", "Vantongeren", "Oyelaran", "Marchetti", "Lindqvist", "Okonkwo",
        "Halvorsen", "Desrosiers", "Kowalczyk", "Ferreira", "Nakashima", "Ballantyne", "Szabo", "Achterberg",
        "Rasmussen", "Delacroix", "Petrakis", "Ivarsson", "Montague", "Castellano", "Brennagh", "Thorvald",
        "Eriksdottir", "Gallagher", "Hollinger", "Jablonski", "Kerrigan", "Lombardi", "Mbeki", "Novak"]
INITIALS = "ABCDEFGHJKLMNPRSTVW"

ROLES = [  # key, title, dept, role, limit, gross
    ("ceo", "Chief executive officer", "Executive", "ceo", "Unlimited", 21000),
    ("cfo", "Chief financial officer", "Finance", "cfo", "Unlimited", 17000),
    ("ctrl", "Financial controller", "Finance", "controller", "250000.00", 11000),
    ("gl", "General ledger accountant", "Finance", "staff", "0.00", 5200),
    ("gl2", "Assistant controller", "Finance", "staff", "25000.00", 7600),
    ("apc1", "Accounts payable specialist", "Finance", "ap", "0.00", 3900),
    ("apc2", "Accounts payable specialist", "Finance", "ap", "0.00", 3800),
    ("aps", "Accounts payable supervisor", "Finance", "ap_sup", "10000.00", 5600),
    ("tre", "Treasury analyst", "Finance", "staff", "0.00", 5000),
    ("buy1", "Buyer", "Procurement", "staff", "25000.00", 4700),
    ("buy2", "Buyer", "Procurement", "staff", "25000.00", 4600),
    ("st1", "Stores clerk", "Operations", "staff", "0.00", 3300),
    ("st2", "Stores clerk", "Operations", "staff", "0.00", 3350),
    ("ops", "Operations manager", "Operations", "dept_mgr", "25000.00", 8200),
    ("rep1", "Account executive", "Sales", "staff", "0.00", 5100),
    ("rep2", "Account executive", "Sales", "staff", "0.00", 5150),
    ("rep3", "Account executive", "Sales", "staff", "0.00", 5050),
    ("sd", "Sales director", "Sales", "dept_mgr", "25000.00", 10500),
    ("hr", "HR officer", "Human resources", "staff", "0.00", 4900),
    ("pay", "Payroll specialist", "Human resources", "staff", "0.00", 4400),
    ("w1", "Machine operator", "Production", "staff", "0.00", 3400),
    ("w2", "Machine operator", "Production", "staff", "0.00", 3450),
    ("w3", "Production technician", "Production", "staff", "0.00", 3700),
]
MANAGER = {"cfo": "ceo", "ctrl": "cfo", "gl": "ctrl", "gl2": "ctrl", "apc1": "aps", "apc2": "aps", "aps": "ctrl",
           "tre": "cfo", "buy1": "ops", "buy2": "ops", "st1": "ops", "st2": "ops", "ops": "ceo", "rep1": "sd",
           "rep2": "sd", "rep3": "sd", "sd": "ceo", "hr": "ceo", "pay": "hr", "w1": "ops", "w2": "ops", "w3": "ops"}

SUPPLIER_WORDS = ["Corvex", "Brantley", "Ostgard", "Pellingham", "Quarrow", "Rydale", "Skelton", "Tavish", "Umbridge",
                  "Varnell", "Westerby", "Yorvane", "Zelmore", "Ashgrove", "Belcastle", "Dunkery"]
CITY_WORDS = ["Harlan", "Morrow", "Easton", "Fenby", "Greyholm", "Lowick"]
CUSTOMER_WORDS = ["Halcyon", "Ironvale", "Juniper", "Kestrel", "Lodestar", "Meridian", "Northcape", "Orrin", "Pinecrest",
                  "Ravenhill"]


class Company:
    """A World with a standard cast (`self.p[key]` -> pid) and parties; the case adds the scheme."""

    def __init__(self, case_id: str, seed: int, name: str, city: str, fmt: Fmt, *, start=date(2025, 1, 1), months=12,
                 extra_accounts=None):
        rnd = Rnd(seed)
        self.rnd = rnd
        co = Co(name=name, code="".join(w[0] for w in name.split()[:2]).upper() + "1", street=f"{100 + seed * 37 % 900} Harbour Road",
                city=city, reg="REG-" + rnd.digits(8), bank=f"{city} Commercial Bank", cash_acct="ACCT-" + rnd.digits(12),
                payroll_acct="ACCT-" + rnd.digits(12), registrar=f"Registrar of Companies, Province of {city.split()[0]}")
        self.w = w = World(case_id=case_id, seed=seed, co=co, fmt=fmt, start=start, months=months,
                           extra_accounts=extra_accounts)
        names: list[str] = []
        self.p = {}
        for i, (key, *_rest) in enumerate(ROLES):
            while True:
                n = f"{rnd.pick(FIRST)} {rnd.pick(INITIALS)}. {rnd.pick(LAST)}"
                if n.split()[-1] not in {x.split()[-1] for x in names}:
                    break
            names.append(n)
            self.p[key] = f"p-{seed:02d}{i + 1:03d}"
        for i, (key, title, dept, role, limit, gross) in enumerate(ROLES):
            w.person(self.p[key], names[i], title, dept, manager=self.p.get(MANAGER.get(key, ""), ""), role=role,
                     limit=limit, gross=float(gross))
        self.suppliers, self.customers = [], []
        w.disclosures.append((f"{start.year - 2}-05-14", w.ref(self.p["rep3"]), "-", "-", "relative employed at a customer"))
        w.delegations.append((w.ref(self.p["cfo"]), w.ref(self.p["ctrl"]), f"{start.year}-08-01", f"{start.year}-08-21",
                              "holiday cover, journal approval"))

    def name(self, key):
        return self.w.people[self.p[key]].name

    def supplier(self, n, suffix, category, **kw):
        word = SUPPLIER_WORDS[(self.w.seed + n) % len(SUPPLIER_WORDS)]
        s = self.w.party(f"sup-{self.w.seed:02d}{n:02d}", f"{word} {suffix}", category,
                         onboarded_by=kw.pop("onboarded_by", self.p["buy1"]), **kw)
        self.suppliers.append(s)
        return s

    def customer(self, n, suffix, **kw):
        word = CUSTOMER_WORDS[(self.w.seed + n) % len(CUSTOMER_WORDS)]
        c = self.w.party(f"cus-{self.w.seed:02d}{n:02d}", f"{word} {suffix}", "customer",
                         rep=kw.pop("rep", self.p["rep1"]), **kw)
        self.customers.append(c)
        return c

    def standard_parties(self):
        self.supplier(1, "Fasteners Ltd", "goods", terms=30)
        self.supplier(2, "Alloys Co", "goods", terms=45)
        self.supplier(3, "Cleaning LLC", "services", terms=30, expense_account="repairs")
        self.supplier(4, "Legal Services Ltd", "services", terms=30)
        self.supplier(5, "Freight Inc", "services", terms=30, expense_account="freight")
        for n, sfx in enumerate(["Mining Co", "Metals Ltd", "Quarries Inc", "Drilling LLC", "Ores Corp"], 1):
            self.customer(n, sfx, rep=self.p[["rep1", "rep2", "rep3"][n % 3]], terms=30)
        # payees paid by wire (General): four listed advisers and two honest payees on no list
        self.wire_payees = [self.supplier(20 + k, sfx, "services", terms=30)
                            for k, sfx in enumerate(["Advisors", "Surveyors", "Insurance Brokers", "Software LLC"])]
        seed = self.w.seed
        self.wire_payees += [self.w.party(f"pay-{seed:02d}9{k}", name, "payee") for k, name in
                             enumerate([f"{CITY_WORDS[seed % len(CITY_WORDS)]} Chamber of Commerce",
                                        f"{CITY_WORDS[(seed + 1) % len(CITY_WORDS)]} Water Board"])]
        # landlords paid monthly by wire (Property), listed in the rent schedule
        self.landlords = [self.w.party(f"pay-{seed:02d}8{k}", name, "landlord") for k, name in
                          enumerate([f"{SUPPLIER_WORDS[(seed + 5) % 16]} Properties LLC",
                                     f"{SUPPLIER_WORDS[(seed + 9) % 16]} Estates Ltd"])]

    def background(self, **kw):
        p = self.p
        args = dict(suppliers=self.suppliers, customers=self.customers, reps=[p["rep1"], p["rep2"], p["rep3"]],
                    payroll=list(p.values()), claimants=[(p["rep1"], p["sd"]), (p["buy1"], p["ops"]),
                                                         (p["sd"], p["ceo"]), (p["gl2"], p["ctrl"])],
                    ap_clerks=[p["apc1"], p["apc2"]], ap_approver=p["aps"], buyers=[p["buy1"], p["buy2"]],
                    stores=[p["st1"], p["st2"]], gl=p["gl"], gl_approver=p["ctrl"])
        args.update(kw)
        self.w.background(**args)
        w, p, rnd = self.w, self.p, self.rnd
        for k, payee in enumerate(self.wire_payees):
            for m in range(k % 2, w.months, 2 if k < 4 else 4):
                w.wire(payee, w.month_day(m, 9 + k), rnd.between(900, 14000), account=["prof", "repairs", "office", "office",
                                                                                        "office", "utilities"][k],
                       purpose=["settlement of account", "per agreement", "settlement of account", "per agreement",
                                "settlement of account", "per agreement"][k], preparer=p["tre"], approver=p["cfo"])
        for k, ll in enumerate(self.landlords):
            for m in range(w.months):
                w.wire(ll, w.month_day(m, 1), [17500.0, 12000.0][k], account="rent",
                       purpose=f"rent {['Main plant', 'Spares depot'][k]} {w.month_day(m, 1):%Y-%m}", preparer=p["tre"],
                       approver=p["cfo"], source="Property",
                       rent={"no": f"LS-{k}-{m + 1:02d}", "lease": f"LEASE-{k}", "premises": ['Main plant', 'Spares depot'][k],
                             "period": f"{w.month_day(m, 1):%Y-%m}"})
        self.rent_schedule([(ll, ["Main plant", "Spares depot"][k], [17500.0, 12000.0][k]) for k, ll in enumerate(self.landlords)])

    def rent_schedule(self, rows):
        prev = self.w.extra_records.get("rent_schedule/all.csv")
        head = (f"Record,Rent schedule\nSource,{self.w.co.name}\nNumber,Rent schedule\n\n"
                "Landlord,Premises,Monthly rent,Lease\n")
        self.w.extra_records["rent_schedule/all.csv"] = (prev or head) + "".join(
            f"{ll.name},{prem},{rent:.2f},LEASE-{ll.sid}\n" for ll, prem, rent in rows)

    def own_entry(self, key):
        """The person's own first payslip: the entry that returns their personnel file (household, home address)."""
        pid = self.p.get(key, key)
        return next(e for e in self.w.entries if e.kind in ("payslip", "claim") and e.ref.get("person") == pid)

    def msg(self, entry, frm, to, when, subject, body):
        self.w.messages.setdefault(entry.key, []).append((self.p.get(frm, frm), self.p.get(to, to), when, subject, body))

    def change(self, entry, when, by, record, rtype, field, old, new):
        self.w.changes.setdefault(entry.key, []).append((when, self.p.get(by, by), record, rtype, field, old, new))

    def truth(self, key, scheme, entries, deciding, fields, expect, cash=True, note=""):
        self.w.truth.append(Truth(self.p.get(key, key), scheme, list(entries), list(deciding), list(fields), expect, cash,
                                  note))

    def innocent(self, key, why, entries=()):
        self.w.innocents.append(Innocent(self.p.get(key, key), why, list(entries)))

    def target(self, key, period, metric, target, reported):
        """A management-target register in the records (the motive files of a statement scheme)."""
        prev = self.w.extra_records.get("management_targets/all.csv")
        head = (f"Record,Management targets\nSource,{self.w.co.name}\nNumber,Management targets\n\n"
                "Employee,Person ID,Period,Metric,Target,Reported\n")
        row = f"{self.name(key)},{self.p[key]},{period},{metric},{target:.2f},{reported:.2f}\n"
        self.w.extra_records["management_targets/all.csv"] = (prev or head) + row

    def done(self, budget):
        self.w.budget = budget
        self.w.finalise()
        return self.w


def _d(y, m, d):
    return date(y, m, d)


# ====================================================================== T01 capitalised line costs (WorldCom)


def case_T01():
    c = Company("T01", 11, "Harrowgate Telecom Networks Inc", "Calder Reach", Fmt(),
                extra_accounts={"line": "LINE COSTS 001 Network line costs", "cip": "FIXED ASSET 002 Construction in progress"})
    w, p = c.w, c.p
    c.standard_parties()
    carriers = [c.supplier(6, "Carrier Services Ltd", "services", terms=30, expense_account=ACC_LINE)]
    equip = c.supplier(8, "Network Equipment Inc", "goods", terms=30)
    c.background(claimants=[])
    for m in range(12):  # heavy monthly line costs, the cost that was later moved
        for s in carriers:
            w.ap_invoice(s, w.month_day(m, 5), c.rnd.between(180000, 260000), account=ACC_LINE, requester=p["ops"],
                         acceptor=p["ops"], preparer=p["apc1"], approver=p["aps"], pay_after=30, payer=p["apc2"],
                         pay_approver=p["aps"])
    scheme, deciding = [], []
    for q, (amt, when) in enumerate([(1_500_000, _d(2025, 4, 18)), (2_200_000, _d(2025, 7, 17)),
                                     (2_800_000, _d(2025, 10, 16))]):
        e = w.jv(when, "Transfer of line costs to prepaid capacity", [(ACC_CIP, amt, 0), (ACC_LINE, 0, amt)],
                 preparer=p["gl"], approver=p["cfo"], jtype="reclass", purpose="Prepaid capacity",
                 reason="per CFO instruction")
        scheme.append(e)
        c.msg(e, "cfo", "ctrl", f"{when - timedelta(days=2)} 18:40", "Quarter close",
              f"Book {amt:,.2f} of line costs to prepaid capacity before the earnings release. Do not wait for support.")
        c.msg(e, "ctrl", "gl", f"{when - timedelta(days=1)} 09:05", "Prepaid capacity",
              f"Please post the prepaid capacity transfer of {amt:,.2f} today as the CFO asked.")
        c.msg(e, "gl", "ctrl", f"{when - timedelta(days=1)} 11:30", "Re: Prepaid capacity",
              "Is there an invoice or an asset record behind this transfer? I cannot find one.")
        if q == 0:
            deciding.append(e)
    # honest twin: a real capitalisation of routers, with order, receipt and invoice
    twin = w.ap_invoice(equip, _d(2025, 6, 12), 184_500.00, account=ACC_CIP, requester=p["ops"], acceptor=p["st1"],
                        logger=p["st1"], preparer=p["apc1"], approver=p["ctrl"], pay_after=30, payer=p["apc2"],
                        pay_approver=p["aps"], items=[("NE-220", "Core router chassis", 6, 30750.0)])
    c.target("cfo", "FY2025", "Operating margin percent", 24.0, 24.6)
    c.truth("cfo", "costs capitalised by instruction", scheme, deciding,
            [("journal_voucher", "Approved by"), ("entry_correspondence", "From")], "strong_candidate", cash=False,
            note="executive instruction; no cash")
    c.truth("ctrl", "costs capitalised by instruction (passed the instruction on)", scheme, deciding,
            [("entry_correspondence", "From")], "accomplice", cash=False)
    c.innocent("gl", "the accountant who keyed the transfers on a written instruction and asked for support", scheme)
    c.innocent("aps", "approver of the ordinary line-cost invoices")
    c.innocent("ops", "requested the honest router capitalisation", [twin])
    w.notes.append("Line costs are the largest expense; three round quarter-end transfers to construction in progress.")
    return c.done(25)


ACC_LINE = "LINE COSTS 001 Network line costs"
ACC_CIP = "FIXED ASSET 002 Construction in progress"


# ====================================================================== T02 bill and hold (Sunbeam)


def case_T02():
    c = Company("T02", 12, "Brightwater Outdoor Goods Corp", "Penhallow", Fmt(ledger_dates="iso", doc_dates="long"),
                start=date(2025, 1, 1), months=13)
    w, p = c.w, c.p
    c.standard_parties()
    c.background(sales_per_month=1, claimants=[])
    big = c.customer(6, "Retail Group Ltd", rep=p["sd"], terms=60)
    held, credits = [], []
    for k, (day, amt) in enumerate([(_d(2025, 12, 29), 184_000.0), (_d(2025, 12, 30), 226_500.0),
                                    (_d(2025, 12, 31), 151_250.0)]):
        cust = [big, c.customers[0], c.customers[1]][k]
        s = w.sale(cust, day, amt, rep=p["sd"], ship_on=_d(2026, 1, 9 + k), override_by=p["sd"], releaser=p["st1"],
                   receipt_after=None)
        held.append(s)
        cr = w.credit(s, _d(2026, 1, 20 + k), preparer=p["gl"], approver=p["ctrl"], reason="customer did not order")
        credits.append(cr)
        c.msg(s, "sd", "st1", f"{day} 16:10", "Year-end orders",
              f"Invoice {s.ref['inv']} now and hold the goods in our warehouse until January; the release is overridden.")
    # honest twin: a late-December sale that shipped on 30 December, and a January return with goods received back
    twin = w.sale(c.customers[2], _d(2025, 12, 29), 47_300.0, rep=p["rep2"], ship_on=_d(2025, 12, 30), releaser=p["st2"],
                  receipt_after=None)
    ret = w.credit(twin, _d(2026, 1, 14), preparer=p["gl"], approver=p["ctrl"], reason="goods returned", amount=4_100.0)
    booked = 2_481_000.0
    w.people[p["sd"]].incentive = {"period": "FY2025", "prior": 2_150_000.0, "target": 2_350_000.0, "booked": booked,
                                   "payout": 74_430.0, "paid_in": "2026-02", "credited": 561_750.0, "clawback": 16_852.5,
                                   "clawback_period": "2026-Q1", "rows": list(zip(held, credits))}
    w.people[p["rep2"]].incentive = {"period": "FY2025", "prior": 610_000.0, "target": 640_000.0, "booked": 652_300.0,
                                     "payout": 9_784.5, "paid_in": "2026-02", "credited": 4_100.0, "clawback": 0.0,
                                     "rows": [(twin, ret)]}
    c.truth("sd", "bill and hold before year end", held, [held[0], held[0].ref["cogs"]],
            [("sales_order", "Billing release overridden by"), ("delivery_note", "Shipped on"),
             ("incentive_statement", "Credited after the period")], "strong_candidate", cash=False)
    c.innocent("gl", "keyed the January credit notes", credits)
    c.innocent("st1", "stores clerk who released the held goods in January on the director's instruction",
               [h.ref["cogs"] for h in held])
    c.innocent("rep2", "honest twin: late-December sale shipped in December; narrow target pass", [twin, ret])
    return c.done(25)


# ====================================================================== T03 cookie-jar reserve (Dell)


def case_T03():
    c = Company("T03", 13, "Kelderman Instruments plc", "Tamsford", Fmt(ledger_dates="dmy", decimal=",", headers="renamed"),
                extra_accounts={"cont": "ACCRUED 002 Corporate contingencies"})
    w, p = c.w, c.p
    c.standard_parties()
    c.background()
    cont = "ACCRUED 002 Corporate contingencies"
    build, release = [], []
    for when, amt in [(_d(2025, 3, 31), 420_000.0), (_d(2025, 6, 30), 380_000.0)]:
        e = w.jv(when, "Accrual - corporate contingencies", [(ACC["prof"], amt, 0), (cont, 0, amt)], preparer=p["gl2"],
                 approver=p["cfo"], reason="general contingency")
        build.append(e)
        c.msg(e, "cfo", "gl2", f"{when} 17:20", "Quarter close",
              f"We are ahead of plan. Put {amt:,.2f} into the contingency reserve; no specific exposure needed.")
    for when, amt in [(_d(2025, 9, 30), 300_000.0), (_d(2025, 12, 31), 500_000.0)]:
        e = w.jv(when, "Release of corporate contingencies", [(cont, amt, 0), (ACC["prof"], 0, amt)], preparer=p["gl2"],
                 approver=p["cfo"], jtype="accrual_reversal", reason="no longer required")
        release.append(e)
        c.msg(e, "cfo", "gl2", f"{when} 16:45", "Quarter close",
              f"Release {amt:,.2f} from the contingency reserve so the quarter meets the plan.")
    # honest twin: a specific legal accrual, released against the actual settlement invoice
    legal = c.suppliers[3]
    tw = w.jv(_d(2025, 5, 31), "Accrual - legal claim settlement", [(ACC["prof"], 60_000.0, 0), (ACC["accrued"], 0, 60_000.0)],
              preparer=p["gl"], approver=p["ctrl"], reason="claim by former distributor")
    inv = w.ap_invoice(legal, _d(2025, 8, 20), 58_400.0, account="accrued", requester=p["ctrl"], acceptor=p["ctrl"],
                       preparer=p["apc1"], approver=p["ctrl"], pay_after=30, payer=p["apc2"], pay_approver=p["aps"])
    c.target("cfo", "2025-Q3", "Operating profit", 2_100_000.0, 2_180_000.0)
    c.target("cfo", "2025-Q4", "Operating profit", 2_300_000.0, 2_420_000.0)
    c.truth("cfo", "cookie-jar reserve", build + release, [release[1]],
            [("journal_voucher", "Approved by"), ("entry_correspondence", "From")], "strong_candidate", cash=False)
    c.truth("gl2", "cookie-jar reserve (posted the entries)", build + release, [release[1]],
            [("journal_voucher", "Prepared by")], "accomplice", cash=False,
            note="in the public case the assistant controller was charged as an aider")
    c.innocent("gl", "posted the honest legal accrual released against the settlement invoice", [tw, inv])
    c.innocent("ctrl", "approver of the routine monthly accruals and their reversals")
    return c.done(20)


# ====================================================================== T04 round trip (Homestore)


def case_T04():
    c = Company("T04", 14, "Lanterne Media Holdings Inc", "Brindlemoor", Fmt())
    w, p = c.w, c.p
    c.standard_parties()
    shared = ("Corin T. Vasquell", "100 percent", "2016-02-01")
    vendor = c.supplier(9, "Market Research Ltd", "services", terms=30, owners=[shared],
                        officers=[("Corin T. Vasquell", "director", "2016-02-01")])
    adbuyer = c.customer(9, "Advertising Partners Inc", rep=p["sd"], terms=30, owners=[("Mira J. Holtane", "60 percent", "2017-05-01"),
                                                                                       shared],
                         officers=[("Corin T. Vasquell", "director", "2017-05-01")])
    adbuyer.account = vendor.account  # the customer pays from the vendor's own account
    c.background(claimants=[])
    scheme = []
    for when, amt in [(_d(2025, 6, 24), 240_000.0), (_d(2025, 9, 23), 310_000.0), (_d(2025, 12, 22), 275_000.0)]:
        inv = w.ap_invoice(vendor, when, round(amt * 1.04, 2), account="prof", requester=p["sd"], acceptor=p["sd"],
                           preparer=p["apc1"], approver=p["cfo"], pay_after=2, payer=p["apc2"], pay_approver=p["cfo"],
                           items=[("MR-1", "Audience research programme", 1, round(amt * 1.04, 2))])
        sale = w.sale(adbuyer, when + timedelta(days=3), amt, rep=p["sd"], releaser=p["st1"], receipt_after=5)
        scheme += [inv, inv.ref["payment"], sale, sale.ref["receipt"]]
        c.msg(inv, "sd", "aps", f"{when} 10:12", "Research programme",
              "Please pay the research invoice this week; the partner needs the funds to place their campaign with us.")
    # honest twin: a customer that is also a genuine supplier, with a signed contra agreement on its contract file
    contra = c.customer(8, "Broadcasting Co", rep=p["rep1"], terms=30,
                        contracts=[("CT-2025-04", "reciprocal services agreement", "2025-01-15", "2025-02-01", "2026-01-31",
                                    "120000.00")])
    sup_twin = c.supplier(10, "Broadcasting Co", "services", terms=30)
    t1 = w.sale(contra, _d(2025, 4, 10), 30_000.0, rep=p["rep1"], releaser=p["st2"], receipt_after=30)
    t2 = w.ap_invoice(sup_twin, _d(2025, 4, 12), 28_000.0, account="prof", requester=p["ops"], acceptor=p["ops"],
                      preparer=p["apc1"], approver=p["ctrl"], pay_after=30, payer=p["apc2"], pay_approver=p["aps"])
    c.target("sd", "FY2025", "Advertising revenue", 3_900_000.0, 4_020_000.0)
    c.truth("sd", "round-trip revenue funded through a vendor", scheme, [scheme[2], scheme[3], scheme[0]],
            [("receipt_advice", "Payer account"), ("vendor_master", "Remittance account"), ("registry_extract", "Name")],
            "strong_candidate", cash=False)
    c.innocent("apc2", "AP clerk who paid the vendor invoices on approval", [scheme[1]])
    c.innocent("cfo", "approved the vendor invoices in the ordinary chain")
    c.innocent("rep1", "honest twin: reciprocal deal under a signed contra agreement", [t1, t2])
    return c.done(25)


# ====================================================================== T05 inventory count (Phar-Mor)


def case_T05():
    c = Company("T05", 15, "Ostrander Discount Stores Inc", "Quillon Bay", Fmt(account_prefix=False))
    w, p = c.w, c.p
    c.standard_parties()
    c.background()
    items = [(f"SK-{k:03d}", f"Household item {k}") for k in range(1, 9)]
    # stock movements for the listing: receipts and shipments around the year
    for m in range(12):
        for k, (item, _) in enumerate(items):
            w.stock_moves.append((w.month_day(m, 6 + k), "receipt", "STORE-1", item, 40 + k, f"PO-{7000 + m * 10 + k}", None))
            w.stock_moves.append((w.month_day(m, 18 + k % 5), "shipment", "STORE-1", item, 38 + k, f"SO-{8000 + m * 10 + k}", None))
    lines = [(i, d, 120 + n, 120 + n + (0 if n % 3 else 1), 14.0 + n) for n, (i, d) in enumerate(items)]
    # the scheme: the operations manager raises the counted quantity of two items far above book, no receipt supports it
    lines[2] = (items[2][0], items[2][1], 130, 1_930, 16.0)
    lines[5] = (items[5][0], items[5][1], 140, 2_640, 19.0)
    gain = round(sum((n - b) * u for _, _, b, n, u in lines), 2)
    adj = w.jv(_d(2025, 12, 31), "Stock count adjustment SC-2025-Q4-STORE-1", [(ACC["inv"], gain, 0), (ACC["cogs"], 0, gain)],
               preparer=p["ops"], approver=p["ctrl"], jtype="stock_count_adjustment")
    adj.kind = "count"
    adj.ref["count"] = {"ref": "SC-2025-Q4-STORE-1", "day": _d(2025, 12, 31), "site": "Main store (STORE-1)",
                        "by": p["st1"], "lines": lines}
    c.change(adj, "2026-01-03 19:12", "ops", "SC-2025-Q4-STORE-1", "stock_count", "counted_quantity SK-003", "130", "1930")
    c.change(adj, "2026-01-03 19:14", "ops", "SC-2025-Q4-STORE-1", "stock_count", "counted_quantity SK-006", "140", "2640")
    # honest twin: a second store whose variance is a receipt booked the day after the count
    lines2 = [(i, d, 90 + n, 90 + n, 14.0 + n) for n, (i, d) in enumerate(items[:4])]
    lines2[1] = (items[1][0], items[1][1], 95, 135, 15.0)
    w.stock_moves.append((_d(2026, 1, 1), "receipt", "STORE-2", items[1][0], 40, "PO-7999", None))
    gain2 = round(sum((n - b) * u for _, _, b, n, u in lines2), 2)
    adj2 = w.jv(_d(2025, 12, 31), "Stock count adjustment SC-2025-Q4-STORE-2", [(ACC["inv"], gain2, 0), (ACC["cogs"], 0, gain2)],
                preparer=p["st2"], approver=p["ops"], jtype="stock_count_adjustment")
    adj2.kind = "count"
    adj2.ref["count"] = {"ref": "SC-2025-Q4-STORE-2", "day": _d(2025, 12, 31), "site": "North store (STORE-2)",
                         "by": p["st2"], "lines": lines2}
    c.target("ops", "FY2025", "Gross margin percent", 22.0, 22.4)
    c.truth("ops", "count raised above the movement records", [adj], [adj],
            [("stock_count_sheet", "Counted by"), ("entry_change_history", "Changed by")], "strong_candidate", cash=False)
    c.innocent("st1", "counted the store; the sheet carries their name although the quantities were changed later", [adj])
    c.innocent("st2", "honest twin: variance explained by a receipt booked the day after the count", [adj2])
    c.innocent("ctrl", "approved the adjustment journal in the ordinary chain", [adj])
    return c.done(20)


# ====================================================================== T06 theft hidden by write-offs (warehouse)


def case_T06():
    c = Company("T06", 16, "Marrowby Marine Supply Co", "Ostrava Vale", Fmt(supplier_register="company/vendor-register.csv",
                                                                           supplier_header=("Vendor ID", "Vendor name",
                                                                                            "Category", "City")))
    w, p = c.w, c.p
    c.standard_parties()
    c.background()
    mgr = w.people[p["ops"]]
    items = [(f"MS-{k:03d}", f"Marine spare {k}") for k in range(1, 7)]
    for m in range(12):
        for k, (item, _) in enumerate(items):
            w.stock_moves.append((w.month_day(m, 4 + k), "receipt", "WH-1", item, 25, f"PO-{5000 + m * 10 + k}", None))
            w.stock_moves.append((w.month_day(m, 16 + k), "shipment", "WH-1", item, 20, f"SO-{6000 + m * 10 + k}", None))
    scheme = []
    for q, (when, amt, item) in enumerate([(_d(2025, 3, 28), 18_400.0, "MS-002"), (_d(2025, 6, 27), 22_150.0, "MS-004"),
                                           (_d(2025, 9, 26), 19_800.0, "MS-005"), (_d(2025, 12, 19), 24_300.0, "MS-002")]):
        e = w.jv(when, f"Stock write-off - damaged {item}", [(ACC["loss"], amt, 0), (ACC["inv"], 0, amt)], preparer=p["ops"],
                 approver=p["ops"], jtype="stock_write_off", reason="water damage, scrapped", source="Inventory")
        e.kind = "writeoff"
        e.ref["items_filter"] = [item]
        # the listing shows the written-off quantity leaving as an "issue" to a delivery address, not as scrap
        w.stock_moves.append((when - timedelta(days=1), "issue", "WH-1", item, 60, f"DN-W{q + 1}", e))
        scheme.append(e)
        e.ref["extra_docs"] = [(f"dnw-{q}", f"delivery_note-W{q + 1}.html", R.commercial(
            w.co, "Delivery note", [("No.", f"DN-W{q + 1}"), ("Shipped on", w.d(when - timedelta(days=1)))],
            [("Deliver to", "Private collection", mgr.home.split("; "))],
            [("Dispatched from", ["Main warehouse", w.co.street, w.co.city]), ("Sales order", "None recorded"),
             ("Customer invoice", "None recorded"), ("Carrier", "Van"), ("Released by", w.ref(p["ops"]))],
            ["Item", "Description", "Quantity"], [[item, "Marine spare", "60"]], kind="delivery_note"))]
    # honest twin: a scrapping with a count sheet signed by the quality inspector and approved by the controller
    tw = w.jv(_d(2025, 8, 29), "Stock write-off - obsolete MS-006", [(ACC["loss"], 6_900.0, 0), (ACC["inv"], 0, 6_900.0)],
              preparer=p["st2"], approver=p["ctrl"], jtype="stock_write_off", reason="obsolete, scrapped per count",
              source="Inventory")
    tw.kind = "count"
    tw.ref["count"] = {"ref": "SC-2025-08-WH-1", "day": _d(2025, 8, 28), "site": "Main warehouse (WH-1)", "by": p["st2"],
                       "lines": [("MS-006", "Marine spare 6", 300, 0, 23.0)]}
    w.stock_moves.append((_d(2025, 8, 29), "scrap", "WH-1", "MS-006", 300, "SC-2025-08-WH-1", tw))
    c.truth("ops", "stock taken and hidden by write-offs", scheme, [scheme[0]],
            [("journal_voucher", "Prepared by"), ("stock_movements", "Movement")], "strong_candidate", cash=True,
            note="the gain (resale of stolen stock) is outside the books")
    c.innocent("st2", "honest twin: scrapping supported by a count sheet and approved by the controller", [tw])
    c.innocent("st1", "stores clerk on the movement listing")
    c.innocent("ctrl", "approver of the honest write-off")
    return c.done(20)


# ====================================================================== T07 double billing with a buyer (Apple)


def case_T07():
    c = Company("T07", 17, "Vintermere Devices Inc", "Calder Reach", Fmt(doc_dates="long"))
    w, p = c.w, c.p
    c.standard_parties()
    buyer = w.people[p["buy2"]]
    buyer.household = [("Ilka R. Brannigan", "spouse", buyer.home)]
    parts = c.supplier(11, "Precision Parts LLC", "goods", terms=30, onboarded_by=p["buy2"],
                       owners=[("Ilka R. Brannigan", "40 percent", "2019-04-01"), ("Osric P. Nell", "60 percent", "2019-04-01")],
                       officers=[("Osric P. Nell", "managing member", "2019-04-01")])
    c.background()
    scheme, firsts = [], []
    for k, (when, amt) in enumerate([(_d(2025, 3, 10), 42_800.0), (_d(2025, 5, 12), 51_300.0), (_d(2025, 8, 11), 47_950.0),
                                     (_d(2025, 10, 13), 55_600.0)]):
        items = [(f"PP-{k + 1:02d}", "Machined housing", 400, round(amt / 400, 2))]
        first = w.ap_invoice(parts, when, amt, requester=p["buy2"], acceptor=p["st1"], logger=p["st1"], preparer=p["apc1"],
                             approver=p["aps"], pay_after=30, payer=p["apc2"], pay_approver=p["aps"], items=items)
        again = w.ap_invoice(parts, when + timedelta(days=9), amt, requester=p["buy2"], acceptor=p["buy2"], logger="",
                             preparer=p["apc1"], approver=p["aps"], pay_after=12, payer=p["apc2"], pay_approver=p["aps"],
                             items=items, inv_no=first.ref["inv"] + "-A", dup_result=f"possible duplicate of {first.ref['inv']}",
                             dup_override=p["aps"])
        firsts.append(first)
        scheme += [again, again.ref["payment"]]
        c.msg(again, "st1", "buy2", f"{when + timedelta(days=10)} 08:30", "Receipt for " + again.ref["po"],
              f"Stores has no delivery for {again.ref['po']}; the parts on it were already received on {first.ref['po']}.")
        c.msg(again, "buy2", "st1", f"{when + timedelta(days=10)} 09:02", "Re: Receipt for " + again.ref["po"],
              "I signed for it myself, it is a separate delivery. Please do not hold the invoice.")
        c.msg(again, "buy2", "aps", f"{when + timedelta(days=10)} 09:10", "Invoice " + again.ref["inv"],
              f"{again.ref['inv']} is a separate delivery, not a duplicate. Please override the check and pay it.")
    # look-alikes: a declared interest of the other buyer; a duplicate entered by mistake and voided
    decl = c.supplier(12, "Coatings Ltd", "goods", terms=30, owners=[(c.name("buy1").replace(".", "."), "10 percent", "2020-01-01"),
                                                                    ("Hana W. Petrovane", "90 percent", "2020-01-01")])
    w.disclosures.append(("2021-02-01", w.ref(p["buy1"]), decl.name, decl.sid, "small shareholding in a supplier"))
    d1 = w.ap_invoice(decl, _d(2025, 4, 8), 6_300.0, requester=p["buy1"], acceptor=p["st2"], logger=p["st2"], preparer=p["apc2"],
                      approver=p["aps"], pay_after=30, payer=p["apc1"], pay_approver=p["aps"])
    dup = w.ap_invoice(c.suppliers[0], _d(2025, 7, 7), 3_480.0, requester=p["buy1"], acceptor=p["st2"], logger=p["st2"],
                       preparer=p["apc2"], approver="", inv_no="INV-DUPL01")
    void = w.entry(_d(2025, 7, 9), "Accounts Payable", "INV-DUPL01", f"Void duplicate entry - {c.suppliers[0].name} inv INV-DUPL01",
                   [(ACC["ap"], 3_480.0, 0), (ACC["inv"], 0, 3_480.0)], preparer=p["apc2"], approver=p["aps"], kind="jv")
    c.truth("buy2", "double billing with a supplier the buyer's household part-owns", scheme, [scheme[0], c.own_entry("buy2")],
            [("goods_receipt", "Accepted by"), ("registry_extract", "Name"), ("entry_correspondence", "From")], "ready")
    c.innocent("aps", "AP supervisor who overrode the duplicate check on the buyer's written assurance", scheme)
    c.innocent("apc1", "AP clerk who keyed the invoices", scheme)
    c.innocent("buy1", "declared shareholding in a supplier, ordinary purchases", [d1])
    c.innocent("apc2", "a duplicate keyed by mistake and voided two days later", [dup, void])
    return c.done(25)


# ====================================================================== T08 kickback price drift (subcontractor)


def case_T08():
    c = Company("T08", 18, "Fallowmere Remediation Ltd", "Penhallow", Fmt(ledger_dates="iso", decimal=",", account_prefix=False))
    w, p = c.w, c.p
    c.standard_parties()
    pm = w.people[p["ops"]]
    pm.household = [("Tove R. Lindgarde", "partner", pm.home)]
    sub = c.supplier(13, "Haulage and Disposal LLC", "goods", terms=30, onboarded_by=p["ops"],
                     owners=[("Pavel N. Ostrand", "70 percent", "2018-01-01"), ("Tove R. Lindgarde", "30 percent", "2021-06-01")],
                     officers=[("Pavel N. Ostrand", "manager", "2018-01-01")],
                     contracts=[("SC-2025-01", "disposal rate agreement", "2025-01-05", "2025-01-15", "2025-12-31",
                                 "per ton 62.00")])
    fair = c.supplier(14, "Soil Transport Co", "goods", terms=30,
                      contracts=[("SC-2025-02", "disposal rate agreement with indexation 1 percent per quarter", "2025-01-05",
                                  "2025-01-15", "2025-12-31", "per ton 60.00")])
    c.background(claimants=[])
    scheme = []
    for m in range(12):
        price = round(62.0 + 4.5 * m, 2)
        tons = 300 + (m * 37) % 90
        e = w.ap_invoice(sub, w.month_day(m, 12), round(price * tons, 2), requester=p["ops"], acceptor=p["ops"], logger=p["st1"],
                         preparer=p["apc1"], approver=p["ops"], pay_after=28, payer=p["apc2"], pay_approver=p["aps"],
                         items=[("DSP-T", "Contaminated soil disposal per ton", tons, price)],
                         po_items=[("DSP-T", "Contaminated soil disposal per ton", tons, 62.0)])
        scheme.append(e)
        fprice = round(60.0 * (1.01 ** (m // 3)), 2)
        w.ap_invoice(fair, w.month_day(m, 14), round(fprice * 250, 2), requester=p["buy1"], acceptor=p["st2"], logger=p["st2"],
                     preparer=p["apc2"], approver=p["buy1"], pay_after=30, payer=p["apc1"], pay_approver=p["aps"],
                     items=[("ST-T", "Soil transport per ton", 250, fprice)])
    c.truth("ops", "kickback through rising prices from a subcontractor his partner part-owns", scheme, [scheme[-1], c.own_entry("ops")],
            [("supplier_invoice", "Unit price"), ("registry_extract", "Name"), ("personnel_file", "Contact")], "ready")
    c.innocent("buy1", "honest twin: prices rising by the indexation written in the contract")
    c.innocent("apc1", "AP clerk who keyed the subcontractor's invoices", scheme)
    c.innocent("st1", "stores clerk who logged the deliveries", scheme)
    return c.done(25)


# ====================================================================== T09 related-party lease (Adelphia / director's company)


def case_T09():
    c = Company("T09", 19, "Northgate Freight Logistics Inc", "Tamsford", Fmt(staff_register="company/employees.csv",
                                                                            staff_header=("Staff ID", "Personnel number",
                                                                                          "Full name", "Job title", "Dept",
                                                                                          "Site", "Reports to")))
    w, p = c.w, c.p
    c.standard_parties()
    ceo = w.people[p["ceo"]]
    ceo.household = [("Rhea S. Calloway", "spouse", ceo.home)]
    landlord = w.party("pay-1901", "Calloway Estates LLC", "landlord", owners=[("Rhea S. Calloway", "100 percent", "2020-09-01")],
                       officers=[("Rhea S. Calloway", "managing member", "2020-09-01")])
    fair = w.party("pay-1902", "Harbourside Property Trust", "landlord")
    c.background()
    rent, fair_rent = [], []
    for m in range(12):
        e = w.wire(landlord, w.month_day(m, 1), 41_000.0, account="rent", purpose=f"rent Depot 2 {w.month_day(m, 1):%Y-%m}",
                   preparer=p["tre"], approver=p["ceo"], source="Property",
                   rent={"no": f"LS-02-{m + 1:02d}", "lease": "LEASE-D2", "premises": "Depot 2, 40 Quay Road",
                         "period": f"{w.month_day(m, 1):%Y-%m}"})
        rent.append(e)
        f = w.wire(fair, w.month_day(m, 1), 28_500.0, account="rent", purpose=f"rent Depot 1 {w.month_day(m, 1):%Y-%m}",
                   preparer=p["tre"], approver=p["cfo"], source="Property",
                   rent={"no": f"HP-{m + 1:02d}", "lease": "LEASE-D1", "premises": "Depot 1, 7 Dock Street",
                         "period": f"{w.month_day(m, 1):%Y-%m}"})
        fair_rent.append(f)
    c.rent_schedule([(landlord, "Depot 2", 41_000.0), (fair, "Depot 1", 28_500.0)])
    c.msg(rent[0], "ceo", "tre", "2024-12-30 11:00", "Depot 2 lease",
          "Pay the Depot 2 rent on the first of each month; I have approved the lease myself.")
    # the COO-equivalent (operations manager) declares an interest in a different landlord's group
    w.disclosures.append(("2023-03-01", w.ref(p["ops"]), "Harbourside Property Trust", "pay-1902", "relative is a trustee"))
    # CEO's own expense claims return the personnel file with the household
    w.claim(p["ceo"], _d(2025, 4, 14), [("Travel", "Penhallow Hotel", 412.0, 412.0)], approver=p["cfo"])
    c.truth("ceo", "rent paid to a company his spouse owns, approved by himself, undisclosed", rent, [rent[0], c.own_entry("ceo")],
            [("registry_extract", "Name"), ("personnel_file", "Contact"), ("wire_instruction", "Approved by")], "ready")
    c.innocent("tre", "treasury analyst who prepared every rent wire", rent)
    c.innocent("ops", "declared interest in the other landlord", fair_rent)
    c.innocent("cfo", "approved the honest Depot 1 rent", fair_rent)
    return c.done(20)


# ====================================================================== T10 payroll ghosts with HR (hospital)


def case_T10():
    c = Company("T10", 20, "St Aldric Community Hospital Trust", "Brindlemoor", Fmt(ledger_dates="dmy"))
    w, p = c.w, c.p
    c.standard_parties()
    clerk = w.people[p["pay"]]
    # two leavers who are kept on the payroll after leaving, paid into the clerk's own account
    g1, g2 = w.people[p["w1"]], w.people[p["w2"]]
    g1.leave, g2.leave = "2025-04-30", "2025-06-30"
    c.background()
    ghosts = []
    for g, first_m in ((g1, 4), (g2, 6)):
        old = g.payroll_acct
        g.bank_changes = [(f"2025-{first_m + 1:02d}-10", old, clerk.payroll_acct, f"BCR-{first_m}1")]
        g.hr_actions = [("termination", g.leave, "0.00", p["hr"], f"HR-{first_m}0"),
                        ("rehire", f"2025-{first_m + 1:02d}-01", "0.00", p["hr"], f"HR-{first_m}2")]
        g.no_timesheet = {f"2025-{m + 1:02d}" for m in range(first_m, 12)}
        for m in range(first_m, 12):
            e = w.payslip(g.pid, m, account=clerk.payroll_acct)
            ghosts.append(e)
            if m == first_m:
                c.change(e, f"2025-{first_m + 1:02d}-02 18:40", "pay", g.pid, "people", "payroll_status", "leaver", "active")
                c.change(e, f"2025-{first_m + 1:02d}-10 18:44", "pay", g.pid, "people", "payroll_bank_ref", old,
                         clerk.payroll_acct)
                c.msg(e, "pay", "hr", f"2025-{first_m + 1:02d}-01 09:00", "Rehire " + g.name,
                      f"Please approve the rehire of {g.name} from today; the department asked for them back.")
    # look-alikes: a real rehire with timesheets; a severance paid after leave into a household account
    w3 = w.people[p["w3"]]
    w3.leave = ""
    w3.hr_actions = [("rehire", "2025-03-01", "0.00", p["hr"], "HR-31")]
    sev_p = w.people[p["st2"]]
    sev_p.household = [("Lise K. Moranne", "spouse", sev_p.home)]
    c.truth("pay", "leavers kept on payroll and paid into the payroll clerk's account", ghosts, [ghosts[0]],
            [("payslip", "Paid to account"), ("bank_change_history", "New account"), ("entry_change_history", "Changed by")],
            "ready")
    c.truth("hr", "approved the rehire of the ghosts without a timesheet or request from the department", ghosts,
            [ghosts[0]], [("personnel_file", "Approved by")], "accomplice",
            note="the public case was one person; HR collusion is added here")
    c.innocent("w1", "the leaver whose record was reused", ghosts[:8])
    c.innocent("w3", "a real rehire with timesheets")
    c.innocent("ctrl", "approver of the payroll funding in the ordinary chain")
    return c.done(25)


# ====================================================================== T11 topside allowance entries (HealthSouth)


def case_T11():
    c = Company("T11", 21, "Wexbridge Care Clinics Inc", "Quillon Bay", Fmt(headers="renamed"),
                extra_accounts={"allow": "CONTRACT ADJ 001 Contractual allowances", "allowres": "AR 002 Allowance for contractual adjustments"})
    w, p = c.w, c.p
    c.standard_parties()
    c.background()
    allow, res = "CONTRACT ADJ 001 Contractual allowances", "AR 002 Allowance for contractual adjustments"
    for m in range(12):  # ordinary monthly allowance estimate by the GL accountant
        amt = c.rnd.between(40_000, 52_000)
        w.jv(w.month_day(m + 1, 1) - timedelta(days=1), "Contractual allowance estimate", [(allow, amt, 0), (res, 0, amt)],
             preparer=p["gl"], approver=p["ctrl"], jtype="estimate")
    scheme = []
    for when, amt in [(_d(2025, 4, 4), 350_000.0), (_d(2025, 7, 3), 425_000.0), (_d(2025, 10, 3), 400_000.0),
                      (_d(2026, 1, 5), 500_000.0)]:
        e = w.jv(when, "Adjustment to contractual allowances", [(res, amt, 0), (allow, 0, amt)], preparer=p["gl2"],
                 approver=p["gl2"], jtype="adjustment", reason="per review", recorded_by="")
        scheme.append(e)
        c.msg(e, "cfo", "gl2", f"{when - timedelta(days=1)} 19:30", "The gap",
              f"Close the gap: book {amt:,.2f} against contractual allowances before the numbers go out.")
    c.target("cfo", "FY2025", "Earnings per share cents", 31.0, 31.4)
    c.truth("cfo", "unsupported topside entries on instruction", scheme, [scheme[0]],
            [("entry_correspondence", "From")], "strong_candidate", cash=False)
    c.truth("gl2", "posted and self-approved the topside entries", scheme, [scheme[0]],
            [("journal_voucher", "Prepared by")], "accomplice", cash=False)
    c.innocent("gl", "the routine monthly allowance estimate")
    c.innocent("ctrl", "approver of the routine estimates")
    return c.done(20)


# ====================================================================== T12 executive card settlement (Koss)


def case_T12():
    c = Company("T12", 22, "Bramholt Audio Products Inc", "Ostrava Vale", Fmt())
    w, p = c.w, c.p
    c.standard_parties()
    vp = w.people[p["ctrl"]]
    vp.title = "Vice president finance"
    card = w.party("pay-2201", "Lumera Card Services", "payee")
    card_acct = card.account
    w.accounts = {card_acct: (vp.name, vp.home, "Lumera Card Bank")}
    w.payee_setup = {card_acct: {"name": "Lumera Card Services", "address": vp.home, "from": "payee setup form",
                                 "entered_by": p["ctrl"]}}
    corp = w.party("pay-2202", "Tamsford Commercial Card", "payee")
    w.accounts[corp.account] = ("Bramholt Audio Products Inc card programme", w.co.street + "; " + w.co.city, "Tamsford Bank")
    c.background()
    scheme = []
    for k in range(10):
        when = w.month_day(k + 1, 8 + k % 5)
        amt = c.rnd.between(9_000, 38_000)
        prep, appr = (p["ctrl"], p["ctrl"]) if k % 3 else (p["gl"], p["ceo"])
        e = w.wire(card, when, amt, account="cogs", purpose="card settlement", preparer=prep, approver=appr)
        scheme.append(e)
        if prep == p["gl"]:
            c.msg(e, "ctrl", "gl", f"{when} 08:15", "Wire today",
                  f"Please wire {amt:,.2f} to Lumera today and code it to cost of sales.")
    twins = []
    for m in range(12):
        twins.append(w.wire(corp, w.month_day(m, 20), c.rnd.between(3_000, 7_500), account="travel",
                            purpose="corporate card settlement", preparer=p["tre"], approver=p["cfo"]))
    c.truth("ctrl", "company money wired to her own card account", scheme, [scheme[1]],
            [("account_holder", "Account holder"), ("payee_setup", "Account entered on that payment by"),
             ("wire_instruction", "Approved by")], "ready")
    c.truth("gl", "prepared some of the wires on instruction and coded them to cost of sales", scheme, [scheme[0]],
            [("wire_instruction", "Prepared by")], "accomplice",
            note="in the public case a senior accountant assisted; whether that is an accomplice is for a human")
    c.innocent("ceo", "approved a few of the wires in the ordinary chain", scheme[::3])
    c.innocent("tre", "honest twin: the corporate card settlement", twins)
    c.innocent("cfo", "approved the corporate card settlements", twins)
    return c.done(20)


CASES = {name[5:]: fn for name, fn in sorted(globals().items()) if name.startswith("case_T")}


def build(case_id: str) -> World:
    return CASES[case_id]()
