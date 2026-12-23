#!/usr/bin/env node
// Contract verification: renders every screen of visual-spec.json and compares it with what was asked for.
// Usage: node verify.mjs <job.json>   job = {url, contract, taskDir, root, out, result}
// Writes `result` (JSON). Exit 0 = everything holds, 1 = something does not, 2 = could not run.
import { chromium, devices } from 'playwright';
import { PNG } from 'pngjs';
import pixelmatch from 'pixelmatch';
import fs from 'node:fs';
import path from 'node:path';
import { auditPage } from './audit.mjs';

const job = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const { contract, taskDir, root, out } = job;
const VIEWPORTS = {
  desktop: { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 },
  tablet: { ...devices['iPad (gen 7)'] },
  mobile: { ...devices['Pixel 7'] },
};
for (const [name, v] of Object.entries(contract.viewport_sizes || {})) {
  VIEWPORTS[name] = { viewport: { width: v.width, height: v.height }, deviceScaleFactor: v.scale || 1, isMobile: !!v.mobile, hasTouch: !!v.mobile };
}
const POLL = 5000;
const redact = (s) => String(s).replace(/([?&][\w.-]*(?:token|key|auth|signature|sig|code|secret|password|credential)[\w.-]*=)[^&#\s»]+/gi, '$1***');
// values typed from environment variables never reach the evidence, wherever the page echoes them
const secrets = [...(contract.setup || []), ...contract.screens.flatMap((s) => s.steps || [])]
  .map((s) => s.fill?.env && process.env[s.fill.env]).filter((x) => x && x.length > 2)
  .flatMap((x) => [x, x.trim(), x.replace(/\s+/g, ' '), encodeURIComponent(x), encodeURIComponent(x).replace(/%20/g, '+')])
  .sort((p, q) => q.length - p.length);
const clean = (t) => secrets.reduce((acc, x) => acc.split(x).join('***'), redact(t)); // always before cutting the text
const scrub = (v) => {
  if (typeof v === 'string') return clean(v);
  if (Array.isArray(v)) return v.map(scrub);
  return v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, scrub(x)])) : v;
};
const audit = async (page, opts) => (await page.evaluate(auditPage, opts)).map((x) => ({
  ...x, detail: x.detail.replace(/\u0002(\d+)\u0003([^\u0004]*)\u0004/g, (_, n, t) => clean(t).slice(0, Number(n))),
}));
const first = (e) => clean(e.message.split('\n')[0]).slice(0, 300);
const slug = (s) => String(s).replace(/[^\w-]+/g, '_');

async function settle(page) {
  await page.waitForLoadState('networkidle', { timeout: 10000 }).catch(() => {});
  await page.evaluate(async () => {
    await document.fonts.ready;
    const h = document.documentElement.scrollHeight; // trigger lazy images
    for (let y = 0; y < Math.min(h, 20000); y += innerHeight) { scrollTo(0, y); await new Promise((r) => setTimeout(r, 40)); }
    scrollTo(0, 0);
    await Promise.race([
      Promise.all([...document.images].filter((i) => !i.complete).map((i) => new Promise((r) => { i.onload = i.onerror = r; }))),
      new Promise((r) => setTimeout(r, 5000)),
    ]);
  });
}

async function step(page, s) {
  const [op] = Object.keys(s);
  const v = s[op];
  if (op === 'goto') return page.goto(new URL(v, job.url).toString(), { waitUntil: 'load', timeout: 45000 });
  if (op === 'click') return page.locator(v).click({ timeout: 10000 });
  if (op === 'hover') return page.locator(v).hover({ timeout: 10000 });
  if (op === 'check') return page.locator(v).check({ timeout: 10000 });
  if (op === 'wait_for') return page.locator(v).first().waitFor({ state: 'visible', timeout: 15000 });
  if (op === 'wait_url') return page.waitForURL((u) => u.pathname === v, { timeout: 15000 });
  if (op === 'press') return page.locator(v.selector).press(v.key, { timeout: 10000 });
  if (op === 'select') return page.locator(v.selector).selectOption(v.value, { timeout: 10000 });
  if (op === 'fill') {
    if (v.env && !process.env[v.env]) throw new Error(`falta la variable de entorno ${v.env}`);
    return page.locator(v.selector).fill(v.env ? process.env[v.env] : String(v.value), { timeout: 10000 });
  }
  throw new Error(`paso desconocido: ${op}`);
}

const norm = (s) => String(s ?? '').replace(/\s+/g, ' ').trim();
const one = async (page, selector) => {
  const n = await page.locator(selector).count();
  if (n !== 1) throw new Error(`«${selector}» encuentra ${n} elementos, se espera exactamente 1`);
  return page.locator(selector);
};

// each returns null when it holds, or the reason it does not
const CHECKS = {
  visible: async (page, v) => {
    const loc = page.locator(v).first();
    if (!(await loc.count())) return `«${v}» no existe`;
    if (!(await loc.isVisible())) return `«${v}» existe pero no se ve`;
    await loc.scrollIntoViewIfNeeded({ timeout: 2000 }).catch(() => {});
    return loc.evaluate((el, name) => {
      let o = 1;
      for (let e = el; e; e = e.parentElement) o *= Number(getComputedStyle(e).opacity);
      if (o < 0.1) return `«${name}» es transparente (opacidad ${o.toFixed(2)})`;
      const r = el.getBoundingClientRect();
      const l = Math.max(0, r.left); // middle of the part on screen: the element may be taller than the screen
      const t = Math.max(0, r.top);
      const x = (l + Math.min(innerWidth, r.right)) / 2;
      const y = (t + Math.min(innerHeight, r.bottom)) / 2;
      if (r.right <= 0 || r.bottom <= 0 || l >= innerWidth || t >= innerHeight) return `«${name}» queda fuera de la pantalla`;
      if (getComputedStyle(el).pointerEvents === 'none') return null;
      const top = document.elementFromPoint(x, y);
      return !top || top === el || el.contains(top) || top.contains(el) ? null : `«${name}» está tapado por <${top.tagName.toLowerCase()} class="${top.className}">`;
    }, v);
  },
  hidden: async (page, v) => ((await page.locator(v).filter({ visible: true }).count()) ? `«${v}» se ve y no debería` : null),
  text: async (page, v) => {
    const got = norm(await (await one(page, v.selector)).innerText());
    const say = clean(got).slice(0, 160);
    if (v.equals !== undefined) return got === norm(v.equals) ? null : `«${v.selector}» dice «${say}», se espera «${v.equals}»`;
    return got.includes(norm(v.contains)) ? null : `«${v.selector}» dice «${say}», no contiene «${v.contains}»`;
  },
  value: async (page, v) => {
    const got = await (await one(page, v.selector)).inputValue();
    return got === String(v.equals) ? null : `«${v.selector}» tiene «${got}», se espera «${v.equals}»`;
  },
  count: async (page, v) => {
    const n = await page.locator(v.selector).filter({ visible: true }).count();
    return n === v.equals ? null : `«${v.selector}»: ${n} visibles, se esperan ${v.equals}`;
  },
  css: async (page, v) => {
    // the expected value goes through the browser too, so "#0a7" and "rgb(0, 170, 119)" are the same
    const [got, want] = await (await one(page, v.selector)).evaluate((el, q) => {
      const probe = document.createElement('div');
      probe.style.setProperty(q.property, q.equals);
      const accepted = probe.style.getPropertyValue(q.property) !== '';
      el.parentElement.appendChild(probe);
      const w = accepted ? getComputedStyle(probe).getPropertyValue(q.property) : null;
      probe.remove();
      return [getComputedStyle(el).getPropertyValue(q.property), w];
    }, v);
    if (want === null) return `valor CSS inválido en el contrato: ${v.property}: ${v.equals}`;
    return got === want || got === String(v.equals) ? null : `«${v.selector}» ${v.property} = ${got}, se espera ${v.equals}`;
  },
  box: async (page, v) => {
    const b = await (await one(page, v.selector)).boundingBox();
    if (!b) return `«${v.selector}» no tiene caja`;
    const tol = v.tolerance ?? 1;
    const off = ['x', 'y', 'width', 'height'].filter((k) => v[k] !== undefined && Math.abs(b[k] - v[k]) > tol);
    return off.length ? `«${v.selector}» ${off.map((k) => `${k}=${b[k].toFixed(1)} (se espera ${v[k]}±${tol})`).join(', ')}` : null;
  },
  url: async (page, v) => {
    const u = new URL(page.url());
    return u.pathname + (v.includes('?') ? u.search : '') === v ? null : `la dirección es ${u.pathname}, se espera ${v}`;
  },
};

async function runExpect(page, e, until) { // `until` is shared by the whole screen; each check runs at least once
  const [op] = Object.keys(e);
  let why;
  do {
    try { why = await CHECKS[op](page, e[op]); } catch (err) { why = first(err); }
    if (!why) return { check: e, ok: true };
    await page.waitForTimeout(250);
  } while (Date.now() < until);
  return { check: e, ok: false, why };
}

function pad(png, w, h) {
  if (png.width === w && png.height === h) return png;
  const p = new PNG({ width: w, height: h }); // transparent: differs from any content over the checkerboard
  PNG.bitblt(png, p, 0, 0, png.width, png.height, 0, 0);
  return p;
}

function compare(actualBuf, refFile, diffFile, opts, boxes, scale) {
  const a = PNG.sync.read(actualBuf);
  const r = PNG.sync.read(fs.readFileSync(refFile));
  if (a.width !== r.width) return { ok: false, why: `la referencia mide ${r.width}px de ancho y la captura ${a.width}px: exportarla a ese ancho o declarar viewport_sizes` };
  const w = a.width;
  const h = Math.max(a.height, r.height);
  const mask = new Uint8Array(w * h);
  for (const b of boxes) {
    for (let y = Math.max(0, Math.floor(b.y * scale)); y < Math.min(h, Math.ceil((b.y + b.height) * scale)); y++) {
      mask.fill(1, y * w + Math.max(0, Math.floor(b.x * scale)), y * w + Math.min(w, Math.max(0, Math.ceil((b.x + b.width) * scale))));
    }
  }
  const masked = mask.reduce((n, x) => n + x, 0) / (w * h);
  const diff = new PNG({ width: w, height: h });
  const A = pad(a, w, h).data;
  const R = pad(r, w, h).data;
  const base = { threshold: opts.threshold ?? 0.1, ignoreMask: mask };
  const ratio = pixelmatch(A, R, diff.data, w, h, base) / (w * h);
  const win = Math.min(48, w, h);
  const local = pixelmatch(A, R, null, w, h, { ...base, windowSize: win }) / (win * win);
  const maxDiff = opts.max_diff ?? 0.01;
  const maxLocal = opts.max_local_diff ?? 0.2;
  const res = { ratio, local, masked, maxDiff, maxLocal, heightDelta: a.height - r.height, ok: true };
  if (masked > 0.3) Object.assign(res, { ok: false, why: `las máscaras tapan ${(masked * 100).toFixed(0)}% de la imagen (máximo 30%)` });
  else if (ratio > maxDiff) Object.assign(res, { ok: false, why: `difiere ${(ratio * 100).toFixed(2)}% de la referencia (máximo ${(maxDiff * 100).toFixed(2)}%)` });
  else if (local > maxLocal) Object.assign(res, { ok: false, why: `hay una zona de ${win}×${win}px que difiere ${(local * 100).toFixed(0)}% (máximo ${(maxLocal * 100).toFixed(0)}%)` });
  if (!res.ok || ratio > 0) { fs.writeFileSync(diffFile, PNG.sync.write(diff)); res.diff = path.basename(diffFile); }
  return res;
}

function flat(buf) { // a screenshot of a single colour is never evidence
  const { data } = PNG.sync.read(buf);
  for (let i = 4; i < data.length; i += 4) if (data[i] !== data[0] || data[i + 1] !== data[1] || data[i + 2] !== data[2]) return false;
  return true;
}

async function webScreen(browser, sc, vp) {
  const e = { id: sc.id, viewport: vp, path: sc.path, ac: sc.ac || [], problems: [], warnings: [], checks: [], shot: null };
  const bad = (rule, detail) => e.problems.push({ rule, detail });
  const preset = VIEWPORTS[vp];
  const ctxOpts = { ...preset, ignoreHTTPSErrors: true, reducedMotion: 'reduce' };
  if (contract.locale) ctxOpts.locale = contract.locale;
  if (contract.timezone) ctxOpts.timezoneId = contract.timezone;
  if (sc.color_scheme) ctxOpts.colorScheme = sc.color_scheme;
  if (contract.storage_state && !sc.anonymous) ctxOpts.storageState = path.resolve(root, contract.storage_state);
  const ctx = await browser.newContext(ctxOpts);
  const page = await ctx.newPage();
  const allow = [...(contract.allow || []), ...(sc.allow || [])];
  const noise = (rule, text) => {
    const a = allow.find((x) => text.includes(x.match));
    if (a) e.warnings.push({ rule, detail: `${text} (permitido: ${a.reason})` });
    else bad(rule, text);
  };
  try {
    if (contract.setup && !sc.anonymous) for (const s of contract.setup) await step(page, s);
    page.on('console', (m) => m.type() === 'error' && noise('consola', clean(m.text()).slice(0, 300)));
    page.on('pageerror', (x) => noise('excepcion', first(x)));
    page.on('response', (r) => r.status() >= 400 && noise('http', `${r.status()} ${redact(r.url())}`));
    page.on('requestfailed', (r) => r.failure()?.errorText !== 'net::ERR_ABORTED' && noise('red', `${r.failure()?.errorText} ${redact(r.url())}`));
    const target = new URL(sc.path, job.url);
    const resp = await page.goto(target.toString(), { waitUntil: 'load', timeout: 45000 });
    e.status = resp?.status() ?? null;
    if (e.status >= 400) bad('http', `la página respondió ${e.status}`);
    await settle(page);
    const where = (u) => u.pathname.replace(/(.)\/$/, '$1') + (/^#\/[^?]/.test(u.hash) ? u.hash.split('?')[0].replace(/(..)\/$/, '$1') : ''); // hash routers
    const landed = where(new URL(page.url()));
    const want = where(new URL(sc.final_path || target, job.url));
    if (landed !== want) bad('redireccion', `se pidió ${want} y terminó en ${landed}`);
    for (const s of sc.steps || []) {
      // what this view showed before the steps touched it: a menu they opened may cover text, the rest may not
      if (!/^(wait_for|wait_url|goto)$/.test(Object.keys(s)[0])) {
        await page.evaluate(() => {
          const at = location.pathname + location.hash;
          if (window.__before && window.__beforeAt === at) return;
          window.__beforeAt = at;
          window.__before = new WeakSet([...document.querySelectorAll('*')].filter((x) => x.checkVisibility({ opacityProperty: true, visibilityProperty: true })));
        });
      }
      await step(page, s);
    }
    if (sc.steps?.length) await settle0(page);
    const until = Date.now() + POLL;
    for (const x of sc.expect || []) e.checks.push(await runExpect(page, x, until));
    for (const c of e.checks.filter((x) => !x.ok)) bad('expectativa', c.why);
    await page.evaluate(() => scrollTo(0, 0));

    const ignore = (sc.layout_ignore || []).map((x) => x.selector);
    const found = await audit(page, { ignore, mode: 'full' });
    const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    if (over > 1) bad('desborde-horizontal', `la página es ${over}px más ancha que la pantalla`);

    // stable evidence: two equal frames in a row, outside the declared masks
    const mask = (sc.mask || []).map((x) => page.locator(x.selector));
    const fullPage = sc.full !== false;
    const snap = () => page.screenshot({ fullPage, animations: 'disabled', caret: 'hide', mask, maskColor: '#ff00ff' });
    let prev = await snap();
    let stable = false;
    for (let i = 0; i < 6 && !stable; i++) {
      await page.waitForTimeout(300);
      const cur = await snap();
      stable = cur.equals(prev);
      prev = cur;
    }
    if (!stable) bad('inestable', 'la pantalla sigue cambiando: congelar el dato o declararlo en mask');
    const buf = mask.length ? await page.screenshot({ fullPage, animations: 'disabled', caret: 'hide' }) : prev;
    e.shot = `verify-${slug(sc.id)}-${slug(vp)}.png`;
    fs.writeFileSync(path.join(out, e.shot), buf);
    if (flat(buf)) bad('pagina-en-blanco', 'la captura es de un solo color');
    const ref = sc.reference?.[vp];
    if (ref) {
      const boxes = [];
      for (const m of mask) for (const l of await m.all()) { const b = await l.boundingBox(); if (b) boxes.push(b); }
      e.reference = { file: ref, ...compare(buf, path.resolve(taskDir, ref), path.join(out, `diff-${slug(sc.id)}-${slug(vp)}.png`), sc, boxes, preset.deviceScaleFactor || 1) };
      if (!e.reference.ok) bad('referencia', e.reference.why);
    }
    // last, because scrolling can close menus: what is painted further down, in the page and in its scrolling panels
    const painted = async () => found.push(...await audit(page, { ignore, mode: 'painted' }));
    const [height, vh] = await page.evaluate(() => [document.documentElement.scrollHeight, innerHeight]);
    const partial = (name, total, seen) => e.warnings.push({ rule: 'revisado-por-muestras', detail: `${name}: ${total}px de contenido, se revisaron ${seen} tramos (inicio, intermedios y final)` });
    const stops = (view, total, max) => { // scroll positions after the first one; evenly spread when there are too many
      const n = Math.ceil(total / view) - 1;
      if (n <= max) return Array.from({ length: Math.max(0, n) }, (_, i) => (i + 1) * view);
      return Array.from({ length: max }, (_, i) => Math.round(((i + 1) * (total - view)) / max));
    };
    const tall = stops(vh, height, 20);
    if (height > vh * 21) partial('la página', height, tall.length + 1);
    for (const y of tall) {
      await page.evaluate((to) => scrollTo(0, to), y);
      await painted();
    }
    await page.evaluate(() => scrollTo(0, 0));
    const panels = await page.evaluate((skip) => {
      const list = [...document.querySelectorAll('body *')].filter((el) => /auto|scroll/.test(getComputedStyle(el).overflowY)
        && el.scrollHeight > el.clientHeight + 20 && el.clientHeight > 40 && el.checkVisibility()
        && !skip.some((q) => { try { return el.closest(q); } catch { return false; } }));
      window.__panels = list;
      return list.map((el) => ({ h: el.clientHeight, total: el.scrollHeight, big: el.clientHeight > innerHeight * 0.4, name: el.id ? `#${el.id}` : `${el.tagName.toLowerCase()}.${[...el.classList].join('.')}` }));
    }, ignore);
    e.extra = [];
    let omitted = 0;
    for (const [i, p] of panels.slice(0, 20).entries()) {
      const to = (y) => page.evaluate(([k, v]) => { window.__panels[k].scrollIntoView({ block: 'nearest' }); window.__panels[k].scrollTop = v; }, [i, y]);
      const at = stops(p.h, p.total, 6);
      if (p.total > p.h * 7) partial(p.name, p.total, at.length + 1);
      for (const [n, y] of at.entries()) {
        await to(y);
        await page.waitForTimeout(120);
        await painted();
        if (p.big && e.extra.length >= 12) omitted++;
        else if (p.big) {
          const f = `verify-${slug(sc.id)}-${slug(vp)}-panel${i + 1}-${n + 1}.png`;
          await page.screenshot({ path: path.join(out, f), animations: 'disabled', caret: 'hide' });
          e.extra.push(f);
        }
      }
      await to(0);
    }
    if (omitted) e.warnings.push({ rule: 'sin-captura', detail: `${omitted} tramos de paneles se midieron, pero el juez no los ve (tope de 12 capturas)` });
    if (panels.length > 20) e.warnings.push({ rule: 'zona-sin-revisar', detail: `${panels.length} zonas con desplazamiento propio, se revisaron 20` });
    const seen = new Set();
    for (const f of found) {
      const k = f.rule + f.selector + f.detail;
      if (seen.has(k)) continue;
      seen.add(k);
      (f.severity === 'error' ? e.problems : e.warnings).push({ rule: f.rule, detail: `${f.selector}: ${f.detail}` });
    }
  } catch (err) {
    bad('ejecucion', first(err));
    if (!e.shot) {
      e.shot = `verify-${slug(sc.id)}-${slug(vp)}.png`;
      await page.screenshot({ path: path.join(out, e.shot) }).catch(() => { e.shot = null; });
    }
  } finally {
    await ctx.close();
  }
  return e;
}

async function settle0(page) { // after steps: do not scroll, it would close menus
  await page.waitForLoadState('networkidle', { timeout: 10000 }).catch(() => {});
  await page.waitForTimeout(200);
}

function imageScreen(sc) { // Flutter golden, PDF page, e-mail: a PNG that the task's own command just rendered
  const e = { id: sc.id, viewport: 'image', path: sc.file, ac: sc.ac || [], problems: [], warnings: [], checks: [], shot: null };
  try {
    const buf = fs.readFileSync(path.resolve(root, sc.file));
    PNG.sync.read(buf); // not a PNG: throws before a single byte is copied
    e.shot = `verify-${slug(sc.id)}-image.png`;
    fs.writeFileSync(path.join(out, e.shot), buf);
    if (flat(buf)) e.problems.push({ rule: 'pagina-en-blanco', detail: 'la imagen es de un solo color' });
    if (sc.reference?.image) {
      e.reference = { file: sc.reference.image, ...compare(buf, path.resolve(taskDir, sc.reference.image), path.join(out, `diff-${slug(sc.id)}-image.png`), sc, [], 1) };
      if (!e.reference.ok) e.problems.push({ rule: 'referencia', detail: e.reference.why });
    }
  } catch (err) { e.problems.push({ rule: 'ejecucion', detail: first(err) }); }
  return e;
}

const screens = [];
const jobs = [];
for (const sc of contract.screens) {
  if (sc.kind === 'image') screens.push(imageScreen(sc));
  else for (const vp of sc.viewports || ['desktop', 'mobile']) jobs.push([sc, vp]);
}
if (jobs.length) {
  const browser = await chromium.launch({ headless: true });
  // a few contexts at a time; order of the results stays that of the contract
  const res = new Array(jobs.length);
  let next = 0;
  await Promise.all(Array.from({ length: Math.min(job.parallel || 3, jobs.length) }, async () => {
    while (next < jobs.length) { const i = next++; res[i] = await webScreen(browser, ...jobs[i]); }
  }));
  screens.push(...res);
  await browser.close();
}
for (const s of screens) s.ok = !s.problems.length && !!s.shot;
const ok = screens.length > 0 && screens.every((s) => s.ok);
fs.writeFileSync(job.result, JSON.stringify({
  ok, screens: screens.map((s) => ({ ...s, problems: scrub(s.problems), warnings: scrub(s.warnings), checks: scrub(s.checks) })),
}, null, 2));
process.exit(ok ? 0 : 1);
