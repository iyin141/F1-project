// Deep check of the race analysis page: every session x tab x telemetry sub-tab must draw data, not just load.
// Run in the firecrawl camoufox-service container (camoufox-js installed):
//   docker exec -w /usr/src/app firecrawl-camoufox-service-1 node analysis_deep.mjs   (screenshots in /tmp/ad)
import { Camoufox } from "camoufox-js";
import { mkdirSync } from "node:fs";

const APP = process.env.APP || "https://app.f1controlroomdocs.com";
const RACES = (process.env.RACES || "2026/22,2025/5,2024/8,2019/5").split(",");
const EMPTY = /(fetching telemetry|no telemetry|select two drivers|select drivers to compare|no lap data|unavailable|not yet available|no data|not been collected|no laps|failed to load|something went wrong|error loading)[^\n]{0,60}/gi;
mkdirSync("/tmp/ad", { recursive: true });
const out = [];
const log = (r) => { out.push(r); console.log(JSON.stringify(r)); };

// networkidle resolves at once after the first load, so tab switches are tracked by in-flight /api/ calls instead.
const inflight = new WeakMap();
async function settle(p) {
  await p.waitForTimeout(500);
  const deadline = Date.now() + 120000;
  while (Date.now() < deadline && (inflight.get(p)?.size ?? 0) > 0) await p.waitForTimeout(500);
  // then wait while skeletons / spinners / "Fetching…" text are on screen
  await p.waitForFunction(() => !document.querySelector('[class*="skeleton"], [class*="animate-pulse"], [class*="animate-spin"]') && !/fetching/i.test(document.body.innerText), null, { timeout: 60000 }).catch(() => {});
  await p.waitForTimeout(800);
}

async function measure(p) {
  return p.evaluate((src) => {
    const panel = document.querySelector('[role="tabpanel"][data-state="active"]') || document.body;
    const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    const marks = [...panel.querySelectorAll("svg path, svg rect, svg circle, svg line, svg polyline")].filter((el) => {
      if (!vis(el)) return false;
      const d = el.getAttribute("d");
      return d ? d.length > 20 : true;
    }).length;
    const canvases = [...panel.querySelectorAll("canvas")].filter(vis).length;
    const rows = [...panel.querySelectorAll("tr, [role=row]")].filter(vis).length;
    const text = panel.innerText;
    const empty = [...new Set((text.match(new RegExp(src, "gi")) || []).map((s) => s.trim()))].slice(0, 4);
    const loading = !!panel.querySelector('[class*="skeleton"], [class*="animate-pulse"], [class*="animate-spin"]');
    return { marks, canvases, rows, chars: text.length, empty, loading };
  }, EMPTY.source);
}

const b = await Camoufox({ headless: true, geoip: false });
for (const race of RACES) {
  const ctx = await b.newContext({ viewport: { width: 1440, height: 1000 }, locale: "en-US" });
  const p = await ctx.newPage();
  const api = [];
  const errs = [];
  p.on("pageerror", (e) => errs.push(String(e).slice(0, 160)));
  const live = new Set();
  inflight.set(p, live);
  p.on("request", (r) => { if (r.url().includes("/api/")) live.add(r); });
  p.on("requestfinished", (r) => live.delete(r));
  p.on("requestfailed", (r) => live.delete(r));
  p.on("response", async (r) => {
    const u = r.url();
    if (!u.includes("/api/")) return;
    let rows = null, proceed = null;
    try {
      const j = await r.json();
      const d = j?.data ?? j?.results ?? j?.laps ?? j;
      rows = Array.isArray(d) ? d.length : d && typeof d === "object" ? Object.keys(d).length : null;
      proceed = j?.meta?.can_proceed ?? null;
    } catch {}
    api.push({ s: r.status(), path: u.replace(/https?:\/\/[^/]+/, "").slice(0, 120), rows, proceed });
  });
  await p.goto(`${APP}/race/${race}/analysis`, { waitUntil: "domcontentloaded", timeout: 90000 });
  await settle(p);
  const sessions = await p.locator("div.sticky button").allInnerTexts();
  for (const session of sessions.length ? sessions : ["(default)"]) {
    if (sessions.length) { await p.locator("div.sticky button", { hasText: session }).first().click(); await settle(p); }
    for (const tab of await p.locator('[role="tab"]').allInnerTexts()) {
      await p.locator('[role="tab"]', { hasText: tab }).first().click();
      await settle(p);
      const subs = tab.toLowerCase().includes("telemetry")
        ? await p.locator('[role="tabpanel"][data-state="active"] button').evaluateAll((bs) => bs.filter((x) => /^[A-Z ]{3,20}$/.test(x.innerText.trim())).map((x) => x.innerText.trim()))
        : [null];
      for (const sub of [...new Set(subs)]) {
        if (sub) { await p.locator('[role="tabpanel"][data-state="active"] button', { hasText: sub }).first().click().catch(() => {}); await settle(p); }
        const m = await measure(p);
        const name = `${race}_${session}_${tab}${sub ? "_" + sub : ""}`.replace(/[^\w-]+/g, "_");
        await p.screenshot({ path: `/tmp/ad/${name}.png`, fullPage: true }).catch(() => {});
        const ok = !m.loading && !m.empty.length && (m.marks > 10 || m.canvases > 0 || m.rows > 3 || m.chars > 800);
        log({ race, session, tab, sub, ...m, ok, shot: `${name}.png` });
      }
    }
  }
  const badApi = api.filter((a) => a.s >= 400 || a.proceed === false || a.rows === 0);
  log({ race, apiCalls: api.length, badApi, pageErrors: errs, ok: !badApi.length && !errs.length });
  await ctx.close();
}
await b.close();
const bad = out.filter((r) => !r.ok);
console.log(`SUMMARY ${out.length - bad.length}/${out.length} ok`);
