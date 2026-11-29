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
  const marks = {};
  const mark = (name) => { marks[name] = Date.now() / 1000; console.log("mark", name); };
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
    await page.goto(`${WEB}/desk?api=${encodeURIComponent(API)}&theme=noir`, { timeout: 120000 });
    await page.waitForSelector(".desk-folder", { timeout: 60000 });
    await pause(1500);
    mark("empty");
    writeAtomic(original); // the partner brings the file in
    await page.getByTestId(`folder-${FID}`).waitFor({ timeout: 15000 });
    await pause(1300);
    mark("slid_in");
    await page.getByTestId(`folder-${FID}`).click();
    mark("opened");
    await pause(1200);
    await page.keyboard.press("1");
    await pause(2500);
    await page.keyboard.press("Escape");
    await pause(300);
    mark("too_early");
    await page.keyboard.press("a"); // too early: a review exception
    await pause(1800);
    mark("exhibits");
    for (const k of ["2", "3"]) {
      await page.keyboard.press(k);
      await pause(2400);
      await page.keyboard.press("Escape");
      await pause(250);
    }
    mark("blame");
    await page.keyboard.press("b");
    await pause(2400);
    mark("words");
    await page.keyboard.press("w");
    await pause(2400);
    mark("accuse");
    await page.keyboard.press("a");
    await page.waitForSelector('[aria-label="Accuse: approve and authorise"]');
    await pause(900);
    await page.getByRole("button", { name: /Approve and request the code|Request the code/ }).click();
    await page.waitForSelector(".desk-code", { timeout: 20000 });
    const code = (await page.locator(".desk-dialog").innerText()).match(/Offline code\s+(\d{4,8})/)[1];
    mark("code");
    await page.locator(".desk-code").pressSequentially(code, { delay: 140 });
    mark("typed");
    await pause(3000); // the held breath before the stamp
    mark("authorise");
    await page.getByRole("button", { name: "Authorise" }).click();
    await page.waitForSelector(".desk-authorised", { timeout: 20000 });
    mark("stamped");
    await pause(2600);
    mark("end");
    await page.getByRole("button", { name: "Shift report" }).click();
    await pause(400);
    mark("report");
    await pause(3200);
  } finally {
    writeAtomic(original);
    await cdp.send("Page.stopScreencast").catch(() => {});
    await context.close();
    // Each frame lasts until the next one (the screencast only sends a frame when the page changes).
    fs.writeFileSync(OUT + ".marks.json", JSON.stringify({ first: frames[0]?.t, marks }, null, 1));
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
