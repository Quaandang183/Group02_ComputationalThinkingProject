/**
 * TripWise - Week 3 Map Screen E2E Verification (Leaflet + OpenStreetMap)
 * Tests map.html on `vite preview` at 393x852 and 360x800:
 * - Map height > 0, numbered markers, SVG polyline
 * - Day filter pills (Tất cả / Ngày 1 / Ngày 2)
 * - Marker tap -> Bottom Card detail update (name, img, time, cost)
 * - Layer toggle + GPS Locate (both granted via mock & denied fallback)
 * - 0 HTTP 404, 0 JS Console exceptions, 0 horizontal overflow, BottomBar visible
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const PREVIEW_PORT = 4181;
const PREVIEW_BASE = `http://127.0.0.1:${PREVIEW_PORT}`;
const CDP_PORT = 9323;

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
    await sleep(180);
  }
  async waitForExpr(expr, timeoutMs = 12000) {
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
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-map-w3-'));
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

    // 1. Open map.html at 393x852
    await cdp.setViewport(393, 852);
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/map.html` });
    await cdp.waitForExpr(`document.querySelectorAll('.tw-map-marker').length >= 2 && document.querySelectorAll('path.leaflet-interactive').length >= 1`, 12000);
    await sleep(350);

    const initial393 = await cdp.eval(`(() => {
      const mapRect = document.getElementById('tripwiseLeafletMap').getBoundingClientRect();
      const navRect = document.querySelector('.bottom-nav-static-container').getBoundingClientRect();
      const markers = Array.from(document.querySelectorAll('.tw-map-marker')).map(m => m.textContent.trim());
      const polylines = document.querySelectorAll('path.leaflet-interactive').length;
      const dayPills = Array.from(document.querySelectorAll('.map-day-pill')).map(b => b.textContent.trim());
      const img = document.getElementById('mapCardImg');
      return {
        mapWidth: Math.round(mapRect.width),
        mapHeight: Math.round(mapRect.height),
        navBottom: Math.round(navRect.bottom),
        innerHeight: window.innerHeight,
        navVisible: navRect.height > 40 && navRect.bottom <= window.innerHeight + 2,
        noOverflow393: document.documentElement.scrollWidth <= window.innerWidth,
        markers,
        polylines,
        dayPills,
        cardTitle: document.getElementById('mapCardTitle')?.textContent.trim(),
        cardTime: document.getElementById('mapCardTime')?.textContent.trim(),
        cardCost: document.getElementById('mapCardCost')?.textContent.trim(),
        cardImgLoaded: Boolean(img && img.complete && img.naturalWidth > 0)
      };
    })()`);

    // 2. Click Marker #2 directly on Leaflet map -> verify Bottom Card updates
    await cdp.eval(`
      const m2 = Array.from(document.querySelectorAll('.tw-map-marker')).find(m => m.textContent.trim() === '2');
      if (m2) m2.closest('.leaflet-marker-icon').click();
    `);
    await sleep(300);
    const afterMarker2 = await cdp.eval(`({
      badge: document.getElementById('mapCardBadge')?.textContent.trim(),
      title: document.getElementById('mapCardTitle')?.textContent.trim(),
      time: document.getElementById('mapCardTime')?.textContent.trim(),
      cost: document.getElementById('mapCardCost')?.textContent.trim()
    })`);

    // 3. Switch Day filters: Ngày 2 -> Tất cả -> Ngày 1
    await cdp.eval(`document.querySelector('.map-day-pill[data-day-filter="2"]').click();`);
    await sleep(300);
    const day2State = await cdp.eval(`({
      markers: Array.from(document.querySelectorAll('.tw-map-marker')).map(m => m.textContent.trim()),
      title: document.getElementById('mapCardTitle')?.textContent.trim(),
      polylines: document.querySelectorAll('path.leaflet-interactive').length
    })`);

    await cdp.eval(`document.querySelector('.map-day-pill[data-day-filter="ALL"]').click();`);
    await sleep(300);
    const allDaysState = await cdp.eval(`({
      markerCount: document.querySelectorAll('.tw-map-marker').length,
      polylines: document.querySelectorAll('path.leaflet-interactive').length
    })`);

    await cdp.eval(`document.querySelector('.map-day-pill[data-day-filter="1"]').click();`);
    await sleep(250);

    // 4. Toggle tile layers
    await cdp.eval(`document.getElementById('btnLayers').click();`);
    const tileAfterToggle = await cdp.eval(`window.__TRIPWISE_MAP__.getCurrentTileId()`);

    // 5a. Locate GPS (Granted via sessionStorage mock near Dinh III)
    await cdp.eval(`
      sessionStorage.setItem('tripwise_mock_gps_location', JSON.stringify({ latitude: 11.9306, longitude: 108.4299, accuracy_meters: 20, is_mock: true }));
      document.getElementById('btnLocate').click();
    `);
    await cdp.waitForExpr(`document.querySelectorAll('.tw-user-dot').length === 1 && document.getElementById('mapCardDistance')?.textContent?.includes('Cách bạn')`, 6000);
    const locateGranted = await cdp.eval(`({
      hasUserDot: document.querySelectorAll('.tw-user-dot').length === 1,
      distanceLabel: document.getElementById('mapCardDistance')?.textContent.trim()
    })`);

    // 5b. Locate GPS (Denied simulation -> graceful toast, no crash)
    await cdp.eval(`
      sessionStorage.removeItem('tripwise_mock_gps_location');
      Object.defineProperty(navigator, 'geolocation', {
        configurable: true,
        value: { getCurrentPosition: (_ok, err) => err({ code: 1, message: 'User denied Geolocation' }) }
      });
      document.getElementById('btnLocate').click();
    `);
    await sleep(300);
    const locateDeniedToast = await cdp.eval(`document.getElementById('mapToast')?.textContent.trim() || ''`);

    // 6. Responsive 360x800 check
    await cdp.setViewport(360, 800);
    await sleep(300);
    const vp360 = await cdp.eval(`(() => {
      const mapRect = document.getElementById('tripwiseLeafletMap').getBoundingClientRect();
      const navRect = document.querySelector('.bottom-nav-static-container').getBoundingClientRect();
      return {
        mapHeight: Math.round(mapRect.height),
        navVisible: navRect.height > 40 && navRect.bottom <= window.innerHeight + 2,
        noOverflow360: document.documentElement.scrollWidth <= window.innerWidth
      };
    })()`);

    const allPass =
      preview404s.length === 0 &&
      consoleExceptions.length === 0 &&
      initial393.mapHeight >= 280 &&
      initial393.noOverflow393 &&
      initial393.navVisible &&
      initial393.markers.length === 3 &&
      initial393.polylines >= 1 &&
      initial393.cardImgLoaded &&
      afterMarker2.badge === 'Điểm #2 · Ngày 1' &&
      afterMarker2.title !== initial393.cardTitle &&
      day2State.markers.length === 3 &&
      day2State.title !== initial393.cardTitle &&
      allDaysState.markerCount >= 8 &&
      allDaysState.polylines >= 3 &&
      tileAfterToggle === 'osm' &&
      locateGranted.hasUserDot &&
      locateGranted.distanceLabel.includes('m') &&
      locateDeniedToast.includes('quyền') &&
      vp360.mapHeight >= 260 &&
      vp360.noOverflow360 &&
      vp360.navVisible;

    console.log(JSON.stringify({
      allPass,
      preview404s,
      consoleExceptions,
      initial393,
      afterMarker2,
      day2State,
      allDaysState,
      tileAfterToggle,
      locateGranted,
      locateDeniedToast,
      vp360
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
  console.error('MAP E2E FATAL:', err);
  process.exit(1);
});
