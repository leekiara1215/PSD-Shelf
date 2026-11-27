"use strict";

// Run against a fresh server and a folder containing one generated stress fixture.
const { execFile } = require("node:child_process");
const { promisify } = require("node:util");
const path = require("node:path");
const { chromium } = require("playwright-core");
const exec = promisify(execFile);

function frameSummary(frames) {
  const sorted = [...frames].sort((a, b) => a - b);
  const percentile = p => Number(sorted[Math.ceil(sorted.length * p) - 1].toFixed(2));
  return {
    frames: frames.length, medianMs: percentile(0.5), p95Ms: percentile(0.95),
    maxMs: percentile(1), over33ms: frames.filter(frame => frame > 33.4).length,
  };
}

async function measure(page, action) {
  await page.evaluate(() => {
    window.frameIntervals = [];
    let previous;
    function tick(now) {
      if (previous !== undefined) window.frameIntervals.push(now - previous);
      previous = now;
      window.frameRequest = requestAnimationFrame(tick);
    }
    window.frameRequest = requestAnimationFrame(tick);
  });
  await action();
  const frames = await page.evaluate(() => {
    cancelAnimationFrame(window.frameRequest);
    return window.frameIntervals;
  });
  return frameSummary(frames);
}

async function rendererRss(session) {
  const { processInfo } = await session.send("SystemInfo.getProcessInfo");
  const pids = processInfo.filter(process => process.type === "renderer").map(process => process.id);
  if (!pids.length) return 0;
  const { stdout } = await exec("ps", ["-o", "rss=", "-p", pids.join(",")]);
  return stdout.trim().split(/\s+/).map(Number).reduce((total, rss) => total + rss, 0) * 1024;
}

async function main() {
  const [, , url, folder] = process.argv;
  if (!url || !folder) throw new Error("Usage: node scripts/benchmark.cjs URL FIXTURE_FOLDER");
  const executablePath = process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
  const browser = await chromium.launch({ executablePath, headless: true });
  let sampling;
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
    const cdp = await browser.newBrowserCDPSession();
    const errors = [];
    const tileResponses = new Map();
    page.on("pageerror", error => errors.push(error.message));
    page.on("response", response => {
      const route = new URL(response.url()).pathname;
      if (route.startsWith("/tile/")) tileResponses.set(route, response.status());
    });
    await page.goto(url);
    await page.waitForFunction(() => typeof viewer !== "undefined");
    const rendererBaselineRss = await rendererRss(cdp);
    let rendererPeakRss = rendererBaselineRss;
    sampling = setInterval(() => {
      rendererRss(cdp).then(rss => { rendererPeakRss = Math.max(rendererPeakRss, rss); }).catch(() => {});
    }, 200);
    await page.locator("#folder").fill(path.resolve(folder));
    await page.evaluate(() => { window.selectionStarted = performance.now(); });
    await page.locator("#folder").press("Enter");
    await page.waitForFunction(() => boards.length === 2 && boards.every(board => board.overviewAt !== null),
      null, { timeout: 120000 });
    const startup = await page.evaluate(() => ({
      id: documents[0].id,
      firstTileMs: Math.min(...boards.map(board => board.firstTileAt)) - window.selectionStarted,
      overviewMs: Math.max(...boards.map(board => board.overviewAt)) - window.selectionStarted,
      sourceBytes: documents[0].size,
      ...documents[0].status,
    }));
    const stage = await page.locator("#stage").boundingBox();
    const center = { x: stage.x + stage.width * 0.34, y: stage.y + stage.height * 0.48 };
    await page.mouse.move(center.x, center.y);
    const zoomBefore = await page.evaluate(() => viewer.viewport.getZoom(true));
    const overviewZoom = await measure(page, async () => {
      await page.keyboard.down("Alt");
      try {
        for (let i = 0; i < 16; i += 1) {
          await page.mouse.wheel(0, i < 9 ? -115 : 115);
          await page.waitForTimeout(43);
        }
      } finally {
        await page.keyboard.up("Alt");
      }
      await page.waitForTimeout(220);
    });
    const zoomAfter = await page.evaluate(() => viewer.viewport.getZoom(true));
    if (Math.abs(zoomAfter - zoomBefore) < zoomBefore * 0.01) throw new Error("Zoom did not change the view");
    await page.locator("#zoom-number").click();
    await page.waitForFunction(() => boards.some(board => board.item?.lastDrawn.some(
      tile => tile.level === board.item.source.maxLevel,
    )), null, { timeout: 30000 });
    const panBefore = await page.evaluate(() => viewer.viewport.getCenter(true).x);
    const nativePan = await measure(page, async () => {
      await page.mouse.move(center.x, center.y);
      await page.mouse.down();
      await page.mouse.move(center.x - 320, center.y + 110, { steps: 36 });
      await page.mouse.up();
      await page.waitForTimeout(260);
    });
    const panAfter = await page.evaluate(() => viewer.viewport.getCenter(true).x);
    if (Math.abs(panAfter - panBefore) < 0.05) throw new Error("Drag did not pan the view");
    const { id, ...firstPreview } = startup;
    const currentTiles = [...tileResponses].filter(([route]) => route.startsWith(`/tile/${id}/`));
    for (const [route, status] of currentTiles) {
      if (status !== 200 && status !== 304) errors.push(`${status} ${route}`);
    }
    if (errors.length) throw new Error(errors.join("\n"));
    clearInterval(sampling);
    const server = await (await fetch(new URL("/api/metrics", url))).json();
    const renderer = { rendererBaselineRss, rendererPeakRss, sampleIntervalMs: 200 };
    console.log(JSON.stringify({ startup: firstPreview, server, renderer, overviewZoom, nativePan, tilesLoaded: currentTiles.length }, null, 2));
  } finally {
    clearInterval(sampling);
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
