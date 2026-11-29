# Desk footage (task 69) for the trailer

`/desk` is the game layer of the board ("Night shift at the expense desk"): the stack of files, five sheets to
inspect (EX-1 Contradiction, EX-2 Gain, EX-3 Knowledge, Not to blame, Exact words), lamps, a review exception for
an early stamp, and the ACCUSE stamp that runs the real approve + one-time code + authorise. Everything on screen
is the real server's state; nothing is staged in the page.

## The recording

- `/tmp/claude-1000/-home-aaron-gubami-team/8e58d94f-6d05-4478-9205-7e78135d4edb/scratchpad/t69/desk-demo.webm`
  (1920x1080, VP9, about 30 s): one file from slide-in to the AUTHORISED stamp.
- Screenshots of each stage at 1280x720:
  `/tmp/claude-1000/-home-aaron-gubami-team/8e58d94f-6d05-4478-9205-7e78135d4edb/scratchpad/t69/shots/`
  (01_shift, 02_protocol_slip (the review exception), 03_exhibit_document, 04_exhibit_sheet, 05_not_to_blame,
  06_exact_words, 07_stamp_dialog, 08_code, 09_authorised, 10_closed_tray, 11_shift_report; 12_stale is the
  "approved text has changed" state).

Beats, in seconds (approximate): 0-3 the desk at the start of the shift; 3-6 the new file slides into the stack
(the partner brought it); 6-9 EX-1 pulled onto the desk with the cited place highlighted and the lamp chip
"inspecting... / inspected"; 9-11 ACCUSE pressed too early: the yellow REVIEW EXCEPTION; 11-20 EX-2, EX-3, Not to
blame, Exact words, the five lamps light; 20-27 ACCUSE: approve, the offline code typed, Authorise; 27-30 the
AUTHORISED stamp lands and the file goes to the closed tray. The shift report (screenshot 11) works as an end frame.

## Setup used (scratch copy, never the repo's data/ or out/)

```bash
T=/tmp/claude-1000/-home-aaron-gubami-team/8e58d94f-6d05-4478-9205-7e78135d4edb/scratchpad/t69
# data: copy of data/practice without state/accusations_manual.jsonl; export:
AUDIT_CLUE_DATA_DIR=$T/data uv run python -m auditclue.run export practice --out $T/out
# stub organiser (copied from scratchpad/t59/stub.py) on 18969, API server with its own UI token, offline 2FA:
AUDIT_CLUE_DATA_DIR=$T/data AUDIT_CLUE_BASE_URL=http://127.0.0.1:18969 AUDIT_CLUE_TOKEN=dummy-t69 \
AUDITCLUE_UI_TOKEN=$(cat $T/token) uv run python -m auditclue.api --run-dir $T/out --dataset practice \
  --twofa offline --approvals-file $T/approvals.jsonl --cors-origin http://localhost:13070 --port 18970
# production build of web/ on 13070:  pnpm exec next build && pnpm exec next start -p 13070
node $T/desk-demo.js http://localhost:13070 http://127.0.0.1:18970 $T/token $T/out/snapshot.json <finding id> $T/desk-demo.webm
```

Each take authorises one finding for real (in the scratch approvals file), so a re-take needs a finding that is
still unapproved: re-export into a fresh scratch run dir (or a fresh approvals file) first. Playwright's
`recordVideo` could not run here (its ffmpeg build is missing), so the script records the same page through
Chromium's screencast and joins the frames with the system ffmpeg.

## The exact script (`desk-demo.js`)

```js
// Task 69: 20-30 s recording of one desk file, from slide-in to the AUTHORISED stamp, against the real API server.
// usage: node desk-demo.js <web base> <api base> <token file> <snapshot.json of the API's run dir> <finding id> <out.webm>
// Playwright's recordVideo needs its own ffmpeg build (missing here), so the frames come from the same page through
// Chromium's screencast (CDP) and are joined by the system ffmpeg into a 1920x1080 VP9 webm.
// The file "slides in" for real: the finding is taken out of the run's snapshot.json before the page opens and put
// back while it is open; the desk's 5 s poll picks it up like any new finding of a live run.
const fs = require("fs");
const { execFileSync } = require("child_process");
const path = require("path");
const { chromium } = require("/home/aaron/.npm/_npx/e41f203b7505f1fb/node_modules/playwright");
const [WEB, API, TOKEN_FILE, SNAPSHOT, FID, OUT] = process.argv.slice(2);
const token = fs.readFileSync(TOKEN_FILE, "utf8").trim();
const original = fs.readFileSync(SNAPSHOT, "utf8");
const writeAtomic = (text) => {
  fs.writeFileSync(SNAPSHOT + ".tmp", text);
  fs.renameSync(SNAPSHOT + ".tmp", SNAPSHOT);
};

(async () => {
  const browser = await chromium.launch({ executablePath: "/home/aaron/.cache/ms-playwright/chromium_headless_shell-1243/chrome-headless-shell-linux64/chrome-headless-shell" });
  const videoDir = fs.mkdtempSync(path.join(path.dirname(OUT), "frames-"));
  const context = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1.5 });
  await context.addInitScript(([api, t]) => {
    try { sessionStorage.setItem(`auditclue.token@${new URL(api).origin}`, t); } catch {}
  }, [API, token]);
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  const pause = (ms) => page.waitForTimeout(ms);
  const frames = [];
  const cdp = await context.newCDPSession(page);
  cdp.on("Page.screencastFrame", async ({ data, metadata, sessionId }) => {
    const file = path.join(videoDir, `f${String(frames.length).padStart(5, "0")}.jpg`);
    fs.writeFileSync(file, Buffer.from(data, "base64"));
    frames.push({ file, t: metadata.timestamp });
    await cdp.send("Page.screencastFrameAck", { sessionId }).catch(() => {});
  });
  await cdp.send("Page.startScreencast", { format: "jpeg", quality: 92, maxWidth: 1920, maxHeight: 1080, everyNthFrame: 1 });
  try {
    const snap = JSON.parse(original);
    snap.findings = snap.findings.filter((f) => f.finding_id !== FID);
    writeAtomic(JSON.stringify(snap));
    await page.goto(`${WEB}/desk?api=${encodeURIComponent(API)}`, { timeout: 120000 });
    await page.waitForSelector(".desk-folder", { timeout: 60000 });
    await pause(1500);
    writeAtomic(original); // the partner brings the file in
    await page.getByTestId(`folder-${FID}`).waitFor({ timeout: 15000 });
    await pause(1300);
    await page.getByTestId(`folder-${FID}`).click();
    await pause(1200);
    await page.keyboard.press("1");
    await pause(2500);
    await page.keyboard.press("Escape");
    await pause(300);
    await page.keyboard.press("a"); // too early: a review exception
    await pause(1800);
    for (const k of ["2", "3"]) {
      await page.keyboard.press(k);
      await pause(2400);
      await page.keyboard.press("Escape");
      await pause(250);
    }
    await page.keyboard.press("b");
    await pause(2400);
    await page.keyboard.press("w");
    await pause(2400);
    await page.keyboard.press("a");
    await page.waitForSelector('[aria-label="Accuse: approve and authorise"]');
    await pause(900);
    await page.getByRole("button", { name: /Approve and request the code|Request the code/ }).click();
    await page.waitForSelector(".desk-code", { timeout: 20000 });
    const code = (await page.locator(".desk-dialog").innerText()).match(/Offline code\s+(\d{4,8})/)[1];
    await page.locator(".desk-code").pressSequentially(code, { delay: 90 });
    await pause(400);
    await page.getByRole("button", { name: "Authorise" }).click();
    await page.waitForSelector(".desk-authorised", { timeout: 20000 });
    await pause(2600);
  } finally {
    writeAtomic(original);
    await cdp.send("Page.stopScreencast").catch(() => {});
    await context.close();
    // Each frame lasts until the next one (the screencast only sends a frame when the page changes).
    const list = frames
      .map((f, i) => `file '${f.file}'\nduration ${Math.max(0.001, ((frames[i + 1]?.t ?? f.t + 0.5) - f.t)).toFixed(3)}`)
      .join("\n");
    fs.writeFileSync(path.join(videoDir, "list.txt"), `${list}\nfile '${frames[frames.length - 1].file}'\n`);
    execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", path.join(videoDir, "list.txt"),
      "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,fps=30",
      "-c:v", "libvpx-vp9", "-b:v", "4M", "-deadline", "good", "-cpu-used", "4", OUT]);
    fs.rmSync(videoDir, { recursive: true, force: true });
    await browser.close();
    console.log("video", OUT, "errors", errors);
  }
})().catch((e) => { console.error(e); process.exit(1); });
```

The stage-by-stage screenshots come from `$T/real.js` (same setup; `node real.js <web> <api> <token file>
<approvals file> <shots dir>`), which also prints the approvals rows each stamp wrote.

## Flavour rules kept

Flavour lines only on chrome (shift strip, partner line, review exception, empty states, house rules). The case
card, exhibits, cleared reasons, exact words, amounts and the approve/code/authorise dialog are plain.

## Clip 2: the partner's tray and one requisition slip ("One document, one reason, one unit")

- `/tmp/claude-1000/-home-aaron-gubami-team/8e58d94f-6d05-4478-9205-7e78135d4edb/scratchpad/t69/desk-requisition.webm` (1920x1080, VP9, about 21 s), recorded against the real API server
  and a loop in serve mode (`run practice --serve --no-buy --no-llm --unit-cap 320 --export-dir $T/outB --poll 5`, the
  replay stub on 18969, scratch data `$T/dataB` where the entry's earlier purchase was taken out of pbc.jsonl so it
  can be bought again). Beats: 0-3 Nora S. Keston's file and the partner's tray (the loop's next planned requests,
  "1 unit" each, with their reason and tier in plain words); 3-8 Q opens the REQUISITION slip, "why" is refused
  with "No reason, no document."; 8-15 a real reason, the plain confirmation "This asks the running loop to buy 1
  unit: GJ-2025-0012132. Reason: ... Dataset: practice.", Send to the loop; 15-21 (jump cut: the screencast pauses
  about a minute while the loop buys and exports) the slip in the tray is stamped "PULLED · YOUR SLIP" with the
  documents that came back, UNITS SPENT 311 -> 312, and the case's documented amount moved 830.61 -> 1,225.54.
- Screenshots: `/tmp/claude-1000/-home-aaron-gubami-team/8e58d94f-6d05-4478-9205-7e78135d4edb/scratchpad/t69/shots/13_requisition.png`, `14_no_reason.png`, `15_confirm.png`,
  `16_requested.png`, `17_pulled.png`, `18_no_loop.png` (the 409 message with no loop running).
- Scripts: `/tmp/claude-1000/-home-aaron-gubami-team/8e58d94f-6d05-4478-9205-7e78135d4edb/scratchpad/t69/desk-req-demo.js` (the clip; same frame capture as
  `desk-demo.js` above, with the wait cut) and `/tmp/claude-1000/-home-aaron-gubami-team/8e58d94f-6d05-4478-9205-7e78135d4edb/scratchpad/t69/reqB.js` (the checks: one inbox line on a
  double click, one PBC call at the stub, PULLED with the documents; `noloop` phase for the 409).

```js
// Task 69 (A+B): the partner's tray and one requisition slip, from the empty slip to PULLED, against the real API
// server and a loop in serve mode (replay stub). usage: node desk-req-demo.js <web> <api> <token file> <unused>
// <finding id> <out.webm> <entry id>. The wait for the loop (about a minute) is cut: the screencast pauses after
// the slip is sent and resumes when the tray says PULLED (and no frame is held longer than 1.2 s).
// Playwright's recordVideo needs its own ffmpeg build (missing here), so the frames come from the same page through
// Chromium's screencast (CDP) and are joined by the system ffmpeg into a 1920x1080 VP9 webm.
// The file "slides in" for real: the finding is taken out of the run's snapshot.json before the page opens and put
// back while it is open; the desk's 5 s poll picks it up like any new finding of a live run.
const fs = require("fs");
const { execFileSync } = require("child_process");
const path = require("path");
const { chromium } = require("/home/aaron/.npm/_npx/e41f203b7505f1fb/node_modules/playwright");
const [WEB, API, TOKEN_FILE, SNAPSHOT, FID, OUT, ENTRY] = process.argv.slice(2);
const token = fs.readFileSync(TOKEN_FILE, "utf8").trim();

(async () => {
  const browser = await chromium.launch({ executablePath: "/home/aaron/.cache/ms-playwright/chromium_headless_shell-1243/chrome-headless-shell-linux64/chrome-headless-shell" });
  const videoDir = fs.mkdtempSync(path.join(path.dirname(OUT), "frames-"));
  const context = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1.5 });
  await context.addInitScript(([api, t]) => {
    try { sessionStorage.setItem(`auditclue.token@${new URL(api).origin}`, t); } catch {}
  }, [API, token]);
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  const pause = (ms) => page.waitForTimeout(ms);
  const frames = [];
  const cdp = await context.newCDPSession(page);
  cdp.on("Page.screencastFrame", async ({ data, metadata, sessionId }) => {
    const file = path.join(videoDir, `f${String(frames.length).padStart(5, "0")}.jpg`);
    fs.writeFileSync(file, Buffer.from(data, "base64"));
    frames.push({ file, t: metadata.timestamp });
    await cdp.send("Page.screencastFrameAck", { sessionId }).catch(() => {});
  });
  await cdp.send("Page.startScreencast", { format: "jpeg", quality: 92, maxWidth: 1920, maxHeight: 1080, everyNthFrame: 1 });
  try {
    await page.goto(`${WEB}/desk?api=${encodeURIComponent(API)}`, { timeout: 120000 });
    await page.waitForSelector(".desk-folder", { timeout: 60000 });
    await page.getByTestId(`folder-${FID}`).click();
    await pause(2500);
    await page.keyboard.press("q");
    await page.waitForSelector('[data-testid="requisition"]');
    await pause(1200);
    await page.getByLabel("Entry id").fill("");
    await page.getByLabel("Entry id").pressSequentially(ENTRY, { delay: 40 });
    await pause(400);
    await page.getByLabel("Reason").pressSequentially("why", { delay: 60 });
    await page.getByRole("button", { name: "Check the slip" }).click(); // no reason, no document
    await pause(2200);
    await page.getByLabel("Reason").fill("");
    await page.getByLabel("Reason").pressSequentially("The payee setup and bank history show whose account received these payments.", { delay: 18 });
    await pause(500);
    await page.getByRole("button", { name: "Check the slip" }).click();
    await pause(2600);
    await page.getByRole("button", { name: "Send to the loop" }).click();
    await pause(3000);
    // the wait for the loop is cut: the screencast pauses until the tray says PULLED
    await cdp.send("Page.stopScreencast");
    const t0 = Date.now();
    while (Date.now() - t0 < 240000) {
      const st = await page.locator(".desk-pslip.is-mine .desk-pslip-stamp").first().innerText().catch(() => "");
      if (/PULLED/.test(st)) break;
      await pause(1000);
    }
    await cdp.send("Page.startScreencast", { format: "jpeg", quality: 92, maxWidth: 1920, maxHeight: 1080, everyNthFrame: 1 });
    await page.locator(".desk-pslip.is-mine").first().scrollIntoViewIfNeeded();
    await pause(4000);
  } finally {
    await cdp.send("Page.stopScreencast").catch(() => {});
    await context.close();
    // Each frame lasts until the next one (the screencast only sends a frame when the page changes).
    const list = frames
      .map((f, i) => `file '${f.file}'\nduration ${Math.min(1.2, Math.max(0.001, (frames[i + 1]?.t ?? f.t + 0.5) - f.t)).toFixed(3)}`)
      .join("\n");
    fs.writeFileSync(path.join(videoDir, "list.txt"), `${list}\nfile '${frames[frames.length - 1].file}'\n`);
    execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", path.join(videoDir, "list.txt"),
      "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,fps=30",
      "-c:v", "libvpx-vp9", "-b:v", "4M", "-deadline", "good", "-cpu-used", "4", OUT]);
    fs.rmSync(videoDir, { recursive: true, force: true });
    await browser.close();
    console.log("video", OUT, "errors", errors);
  }
})().catch((e) => { console.error(e); process.exit(1); });
```
