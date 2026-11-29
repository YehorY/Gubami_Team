# Pitch and demo: Audit Clue (Cortea track)

For the speaker and the driver. Numbers come from the repo's reports. `[FILL: …]` means fill it in on Sunday.
"if fixed" means the step depends on Task 40 (fixes B1 and S1–S9 from `task-35-report.md`). Check each one at 13:00
and use the fallback if it is not fixed.

## 0. What changed in the night to Sunday (read this first)

The sections below were written on Saturday evening. Where they differ from this section, this section is right.

- **An agent operates the run; humans decide.** Claude drives the tool through an MCP server with 30 tools
  (`auditclue/mcp_server.py`, `.mcp.json`). None of them can approve, enter the code, authorise or promote. On the
  Final the agent cannot start buying without the human's words in the form "cap N, sweep M". Say it as: "The agent
  operates, the human stamps."
- **Two ways to watch and decide in the browser.** The board (`/`) and the desk (`/desk`, "Night shift at the expense
  desk"): lamps for the case's open points, a yellow REVIEW EXCEPTION slip, a requisition slip that asks the agent
  for one more document, and ACCUSE, which runs the real approve, SMS code and authorise steps and ends in the
  AUTHORISED stamp. Add `?theme=noir` for the dark skin; the default skin is unchanged.
- **"Brief me".** Each case has a briefing: a fixed part from the case data and a Gemini part in which every
  sentence must cite a case document (`GET /cases/{id}/briefing`). Gradium reads it aloud and transcribes a spoken
  question (`docs/VOICE.md`). The briefing never changes a case and is never sent.
- **Cold start on practice, measured.** From nothing: six of six culprits ready after 84 units in 8 min 17 s, no
  innocent person raised (run of 29 Nov on tag `final-freeze-1`). This replaces "a cold start is unknown" in
  question 8 and in section 7. Still say the rest: practice gave instant answers on Saturday, 7 early accusations
  were wrong, and the rules were shaped on this one company.
- **Tested beyond practice.** Twelve synthetic companies built from public fraud cases, 17 culprits: 8 of 17 reach
  the expected level (ready 1 of 5, strong candidate 5 of 7, accomplice 2 of 5), and no innocent person is raised
  (`docs/TRAINING_RESULTS.md`). Say both halves.
- **Collusion (question 5).** The accomplice rule now has that test: 2 of 5 accomplices found as candidates in the
  training companies; never automatic.
- **Sending.** The running loop sends an authorised finding itself (`--serve --send-approved`); the demo copy on
  port 8001 still never sends.
- **Security proof.** Local scanners on the frozen state: semgrep 0 findings, dependency audits 0, bandit 0 high;
  one critical SQL injection through a ledger header was found by review and closed. An Aikido dashboard result
  exists only if someone on the team opens app.aikido.dev and takes the screenshot; do not claim it otherwise.
- **Trailer.** `trailer/out/audit-clue-noir-practice.mp4` (practice data, about two minutes) and a 60-second cut;
  the phone code in it is staged and the end card says so. The Final re-cut is described in `trailer/BUILD.md`.
- **Tools page.** One page per partner technology with a 15-second proof: `docs/TOOLS.md`.

## 1. The idea

**One sentence.** An investigation tool that buys a company document only when it can say why, names a person only
when documents prove it and a human signs it, and shows why the people around that person are not to blame.

**Three sentences.**
1. Every document request states its reason first: which open question it settles, for whom, and which free ledger
   signals point there (`auditclue/selector.py`).
2. A person is accused only when documents show three things: a contradiction with the booking, the person's own
   gain, and that they knew. A human approves it with an SMS code bound to the exact text (`auditclue/gate.py`,
   `auditclue/api.py`).
3. Keying an entry, approving it or holding the account that was paid is never enough on its own, and the
   accusation says who is not to blame and why.

## 2. Demo script (3 minutes)

**Setup, done by 13:45 (driver).** No `step` or `run` on stage (each batch is a full rebuild, minutes at 1M).
- The demo copy must be taken **before** its case was sent. A sent case answers `already_accused` and cannot be
  approved again. Take `cp -r out/final out/demo-1125` just before Wave 1 (11:25) and `out/demo-1240` before Wave 2.
  Use the copy where the chosen case is still unsent, then `rm -f out/demo-XXXX/approvals.jsonl`.
- Demo API (the UI token comes from `.env`): `uv run python -m auditclue.api --run-dir out/demo-XXXX --dataset final --twofa vonage --port 8001`.
  Approving there never sends: the sender (the running loop, or `accuse --send`) reads only `out/final/approvals.jsonl`.
- UI: the production build the operator already runs (`pnpm start -p 3000`, RUNBOOK section 4); do not rebuild
  `web/` while it serves. Open `http://localhost:3000/?api=http://127.0.0.1:8001` (the typed backend wins since
  Task 40 fixed B1), not 127.0.0.1 (CORS, N7). On this laptop pnpm is `~/.hermes/tools/pnpm-12.15.0-linux-x64/pnpm`.
- Printed reason for the live request, made at 12:30 after buying stopped: the running loop keeps the next batch
  with its reasons in `out/final/plan.txt` (Task 56; no rebuild): `cp out/final/plan.txt out/plan-1230.txt`. The live
  entry is pick 1 (an entry not yet bought).
- Terminal 2 already shows `less out/plan-1230.txt`, scrolled to pick 1. Terminal 3 has the live line typed and not
  yet run: **loop still running** `uv run python -m auditclue.run tell final request <ENTRY> --reason "<pick 1 reason>"`
  (the loop prints `# inbox 'request': bought ...` after reading and rebuilding: 28 s on the full practice state
  offline, minutes at 1M on Final); **loop stopped** (after 14:00) the `pbc` line below (1.2 s on
  practice offline, prints the document path). Never `pbc` while the loop runs: two gateways would write one log.
- Browser zoom at 90 % if the header clips (S8, "if fixed": then 100 %). Click the chosen case in the list. The
  default selection can be a "Ready" case with no decision box (S2).

| Time | Driver clicks | Speaker says (word for word) |
|---|---|---|
| 0:00–0:15 | Board, strongest Final case open | "Twenty people falsified these books. Our tool names someone only when documents prove it. Then a human signs." |
| 0:15–0:30 | Point at the severity line and the units in the header | "This is [FILL: name, role]. [FILL: amount] over [FILL: n] entries. Severity [FILL: band], measured against this company's own scale." |
| 0:30–0:55 | Finding: "What the records show". Click step [FILL: n], the contradiction. The viewer opens with the line marked | "Three things must hold. First, a document contradicts the booking. [FILL: one plain line]. One click and you see the record itself." |
| 0:55–1:10 | Click step [FILL: n], the gain | "Second, the person's own gain. [FILL: e.g. the payee account is her former payroll account]. That line is what we quote." |
| 1:10–1:25 | Click step [FILL: n], the knowledge | "Third, that they knew. [FILL: one line]. If any of the three is missing, there is no accusation. A human gets the case." |
| 1:25–1:40 | "Not to blame" card (if fixed, S1). Otherwise scroll "Exactly what will be sent" to the "Not to blame:" paragraph | "[FILL: clerk name] keyed these entries. That is their job. No document shows they gained or knew, so we do not accuse them." |
| 1:40–1:50 | Approve… → Confirm approve → header "Authorize 1 approved…" → tick "I have read…" → "Send one-time code" | "I approve it. The approval is bound to a fingerprint of this exact text. A code is going to our phone now." |
| 1:50–2:00 | Terminal 2: pick 1 in the plan, with its `signal`, `expects` and `would settle` lines | "Before we buy a document, the tool writes down why. This entry would settle [FILL: element] for [FILL: case]." |
| 2:00–2:20 | Terminal 3: loop stopped: `uv run python -m auditclue.run pbc final <ENTRY> --unit-cap <SPENT+1> --allow-final` (1.2 s on practice offline); loop running: `uv run python -m auditclue.run tell final request <ENTRY> --reason "..."` (minutes at 1M: say the line, go on, come back) | "One live request, one metered unit. The cap allows exactly one. No reason, no request." *(while waiting)* "The answer is the company's paperwork, nothing more." |
| 2:20–2:25 | `xdg-open` the path that `pbc` printed (with `tell`: `ls -t data/final/documents \| head`) | "This document came back just now." |
| 2:25–2:45 | Back to the browser: type the 6-digit SMS code → Authorize | "Code from the SMS, checked by Vonage Verify. If one word changes after this, the sender refuses the accusation." |
| 2:45–3:00 | Header: culprits, units | "We sent [FILL: n] accusations for [FILL: units] units. Each one cites its records. Results come after the event. Thank you." |

**60-second cut.**

| Time | Driver | Speaker |
|---|---|---|
| 0:00–0:10 | Case open | "We name someone only when documents prove it, and a human signs." |
| 0:10–0:30 | Click the contradiction step, then the gain step | "A document contradicts the booking. The money went to the person. One click shows each record." |
| 0:30–0:40 | "Not to blame" paragraph | "The clerk who keyed it is not to blame: that is the job, and no document shows gain or knowledge." |
| 0:40–0:50 | Terminal 2, pick 1 | "Every request states its reason before we pay for it." |
| 0:50–1:00 | Header | "[FILL: n] accusations, [FILL: units] units. Each one is approved by SMS code." |

## 3. Fallbacks

- **No network.** Phone tethering first (RUNBOOK go/no-go 6). With no network at all, the board still works on
  localhost. Skip the live request and the SMS. Show pick 1 in `out/plan-1230.txt` and an earlier loop request in
  the run feed with its reason. Show the 13:00 screenshot of the SMS step. Say: "No network here. This is the
  screenshot of that step from 13:00."
- **SMS does not arrive.** After 30 s (the cooldown), click "Send one-time code" again. The code lives 300 s and
  allows 3 tries. If it still does not come, show the screenshot and say: "Vonage was tested live on Saturday. The
  code reached the phone and was accepted." Do not restart on stage in offline mode.
- **Gemini slow.** The live request does not use Gemini (`pbc` only downloads). In the research box Gemini only
  writes the summary, and the results show without it. Nothing on stage waits for Gemini.
- **UI does not load.** Terminal only. Change `XXXX` to your demo copy:

  ```bash
  python3 -c "import json; s=json.load(open('out/demo-XXXX/snapshot.json'))
  for f in s['findings']: a=f['accusation']; print(a['name'], a['transaction_ids'], a['document_ids'][:5])"
  python3 -c "import json; s=json.load(open('out/demo-XXXX/snapshot.json'))
  print([f['accusation']['reasoning'] for f in s['findings'] if f['accusation']['name']=='NAME'][0])"
  xdg-open data/final/documents/<DOC-ID>__*          # the cited record
  less out/plan-1230.txt                              # reason before a request
  uv run python -m auditclue.run pbc final <ENTRY> --unit-cap <SPENT+1> --allow-final
  ```
- **"Show me the risk of a wrong accusation."** Open a strong candidate or a held case in the list. Say: "This one
  lacks [FILL: missing element], so the tool will not accuse. A human can promote it only with a written reason,
  and only if two of us agree." The rules: `auditclue/gate.py`; the look-alikes: RUNBOOK section 5;
  withdraw: `accuse final --withdraw <ID> --allow-final --confirm`.

## 4. Side prizes: 15-second proofs

| Prize | Show on screen | Say | Where | How strong |
|---|---|---|---|---|
| Gemini | Open a scanned receipt or invoice: the badge "read by Gemini". Then `python3 -c "import json; d=json.load(open('data/final/state/facts/doc-<ID>.json')); print(d['filename'], d['llm_steps'])"` | "Gemini reads scans and PDFs. Two models must agree, every quote must be in the document, and Gemini never judges guilt." | `auditclue/reader_llm.py`, `gemini.py`, `reader.py`; `DocViewer.tsx` badge | Medium. Real core path (task 24: 13 scans, from 0 to 6–7 established facts each, about 9 s per image). The UI shows only "read by Gemini", not the agreement. By 13:00: pick one scanned document ID [FILL] and test the command. |
| ClickHouse | Header pill "Powered by ClickHouse: … ledger lines · N queries · s", then `uv run python -m auditclue.run clickhouse final` (only once the loop has stopped) | "The whole ledger sits in embedded ClickHouse. Every free finder is SQL, run before we spend one unit." | `auditclue/ingest.py`, `auditclue/leads/`, `docs/CLICKHOUSE.md`, `GET /engine` | Good. Measured at 1M synthetic lines: ingest 10.5 s, 166 finder queries 39.9 s inside ClickHouse. Final: [FILL: lines, queries, s]. The pill's time adds up over the whole run (N5): call it "total SQL time". Ask whether embedded chDB counts (RUNBOOK). |
| Vonage 2FA | The SMS step of the demo | "No accusation leaves without a Vonage Verify code. The code is bound to the SHA-256 of the exact payload." | `auditclue/api.py` `VonageProvider`; `accuse.py` refuses unverified approvals on final | Good. Tested live once on 28 Nov. The wrong-code path has not been tested live. |
| Tavily | Case panel, "What else could this be?": type [FILL: a staff surname] → red "blocked". Then type a generic line, e.g. "supplier bank details changed shortly before a large payment" → results | "Tavily gives background on schemes. A firewall refuses any query with a name, number or place from the case. Nothing leaks." | `Research.tsx`, `POST /research/lookup`, `auditclue/research.py` `check_query`; catalogue `research/SCHEMES.md` | Medium. Live in the UI (task 29: 3 live searches, 1 blocked). Needs `TAVILY_API_KEY` and the server started with `--dataset`. Research never changes a case. Limits: 20 live searches per run directory, one per 10 s. |
| Aikido | [FILL: Aikido dashboard screenshot] | "We scanned the repo and fixed what it found." Say this only if it is true. | `git log --grep "task 31"`: hash flags, CSP and sandboxed viewer, token per origin | **Thin. No Aikido scan has been run.** Only a local bandit run exists (`bandit_all.txt`, before the fixes). By 13:00: connect the GitHub repo at app.aikido.dev, scan, screenshot, fix or explain the criticals. Without that, show the design (bearer token, fingerprint-bound approvals, the `--allow-final --confirm` guards, the research firewall) and say no scanner result. |

## 5. Likely judge questions

1. **What can it not find?** Schemes where nobody takes money only become strong candidates for a human. A payee paid
   into an employee-linked account is found only if we bought its payee file.
2. **How do you avoid accusing the clerk?** Keying, approving or holding the paid account never counts on its own. The
   documents must show the person's own gain and that they knew, and the accusation says who is not to blame.
3. **Why trust the LLM reading?** Every fact needs a verbatim quote found in the document, and for a fact naming a
   person, the parser and Gemini (or two models, for scans) must agree. Gemini is forbidden to judge guilt; the
   gate is plain code.
4. **What did each unit buy?** Each loop request logs its tier, signals and the question it would settle
   (`steps.jsonl`, run feed). On the Final: [FILL: units] units for [FILL: n] accusations; the stage request was
   made by hand, so it has no logged selection reason.
5. **What happens with collusion?** The second person of a pair becomes a strong candidate ("acted with…"), never an
   automatic accusation (`auditclue/accomplices.py`). It was built on Saturday night and has not been tested on a
   real ring.
6. **How is seriousness judged?** A deterministic band on the company's own scale: the amount against the median
   entry of that source and against the person's approval limit, plus the documented gain. The thresholds are
   round decades, not calibrated, so a small claim can rank above a larger one.
7. **What if the evidence changes after approval?** The fingerprint changes and the sender skips the accusation. We
   can withdraw on the Final until 14:00.
8. **How many units did practice take?** 327 metered units over several rounds, with the organiser's instant answer
   after every accusation; 7 of those accusations were wrong and shaped the rules. A cold start is unknown; an
   offline replay made 4 of 6 ready within 83 units (the fourth at 70), but only on documents already cached.
9. **Why embedded ClickHouse, not a cloud?** The ledger and documents are the client's confidential data and should
   not leave the auditor's machine. chDB gives the engine with no server and no open port.
10. **Could someone send an accusation behind your back?** Only one laptop holds the organiser token, and sending
    needs a review, an SMS code and the matching fingerprint. The UI records decisions only; it never sends.

## 6. Checklist 13:00–14:00

The operator's run comes first (RUNBOOK: 13:15 submission, 13:45 hard stop). Demo prep never touches
`out/final` or `data/final/state`.

| Time | Task | Who |
|---|---|---|
| 13:00 | Check each "if fixed" item (B1, S1, S2, S8) on the demo copy and pick fallbacks | NAME: |
| 13:00 | Screenshots into `~/pitch-shots/`: `mkdir -p ~/pitch-shots && xfce4-screenshooter -f -s ~/pitch-shots/` (full screen; `-r` for a region). Take: board, the 3 steps with marked records, Not to blame, plan pick 1, SMS code dialog, "Authorized", ClickHouse pill, research blocked and passed, the Aikido dashboard | NAME: |
| 13:10 | Backup video, about 3 minutes (below); play it back once | NAME: |
| 13:15 | Submission form on another laptop. Fields: project name, one sentence (section 1), description (README "What it does"), repo `https://github.com/YehorY/Gubami_Team`, video link, team NAMEs, technologies, track Cortea, [FILL: other fields on the form] | NAME: |
| 13:15 | Side-challenge opt-ins, deadline 14:00: Gemini, ClickHouse, Vonage 2FA, Tavily, Aikido | NAME: |
| 13:30 | Fill every `[FILL]` here from the final export | NAME: |
| 13:45 | Demo API on 8001 and UI build running; phone charged, SMS sound on | NAME: driver |
| before any push | Public repo: scan for keys before every push; never commit `.env` | NAME: |

**Backup video** (ffmpeg is installed; obs, wf-recorder and gnome tools are not; the session is X11/XFCE at 1600x900):

```bash
mkdir -p ~/pitch && ffmpeg -video_size 1600x900 -framerate 25 -f x11grab -i :0.0 \
  -f pulse -i default -c:v libx264 -preset ultrafast -crf 23 -c:a aac ~/pitch/backup-demo.mp4
# stop with q in that terminal; without sound, drop "-f pulse -i default" and "-c:a aac"
# check the size first: xrandr | grep '\*'
```

## 7. What not to say

- Not "we found all 20" or any accuracy on the Final. Nobody knows until the results. Say "we sent N accusations".
- Not "6 of 6 on practice" without the rest: it took 327 units over several rounds, with instant oracle answers,
  7 wrong accusations along the way, and 3 of the 6 were first found by manual document sweeps.
- Not "Gemini finds the fraud". Gemini reads documents; plain code decides.
- Not "Aikido-clean" or "zero vulnerabilities" unless the 13:00 scan shows it.
- Not "the tool can accuse anyone with no cash scheme". Those need a human promotion.
- Not "the demo request was chosen live by the selector". Its reason was printed at 12:30; the request itself is
  live.
- Not "offline mode is 2FA". It is not a second factor.
- No severity claim beyond "a band on the company's own scale".
- No names from the case in any web search, and no screenshot that shows the UI token.
