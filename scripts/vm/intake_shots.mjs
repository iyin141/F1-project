// Portfolio intake screenshots: full-page JPEGs at 1440 (desktop) and 390 (mobile), named per Portfolio/docs/SCREENSHOTS.md.
// Uses camoufox-js directly in the local Firecrawl camoufox-service container, because Firecrawl's own scrape ignores the
// viewport width (390 px captures come out blank). Run:
//   docker exec -w /usr/src/app firecrawl-camoufox-service-1 node intake_shots.mjs   (files in /tmp/intake)
import { Camoufox } from "camoufox-js";
import { mkdirSync, statSync } from "node:fs";

const APP = process.env.APP || "https://app.f1controlroomdocs.com";
const DOCS = process.env.DOCS || "https://f1-control-room-docs-one.vercel.app";
const ONLY = process.env.ONLY ? process.env.ONLY.split(",") : null;
const PAGES = [
  ["01-season-hub", APP + "/season/2025"],
  ["02-race-hub", APP + "/race/2024/8"],
  ["03-telemetry-lab", APP + "/race/2024/8/telemetry?drivers=VER,NOR&lap=fastest"],
  ["04-drivers-list", APP + "/drivers?year=2025"],
  ["05-driver-profile", APP + "/drivers/NOR/2025"],
  ["06-ask-the-stewards", APP + "/stewards"],
  ["07-3d-replay", APP + "/race/2024/8/3d"],
  ["08-chaos", APP + "/chaos"],
  ["09-docs-home", DOCS + "/"],
].filter(([n]) => !ONLY || ONLY.some((o) => n.includes(o)));
const OUT = "/tmp/intake";
mkdirSync(OUT, { recursive: true });

const b = await Camoufox({ headless: true, geoip: false });
for (const [w, tag] of [[1440, "desktop"], [390, "mobile"]]) {
  const ctx = await b.newContext({ viewport: { width: w, height: w > 800 ? 1000 : 844 }, locale: "en-US" });
  const p = await ctx.newPage();
  for (const [name, url] of PAGES) {
    const file = `${OUT}/${name}-${tag}.jpg`;
    for (let attempt = 1; attempt <= 2; attempt++) {
      try {
        await p.goto(url, { waitUntil: "domcontentloaded", timeout: 90000 });
        await p.waitForTimeout(Number(process.env.WAIT || 15000));
        // The VM browser reports 4 cores, which the 3D page treats as low-power; on desktop, turn the 3D view on.
        if (name.includes("3d-replay") && w > 800) {
          await p.getByRole("button", { name: "Load the 3D view anyway" }).click({ timeout: 5000 }).catch(() => {});
          await p.waitForTimeout(25000);
        }
        const chars = await p.evaluate(() => document.body.innerText.trim().length);
        let q = 72;
        await p.screenshot({ path: file, type: "jpeg", quality: q, fullPage: true });
        while (statSync(file).size > 400_000 && q > 30) { q -= 12; await p.screenshot({ path: file, type: "jpeg", quality: q, fullPage: true }); }
        console.log(JSON.stringify({ file: file.split("/").pop(), kb: Math.round(statSync(file).size / 1024), q, chars, attempt }));
        if (chars > 50) break; // retry once if the page came back blank
      } catch (e) { console.log(JSON.stringify({ file, attempt, error: String(e).slice(0, 160) })); }
    }
  }
  await ctx.close();
}
await b.close();
