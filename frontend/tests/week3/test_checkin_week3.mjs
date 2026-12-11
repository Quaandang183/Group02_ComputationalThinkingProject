/**
 * TripWise - Week 3 GPS Check-in (<= 300m) E2E Verification
 * Tests all 3 scenarios on `vite preview` at 360x800 and 393x852:
 * 1. Far (> 300m) -> blocked + clear distance warning
 * 2. Near (<= 300m) -> button becomes "Đã Check-in ✓", progress increments (e.g. 2/3 -> 3/3)
 * 3. Deduplication after reload -> stays "Đã Check-in ✓" and disabled; synced onto map.html
 * + 0 HTTP 404, 0 Console JS exceptions, 0 horizontal overflow on 360x800 & 393x852.
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const PREVIEW_PORT = 4183;
const PREVIEW_BASE = `http://127.0.0.1:${PREVIEW_PORT}`;
const CDP_PORT = 9327;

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
    await sleep(140);
  }
  async waitForExpr(expr, timeoutMs = 10000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      try {
        if (await this.eval(`Boolean(${expr})`)) return true;
      } catch {}
      await sleep(150);
    }
    throw new Error(`waitForExpr timed out: ${expr}`);
  }
  close() { try { this.ws.close(); } catch {} }
}

async function main() {
  const previewProc = spawn('cmd.exe', ['/c', `npx.cmd vite preview --host 127.0.0.1 --port ${PREVIEW_PORT} --strictPort`], {
    cwd: FRONTEND_DIR,
    stdio: ['ignore', 'pipe', 'pipe']
  });
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-checkin-w3-'));
  let browserProc = null;
  let cdp = null;

  const preview404s = [];
  const consoleExceptions = [];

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

    cdp.on('Network.responseReceived', (params) => {
      const url = params.response?.url || '';
      if (url.startsWith(PREVIEW_BASE) && params.response?.status === 404) {
        preview404s.push(url);
      }
    });
    cdp.on('Runtime.exceptionThrown', (params) => {
      consoleExceptions.push(params.exceptionDetails?.text || 'Exception');
    });

    // 1. Open itinerary.html at 360x800, clear storage & reload cleanly
    await cdp.setViewport(360, 800);
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/itinerary.html` });
    await cdp.waitForExpr(`document.querySelectorAll('.btn-itin-checkin').length >= 2`, 10000);
    await cdp.eval(`localStorage.clear(); sessionStorage.clear();`);
    await cdp.send('Page.reload');
    await cdp.waitForExpr(`document.querySelectorAll('.btn-itin-checkin').length >= 2 && Boolean(document.getElementById('btnMockGpsFar'))`, 10000);

    const initialState = await cdp.eval(`(() => {
      const btn = document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]');
      const prog = document.querySelector('.itin-checkin-progress[data-progress-for="item_d1_01"] span');
      return {
        btnText: btn?.textContent.trim(),
        btnDisabled: Boolean(btn?.disabled),
        progressBefore: prog?.textContent.trim(),
        hasMockToolbar: Boolean(document.getElementById('btnMockGpsNear') && document.getElementById('btnMockGpsFar')),
        noOverflow360: document.documentElement.scrollWidth <= window.innerWidth
      };
    })()`);

    // 2. SCENARIO 1 (> 300m): Click "Ở xa (> 1.000m)" -> click Check-in -> blocked with distance warning
    await cdp.eval(`
      document.getElementById('btnMockGpsFar').click();
      document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]').click();
    `);
    await cdp.waitForExpr(`(document.getElementById('itineraryCheckinToast')?.textContent || '').includes('300m')`, 8000);
    const farResult = await cdp.eval(`(() => {
      const btn = document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]');
      const prog = document.querySelector('.itin-checkin-progress[data-progress-for="item_d1_01"] span');
      return {
        toast: document.getElementById('itineraryCheckinToast')?.textContent.trim(),
        btnText: btn?.textContent.trim(),
        btnDisabled: Boolean(btn?.disabled),
        progressStill: prog?.textContent.trim()
      };
    })()`);

    // 3. SCENARIO 2 (<= 300m): Click "Gần điểm đến (<= 50m)" -> click Check-in -> "Đã Check-in ✓" + progress increments
    await cdp.eval(`
      document.getElementById('btnMockGpsNear').click();
      document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]').click();
    `);
    await cdp.waitForExpr(`document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.classList.contains('is-checked-in')`, 8000);
    const nearResult = await cdp.eval(`(() => {
      const btn = document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]');
      const prog = document.querySelector('.itin-checkin-progress[data-progress-for="item_d1_01"] span');
      return {
        toast: document.getElementById('itineraryCheckinToast')?.textContent.trim(),
        btnText: btn?.textContent.trim(),
        btnDisabled: Boolean(btn?.disabled),
        progressAfter: prog?.textContent.trim(),
        noOverflow360After: document.documentElement.scrollWidth <= window.innerWidth
      };
    })()`);

    // 4. SCENARIO 3 (Reload Deduplication): Reload page -> stays "Đã Check-in ✓" and disabled
    await cdp.send('Page.reload');
    await cdp.waitForExpr(`document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.classList.contains('is-checked-in')`, 10000);
    await cdp.setViewport(393, 852);
    const afterReload = await cdp.eval(`(() => {
      const btn = document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]');
      const prog = document.querySelector('.itin-checkin-progress[data-progress-for="item_d1_01"] span');
      return {
        btnText: btn?.textContent.trim(),
        btnDisabled: Boolean(btn?.disabled),
        progressPersisted: prog?.textContent.trim(),
        noOverflow393: document.documentElement.scrollWidth <= window.innerWidth
      };
    })()`);

    // 5. Verify Check-in status synced onto map.html Bottom Card
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/map.html` });
    await cdp.waitForExpr(`(document.getElementById('mapCardBadge')?.textContent || '').includes('Đã Check-in')`, 10000);
    const mapBadgeSynced = await cdp.eval(`document.getElementById('mapCardBadge')?.textContent.trim()`);

    const allPass =
      preview404s.length === 0 &&
      consoleExceptions.length === 0 &&
      initialState.hasMockToolbar &&
      initialState.noOverflow360 &&
      initialState.progressBefore === '2/3 thành viên đã đến' &&
      farResult.toast.includes('300m') &&
      farResult.btnText === 'Check-in GPS' &&
      !farResult.btnDisabled &&
      farResult.progressStill === '2/3 thành viên đã đến' &&
      nearResult.btnText === 'Đã Check-in ✓' &&
      nearResult.btnDisabled &&
      nearResult.progressAfter === '3/3 thành viên đã đến' &&
      nearResult.noOverflow360After &&
      afterReload.btnText === 'Đã Check-in ✓' &&
      afterReload.btnDisabled &&
      afterReload.progressPersisted === '3/3 thành viên đã đến' &&
      afterReload.noOverflow393 &&
      mapBadgeSynced.includes('Đã Check-in ✓');

    console.log(JSON.stringify({
      allPass,
      preview404s,
      consoleExceptions,
      initialState,
      farResult,
      nearResult,
      afterReload,
      mapBadgeSynced
    }, null, 2));

    if (!allPass) process.exitCode = 1;
  } finally {
    if (cdp) cdp.close();
    if (browserProc) { try { browserProc.kill(); } catch {} }
    try { spawn('taskkill', ['/pid', String(previewProc.pid), '/f', '/t'], { stdio: 'ignore' }); } catch {}
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => {
  console.error('CHECKIN E2E FATAL:', err);
  process.exit(1);
});
