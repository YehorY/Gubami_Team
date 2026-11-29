// Task 66: records the trailer's beats from the REAL board (noir skin) and the title cards, as 30 fps JPEG frames.
//   node trailer/record.js <frames dir> [beat ids, e.g. B01 B06]
// env: WEB (board origin), API (backend), AUDITCLUE_UI_TOKEN, PLAYWRIGHT (path to the playwright module), CHROME,
//      and the case ids of the beats (CASE_EXPENSE, CASE_PAYEE) - see BUILD.md; nothing here is practice-only.
// Time is virtual: each frame sets the cursor, scroll and canvas clock for t = n/30, then takes one screenshot;
// a frame whose state did not change is a hard link of the previous one, so holds cost nothing.
const fs = require("fs");
const path = require("path");
const { chromium } = require(process.env.PLAYWRIGHT || "playwright");

const WEB = process.env.WEB || "http://localhost:13066";
const API = process.env.API || "http://127.0.0.1:18797";
const TOKEN = process.env.AUDITCLUE_UI_TOKEN || "";
const CHROME = process.env.CHROME;
const CASE_EXPENSE = process.env.CASE_EXPENSE || "H-bf1be55169"; // [FILL] Merwood on practice
const CASE_PAYEE = process.env.CASE_PAYEE || "H-439d74a3e6"; // [FILL] Halworth on practice
const CARD = "file://" + path.join(__dirname, "cards", "card.html");
const FPS = 30;
const W = 1920, H = 1080;

const board = (q) => `${WEB}/board?api=${encodeURIComponent(API)}&theme=noir${q}`;
const card = (o) => CARD + "?" + new URLSearchParams({ bg: "desk.jpg", ...o }).toString();
const ease = (x) => (x <= 0 ? 0 : x >= 1 ? 1 : x < 0.5 ? 2 * x * x : 1 - Math.pow(-2 * x + 2, 2) / 2);
const lerp = (a, b, x) => a + (b - a) * ease(x);

const CURSOR = `<svg xmlns="http://www.w3.org/2000/svg" width="28" height="28" viewBox="0 0 28 28"><path d="M3 2 L3 22 L8.5 17 L12.5 26 L16 24.5 L12 15.8 L19.5 15.8 Z" fill="#f4efe4" stroke="#111" stroke-width="1.6" stroke-linejoin="round"/></svg>`;

async function installCursor(page) {
  await page.evaluate((svg) => {
    if (document.getElementById("rec-cursor")) return;
    const d = document.createElement("div");
    d.id = "rec-cursor";
    d.innerHTML = svg;
    Object.assign(d.style, { position: "fixed", left: "0", top: "0", zIndex: 2147483647, pointerEvents: "none",
      transform: "translate(-100px,-100px)", filter: "drop-shadow(0 2px 3px rgba(0,0,0,.6))" });
    document.body.appendChild(d);
  }, CURSOR);
}
const cursorAt = (page, x, y) =>
  page.evaluate(([x, y]) => { const c = document.getElementById("rec-cursor"); if (c) c.style.transform = `translate(${x - 3}px,${y - 2}px)`; }, [x, y]);

/** The case panel's scrolling element. */
async function panelScroller(page) {
  return page.evaluateHandle(() => {
    const sec = document.querySelector('section[aria-label="Case"]');
    const all = [sec, ...sec.querySelectorAll("*")];
    return all.find((e) => e.scrollHeight > e.clientHeight + 20 && /(auto|scroll)/.test(getComputedStyle(e).overflowY)) || sec;
  });
}
async function scrollTopFor(page, scroller, selector, offset = 120) {
  return page.evaluate(([s, sel, off]) => {
    const el = typeof sel === "string" ? document.querySelector(sel) : null;
    if (!el) return s.scrollTop;
    return Math.max(0, s.scrollTop + el.getBoundingClientRect().top - s.getBoundingClientRect().top - off);
  }, [scroller, selector, offset]);
}

class Shot {
  constructor(page, dir) {
    this.page = page; this.dir = dir; this.n = 0; this.last = null; this.lastKey = null;
    fs.mkdirSync(dir, { recursive: true });
  }
  /** Capture `seconds` of frames; step(t) applies the state at t and returns a key (same key = same image). */
  async run(seconds, step, clip) {
    const frames = Math.round(seconds * FPS);
    for (let i = 0; i < frames; i++) {
      let key = await step(i / FPS, i);
      if (key != null && typeof clip === "function") {
        const c = clip(i / FPS);
        key += `@${Math.round(c.x)},${Math.round(c.y)},${Math.round(c.width)}`; // a moving zoom is a new frame
      }
      const file = path.join(this.dir, `f${String(++this.n).padStart(5, "0")}.jpg`);
      if (key != null && key === this.lastKey && this.last) {
        fs.linkSync(this.last, file);
      } else {
        const opts = { path: file, type: "jpeg", quality: 92 };
        if (clip) Object.assign(opts, { clip: typeof clip === "function" ? clip(i / FPS) : clip, scale: "device" });
        else opts.scale = "css";
        await this.page.screenshot(opts);
        this.last = file;
      }
      this.lastKey = key;
    }
  }
}

/** A zoom window (16:9) that holds `box` with a margin, clamped to the viewport. */
function zoomOn(box, minW = 960) {
  let w = Math.max(minW, box.width + 120), h = (w * 9) / 16;
  if (box.height + 80 > h) { h = box.height + 80; w = (h * 16) / 9; }
  w = Math.min(w, W); h = Math.min(h, H);
  const x = Math.min(Math.max(0, box.x + box.width / 2 - w / 2), W - w);
  const y = Math.min(Math.max(0, box.y + box.height / 2 - h / 2), H - h);
  return { x: Math.round(x), y: Math.round(y), width: Math.round(w), height: Math.round(h) };
}
const lerpClip = (a, b, x) => ({ x: lerp(a.x, b.x, x), y: lerp(a.y, b.y, x), width: lerp(a.width, b.width, x), height: lerp(a.height, b.height, x) });
const FULL = { x: 0, y: 0, width: W, height: H };

async function titleCard(page, dir, seconds, o) {
  await page.goto(card(o));
  const s = new Shot(page, dir);
  await s.run(seconds, async (t) => { await page.evaluate((t) => window.setT(t), t); return null; });
}

async function openBoard(page, q) {
  await page.goto(board(q));
  await page.waitForSelector('nav[aria-label="Cases"]', { timeout: 30000 });
  await page.waitForTimeout(2500);
  await installCursor(page);
}

async function moveAndClick(page, s, from, locator, seconds, { click = true, after = 0.6 } = {}) {
  await locator.scrollIntoViewIfNeeded();
  const b = await locator.boundingBox();
  const to = { x: b.x + Math.min(b.width / 2, 60), y: b.y + b.height / 2 };
  await s.run(seconds, async (t) => { const x = Math.min(1, t / (seconds * 0.85)); await cursorAt(page, lerp(from.x, to.x, x), lerp(from.y, to.y, x)); return null; });
  if (click) await locator.click();
  return to;
}

const BEATS = {
  // 0:00 title, rain, lamp
  async B01(page, dir) {
    await titleCard(page, dir, 7.0, { k: "A TRAILER · PRACTICE DATASET", t: "Anron Manufacturing", s: "Fiscal year 2025. The night shift at the expense desk.", rain: 1, bb: ".8" });
  },
  // the board opens: header with the ledger line count
  async B02(page, dir) {
    await openBoard(page, "");
    const s = new Shot(page, dir);
    const head = await page.locator("header").first().boundingBox();
    const z = zoomOn({ x: 0, y: 0, width: 1200, height: head.y + head.height + 160 }, 1280);
    await s.run(6.3, async (t) => { await cursorAt(page, lerp(1400, 360, t / 5), lerp(700, 72, t / 5)); return null; },
      (t) => lerpClip(FULL, z, t / 4.5));
  },
  // run bar: units and six to find
  async B03(page, dir) {
    await openBoard(page, "");
    const s = new Shot(page, dir);
    const rb = await page.locator('[data-testid="run-bar"]').boundingBox();
    const z = zoomOn({ x: 0, y: rb.y - 30, width: 1450, height: rb.height + 60 }, 1450);
    await s.run(6.2, async (t) => { await cursorAt(page, lerp(300, 980, t / 4), lerp(rb.y + 60, rb.y + 24, t / 4)); return null; }, z);
  },
  // the run feed: a request with its written reason, one unit
  async B04(page, dir) {
    await openBoard(page, "");
    const s = new Shot(page, dir);
    const btn = page.getByRole("button", { name: /Replay steps/ });
    await moveAndClick(page, s, { x: 1200, y: 700 }, btn, 1.4);
    await page.waitForTimeout(1200);
    const f = await page.locator("footer").boundingBox();
    const z = zoomOn({ x: f.x, y: f.y, width: Math.min(f.width, 1500), height: f.height }, 1280);
    await s.run(8.4, async () => "feed", z);
  },
  async B05(page, dir) {
    await titleCard(page, dir, 4.4, { k: "COLD START · PRACTICE", t: "84 units. About 8 minutes.", s: "Six people on the blotter.", bb: ".4" });
  },
  // Needs you now -> the expense case; the contradiction line with both amounts
  async B06(page, dir) {
    await openBoard(page, "");
    const s = new Shot(page, dir);
    const row = page.locator('nav[aria-label="Cases"] button', { hasText: CASE_EXPENSE }).first();
    await row.scrollIntoViewIfNeeded();
    const rb = await row.boundingBox();
    await s.run(2.4, async (t) => { await cursorAt(page, lerp(960, rb.x + 160, t / 2), lerp(240, rb.y + 30, t / 2)); return null; });
    await row.click();
    await page.waitForTimeout(1500);
    // the first proof step: the claim line, the receipt total, the difference, the replies
    const sc = await panelScroller(page);
    const ol = page.locator('section[aria-label="Case"] ol:has(li:nth-child(2))').first();
    const to = await page.evaluate(([e, el]) => e.scrollTop + el.getBoundingClientRect().top - e.getBoundingClientRect().top - 160, [sc, await ol.elementHandle()]);
    await s.run(1.6, async (t) => { await page.evaluate(([e, y]) => { e.scrollTop = y; }, [sc, lerp(0, to, t / 1.4)]); await cursorAt(page, -50, -50); return null; });
    const li = await ol.locator("li").first().boundingBox();
    const z = zoomOn({ x: li.x, y: li.y - 10, width: li.width, height: li.height + 20 }, 1100);
    await s.run(10.0, async () => "step", (t) => lerpClip(FULL, z, t / 1.4));
  },
  // Brief me: EX-3, "The amounts are as submitted."
  async B07(page, dir) {
    await openBoard(page, `&case=${CASE_EXPENSE}`);
    const s = new Shot(page, dir);
    const btn = page.getByRole("button", { name: "Brief me" });
    await moveAndClick(page, s, { x: 1300, y: 800 }, btn, 1.3);
    await page.waitForSelector('ul[aria-label="The three elements"]', { timeout: 60000 });
    await page.waitForTimeout(400);
    const ul = await page.locator('ul[aria-label="The three elements"]').boundingBox();
    const z = zoomOn({ x: ul.x - 20, y: ul.y - 10, width: ul.width + 40, height: ul.height + 20 }, 900);
    await s.run(7.3, async (t) => { await cursorAt(page, -50, -50); return "brief"; }, (t) => lerpClip(FULL, z, t / 1.2));
  },
  async B08(page, dir) {
    await titleCard(page, dir, 13.8, { k: "EXPENSE CLAIM · PAPER AND INK", t: "$103.57", s: "Claimed 499.20. The receipt says 395.63. Asked twice: “The amounts are as submitted.”", lamp: 1 });
  },
  // the payee case: what proves it, steps 1-3
  async B09(page, dir) {
    await openBoard(page, `&case=${CASE_PAYEE}`);
    const s = new Shot(page, dir);
    const sc = await panelScroller(page);
    const from = await page.evaluate((e) => e.scrollTop, sc);
    const ol = page.locator('section[aria-label="Case"] ol:has(li:nth-child(3))').first();
    const to = await page.evaluate(([e, el]) => e.scrollTop + el.getBoundingClientRect().top - e.getBoundingClientRect().top - 60, [sc, await ol.elementHandle()]);
    await s.run(2.0, async (t) => { await page.evaluate(([e, y]) => { e.scrollTop = y; }, [sc, lerp(from, to, t / 1.8)]); await cursorAt(page, -50, -50); return null; });
    const items = page.locator('section[aria-label="Case"] ol:has(li:nth-child(3))').first().locator("li");
    const a = await items.nth(0).boundingBox(), c = await items.nth(1).boundingBox();
    const z = zoomOn({ x: a.x, y: a.y, width: a.width, height: c.y + c.height - a.y }, 900);
    await s.run(9.6, async () => "steps", (t) => lerpClip(FULL, z, t / 1.4));
  },
  // the cited ledger entry: prepared by him, approver in another man's name
  async B10(page, dir) {
    await openBoard(page, `&case=${CASE_PAYEE}`);
    const s = new Shot(page, dir);
    const btn = page.locator('section[aria-label="Case"] button', { hasText: "view ↗" }).first();
    await btn.scrollIntoViewIfNeeded();
    await moveAndClick(page, s, { x: 1200, y: 400 }, btn, 1.2);
    await page.waitForTimeout(1200);
    const d = await page.locator('[role="dialog"] > div').first().boundingBox();
    const z = zoomOn({ x: d.x, y: d.y, width: d.width * 0.5, height: 260 }, 1000);
    await s.run(5.2, async () => { await cursorAt(page, -50, -50); return "doc"; }, (t) => lerpClip(FULL, z, t / 1.0));
  },
  // the man whose name was used: not to blame, with the stamp
  async B11(page, dir) {
    await openBoard(page, `&case=${CASE_PAYEE}`);
    const s = new Shot(page, dir);
    const sc = await panelScroller(page);
    const target = await page.evaluate((e) => {
      const el = document.querySelector('[data-testid="not-to-blame"]');
      return e.scrollTop + el.getBoundingClientRect().top - e.getBoundingClientRect().top - 420;
    }, sc);
    await s.run(2.2, async (t) => { await page.evaluate(([e, y]) => { e.scrollTop = y; }, [sc, lerp(0, target, t / 2)]); await cursorAt(page, -50, -50); return null; });
    const b = await page.locator('[data-testid="not-to-blame"]').first().boundingBox();
    const z = zoomOn({ x: b.x - 20, y: b.y - 20, width: b.width + 40, height: b.height + 40 }, 820);
    await s.run(11.0, async () => "ntb", (t) => lerpClip(FULL, z, t / 1.4));
  },
  // the exact text, as it will be sent
  async B12(page, dir) {
    await openBoard(page, `&case=${CASE_PAYEE}`);
    const s = new Shot(page, dir);
    const sc = await panelScroller(page);
    const rs = page.getByText("Reasoning", { exact: true }).first();
    const target = await page.evaluate(([e, el]) => e.scrollTop + el.getBoundingClientRect().top - e.getBoundingClientRect().top - 140, [sc, await rs.elementHandle()]);
    await s.run(1.8, async (t) => { await page.evaluate(([e, y]) => { e.scrollTop = y; }, [sc, lerp(0, target, t / 1.6)]); await cursorAt(page, -50, -50); return null; });
    const b = await rs.boundingBox();
    const z = zoomOn({ x: b.x - 10, y: b.y - 20, width: 470, height: 760 }, 900);
    await s.run(6.9, async (t) => {
      await page.evaluate(([e, y]) => { e.scrollTop = y; }, [sc, target + 220 * Math.max(0, (t - 1.5) / 5.4)]);
      return Math.round(t * 10);
    }, (t) => lerpClip(FULL, z, t / 1.2));
  },
  // approve -> tray -> the authorise dialog (practice: no code; final: SMS code)
  async B13(page, dir) {
    await openBoard(page, `&case=${CASE_PAYEE}`);
    const s = new Shot(page, dir);
    let at = await moveAndClick(page, s, { x: 1300, y: 900 }, page.getByRole("button", { name: /^Approve/ }).first(), 1.3);
    await page.waitForTimeout(500);
    at = await moveAndClick(page, s, at, page.getByRole("button", { name: /Confirm approve/ }), 1.1);
    await page.waitForTimeout(1500);
    at = await moveAndClick(page, s, at, page.getByTestId("tray-button"), 1.2);
    await page.waitForTimeout(800);
    at = await moveAndClick(page, s, at, page.locator('[role="dialog"] input[type="checkbox"]'), 1.2);
    await page.waitForTimeout(300);
    const auth = page.locator('[role="dialog"]').getByRole("button", { name: /^Authorize \(|^Send one-time code/ });
    await moveAndClick(page, s, at, auth, 2.6, { click: false });
  },
  // three seconds of silence, then the stamp
  async B14(page, dir) {
    // continues B13 on the same page: see main()
    const s = new Shot(page, dir);
    const d = await page.locator('[role="dialog"] > div').first().boundingBox();
    const z = zoomOn({ x: d.x, y: d.y + d.height * 0.35, width: d.width, height: d.height * 0.65 }, 900);
    await s.run(2.5, async (t) => "wait", (t) => lerpClip(FULL, z, t / 1.2));
    await page.locator('[role="dialog"]').getByRole("button", { name: /^Authorize \(|^Send one-time code/ }).click();
    const t0 = Date.now();
    await s.run(2.2, async () => (Date.now() - t0 > 2500 ? "stamped" : null), z); // unique frames while the stamp animates
  },
  async B15(page, dir) {
    await titleCard(page, dir, 7.0, { k: "AUDIT CLUE", t: "The agent does the legwork.", s: "You hold the stamp.", f: "Practice dataset (the organiser's fictional company) · cold start: 84 units, 8 min 17 s · real screens · phone code staged for the recording; the Final sends it by SMS (Vonage Verify) · narration: a voice designed with Gradium Voice Design", rain: 1, bb: ".6" });
  },
};

async function main() {
  const out = process.argv[2];
  const only = process.argv.slice(3);
  const browser = await chromium.launch({ executablePath: CHROME });
  const ctx = await browser.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 2, reducedMotion: "no-preference" });
  await ctx.addInitScript(([k, t]) => { try { sessionStorage.setItem(k, t); } catch (e) {} }, [`auditclue.token@${new URL(API).origin}`, TOKEN]);
  const page = await ctx.newPage();
  if (process.env.STAGE_SMS === "1") {
    // Task 71: as desk-demo.js --stage-sms - the server runs --twofa offline, the page sees the Final's Vonage shape
    // (no "offline"/"bypassed" wording in frame); nothing else in the answers changes.
    const vonagify = (v) => {
      if (Array.isArray(v)) return v.map(vonagify);
      if (!v || typeof v !== "object") return v;
      const o = {};
      for (const [k, x] of Object.entries(v)) {
        if (k === "offline_code" || k === "notice") continue;
        o[k] = k === "twofa_mode" && x === "offline" ? "vonage" : k === "twofa_verified" && x === false ? true : vonagify(x);
      }
      return o;
    };
    const apiOrigin = new URL(API).origin;
    await page.route((u) => u.origin === apiOrigin, async (route) => {
      const req = route.request(), p = new URL(req.url()).pathname;
      if (!(req.method() === "GET" && p.endsWith("/snapshot")) && !(req.method() === "POST" && /\/accusations(\/otp)?$/.test(p)))
        return route.continue();
      const resp = await route.fetch();
      if (!resp.ok()) return route.fulfill({ response: resp });
      return route.fulfill({ response: resp, json: vonagify(await resp.json()) });
    });
  }
  for (const id of Object.keys(BEATS)) {
    if (only.length && !only.includes(id) && !(id === "B14" && only.includes("B13"))) continue;
    if (id === "B14" && !only.includes("B13") && only.length) continue;
    const dir = path.join(out, id);
    fs.rmSync(dir, { recursive: true, force: true });
    const t = Date.now();
    await BEATS[id](page, dir);
    console.log(id, fs.readdirSync(dir).length, "frames", ((Date.now() - t) / 1000).toFixed(1) + "s");
  }
  await browser.close();
}
main().catch((e) => { console.error(e); process.exit(1); });
