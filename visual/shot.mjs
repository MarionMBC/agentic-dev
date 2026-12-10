#!/usr/bin/env node
// Visual QA capture: screenshots (desktop + mobile) + console errors + failed requests.
// Usage: node shot.mjs --url http://localhost:5173 --out <dir> --label after [--paths /,/login] [--wait 1500]
//        [--viewports desktop,mobile] [--full] [--selector "#main"] [--headed]
import { chromium, devices } from 'playwright';
import fs from 'node:fs';
import path from 'node:path';

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, arr) => {
    if (a.startsWith('--')) acc.push([a.slice(2), arr[i + 1] && !arr[i + 1].startsWith('--') ? arr[i + 1] : true]);
    return acc;
  }, []),
);
if (!args.url || !args.out) {
  console.error('uso: shot.mjs --url URL --out DIR [--label after] [--paths /,/x] [--viewports desktop,mobile]');
  process.exit(2);
}
const VIEWPORTS = {
  desktop: { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 },
  tablet: { ...devices['iPad (gen 7)'] },
  mobile: { ...devices['Pixel 7'] },
};
const label = String(args.label || 'after').replace(/[^\w-]/g, '_');
const paths = String(args.paths || '/').split(',').map((p) => p.trim()).filter(Boolean);
const vps = String(args.viewports || 'desktop,mobile').split(',');
const wait = Number(args.wait || 1200);
fs.mkdirSync(args.out, { recursive: true });

const redact = (s) =>
  String(s).replace(/([?&](?:token|key|apikey|api_key|access_token|auth|signature|sig|code)=)[^&#\s]+/gi, '$1***');

const browser = await chromium.launch({ headless: !args.headed });
const report = { url: args.url, label, at: new Date().toISOString(), pages: [] };
let failures = 0;

for (const vpName of vps) {
  const ctx = await browser.newContext({ ...VIEWPORTS[vpName], ignoreHTTPSErrors: true });
  for (const p of paths) {
    const page = await ctx.newPage();
    const entry = { viewport: vpName, path: p, console: [], pageErrors: [], failedRequests: [], httpErrors: [] };
    page.on('console', (m) => ['error', 'warning'].includes(m.type()) && entry.console.push({ type: m.type(), text: redact(m.text()).slice(0, 500) }));
    page.on('pageerror', (e) => entry.pageErrors.push(redact(e.message).slice(0, 500)));
    page.on('requestfailed', (r) => entry.failedRequests.push({ url: redact(r.url()), error: r.failure()?.errorText }));
    page.on('response', (r) => r.status() >= 400 && entry.httpErrors.push({ url: redact(r.url()), status: r.status() }));
    const target = new URL(p, args.url).toString();
    try {
      const resp = await page.goto(target, { waitUntil: 'networkidle', timeout: 45000 });
      entry.status = resp?.status() ?? null;
    } catch (e) {
      entry.navigationError = e.message.split('\n')[0];
    }
    await page.waitForTimeout(wait);
    // horizontal overflow = classic responsive bug
    entry.horizontalOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1).catch(() => null);
    entry.title = await page.title().catch(() => '');
    const file = `${label}-${vpName}-${(p.replace(/[^\w]+/g, '_').replace(/^_|_$/g, '') || 'root')}.png`;
    const target_el = args.selector ? page.locator(String(args.selector)).first() : page;
    try {
      await target_el.screenshot({ path: path.join(args.out, file), fullPage: !args.selector && !!args.full });
      entry.screenshot = file;
    } catch (e) {
      entry.screenshotError = e.message.split('\n')[0];
    }
    entry.ok = !entry.navigationError && !entry.pageErrors.length && entry.console.every((c) => c.type !== 'error')
      && !entry.httpErrors.some((h) => h.status >= 500) && entry.horizontalOverflow !== true;
    if (!entry.ok) failures++;
    report.pages.push(entry);
    await page.close();
  }
  await ctx.close();
}
await browser.close();
report.ok = failures === 0;
fs.writeFileSync(path.join(args.out, `${label}-visual-report.json`), JSON.stringify(report, null, 2));
console.log(JSON.stringify({ ok: report.ok, pages: report.pages.map((e) => ({ vp: e.viewport, path: e.path, ok: e.ok, shot: e.screenshot, consoleErrors: e.console.filter((c) => c.type === 'error').length, pageErrors: e.pageErrors.length, httpErrors: e.httpErrors.length, overflow: e.horizontalOverflow, navErr: e.navigationError })) }));
process.exit(report.ok ? 0 : 1);
