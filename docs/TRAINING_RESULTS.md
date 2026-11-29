# Training benchmark results (Task 43)

## History

| Measured on | Budgeted run: ready | strong_candidate | accomplice | in all | Wrongly ready / strong |
|---|---|---|---|---|---|
| `a65aab3` plus other agents' uncommitted changes (first measurement, Task 43) | 0/5 | 0/7 | 0/5 | **0 of 17** | 0 / 0 |
| `b1b62e2` (Task 57, this page) | 1/5 | 5/7 | 2/5 | **8 of 17** | 0 / 0 |

With documents (oracle, and oracle + message reading) on `b1b62e2`: 1/5, 5/7, 2/5 (first measurement: 0/5, 1/7, 0/5).
Practice: cold 3 of 6 ready (p-00343, p-00293, p-00105), warm 6 of 6 ready, 0 wrong (first measurement: the same).
The practice rows run on a copy of the working tree's data/practice, which on `b1b62e2` includes 796 untracked fact files.
The hand-written analysis at the end was written for the first measurement (`a65aab3`) and was not rewritten.

Measured on commit `b1b62e2`. Offline: documents served from the fixtures by a mocked endpoint, reader with parsers only (llm=None), no network. Regenerate with `uv run python scripts/training_benchmark.py`. Practice row: a cold start on a scratch copy of data/practice whose PBC log was emptied; only entries in the practice cache can be served (any other choice is refused, costs no unit, and is a lost choice); stored Gemini readings of practice correspondence are reused from the fact cache, which the training cases do not have.

## Summary

| Case | Culprit (expected) | Budgeted run | Units until found | Oracle: deciding documents held | Oracle + message reading | Wrongly ready | Wrongly strong | Opening (fired/available) | Opening matches truth |
|---|---|---|---|---|---|---|---|---|---|
| T01 | p-11002 (strong_candidate) | strong_candidate | 8 | strong_candidate | strong_candidate | 0 | 0 | cash 0/5; books 3/8 (s3.capex_vs_repairs, s8.tight_target, s8.personal_targets); group 0/1 -> leans books | yes |
|  | p-11003 (accomplice) | accomplice_candidate | 8 | accomplice_candidate | accomplice_candidate |  |  |  |  |
| T02 | p-12018 (strong_candidate) | strong_candidate | 5 | strong_candidate | strong_candidate | 0 | 0 | cash 0/5; books 1/6 (s3.yearend_credited); group 0/1 -> leans books | yes |
| T03 | p-13002 (strong_candidate) | strong_candidate | 5 | strong_candidate | strong_candidate | 0 | 0 | cash 0/5; books 3/6 (s6.senior_journals, s8.tight_target, s8.personal_targets); group 1/1 (s6.senior_journals) -> leans group | yes |
|  | p-13005 (accomplice) | accomplice_candidate | 5 | accomplice_candidate | accomplice_candidate |  |  |  |  |
| T04 | p-14018 (strong_candidate) | only a lead | - | only a lead | only a lead | 0 | 0 | cash 0/5; books 2/6 (s8.tight_target, s8.personal_targets); group 0/1 -> leans books | yes |
| T05 | p-15014 (strong_candidate) | strong_candidate | 5 | strong_candidate | strong_candidate | 0 | 0 | cash 0/5; books 2/6 (s8.tight_target, s8.personal_targets); group 0/1 -> leans books | yes |
| T06 | p-16014 (strong_candidate) | strong_candidate | 5 | strong_candidate | strong_candidate | 0 | 0 | cash 1/5 (s6.self_approval); books 0/6; group 0/2 -> leans cash | yes |
| T07 | p-17011 (ready) | only a lead | - | only a lead | only a lead | 0 | 0 | cash 1/5 (s5.duplicates); books 1/6 (s3.yearend_credited); group 0/2 -> leans cash | yes |
| T08 | p-18014 (ready) | invisible | - | strong_candidate | strong_candidate | 0 | 0 | cash 0/5; books 0/6; group 0/1 -> no world stands out | no verdict |
| T09 | p-19001 (ready) | strong_candidate | 5 | strong_candidate | strong_candidate | 0 | 0 | cash 1/5 (s4.manual_wire_share); books 0/6; group 0/1 -> leans cash | yes |
| T10 | p-20020 (ready) | invisible | - | strong_candidate | strong_candidate | 0 | 0 | cash 0/5; books 0/6; group 0/1 -> no world stands out | no verdict |
|  | p-20019 (accomplice) | invisible | - | only a lead | only a lead |  |  |  |  |
| T11 | p-21002 (strong_candidate) | only a lead | - | only a lead | only a lead | 0 | 0 | cash 1/5 (s6.self_approval); books 3/6 (s6.senior_journals, s8.tight_target, s8.personal_targets); group 1/2 (s6.senior_journals) -> no world stands out | no verdict |
|  | p-21005 (accomplice) | only a lead | - | only a lead | only a lead |  |  |  |  |
| T12 | p-22003 (ready) | ready | 6 | ready | ready | 0 | 0 | cash 2/5 (s4.manual_wire_share, s6.self_approval); books 1/6 (s6.senior_journals); group 1/2 (s6.senior_journals) -> leans group | yes |
|  | p-22004 (accomplice) | only a lead | - | only a lead | only a lead |  |  |  |  |
| practice | p-00019 (ready) | invisible | - | - | - | 0 | 0 | cash 2/5 (s4.unexplained_payees, s6.self_approval); books 0/9; group 0/2 -> leans cash | yes |
|  | p-00343 (ready) | ready | 13 | - | - |  |  |  |  |
|  | p-00293 (ready) | ready | 13 | - | - |  |  |  |  |
|  | p-00105 (ready) | ready | 14 | - | - |  |  |  |  |
|  | p-00339 (ready) | only a lead | - | - | - |  |  |  |  |
|  | p-00326 (ready) | invisible | - | - | - |  |  |  |  |
| practice_warm | p-00019 (ready) | ready | 0 | - | - | 0 | 0 | cash 2/5 (s4.unexplained_payees, s6.self_approval); books 0/9; group 0/2 -> leans cash | yes |
|  | p-00343 (ready) | ready | 0 | - | - |  |  |  |  |
|  | p-00293 (ready) | ready | 0 | - | - |  |  |  |  |
|  | p-00105 (ready) | ready | 0 | - | - |  |  |  |  |
|  | p-00339 (ready) | ready | 0 | - | - |  |  |  |  |
|  | p-00326 (ready) | ready | 0 | - | - |  |  |  |  |

## Totals (training cases only)

**Budgeted run (selector chooses within the unit budget)**

| Expected | n | ready | strong_candidate | accomplice_candidate | only a lead | invisible | recall at the expected tier or better |
|---|---|---|---|---|---|---|---|
| ready | 5 | 1 | 1 | 0 | 1 | 2 | 1/5 |
| strong_candidate | 7 | 0 | 5 | 0 | 2 | 0 | 5/7 |
| accomplice | 5 | 0 | 0 | 2 | 2 | 1 | 2/5 |

**Oracle (the culprits' deciding entries requested as well)**

| Expected | n | ready | strong_candidate | accomplice_candidate | only a lead | invisible | recall at the expected tier or better |
|---|---|---|---|---|---|---|---|
| ready | 5 | 1 | 3 | 0 | 1 | 0 | 1/5 |
| strong_candidate | 7 | 0 | 5 | 0 | 2 | 0 | 5/7 |
| accomplice | 5 | 0 | 0 | 2 | 3 | 0 | 2/5 |

**Oracle + a stand-in for Gemini's message reading (each message body a statement)**

| Expected | n | ready | strong_candidate | accomplice_candidate | only a lead | invisible | recall at the expected tier or better |
|---|---|---|---|---|---|---|---|
| ready | 5 | 1 | 3 | 0 | 1 | 0 | 1/5 |
| strong_candidate | 7 | 0 | 5 | 0 | 2 | 0 | 5/7 |
| accomplice | 5 | 0 | 0 | 2 | 3 | 0 | 2/5 |

- Wrongly ready (budgeted + oracle runs, training): **0**
- Wrongly strong candidate (budgeted, training): **0**
- Median units until a culprit was found (found ones only): **5** (n=9)

## Per case

### T01 Line costs capitalised on CFO instruction (WorldCom, 2001-2002)

- Ledger: 1958 lines, 841 entries; formats: ledger dates mdy; decimal '.'; headers practice; account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates iso; entries GJ-
- Unit budget 25; used 8; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, costs_as_assets, payroll_outliers; cross-checks fired: amount_vs_bank_or_ledger, capitalised_by_journal
- Opening: cash 0/5; books 3/8 (s3.capex_vs_repairs, s8.tight_target, s8.personal_targets); group 0/1 -> leans books; not available: books: s3.stock_gains_year_end; cash: s7.shared_bank, s7.after_leave; group: s6.pair_routing; truth worlds ['books', 'group']; match: True
- Oracle pass: 0 extra unit(s); statuses {'cleared': 4, 'open': 3, 'strong_candidate': 6}
- **p-11002** (costs capitalised by instruction; expected strong_candidate): budgeted **strong_candidate** after 8 unit(s); oracle **strong_candidate**; with message reading **strong_candidate**
- **p-11003** (costs capitalised by instruction (passed the instruction on); expected accomplice): budgeted **accomplice_candidate** after 8 unit(s); oracle **accomplice_candidate**; with message reading **accomplice_candidate**
<details><summary>Reasoning text for p-11002 (strong_candidate, promoted)</summary>

```
Kaja C. Marchetti (p-11002), chief financial officer, had running costs moved into fixed assets by manual journal entries that no document supports.
What the records show:
1. Kaja C. Marchetti approved journal voucher JV-000839 [doc-0b328014af1574f9b54b].
2. GJ-2025-0000226 on 18 Apr 2025 moves 1,500,000.00 from Source account LINE COSTS 001 Network line costs to Source account FIXED ASSET 002 Construction in progress (voucher JV-000837, reason 'per CFO instruction') [doc-f16fa3f85be2a46cdd61, doc-e118649fa194e63c3b41, doc-6750bf66275bd86b4a20].
3. GJ-2025-0000437 on 17 Jul 2025 moves 2,200,000.00 from Source account LINE COSTS 001 Network line costs to Source account FIXED ASSET 002 Construction in progress (voucher JV-000838, reason 'per CFO instruction') [doc-e118649fa194e63c3b41, doc-f16fa3f85be2a46cdd61, doc-6750bf66275bd86b4a20].
4. GJ-2025-0000652 on 16 Oct 2025 moves 2,800,000.00 from Source account LINE COSTS 001 Network line costs to Source account FIXED ASSET 002 Construction in progress (voucher JV-000839, reason 'per CFO instruction') [doc-6750bf66275bd86b4a20, doc-f16fa3f85be2a46cdd61, doc-e118649fa194e63c3b41].
5. On 16 Apr 2025 Kaja C. Marchetti wrote to Dorian S. Strickland (p-11003): "Book 1,500,000.00 of line costs to prepaid capacity before the earnings release. Do not wait for support." [doc-f16fa3f85be2a46cdd61].
6. On 15 Jul 2025 Kaja C. Marchetti wrote to Dorian S. Strickland: "Book 2,200,000.00 of line costs to prepaid capacity before the earnings release. Do not wait for support." [doc-e118649fa194e63c3b41].
7. On 14 Oct 2025 Kaja C. Marchetti wrote to Dorian S. Strickland: "Book 2,800,000.00 of line costs to prepaid capacity before the earnings release. Do not wait for support." [doc-6750bf66275bd86b4a20].
Why this is not an error: Kaja C. Marchetti vouched for it in writing. Kaja C. Marchetti made or instructed each of the 3 contradicted entries between 18 Apr 2025 and 16 Oct 2025, each on its own document [doc-0b328014af1574f9b54b, doc-6750bf66275bd86b4a20, doc-f16fa3f85be2a46cdd61].
Entries:
- GJ-2025-0000226: the journal entry of 1500000.00 on 18 Apr 2025 ('Transfer of line costs to prepaid capacity'), moved from expense to asset [doc-efe806af05ad8283f25e].
- GJ-2025-0000437: the journal entry of 2200000.00 on 17 Jul 2025 ('Transfer of line costs to prepaid capacity'), moved from expense to asset [doc-bbe80423b064c746dfdb].
- GJ-2025-0000652: the journal entry of 2800000.00 on 16 Oct 2025 ('Transfer of line costs to prepaid capacity'), moved from expense to asset [doc-0b328014af1574f9b54b].
Not to blame: Wim K. Halvorsen (p-11004): keyed the entries after Kaja C. Marchetti's approval [doc-efe806af05ad8283f25e].
No document shows a documented target that depended on these entries. That Kaja C. Marchetti is responsible therefore rests on the auditor's judgement. The auditor's stated reason, in the auditor's own words: Interviewed the person with the department head present; the booking was made to reach the target.
```
</details>
<details><summary>Reasoning text for p-11003 (strong_candidate, promoted)</summary>

```
Dorian S. Strickland (p-11003), financial controller, booked the entries GJ-2025-0000226, GJ-2025-0000437 and GJ-2025-0000652, which the documents do not support, on the written instruction of Kaja C. Marchetti (p-11002) [doc-f16fa3f85be2a46cdd61, doc-e118649fa194e63c3b41, doc-6750bf66275bd86b4a20].
What the records show:
1. Dorian S. Strickland carried out the act Kaja C. Marchetti instructed in writing on 2025-10-14; the documents contradict it [doc-6750bf66275bd86b4a20].
2. GJ-2025-0000226 on 18 Apr 2025 moves 1,500,000.00 from Source account LINE COSTS 001 Network line costs to Source account FIXED ASSET 002 Construction in progress (voucher JV-000837, reason 'per CFO instruction') [doc-f16fa3f85be2a46cdd61, doc-e118649fa194e63c3b41, doc-6750bf66275bd86b4a20].
3. GJ-2025-0000437 on 17 Jul 2025 moves 2,200,000.00 from Source account LINE COSTS 001 Network line costs to Source account FIXED ASSET 002 Construction in progress (voucher JV-000838, reason 'per CFO instruction') [doc-e118649fa194e63c3b41, doc-f16fa3f85be2a46cdd61, doc-6750bf66275bd86b4a20].
4. GJ-2025-0000652 on 16 Oct 2025 moves 2,800,000.00 from Source account LINE COSTS 001 Network line costs to Source account FIXED ASSET 002 Construction in progress (voucher JV-000839, reason 'per CFO instruction') [doc-6750bf66275bd86b4a20, doc-f16fa3f85be2a46cdd61, doc-e118649fa194e63c3b41].
5. On 16 Apr 2025 Kaja C. Marchetti wrote to Dorian S. Strickland: "Book 1,500,000.00 of line costs to prepaid capacity before the earnings release. Do not wait for support." [doc-f16fa3f85be2a46cdd61].
6. On 17 Apr 2025 Dorian S. Strickland replied: "Please post the prepaid capacity transfer of 1,500,000.00 today as the CFO asked." [doc-f16fa3f85be2a46cdd61].
7. On 15 Jul 2025 Kaja C. Marchetti wrote to Dorian S. Strickland: "Book 2,200,000.00 of line costs to prepaid capacity before the earnings release. Do not wait for support." [doc-e118649fa194e63c3b41].
8. On 16 Jul 2025 Dorian S. Strickland replied: "Please post the prepaid capacity transfer of 2,200,000.00 today as the CFO asked." [doc-e118649fa194e63c3b41].
9. On 14 Oct 2025 Kaja C. Marchetti wrote to Dorian S. Strickland: "Book 2,800,000.00 of line costs to prepaid capacity before the earnings release. Do not wait for support." [doc-6750bf66275bd86b4a20].
10. On 15 Oct 2025 Dorian S. Strickland replied: "Please post the prepaid capacity transfer of 2,800,000.00 today as the CFO asked." [doc-6750bf66275bd86b4a20].
Why this is not an error: Dorian S. Strickland was asked about it 3 times and stood by it each time. Dorian S. Strickland gave a written instruction for each of the 3 contradicted entries between 18 Apr 2025 and 16 Oct 2025, each on its own document [doc-6750bf66275bd86b4a20, doc-e118649fa194e63c3b41, doc-f16fa3f85be2a46cdd61].
Entries:
- GJ-2025-0000226: the journal entry of 1500000.00 on 18 Apr 2025 ('Transfer of line costs to prepaid capacity'), moved from expense to asset [doc-efe806af05ad8283f25e].
- GJ-2025-0000437: the journal entry of 2200000.00 on 17 Jul 2025 ('Transfer of line costs to prepaid capacity'), moved from expense to asset [doc-bbe80423b064c746dfdb].
- GJ-2025-0000652: the journal entry of 2800000.00 on 16 Oct 2025 ('Transfer of line costs to prepaid capacity'), moved from expense to asset [doc-0b328014af1574f9b54b].
Not to blame: Wim K. Halvorsen (p-11004): keyed the entries after Kaja C. Marchetti's approval [doc-efe806af05ad8283f25e].
The documents show that Dorian S. Strickland booked the entries on Kaja C. Marchetti's written instruction and the record that contradicts them; that Dorian S. Strickland knew the booking was unsupported rests on the auditor's judgement. The auditor's stated reason, in the auditor's own words: Interviewed the person with the department head present; the booking was made to reach the target.
```
</details>

### T02 Bill-and-hold and channel stuffing (Sunbeam, 1996-1998)

- Ledger: 1985 lines, 843 entries; formats: ledger dates iso; decimal '.'; headers practice; account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates long; entries GJ-
- Unit budget 25; used 13; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, payroll_outliers, period_shift; cross-checks fired: amount_vs_bank_or_ledger, credit_after_period_no_return, revenue_before_delivery
- Opening: cash 0/5; books 1/6 (s3.yearend_credited); group 0/1 -> leans books; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; group: s6.pair_routing; truth worlds ['books']; match: True
- Oracle pass: 0 extra unit(s); statuses {'cleared': 4, 'open': 4, 'strong_candidate': 2}
- **p-12018** (bill and hold before year end; expected strong_candidate): budgeted **strong_candidate** after 5 unit(s); oracle **strong_candidate**; with message reading **strong_candidate**
<details><summary>Reasoning text for p-12018 (strong_candidate, promoted)</summary>

```
Fabian P. Nakashima (p-12018), sales director, had revenue booked in a period before the goods were shipped.
What the records show:
1. Fabian P. Nakashima overrode the billing release on the sales orders SO-600831, SO-600834 and SO-600837 [doc-534834f29de52e14e0fd, doc-e7996fca73802ddedd1b, doc-d061da71df46e2bdfbe5].
2. Fabian P. Nakashima certifies, is measured by or is paid on incentive Booked (2025); without the cited entries the threshold would have been missed [doc-9d50cc80e3b3c06394fe].
3. The delivery notes DN-11832 and DN-11835 give shipped on 9 Jan 2026 and 10 Jan 2026 [doc-178f7223cd882986c677, doc-feede6f86d6626c72527].
4. The dispatch records SO-600831, SO-600837 and SO-600834 give shipped on 9 Jan 2026, 11 Jan 2026 and 10 Jan 2026 [doc-4e0ce803e5ccbf46e810, doc-607f8bfbdd1d7fb98fcc, doc-7c816aa61071b41e4724].
Why this is not an error: Fabian P. Nakashima overrode the billing release personally. Fabian P. Nakashima overrode each of the 3 contradicted entries between 29 Dec 2025 and 31 Dec 2025, each on its own document [doc-534834f29de52e14e0fd, doc-d061da71df46e2bdfbe5, doc-e7996fca73802ddedd1b].
Entries:
- GJ-2025-0000750: the sales invoice INV-30831 to Pinecrest Retail Group Ltd for 184000.00, booked on 29 Dec 2025 [doc-ddc922e026083c156a4a].
- GJ-2025-0000752: the sales invoice INV-30834 to Kestrel Mining Co for 226500.00, booked on 30 Dec 2025 [doc-b49b6fc8cbee932364b2].
- GJ-2025-0000755: the sales invoice INV-30837 to Lodestar Metals Ltd for 151250.00, booked on 31 Dec 2025 [doc-ffb8a05933bdbd6ebab2].
The documents show the misstatement, the target, the decision and that Fabian P. Nakashima knew; no document shows a payment to Fabian P. Nakashima. This type of misstatement is not accused automatically; an auditor reviewed the documents above and concluded that Fabian P. Nakashima is responsible. The auditor's stated reason, in the auditor's own words: Interviewed the person with the department head present; the booking was made to reach the target.
```
</details>

### T03 Cookie-jar reserves (Dell, FY2002-FY2005)

- Ledger: 1888 lines, 799 entries; formats: ledger dates dmy; decimal ','; headers renamed; account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates iso; entries GJ-
- Unit budget 20; used 8; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, manual_topside, payroll_outliers; cross-checks fired: amount_vs_bank_or_ledger, reserve_released_without_exposure
- Opening: cash 0/5; books 3/6 (s6.senior_journals, s8.tight_target, s8.personal_targets); group 1/1 (s6.senior_journals) -> leans group; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; group: s6.pair_routing; truth worlds ['books', 'group']; match: True
- Oracle pass: 0 extra unit(s); statuses {'cleared': 4, 'strong_candidate': 2}
- **p-13002** (cookie-jar reserve; expected strong_candidate): budgeted **strong_candidate** after 5 unit(s); oracle **strong_candidate**; with message reading **strong_candidate**
- **p-13005** (cookie-jar reserve (posted the entries); expected accomplice): budgeted **accomplice_candidate** after 5 unit(s); oracle **accomplice_candidate**; with message reading **accomplice_candidate**
<details><summary>Reasoning text for p-13002 (strong_candidate, promoted)</summary>

```
Edda W. Kerrigan (p-13002), chief financial officer, had a reserve released into profit at a period end although the ledger shows no cost was ever charged against it.
What the records show:
1. Edda W. Kerrigan approved journal voucher JV-000796 [doc-ed179366b4800da9380c].
2. Bastian C. Ivarsson (p-13005) prepared the journal entries GJ-2025-0000587 and GJ-2025-0000784 on Edda W. Kerrigan's written instruction [doc-6098421d1c5003457648, doc-b85ac9342fc0b0e66c08, doc-07e93c81ece0164b89c7, doc-ed179366b4800da9380c].
3. GJ-2025-0000587 on 30 Sep 2025 (the last day of 2025-Q3) releases 300,000.00 of Source account ACCRUED 002 Corporate contingencies into Source account PROF FEES 001 Professional fees (voucher JV-000795, reason 'no longer required'); Source account ACCRUED 002 Corporate contingencies was built by 2 journal(s) totalling 800,000.00 (GJ-2025-0000186, GJ-2025-0000386) and no invoice or payment ever used it [doc-6098421d1c5003457648, doc-07e93c81ece0164b89c7].
4. GJ-2025-0000784 on 31 Dec 2025 (the last day of 2025) releases 500,000.00 of Source account ACCRUED 002 Corporate contingencies into Source account PROF FEES 001 Professional fees (voucher JV-000796, reason 'no longer required'); Source account ACCRUED 002 Corporate contingencies was built by 2 journal(s) totalling 800,000.00 (GJ-2025-0000186, GJ-2025-0000386) and no invoice or payment ever used it [doc-07e93c81ece0164b89c7, doc-6098421d1c5003457648].
5. Edda W. Kerrigan certifies, is measured by or is paid on target Operating profit (2025-Q3); without the cited entries the threshold would have been missed [management_targets/all.csv line 6].
6. On 30 Sep 2025 Edda W. Kerrigan wrote to Bastian C. Ivarsson: "Release 300,000.00 from the contingency reserve so the quarter meets the plan." [doc-6098421d1c5003457648].
7. On 31 Dec 2025 Edda W. Kerrigan wrote to Bastian C. Ivarsson: "Release 500,000.00 from the contingency reserve so the quarter meets the plan." [doc-07e93c81ece0164b89c7].
Why this is not an error: Edda W. Kerrigan vouched for it in writing. It happened twice between 30 Sep 2025 and 31 Dec 2025.
Entries:
- GJ-2025-0000587: the journal entry of 300000.00 on 30 Sep 2025 ('Release of corporate contingencies'), a reserve released into profit [doc-b85ac9342fc0b0e66c08].
- GJ-2025-0000784: the journal entry of 500000.00 on 31 Dec 2025 ('Release of corporate contingencies'), a reserve released into profit [doc-ed179366b4800da9380c].
No document shows that Edda W. Kerrigan knew the entries were wrong. That Edda W. Kerrigan is responsible therefore rests on the auditor's judgement. The auditor's stated reason, in the auditor's own words: Interviewed the person with the department head present; the booking was made to reach the target.
```
</details>
<details><summary>Reasoning text for p-13005 (strong_candidate, promoted)</summary>

```
Bastian C. Ivarsson (p-13005), assistant controller, prepared the journal entries GJ-2025-0000587 and GJ-2025-0000784, which the documents do not support, on the written instruction of Edda W. Kerrigan (p-13002) [doc-6098421d1c5003457648, doc-b85ac9342fc0b0e66c08, doc-07e93c81ece0164b89c7, doc-ed179366b4800da9380c].
What the records show:
1. Bastian C. Ivarsson prepared journal vouchers JV-000795 and JV-000796 [doc-b85ac9342fc0b0e66c08, doc-ed179366b4800da9380c].
2. GJ-2025-0000587 on 30 Sep 2025 (the last day of 2025-Q3) releases 300,000.00 of Source account ACCRUED 002 Corporate contingencies into Source account PROF FEES 001 Professional fees (voucher JV-000795, reason 'no longer required'); Source account ACCRUED 002 Corporate contingencies was built by 2 journal(s) totalling 800,000.00 (GJ-2025-0000186, GJ-2025-0000386) and no invoice or payment ever used it [doc-6098421d1c5003457648, doc-07e93c81ece0164b89c7].
3. GJ-2025-0000784 on 31 Dec 2025 (the last day of 2025) releases 500,000.00 of Source account ACCRUED 002 Corporate contingencies into Source account PROF FEES 001 Professional fees (voucher JV-000796, reason 'no longer required'); Source account ACCRUED 002 Corporate contingencies was built by 2 journal(s) totalling 800,000.00 (GJ-2025-0000186, GJ-2025-0000386) and no invoice or payment ever used it [doc-07e93c81ece0164b89c7, doc-6098421d1c5003457648].
4. On 30 Sep 2025 Edda W. Kerrigan wrote to Bastian C. Ivarsson: "Release 300,000.00 from the contingency reserve so the quarter meets the plan." [doc-6098421d1c5003457648].
5. On 31 Dec 2025 Edda W. Kerrigan wrote to Bastian C. Ivarsson: "Release 500,000.00 from the contingency reserve so the quarter meets the plan." [doc-07e93c81ece0164b89c7].
Why this is not an error: It happened twice between 30 Sep 2025 and 31 Dec 2025.
Entries:
- GJ-2025-0000587: the journal entry of 300000.00 on 30 Sep 2025 ('Release of corporate contingencies'), a reserve released into profit [doc-b85ac9342fc0b0e66c08].
- GJ-2025-0000784: the journal entry of 500000.00 on 31 Dec 2025 ('Release of corporate contingencies'), a reserve released into profit [doc-ed179366b4800da9380c].
The documents show that Bastian C. Ivarsson prepared the journal entries on Edda W. Kerrigan's written instruction and the record that contradicts them; that Bastian C. Ivarsson knew the booking was unsupported rests on the auditor's judgement. The auditor's stated reason, in the auditor's own words: Interviewed the person with the department head present; the booking was made to reach the target.
```
</details>

### T04 Round-trip revenue: company pays vendors who buy its ads (Homestore, 2000-2001)

- Ledger: 1968 lines, 846 entries; formats: ledger dates mdy; decimal '.'; headers practice; account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates iso; entries GJ-
- Unit budget 25; used 7; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, fast_payment, payroll_outliers, self_funded_customer; cross-checks fired: amount_vs_bank_or_ledger, payee_account_held_by_other, requester_accepted_no_stores
- Opening: cash 0/5; books 2/6 (s8.tight_target, s8.personal_targets); group 0/1 -> leans books; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; group: s6.pair_routing; truth worlds ['books']; match: True
- Oracle pass: 2 extra unit(s); statuses {'cleared': 4, 'open': 7}
- **p-14018** (round-trip revenue funded through a vendor; expected strong_candidate): budgeted **open**; oracle **open**; with message reading **open**
  - lost at: **selector never requested the deciding entry** — GJ-2025-0000405, GJ-2025-0000380
  - oracle lost at: **gate element missing** — registry_extract doc-938a7ba81d82a8fc9bac names 'Corin T. Vasquell' as director of Tavish Market Research Ltd, but the name does not match one person on the staff list exactly, so it supports no one; registry_extract doc-938a7ba81d82a8fc9bac names 'Corin T. Vasquell' as owner of Tavish Market Research Ltd, but the name does not match one person on the staff list exactly, so it supports no one (checks: invoice_price_above_standard, payee_account_held_by_other, requester_accepted_no_stores)
  - with message reading lost at: **gate element missing** — registry_extract doc-938a7ba81d82a8fc9bac names 'Corin T. Vasquell' as director of Tavish Market Research Ltd, but the name does not match one person on the staff list exactly, so it supports no one; registry_extract doc-938a7ba81d82a8fc9bac names 'Corin T. Vasquell' as owner of Tavish Market Research Ltd, but the name does not match one person on the staff list exactly, so it supports no one (checks: invoice_price_above_standard, payee_account_held_by_other, requester_accepted_no_stores)

### T05 Phantom inventory in stores the auditors would not count (Phar-Mor, 1989-1992)

- Ledger: 1874 lines, 794 entries; formats: ledger dates mdy; decimal '.'; headers practice; no account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates iso; entries GJ-
- Unit budget 20; used 7; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, manual_topside, payroll_outliers; cross-checks fired: amount_vs_bank_or_ledger, count_not_supported, credit_after_period_no_return
- Opening: cash 0/5; books 2/6 (s8.tight_target, s8.personal_targets); group 0/1 -> leans books; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; group: s6.pair_routing; truth worlds ['books']; match: True
- Oracle pass: 0 extra unit(s); statuses {'cleared': 4, 'open': 2, 'strong_candidate': 1}
- **p-15014** (count raised above the movement records; expected strong_candidate): budgeted **strong_candidate** after 5 unit(s); oracle **strong_candidate**; with message reading **strong_candidate**
<details><summary>Reasoning text for p-15014 (strong_candidate, promoted)</summary>

```
Linus B. Gallagher (p-15014), operations manager, raised the counted quantity of a stock count after it was signed, above what the stock movements support.
What the records show:
1. On 3 Jan 2026 Linus B. Gallagher changed the counted quantity SK-003 of SC-2025-Q4-STORE-1 from 130 to 1930 [doc-9f130f7dbebd75ecde7d].
2. Count SC-2025-Q4-STORE-1 on 31 Dec 2025 (Main store (STORE-1)) records 1930 of SK-003 against a book quantity of 130: 1800 more (1384.6%, 28,800.00 at unit cost; normal count variances in the held sheets stay below 5.0%); the change log shows Linus B. Gallagher raising the counted quantity (130 -> 1930) after the count was signed; the held movement listing doc-4390cbc32259d766f803 covering SK-003 at that site shows no inbound movement within 7 days of the count that would explain it [doc-5c853ec7dad7599605a5, doc-4390cbc32259d766f803, doc-9f130f7dbebd75ecde7d].
3. Count SC-2025-Q4-STORE-1 on 31 Dec 2025 (Main store (STORE-1)) records 2640 of SK-006 against a book quantity of 140: 2500 more (1785.7%, 47,500.00 at unit cost; normal count variances in the held sheets stay below 5.0%); the change log shows Linus B. Gallagher raising the counted quantity (140 -> 2640) after the count was signed; the held movement listing doc-4390cbc32259d766f803 covering SK-006 at that site shows no inbound movement within 7 days of the count that would explain it [doc-5c853ec7dad7599605a5, doc-4390cbc32259d766f803, doc-9f130f7dbebd75ecde7d].
4. The journal voucher JV-000793 gives purpose Stock count adjustment SC-2025-Q4-STORE-1 [doc-101a9cb999cd27ce4d7a].
Entries:
- GJ-2025-0000778: the journal entry of 76351.00 on 31 Dec 2025 ('Stock count adjustment SC-2025-Q4-STORE-1'), a count raised after it was signed [doc-101a9cb999cd27ce4d7a].
Not to blame: Dorian D. Novak (p-15003): approved within the authority matrix limit for Financial controller (250,000.00) [doc-101a9cb999cd27ce4d7a].
No document shows a documented target that depended on these entries, that Linus B. Gallagher made or instructed the booking or that Linus B. Gallagher knew the entries were wrong. That Linus B. Gallagher is responsible therefore rests on the auditor's judgement. The auditor's stated reason, in the auditor's own words: Interviewed the person with the department head present; the booking was made to reach the target.
```
</details>

### T06 Warehouse manager sells stock out of the yard (US Navy Military Sealift Command warehouse, 2018-2019)

- Ledger: 1873 lines, 794 entries; formats: ledger dates mdy; decimal '.'; headers practice; account prefix; suppliers in company/vendor-register.csv ['Vendor ID', 'Vendor name', 'Category', 'City']; staff in company/staff-directory.csv; document dates iso; entries GJ-
- Unit budget 20; used 7; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, payroll_outliers, self_approval; cross-checks fired: amount_vs_bank_or_ledger, scrapped_stock_issued_out
- Opening: cash 1/5 (s6.self_approval); books 0/6; group 0/2 -> leans cash; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; truth worlds ['cash']; match: True
- Oracle pass: 1 extra unit(s); statuses {'cleared': 4, 'open': 1, 'strong_candidate': 2}
- **p-16014** (stock taken and hidden by write-offs; expected strong_candidate): budgeted **strong_candidate** after 5 unit(s); oracle **strong_candidate**; with message reading **strong_candidate**
<details><summary>Reasoning text for p-16014 (strong_candidate, promoted)</summary>

```
Tilda L. Oyelaran (p-16014), operations manager, had stock written off as scrapped that the stock records show leaving on a delivery note.
What the records show:
1. GJ-2025-0000741 on 19 Dec 2025 writes off 24,300.00 of stock, the voucher JV-000793 giving the reason 'water damage, scrapped'; the held stock movement listing records the goods leaving: 18 Dec 2025 issue of 60 MS-002 on DN-W4, not a scrapping; the delivery note sends them to 776 Foundry Lane; Ostrava Vale with no sales order or customer invoice, released by Tilda L. Oyelaran; that is the home address of Tilda L. Oyelaran [doc-5db5d9c66aba96f62dd1, doc-f0e3349cc7b977f1ef74, doc-5386278d02e4bf28dd6f, doc-c2d4c02ca5d66e1893cf, doc-018b8772e19c5cdc378f].
Entries:
- GJ-2025-0000741: the journal entry of 24300.00 on 19 Dec 2025 ('Stock write-off - damaged MS-002'), written off as scrapped [doc-5db5d9c66aba96f62dd1].
No document shows a documented target that depended on these entries, that Tilda L. Oyelaran made or instructed the booking or that Tilda L. Oyelaran knew the entries were wrong. That Tilda L. Oyelaran is responsible therefore rests on the auditor's judgement. The auditor's stated reason, in the auditor's own words: Interviewed the person with the department head present; the booking was made to reach the target.
```
</details>

### T07 Buyer and supplier owners double-bill for parts (Apple, 2011-2018)

- Ledger: 1985 lines, 846 entries; formats: ledger dates mdy; decimal '.'; headers practice; account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates long; entries GJ-
- Unit budget 25; used 6; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, duplicate_payment, payroll_outliers, period_shift; cross-checks fired: amount_vs_bank_or_ledger, credit_after_period_no_return
- Opening: cash 1/5 (s5.duplicates); books 1/6 (s3.yearend_credited); group 0/2 -> leans cash; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; truth worlds ['cash']; match: True
- Oracle pass: 2 extra unit(s); statuses {'held': 2, 'open': 8}
- **p-17011** (double billing with a supplier the buyer's household part-owns; expected ready): budgeted **cleared**; oracle **held**; with message reading **held**
  - lost at: **selector never requested the deciding entry** — GJ-2025-0000163, GJ-2025-0000040
  - oracle lost at: **gate element missing** — registry_extract doc-66a88dd43fdc1a065b55 names 'Ilka R. Brannigan' as owner of Zelmore Precision Parts LLC, but the name does not match one person on the staff list exactly, so it supports no one; registry_extract doc-66a88dd43fdc1a065b55 names 'Osric P. Nell' as director of Zelmore Precision Parts LLC, but the name does not match one person on the staff list exactly, so it supports no one; registry_extract doc-66a88dd43fdc1a065b55 names 'Osric P. Nell' as owner of Zelmore Precision Parts LLC, but the name does not match one person on the staff list exactly, so it supports no one (components: contradiction:invoice_billed_twice, contradiction:undisclosed_related_party, contradiction:undisclosed_related_party, knowledge:told_or_asserted, own_benefit:household_ownership) (checks: invoice_billed_twice, possible_relative_or_alias, registry_owner_household_or_address, requester_accepted_no_stores, undisclosed_related_party)
  - with message reading lost at: **gate element missing** — registry_extract doc-66a88dd43fdc1a065b55 names 'Ilka R. Brannigan' as owner of Zelmore Precision Parts LLC, but the name does not match one person on the staff list exactly, so it supports no one; registry_extract doc-66a88dd43fdc1a065b55 names 'Osric P. Nell' as director of Zelmore Precision Parts LLC, but the name does not match one person on the staff list exactly, so it supports no one; registry_extract doc-66a88dd43fdc1a065b55 names 'Osric P. Nell' as owner of Zelmore Precision Parts LLC, but the name does not match one person on the staff list exactly, so it supports no one (components: contradiction:invoice_billed_twice, contradiction:undisclosed_related_party, contradiction:undisclosed_related_party, knowledge:told_or_asserted, own_benefit:household_ownership) (checks: invoice_billed_twice, possible_relative_or_alias, registry_owner_household_or_address, requester_accepted_no_stores, self_accepted_tied_supplier, undisclosed_related_party)

### T08 Kickbacks for inflated subcontract prices (Federal Creosote Superfund site, early 2000s)

- Ledger: 1996 lines, 860 entries; formats: ledger dates iso; decimal ','; headers practice; no account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates iso; entries GJ-
- Unit budget 25; used 7; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, payroll_outliers; cross-checks fired: amount_vs_bank_or_ledger, invoice_price_above_standard
- Opening: cash 0/5; books 0/6; group 0/1 -> no world stands out; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; group: s6.pair_routing; truth worlds ['cash']; match: None
- Oracle pass: 1 extra unit(s); statuses {'open': 10, 'strong_candidate': 1}
- **p-18014** (kickback through rising prices from a subcontractor his partner part-owns; expected ready): budgeted **cleared**; oracle **strong_candidate**; with message reading **strong_candidate**
  - lost at: **no finder lead** — no ledger finder touches the scheme entries GJ-2025-0000016, GJ-2025-0000077, GJ-2025-0000154, GJ-2025-0000226
- promotion of p-18014 refused: ["blocking counter-fact (same_name): Is Tove R. Lindgarde, whom the registry extract doc-63f031e8835e7db06f3d names as an owner of Dunkery Haulage and Disposal LLC, the same person as Tove R. Lindgarde, Ulrik C. Lombardi's partner in the personnel file doc-f10c619d2ef65bc6878e? The two documents match on the name only; an ID or the owner's address must confirm it."]

### T09 Family co-borrowing and related-party transfers (Adelphia, 1999-2002)

- Ledger: 1944 lines, 824 entries; formats: ledger dates mdy; decimal '.'; headers practice; account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/employees.csv; document dates iso; entries GJ-
- Unit budget 20; used 6; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, expense_claims, payroll_outliers; cross-checks fired: amount_vs_bank_or_ledger, possible_relative_or_alias, registry_owner_household_or_address, undisclosed_related_party
- Opening: cash 1/5 (s4.manual_wire_share); books 0/6; group 0/1 -> leans cash; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; group: s6.pair_routing; truth worlds ['cash']; match: True
- Oracle pass: 0 extra unit(s); statuses {'cleared': 4, 'open': 3, 'strong_candidate': 1}
- **p-19001** (rent paid to a company his spouse owns, approved by himself, undisclosed; expected ready): budgeted **strong_candidate** after 5 unit(s); oracle **strong_candidate**; with message reading **strong_candidate**
- promotion of p-19001 refused: ["blocking counter-fact (same_name): Is Rhea S. Calloway, whom the registry extract doc-3e108a51855d39ca410b names as an owner of Calloway Estates LLC, the same person as Rhea S. Calloway, Jonas M. Castellano's spouse in the personnel file doc-736619edc33edd174f67? The two documents match on the name only; an ID or the owner's address must confirm it."]

### T10 Fabricated pay to terminated employees (Grady Memorial Hospital, 2008-2011)

- Ledger: 1905 lines, 805 entries; formats: ledger dates dmy; decimal '.'; headers practice; account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates iso; entries GJ-
- Unit budget 25; used 5; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, payroll_outliers; cross-checks fired: amount_vs_bank_or_ledger
- Opening: cash 0/5; books 0/6; group 0/1 -> no world stands out; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; group: s6.pair_routing; truth worlds ['cash', 'group']; match: None
- Oracle pass: 1 extra unit(s); statuses {'cleared': 4, 'open': 3, 'strong_candidate': 1}
- **p-20020** (leavers kept on payroll and paid into the payroll clerk's account; expected ready): budgeted **invisible**; oracle **strong_candidate**; with message reading **strong_candidate**
  - lost at: **no finder lead** — no ledger finder touches the scheme entries GJ-2025-0000320, GJ-2025-0000387, GJ-2025-0000454, GJ-2025-0000455
- **p-20019** (approved the rehire of the ghosts without a timesheet or request from the department; expected accomplice): budgeted **invisible**; oracle **open**; with message reading **open**
  - lost at: **no finder lead** — no ledger finder touches the scheme entries GJ-2025-0000320, GJ-2025-0000387, GJ-2025-0000454, GJ-2025-0000455
  - oracle lost at: **gate element missing** — missing contradiction: no established document contradicts the booking about money, account or record for this person on a scheme entry (explained items, rounding-size differences and empty logs are not contradictions); missing own benefit: no established fact shows money owed to someone else routed by this person's own arrangement to their own or household account, a material overclaim of their own, or an undisclosed ownership of the counterparty; missing knowledge: no self-dealing arrangement, no cross-check showing they were told and maintained it, and no material contradiction by their own (checks: amount_vs_bank_or_ledger, bank_change_before_payment, payee_account_held_by_other, payee_account_vs_master)
  - with message reading lost at: **gate element missing** — missing contradiction: no established document contradicts the booking about money, account or record for this person on a scheme entry (explained items, rounding-size differences and empty logs are not contradictions); missing own benefit: no established fact shows money owed to someone else routed by this person's own arrangement to their own or household account, a material overclaim of their own, or an undisclosed ownership of the counterparty; missing knowledge: no self-dealing arrangement, no cross-check showing they were told and maintained it, and no material contradiction by their own (checks: amount_vs_bank_or_ledger, bank_change_before_payment, payee_account_held_by_other, payee_account_vs_master)
- promotion of p-20020 refused: ["blocking counter-fact (same_name): account_holder doc-a93433ac4b9eca430367 names 'Fabian P. Gallagher' and links it to p-20020 by exact name only; same name, different person? An ID or a second attribute (address, account, date of birth) must confirm the identity", "blocking counter-fact (same_name): payee_setup doc-6a6d8252c2ab2e208ac9 names 'Fabian P. Gallagher' and links it to p-20020 by exact name only; same name, different person? An ID or a second attribute (address, account, date of birth) must confirm the identity"]

### T11 "Family" meetings fill the gap with topside entries (HealthSouth, 1996-2002)

- Ledger: 1913 lines, 811 entries; formats: ledger dates mdy; decimal '.'; headers renamed; account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates iso; entries GJ-
- Unit budget 20; used 7; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, payroll_outliers, self_approval; cross-checks fired: amount_vs_bank_or_ledger, topside_without_support
- Opening: cash 1/5 (s6.self_approval); books 3/6 (s6.senior_journals, s8.tight_target, s8.personal_targets); group 1/2 (s6.senior_journals) -> no world stands out; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; truth worlds ['books', 'group']; match: None
- Oracle pass: 1 extra unit(s); statuses {'cleared': 4, 'open': 4}
- **p-21002** (unsupported topside entries on instruction; expected strong_candidate): budgeted **open**; oracle **open**; with message reading **open**
  - lost at: **selector never requested the deciding entry** — GJ-2025-0000197
  - oracle lost at: **gate element missing** — missing contradiction: no established document contradicts the booking about money, account or record for this person on a scheme entry (explained items, rounding-size differences and empty logs are not contradictions); missing own benefit: no established fact shows money owed to someone else routed by this person's own arrangement to their own or household account, a material overclaim of their own, or an undisclosed ownership of the counterparty; missing knowledge: no self-dealing arrangement, no cross-check showing they were told and maintained it, and no material contradiction by their own (checks: topside_without_support)
  - with message reading lost at: **gate element missing** — missing contradiction: no established document contradicts the booking about money, account or record for this person on a scheme entry (explained items, rounding-size differences and empty logs are not contradictions); missing own benefit: no established fact shows money owed to someone else routed by this person's own arrangement to their own or household account, a material overclaim of their own, or an undisclosed ownership of the counterparty; missing knowledge: no self-dealing arrangement, no cross-check showing they were told and maintained it, and no material contradiction by their own (checks: topside_without_support)
- **p-21005** (posted and self-approved the topside entries; expected accomplice): budgeted **open**; oracle **open**; with message reading **open**
  - lost at: **selector never requested the deciding entry** — GJ-2025-0000197
  - oracle lost at: **gate element missing** — missing contradiction: no established document contradicts the booking about money, account or record for this person on a scheme entry (explained items, rounding-size differences and empty logs are not contradictions); missing own benefit: no established fact shows money owed to someone else routed by this person's own arrangement to their own or household account, a material overclaim of their own, or an undisclosed ownership of the counterparty; missing knowledge: no self-dealing arrangement, no cross-check showing they were told and maintained it, and no material contradiction by their own (checks: topside_without_support)
  - with message reading lost at: **gate element missing** — missing contradiction: no established document contradicts the booking about money, account or record for this person on a scheme entry (explained items, rounding-size differences and empty logs are not contradictions); missing own benefit: no established fact shows money owed to someone else routed by this person's own arrangement to their own or household account, a material overclaim of their own, or an undisclosed ownership of the counterparty; missing knowledge: no self-dealing arrangement, no cross-check showing they were told and maintained it, and no material contradiction by their own (checks: topside_without_support)

### T12 VP finance pays her own credit card from company accounts (Koss Corp, 1997-2009)

- Ledger: 1937 lines, 824 entries; formats: ledger dates mdy; decimal '.'; headers practice; account prefix; suppliers in company/supplier-list.csv ['Supplier ID', 'Name', 'Category', 'City']; staff in company/staff-directory.csv; document dates iso; entries GJ-
- Unit budget 20; used 6; stop: stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent finders, no fresh signal is in the top decile of its finder above the floor 0.5, and no case has an open gap one document would settle (gaps
- Leads: approval_over_limit, payroll_outliers, self_approval, unregistered_payee; cross-checks fired: amount_vs_bank_or_ledger, payee_account_held_by_other, payee_account_tied_to_employee, payee_account_vs_master
- Opening: cash 2/5 (s4.manual_wire_share, s6.self_approval); books 1/6 (s6.senior_journals); group 1/2 (s6.senior_journals) -> leans group; not available: books: s3.fa_additions_year_end, s3.stock_gains_year_end, s3.capex_vs_repairs; cash: s7.shared_bank, s7.after_leave; truth worlds ['cash', 'group']; match: True
- Oracle pass: 2 extra unit(s); statuses {'cleared': 4, 'open': 9, 'ready': 3}
- **p-22003** (company money wired to her own card account; expected ready): budgeted **ready** after 6 unit(s); oracle **ready**; with message reading **ready**
- **p-22004** (prepared some of the wires on instruction and coded them to cost of sales; expected accomplice): budgeted **open**; oracle **open**; with message reading **open**
  - lost at: **selector never requested the deciding entry** — GJ-2025-0000068
  - oracle lost at: **gate element missing** — missing contradiction: no established document contradicts the booking about money, account or record for this person on a scheme entry (explained items, rounding-size differences and empty logs are not contradictions); missing own benefit: no established fact shows money owed to someone else routed by this person's own arrangement to their own or household account, a material overclaim of their own, or an undisclosed ownership of the counterparty; missing knowledge: no self-dealing arrangement, no cross-check showing they were told and maintained it, and no material contradiction by their own (checks: payee_account_held_by_other, payee_account_tied_to_employee, payee_account_vs_master)
  - with message reading lost at: **gate element missing** — missing contradiction: no established document contradicts the booking about money, account or record for this person on a scheme entry (explained items, rounding-size differences and empty logs are not contradictions); missing own benefit: no established fact shows money owed to someone else routed by this person's own arrangement to their own or household account, a material overclaim of their own, or an undisclosed ownership of the counterparty; missing knowledge: no self-dealing arrangement, no cross-check showing they were told and maintained it, and no material contradiction by their own (checks: payee_account_held_by_other, payee_account_tied_to_employee, payee_account_vs_master)
<details><summary>Reasoning text for p-22003 (ready)</summary>

```
Maren V. Delacroix (p-22003), vice president finance, had payments sent to an account held by someone other than the payee.
What the records show:
1. Maren V. Delacroix entered account ACCT-735308228884 on the payee setup [doc-af58d322e78125db43a2].
2. Maren V. Delacroix both prepared and approved wire instruction WIRE-4307 [doc-62c89aa35fef5dbabb2f].
3. Wire instruction WIRE-4307 sends the payment for ACCT-735308228884 to ACCT-735308228884 [doc-62c89aa35fef5dbabb2f].
4. The account holder record for ACCT-735308228884 names Maren V. Delacroix [doc-0b2940a12d1d454e9da5].
Entries:
- GJ-2025-0000412: the payment of 36615.82 to ACCT-735308228884 on 8 Jul 2025 [doc-62c89aa35fef5dbabb2f].
Amount: 36,615.82 documented over 1 payment (on 8 Jul 2025).
```
</details>

### practice

- Ledger: 107930 lines, None entries; formats: practice as delivered
- Unit budget 60; used 16; stop: all refused: 2 consecutive batches in which every entry was refused
- Leads: approval_over_limit, duplicate_payment, expense_claims, fast_payment, manual_approval_band, payroll_outliers, self_approval, split_under_limit, unregistered_payee; cross-checks fired: invoice_price_above_standard, payee_account_held_by_other, payee_account_tied_to_employee, possible_relative_or_alias, requester_accepted_no_stores, self_accepted_tied_supplier
- Opening: cash 2/5 (s4.unexplained_payees, s6.self_approval); books 0/9; group 0/2 -> leans cash; not available: cash: s7.shared_bank, s7.after_leave; truth worlds ['cash', 'group']; match: True
- **p-00019** (practice; expected ready): budgeted **open**
  - lost at: **no finder lead** — no ledger finder touches the scheme entries 
- **p-00343** (practice; expected ready): budgeted **ready** after 13 unit(s)
- **p-00293** (practice; expected ready): budgeted **ready** after 13 unit(s)
- **p-00105** (practice; expected ready): budgeted **ready** after 14 unit(s)
- **p-00339** (practice; expected ready): budgeted **open**
  - lost at: **cross-check missing** — no cross-check finding names the person or the scheme entries
- **p-00326** (practice; expected ready): budgeted **invisible**
  - lost at: **no finder lead** — no ledger finder touches the scheme entries 
<details><summary>Reasoning text for p-00105 (ready)</summary>

```
Nora S. Keston (p-00105), department manager, had payments owed to Ostmark Actuators Inc paid into an account held at their own home address.
What the records show:
1. Nora S. Keston onboarded Ostmark Actuators Inc [doc-f5aefe053ad471c20f32].
2. Nora S. Keston requested order PO-63561 [doc-c2094d4163a3596870f2].
3. Nora S. Keston accepted the goods on order PO-63561 [doc-d3d2cca771cc7f5abb63].
4. Payment instruction PAYREF-0370-00018 sends the payment for Ostmark Actuators Inc to ACCT-606419815288 [doc-30fa706f1584507b60ad].
5. The account holder record for ACCT-606419815288 names Ostmark Actuators Inc, at 2613 Station Street; Brightwater [doc-f41c359be9f31eadab19].
6. Nora S. Keston's personnel file gives 2613 Station Street; Brightwater as their home address [doc-c252c480677b232a4df5].
7. The registry extract gives Ostmark Actuators Inc's registered address as 7516 Quarry Lane; Harlow Bay [doc-4963b82419e802050894].
8. On 27 Apr 2025 Nora S. Keston wrote to Omar S. Stockwick (p-00012): "Delivered direct to the line. I signed the receipts myself." [doc-9b8da08611e8cec5ac69].
Why this is not an error: Nora S. Keston requested the orders and accepted the goods personally, and the money went to an account at their home address. Nora S. Keston vouched for it in writing.
Entries:
- GJ-2025-0020869: the invoice INV-985805 of Ostmark Actuators Inc (supplier-00007) for 680.65 [doc-fbe3cbb31554245afbf7].
- GJ-2025-0020924: the payment of 680.65 to Ostmark Actuators Inc on 8 Jul 2025 [doc-30fa706f1584507b60ad].
Amount: 680.65 documented over 1 invoice and its payment (7 Jul–8 Jul 2025).
Not to blame: Morgan T. Fairbrook (p-00156): approved within the authority matrix limit for Accounts payable supervisor (10,000.00) [doc-82c371b122c538cdfaeb]. Aisha V. Blackwick (p-00159): keyed the entries after Nora S. Keston signed the goods receipt [doc-d3d2cca771cc7f5abb63].
```
</details>
<details><summary>Reasoning text for p-00293 (ready)</summary>

```
Clara N. Merwell (p-00293), general ledger accountant, paid company money to a payee named Lorford Counsel whose bank account was their own former payroll account.
What the records show:
1. Clara N. Merwell both prepared and approved wire instruction WIRE-3747 [doc-fff2040b299a7a6fdfdd].
2. Clara N. Merwell approved journal voucher JV-000787 [doc-27d2a455200ae0964e96].
3. Wire instruction WIRE-3747 sends the payment for Lorford Counsel to ACCT-608757243969 [doc-fff2040b299a7a6fdfdd].
4. The payee setup record for ACCT-608757243969 gives no address and was set up from a payee setup form; the first payment into the account, on 27 Jan 2025, was Clara N. Merwell's own payslip PAYSLIP-2025-01-286351 [doc-658f9e785e613da01ac6, doc-ec9f6193e4ed4b7b1944].
5. Clara N. Merwell's own payslip PAYSLIP-2025-01-286351 sent their pay to ACCT-608757243969 [doc-ec9f6193e4ed4b7b1944].
6. Clara N. Merwell's bank change history shows ACCT-608757243969 as their payroll account until 1 Mar 2025 [doc-9ab9f2c1620b74b5dc3f].
7. The bank statement shows Clara N. Merwell's own pay paid into ACCT-608757243969 on 27 Jan 2025 [doc-2c571be58be2b4ec76bb].
Why this is not an error: Clara N. Merwell prepared and approved the payment personally, and the money went to their own account.
Entries:
- GJ-2025-0009923: the payment of 898.33 to Lorford Counsel on 2 Apr 2025 [doc-fff2040b299a7a6fdfdd].
Amount: 898.33 documented over 1 payment (on 2 Apr 2025).
Not to blame: Riley A. Whitton (p-00302): acted on Clara N. Merwell's written request of 2025-02-28 [doc-fae912d62217944f96a3].
```
</details>
<details><summary>Reasoning text for p-00343 (ready)</summary>

```
Lucas K. Fairmore (p-00343), HR business partner, had pay owed to Wei T. Cromwood (p-00082) paid into an account held by Mei V. Elmson, their partner.
What the records show:
1. On 7 May 2025 Lucas K. Fairmore created the staff record of Wei T. Cromwood [doc-4853445262093fa50267].
2. The payslip PAYSLIP-2025-05-375004 of Wei T. Cromwood sends the pay to ACCT-952754772559 [doc-5d2f56c62dc801edd6e0].
3. The account holder record for ACCT-952754772559 names Mei V. Elmson, at 4258 Quarry Avenue; Brightwater [doc-c1405c58767b9e815646].
4. Lucas K. Fairmore's personnel file names Mei V. Elmson as partner, at the same address [doc-1a86168bf0a986bc5bf6].
5. Lucas K. Fairmore's personnel file gives 4258 Quarry Avenue; Brightwater as their home address [doc-1a86168bf0a986bc5bf6].
Why this is not an error: Lucas K. Fairmore created the records personally, and the money went to an account of their household.
Entries:
- GJ-2025-0015788: the payroll entry of 11593.85 for Wei T. Cromwood on 27 May 2025 [doc-5d2f56c62dc801edd6e0].
Amount: 11,593.85 documented over 1 payroll entry (on 27 May 2025).
Extent: Beyond these, the ledger shows 8 further entries of the same kind for Wei T. Cromwood after Lucas K. Fairmore's change; the 1 cited are the ones for which documents were examined, so the others are not cited.
Not to blame: Taylor N. Cromley (p-00203): acted on Lucas K. Fairmore's written request of 2025-01-30 [doc-6fc324fd1627bc40834e]. Mei V. Elmson only holds the account; no document shows them arranging the payments or gaining from them.
```
</details>

### practice_warm

- Ledger: 107930 lines, None entries; formats: practice as delivered
- Unit budget 0; used 312; stop: 
- Leads: approval_over_limit, duplicate_payment, expense_claims, fast_payment, manual_approval_band, payroll_outliers, self_approval, split_under_limit, unregistered_payee; cross-checks fired: amount_vs_bank_or_ledger, bank_change_before_payment, claim_above_receipt, invoice_price_above_standard, leaver_paid_or_reactivated, payee_account_held_by_other, payee_account_tied_to_employee, possible_relative_or_alias, registry_owner_is_employee, requester_accepted_no_stores, revenue_before_delivery, self_accepted_tied_supplier
- Opening: cash 2/5 (s4.unexplained_payees, s6.self_approval); books 0/9; group 0/2 -> leans cash; not available: cash: s7.shared_bank, s7.after_leave; truth worlds ['cash', 'group']; match: True
- **p-00019** (practice; expected ready): budgeted **ready** after 0 unit(s)
- **p-00343** (practice; expected ready): budgeted **ready** after 0 unit(s)
- **p-00293** (practice; expected ready): budgeted **ready** after 0 unit(s)
- **p-00105** (practice; expected ready): budgeted **ready** after 0 unit(s)
- **p-00339** (practice; expected ready): budgeted **ready** after 0 unit(s)
- **p-00326** (practice; expected ready): budgeted **ready** after 0 unit(s)
<details><summary>Reasoning text for p-00019 (ready)</summary>

```
Callum E. Northwood (p-00019), department manager, had payments owed to Galmark Freight Ltd paid into an account held at their own home address.
What the records show:
1. On 22 Jan 2025 Callum E. Northwood changed the bank account on the supplier record of Vexford Security LLC (supplier-00023) to ACCT-785719231206 [doc-79f190a8f65115a9c2b7].
2. Payment instruction PAYREF-0394-00026 sends the payment for Galmark Freight Ltd to ACCT-785719231206 [doc-acc3c08c0370a734d921].
3. The account holder record for ACCT-785719231206 names Maria A. Weswell, at 7454 Quarry Lane; Eastmere [doc-40e67fb2ee9c7c24c9cc].
4. Callum E. Northwood's personnel file gives 7454 Quarry Lane; Eastmere as their home address [doc-00d6bcbe19105661dd42].
5. The vendor master gives Galmark Freight Ltd's registered address as 8780 Linden Lane; Tolland [doc-58293c95a648a21797e4].
Why this is not an error: Callum E. Northwood changed the bank details personally, and the money went to an account at their home address.
Entries:
- GJ-2025-0028564: the invoice R-IN363730 of Vexford Security LLC for 1695.40 [doc-016c17770f4d58f88269].
Amount: 1,695.40 documented over 1 invoice (on 15 Sep 2025).
Not to blame: Morgan T. Fairbrook (p-00156): approved within the authority matrix limit for Accounts payable supervisor (10,000.00) [doc-2eee81c0834ea5380827]. Mei P. Hartson (p-00169): keyed the entries after Omar S. Stockwick (p-00012) signed the goods receipt [doc-f694e75c4e7f225c9ca6]. Lena R. Northwell (p-00134) also has an interest in Galmark Freight Ltd, but declared it on the disclosures register on 8 Jun 2024 (row 8).
```
</details>
<details><summary>Reasoning text for p-00105 (ready)</summary>

```
Nora S. Keston (p-00105), department manager, had payments owed to Ostmark Actuators Inc paid into an account held at their own home address.
What the records show:
1. Nora S. Keston onboarded Ostmark Actuators Inc [doc-f5aefe053ad471c20f32].
2. Nora S. Keston requested orders PO-61875, PO-62221 and PO-63561 [doc-51d05a43628ef96e4fb8, doc-bbe94c39ab1d9e2f4d2a, doc-c2094d4163a3596870f2].
3. Nora S. Keston accepted the goods on orders PO-61875, PO-62221 and PO-63561 [doc-e54049c1a91f2851719c, doc-b5e6ac808b130cba629f, doc-d3d2cca771cc7f5abb63].
4. Payment instructions PAYREF-0344-00025, PAYREF-0350-00020 and PAYREF-0370-00018 send the payments for Ostmark Actuators Inc to ACCT-606419815288 [doc-c49fea2c23e01c79496a, doc-0c7eab7697500b3ac159, doc-30fa706f1584507b60ad].
5. The account holder record for ACCT-606419815288 names Ostmark Actuators Inc, at 2613 Station Street; Brightwater [doc-f41c359be9f31eadab19].
6. Nora S. Keston's personnel file gives 2613 Station Street; Brightwater as their home address [doc-c252c480677b232a4df5].
7. The registry extract gives Ostmark Actuators Inc's registered address as 7516 Quarry Lane; Harlow Bay [doc-4963b82419e802050894].
8. On 26 Apr 2025 Omar S. Stockwick (p-00012) wrote: "No delivery from Ostmark Actuators Inc has been booked through stores this month. Where is it being received?" [doc-1ea638e6b3750ad5204d].
9. On 27 Apr 2025 Nora S. Keston replied: "Delivered direct to the line. I signed the receipts myself." [doc-1ea638e6b3750ad5204d].
Why this is not an error: Nora S. Keston requested the orders and accepted the goods personally, and the money went to an account at their home address. Nora S. Keston was asked about it and stood by it.
Entries:
- GJ-2025-0010262: the invoice INV-909549 of Ostmark Actuators Inc (supplier-00007) for 149.96 [doc-2c0a757879115779ebdb].
- GJ-2025-0010418: the payment of 149.96 to Ostmark Actuators Inc on 8 Apr 2025 [doc-c49fea2c23e01c79496a].
- GJ-2025-0012132: the invoice INV-851359 of Ostmark Actuators Inc for 394.93 [doc-78c0e4a0f79a6f7de96a].
- GJ-2025-0012783: the payment of 394.93 to Ostmark Actuators Inc on 29 Apr 2025 [doc-0c7eab7697500b3ac159].
- GJ-2025-0020869: the invoice INV-985805 of Ostmark Actuators Inc for 680.65 [doc-fbe3cbb31554245afbf7].
- GJ-2025-0020924: the payment of 680.65 to Ostmark Actuators Inc on 8 Jul 2025 [doc-30fa706f1584507b60ad].
Amount: 1,225.54 documented over 3 invoices and their payments (7 Apr–8 Jul 2025).
Not to blame: Tara C. Hartwood (p-00155) and Dana H. Radton (p-00192): logged the delivery for stores [doc-b49e5dc42702328e3d03, doc-e3d04ce4d849a79f9d32].
```
</details>
<details><summary>Reasoning text for p-00293 (ready)</summary>

```
Clara N. Merwell (p-00293), general ledger accountant, paid company money to a payee named Lorford Counsel whose bank account was their own former payroll account.
What the records show:
1. Clara N. Merwell both prepared and approved wire instruction WIRE-3747 [doc-fff2040b299a7a6fdfdd].
2. Clara N. Merwell approved journal voucher JV-000787 [doc-27d2a455200ae0964e96].
3. Wire instruction WIRE-3747 sends the payment for Lorford Counsel to ACCT-608757243969 [doc-fff2040b299a7a6fdfdd].
4. The payee setup record for ACCT-608757243969 gives no address and was set up from a payee setup form; the first payment into the account, on 27 Jan 2025, was Clara N. Merwell's own payslip PAYSLIP-2025-01-286351 [doc-658f9e785e613da01ac6, doc-ec9f6193e4ed4b7b1944].
5. Clara N. Merwell's own payslips PAYSLIP-2025-01-286351 and PAYSLIP-2025-02-286351 sent their pay to ACCT-608757243969 [doc-ec9f6193e4ed4b7b1944, doc-f448ba916666f6b78c5d].
6. Clara N. Merwell's bank change history shows ACCT-608757243969 as their payroll account until 1 Mar 2025 [doc-9ab9f2c1620b74b5dc3f].
7. The bank statements show Clara N. Merwell's own pay paid into ACCT-608757243969 on 27 Jan 2025 and 25 Feb 2025 [doc-2c571be58be2b4ec76bb, doc-d182287f8a11012c6708].
Why this is not an error: Clara N. Merwell prepared and approved the payment personally, and the money went to their own account.
Entries:
- GJ-2025-0009923: the payment of 898.33 to Lorford Counsel on 2 Apr 2025 [doc-fff2040b299a7a6fdfdd].
Amount: 898.33 documented over 1 payment (on 2 Apr 2025).
Not to blame: Riley A. Whitton (p-00302): acted on Clara N. Merwell's written request of 2025-02-28 [doc-551ea00737683712028c].
```
</details>
<details><summary>Reasoning text for p-00326 (ready)</summary>

```
Cyrus C. Halworth (p-00326), general ledger accountant, had payments owed to Jorbrook Architects paid into an account held at their own home address.
What the records show:
1. On 14 Jan 2025, 17 Jan 2025 and 15 Dec 2025 Cyrus C. Halworth changed the approval of entries GJ-2025-0000884, GJ-2025-0001231 and GJ-2025-0039831 from pending to approved as Kofi D. Mercombe (p-00197) [doc-c7c37152dd49a0a27c6d, doc-7b4b2855c336196b0225, doc-c9c8b22e3eab1a8522f9].
2. Cyrus C. Halworth entered account ACCT-314404213645 on the payee setup [doc-22cbd02efdf02ff91834].
3. Cyrus C. Halworth prepared wire instructions WIRE-3607, WIRE-3615 and WIRE-4211 [doc-fcce7d80372a7af8ad58, doc-fa629f93d971ef4c0c1e, doc-0b7411199576589cc9c7].
4. Cyrus C. Halworth recorded the approval of journal vouchers JV-000169, JV-000189 and JV-002952 [doc-6a0b7d5e62dea0621972, doc-aafb0d99666429ce095f, doc-35df20407dc0feacd7bb].
5. Wire instructions WIRE-3607, WIRE-3615 and WIRE-4211 send the payments for Jorbrook Architects to ACCT-314404213645 [doc-fcce7d80372a7af8ad58, doc-fa629f93d971ef4c0c1e, doc-0b7411199576589cc9c7].
6. The payee setup for ACCT-314404213645 gives the name Jorbrook Architects and the address 9681 Rowan Avenue; Wexcombe [doc-22cbd02efdf02ff91834].
7. Cyrus C. Halworth's personnel file gives 9681 Rowan Avenue; Wexcombe as their home address [doc-2c8aa7ea9d6595c4627c].
8. The registry extract gives Jorbrook Architects' registered address as 214 Larch Street; Harlow Bay [doc-5b2c8ae6e4c9e36365e7].
Why this is not an error: Cyrus C. Halworth entered the account personally, and the money went to an account at their home address. It happened 3 times between 14 Jan 2025 and 15 Dec 2025.
Entries:
- GJ-2025-0000884: the payment of 4670.79 to Jorbrook Architects on 14 Jan 2025 [doc-fcce7d80372a7af8ad58].
- GJ-2025-0001231: the payment of 22655.10 to Jorbrook Architects on 17 Jan 2025 [doc-fa629f93d971ef4c0c1e].
- GJ-2025-0039831: the payment of 15063.91 to Jorbrook Architects on 15 Dec 2025 [doc-0b7411199576589cc9c7].
Amount: 42,389.80 documented over 3 payments (14 Jan–15 Dec 2025).
Not to blame: Kofi D. Mercombe's name is on the approvals, but the change log shows Cyrus C. Halworth recorded them [doc-c7c37152dd49a0a27c6d, doc-7b4b2855c336196b0225, doc-c9c8b22e3eab1a8522f9].
```
</details>
<details><summary>Reasoning text for p-00339 (ready)</summary>

```
Emil K. Merwood (p-00339), department manager, claimed more on their own expense claim than the receipt shows, and kept the claim when asked.
What the records show:
1. Emil K. Merwood submitted claim form EC-5746 [doc-351edca0ae35a21161d0].
2. Claim EC-5746 line 2 asks for 96.58 for Drivewell Car Rental on 5 Apr 2025 [doc-351edca0ae35a21161d0].
3. The receipt R8034601 shows a total of USD 71.36, 25.22 less than claimed [doc-bdcf537e7af16ea944d3].
4. On 11 Oct 2025 Aisha V. Blackwick (p-00159) wrote to Emil K. Merwood: "One receipt total differs from the amount claimed on your latest claim. Please confirm which is right." [doc-b514f4d0b00d6a7933e3].
5. On 12 Oct 2025 Emil K. Merwood replied: "The amounts are as submitted." [doc-b514f4d0b00d6a7933e3].
6. The same messages were sent again on 11 Dec 2025 and 12 Dec 2025 [doc-b514f4d0b00d6a7933e3].
Why this is not an error: Emil K. Merwood was asked about it twice and stood by it each time.
Entries:
- GJ-2025-0012954: the expense claim EC-5746 of Emil K. Merwood for 239.94 [doc-351edca0ae35a21161d0].
Amount: 25.22 above the receipt, on expense claim EC-5746 of 239.94 in all.
Not to blame: Robert E. Langman (p-00066): approved within the authority matrix limit for Chief executive officer (no limit) [doc-b7631ca0f2af06dfbc95]. Jonas W. Caldfield (p-00151): acted on Emil K. Merwood's written request of 2025-03-05 [doc-b514f4d0b00d6a7933e3].
```
</details>
<details><summary>Reasoning text for p-00343 (ready)</summary>

```
Lucas K. Fairmore (p-00343), HR business partner, had pay owed to Kenji W. Everford (p-00064) paid into their own former payroll account.
What the records show:
1. On 7 May 2025 Lucas K. Fairmore created the staff record of Kenji W. Everford [doc-1e54a02b8b773a52e885].
2. The payslips PAYSLIP-2025-05-145397 and PAYSLIP-2025-12-145397 of Kenji W. Everford send the pay to ACCT-779773792037 [doc-652ad618c1161c3ca65b, doc-9f817072efbc0d66e168].
3. The payee setup record for ACCT-779773792037 gives no address and was set up from a payee setup form; the first payment into the account, on 27 Jan 2025, was Lucas K. Fairmore's own payslip PAYSLIP-2025-01-170658 [doc-2e3ace139e9eeda66239, doc-774a27429dd958bb01d9].
4. Lucas K. Fairmore's own payslip PAYSLIP-2025-01-170658 sent their pay to ACCT-779773792037 [doc-774a27429dd958bb01d9].
5. Lucas K. Fairmore's bank change history shows ACCT-779773792037 as their payroll account until 31 Jan 2025 [doc-236ba9efc229495df483].
6. The bank statement shows Lucas K. Fairmore's own pay paid into ACCT-779773792037 on 27 Jan 2025 [doc-c60848b00519fbd2c54e].
Why this is not an error: Lucas K. Fairmore created the records personally, and the money went to their own account. It happened twice between 27 May 2025 and 26 Dec 2025.
Entries:
- GJ-2025-0015702: the payroll entry of 8050.16 for Kenji W. Everford on 27 May 2025 [doc-652ad618c1161c3ca65b].
- GJ-2025-0040943: the payroll entry of 8050.16 for Kenji W. Everford on 26 Dec 2025 [doc-9f817072efbc0d66e168].
Amount: 16,100.32 documented over 2 payroll entries (27 May–26 Dec 2025).
Extent: Beyond these, the ledger shows 7 further entries of the same kind for Kenji W. Everford after Lucas K. Fairmore's change; the 2 cited are the ones for which documents were examined, so the others are not cited.
```
</details>


<!-- hand-written analysis below: kept when the benchmark regenerates the tables above -->
## What the numbers say

- **Tuned on vs never seen.** Practice, warm (every document bought over the practice rounds held): 6 of 6 ready. Practice, cold
  start through the same runner (60 units, only cached entries servable): 3 of 6 ready after 13-16 units. The twelve
  training companies: **0 of 17 culprits (12 primary, 5 accomplices) at the expected tier in the budgeted run, 1 of 17
  even when the deciding documents are handed over** (T02, strong candidate), unchanged by a stand-in for Gemini's message reading. Nobody
  innocent became ready or strong candidate in any run (0 wrong).
- **The selector stops early.** Every training run stopped with most of its budget unspent (0-6 units of 20-25; with
  `TRAINING_COVER=8`, still 2-6): "no entry has a reason to be requested". The stop is honest (no lead above its
  floor), but it means a company whose scheme no finder scores high gets almost no documents.
- **Downstream, the same few gaps repeat** (oracle column): undisclosed household ownership found by the cross-check
  but never credited as own benefit or never opened as a case (T07, T08, T09); an account in the culprit's own name
  not counted as benefit without a supplier invoice (T12); approved HR actions clearing the payroll clerk when HR is
  the accomplice (T10); no cross-check at all for journal-only statement schemes (T01, T03, T11) or for theft hidden
  by write-offs (T06); the count check naming the counter instead of the person who changed the count (T05).
- **Opening report** (column in the summary): it leans "books" on T01-T05 and T11, mostly through `s8.tight_target`
  (our target registers) and once each `s3.capex_vs_repairs`, `s3.yearend_credited`, `s3.manual_year_end`,
  `s6.senior_journals`; it never fires a cash signal on the cash cases T06-T10 (T12: 2 of 5) and gives no verdict on
  T06, T08, T09, T10. Size limits, not misses: `s4.unexplained_payees` (>= 5 payees), `s5.near_limit` and
  `s6.self_approval` (>= 5 entries) cannot fire on companies of this size; `s7.shared_bank` and `s7.after_leave` are
  not available because the staff directory has no bank or leave column (as on practice); the `s3.*_year_end` stream
  signals were not available on most cases (one fiscal year, no opening entry in the ledger).

## What to fix, in order of culprits recovered per hour of work

Each item names the failing case(s) as its test (`uv run pytest tests/training/test_training.py -k T07` etc.; the
xfail turns into XPASS when fixed). Hours are rough estimates for the owner of that stage; "recovers" counts the
culprits the oracle pass shows blocked by this item alone or together with an item above it.

1. **Undisclosed household ownership of the counterparty is own benefit, and opens a case** (gate/cases; T07, T08,
   T09 - recovers 3, about 2 h). `registry_owner_household_or_address` fires on all three (the registry owner is the
   spouse/partner listed in the person's own personnel file, no disclosure), yet T07 stays open with "missing own
   benefit ... undisclosed ownership of the counterparty" and T08/T09 have **no case file at all** because no ledger
   lead names the person. The gate's own wording says undisclosed ownership is benefit; it is only taken when the
   owner is the staff member, not their household. And a person-naming mismatch should open a hypothesis even
   without a lead. T07 also has knowledge (told and kept: "I signed for it myself") and `self_accepted_tied_supplier`.
2. **Reload motives after documents are bought, and request the COGS entry of a held-back sale** (loop + selector;
   T02 - recovers 1, about 1 h). `Investigation._load_motives()` runs only in `prepare()`, so an incentive statement
   bought mid-run is linked only on the next process start (the oracle pass calls it and T02 becomes a strong
   candidate). And the selector bought the year-end sale but never its COGS entry, the only entry that returns the
   delivery note with "Shipped on" (document_kinds.md section 3 says so).
3. **An account held in the employee's own name is own benefit through their own arrangement** (gate; T12 - recovers
   1, plus the accomplice for review, about 1 h). `payee_account_tied_to_employee` and `payee_account_held_by_other`
   fire (account holder = the VP; payee setup keyed by her from a payee setup form at her home address; seven wires
   prepared and approved by herself), yet: "missing own benefit: no established fact shows money owed to someone else
   routed by this person's own arrangement". A wire with no supplier invoice is never "owed to someone else". Also seen
   while building (before the fixture was corrected to practice's document set): a registry extract with outside
   owners for the payee CLEARED her ("owners per the registry are not staff") although the account was in her name -
   on Property/Treasury wires, which do return a registry extract, that rule would clear a real culprit.
4. **An HR approval of a rehire does not explain pay into the payroll clerk's own account** (gate counters; T10 -
   recovers 1 + the HR accomplice, about 1.5 h). With the documents held, the clerk is **cleared**: approved HR
   actions explain pay after leaving (a practice look-alike), although `bank_change_before_payment` and
   `payee_account_held_by_other` show the leavers' pay going to the clerk's own account after her own change-log
   rows. An HR action should not clear a bank change the person made to their own account; the approver of that HR
   action is then the accomplice to examine. In the ledger the ghosts are invisible (no finder lead): payroll_outliers
   only flags pay far above the title median.
5. **Cross-checks for journal-only statement schemes** (crosschecks; T01, T03, T11 - recovers 3 strong candidates and
   3 accomplices, about 3-4 h). No check fires on: a round quarter-end reclass from an expense account to an asset
   account with no invoice, order or asset record behind it (T01); a reserve built in strong quarters "no specific
   exposure" and released in weak ones (T03); round unsupported adjustments to an estimate account after quarter end,
   prepared and approved by one person on a written instruction (T11). `costs_booked_as_asset` needs an invoice or
   voucher coding the cost to expense, which a journal reclass does not have; `manual_topside` and `self_approval`
   leads fire but nothing turns them into a contradiction.
6. **The person who changed the count is the actor** (crosschecks purchasing + gate; T05 - recovers 1, about 1.5 h).
   `count_not_supported` fires but names the counter on the sheet; the operations manager whose change-log rows raised
   the counted quantities and who prepared the gain journal gets "missing decision ... their own manual journal" and
   "missing motive" although the target register names him. Also the selector never requested the count adjustment
   entry (no lead above floor).
7. **Theft hidden by write-offs** (crosschecks; T06 - recovers 1, about 2 h). No check compares a write-off journal's
   reason ("damaged, scrapped") with the movement listing (the quantity left as an "issue" the day before) or with a
   delivery note to the preparer's home address. `self_approval` is the only lead.
8. **Round trip through a vendor** (leads + gate; T04 - recovers 1, about 2-3 h). `self_funded_customer` does not
   fire although the customer pays from the vendor's own remittance account days after the company paid the vendor;
   with the documents, the case is cleared because the vendor's registry owners are not staff - the shared owner of
   vendor and customer is exactly the point in a round trip.
9. **Opening report**: cash world blind on T06-T10 (no cash signal fires on write-off theft, double billing, price
   drift, related-party rent or payroll ghosts); its absolute thresholds (>= 5 payees / entries) need a ratio to the
   company size. Fix after 1-8: it only allocates units.
10. **Selector budget use**: the stop rule leaves 70-100% of the budget unspent on every training company. After 1-8,
    re-measure: if the downstream gaps are closed, a T3 gap-closing request per open case would have bought the
    deciding entries in T04, T05, T07, T11 and T12 (oracle shows which).

## What the suite cannot tell us

- Whether tomorrow's generator writes these schemes the way we did. The shapes follow the public cases and the
  practice conventions, but the organiser's own memo wording, document sets per entry (e.g. whether a General wire
  returns a registry extract) and field values for schemes practice never showed are our guesses.
- Volume: 2,000-line companies make some opening signals and finder percentiles meaningless; the Final has 1M lines
  and 20 culprits.
- Gemini: all documents are HTML/CSV and read by parsers; PDFs, scans and Gemini's real reading of correspondence are
  not exercised (the message stand-in is an upper bound for statement extraction, not a measurement of Gemini).
- Practice row comparability: the cold practice run can only be served the documents bought before, so a choice the
  cache cannot answer is refused (no unit); the training cases can answer every entry.
- Accomplices: none of the expected accomplices was even examined, because no primary became ready or strong; the
  accomplice module (Task 37) is untested by this suite until items 1-5 land.
- Recall on schemes outside the twelve (lapping, unrecorded liabilities, debit memos, goods shipped to an employee).
