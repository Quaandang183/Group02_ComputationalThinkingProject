/**
 * TripWise - Full-System Audit (14/14 Screens x 3 Viewports + Reference UI Comparison + Mock Image Check)
 * Runs against `vite preview` (dist/) on 360x800, 393x852, 412x915
 * and compares key computed visual tokens (read-only) against reference [PATH].
 */
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const REF_DIR = 'D:\\Quân\\hcmus\\kỳ 4\\tu duy tinh toan\\frontend';
const PREVIEW_PORT = 4179;
const REF_PORT = 4180;
const PREVIEW_BASE = `http://127.0.0.1:${PREVIEW_PORT}`;
const REF_BASE = `http://127.0.0.1:${REF_PORT}`;
const CDP_PORT = 9321;

const SCREENS = [
  { name: 'intro', path: '/src/screens/auth/intro.html', refPath: '/src/screens/intro.html' },
  { name: 'login', path: '/src/screens/auth/login.html', refPath: '/src/screens/login.html' },
  { name: 'register', path: '/src/screens/auth/register.html', refPath: '/src/screens/register.html' },
  { name: 'home', path: '/src/screens/trip/home.html', refPath: '/src/screens/index.html' },
  { name: 'plan', path: '/src/screens/trip/plan.html', refPath: '/src/screens/plan.html' },
  { name: 'proposal', path: '/src/screens/trip/proposal.html', refPath: '/src/screens/proposal.html' },
  { name: 'itinerary', path: '/src/screens/trip/itinerary.html', refPath: '/src/screens/itinerary.html' },
  { name: 'edit_plan', path: '/src/screens/trip/edit_plan.html', refPath: '/src/screens/edit-plan.html' },
  { name: 'suggestion', path: '/src/screens/trip/suggestion.html', refPath: '/src/screens/suggestion.html' },
  { name: 'map', path: '/src/screens/trip/map.html', refPath: '/src/screens/map.html' },
  { name: 'budget', path: '/src/screens/finance/budget.html', refPath: '/src/screens/budget.html' },
  { name: 'spending', path: '/src/screens/finance/spending.html', refPath: '/src/screens/spending.html' },
  { name: 'profile', path: '/src/screens/account/profile.html', refPath: '/src/screens/profile.html' },
  { name: 'delete_account', path: '/src/screens/account/delete_account.html', refPath: '/src/screens/delete-account.html' }
];

const VIEWPORTS = [
  { label: '360x800', width: 360, height: 800 },
  { label: '393x852', width: 393, height: 852 },
  { label: '412x915', width: 412, height: 915 }
];

const CHROME_CANDIDATES = [
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe'
];
const BROWSER_BIN = CHROME_CANDIDATES.find((p) => fs.existsSync(p));
if (!BROWSER_BIN) {
  console.error('No Chrome/Edge binary found.');
  process.exit(1);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.svg': 'image/svg+xml',
  '.json': 'application/json'
};

function startReadOnlyStaticServer(rootDir, port) {
  const srv = http.createServer((req, res) => {
    const cleanUrl = decodeURIComponent((req.url || '/').split('?')[0]);
    const filePath = path.join(rootDir, cleanUrl === '/' ? 'src/screens/intro.html' : cleanUrl);
    if (!filePath.startsWith(rootDir) || !fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      res.writeHead(404);
      res.end('Not found');
      return;
    }
    const ext = path.extname(filePath).toLowerCase();
    res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' });
    fs.createReadStream(filePath).pipe(res);
  });
  return new Promise((resolve) => srv.listen(port, '127.0.0.1', () => resolve(srv)));
}

async function waitForHttp(url, timeoutMs = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const r = await fetch(url);
      if (r.ok || r.status === 404) return true;
    } catch {}
    await sleep(200);
  }
  throw new Error(`Timed out waiting for ${url}`);
}

class CDPClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.id = 0;
    this.pending = new Map();
    this.listeners = new Map();
  }
  async connect() {
    await new Promise((resolve, reject) => {
      this.ws.addEventListener('open', resolve, { once: true });
      this.ws.addEventListener('error', reject, { once: true });
    });
    this.ws.addEventListener('message', (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
      } else if (msg.method) {
        (this.listeners.get(msg.method) || []).forEach((fn) => fn(msg.params));
      }
    });
  }
  on(event, fn) {
    const arr = this.listeners.get(event) || [];
    arr.push(fn);
    this.listeners.set(event, arr);
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async eval(expression) {
    const res = await this.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (res.exceptionDetails) throw new Error(JSON.stringify(res.exceptionDetails));
    return res.result ? res.result.value : undefined;
  }
  async setViewport(width, height) {
    await this.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 2, mobile: true });
    await sleep(80);
  }
  async goto(url) {
    await this.send('Page.navigate', { url });
    const start = Date.now();
    while (Date.now() - start < 12000) {
      try {
        if (await this.eval('document.readyState === "complete"')) break;
      } catch {}
      await sleep(120);
    }
    await sleep(250);
  }
  close() { try { this.ws.close(); } catch {} }
}

function checkMockImageUrlsOnDisk() {
  const mockContent = fs.readFileSync(path.join(FRONTEND_DIR, 'src/js/services/mock-data.js'), 'utf8');
  const matches = [...mockContent.matchAll(/['"](\.\.\/\.\.\/images\/[^'"]+)['"]/g)].map((m) => m[1]);
  const unique = [...new Set(matches)];
  const missing = unique.filter((rel) => {
    const abs = path.join(FRONTEND_DIR, 'src', rel.replace(/^\.\.\/\.\.\//, ''));
    return !fs.existsSync(abs);
  });
  return { totalUnique: unique.length, missing };
}

async function main() {
  const previewProc = spawn('cmd.exe', ['/c', `npx.cmd vite preview --host 127.0.0.1 --port ${PREVIEW_PORT} --strictPort`], {
    cwd: FRONTEND_DIR,
    stdio: ['ignore', 'pipe', 'pipe']
  });
  const refServer = fs.existsSync(REF_DIR) ? await startReadOnlyStaticServer(REF_DIR, REF_PORT) : null;
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-audit-14-'));
  let browserProc = null;
  let cdp = null;

  const all404s = [];
  const allExceptions = [];
  const screenResults = [];
  const refComparisons = [];

  try {
    await waitForHttp(`${PREVIEW_BASE}/index.html`, 15000);

    browserProc = spawn(BROWSER_BIN, [
      `--remote-debugging-port=${CDP_PORT}`,
      '--headless=new',
      '--disable-gpu',
      '--no-first-run',
      '--no-default-browser-check',
      `--user-data-dir=${userDataDir}`,
      'about:blank'
    ], { stdio: 'ignore' });

    await waitForHttp(`http://127.0.0.1:${CDP_PORT}/json/list`, 15000);
    const targets = await (await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)).json();
    const pageTarget = targets.find((t) => t.type === 'page') || targets[0];

    cdp = new CDPClient(pageTarget.webSocketDebuggerUrl);
    await cdp.connect();
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Network.enable');

    let currentScreenTag = '';
    cdp.on('Network.responseReceived', (params) => {
      const url = params.response?.url || '';
      const status = params.response?.status;
      if (url.startsWith(PREVIEW_BASE) && status === 404) {
        all404s.push({ screen: currentScreenTag, url, status });
      }
    });
    cdp.on('Runtime.exceptionThrown', (params) => {
      if (currentScreenTag.startsWith('cur:')) {
        allExceptions.push({ screen: currentScreenTag, text: params.exceptionDetails?.text || 'Exception' });
      }
    });

    // 1. Audit all 14 screens across 360x800, 393x852, 412x915
    for (const scr of SCREENS) {
      currentScreenTag = `cur:${scr.name}`;
      await cdp.setViewport(393, 852);
      await cdp.goto(`${PREVIEW_BASE}${scr.path}`);

      const vpSummary = {};
      for (const vp of VIEWPORTS) {
        await cdp.setViewport(vp.width, vp.height);
        vpSummary[vp.label] = await cdp.eval(`({
          sw: document.documentElement.scrollWidth,
          iw: window.innerWidth,
          ok: document.documentElement.scrollWidth <= window.innerWidth
        })`);
      }

      const domStats = await cdp.eval(`(() => {
        const imgs = Array.from(document.querySelectorAll('img')).filter((im) => {
          const st = getComputedStyle(im);
          return st.display !== 'none' && st.visibility !== 'hidden' && im.getBoundingClientRect().width > 0;
        });
        const brokenImgs = imgs.filter((im) => !im.complete || im.naturalWidth === 0).map((im) => im.getAttribute('src'));
        const bodyStyle = getComputedStyle(document.body);
        const appEl = document.querySelector('.app-container');
        const appStyle = appEl ? getComputedStyle(appEl) : null;
        return {
          title: document.title,
          visibleImgs: imgs.length,
          brokenImgs,
          hasBottomBar: Boolean(document.querySelector('tripwise-bottom-bar, .bottom-dock-wrapper, .bottom-nav-dock')),
          bodyFont: bodyStyle.fontFamily,
          appBg: appStyle ? appStyle.backgroundColor : bodyStyle.backgroundColor
        };
      })()`);

      screenResults.push({
        screen: scr.name,
        path: scr.path,
        pass: Object.values(vpSummary).every((v) => v.ok) && domStats.brokenImgs.length === 0,
        viewports: vpSummary,
        visibleImgs: domStats.visibleImgs,
        brokenImgs: domStats.brokenImgs,
        hasBottomBar: domStats.hasBottomBar
      });
    }

    // 2. Side-by-side read-only token comparison against [PATH] on 6 representative screens
    if (refServer) {
      const sampleScreens = ['intro', 'login', 'home', 'plan', 'proposal', 'itinerary'];
      for (const name of sampleScreens) {
        const scr = SCREENS.find((s) => s.name === name);
        currentScreenTag = `ref:${name}`;
        await cdp.setViewport(393, 852);
        await cdp.goto(`${REF_BASE}${scr.refPath}`);
        const refMetrics = await cdp.eval(`(() => {
          const rootStyle = getComputedStyle(document.documentElement);
          const appEl = document.querySelector('.app-container');
          return {
            emerald: rootStyle.getPropertyValue('--c-emerald').trim(),
            forestDeep: rootStyle.getPropertyValue('--c-forest-deep').trim(),
            bgCream: rootStyle.getPropertyValue('--c-bg-cream').trim(),
            appBg: appEl ? getComputedStyle(appEl).backgroundColor : '',
            hasBottomBar: Boolean(document.querySelector('tripwise-bottom-bar, .bottom-dock-wrapper, .bottom-nav-dock'))
          };
        })()`);

        currentScreenTag = `cur:${name}`;
        await cdp.goto(`${PREVIEW_BASE}${scr.path}`);
        const curMetrics = await cdp.eval(`(() => {
          const rootStyle = getComputedStyle(document.documentElement);
          const appEl = document.querySelector('.app-container');
          return {
            emerald: rootStyle.getPropertyValue('--c-emerald').trim(),
            forestDeep: rootStyle.getPropertyValue('--c-forest-deep').trim(),
            bgCream: rootStyle.getPropertyValue('--c-bg-cream').trim(),
            appBg: appEl ? getComputedStyle(appEl).backgroundColor : '',
            hasBottomBar: Boolean(document.querySelector('tripwise-bottom-bar, .bottom-dock-wrapper, .bottom-nav-dock'))
          };
        })()`);

        refComparisons.push({
          screen: name,
          tokensMatch: refMetrics.emerald === curMetrics.emerald &&
            refMetrics.forestDeep === curMetrics.forestDeep &&
            refMetrics.bgCream === curMetrics.bgCream,
          appBgMatch: refMetrics.appBg === curMetrics.appBg,
          refMetrics,
          curMetrics
        });
      }
    }

    const mockImagesCheck = checkMockImageUrlsOnDisk();
    const allPass = screenResults.every((s) => s.pass) &&
      all404s.length === 0 &&
      allExceptions.length === 0 &&
      mockImagesCheck.missing.length === 0 &&
      refComparisons.every((c) => c.tokensMatch);

    console.log(JSON.stringify({
      allPass,
      screensChecked: screenResults.length,
      viewportChecksTotal: screenResults.length * VIEWPORTS.length,
      total404s: all404s.length,
      all404s,
      totalExceptions: allExceptions.length,
      allExceptions,
      mockImagesCheck,
      refComparisons,
      screenResults
    }, null, 2));

    if (!allPass) process.exitCode = 1;
  } finally {
    if (cdp) cdp.close();
    if (browserProc) { try { browserProc.kill(); } catch {} }
    try { spawn('taskkill', ['/pid', String(previewProc.pid), '/f', '/t'], { stdio: 'ignore' }); } catch {}
    if (refServer) refServer.close();
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => {
  console.error('AUDIT FATAL:', err);
  process.exit(1);
});
