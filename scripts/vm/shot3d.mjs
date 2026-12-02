// 3D replay for the portfolio: Playwright Chromium renders WebGL on the CPU (SwiftShader), which Camoufox on the VM cannot.
import { chromium } from "playwright";
const b = await chromium.launch({ args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-dev-shm-usage"] });
const p = await b.newPage({ viewport: { width: 1440, height: 1000 } });
await p.goto("https://app.f1controlroomdocs.com/race/2024/8/3d", { waitUntil: "domcontentloaded", timeout: 90000 });
await p.waitForTimeout(10000);
await p.getByRole("button", { name: "Load the 3D view anyway" }).click({ timeout: 5000 }).catch(() => {});
await p.waitForTimeout(25000);
const canvas = await p.locator("canvas").count();
await p.screenshot({ path: "/w/07-3d-replay-desktop.jpg", type: "jpeg", quality: 72, fullPage: true });
console.log("canvas", canvas, (await p.evaluate(() => document.body.innerText)).slice(0, 120).replace(/\n/g, " | "));
await b.close();
