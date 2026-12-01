// Visit every app page, click every tab, record console errors, failed API calls and visible error text.
const { chromium } = require("playwright");
const BASE = process.env.BASE || "https://app.f1controlroomdocs.com";
const PAGES = [
  "/", "/season/2026", "/season/2025", "/drivers?year=2026", "/drivers/year/2026", "/drivers/ANT", "/drivers/ANT/2026",
  "/driver-record", "/race/2026/22", "/race/2026/22/telemetry", "/race/2026/22/3d", "/race/2026/22/analysis",
  "/race/2026/22/classic", "/race/2025/5", "/race/2025/5/analysis", "/race/2019/5/analysis", "/chaos", "/chaos/model", "/stewards",
];
(async () => {
  const b = await chromium.launch();
  const out = [];
  for (const path of PAGES) {
    const ctx = await b.newContext({ viewport: { width: 1400, height: 900 }, locale: "en-US" });
    const p = await ctx.newPage();
    const errs = [], bad = [];
    p.on("console", (m) => m.type() === "error" && errs.push(m.text().slice(0, 160)));
    p.on("pageerror", (e) => errs.push("pageerror: " + String(e).slice(0, 160)));
    p.on("response", (r) => { const u = r.url(); if (r.status() >= 400 && !u.includes("vercel") && !u.includes("_next")) bad.push(`${r.status()} ${u.replace(/https?:\/\/[^/]+/, "").slice(0, 110)}`); });
    const t = Date.now();
    let status = 0;
    try { status = (await p.goto(BASE + path, { waitUntil: "domcontentloaded", timeout: 60000 }))?.status() ?? 0;
      await p.waitForLoadState("networkidle", { timeout: 45000 }).catch(() => {}); } catch (e) { errs.push("goto: " + e.message.slice(0, 120)); }
    const tabs = await p.locator('[role="tab"]').all();
    for (const tab of tabs.slice(0, 12)) { try { await tab.click({ timeout: 3000 }); await p.waitForLoadState("networkidle", { timeout: 20000 }).catch(() => {}); } catch {} }
    if (path === "/stewards") {
      try {
        const box = p.locator("textarea, input[type=text]").first();
        await box.fill("How many engines may a driver use in a season under the 2026 sporting regulations?");
        await box.press("Enter").catch(() => {});
        await p.locator('button[type=submit], button:has-text("Ask")').first().click({ timeout: 3000 }).catch(() => {});
        await p.waitForFunction(() => /B8\.2\.2|engines/i.test(document.body.innerText.split("How many engines").slice(-1)[0] || ""), null, { timeout: 120000 });
        errs.length === 0 && 0;
      } catch (e) { errs.push("stewards answer: " + e.message.slice(0, 100)); }
    }
    const body = await p.locator("body").innerText().catch(() => "");
    const errText = (body.match(/(something went wrong|failed to (load|fetch)[^\n]{0,60}|error loading[^\n]{0,60}|unable to load[^\n]{0,60}|no data available[^\n]{0,40})/gi) || []).slice(0, 3);
    const shot = "/out/sweep" + path.replace(/[/?=]/g, "_") + ".png";
    await p.screenshot({ path: shot, fullPage: false });
    out.push({ path, status, secs: ((Date.now() - t) / 1000).toFixed(1), tabs: tabs.length, consoleErrors: errs, failedRequests: [...new Set(bad)], errorText: errText });
    console.log(JSON.stringify(out[out.length - 1]));
    await ctx.close();
  }
  await b.close();
})();
