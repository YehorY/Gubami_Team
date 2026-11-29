# Audit Clue: "Night shift at the expense desk" (noir trailer, practice case)

Full cut 1:55.8 (the end card runs from 1:48.8), 1920x1080. Narrator: a world-weary night-shift auditor; his partner is the agent. The middle is
the desk game (`/desk`): a file slides onto the desk, a too-early stamp earns a review exception, the exhibits are
inspected and their lamps light, a one-time code arrives on the phone and is typed, the AUTHORISED stamp lands, the
shift report closes the night. The phone code is staged (task 71, see below and BUILD.md); the end card says so.
Every figure, name and quote is on the screen at that moment and comes from the practice board built from a cold
start (84 units, run 8 min 17 s, task-58 report) of the organiser's fictional company Anron Manufacturing.
Spoken text and subtitles live in `lines.tsv` (the build reads them there); timings come from the measured lines.

`[FILL]` marks what changes for the Final cut (see BUILD.md, "Tomorrow").

| # | Time | Screen (R = real board, G = real desk game, C = title card) | Narration (subtitle) |
|---|---|---|---|
| B01 | 0:00.0 | C: rain on the window, the desk under the lamp: "A TRAILER · PRACTICE DATASET / ANRON MANUFACTURING / Fiscal year 2025. The night shift at the expense desk." `[FILL]` | Night shift at the expense desk. The city sleeps. The receipts don't. |
| B02 | 0:06.3 | R: the board in the noir skin, zooming to the header "107,930 ledger lines" `[FILL]` | 108,000 ledger lines. Six people helping themselves. `[FILL]` |
| B04 | 0:12.0 | R: Run feed replay: a request step with its written reason, "1 unit charged" | He doesn't pull a file on a hunch. One entry, one written reason, one unit. Curiosity has a budget. |
| B05 | 0:20.1 | C: "COLD START · PRACTICE / 84 UNITS. ABOUT 8 MINUTES. / Six people on the blotter." `[FILL]` | Eighty-four units later, all six were on my blotter. `[FILL]` |
| D1 | 0:24.9 | G: the desk ("UNITS SPENT 84 / 90"); Emil K. Merwood's file slides into the stack and opens `[FILL]` | The partner brings the files. I get the lamp, the desk, and the stamp. |
| D2 | 0:31.1 | G: EX-1 opens on the cited place; ACCUSE pressed too early: REVIEW EXCEPTION "you have not read EX-2, EX-3, who is not to blame and the exact words" | I went for the stamp too early. The desk wrote me up. |
| D3 | 0:37.0 | G: EX-2 (the claim form), EX-3, Who is not to blame, The exact words; the five lamps light | Emil Merwood. Paper and ink: 499.20 claimed, 395.63 on the receipt. |
| B07 | 0:46.1 | R: Brief me on the board: EX-1/2/3, EX-3 "The amounts are as submitted." | Asked twice. Twice he wrote back: "The amounts are as submitted." |
| B08 | 0:51.2 | C: "EXPENSE CLAIM · PAPER AND INK / $103.57 / Claimed 499.20. The receipt says 395.63. Asked twice: 'The amounts are as submitted.'" | $103.57. I've seen men ruined for less. Not many. |
| B09 | 0:59.5 | R: Cyrus C. Halworth's case (Jorbrook Architects), What proves it, steps 1-3 (account in the firm's name at his home address 9681 Rowan Avenue; firm registered at 214 Larch Street) `[FILL]` | Cyrus Halworth. A payment owed to an architects' firm. The registry has the firm on Larch Street. His payee setup, on Rowan Avenue. |
| B10 | 1:12.1 | R: the cited ledger entry GJ-2025-0000884: preparer Cyrus C. Halworth, approver Kofi D. Mercombe, 4,670.79 | Rowan Avenue is where Halworth lives. And the approval carried another man's name. |
| B11 | 1:19.0 | R: "Not to blame · as the accusation says": Kofi D. Mercombe, "name is on the approvals, but the change log shows Cyrus C. Halworth recorded them", NOT TO BLAME stamp | The name was Kofi Mercombe's. A lazy desk stamps him too. This one reads the change log. Mercombe is not to blame. |
| D4 | 1:29.5 | G: ACCUSE: "Approve and authorise this accusation", "Code sent by SMS to +49 ••• •••• 90 · expires at … · 3 attempts"; a phone notification slides in at the lower right for 2.5 s ("Audit Clue · Verification code · 2 5 2 0 7 0 · expires in 5 minutes", staged, see below); the same six digits typed one by one; a held breath (about 3 s near-silence), Authorise: the AUTHORISED stamp lands on the exact words, thud | Nothing leaves this desk without a code. It comes to my phone. (the second sentence lands as the notification slides in) |
| D5 | 1:43.8 | G: the shift report, framed on its tiles: 1 file closed, 0:27 review time, 5 sheets inspected, 1 review exception | One file closed. Five to go. Coffee's still warm. |
| B15 | 1:48.8 | C: "AUDIT CLUE / THE AGENT DOES THE LEGWORK. / You hold the stamp." Footnote: Practice dataset (the organiser's fictional company) · cold start: 84 units, 8 min 17 s · real screens · phone code staged for the recording; the Final sends it by SMS (Vonage Verify) · narration: a voice designed with Gradium Voice Design | (silence; rain) |

The exact start times are printed by the build (`beats start at ...`) and listed in the report.

**60-second cut** (`build.sh --cut 60`): B01, B05, D1, D2, D3, B07, D4, D5, B15 (1:03.7 since the staged phone beat; trim D4 or a line if it must be 60 s).

Earlier versions (in `trailer/out/`, not committed): `...-caseview.mp4` (the same story on the case view only,
designed narrator) and `...-warren.mp4` (the Gradium catalogue voice "Warren", processed).

## Fact check (against the six accusation texts of the cold-start practice board and the screen)

- 107,930 ledger lines (header), spoken as "a hundred and eight thousand"; 6 to find; 84 of 90 units (board and desk);
  8 min 17 s wall clock is in the task-58 report, so it appears only as "about 8 minutes" and in the end-card footnote.
- A request costs one unit per ledger entry and carries a written selection reason (run feed: "1 unit charged").
- Merwood: EC-5633 line 1, Paper and Ink, 499.20 claimed, receipt 395.63, 103.57 more; asked on 11 Oct and
  11 Dec 2025, replied "The amounts are as submitted." both times. (96.58/71.36/25.22 belongs to the 327-unit
  board, not to this 84-unit board, so it is not used.)
- Halworth: payee setup gives Jorbrook Architects at 9681 Rowan Avenue = his home address (personnel file); the
  registry gives 214 Larch Street, Harlow Bay; approval recorded in Kofi D. Mercombe's name; 4,670.79 on 14 Jan 2025
  on this board (42,389.80 is the 327-unit board).
- Mercombe: "Kofi D. Mercombe's name is on the approvals, but the change log shows Cyrus C. Halworth recorded them."
- The desk's review exception, lamps, code dialog and shift report are the real page against the real API server.
  **Staged (task 71):** the server ran `--twofa offline` (no SMS was sent); the recording script rewrote the
  browser's API answers so the page shows the Final's Vonage mode (`sent_to` "+49 ••• •••• 90", bullets, nobody's
  number; no "offline" wording), and the phone notification is our own inset showing the offline code the server
  really issued. That code was typed and the server really checked it. The shift report's practice note on the code
  is outside D5's frame. The Final's real mode (`--twofa vonage`) sends the code by SMS through Vonage Verify; the
  end-card footnote says the phone code is staged.
- Open (task 71): the wide board shots at the start of B10 (1:12) and B11 (1:19), recorded before task 71, still
  show Halworth's chip "Authorized — waiting to send · 2FA bypassed: offline" in small type for about a second.
  Re-record B09-B11 with the same response rewrite (record.js has none yet) to remove it.
- The shift report counts this browser session's shift (1 file closed, 0 units bought from the desk); the end line
  says exactly that ("One file closed. Five to go."): six findings, one authorised in the take.
- Humour stays on Merwood's 103.57 and the narrator's own job; never on Mercombe or the other cleared people.
