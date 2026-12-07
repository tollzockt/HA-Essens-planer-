#!/usr/bin/env node
/* Screenshots of the panel harness with Playwright (Chromium).
 *
 *   node dev/harness/shot.js --tab shopping --out /tmp/shopping.png
 *   node dev/harness/shot.js --device desktop --theme light --tab plan --do "text:Lasagne" --out plan.png
 *
 * Options
 *   --device phone|desktop   393x852 at 2x (default) or 1440x900 at 1x (with the sidebar)
 *   --theme dark|light       default dark
 *   --admin 0|1  --user <name>  --tab <tab>  --pref key=value (repeatable)
 *   --query key=value        another parameter of index.html (repeatable, e.g. stockask=0)
 *   --do <step> (repeatable, in order):
 *        click:<css>   text:<visible text>   fill:<css>=<value>   press:<key>
 *        wait:<ms>     scroll:<css>          eval:<js>            shot:<file>
 *   --out <file>             the final screenshot (none without it)
 *   --full                   the whole page instead of the viewport
 *   --scale <n>  --width <px>  --height <px>   override the device
 *   --quiet                  only problems are printed
 * CSS selectors reach into the panel's shadow root. Exit code 1 on console errors, page
 * errors or horizontal overflow; unmocked calls are listed as a note.
 *
 * As a module: const { open } = require("./shot.js");
 *   const h = await open({ device: "phone", tab: "plan" }); await h.page.click("…");
 *   await h.shot("x.png"); const report = await h.report(); await h.close(); */
"use strict";

const fs = require("fs");
const http = require("http");
const path = require("path");

const REPO = path.resolve(__dirname, "..", "..");
const DEVICES = {
  phone: { width: 393, height: 852, scale: 2, mobile: true },
  desktop: { width: 1440, height: 900, scale: 1, mobile: false },
};
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".json": "application/json", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp" };
const PLACEHOLDER = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 300 420'><rect width='300' height='420' fill='#cfd8dc'/><text x='150' y='215' font-family='sans-serif' font-size='22' text-anchor='middle' fill='#607d8b'>Bild</text></svg>";

/** A static server for the repository (modules do not load from file://). */
function serve() {
  const server = http.createServer((req, res) => {
    const file = path.normalize(path.join(REPO, decodeURIComponent(req.url.split("?")[0])));
    if (!file.startsWith(REPO) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
      res.writeHead(404);
      return res.end("not found");
    }
    res.writeHead(200, { "Content-Type": `${TYPES[path.extname(file)] || "application/octet-stream"}; charset=utf-8`, "Cache-Control": "no-store" });
    fs.createReadStream(file).pipe(res);
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server)));
}

async function open(options = {}) {
  if (!fs.existsSync(path.join(__dirname, "data.json"))) {
    throw new Error("dev/harness/data.json fehlt – zuerst erzeugen: python dev/harness/make_dump.py");
  }
  const { chromium } = require("playwright");
  const device = { ...DEVICES[options.device || "phone"] };
  if (options.width) device.width = Number(options.width);
  if (options.height) device.height = Number(options.height);
  if (options.scale) device.scale = Number(options.scale);
  const server = await serve();
  const browser = await chromium.launch();
  const context = await browser.newContext({
    viewport: { width: device.width, height: device.height },
    deviceScaleFactor: device.scale,
    isMobile: device.mobile,
    hasTouch: device.mobile,
    locale: "de-DE",
    timezoneId: "Europe/Berlin",
    colorScheme: options.theme === "light" ? "light" : "dark",
  });
  const page = await context.newPage();
  page.setDefaultTimeout(Number(options.timeout) || 8000);
  const errors = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(msg.text());
  });
  page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
  // nothing leaves the machine: pictures of other hosts become a grey placeholder
  await page.route(
    (url) => url.hostname !== "127.0.0.1",
    (route) => (route.request().resourceType() === "image" ? route.fulfill({ status: 200, contentType: "image/svg+xml", body: PLACEHOLDER }) : route.fulfill({ status: 204, body: "" }))
  );
  const query = new URLSearchParams({ theme: options.theme === "light" ? "light" : "dark", admin: String(options.admin ?? 1) === "0" ? "0" : "1" });
  if (options.user) query.set("user", options.user);
  if (options.tab) query.set("tab", options.tab);
  if (options.sidebar ?? !device.mobile) query.set("sidebar", "1");
  for (const pref of [].concat(options.pref || [])) {
    const [key, ...value] = String(pref).split("=");
    query.set(`pref.${key}`, value.join("="));
  }
  for (const extra of [].concat(options.query || [])) {
    const [key, ...value] = String(extra).split("=");
    query.set(key, value.join("="));
  }
  await page.goto(`http://127.0.0.1:${server.address().port}/dev/harness/index.html?${query}`);
  await page.waitForFunction(() => window.harness?.ready && window.harness.panel?._data, null, { timeout: 15000 });
  await page.waitForTimeout(options.settle ?? 500);

  const handle = {
    page,
    errors,
    async shot(file, full = false) {
      fs.mkdirSync(path.dirname(path.resolve(file)), { recursive: true });
      await page.screenshot({ path: file, fullPage: full });
      return file;
    },
    /** One step of --do. */
    async step(step) {
      const at = step.indexOf(":");
      const kind = at < 0 ? step : step.slice(0, at);
      const arg = at < 0 ? "" : step.slice(at + 1);
      if (kind === "click") await page.locator(arg).first().click();
      else if (kind === "text") await page.getByText(arg, { exact: false }).first().click();
      else if (kind === "fill") {
        const eq = arg.indexOf("=");
        await page.locator(arg.slice(0, eq)).first().fill(arg.slice(eq + 1));
      } else if (kind === "press") await page.keyboard.press(arg);
      else if (kind === "wait") await page.waitForTimeout(Number(arg) || 300);
      else if (kind === "scroll") await page.locator(arg).first().scrollIntoViewIfNeeded();
      else if (kind === "eval") await page.evaluate(arg);
      else if (kind === "shot") await handle.shot(arg);
      else throw new Error(`unknown step: ${step}`);
      if (kind !== "wait" && kind !== "shot") await page.waitForTimeout(350);
    },
    /** {errors, unmocked, overflow: [{what, right}], toasts, width} */
    async report() {
      const found = await page.evaluate(() => {
        const width = document.documentElement.clientWidth;
        const overflow = [];
        if (document.documentElement.scrollWidth > width + 1) overflow.push({ what: "page", right: document.documentElement.scrollWidth });
        const scrolls = (el) => {
          for (let p = el.parentElement || el.getRootNode().host; p; p = p.parentElement || p.getRootNode().host) {
            const style = getComputedStyle(p);
            if (/(auto|scroll|hidden|clip)/.test(style.overflowX)) return true;
          }
          return false;
        };
        const walk = (root) => {
          for (const el of root.querySelectorAll("*")) {
            if (el.shadowRoot) walk(el.shadowRoot);
            const rect = el.getBoundingClientRect();
            if (!rect.width || !rect.height || rect.right <= width + 1 || rect.left >= width) continue;
            if (getComputedStyle(el).visibility === "hidden" || scrolls(el)) continue;
            if (overflow.length < 8) overflow.push({ what: `${el.tagName.toLowerCase()}.${String(el.className?.baseVal ?? el.className).split(" ").join(".")} "${(el.textContent || "").trim().slice(0, 40)}"`, right: Math.round(rect.right) });
          }
        };
        walk(document);
        return { width, overflow, unmocked: [...new Set(window.harness.unmocked)], toasts: window.harness.toasts };
      });
      return { errors: [...errors], ...found };
    },
    async close() {
      await browser.close();
      server.close();
    },
  };
  return handle;
}

function parseArgs(argv) {
  const options = { do: [], pref: [], query: [] };
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i].replace(/^--/, "");
    if (key === "full" || key === "quiet") options[key] = true;
    else if (key === "do" || key === "pref" || key === "query") options[key].push(argv[(i += 1)]);
    else options[key] = argv[(i += 1)];
  }
  return options;
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  const handle = await open(options);
  let failed = false;
  try {
    for (const step of options.do) await handle.step(step);
    if (options.out) {
      await handle.shot(options.out, Boolean(options.full));
      if (!options.quiet) console.log(`Screenshot: ${path.resolve(options.out)}`);
    }
    const report = await handle.report();
    if (report.unmocked.length && !options.quiet) console.log(`Hinweis – nicht gemockt: ${report.unmocked.join(", ")}`);
    if (report.errors.length) console.log(`Konsolenfehler:\n  ${report.errors.join("\n  ")}`);
    if (report.overflow.length) console.log(`Horizontaler Überlauf (Breite ${report.width}px):\n  ${report.overflow.map((o) => `${o.what} → ${o.right}px`).join("\n  ")}`);
    failed = Boolean(report.errors.length || report.overflow.length);
    if (!failed && !options.quiet) console.log("Keine Konsolenfehler, kein horizontaler Überlauf.");
  } finally {
    await handle.close();
  }
  process.exit(failed ? 1 : 0);
}

module.exports = { open, DEVICES };

if (require.main === module) {
  main().catch((err) => {
    console.error(err.message || err);
    process.exit(2);
  });
}
