# Working with Gemini Neon (gemini-4-neon) on the noir skin and the trailer

Neon was the art director and script editor; the builder (Claude) decided what to apply. Every exchange went
through `trailer/neon.py` (google-genai, `api_version v1beta`, images as inline parts). Prompts are summarised; the
answers are summarised with their concrete asks; "applied / rejected" says what changed and why.

## Round 1 - UI (five 1280x720 screenshots of the noir board)

**Prompt:** the brief (dark desk around white paper exhibits, ink stamps, serif caps, typewriter mono, amber accent,
projector legibility, credible to audit partners, original, CSS only) and three asks: the 8 most valuable changes
ranked with exact CSS, anything toy-like or resembling an existing game/film, a legibility score per screenshot.

**Answer (summary):** (1) the AUTHORISED stamp covers the document ids and the first lines of the accusation; NOT TO
BLAME collides with the cited link; (2) the coral-red agent strip with the robot reads as a crash alert; (3) a hard
13 px floor, especially in document tables; (4) the document viewer's Close button clips; (5) the dark chrome is cold
blue-slate - make it warm charcoal; (6) tan folder rows and caution-yellow pills feel like a toy; (7) mixed heading
fonts, mono used for prose; (8) paper needs depth, highlights are too harsh. Toy/look-alike warnings: the segmented
units bar reads like a game meter; tan strips + uppercase mono labels + big double-bordered stamps on cream paper
recall a well-known border-inspection game. Legibility 3 / 3.5 / 3 / 2 / 2 (worst: document tables and the stamp
over the accusation text).

**Applied:** warm charcoal desk tokens (#141210 / #1b1815 / #24201b, lines #302a23 / #4a4035); the stopped-loop strip
as a dark strip with a red bar and red words (still red: it carries meaning); AUTHORISED smaller (2 rem) and moved to
the bottom margin of the dialog, off the text being authorised; NOT TO BLAME in darker green (#1b5434) with room
reserved under the cited link; folder rows as archival vellum (#eae2ce, 13.4:1); EX tabs as amber ink tags
(#f5e6c4/#6e4400) instead of caution yellow; softer highlighter (#f3dc98); solid units bar instead of segments;
flavour words ("Dispatch", "At large", "On your blotter", "The paper trail") set in italic serif instead of uppercase
mono, to move away from the look-alike; stronger paper shadow.
**Rejected:** renaming classes it invented (the board has no such classes; the skin hooks existing ones); IBM Plex
Mono (system fonts only); changing the document viewer header layout (no layout changes in a skin); hiding the
`backend http://127.0.0.1` strip (it is the real profile strip of the board, not ours to hide).

## Round 1 - script (lines.tsv + the six accusation texts)

**Prompt:** punch-up under constraints (same facts and beats, <= 290 words, deadpan, original lines only), three
alternatives for the four weakest lines, then a fact-check of every line against the accusation texts.

**Answer (summary):** a tightened script; alternatives for L05, L09, L11, L12; fact-check findings: L09 "He paid an
architects' firm" reverses what happened (payments owed to the firm went to an account at his address); L12 "every
sentence points to a document" overclaims (scale lines and some not-to-blame sentences carry no citation); L04 says
"one document" but the unit is a ledger entry; "keyed" is the text's word for the AP clerk, Halworth "recorded" the
approvals; "stationery" should be "paper and ink"; L13 "until I sign" misdescribes a tick box.

**Applied:** L04 "One entry, one written reason, one unit."; L08 "In paper and ink."; L09 "A payment owed to Jorbrook
Architects. The registry has the firm on Larch Street. His payee setup has it on Rowan Avenue."; L11 "Halworth
recorded those approvals"; L12 "My partner writes it up, with the documents cited."; L13 "Nothing leaves this desk
until I say so. On the final, not without a code from my phone." (six lines re-voiced).
**Rejected:** its L14 "Eight minutes, seventeen seconds" (the card already says it; the line is better short); its
L01 rewrite (ours is shorter on a title card); the gender note (the fictional names are the organiser's; the
narrator's "he" stays); "107,930" spoken in full (the header shows it; the voice rounds it).

## Desk

Task 69, one play-test of `/desk` ("Night shift at the expense desk") by gemini-4-neon: five 1280x720 screenshots
of the real practice run (start of shift, early stamp, an exhibit's document, the AUTHORISED stamp, the shift
report) and the rules. Asked: is the loop clear in 10 s, game vs form, what an audit partner would distrust, five
polish changes, resemblance to an existing game. Full answer: scratchpad/t69/neon.txt.

**What it said, in short.** The loop reads within seconds (stack, five sheets, lamps, stamp). Game: the blotter,
folders, lamps, stamps, the AUTHORISED slam, the house-rules card. Form: the document viewer's ids and pills, the
dense scale sentence, the inspection card repeating the tabs, an unstyled shift report. A partner would distrust a
"2 s" lamp sold as reading, a report that celebrates speed, the lack of a reject stamp, "practice" next to "every
stamp went through a code", and unexamined totals in the same sentence as the documented amount. Resemblance: the
genre is fine, but the **pink slip** was close to a well-known border-inspection game's citation slip.

**Applied:**
- The early-stamp slip is now an original **yellow REVIEW EXCEPTION** with a red rule ("Exception 01: you have not
  read EX-2 ... Nobody gets stamped on a hunch."), counted as "Review exceptions". This deviates from the brief's
  "pink PROTOCOL SLIP" on purpose: the originality rule wins.
- The lamp note says what a lamp is: "A lamp records that its sheet was open for at least 2 seconds. It does not
  prove the sheet was read: that is on you."
- Shift report as tiles, labelled "this shift", "Average review time" instead of "Time per file", and the footer
  says the practice code is offline and not a second factor; "Wrongful stamps: unknown until the organiser
  reports" stays.
- A lamp chip over the open document ("EX-1 Contradiction · inspecting... / inspected · Esc to put it down").
- "Hold for the board" now says "reject · withdraw · promote", and NOT YET's tooltip says nothing changes on the
  server; header reads "UNITS SPENT".
- The viewer's title row no longer pushes Close off screen at 1280 px.

**Not applied:** a reject stamp on the desk (reject, withdraw and promotion stay on the board by design; the desk
links there); restructuring the scale sentence into three cells (it is the documented sentence; re-cutting it would
re-word case facts); restyling the shared document viewer (shared with the board; Task 66 owns its look); removing
the inspection card (it is the empty-desk state and the trailer's "five sheets" beat).

## Round 2 - UI (five new 1280x720 screenshots, after round 1)

**Answer (summary):** "no longer resembles an existing game; reads as an original, editorial forensic-audit board".
Remaining: the AUTHORISED stamp still crosses the reasoning text; the document viewer's Close clips at 1280 px; the
stopped-loop strip's salmon text and the dim desk metadata wash out on a projector; bold mono prose in the document
viewer is slow to read; canary-yellow Ready pills look like generic SaaS alerts. Legibility 4 / 4 / 4 / 3 / 3.
**Applied:** the stamp moved into the dialog's title row (between the title and Close), 1.45 rem; the strip's text in
paper white with the red bar kept (13.5:1); desk ink3 raised to #b8ae9f (8.0:1); mono only bold for short ids and
amounts; Ready chips as amber ink tags (#f6e4bc / #5a3706, 8.4:1).
**Rejected:** header and document-viewer layout changes (not a skin's job); hiding the emoji (they are the board's own
markup).

## Trailer round 1 (contact sheet one frame per 5 s + the .srt)

**Answer (summary):** conditional go from a judge, product go / cut no-go from an audit partner. Fixes: the static
$103.57 card drags (10 s); Halworth's proof is a wall of small text; subtitle cues overlapped by 0.25 s and one pair
stacked into mid-screen over evidence; zoom into the desk's lamps and the review exception; close the 9.5 s without a
voice after the stamp, and the shift report's "1 file closed / 0 units" contradicted the end line "Six files.
Eighty-four units."
**Applied:** cues now break at sentence ends and never overlap; the $103.57 line cut to "$103.57. I've seen men ruined
for less. Not many." and every card has a slow push-in; Halworth zoomed to steps 1-2 only; the desk's D2/D3 cropped
1.48x onto the sheet, the review exception and the lamps; the closing line moved onto the shift report and rewritten to
match it: "One file closed. Five to go. Coffee's still warm."; the end card is silent.
**Rejected:** a letterbox for subtitles (it would shrink the evidence further); stamping Halworth instead of Merwood
(the desk take is Merwood's file, and the story is "small fry at the desk, the bigger one on the board").

## Trailer round 2 - final go / no-go

**Answer (summary):** GO as a hackathon judge ("real UI throughout ... the product's core idea unmistakable in under
two minutes") and GO as an audit partner ("controls look real, not theatrical"; have a one-line answer ready for the
shift report's per-shift unit counter). Weakest seconds: a flash of the next file (Northwood) between the stamp and
the shift report; Merwood's B-roll slightly ahead of the words at 0:44; the dense Halworth proof block.
**Applied:** the stamp beat now cuts from the AUTHORISED stamp straight to the shift report (no next-file flash).
**Rejected for this deadline:** re-ordering the Merwood clips and a tighter Halworth crop (both need re-recording or
lose half of each line of proof text); noted for the Final cut.
