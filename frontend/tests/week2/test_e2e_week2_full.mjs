/**
 * TripWise - Week 2 Full QA E2E Verification Suite (E2E-01 -> E2E-06)
 * Runs against `vite preview` (dist/) across 393x852 and 360x800 mobile viewports,
 * plus an embedded fault-injection HTTP server for HTTP 401, 429, Timeout & Network Error.
 */
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const PREVIEW_PORT = 4178;
const PREVIEW_BASE = `http://127.0.0.1:${PREVIEW_PORT}`;
const FAULT_PORT = 18999;
const FAULT_BASE = `http://127.0.0.1:${FAULT_PORT}`;
const CDP_PORT = 9319;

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

// ---------------------------------------------------------------------------
// 1. Fault-Injection HTTP Server for E2E-06 (401, 429, Timeout)
// ---------------------------------------------------------------------------
let faultMode = '429';
const faultServer = http.createServer((req, res) => {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, Accept');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PUT, PATCH, DELETE, OPTIONS');

  if (req.method === 'OPTIONS') {
    res.writeHead(204);
    res.end();
    return;
  }

  if (faultMode === '429') {
    res.writeHead(429, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({
      error: {
        code: 'RATE_LIMIT_EXCEEDED',
        message: 'Bạn thao tác quá nhanh, vui lòng thử lại sau 30 giây.',
        retry_after: 30
      }
    }));
    return;
  }

  if (faultMode === '401') {
    res.writeHead(401, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({
      error: {
        code: 'UNAUTHORIZED',
        message: 'Phiên đăng nhập đã hết hạn, vui lòng đăng nhập lại.'
      }
    }));
    return;
  }

  if (faultMode === 'timeout') {
    // Hang intentionally so AbortController triggers timeout
    setTimeout(() => {
      if (!res.writableEnded) {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end('{}');
      }
    }, 15000);
    return;
  }

  res.writeHead(200, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify({ status: 'ok' }));
});

// ---------------------------------------------------------------------------
// 2. Start `vite preview` against dist/
// ---------------------------------------------------------------------------
async function waitForHttp(url, timeoutMs = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const r = await fetch(url);
      if (r.ok || r.status === 404) return true;
    } catch {
      // retry
    }
    await sleep(250);
  }
  throw new Error(`Timed out waiting for ${url}`);
}

function startVitePreview() {
  const proc = spawn('cmd.exe', ['/c', `npx.cmd vite preview --host 127.0.0.1 --port ${PREVIEW_PORT} --strictPort`], {
    cwd: FRONTEND_DIR,
    stdio: ['ignore', 'pipe', 'pipe']
  });
  return proc;
}

// ---------------------------------------------------------------------------
// 3. Minimal CDP Client
// ---------------------------------------------------------------------------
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
        const arr = this.listeners.get(msg.method) || [];
        arr.forEach((fn) => fn(msg.params));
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
    const res = await this.send('Runtime.evaluate', {
      expression,
      awaitPromise: true,
      returnByValue: true
    });
    if (res.exceptionDetails) {
      throw new Error(`JS Eval Exception: ${JSON.stringify(res.exceptionDetails)}`);
    }
    return res.result ? res.result.value : undefined;
  }
  async setViewport(width, height) {
    await this.send('Emulation.setDeviceMetricsOverride', {
      width,
      height,
      deviceScaleFactor: 2,
      mobile: true
    });
    await sleep(120);
  }
  async goto(url) {
    await this.send('Page.navigate', { url });
    await this.waitForExpr('document.readyState === "complete"', 15000);
    await sleep(250);
  }
  async waitForExpr(expr, timeoutMs = 15000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      try {
        const val = await this.eval(`Boolean(${expr})`);
        if (val) return true;
      } catch {
        // ignore transient eval error during navigation
      }
      await sleep(150);
    }
    throw new Error(`waitForExpr timed out: ${expr}`);
  }
  async checkOverflowBoth() {
    await this.setViewport(393, 852);
    const vp393 = await this.eval(`({
      sw: document.documentElement.scrollWidth,
      iw: window.innerWidth,
      ok: document.documentElement.scrollWidth <= window.innerWidth
    })`);
    await this.setViewport(360, 800);
    const vp360 = await this.eval(`({
      sw: document.documentElement.scrollWidth,
      iw: window.innerWidth,
      ok: document.documentElement.scrollWidth <= window.innerWidth
    })`);
    await this.setViewport(393, 852);
    return { vp393, vp360, ok: vp393.ok && vp360.ok };
  }
  close() {
    try { this.ws.close(); } catch {}
  }
}

async function main() {
  await new Promise((resolve) => faultServer.listen(FAULT_PORT, '127.0.0.1', resolve));
  const previewProc = startVitePreview();
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-qa-w2-'));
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
      const status = params.response?.status;
      if (url.startsWith(PREVIEW_BASE) && status === 404) {
        preview404s.push({ url, status });
      }
    });
    cdp.on('Runtime.exceptionThrown', (params) => {
      consoleExceptions.push(params.exceptionDetails?.text || 'Unknown exception');
    });

    await cdp.setViewport(393, 852);

    // =========================================================================
    // E2E-01: Auth & Phiên đăng nhập (intro -> register -> home -> profile -> logout -> login)
    // =========================================================================
    await cdp.goto(`${PREVIEW_BASE}/src/screens/auth/intro.html`);
    const introOv = await cdp.checkOverflowBoth();

    await cdp.goto(`${PREVIEW_BASE}/src/screens/auth/register.html`);
    await cdp.eval(`localStorage.clear(); sessionStorage.clear();`);
    const regOv = await cdp.checkOverflowBoth();
    await cdp.eval(`
      document.getElementById('reg-name').value = 'QA Reviewer';
      document.getElementById('reg-email').value = 'qa.week2@tripwise.vn';
      document.getElementById('reg-pwd').value = 'TripWise123';
      document.getElementById('reg-confirm-pwd').value = 'TripWise123';
      document.getElementById('registerForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/home.html')`, 10000);
    await cdp.waitForExpr(`Boolean(localStorage.getItem('tripwise_token'))`, 5000);
    const tokenAfterReg = await cdp.eval(`localStorage.getItem('tripwise_token')`);
    const homeOvAfterReg = await cdp.checkOverflowBoth();

    await cdp.goto(`${PREVIEW_BASE}/src/screens/account/profile.html`);
    await cdp.waitForExpr(`document.body.innerText.includes('QA Reviewer')`, 8000);
    const profileSynced = await cdp.eval(`({
      hasName: document.querySelector('.profile-full-name')?.textContent?.includes('QA Reviewer') || false,
      hasEmail: document.querySelector('#modalChangeProfile input[type="email"]')?.value === 'qa.week2@tripwise.vn'
    })`);
    const profileOv = await cdp.checkOverflowBoth();

    // Logout & re-login via login.html
    await cdp.goto(`${PREVIEW_BASE}/src/screens/auth/login.html`);
    await cdp.eval(`localStorage.removeItem('tripwise_token'); localStorage.removeItem('tripwise_user');`);
    const loginOv = await cdp.checkOverflowBoth();
    await cdp.eval(`
      document.getElementById('login-identity').value = 'minh.anh@tripwise.vn';
      document.getElementById('login-pwd').value = '123456';
      document.getElementById('loginForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/home.html')`, 10000);
    const tokenAfterLogin = await cdp.eval(`localStorage.getItem('tripwise_token')`);

    report.E2E_01 = {
      pass: Boolean(tokenAfterReg && tokenAfterLogin && profileSynced.hasName && profileSynced.hasEmail && introOv.ok && regOv.ok && homeOvAfterReg.ok && profileOv.ok && loginOv.ok),
      tokenSaved: Boolean(tokenAfterReg && tokenAfterLogin),
      profileSynced,
      viewports: { intro: introOv, register: regOv, login: loginOv, home: homeOvAfterReg, profile: profileOv }
    };

    // =========================================================================
    // E2E-02: Validation Form plan.html (empty dest, end < start, low/empty budget)
    // =========================================================================
    await cdp.goto(`${PREVIEW_BASE}/src/screens/trip/plan.html`);
    await cdp.waitForExpr(`Boolean(document.getElementById('planTripPageForm'))`, 8000);

    // Case 2a: Empty destination + end < start + empty budget
    await cdp.eval(`
      document.getElementById('planDestination').value = '';
      document.getElementById('planDates').value = '18/12/2026 - 12/12/2026';
      document.getElementById('planBudget').value = '';
      document.getElementById('planTripPageForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await sleep(250);
    const valCaseA = await cdp.eval(`({
      stayedOnPlan: window.location.pathname.endsWith('/plan.html'),
      errDest: document.getElementById('errPlanDestination')?.textContent.trim() || '',
      errDates: document.getElementById('errPlanDates')?.textContent.trim() || '',
      errBudget: document.getElementById('errPlanBudget')?.textContent.trim() || ''
    })`);

    // Case 2b: Low budget (50.000 VNĐ < 200.000 VNĐ)
    await cdp.eval(`
      document.getElementById('planDestination').value = 'Đà Lạt, Lâm Đồng';
      document.getElementById('planDates').value = '12/12/2026 - 14/12/2026';
      document.getElementById('planBudget').value = '50000';
      document.getElementById('planTripPageForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await sleep(250);
    const valCaseB = await cdp.eval(`({
      stayedOnPlan: window.location.pathname.endsWith('/plan.html'),
      errBudgetLow: document.getElementById('errPlanBudget')?.textContent.trim() || ''
    })`);
    const planErrOv = await cdp.checkOverflowBoth();

    report.E2E_02 = {
      pass: Boolean(
        valCaseA.stayedOnPlan &&
        valCaseA.errDest.length > 0 &&
        valCaseA.errDates.length > 0 &&
        valCaseA.errBudget.length > 0 &&
        valCaseB.stayedOnPlan &&
        valCaseB.errBudgetLow.includes('200.000') &&
        planErrOv.ok
      ),
      valCaseA,
      valCaseB,
      viewports: planErrOv
    };

    // =========================================================================
    // E2E-03: Generate -> Loading -> Proposal Preview (Match %, 6 budget, warnings, checklist, days)
    // =========================================================================
    await cdp.eval(`
      document.getElementById('planTripName').value = 'Đà Lạt Mùa Đông QA';
      document.getElementById('planDestination').value = 'Đà Lạt, Lâm Đồng';
      document.getElementById('planDates').value = '12/12/2026 - 14/12/2026';
      document.getElementById('planBudget').value = '2500000';
      document.getElementById('planTripPageForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await sleep(120);
    const sawPlanLoading = await cdp.eval(`
      document.getElementById('planAiLoadingOverlay')?.classList.contains('active') ||
      window.location.pathname.endsWith('/proposal.html')
    `);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/proposal.html')`, 10000);
    await cdp.waitForExpr(`document.querySelectorAll('#propBudgetLegendGrid .prop-legend-item').length === 6`, 10000);

    const proposalData = await cdp.eval(`({
      url: window.location.href,
      title: document.getElementById('proposalPageTitle')?.textContent.trim() || '',
      matchPct: document.getElementById('proposalMatchText')?.textContent.trim() || '',
      statusPill: document.getElementById('proposalStatusPill')?.textContent.trim() || '',
      budgetCategories: document.querySelectorAll('#propBudgetLegendGrid .prop-legend-item').length,
      warningsCount: document.querySelectorAll('#proposalWarningsList .prop-warning-card').length,
      checklistCount: document.querySelectorAll('#proposalChecklistList .prop-checklist-row').length,
      dayTabsCount: document.querySelectorAll('#proposalDayTabs .prop-day-tab').length,
      day1Cards: document.querySelectorAll('#proposalTimelineWrap .prop-timeline-card').length
    })`);
    const proposalOv = await cdp.checkOverflowBoth();

    report.E2E_03 = {
      pass: Boolean(
        sawPlanLoading &&
        proposalData.matchPct.includes('%') &&
        proposalData.budgetCategories === 6 &&
        proposalData.warningsCount >= 1 &&
        proposalData.checklistCount >= 1 &&
        proposalData.dayTabsCount >= 2 &&
        proposalData.day1Cards >= 2 &&
        proposalOv.ok
      ),
      sawPlanLoading,
      proposalData,
      viewports: proposalOv
    };

    // =========================================================================
    // E2E-04: Re-planning Loop on proposal.html
    // =========================================================================
    await cdp.eval(`document.getElementById('btnOpenReplanModal').click();`);
    await cdp.waitForExpr(`document.getElementById('modalReplanFeedback')?.classList.contains('active')`, 5000);
    await cdp.eval(`
      const chips = document.querySelectorAll('#replanReasonChipsWrap .replan-reason-chip');
      if (chips[0]) chips[0].click();
      if (chips[1]) chips[1].click();
      const ta = document.getElementById('replanCustomFeedback');
      if (ta) {
        ta.value = 'Muốn lịch trình nhẹ nhàng hơn, thêm quán cà phê view đồi thông yên tĩnh.';
        ta.dispatchEvent(new Event('input', { bubbles: true }));
      }
      document.getElementById('btnSubmitReplanFeedback').click();
    `);
    await sleep(120);
    const sawReplanLoading = await cdp.eval(`
      document.getElementById('proposalAiLoadingOverlay')?.classList.contains('active') ||
      (document.getElementById('proposalStatusPill')?.textContent || '').includes('Bản 2')
    `);
    await cdp.waitForExpr(`(document.getElementById('proposalStatusPill')?.textContent || '').includes('Bản 2')`, 10000);
    const replanResult = await cdp.eval(`({
      statusPill: document.getElementById('proposalStatusPill')?.textContent.trim() || '',
      matchPct: document.getElementById('proposalMatchText')?.textContent.trim() || '',
      replanNoteVisible: (document.getElementById('proposalStatusToast')?.textContent || '').trim()
    })`);
    const replanOv = await cdp.checkOverflowBoth();

    report.E2E_04 = {
      pass: Boolean(sawReplanLoading && replanResult.statusPill.includes('Bản 2') && replanOv.ok),
      sawReplanLoading,
      replanResult,
      viewports: replanOv
    };

    // =========================================================================
    // E2E-05: Apply -> Itinerary (ACTIVE, day switch, checklist reload) -> Home sync
    // =========================================================================
    await cdp.eval(`document.getElementById('btnApplyProposal').click();`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/itinerary.html')`, 10000);
    await cdp.waitForExpr(`document.querySelector('.itin-status-badge')?.textContent?.trim() === 'ACTIVE' && document.querySelectorAll('#itineraryChecklistList .itin-checklist-cb').length >= 1`, 10000);

    const itinDay1 = await cdp.eval(`({
      url: window.location.href,
      title: document.querySelector('.trip-name-txt')?.textContent.trim() || '',
      statusBadge: document.querySelector('.itin-status-badge')?.textContent.trim() || '',
      dayPills: document.querySelectorAll('#itineraryWeekDatesTrack .date-pill-item').length,
      day1Titles: Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).map((h) => h.textContent.trim()),
      checklistCount: document.querySelectorAll('#itineraryChecklistList input[type="checkbox"]').length
    })`);

    // Switch to Day 2 & toggle first checklist item
    await cdp.eval(`(() => {
      const pills = document.querySelectorAll('#itineraryWeekDatesTrack .date-pill-item');
      if (pills[1]) pills[1].click();
      const cb = document.querySelector('#itineraryChecklistList .itin-checklist-cb');
      if (cb && !cb.checked) cb.click();
    })()`);
    await sleep(250);
    const day2Titles = await cdp.eval(`Array.from(document.querySelectorAll('#itineraryTimelineContainer h2')).map((h) => h.textContent.trim())`);
    const itinOv = await cdp.checkOverflowBoth();

    // Reload to verify checklist persistence
    await cdp.send('Page.reload');
    await sleep(350);
    await cdp.waitForExpr(`document.getElementById('itineraryChecklistCount')?.textContent?.startsWith('1/')`, 10000);
    const persistedChecklist = await cdp.eval(`document.getElementById('itineraryChecklistCount')?.textContent.trim() || ''`);

    // Navigate to home.html and verify active trip sync
    await cdp.goto(`${PREVIEW_BASE}/src/screens/trip/home.html`);
    await cdp.waitForExpr(`document.querySelector('.upcoming-trip-card')?.getAttribute('href')?.includes('itinerary.html?trip_id=')`, 8000);
    const homeActiveSync = await cdp.eval(`({
      cardHref: document.querySelector('.upcoming-trip-card')?.getAttribute('href') || '',
      cardLabel: document.querySelector('.upcoming-trip-card .upcoming-label')?.textContent.trim() || '',
      cardTitle: document.querySelector('.upcoming-trip-card .upcoming-title')?.textContent.trim() || ''
    })`);
    const homeSyncOv = await cdp.checkOverflowBoth();

    report.E2E_05 = {
      pass: Boolean(
        itinDay1.statusBadge === 'ACTIVE' &&
        itinDay1.dayPills >= 2 &&
        day2Titles.length >= 2 &&
        day2Titles[0] !== itinDay1.day1Titles[0] &&
        persistedChecklist.startsWith('1/') &&
        homeActiveSync.cardHref.includes('itinerary.html?trip_id=') &&
        homeActiveSync.cardLabel.includes('ACTIVE') &&
        itinOv.ok &&
        homeSyncOv.ok
      ),
      itinDay1,
      day2Titles,
      persistedChecklist,
      homeActiveSync,
      viewports: { itinerary: itinOv, home: homeSyncOv }
    };

    // =========================================================================
    // E2E-06: HTTP 429, HTTP 401 -> login.html redirect, Timeout (408), Network Error
    // =========================================================================
    // 6a. HTTP 429 on plan.html in Real API mode
    faultMode = '429';
    await cdp.goto(`${PREVIEW_BASE}/src/screens/trip/plan.html`);
    await cdp.waitForExpr(`Boolean(document.getElementById('planTripPageForm'))`, 8000);
    await cdp.eval(`
      localStorage.setItem('tripwise_use_mock_api', 'false');
      localStorage.setItem('tripwise_api_base_url', '${FAULT_BASE}');
      localStorage.setItem('tripwise_token', 'fake-jwt-for-e2e-06');
      document.getElementById('planDestination').value = 'Đà Lạt, Lâm Đồng';
      document.getElementById('planDates').value = '12/12/2026 - 14/12/2026';
      document.getElementById('planBudget').value = '2500000';
      document.getElementById('planTripPageForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await cdp.waitForExpr(`document.getElementById('planSubmitErrorBanner')?.style.display === 'flex'`, 8000);
    const case429 = await cdp.eval(`({
      bannerVisible: document.getElementById('planSubmitErrorBanner')?.style.display === 'flex',
      message: document.getElementById('planSubmitErrorText')?.textContent.trim() || '',
      overlayClosed: !document.getElementById('planAiLoadingOverlay')?.classList.contains('active'),
      stayedOnPlan: window.location.pathname.endsWith('/plan.html')
    })`);
    const err429Ov = await cdp.checkOverflowBoth();

    // 6b. Network Error (unreachable closed port 18998)
    await cdp.eval(`
      localStorage.setItem('tripwise_api_base_url', 'http://127.0.0.1:18998');
      document.getElementById('planSubmitErrorBanner').style.display = 'none';
      document.getElementById('planTripPageForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await cdp.waitForExpr(`document.getElementById('planSubmitErrorBanner')?.style.display === 'flex'`, 8000);
    const caseNetwork = await cdp.eval(`({
      bannerVisible: document.getElementById('planSubmitErrorBanner')?.style.display === 'flex',
      message: document.getElementById('planSubmitErrorText')?.textContent.trim() || '',
      overlayClosed: !document.getElementById('planAiLoadingOverlay')?.classList.contains('active')
    })`);

    // 6c. Timeout (408) via real AbortController inside browser context using built api-client
    faultMode = 'timeout';
    await cdp.eval(`localStorage.setItem('tripwise_api_base_url', '${FAULT_BASE}');`);
    const caseTimeout = await cdp.eval(`(async () => {
      const mod = await import('${PREVIEW_BASE}/src/js/core/api-client.js');
      try {
        await mod.apiRequest('/api/v1/auth/me', { method: 'GET', timeoutMs: 200 });
        return { timedOut: false };
      } catch (err) {
        return { timedOut: true, status: err.status, code: err.code, message: err.message };
      }
    })()`);

    // 6d. HTTP 401 -> clears token, redirects to login.html, shows session-expired notice
    faultMode = '401';
    await cdp.eval(`
      localStorage.setItem('tripwise_api_base_url', '${FAULT_BASE}');
      localStorage.setItem('tripwise_token', 'expired-jwt-token');
      document.getElementById('planTripPageForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    `);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/login.html')`, 10000);
    await cdp.waitForExpr(`document.getElementById('authFeedbackBanner')?.style.display === 'block'`, 5000);
    const case401 = await cdp.eval(`({
      redirectedToLogin: window.location.pathname.endsWith('/login.html'),
      tokenCleared: localStorage.getItem('tripwise_token') === null,
      noticeText: document.getElementById('authFeedbackBanner')?.textContent.trim() || ''
    })`);

    // Restore mock mode cleanly
    await cdp.eval(`localStorage.removeItem('tripwise_use_mock_api'); localStorage.removeItem('tripwise_api_base_url');`);

    report.E2E_06 = {
      pass: Boolean(
        case429.bannerVisible &&
        case429.message.includes('30 giây') &&
        case429.overlayClosed &&
        err429Ov.ok &&
        caseNetwork.bannerVisible &&
        caseNetwork.message.includes('Không thể kết nối') &&
        caseNetwork.overlayClosed &&
        caseTimeout.timedOut &&
        caseTimeout.status === 408 &&
        caseTimeout.code === 'TIMEOUT' &&
        case401.redirectedToLogin &&
        case401.tokenCleared &&
        case401.noticeText.includes('hết hạn')
      ),
      case429,
      caseNetwork,
      caseTimeout,
      case401,
      viewports429: err429Ov
    };

    const allPass = Object.values(report).every((r) => r.pass) && preview404s.length === 0 && consoleExceptions.length === 0;

    console.log(JSON.stringify({
      preview404Count: preview404s.length,
      preview404s,
      consoleExceptionCount: consoleExceptions.length,
      consoleExceptions,
      allPass,
      report
    }, null, 2));

    if (!allPass) {
      process.exitCode = 1;
    }
  } finally {
    if (cdp) cdp.close();
    if (browserProc) {
      try { browserProc.kill(); } catch {}
    }
    try {
      spawn('taskkill', ['/pid', String(previewProc.pid), '/f', '/t'], { stdio: 'ignore' });
    } catch {}
    faultServer.close();
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => {
  console.error('FATAL E2E ERROR:', err);
  process.exit(1);
});
