#!/usr/bin/env node
// Judge copies: each screenshot cut into readable parts, with a one-time code painted under each one. The judge can
// only report the codes if it really opened every image. stdin: {outDir, shots:[{name, src}]}
// stdout: [{shot, file, code}] (the codes are never written to disk as text).
import { chromium } from 'playwright';
import { PNG } from 'pngjs';
import { randomInt } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

const { outDir, shots } = JSON.parse(fs.readFileSync(0, 'utf8'));
fs.mkdirSync(outDir, { recursive: true });
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 360, height: 48 } });
const res = [];
for (const { name, src } of shots) {
  const img = PNG.sync.read(fs.readFileSync(src));
  const partH = Math.max(900, Math.round(img.width * 1.2)); // taller images reach the model too shrunk to read
  const parts = Math.ceil(img.height / partH);
  for (let i = 0; i < parts; i++) {
    const code = String(randomInt(100000, 1000000));
    await page.setContent(`<body style="margin:0;background:#fff;color:#000;font:bold 28px monospace;line-height:48px;text-align:center">CONTROL ${code}</body>`);
    const strip = PNG.sync.read(await page.screenshot());
    const h = Math.min(partH, img.height - i * partH);
    const o = new PNG({ width: Math.max(img.width, strip.width), height: h + strip.height });
    o.data.fill(255);
    PNG.bitblt(img, o, 0, i * partH, img.width, h, 0, 0);
    PNG.bitblt(strip, o, 0, 0, strip.width, strip.height, 0, h);
    const file = path.join(outDir, `${name.replace(/\.png$/, '')}-parte${i + 1}de${parts}.png`);
    fs.writeFileSync(file, PNG.sync.write(o));
    res.push({ shot: name, file, code });
  }
}
await browser.close();
console.log(JSON.stringify(res));
