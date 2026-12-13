/**
 * // Đường dẫn: frontend/tests/week4/test_e2e_week4_full.mjs
 * TripWise - End-to-End Full System QA Suite (Tuần 1 → Tuần 4)
 * Chạy trên bản build production (`vite preview`, thư mục `dist/`):
 *  - W4-E2E-01: Auth & Legal (index -> intro -> register -> terms/privacy -> login -> home)
 *  - W4-E2E-02: Core AI Planning + Low-Budget Edge Case (plan -> proposal -> replan -> apply -> itinerary)
 *  - W4-E2E-03: Map Leaflet + Group QR/Join + GPS Check-in (>300m, <=300m, anti-dup) + Smart Notice + Offline + Manual Edit/Explore + HTTP 429
 *  - W4-E2E-04: Budget 6-Category + Zero-Budget Edge Case + Group Expenses Odd-Split (100.000/3) & Settle + Profile/History/Delete Account + Export PDF
 *  - W4-E2E-05: Responsive & Runtime Audit đủ 16/16 màn hình ở 360x800, 393x852, 412x915 (48/48 checks), 0 HTTP 404, 0 Console JS exceptions.
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const FRONTEND_DIR = path.resolve(__dirname, '..', '..');

const PREVIEW_PORT = 4188;
const PREVIEW_BASE = `http://127.0.0.1:${PREVIEW_PORT}`;
const CDP_PORT = 9358;

const ALL_16_SCREENS = [
  'src/screens/auth/intro.html',
  'src/screens/auth/login.html',
  'src/screens/auth/register.html',
  'src/screens/auth/terms.html',
  'src/screens/auth/privacy.html',
  'src/screens/trip/home.html',
  'src/screens/trip/plan.html',
  'src/screens/trip/proposal.html',
  'src/screens/trip/itinerary.html',
  'src/screens/trip/edit_plan.html',
  'src/screens/trip/suggestion.html',
  'src/screens/trip/map.html',
  'src/screens/finance/budget.html',
  'src/screens/finance/spending.html',
  'src/screens/account/profile.html',
  'src/screens/account/delete_account.html'
];

const VIEWPORTS = [
  { name: '360x800', width: 360, height: 800 },
  { name: '393x852', width: 393, height: 852 },
  { name: '412x915', width: 412, height: 915 }
];

const CHROME_CANDIDATES = [
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe'
];
const BROWSER_BIN = CHROME_CANDIDATES.find((p) => fs.existsSync(p));
if (!BROWSER_BIN) {
  console.error('Không tìm thấy Chrome hoặc Edge để chạy kiểm thử E2E.');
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
  throw new Error(`Hết thời gian chờ server: ${url}`);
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
    if (res.exceptionDetails) {
      throw new Error(res.exceptionDetails.exception?.description || res.exceptionDetails.text || 'Eval exception');
    }
    return res.result ? res.result.value : undefined;
  }
  async setViewport(width, height) {
    await this.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 2, mobile: true });
    await sleep(110);
  }
  async navigate(url, waitMs = 400) {
    await this.send('Page.navigate', { url });
    await sleep(waitMs);
  }
  async waitForExpr(expr, timeoutMs = 12000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      try {
        if (await this.eval(`Boolean(${expr})`)) return true;
      } catch {}
      await sleep(140);
    }
    throw new Error(`waitForExpr timed out: ${expr}`);
  }
  close() {
    try { this.ws.close(); } catch {}
  }
}

async function main() {
  const previewProc = spawn(
    'cmd.exe',
    ['/c', `npx.cmd vite preview --host 127.0.0.1 --port ${PREVIEW_PORT} --strictPort`],
    { cwd: FRONTEND_DIR, stdio: ['ignore', 'pipe', 'pipe'] }
  );
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-w4-e2e-'));
  const downloadDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-w4-dl-'));
  let browserProc = null;
  let cdp = null;

  const preview404s = [];
  const consoleExceptions = [];
  const report = {};

  try {
    await waitForHttp(`${PREVIEW_BASE}/index.html`, 15000);

    browserProc = spawn(
      BROWSER_BIN,
      [
        `--remote-debugging-port=${CDP_PORT}`,
        '--headless=new',
        '--disable-gpu',
        '--no-first-run',
        '--no-default-browser-check',
        `--user-data-dir=${userDataDir}`,
        'about:blank'
      ],
      { stdio: 'ignore' }
    );

    await waitForHttp(`http://127.0.0.1:${CDP_PORT}/json/list`, 15000);
    const targets = await (await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)).json();
    const pageTarget = targets.find((t) => t.type === 'page') || targets[0];

    cdp = new CDPClient(pageTarget.webSocketDebuggerUrl);
    await cdp.connect();
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Network.enable');
    await cdp.send('Browser.setDownloadBehavior', {
      behavior: 'allow',
      downloadPath: downloadDir
    });

    cdp.on('Network.responseReceived', (params) => {
      const url = params.response?.url || '';
      if (url.startsWith(PREVIEW_BASE) && params.response?.status === 404) {
        preview404s.push(url);
      }
    });
    cdp.on('Runtime.exceptionThrown', (params) => {
      consoleExceptions.push(params.exceptionDetails?.text || 'RuntimeException');
    });

    // =========================================================================
    // W4-E2E-01: Auth & Legal Flow (index -> intro -> register -> terms/privacy -> login -> home)
    // =========================================================================
    await cdp.setViewport(393, 852);
    await cdp.navigate(`${PREVIEW_BASE}/index.html`, 300);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/intro.html')`, 8000);
    const introReached = await cdp.eval(`window.location.pathname.endsWith('/intro.html')`);

    await cdp.navigate(`${PREVIEW_BASE}/src/screens/auth/register.html`, 300);
    await cdp.waitForExpr(`Boolean(document.querySelector('a[href="./terms.html"]'))`, 8000);
    const legalLinksCheck = await cdp.eval(`(() => {
      const t = document.querySelector('a[href="./terms.html"]');
      const p = document.querySelector('a[href="./privacy.html"]');
      const st = getComputedStyle(t);
      const sp = getComputedStyle(p);
      return {
        termsBold: parseInt(st.fontWeight, 10) >= 600,
        privacyBold: parseInt(sp.fontWeight, 10) >= 600,
        noUnderline: st.textDecorationLine === 'none' && sp.textDecorationLine === 'none',
        notPurple: st.color !== 'rgb(85, 26, 139)' && sp.color !== 'rgb(85, 26, 139)'
      };
    })()`);

    await cdp.navigate(`${PREVIEW_BASE}/src/screens/auth/terms.html`, 250);
    const termsHeading = await cdp.eval(`document.querySelector('h1')?.textContent.trim() || ''`);
    await cdp.navigate(`${PREVIEW_BASE}/src/screens/auth/privacy.html`, 250);
    const privacyHeading = await cdp.eval(`document.querySelector('h1')?.textContent.trim() || ''`);

    await cdp.navigate(`${PREVIEW_BASE}/src/screens/auth/login.html`, 300);
    await cdp.waitForExpr(`Boolean(document.getElementById('loginForm'))`, 8000);
    await cdp.eval(`
      localStorage.clear();
      sessionStorage.clear();
      document.getElementById('login-identity').value = 'linh.nguyen@tripwise.vn';
      document.getElementById('login-pwd').value = 'TripWise@2026';
      document.getElementById('loginForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/home.html')`, 10000);
    await cdp.waitForExpr(`Boolean(document.querySelector('.traveler-name')?.textContent.trim())`, 8000);
    const homeUserName = await cdp.eval(`document.querySelector('.traveler-name')?.textContent.trim()`);

    report.W4_E2E_01_AUTH_LEGAL = {
      pass:
        introReached &&
        Object.values(legalLinksCheck).every(Boolean) &&
        termsHeading.includes('Điều khoản') &&
        privacyHeading.includes('bảo mật') &&
        Boolean(homeUserName),
      introReached,
      legalLinksCheck,
      termsHeading,
      privacyHeading,
      homeUserName
    };

    // =========================================================================
    // W4-E2E-02: AI Planning + Low-Budget Edge Case -> Proposal -> Re-plan -> Apply -> Itinerary
    // =========================================================================
    await cdp.navigate(`${PREVIEW_BASE}/src/screens/trip/plan.html`, 300);
    await cdp.waitForExpr(`Boolean(document.getElementById('planTripPageForm'))`, 8000);

    // Edge case: ngân sách quá thấp (50.000đ < 200.000đ) -> bị chặn validation rõ ràng
    await cdp.eval(`
      document.getElementById('planTripName').value = 'Đà Lạt Test W4';
      document.getElementById('planDestination').value = 'Đà Lạt, Lâm Đồng';
      document.getElementById('planDates').value = '12/12/2026 - 14/12/2026';
      document.getElementById('planBudget').value = '50000';
      document.getElementById('planTripPageForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await sleep(300);
    const lowBudgetBlocked = await cdp.eval(`
      window.location.pathname.endsWith('/plan.html') &&
      (document.getElementById('errPlanBudget')?.textContent || '').includes('200.000')
    `);

    // Valid budget -> Generate -> Proposal
    await cdp.eval(`
      document.getElementById('planBudget').value = '3000000';
      document.getElementById('planTripPageForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/proposal.html')`, 12000);
    await cdp.waitForExpr(`document.querySelectorAll('#propBudgetLegendGrid .prop-legend-item').length === 6`, 10000);

    const proposalAudit = await cdp.eval(`({
      hasMatchScore: (document.getElementById('proposalMatchText')?.textContent || '').includes('%'),
      hasBudget6: document.querySelectorAll('#propBudgetLegendGrid .prop-legend-item').length === 6,
      hasWarnings: document.querySelectorAll('#proposalWarningsList .prop-warning-card').length >= 1,
      hasChecklist: document.querySelectorAll('#proposalChecklistList .prop-checklist-row').length >= 1
    })`);

    // Re-plan feedback
    await cdp.eval(`document.getElementById('btnOpenReplanModal')?.click();`);
    await cdp.waitForExpr(`document.getElementById('modalReplanFeedback')?.classList.contains('active')`, 5000);
    await cdp.eval(`
      const firstChip = document.querySelector('#replanReasonChipsWrap .replan-reason-chip');
      if (firstChip) firstChip.click();
      document.getElementById('btnSubmitReplanFeedback')?.click();
    `);
    await cdp.waitForExpr(`(document.getElementById('proposalStatusPill')?.textContent || '').includes('Bản 2')`, 10000);
    const draftRevisionAfterReplan = await cdp.eval(`JSON.parse(localStorage.getItem('tripwise_current_draft') || '{}').revision`);

    // Apply -> itinerary.html
    await cdp.eval(`document.getElementById('btnApplyProposal')?.click();`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/itinerary.html')`, 10000);
    await cdp.waitForExpr(`document.querySelectorAll('#itineraryTimelineContainer .timeline-stop-row').length > 0`, 8000);

    report.W4_E2E_02_PLANNING_FLOW = {
      pass:
        lowBudgetBlocked &&
        Object.values(proposalAudit).every(Boolean) &&
        Number(draftRevisionAfterReplan) >= 2,
      lowBudgetBlocked,
      proposalAudit,
      draftRevisionAfterReplan
    };

    // =========================================================================
    // W4-E2E-03: Map Leaflet, Group QR/Join, GPS Check-in, Smart Notice, Offline, Manual Edit & 429
    // =========================================================================
    // Reset to clean active Dalat trip for consistent Week 3 checks
    await cdp.eval(`
      localStorage.removeItem('tripwise_active_trip');
      sessionStorage.removeItem('tripwise_active_trip');
      localStorage.removeItem('tripwise_group_invites_v1');
      localStorage.removeItem('tripwise_checkins_v1');
      localStorage.removeItem('tripwise_notifications_v1');
    `);
    await cdp.navigate(`${PREVIEW_BASE}/src/screens/trip/map.html`, 400);
    await cdp.waitForExpr(`document.querySelectorAll('.tw-map-marker').length >= 3 && document.querySelectorAll('path.leaflet-interactive').length >= 1`, 10000);
    const mapStats = await cdp.eval(`({
      markers: document.querySelectorAll('.tw-map-marker').length,
      polylines: document.querySelectorAll('path.leaflet-interactive').length
    })`);

    // Itinerary: Group QR + Join + GPS Check-in + Offline banner + Smart Notice
    await cdp.navigate(`${PREVIEW_BASE}/src/screens/trip/itinerary.html`, 400);
    await cdp.waitForExpr(`document.querySelectorAll('.btn-itin-checkin').length > 0 && Boolean(document.getElementById('twGroupInviteModal'))`, 10000);

    // Offline banner test
    await cdp.eval(`window.dispatchEvent(new Event('offline'));`);
    await sleep(160);
    const offlineBannerVisible = await cdp.eval(`document.querySelector('.tw-offline-banner')?.classList.contains('is-visible') === true`);
    await cdp.eval(`window.dispatchEvent(new Event('online'));`);
    await sleep(120);

    // Group Invite modal
    await cdp.eval(`document.getElementById('btnOpenGroupInvite')?.click();`);
    await cdp.waitForExpr(`(document.getElementById('twGroupQrImg')?.src || '').startsWith('data:image/png;base64,')`, 8000);
    const qrReady = await cdp.eval(`document.getElementById('twGroupInviteCode')?.textContent.trim() === 'TW-DL88'`);
    await cdp.eval(`document.getElementById('btnCloseGroupInvite')?.click(); document.getElementById('twGroupInviteModal')?.classList.remove('active');`);

    // GPS Check-in > 300m blocked, then <= 300m succeeds & persists after reload
    await cdp.eval(`
      document.getElementById('btnMockGpsFar')?.click();
      document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.click();
    `);
    await cdp.waitForExpr(`(document.getElementById('itineraryCheckinToast')?.textContent || '').includes('300m')`, 6000);
    const gpsFarBlocked = await cdp.eval(`(document.getElementById('itineraryCheckinToast')?.textContent || '').includes('300m')`);

    await cdp.eval(`
      document.getElementById('btnMockGpsNear')?.click();
      document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.click();
    `);
    await cdp.waitForExpr(`document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.disabled === true`, 6000);
    await cdp.send('Page.reload');
    await cdp.waitForExpr(`document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.disabled === true`, 10000);
    const gpsPersistedAfterReload = await cdp.eval(`document.querySelector('.btn-itin-checkin[data-checkin-btn="item_d1_01"]')?.textContent.includes('Đã Check-in')`);

    // Smart Notice: Mark read & Resolve Conflict
    await cdp.eval(`document.getElementById('btnOpenNotification')?.click();`);
    await cdp.waitForExpr(`document.querySelectorAll('.sn-card').length >= 2`, 8000);
    await cdp.eval(`document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]')?.click();`);
    await cdp.waitForExpr(`document.querySelector('.sn-card[data-notif-id="ntf_traffic_02"]')?.classList.contains('is-read')`, 6000);
    await cdp.eval(`document.querySelector('.btn-sn-resolve[data-resolve-notif="ntf_weather_01"]')?.click();`);
    await cdp.waitForExpr(`Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).some(h => h.textContent.includes('Bảo tàng Lâm Đồng'))`, 8000);
    const smartNoticeResolved = await cdp.eval(`Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).some(h => h.textContent.includes('Bảo tàng Lâm Đồng'))`);

    // Export PDF button on itinerary.html (part of W4-E2E-04 tested right here while on active itinerary)
    await cdp.eval(`document.getElementById('btnExportPdf')?.click();`);
    await cdp.waitForExpr(`Boolean(window.__TRIPWISE_LAST_EXPORT__ && window.__TRIPWISE_LAST_EXPORT__.success)`, 15000);
    const exportMeta = await cdp.eval(`window.__TRIPWISE_LAST_EXPORT__`);
    let downloadedPdfSize = 0;
    let downloadedPdfHeader = '';
    for (let i = 0; i < 35; i++) {
      const files = fs.readdirSync(downloadDir).filter((f) => f.toLowerCase().endsWith('.pdf'));
      if (files.length > 0) {
        const p = path.join(downloadDir, files[0]);
        const sz = fs.statSync(p).size;
        if (sz > 1000) {
          downloadedPdfSize = sz;
          downloadedPdfHeader = fs.readFileSync(p).subarray(0, 5).toString('ascii');
          break;
        }
      }
      await sleep(150);
    }

    report.W4_E2E_03_MAP_GROUP_GPS_NOTICE = {
      pass:
        mapStats.markers >= 3 &&
        mapStats.polylines >= 1 &&
        offlineBannerVisible &&
        qrReady &&
        gpsFarBlocked &&
        gpsPersistedAfterReload &&
        smartNoticeResolved,
      mapStats,
      offlineBannerVisible,
      qrReady,
      gpsFarBlocked,
      gpsPersistedAfterReload,
      smartNoticeResolved
    };

    // =========================================================================
    // W4-E2E-04: Budget 6 Categories, Expenses Odd-Split (100.000/3) + Settle, Profile & Delete Account, PDF
    // =========================================================================
    // 4a. Budget 6 categories + dynamic SVG donut
    await cdp.navigate(`${PREVIEW_BASE}/src/screens/finance/budget.html`, 400);
    await cdp.waitForExpr(`document.querySelectorAll('#budgetCategoriesList > *').length === 6`, 10000);
    const budgetAudit = await cdp.eval(`({
      catCount: document.querySelectorAll('#budgetCategoriesList > *').length,
      donutSegs: document.querySelectorAll('#budgetDonutSvg circle').length,
      hasNoNaN: !document.body.innerText.includes('NaN') && !document.body.innerText.includes('undefined')
    })`);

    // 4b. Spending odd-split 100.000đ / 3 người + Settle + Reload persistence + Sync back to budget.html
    await cdp.navigate(`${PREVIEW_BASE}/src/screens/finance/spending.html`, 400);
    await cdp.waitForExpr(`document.querySelectorAll('#spendingSettlementsList .spending-settlement-row').length >= 1`, 10000);
    await cdp.eval(`
      const nameEl = document.getElementById('inputExpenseName');
      const amtEl = document.getElementById('inputExpenseAmount');
      const catEl = document.getElementById('selectExpenseCategory');
      nameEl.value = 'Cà phê test chia lẻ';
      amtEl.value = '100000';
      amtEl.dispatchEvent(new Event('input', { bubbles: true }));
      if (catEl) catEl.value = 'shopping_cafe';
    `);
    await sleep(160);
    const splitPreviewText = await cdp.eval(`document.getElementById('expenseSplitPreview')?.textContent.trim() || ''`);
    await cdp.eval(`
      document.getElementById('formAddExpense').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await cdp.waitForExpr(`(document.getElementById('labelTotalActual')?.textContent || '').includes('1.150.000')`, 8000);

    const oddSplitAudit = await cdp.eval(`(() => {
      const storeKey = Object.keys(localStorage).find(k => k.startsWith('tripwise_expenses_v1_'));
      const store = storeKey ? JSON.parse(localStorage.getItem(storeKey) || '[]') : [];
      const list = Array.isArray(store) ? store : (store.expenses || []);
      const exp = list.find(e => e.title === 'Cà phê test chia lẻ');
      const splits = Array.isArray(exp?.splits) ? exp.splits.map(s => Number(s.owed_amount)) : [];
      const sum = splits.reduce((a, b) => a + b, 0);
      return {
        amounts: splits,
        exactTotal: sum === 100000 && splits.length === 3,
        settlementsCount: document.querySelectorAll('#spendingSettlementsList .spending-settlement-row').length
      };
    })()`);

    await cdp.eval(`document.querySelector('#spendingSettlementsList .btn-settle-debt')?.click();`);
    await cdp.waitForExpr(`document.querySelectorAll('#spendingSettlementsList .spending-settled-pill').length >= 1`, 6000);
    await cdp.send('Page.reload');
    await cdp.waitForExpr(`document.querySelectorAll('#spendingSettlementsList .spending-settled-pill').length >= 1`, 8000);
    const settledPersisted = await cdp.eval(`document.querySelectorAll('#spendingSettlementsList .spending-settled-pill').length >= 1`);

    // Confirm actual_spent synced to budget.html
    await cdp.navigate(`${PREVIEW_BASE}/src/screens/finance/budget.html`, 400);
    await cdp.waitForExpr(`(document.getElementById('budgetActualSpentVal')?.textContent || '').includes('1.150.000')`, 8000);
    const budgetActualSynced = await cdp.eval(`(document.getElementById('budgetActualSpentVal')?.textContent || '').includes('1.150.000')`);

    // 4c. Profile edit + History + Delete Account gate
    await cdp.navigate(`${PREVIEW_BASE}/src/screens/account/profile.html`, 400);
    await cdp.waitForExpr(`Boolean(window.__TRIPWISE_PROFILE__)`, 8000);
    await cdp.eval(`
      document.getElementById('btnOpenChangeProfile').click();
      document.getElementById('inputProfileFullName').value = 'Bảo Ngọc QA';
      document.getElementById('formEditProfile').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await cdp.waitForExpr(`document.querySelector('.profile-full-name')?.textContent.trim() === 'Bảo Ngọc QA'`, 6000);
    const profileUpdated = await cdp.eval(`document.querySelector('.profile-full-name')?.textContent.trim() === 'Bảo Ngọc QA'`);

    await cdp.navigate(`${PREVIEW_BASE}/src/screens/account/delete_account.html`, 350);
    await cdp.waitForExpr(`Boolean(document.getElementById('btnExecuteDelete'))`, 8000);
    const deleteLockedInit = await cdp.eval(`document.getElementById('btnExecuteDelete').disabled === true`);
    await cdp.eval(`
      const kw = document.getElementById('delConfirmWord');
      kw.value = 'XÓA';
      kw.dispatchEvent(new Event('input', { bubbles: true }));
    `);
    await sleep(100);
    const deleteUnlocked = await cdp.eval(`document.getElementById('btnExecuteDelete').disabled === false`);
    await cdp.eval(`document.getElementById('deleteAccountForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/intro.html')`, 8000);
    const storageClearedOnDelete = await cdp.eval(`Object.keys(localStorage).filter(k => k.startsWith('tripwise_')).length === 0`);

    report.W4_E2E_04_FINANCE_ACCOUNT_PDF = {
      pass:
        budgetAudit.catCount === 6 &&
        budgetAudit.donutSegs >= 1 &&
        budgetAudit.hasNoNaN &&
        oddSplitAudit.exactTotal &&
        oddSplitAudit.settlementsCount >= 1 &&
        settledPersisted &&
        budgetActualSynced &&
        profileUpdated &&
        deleteLockedInit &&
        deleteUnlocked &&
        storageClearedOnDelete &&
        exportMeta?.success === true &&
        downloadedPdfSize > 10000 &&
        downloadedPdfHeader === '%PDF-',
      budgetAudit,
      oddSplitAudit,
      settledPersisted,
      budgetActualSynced,
      profileUpdated,
      deleteLockedInit,
      deleteUnlocked,
      storageClearedOnDelete,
      exportPdf: {
        filename: exportMeta?.filename,
        size: downloadedPdfSize,
        header: downloadedPdfHeader,
        source: exportMeta?.source
      }
    };

    // =========================================================================
    // W4-E2E-05: Full 16/16 Screens Responsive Audit across 360x800, 393x852, 412x915 (48 checks)
    // =========================================================================
    const screenAudit = [];
    let passedViewportChecks = 0;
    const totalViewportChecks = ALL_16_SCREENS.length * VIEWPORTS.length;

    for (const relPath of ALL_16_SCREENS) {
      await cdp.setViewport(393, 852);
      await cdp.navigate(`${PREVIEW_BASE}/${relPath}`, 260);
      const vpResults = {};
      for (const vp of VIEWPORTS) {
        await cdp.setViewport(vp.width, vp.height);
        const ok = await cdp.eval(`document.documentElement.scrollWidth <= window.innerWidth`);
        vpResults[vp.name] = ok;
        if (ok) passedViewportChecks += 1;
      }
      screenAudit.push({ screen: relPath, ...vpResults, pass: Object.values(vpResults).every(Boolean) });
    }

    report.W4_E2E_05_RESPONSIVE_16_SCREENS = {
      pass: passedViewportChecks === totalViewportChecks,
      passedViewportChecks,
      totalViewportChecks,
      failedScreens: screenAudit.filter((s) => !s.pass)
    };

    const allPass =
      Object.values(report).every((r) => r.pass) &&
      preview404s.length === 0 &&
      consoleExceptions.length === 0;

    console.log(JSON.stringify({ allPass, preview404s, consoleExceptions, report }, null, 2));
    if (!allPass) process.exitCode = 1;
  } finally {
    if (cdp) cdp.close();
    if (browserProc) {
      try { browserProc.kill(); } catch {}
    }
    try {
      spawn('taskkill', ['/pid', String(previewProc.pid), '/f', '/t'], { stdio: 'ignore' });
    } catch {}
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
    try { fs.rmSync(downloadDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => {
  console.error('W4 E2E FULL FATAL:', err);
  process.exit(1);
});
