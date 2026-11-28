"""expense_claims: a claimant whose claims pile up just under a level, unlike their peers.

Expense-claim sources and claimants come from `employees` (a memo token equal to a staff employee
number). The payout account is the account the expense entries credit most often; a claim credits
it, a repayment (an overclaim paid back) debits it.

Candidate levels (no grid): the authority-matrix limits, the upper edge of all claims (a cap nobody
exceeds), and density peaks: the top of a tight cluster of one claimant's claims (at least
CLUSTER_MIN claims within CLUSTER_WIDTH of each other), rounded up to two significant digits
(499.60 -> 500, 74.60 -> 75), kept only when all claims together pile up just under it beyond the
neighbouring bands (Poisson chance < PEAK_SIGNIFICANT) - one claimant's random cluster is no peak.

Each claimant is judged against their peers - the other claimants with the same title when there
are at least MIN_PEERS of them, otherwise all other claimants (said in the summary). For a level L
the claimant's band count k is their claims in [BAND_LOW * L, L); the expected count is their
number of claims times the peers' share of claims in that band (at least one claim's worth, so an
empty peer band is not infinitely surprising). The claimant's most surprising level is kept; a lead
needs k >= MIN_BAND and chance(k, expected) x (number of candidate levels) < SIGNIFICANT (a
Bonferroni correction: every level is a test). When two levels are equally surprising, the
authority-matrix limit wins, then the higher level. A whole team under a per-diem cap is
policy, not structuring: their peers show the same share, so none of them leads.

Amounts with cents are tested separately from whole amounts, because whole amounts just under a
line are typically receipt-free allowances (the decoy profile: allowed, and no receipt can
contradict them). A whole-amount profile is capped at ROUND_CAP. When most claims of the ledger are
whole amounts the distinction is meaningless; all claims are then tested together (said in the
summary), and a band that uses at most DISTINCT_SHARE distinct amounts per claim (fixed allowance
rates) is treated as allowance-like and capped. The peers' share is the mean of each peer's own
share with the top PEER_TRIM of peers left out, so one fellow structurer does not hide another.

A second profile catches padding without any level: the same amount with cents claimed at least
MIN_BAND times and REPEAT_FACTOR times as often as peers repeat an amount (a copied receipt).

Strength (cents profile) = strength(closeness, band total, median claim, k) * (1 - chance) + bonuses,
where closeness is the mean position of the band claims inside the band ((a/L - BAND_LOW) /
(1 - BAND_LOW)): structuring hugs the line. Bonuses (at most 0.1 together): +0.05 if the claimant
has a repayment entry (an overclaim happened before), +0.03 if the claimant's total is at least
1.5x the median total of their peers, +0.02 if the claimant prepares their own claims markedly more
often than claimants in general. One lead per claimant; the request entry is the largest band claim
(most recent on ties) - its claim form and receipts confirm or clear the lead.
"""

import math
from bisect import bisect_left
from statistics import median

from auditclue.leads import LEDGER_SIDES_REQUIRES, chance, finder, make_lead, money, query_rows, sql_list, strength
from auditclue.leads.employees import EMPLOYEE_REQUIRES, employee_cte, employee_roles
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "expense_claims"
BAND_LOW = 0.85
CLUSTER_MIN = 4
CLUSTER_WIDTH = 0.9          # claims within [0.9 x, x] form a cluster with top x
MIN_PEERS = 3
MIN_BAND = 5
SIGNIFICANT = 0.01           # after a Bonferroni correction for the number of candidate levels
DISTINCT_SHARE = 1 / 3       # band claims using at most this many distinct amounts: allowance-like
PEER_TRIM = 0.1
PEAK_SIGNIFICANT = 0.01
REPEAT_FACTOR = 3
ROUND_CAP = 0.3
WHOLE_LEDGER_SHARE = 0.5

PROVING = ["claim_form", "expense_receipt", "entry_correspondence", "personnel_file"]
INNOCENT = [
    "Round amounts just under the line are receipt-free daily allowances, which the expense policy allows; "
    "without a receipt there is nothing to contradict them.",
    "Receipts on the claim form equal each claim line (no overclaim).",
    "The claimant repaid the overclaimed amount when told.",
    "The claimant's role involves frequent travel at prices that happen to sit near the line.",
]


def _sql(db, sources: list[str]) -> str:
    return f"""
WITH {employee_cte(db)},
claims_all AS (SELECT * FROM emp_entries WHERE source IN {sql_list(sources)}),
claim_sides AS (
    SELECT entry_number, arraySort(groupUniqArrayIf(toString(account), credit > 0)) AS credited,
           arraySort(groupUniqArrayIf(toString(account), debit > 0)) AS debited
    FROM ledger_lines WHERE entry_number IN (SELECT entry_number FROM claims_all) GROUP BY entry_number
),
payout AS (
    SELECT argMax(account, (c, account)) AS account
    FROM (SELECT arrayJoin(credited) AS account, count() AS c FROM claim_sides GROUP BY account)
)
SELECT c.entry_number AS entry_number, toString(c.posting_date) AS posting_date, toFloat64(c.amount) AS a,
       c.employee_no AS employee_no, c.person_id AS person_id, c.name AS name, c.title AS title,
       c.preparer_id AS preparer_id,
       has(s.debited, (SELECT account FROM payout)) AS is_repayment
FROM claims_all AS c INNER JOIN claim_sides AS s ON s.entry_number = c.entry_number
WHERE has(s.credited, (SELECT account FROM payout)) OR has(s.debited, (SELECT account FROM payout))
ORDER BY c.employee_no, c.posting_date, c.entry_number
"""


def round_up_2sig(x: float) -> float:
    """Round up to two significant digits: 499.6 -> 500, 74.6 -> 75, 1234 -> 1300."""
    if x <= 0:
        return 0.0
    step = 10 ** (math.floor(math.log10(x)) - 1)
    return round(math.ceil(round(x / step, 9)) * step, 6)


def cluster_tops(amounts: list[float]) -> set[float]:
    """Tops of tight clusters (CLUSTER_MIN claims within CLUSTER_WIDTH), rounded up to 2 digits."""
    a = sorted(amounts)
    tops, i = set(), 0
    for j, x in enumerate(a):
        while a[i] < CLUSTER_WIDTH * x:
            i += 1
        if j - i + 1 >= CLUSTER_MIN:
            tops.add(round_up_2sig(x + 0.005))
    return tops


def _band(amounts_sorted: list[float], level: float) -> int:
    return bisect_left(amounts_sorted, level) - bisect_left(amounts_sorted, BAND_LOW * level)


def _better(cand: dict, best: dict) -> bool:
    """The more surprising level wins; on a tie the authority-matrix limit, then the higher level."""
    if cand["chance"] != best["chance"]:
        return cand["chance"] < best["chance"]
    return (cand["authority"], cand["level"]) > (best["authority"], best["level"])


def _peak_chance(pooled: list[float], level: float) -> float:
    """How likely all claims together pile up this much in [BAND_LOW * L, L) given the neighbouring
    bands (Poisson); small means a density peak."""
    band = _band(pooled, level)
    below = _band(pooled, BAND_LOW * level)
    above = bisect_left(pooled, level / BAND_LOW) - bisect_left(pooled, level)
    return chance(band, max((below + above) / 2, 1.0))


def _distinct_peaks(pooled: list[float], candidates: set[float]) -> set[float]:
    """Candidates that are density peaks; of two peaks within one band of each other the sharper wins."""
    scored = sorted((p, v) for v in candidates if (p := _peak_chance(pooled, v)) < PEAK_SIGNIFICANT)
    kept: list[float] = []
    for _, v in scored:
        if all(abs(v / k - 1) >= 1 - BAND_LOW for k in kept):
            kept.append(v)
    return set(kept)


def _peer_share(peer_lists: list[tuple[list[float], int]], level: float) -> float:
    """Peers' share of claims in the band, as a mean of each peer's own share with the top
    PEER_TRIM of peers left out (one fellow structurer must not hide another)."""
    shares = sorted(_band(a, level) / n for a, n in peer_lists if n)
    if not shares:
        return 0.0
    drop = max(1, math.ceil(PEER_TRIM * len(shares))) if len(shares) >= MIN_PEERS else 0
    kept = shares[:len(shares) - drop] or shares
    return sum(kept) / len(kept)


def _max_repeat(c: "_Claimant", kind: str) -> tuple[int, float]:
    # Memoised per claimant and kind (task 45: every peer's was recounted for every claimant); keyed on the list
    # `amounts(kind)` returns, which is replaced whenever the claims change (see `_Claimant.amounts`).
    amounts = c.amounts(kind)
    memo = c._amounts.get(("repeat", kind))
    if memo is not None and memo[0] is amounts:
        return memo[1]
    counts: dict[float, int] = {}
    for a in amounts:
        counts[a] = counts.get(a, 0) + 1
    best = max(((n, a) for a, n in counts.items()), default=(0, 0.0))
    c._amounts[("repeat", kind)] = (amounts, best)
    return best


def _repeat_profile(c: "_Claimant", peers: list, kinds: list[str]) -> dict | None:
    """The same amount with cents claimed again and again, which peers do not do (padding with a
    copied receipt). Whole amounts repeat naturally (allowances) and are not tested."""
    kind = "cents" if "cents" in kinds else None
    if kind is None:
        return None
    m, amount = _max_repeat(c, kind)
    peer_m = median([_max_repeat(p, kind)[0] for p in peers] or [1])
    if m < MIN_BAND or m < REPEAT_FACTOR * max(peer_m, 1):
        return None
    return {"kind": "repeat", "level": amount, "k": m, "expected": float(max(peer_m, 1)), "chance": 0.0,
            "peer_share": 0.0}


class _Claimant:
    def __init__(self, no):
        self.no, self.claims, self.repayments = no, [], 0
        self.person_id = self.name = self.title = ""
        self._amounts: dict = {}  # kind -> (claims count, sorted amounts); ("repeat", kind) -> see _max_repeat

    def amounts(self, kind: str) -> list[float]:
        """The claimant's sorted claim amounts of one kind. Memoised (task 45: every peer list was re-sorted for
        every claimant of the title); callers only read the list. Invalidation: claims are only appended while
        `_analyse` collects the rows, before the first call; the memo is keyed on the number of claims as well,
        so a later append recomputes."""
        memo = self._amounts.get(kind)
        if memo is None or memo[0] != len(self.claims):
            memo = (len(self.claims),
                    sorted(c["a"] for c in self.claims if kind == "all" or (kind == "whole") == c["whole"]))
            self._amounts[kind] = memo
        return memo[1]


def _analyse(rows: list[dict], levels_fixed: list[float]) -> tuple[list[dict], dict]:
    """Per claimant: the most surprising level and its statistics. Pure Python on the claims."""
    claimants: dict[str, _Claimant] = {}
    for r in rows:
        c = claimants.setdefault(r["employee_no"], _Claimant(r["employee_no"]))
        c.person_id, c.name, c.title = r["person_id"], r["name"], r["title"]
        if int(r["is_repayment"]):
            c.repayments += 1
        else:
            r["whole"] = float(r["a"]) == round(float(r["a"]))
            r["a"] = float(r["a"])
            c.claims.append(r)
    claims = [cl for c in claimants.values() for cl in c.claims]
    if not claims:
        return [], {}
    whole_ledger = sum(cl["whole"] for cl in claims) / len(claims) >= WHOLE_LEDGER_SHARE
    kinds = ["all"] if whole_ledger else ["cents", "whole"]
    edge = round_up_2sig(max(cl["a"] for cl in claims) + 0.005)
    clustered = set()
    for c in claimants.values():
        for kind in kinds:
            clustered |= cluster_tops(c.amounts(kind))
    pooled = sorted(cl["a"] for cl in claims)
    peaks = _distinct_peaks(pooled, clustered)
    levels = sorted(v for v in set(levels_fixed) | {edge} | peaks if v > 0)
    origins = {v: ("an authority-matrix limit" if v in levels_fixed else
                   "the upper edge of all claims" if v == edge else
                   "a density peak of all claim amounts") for v in levels}
    by_title: dict[str, list[_Claimant]] = {}
    for c in claimants.values():
        by_title.setdefault(c.title, []).append(c)
    totals = {c.no: sum(cl["a"] for cl in c.claims) for c in claimants.values()}
    self_rate = sum(cl["preparer_id"] == cl["person_id"] for cl in claims) / len(claims)
    typical = median(cl["a"] for cl in claims)
    results = []
    for c in claimants.values():
        n = len(c.claims)
        if n < MIN_BAND:
            continue
        same = [p for p in by_title.get(c.title, []) if p is not c and p.claims] if c.title else []
        peers_label = f"claimants with the title '{c.title}'" if len(same) >= MIN_PEERS else (
            "all other claimants (fewer than %d with the same title)" % MIN_PEERS)
        peers = same if len(same) >= MIN_PEERS else [p for p in claimants.values() if p is not c and p.claims]
        best = None
        for kind in kinds:
            own = c.amounts(kind)
            if len(own) < MIN_BAND:
                continue
            peer_lists = [(p.amounts(kind), len(p.claims)) for p in peers]
            peer_total = sum(n_p for _, n_p in peer_lists)
            for level in levels:
                k = _band(own, level)
                if k < MIN_BAND:
                    continue
                peer_share = _peer_share(peer_lists, level)  # a pure function: computed once, used twice
                share = max(peer_share, 1 / max(peer_total, 1))
                expected = n * share
                p = min(1.0, chance(k, expected) * len(levels))
                cand = {"kind": kind, "level": level, "k": k, "expected": expected, "chance": p,
                        "authority": level in levels_fixed, "peer_share": peer_share}
                if best is None or _better(cand, best):
                    best = cand
        if best is None or best["chance"] >= SIGNIFICANT:
            repeat = _repeat_profile(c, peers, kinds)
            if repeat is None:
                continue
            best = repeat
        lo, hi = BAND_LOW * best["level"], best["level"]
        if best["kind"] == "repeat":
            band = [cl for cl in c.claims if cl["a"] == best["level"]]
        else:
            band = [cl for cl in c.claims if lo <= cl["a"] < hi and (best["kind"] == "all" or
                                                                       (best["kind"] == "whole") == cl["whole"])]
        peer_totals = [totals[p.no] for p in peers]
        results.append({
            "claimant": c, "n": n, "band": band, "peers_label": peers_label, "whole_ledger": whole_ledger,
            "closeness": (1.0 if best["kind"] == "repeat" else
                          sum((cl["a"] / hi - BAND_LOW) / (1 - BAND_LOW) for cl in band) / len(band)),
            "total": totals[c.no], "peer_median_total": median(peer_totals) if peer_totals else 0.0,
            "self_share": sum(cl["preparer_id"] == c.person_id for cl in c.claims) / n,
            **best,
        })
    return results, {"self_rate": self_rate, "typical": typical, "levels": levels, "origins": origins}


def _lead(r: dict, ctx: dict, people: PeopleGraph, fixed: set[float]) -> Lead:
    """See module docstring for the formula."""
    c, band, level = r["claimant"], r["band"], r["level"]
    band_total = sum(cl["a"] for cl in band)
    distinct = len({cl["a"] for cl in band}) / len(band)
    whole_profile = r["kind"] == "whole" or (r["kind"] == "all" and distinct <= DISTINCT_SHARE)
    base = strength(r["closeness"], band_total, ctx["typical"], r["k"]) * (1 - r["chance"])
    bonuses = []
    if not whole_profile:
        if c.repayments:
            bonuses.append((0.05, f"{c.repayments} repayment(s) of an overclaimed amount"))
        if r["peer_median_total"] and r["total"] >= 1.5 * r["peer_median_total"]:
            bonuses.append((0.03, f"total claims {money(r['total'])} vs a peer median of "
                                  f"{money(r['peer_median_total'])}"))
        if r["self_share"] - ctx["self_rate"] >= 0.5:
            bonuses.append((0.02, "prepares own claims, unlike most claimants"))
    score = min(1.0, base + sum(b for b, _ in bonuses))
    if whole_profile:
        score = min(score, ROUND_CAP)
    origin = ctx["origins"].get(level, "a level found from the amounts")
    if level not in fixed:
        origin += " (found from the amounts, not a policy text)"
    request = max(band, key=lambda cl: (cl["a"], cl["posting_date"], cl["entry_number"]))["entry_number"]
    who = people.describe(c.person_id) if people.by_id(c.person_id) else f"employee {c.no}"
    profile = {"cents": "amounts with cents, as on receipts", "whole": "whole amounts (allowance-like)",
               "all": "all amounts (this ledger records whole amounts, so allowances cannot be told apart)",
               "repeat": "the same amount with cents again and again"}[r["kind"]]
    if r["kind"] == "repeat":
        finding = (f"{r['k']} of {r['n']} expense claims are for exactly {money(level)} ({profile}); "
                   f"{r['peers_label']} repeat an amount at most about {r['expected']:.0f} time(s).")
    else:
        finding = (f"{r['k']} of {r['n']} expense claims sit just under {money(level)} ({profile}); "
                   f"{r['peer_share']:.1%} of the claims of {r['peers_label']} fall in that band, so "
                   f"{r['expected']:.1f} were expected (chance {r['chance']:.2g}). The level is {origin}.")
    summary = (
        f"Claimant {who}, employee {c.no}: {finding} Total claimed {money(r['total'])}."
        + (" Other signals: " + "; ".join(t for _, t in bonuses) + "." if bonuses else "")
        + (" Whole amounts under the line look like receipt-free allowances, which cannot be contradicted "
           "without a receipt, so this profile is weak." if whole_profile else
           " The claim form and its receipts for the requested claim confirm or clear an overclaim.")
        + f" Candidate (hint, not an accusation): the claimant {who}."
    )
    entry_ids = [request] + [cl["entry_number"] for cl in sorted(band, key=lambda cl: (-cl["a"], cl["posting_date"], cl["entry_number"]))][:10]
    return make_lead(
        PATTERN, entry_ids, request_entry_id=request, counterparties=[],
        candidate_person_ids=[c.person_id] if people.by_id(c.person_id) else [],
        proving_document_kinds=PROVING, strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
        subject=f"employee {c.no}",
    )


@finder(PATTERN, requires=EMPLOYEE_REQUIRES + LEDGER_SIDES_REQUIRES, needs_prepared=False)
def find(db, people: PeopleGraph):
    """Claimants whose claims pile up just under a level, unlike their peers."""
    roles = employee_roles(db)
    if not roles.expense_sources:
        return [], [f"{PATTERN}: degraded — no expense-claim source found (no source whose entries name "
                    f"employees, other than the payroll source)"]
    notes = [f"{PATTERN}: degraded — {reason}"] if (reason := roles.thin(roles.expense_sources)) else []
    fixed = {float(v) for v in people.limits()}
    rows = query_rows(db, _sql(db, roles.expense_sources))
    results, ctx = _analyse(rows, sorted(fixed))
    return [_lead(r, ctx, people, fixed) for r in results], notes
