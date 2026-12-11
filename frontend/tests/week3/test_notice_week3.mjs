/**
 * TripWise - Week 3 Smart Notice & Resolve Conflict E2E Verification
 * Tests on `vite preview` at 360x800 and 393x852:
 * - Unread badge count on Header
 * - Visual contrast between Unread (.is-unread) and Read (.is-read) cards
 * - Click unread card -> flips to Read immediately, decrements badge, persists after reload
 * - Click "Chấp nhận đổi điểm đến" on weather alert -> replaces Day 1 stop live on itinerary.html & syncs map.html
 * - 0 HTTP 404, 0 Console JS exceptions, 0 horizontal overflow on 360x800 & 393x852.
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const PREVIEW_PORT = 4184;
const PREVIEW_BASE = `http://127.0.0.1:${PREVIEW_PORT}`;
const CDP_PORT = 9329;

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
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-notice-w3-'));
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

    // 1. Open itinerary.html at 360x800, reset storage & reload
    await cdp.setViewport(360, 800);
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/itinerary.html` });
    await cdp.waitForExpr(`document.getElementById('notificationDropdownPanel')?.dataset?.smartNoticeBound === 'true'`, 10000);
    await cdp.eval(`localStorage.clear(); sessionStorage.clear();`);
    await cdp.send('Page.reload');
    await cdp.waitForExpr(`document.querySelector('#btnOpenNotification .notif-badge-pill')?.textContent.trim() === '2'`, 10000);

    const beforeOpen = await cdp.eval(`({
      badgeBefore: document.querySelector('#btnOpenNotification .notif-badge-pill')?.textContent.trim(),
      day1StopsBefore: Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).map(h => h.textContent.trim())
    })`);

    // 2. Click bell to open Smart Notice drawer at 360x800
    await cdp.eval(`document.getElementById('btnOpenNotification').click();`);
    await cdp.waitForExpr(`document.getElementById('notificationDropdownPanel')?.classList.contains('open') && document.querySelectorAll('.sn-card').length === 4`, 8000);
    await sleep(250);

    const openState360 = await cdp.eval(`(() => {
      const panelRect = document.getElementById('notificationDropdownPanel').getBoundingClientRect();
      const unreadCard = document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]');
      const readCard = document.querySelector('.sn-card[data-notif-id="ntf_group_03"]');
      return {
        totalCards: document.querySelectorAll('.sn-card').length,
        unreadCards: document.querySelectorAll('.sn-card.is-unread').length,
        unreadBg: unreadCard ? getComputedStyle(unreadCard).backgroundColor : '',
        readBg: readCard ? getComputedStyle(readCard).backgroundColor : '',
        panelFits360: panelRect.left >= 0 && panelRect.right <= window.innerWidth + 1,
        noOverflow360: document.documentElement.scrollWidth <= window.innerWidth
      };
    })()`);

    // 3. Click unread card ntf_traffic_02 -> flips immediately to is-read & badge drops 2 -> 1
    await cdp.eval(`document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]').click();`);
    await cdp.waitForExpr(`document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]')?.classList.contains('is-read')`, 6000);
    const afterMarkRead = await cdp.eval(`(() => {
      const card = document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]');
      return {
        isReadClass: card?.classList.contains('is-read'),
        newBg: card ? getComputedStyle(card).backgroundColor : '',
        badgeAfterRead: document.querySelector('#btnOpenNotification .notif-badge-pill')?.textContent.trim()
      };
    })()`);

    // 4. Reload & verify read state persisted
    await cdp.send('Page.reload');
    await cdp.waitForExpr(`document.querySelector('#btnOpenNotification .notif-badge-pill')?.textContent.trim() === '1'`, 10000);
    await cdp.setViewport(393, 852);
    await cdp.eval(`document.getElementById('btnOpenNotification').click();`);
    await cdp.waitForExpr(`document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]')?.classList.contains('is-read')`, 8000);
    const persistedRead = await cdp.eval(`({
      badgeAfterReload: document.querySelector('#btnOpenNotification .notif-badge-pill')?.textContent.trim(),
      trafficStillRead: document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]')?.classList.contains('is-read'),
      noOverflow393: document.documentElement.scrollWidth <= window.innerWidth
    })`);

    // 5. Click "Chấp nhận đổi điểm đến" on weather alert ntf_weather_01 -> updates itinerary.html live!
    await cdp.eval(`document.querySelector('.btn-sn-resolve[data-resolve-notif="ntf_weather_01"]').click();`);
    await cdp.waitForExpr(`Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).some(h => h.textContent.includes('Bảo tàng Lâm Đồng'))`, 8000);
    const afterResolve = await cdp.eval(`({
      day1StopsAfter: Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).map(h => h.textContent.trim()),
      badgeDisplay: getComputedStyle(document.querySelector('#btnOpenNotification .notif-badge-pill')).display,
      feedbackBanner: document.getElementById('snFeedbackBanner')?.textContent.trim()
    })`);

    // 6. Navigate to map.html and verify Day 1 stops also reflect the replaced indoor place
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/map.html` });
    await cdp.waitForExpr(`Array.from(document.querySelectorAll('.map-stop-name')).some(e => e.textContent.includes('Bảo tàng Lâm Đồng'))`, 10000);
    const mapStopsAfterResolve = await cdp.eval(`Array.from(document.querySelectorAll('.map-stop-name')).map(e => e.textContent.trim())`);

    const allPass =
      preview404s.length === 0 &&
      consoleExceptions.length === 0 &&
      beforeOpen.badgeBefore === '2' &&
      openState360.totalCards === 4 &&
      openState360.unreadCards === 2 &&
      openState360.unreadBg !== openState360.readBg &&
      openState360.panelFits360 &&
      openState360.noOverflow360 &&
      afterMarkRead.isReadClass &&
      afterMarkRead.newBg !== openState360.unreadBg &&
      afterMarkRead.badgeAfterRead === '1' &&
      persistedRead.badgeAfterReload === '1' &&
      persistedRead.trafficStillRead &&
      persistedRead.noOverflow393 &&
      afterResolve.day1StopsAfter.some((t) => t.includes('Bảo tàng Lâm Đồng')) &&
      afterResolve.badgeDisplay === 'none' &&
      mapStopsAfterResolve.some((t) => t.includes('Bảo tàng Lâm Đồng'));

    console.log(JSON.stringify({
      allPass,
      preview404s,
      consoleExceptions,
      beforeOpen,
      openState360,
      afterMarkRead,
      persistedRead,
      afterResolve,
      mapStopsAfterResolve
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
  console.error('NOTICE E2E FATAL:', err);
  process.exit(1);
});
