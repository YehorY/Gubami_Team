# Audit Clue: "Night shift at the expense desk" (noir trailer, practice case)

Full cut about 2:09, 1920x1080. Narrator: a world-weary night-shift auditor; his partner is the agent. Every figure,
name and quote below is on the screen at that moment and comes from the practice board built from a cold start
(84 units, run 8 min 17 s, task-58 report) - the organiser's fictional company Anron Manufacturing. Spoken text and
subtitles live in `lines.tsv` (the build reads them from there); this file is the readable version.

`[FILL]` marks what changes for the Final cut (see BUILD.md, "Tomorrow").

| # | Time | Screen (R = real UI recording, C = title card) | Narration (subtitle) |
|---|---|---|---|
| B01 | 0:00-0:07 | C: rain on the window, the desk under the lamp. "A TRAILER · PRACTICE DATASET / ANRON MANUFACTURING / Fiscal year 2025. The night shift at the expense desk." `[FILL company]` | Night shift at the expense desk. The city sleeps. The receipts don't. |
| B02 | 0:07-0:13 | R: the board in the noir skin, zooming to the header "107,930 ledger lines" `[FILL]` | A hundred and eight thousand ledger lines. Somewhere in there, six people helping themselves. `[FILL count]` |
| B03 | 0:13-0:20 | R: the dispatch strip: units 84 of 90, "AT LARGE · 6 to find ... 6 ready for you" `[FILL]` | I used to dig them out myself. Now I've got a partner who doesn't sleep, and doesn't bill overtime. |
| B04 | 0:20-0:29 | R: Run feed replay: a request step with its written reason, "1 unit charged" | He doesn't pull a file on a hunch. One entry, one written reason, one unit. Around here, curiosity has a budget. |
| B05 | 0:29-0:34 | C: "COLD START · PRACTICE / 84 UNITS. ABOUT 8 MINUTES. / Six people on the blotter." `[FILL]` | Eighty-four units later, all six were on my blotter. `[FILL]` |
| B06 | 0:34-0:48 | R: click the expense case (Emil K. Merwood); zoom on its card: "Claim EC-5633 line 1 (Paper and Ink) claims 499.20, but this receipt shows a total of 395.63" `[FILL case]` | Emil Merwood. Department manager. Paper and ink: 499.20 claimed, 395.63 on the receipt. |
| B07 | 0:48-0:56 | R: Brief me; the three elements as EX-1/2/3, EX-3 "The amounts are as submitted." | Asked twice. Twice he wrote back: "The amounts are as submitted." |
| B08 | 0:56-1:10 | C: "EXPENSE CLAIM · PAPER AND INK / $103.57 / Claimed 499.20. The receipt says 395.63. Asked twice: 'The amounts are as submitted.'" | $103.57. In paper and ink. I've seen men ruined for less. Not many. |
| B09 | 1:10-1:22 | R: Cyrus C. Halworth's case (Jorbrook Architects), What proves it, steps 1-3: contradiction (account held in the firm's name at his home address, 9681 Rowan Avenue, while the firm is registered at 214 Larch Street), own benefit, knowledge `[FILL case]` | Cyrus Halworth, general ledger accountant. A payment owed to Jorbrook Architects. The registry has the firm on Larch Street. His payee setup has it on Rowan Avenue. |
| B10 | 1:22-1:28 | R: the cited ledger entry GJ-2025-0000884: preparer Cyrus C. Halworth, approver Kofi D. Mercombe, 4,670.79 | Rowan Avenue is where Halworth lives. And the approval carried another man's name. |
| B11 | 1:28-1:41 | R: "Not to blame · as the accusation says": Kofi D. Mercombe, "name is on the approvals, but the change log shows Cyrus C. Halworth recorded them", with the NOT TO BLAME stamp | That name was Kofi Mercombe's. A lazy desk stamps him too. This one reads the change log: Halworth recorded those approvals. Mercombe is not to blame. |
| B12 | 1:41-1:50 | R: the finding's exact text (Reasoning), scrolling | My partner writes it up, with the documents cited. I read every word. That part is still my job. |
| B13 | 1:50-1:57 | R: Approve -> Confirm approve -> the tray -> "I have read the accusation text above" -> cursor on "Authorize (practice, no code)" | Nothing leaves this desk until I say so. On the final, not without a code from my phone. |
| B14 | 1:57-2:02 | R: 2.5 s of silence; click; the red AUTHORISED stamp drops on the authorised accusation; thud | (silence) |
| B15 | 2:02-2:09 | C: "AUDIT CLUE / THE AGENT DOES THE LEGWORK. / You hold the stamp." Footnote: practice dataset (the organiser's fictional company) · cold start: 84 units, 8 min 17 s · real screens · narration: Gradium | Six files. Eighty-four units. And the coffee's still warm. |

**60-second cut** (`build.sh --cut 60`): B01, B05, B07, B10, B11, B13, B14, B15 (about 58 s).

## Fact check (against the six accusation texts of the cold-start practice board and the screen)

- 107,930 ledger lines (header), spoken as "a hundred and eight thousand" (rounded); 6 to find; 84 of 90 units;
  8 min 17 s wall clock is in the task-58 report, so it appears only as "about 8 minutes" and in the end-card footnote.
- A request costs one unit per ledger entry and carries a written selection reason (run feed: "1 unit charged").
- Merwood: EC-5633 line 1, Paper and Ink, 499.20 claimed, receipt 395.63, 103.57 more; Aisha V. Blackwick asked on
  11 Oct and 11 Dec 2025; he replied "The amounts are as submitted." both times. (The 96.58/71.36/25.22 claim is in
  the 327-unit board, not in the 84-unit cold-start board shown here, so it is not used.)
- Halworth: payee setup gives Jorbrook Architects at 9681 Rowan Avenue = his home address (personnel file); the
  registry gives 214 Larch Street, Harlow Bay; approvals recorded in Kofi D. Mercombe's name; 4,670.79 on 14 Jan 2025
  on this board (42,389.80 over three payments is the 327-unit board, not used).
- Mercombe: "Kofi D. Mercombe's name is on the approvals, but the change log shows Cyrus C. Halworth recorded them."
- Authorisation on practice is a tick box ("Authorize (practice, no code)"); the final dataset needs the SMS code,
  which the narration says and the screen does not claim.
- Humour stays on Merwood's 103.57 and the narrator's own job; never on Mercombe or the other cleared people.
