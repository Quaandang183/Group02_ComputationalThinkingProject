/**
 * TripWise - Week 3 Complete E2E QA Verification Suite (W3-E2E-01 -> W3-E2E-06)
 * Runs against `vite preview` (dist/) across 360x800 and 393x852 mobile viewports,
 * plus an embedded HTTP 429 fault server for W3-E2E-06.
 */
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const PREVIEW_PORT = 4185;
const PREVIEW_BASE = `http://127.0.0.1:${PREVIEW_PORT}`;
const FAULT_PORT = 19001;
const FAULT_BASE = `http://127.0.0.1:${FAULT_PORT}`;
const CDP_PORT = 9331;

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

const fault429Server = http.createServer((req, res) => {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, Accept');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PUT, PATCH, DELETE, OPTIONS');
  if (req.method === 'OPTIONS') {
    res.writeHead(204);
    res.end();
    return;
  }
  res.writeHead(429, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify({
    detail: 'Bạn thao tác quá nhanh, vui lòng thử lại sau 30 giây.',
    retry_after: 30
  }));
});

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
  async checkOverflowBoth() {
    await this.setViewport(360, 800);
    const ok360 = await this.eval(`document.documentElement.scrollWidth <= window.innerWidth`);
    await this.setViewport(393, 852);
    const ok393 = await this.eval(`document.documentElement.scrollWidth <= window.innerWidth`);
    return { ok360, ok393, ok: ok360 && ok393 };
  }
  close() { try { this.ws.close(); } catch {} }
}

async function main() {
  await new Promise((resolve) => fault429Server.listen(FAULT_PORT, '127.0.0.1', resolve));
  const previewProc = spawn('cmd.exe', ['/c', `npx.cmd vite preview --host 127.0.0.1 --port ${PREVIEW_PORT} --strictPort`], {
    cwd: FRONTEND_DIR,
    stdio: ['ignore', 'pipe', 'pipe']
  });
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-w3-full-'));
  let browserProc = null;
  let cdp = null;

  const preview404s = [];
  const consoleExceptions = [];
  const report = {};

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

    // =========================================================================
    // W3-E2E-01: Bản đồ & Marker (map.html)
    // =========================================================================
    await cdp.setViewport(393, 852);
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/map.html` });
    await cdp.waitForExpr(`document.querySelectorAll('.tw-map-marker').length >= 3 && document.querySelectorAll('path.leaflet-interactive').length >= 1`, 12000);
    await cdp.eval(`localStorage.clear(); sessionStorage.clear();`);
    await cdp.send('Page.reload');
    await cdp.waitForExpr(`document.querySelectorAll('.tw-map-marker').length >= 3`, 12000);

    await cdp.eval(`
      sessionStorage.setItem('tripwise_mock_gps_location', JSON.stringify({ latitude: 11.9306, longitude: 108.4299, accuracy_meters: 15, is_mock: true }));
      document.getElementById('btnLocate').click();
    `);
    await cdp.waitForExpr(`document.querySelectorAll('.tw-user-dot').length === 1`, 6000);
    await cdp.eval(`document.querySelector('.map-day-pill[data-day-filter="ALL"]').click();`);
    await sleep(250);
    const mapData = await cdp.eval(`({
      mapHeight: Math.round(document.getElementById('tripwiseLeafletMap').getBoundingClientRect().height),
      allMarkers: document.querySelectorAll('.tw-map-marker').length,
      polylines: document.querySelectorAll('path.leaflet-interactive').length,
      hasUserDot: document.querySelectorAll('.tw-user-dot').length === 1
    })`);
    const mapOv = await cdp.checkOverflowBoth();

    report.W3_E2E_01 = {
      pass: mapData.mapHeight >= 260 && mapData.allMarkers >= 8 && mapData.polylines >= 3 && mapData.hasUserDot && mapOv.ok,
      mapData,
      ov: mapOv
    };

    // =========================================================================
    // W3-E2E-02: Gom nhóm (QR + Copy/Share + Join via ?join_code=TW-DL88)
    // =========================================================================
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/itinerary.html` });
    await cdp.waitForExpr(`Boolean(document.getElementById('twGroupInviteModal'))`, 10000);
    await cdp.eval(`document.getElementById('btnOpenGroupInvite').click();`);
    await cdp.waitForExpr(`(document.getElementById('twGroupQrImg')?.src || '').startsWith('data:image/png;base64,')`, 8000);
    await cdp.eval(`document.getElementById('btnGroupCopyLink').click();`);
    await sleep(150);
    const groupInviteState = await cdp.eval(`({
      code: document.getElementById('twGroupInviteCode')?.textContent.trim(),
      qrOffline: (document.getElementById('twGroupQrImg')?.src || '').startsWith('data:image/png;base64,'),
      copyLbl: document.getElementById('lblGroupCopyLink')?.textContent.trim()
    })`);

    await cdp.eval(`localStorage.setItem('tripwise_user', JSON.stringify({ user_id: 'usr_w3_member', full_name: 'Gia Bảo QA', avatar_url: '../../images/avatars/render_1376_4347.png' }));`);
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/home.html?join_code=TW-DL88` });
    await cdp.waitForExpr(`document.getElementById('paneGroupJoin')?.classList.contains('active')`, 8000);
    await cdp.eval(`document.getElementById('btnSubmitJoinCode').click();`);
    await cdp.waitForExpr(`document.querySelectorAll('#twGroupMembersList .tw-member-row').length === 4`, 8000);
    const groupMembersAfterJoin = await cdp.eval(`document.querySelectorAll('#twGroupMembersList .tw-member-row').length`);
    const groupOv = await cdp.checkOverflowBoth();

    report.W3_E2E_02 = {
      pass: groupInviteState.code === 'TW-DL88' && groupInviteState.qrOffline && groupInviteState.copyLbl === 'Đã sao chép!' && groupMembersAfterJoin === 4 && groupOv.ok,
      groupInviteState,
      groupMembersAfterJoin,
      ov: groupOv
    };

    // =========================================================================
    // W3-E2E-03: GPS Check-in (> 300m block, <= 300m pass 3/4 -> 4/4, reload dedupe)
    // =========================================================================
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/itinerary.html` });
    await cdp.waitForExpr(`Boolean(document.getElementById('btnMockGpsFar')) && document.querySelectorAll('.btn-itin-checkin').length >= 2`, 10000);

    await cdp.eval(`
      document.getElementById('btnMockGpsFar').click();
      document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]').click();
    `);
    await cdp.waitForExpr(`(document.getElementById('itineraryCheckinToast')?.textContent || '').includes('300m')`, 8000);
    const farToast = await cdp.eval(`document.getElementById('itineraryCheckinToast')?.textContent.trim()`);

    await cdp.eval(`
      document.getElementById('btnMockGpsNear').click();
      document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]').click();
    `);
    await cdp.waitForExpr(`document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.classList.contains('is-checked-in')`, 8000);
    await cdp.send('Page.reload');
    await cdp.waitForExpr(`document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.classList.contains('is-checked-in')`, 10000);
    const checkinReload = await cdp.eval(`({
      btnText: document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.textContent.trim(),
      disabled: Boolean(document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.disabled),
      progress: document.querySelector('.itin-checkin-progress[data-progress-for="item_d1_01"] span')?.textContent.trim()
    })`);
    const checkinOv = await cdp.checkOverflowBoth();

    report.W3_E2E_03 = {
      pass: farToast.includes('300m') && checkinReload.btnText === 'Đã Check-in ✓' && checkinReload.disabled && checkinReload.progress.includes('4/4') && checkinOv.ok,
      farToast,
      checkinReload,
      ov: checkinOv
    };

    // =========================================================================
    // W3-E2E-04: Smart Notice (Read/Unread + Resolve Conflict)
    // =========================================================================
    await cdp.eval(`document.getElementById('btnOpenNotification').click();`);
    await cdp.waitForExpr(`document.querySelectorAll('.sn-card').length === 4`, 8000);
    await cdp.eval(`document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]').click();`);
    await cdp.waitForExpr(`document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]')?.classList.contains('is-read')`, 6000);
    await cdp.eval(`document.querySelector('.btn-sn-resolve[data-resolve-notif="ntf_weather_01"]').click();`);
    await cdp.waitForExpr(`Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).some(h => h.textContent.includes('Bảo tàng Lâm Đồng'))`, 8000);
    const noticeState = await cdp.eval(`({
      trafficRead: document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]')?.classList.contains('is-read'),
      day1Stops: Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).map(h => h.textContent.trim())
    })`);
    const noticeOv = await cdp.checkOverflowBoth();

    report.W3_E2E_04 = {
      pass: noticeState.trafficRead && noticeState.day1Stops.some((t) => t.includes('Bảo tàng Lâm Đồng')) && noticeOv.ok,
      noticeState,
      ov: noticeOv
    };

    // =========================================================================
    // W3-E2E-05: Manual Edit (Reorder/Delete) + Explore/Suggestion (Filter/Add) -> Save -> Itinerary
    // =========================================================================
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/edit_plan.html?tab=manual` });
    await cdp.waitForExpr(`document.querySelectorAll('#manualStopsList .manual-stop-card-v3').length >= 3`, 10000);
    const editBefore = await cdp.eval(`Array.from(document.querySelectorAll('#manualStopsList .manual-stop-name')).map(e => e.textContent.trim())`);

    // Move stop #2 UP to #1, and delete stop #3
    await cdp.eval(`
      document.querySelector('.btn-manual-move[data-move-dir="up"][data-idx="1"]').click();
      document.querySelector('.btn-stop-delete[data-delete-idx="2"]').click();
    `);
    await sleep(200);
    const editAfterReorderDel = await cdp.eval(`Array.from(document.querySelectorAll('#manualStopsList .manual-stop-name')).map(e => e.textContent.trim())`);
    const editOv = await cdp.checkOverflowBoth();

    // Click "+ Thêm / Thay thế từ Explore" -> opens suggestion.html
    await cdp.eval(`document.getElementById('btnAddStop').click();`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/suggestion.html') && document.querySelectorAll('.explore-place-card').length >= 6`, 10000);

    // Filter by "Cà phê chill" + search "Túi Mơ To"
    await cdp.eval(`document.querySelector('.explore-cat-pill[data-explore-cat="shopping_cafe"]').click();`);
    await sleep(250);
    const filteredCafeCount = await cdp.eval(`document.querySelectorAll('.explore-place-card').length`);
    const suggestionOv = await cdp.checkOverflowBoth();

    // Verify CTA button not covered by BottomBar at 360x800
    await cdp.setViewport(360, 800);
    await cdp.eval(`window.scrollTo(0, document.body.scrollHeight);`);
    await sleep(150);
    const exploreCtaCheck = await cdp.eval(`(() => {
      const btnRect = document.getElementById('btnApplyAlternative').getBoundingClientRect();
      const navRect = document.querySelector('.bottom-nav-static-container').getBoundingClientRect();
      return { btnBottom: Math.round(btnRect.bottom), navTop: Math.round(navRect.top), notCovered: btnRect.bottom <= navRect.top + 4 };
    })()`);

    // Click "Thêm vào lịch trình" on Túi Mơ To -> returns to edit_plan.html -> click "Lưu thay đổi" -> itinerary.html
    await cdp.eval(`document.querySelector('.btn-explore-quick-add').click();`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/edit_plan.html') && Array.from(document.querySelectorAll('#manualStopsList .manual-stop-name')).some(e => e.textContent.includes('Túi Mơ To'))`, 10000);

    await cdp.eval(`document.getElementById('btnManualSubmit').click();`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/itinerary.html') && Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).some(h => h.textContent.includes('Túi Mơ To'))`, 10000);
    const finalItinStops = await cdp.eval(`Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).map(h => h.textContent.trim())`);

    report.W3_E2E_05 = {
      pass:
        editAfterReorderDel[0] === editBefore[1] &&
        editAfterReorderDel.length === editBefore.length - 1 &&
        filteredCafeCount >= 1 &&
        exploreCtaCheck.notCovered &&
        finalItinStops[0] === editBefore[1] &&
        finalItinStops.some((t) => t.includes('Túi Mơ To')) &&
        editOv.ok &&
        suggestionOv.ok,
      editBefore,
      editAfterReorderDel,
      filteredCafeCount,
      exploreCtaCheck,
      finalItinStops,
      ov: { edit: editOv, suggestion: suggestionOv }
    };

    // =========================================================================
    // W3-E2E-06: Edge Case & HTTP 429 Rate Limit on Week 3 Manual Edit + Overflow check
    // =========================================================================
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/edit_plan.html?tab=manual` });
    await cdp.waitForExpr(`document.querySelectorAll('#manualStopsList .manual-stop-card-v3').length >= 2`, 10000);
    await cdp.eval(`
      localStorage.setItem('tripwise_use_mock_api', 'false');
      localStorage.setItem('tripwise_api_base_url', '${FAULT_BASE}');
      document.getElementById('btnManualSubmit').click();
    `);
    await cdp.waitForExpr(`document.getElementById('editPlanFeedbackBanner')?.style.display === 'block'`, 8000);
    const case429Edit = await cdp.eval(`({
      bannerText: document.getElementById('editPlanFeedbackBanner')?.textContent.trim(),
      btnReenabled: !document.getElementById('btnManualSubmit')?.disabled,
      stayedOnEdit: window.location.pathname.endsWith('/edit_plan.html')
    })`);
    const err429Ov = await cdp.checkOverflowBoth();

    // Restore mock mode
    await cdp.eval(`localStorage.removeItem('tripwise_use_mock_api'); localStorage.removeItem('tripwise_api_base_url');`);

    report.W3_E2E_06 = {
      pass: case429Edit.bannerText.includes('30 giây') && case429Edit.btnReenabled && case429Edit.stayedOnEdit && err429Ov.ok,
      case429Edit,
      ov: err429Ov
    };

    const allPass = Object.values(report).every((r) => r.pass) && preview404s.length === 0 && consoleExceptions.length === 0;

    console.log(JSON.stringify({
      allPass,
      preview404s,
      consoleExceptions,
      report
    }, null, 2));

    if (!allPass) process.exitCode = 1;
  } finally {
    if (cdp) cdp.close();
    if (browserProc) { try { browserProc.kill(); } catch {} }
    try { spawn('taskkill', ['/pid', String(previewProc.pid), '/f', '/t'], { stdio: 'ignore' }); } catch {}
    fault429Server.close();
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => {
  console.error('W3 FULL E2E FATAL:', err);
  process.exit(1);
});
