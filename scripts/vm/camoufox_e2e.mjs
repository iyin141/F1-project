// End-to-end pass over the app and the docs site with Camoufox (Firefox).
// Run inside the firecrawl camoufox-service container, which already has camoufox-js:
//   docker cp camoufox_e2e.mjs firecrawl-camoufox-service-1:/usr/src/app/
//   docker exec firecrawl-camoufox-service-1 node /usr/src/app/camoufox_e2e.mjs
import { Camoufox } from "camoufox-js";

const APP = process.env.APP || "https://app.f1controlroomdocs.com";
const DOCS = process.env.DOCS || "https://f1-control-room-docs-one.vercel.app";
const API = process.env.API || "https://api.f1controlroomdocs.com";
const PAGES = [
  "/", "/season/2026", "/season/2025", "/drivers?year=2026", "/drivers/year/2026", "/drivers/ANT", "/drivers/ANT/2026",
  "/driver-record", "/race/2026/22", "/race/2026/22/telemetry", "/race/2026/22/3d", "/race/2026/22/analysis",
  "/race/2026/22/classic", "/race/2025/5", "/race/2025/5/analysis", "/race/2019/5/analysis", "/chaos", "/chaos/model", "/stewards",
];
const BANNER = /being updated|changed how its data is authorized/i;
const ERR_TEXT = /(something went wrong|failed to (load|fetch)[^\n]{0,60}|error loading[^\n]{0,60}|unable to load[^\n]{0,60})/gi;
const PARAM = { year: "2026", round_number: "22", driver_code: "ANT", code: "ANT", driver: "ANT", driver1: "ANT", driver2: "RUS",
  drivers: "ANT,RUS", driver_a: "ANT", ref: "ANT", cmp: "RUS", driver_b: "RUS", include: "weather,pit_stops,incidents,positions,drs,track_status", lap: "10", lap1: "10", lap2: "10", session: "FP1", q: "Ant", name: "Antonelli", circuit: "Monaco" };
const results = [];
const results_push = results.push.bind(results);
results.push = (r) => { console.log(JSON.stringify(r)); return results_push(r); };

function watch(p) {
  const errs = [], bad = [];
  // Camoufox blocks web-font downloads (fingerprinting), so font load errors are the browser, not the site.
  p.on("console", (m) => m.type() === "error" && !/downloadable font/.test(m.text()) && errs.push(m.text().slice(0, 160)));
  p.on("pageerror", (e) => errs.push("pageerror: " + String(e).slice(0, 160)));
  p.on("response", (r) => { const u = r.url(); if (r.status() >= 400 && !/vercel|_next|favicon/.test(u)) bad.push(`${r.status()} ${u.replace(/https?:\/\/[^/]+/, "").slice(0, 110)}`); });
  return { errs, bad };
}
const idle = (p, t = 30000) => p.waitForLoadState("networkidle", { timeout: t }).catch(() => {});

async function appPage(b, path, width) {
  const ctx = await b.newContext({ viewport: { width, height: 900 }, locale: "en-US" });
  const p = await ctx.newPage();
  const { errs, bad } = watch(p);
  let status = 0;
  try { status = (await p.goto(APP + path, { waitUntil: "domcontentloaded", timeout: 60000 }))?.status() ?? 0; await idle(p, 45000); }
  catch (e) { errs.push("goto: " + e.message.slice(0, 120)); }
  const tabs = await p.locator('[role="tab"]').all();
  for (const tab of tabs.slice(0, 12)) { try { await tab.click({ timeout: 3000 }); await idle(p, 20000); } catch {} }
  if (path === "/stewards" && width > 800) {
    try {
      const box = p.locator("textarea, input[type=text]").first();
      await box.fill("How many engines may a driver use in a season under the 2026 sporting regulations?");
      await box.press("Enter").catch(() => {});
      await p.locator('button[type=submit], button:has-text("Ask")').first().click({ timeout: 3000 }).catch(() => {});
      await p.waitForFunction(() => /B8\.2\.2/i.test(document.body.innerText), null, { timeout: 150000 });
      const raw = await p.evaluate(() => (document.body.innerText.match(/\*\*/g) || []).length);
      if (raw) errs.push(`stewards answer shows ${raw} raw ** markers`);
    } catch (e) { errs.push("stewards answer: " + e.message.slice(0, 100)); }
  }
  const body = await p.locator("body").innerText().catch(() => "");
  if (BANNER.test(body)) errs.push("maintenance banner still shown");
  const errText = (body.match(ERR_TEXT) || []).slice(0, 3);
  if (path === "/" && width > 800) {
    // Collapsible sidebar: 240px full, 56px icon rail after the hamburger; content padding follows.
    const dims = () => p.locator("aside").first().evaluate((el) => ({
      w: Math.round(el.getBoundingClientRect().width),
      pad: Math.round(parseFloat(getComputedStyle(el.parentElement.querySelector("aside ~ div")).paddingLeft)),
    })).catch(() => ({ w: 0, pad: -1 }));
    const open = await dims();
    let closed = { w: 0, pad: -1 };
    try {
      await p.click('button[aria-label="Collapse sidebar"]', { timeout: 5000 });
      await p.waitForTimeout(600);
      closed = await dims();
      await p.click('button[aria-label="Expand sidebar"]', { timeout: 5000 });
    } catch (e) { errs.push("sidebar toggle: " + e.message.slice(0, 80)); }
    const sbOk = open.w === 240 && open.pad === 240 && closed.w === 56 && closed.pad === 56;
    if (!sbOk) errs.push(`sidebar open ${JSON.stringify(open)} closed ${JSON.stringify(closed)}`);
    results.push({ area: "app", what: `sidebar open ${open.w}px/pad ${open.pad}, collapsed ${closed.w}px/pad ${closed.pad}`, ok: sbOk });
  }
  const r = { area: `app ${width}px`, path, status, tabs: tabs.length, consoleErrors: errs, failedRequests: [...new Set(bad)], errorText: errText };
  r.ok = status === 200 && !errs.length && !r.failedRequests.length && !errText.length;
  results.push(r);
  await ctx.close();
}

async function appNav(b) {
  const ctx = await b.newContext({ viewport: { width: 1400, height: 900 }, locale: "en-US" });
  const p = await ctx.newPage();
  await p.goto(APP + "/", { waitUntil: "domcontentloaded", timeout: 60000 }); await idle(p);
  const links = await p.locator("aside nav a[href^='/']").evaluateAll((as) => as.map((a) => a.getAttribute("href")));
  for (const href of links) {
    try {
      await p.locator(`aside nav a[href='${href}']`).first().click({ timeout: 5000 });
      await p.waitForURL((u) => (u.pathname + u.search).startsWith(href.split("?")[0]), { timeout: 20000 });
      results.push({ area: "app nav", what: href, ok: true });
    } catch (e) { results.push({ area: "app nav", what: href, ok: false, error: e.message.slice(0, 100) }); }
  }
  const docs = await p.locator("aside a[target=_blank]").first().getAttribute("href").catch(() => null);
  results.push({ area: "app nav", what: `API DOCS link ${docs}`, ok: !!docs });
  // Icon rail: the same links still navigate when collapsed.
  try {
    await p.click('button[aria-label="Collapse sidebar"]', { timeout: 5000 });
    for (const href of links) {
      await p.locator(`aside nav a[href='${href}']`).first().click({ timeout: 5000 });
      await p.waitForURL((u) => (u.pathname + u.search).startsWith(href.split("?")[0]), { timeout: 20000 });
    }
    results.push({ area: "app nav", what: `collapsed rail: ${links.length} links navigate`, ok: true });
  } catch (e) { results.push({ area: "app nav", what: "collapsed rail", ok: false, error: e.message.slice(0, 100) }); }
  await ctx.close();
}

async function docsSite(b) {
  const ctx = await b.newContext({ viewport: { width: 1400, height: 900 }, locale: "en-US" });
  const p = await ctx.newPage();
  const { errs, bad } = watch(p);
  const status = (await p.goto(DOCS + "/", { waitUntil: "domcontentloaded", timeout: 60000 }))?.status() ?? 0; await idle(p);
  const intro = await p.locator("body").innerText();
  results.push({ area: "docs", what: "intro loads, no banner, lists chaos + stewards", status,
    ok: status === 200 && !BANNER.test(intro) && /\/api\/chaos\//.test(intro) && /\/api\/assistant\//.test(intro) });
  // Intro group rows and next-step cards each open a section.
  const rows = await p.locator("main button, button").filter({ hasText: /^\/api\// }).count();
  for (let i = 0; i < rows; i++) {
    const row = p.locator("button").filter({ hasText: /^\/api\// }).nth(i);
    const label = (await row.innerText()).split("\n")[0];
    await row.click(); await p.waitForTimeout(400);
    const h = await p.locator("h1").first().innerText().catch(() => "");
    results.push({ area: "docs intro row", what: `${label} -> ${h}`, ok: !/^Introduction$/.test(h) });
    await p.goto(DOCS + "/", { waitUntil: "domcontentloaded" }); await idle(p);
  }
  // Every nav section: expand collapsed groups, then fill each try-it form and send.
  for (const g of await p.locator("nav > div > button").all()) if (/›/.test(await g.innerText())) await g.click();
  const items = await p.locator("nav li button").allInnerTexts();
  for (const label of items) {
    const clicked = await p.evaluate((t) => { const el = [...document.querySelectorAll("nav li button")].find((x) => x.innerText.trim() === t); el?.scrollIntoView(); el?.click(); return !!el; }, label.trim());
    if (!clicked) { results.push({ area: "docs section", what: `${label}: nav button not found`, ok: false }); continue; }
    await p.waitForTimeout(500);
    const h = await p.locator("h1").first().innerText().catch(() => "");
    results.push({ area: "docs section", what: `${label} -> ${h}`, ok: !!h && !/didn.t load/i.test(h) });
    const sends = p.locator("button", { hasText: "Send →" });
    const n = await sends.count();
    for (let i = 0; i < n; i++) {
      const panel = sends.nth(i).locator("xpath=..");
      for (const inp of await panel.locator("label").all()) {  // path params, plus query params marked required
        const tag = await inp.locator("span").innerText();
        const ph = (await inp.locator("input").getAttribute("placeholder")) || "";
        const key = tag.replace(/^\?/, "");
        if (tag.startsWith("?") && !ph.endsWith("(required)")) continue;
        if (PARAM[key]) {
          const box = inp.locator("input");
          await box.scrollIntoViewIfNeeded().catch(() => {});
          await box.fill(PARAM[key], { force: true, timeout: 10000 })
            .catch((e) => results.push({ area: "docs try-it", what: `${label} #${i + 1}: fill ${tag} failed ${e.message.slice(0, 60)}`, ok: false }));
        }
        else results.push({ area: "docs try-it", what: `${label}: no test value for ${tag}`, ok: false });
      }
      const path = `${label} #${i + 1}`;
      await sends.nth(i).click({ timeout: 10000 }).catch(() => {});
      const chip = panel.locator("span", { hasText: /^\d{3} (OK|ERR)$/ });
      const got = await chip.first().innerText({ timeout: 90000 }).catch(() => "no response");
      results.push({ area: "docs try-it", what: `${label}: ${path.slice(0, 90)} -> ${got}`, ok: /OK$/.test(got) });
    }
  }
  results.push({ area: "docs", what: "console/network", ok: !errs.length && !bad.length, consoleErrors: errs, failedRequests: [...new Set(bad)] });
  for (const [what, url, re] of [["Swagger", `${API}/api/docs/`, /swagger|F1 Stats Dashboard API/i], ["ReDoc", `${API}/api/redoc/`, /F1 Stats Dashboard API/i]]) {
    const q = await ctx.newPage(); const w = watch(q);
    const s = (await q.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 }))?.status() ?? 0;
    await q.waitForTimeout(6000);
    const t = await q.locator("body").innerText().catch(() => "");
    results.push({ area: "api docs", what, status: s, ok: s === 200 && re.test(t) && !BANNER.test(t) && /stewards assistant/i.test(t) && !w.errs.some((e) => /import\.meta/.test(e)), consoleErrors: w.errs.slice(0, 3) });
  }
  await ctx.close();
}

const b = await Camoufox({ headless: true, geoip: false });
try {
  if (!process.env.ONLY_DOCS) { for (const w of [1400, 390]) for (const path of PAGES) await appPage(b, path, w); await appNav(b); }
  await docsSite(b);
} finally { await b.close(); }
const bad = results.filter((r) => r.ok === false);
console.log(`SUMMARY ${results.length - bad.length}/${results.length} ok`);
process.exit(bad.length ? 1 : 0);
