// Screenshots of the given pages at 1440 and 390 px, dark and light. Run in the camoufox-service container:
//   docker exec -e APP=http://172.17.0.1:3999 -e PAGES=/,/season/2026 firecrawl-camoufox-service-1 node shots.mjs   (files in /tmp/shots)
import { Camoufox } from "camoufox-js";
import { mkdirSync } from "node:fs";

const APP = process.env.APP || "https://app.f1controlroomdocs.com";
const PAGES = (process.env.PAGES || "/").split(",");
const WIDTHS = (process.env.WIDTHS || "1440,390").split(",").map(Number);
const THEMES = (process.env.THEMES || "dark,light").split(",");
const WAIT = Number(process.env.WAIT || 6000);
mkdirSync("/tmp/shots", { recursive: true });

const b = await Camoufox({ headless: true, geoip: false });
for (const theme of THEMES) for (const w of WIDTHS) {
  const ctx = await b.newContext({ viewport: { width: w, height: w > 800 ? 1000 : 844 }, locale: "en-US" });
  await ctx.addInitScript((t) => { try { localStorage.setItem("theme", t); } catch {} }, theme);
  const p = await ctx.newPage();
  const errs = [];
  p.on("pageerror", (e) => errs.push(String(e).slice(0, 160)));
  for (const path of PAGES) {
    const name = `${theme}_${w}_${path.replace(/[^\w]+/g, "_") || "home"}`;
    try {
      await p.goto(APP + path, { waitUntil: "domcontentloaded", timeout: 90000 });
      await p.waitForTimeout(WAIT);
      const overflow = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      await p.screenshot({ path: `/tmp/shots/${name}.jpg`, type: "jpeg", quality: 55, fullPage: process.env.FULL === "1" });
      console.log(JSON.stringify({ name, overflow, errs: errs.splice(0) }));
    } catch (e) { console.log(JSON.stringify({ name, error: String(e).slice(0, 200) })); }
  }
  await ctx.close();
}
await b.close();
