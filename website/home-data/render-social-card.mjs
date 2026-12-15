#!/usr/bin/env node
// Renders static/img/wattch-social-card.png (1200x630), the Open Graph and
// Twitter preview image referenced by `themeConfig.image`.
//
// The trace line is the CPU package power of the homepage hero scenario
// (src/data/home/hero-trace.json), derived from its cumulative joule counter
// exactly as the hero component does. It is labelled illustrative on the card
// because the scenario is scripted, not measured on hardware.
//
// Playwright is not a site dependency. Run with any Playwright install that
// has Chromium available, from website/:
//
//   npm run home:social-card

import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import {dirname, join} from 'node:path';
import {fileURLToPath} from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const website = join(here, '..');
const repo = join(website, '..');
const outPath = join(website, 'static', 'img', 'wattch-social-card.png');

const trace = JSON.parse(readFileSync(join(website, 'src', 'data', 'home', 'hero-trace.json'), 'utf8'));
const cargo = readFileSync(join(repo, 'Cargo.toml'), 'utf8');
const version = cargo.match(/\[workspace\.package\][^[]*?version\s*=\s*"([^"]+)"/)?.[1];
if (!version) throw new Error('workspace version not found in Cargo.toml');

const cpuUid = 'cpu/package/0/energy';
const cpu = trace.sources.find(source => source.path === cpuUid);
if (!cpu) throw new Error(`${cpuUid} missing from hero-trace.json`);
const joules = trace.values[String(cpu.id)];
if (!Array.isArray(joules)) throw new Error('unexpected hero-trace.json values layout');
const t = trace.timestampsNs;
const watts = joules.slice(1).map((value, i) => (value - joules[i]) / ((t[i + 1] - t[i]) / 1e9));

const W = 1200;
const H = 630;
const plot = {x: 72, y: 400, w: W - 144, h: 150};
const maxW = Math.max(...watts) * 1.1;
const points = watts
  .map((w, i) => {
    const x = plot.x + (i / (watts.length - 1)) * plot.w;
    const y = plot.y + plot.h - (w / maxW) * plot.h;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  })
  .join(' ');

const html = `<!doctype html>
<html><head><meta charset="utf-8"><style>
  * { box-sizing: border-box; margin: 0; }
  body { width: ${W}px; height: ${H}px; background: #101214; color: #e8ecea;
    font-family: system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif; position: relative; overflow: hidden; }
  .grid { position: absolute; inset: 0;
    background-image: linear-gradient(#1d2023 1px, transparent 1px), linear-gradient(90deg, #1d2023 1px, transparent 1px);
    background-size: 48px 48px; opacity: 0.7; }
  .brand { position: absolute; top: 64px; left: 72px; display: flex; align-items: center; gap: 16px;
    font: 600 30px/1 ui-monospace, SFMono-Regular, Menlo, monospace; letter-spacing: -0.01em; }
  h1 { position: absolute; top: 140px; left: 72px; width: 1000px; font-size: 68px; line-height: 1.04;
    letter-spacing: -0.035em; font-weight: 750; }
  h1 em { font-style: normal; color: #2bd4b4; }
  .meta { position: absolute; top: 72px; right: 72px; font: 18px/1 ui-monospace, SFMono-Regular, Menlo, monospace; color: #9ca7a2; }
  .note { position: absolute; bottom: 36px; left: 72px; right: 72px; display: flex; justify-content: space-between;
    font: 16px/1 ui-monospace, SFMono-Regular, Menlo, monospace; color: #9ca7a2; }
</style></head><body>
  <div class="grid"></div>
  <div class="brand">
    <svg width="44" height="44" viewBox="0 0 64 64" aria-hidden="true"><rect x="2" y="2" width="60" height="60" rx="14" fill="#0b7a68"/><path d="M36.5 8 16 36h13.5L25 56l23-30H34.5L40 8z" fill="#ffd166"/></svg>
    wattch
  </div>
  <div class="meta">v${version} · Apache-2.0 · Linux · macOS</div>
  <h1>Make energy a <em>first-class</em> software metric.</h1>
  <svg style="position:absolute;inset:0" width="${W}" height="${H}" aria-hidden="true">
    <line x1="${plot.x}" x2="${plot.x + plot.w}" y1="${plot.y + plot.h}" y2="${plot.y + plot.h}" stroke="#3a3f43" stroke-width="1"/>
    <polyline points="${points}" fill="none" stroke="#2bd4b4" stroke-width="3" stroke-linejoin="round"/>
  </svg>
  <div class="note"><span>measure · profile · test · raw evidence over a strict protocol</span><span>illustrative trace</span></div>
</body></html>`;

const require = createRequire(import.meta.url);
let chromium;
try {
  ({chromium} = require('playwright'));
} catch {
  throw new Error('Playwright is required: install it globally or set NODE_PATH to an install.');
}
const browser = await chromium.launch();
const page = await browser.newPage({viewport: {width: W, height: H}, deviceScaleFactor: 1});
await page.setContent(html, {waitUntil: 'load'});
await page.screenshot({path: outPath, type: 'png'});
await browser.close();
console.log(`wrote ${outPath}`);
