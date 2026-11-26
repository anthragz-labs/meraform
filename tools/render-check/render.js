// Render a mermaid file in headless Chromium with the real mermaid library.
//
//   npm install && npx playwright install chromium    (once)
//   node render.js diagram.mmd [out.png]
//
// Prints {"ok":true,"w":..,"h":..,"groups":..,"overlaps":..} and exits 0, or the
// mermaid error and exits 1. "overlaps" counts pairs of groups that intersect
// without one containing the other (a layout quality signal).
// MERMAID_JS=/path/to/mermaid.min.js tests a specific mermaid build (e.g. an older one).
const { chromium } = require('playwright-core');
const fs = require('fs');
const path = require('path');

function chromePath() {
  if (process.env.CHROME) return process.env.CHROME;
  const root = path.join(process.env.HOME || '', '.cache', 'ms-playwright');
  const dir = fs.existsSync(root) && fs.readdirSync(root).find((d) => /^chromium-\d+$/.test(d));
  if (!dir) throw new Error('no chromium found: run `npx playwright install chromium` or set CHROME');
  return path.join(root, dir, 'chrome-linux64', 'chrome');
}

(async () => {
  const [file, png] = process.argv.slice(2);
  if (!file) { console.error('usage: node render.js diagram.mmd [out.png]'); process.exit(2); }
  let src = fs.readFileSync(file, 'utf8');
  const fence = src.match(/```mermaid\n([\s\S]*?)```/); // accept --markdown output too
  if (fence) src = fence[1];
  const browser = await chromium.launch({ executablePath: chromePath() });
  const page = await browser.newPage({ viewport: { width: 1800, height: 1200 } });
  await page.setContent('<html><body><div id="o"></div></body></html>');
  await page.addScriptTag({ path: process.env.MERMAID_JS || require.resolve('mermaid/dist/mermaid.min.js') });
  const res = await page.evaluate(async (src) => {
    mermaid.initialize({ startOnLoad: false });
    try {
      const { svg } = await mermaid.render('g', src);
      document.getElementById('o').innerHTML = svg;
      const b = document.querySelector('#o svg').getBBox();
      const rects = [...document.querySelectorAll('#o svg rect[id^="g-group-"]')].map((r) => r.getBBox());
      const eps = 1;
      const inside = (a, c) => a.x >= c.x - eps && a.y >= c.y - eps &&
        a.x + a.width <= c.x + c.width + eps && a.y + a.height <= c.y + c.height + eps;
      let overlaps = 0;
      for (let i = 0; i < rects.length; i++) for (let j = i + 1; j < rects.length; j++) {
        const a = rects[i], c = rects[j];
        const hit = a.x < c.x + c.width && c.x < a.x + a.width && a.y < c.y + c.height && c.y < a.y + a.height;
        if (hit && !inside(a, c) && !inside(c, a)) overlaps++;
      }
      return { ok: true, w: Math.round(b.width), h: Math.round(b.height), groups: rects.length, overlaps };
    } catch (e) {
      return { ok: false, err: String((e && e.message) || e) };
    }
  }, src);
  console.log(JSON.stringify(res));
  if (res.ok && png) await (await page.$('#o svg')).screenshot({ path: png });
  await browser.close();
  process.exit(res.ok ? 0 : 1);
})();
