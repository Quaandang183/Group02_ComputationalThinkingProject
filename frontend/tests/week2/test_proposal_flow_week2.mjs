import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import os from 'node:os';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const ROOT_DIR = path.join(FRONTEND_DIR, 'dist');
const PORT = 4176;
const CHROME_PATH = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const CDP_PORT = 9310;

const MIME_TYPES = {
  '.html': 'text/html; charset=UTF-8',
  '.css': 'text/css; charset=UTF-8',
  '.js': 'application/javascript; charset=UTF-8',
  '.json': 'application/json; charset=UTF-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon'
};

function startServer() {
  const server = http.createServer((req, res) => {
    let reqPath = decodeURI(req.url.split('?')[0].split('#')[0]);
    if (reqPath === '/' || reqPath === '') reqPath = '/index.html';
    const filePath = path.join(ROOT_DIR, reqPath);
    if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      res.writeHead(404, { 'Content-Type': 'text/plain; charset=UTF-8' });
      res.end('404 Not Found');
      return;
    }
    const ext = path.extname(filePath).toLowerCase();
    res.writeHead(200, { 'Content-Type': MIME_TYPES[ext] || 'application/octet-stream' });
    fs.createReadStream(filePath).pipe(res);
  });
  return new Promise((resolve) => server.listen(PORT, '127.0.0.1', () => resolve(server)));
}

class CDPClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.id = 1;
    this.pending = new Map();
    this.listeners = new Map();
    this.ready = new Promise((res, rej) => {
      this.ws.onopen = res;
      this.ws.onerror = rej;
    });
    this.ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
      } else if (msg.method && this.listeners.has(msg.method)) {
        for (const fn of this.listeners.get(msg.method)) fn(msg.params);
      }
    };
  }
  send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = this.id++;
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  on(method, fn) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(fn);
  }
  async eval(expression) {
    const res = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (res.exceptionDetails) {
      throw new Error(res.exceptionDetails.text + ': ' + (res.exceptionDetails.exception?.description || ''));
    }
    return res.result.value;
  }
  close() {
    this.ws.close();
  }
}

async function getWsUrl(port) {
  for (let i = 0; i < 40; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/list`);
      if (res.ok) {
        const list = await res.json();
        const page = list.find((t) => t.type === 'page');
        if (page) return page.webSocketDebuggerUrl;
      }
    } catch {}
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error('Chrome DevTools failed to start');
}

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitForProposalReady(client) {
  for (let i = 0; i < 60; i++) {
    const ready = await client.eval(`document.querySelectorAll('#proposalTimelineWrap .prop-timeline-item').length > 0 && document.querySelectorAll('#propBudgetLegendGrid .prop-legend-item').length === 6`);
    if (ready) return true;
    await wait(150);
  }
  return false;
}

async function main() {
  const server = await startServer();
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-proposal-e2e-'));
  const chrome = spawn(CHROME_PATH, [
    '--headless=new',
    `--remote-debugging-port=${CDP_PORT}`,
    `--user-data-dir=${userDataDir}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-gpu',
    '--window-size=393,852',
    'about:blank'
  ], { stdio: 'ignore' });

  const errors404 = [];
  const consoleErrors = [];

  try {
    const wsUrl = await getWsUrl(CDP_PORT);
    const client = new CDPClient(wsUrl);
    await client.ready;
    await client.send('Page.enable');
    await client.send('Network.enable');
    await client.send('Runtime.enable');

    client.on('Network.responseReceived', (p) => {
      if (p.response.status === 404) errors404.push(p.response.url);
    });
    client.on('Runtime.exceptionThrown', (p) => {
      consoleErrors.push(p.exceptionDetails.text + ': ' + (p.exceptionDetails.exception?.description || ''));
    });

    // 1. Responsive check at 360x800, 393x852, 412x915
    const responsive = {};
    for (const vp of [{ l: '360x800', w: 360, h: 800 }, { l: '393x852', w: 393, h: 852 }, { l: '412x915', w: 412, h: 915 }]) {
      await client.send('Emulation.setDeviceMetricsOverride', { width: vp.w, height: vp.h, deviceScaleFactor: 2, mobile: true });
      await client.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/src/screens/trip/proposal.html` });
      await waitForProposalReady(client);
      responsive[vp.l] = await client.eval(`({ vw: window.innerWidth, sw: document.documentElement.scrollWidth, ok: document.documentElement.scrollWidth <= window.innerWidth })`);
    }
    console.log('[TEST 1] Responsive 3 viewports on proposal.html:', responsive);

    // 2. Inspect initial rendered sections (393x852)
    await client.send('Emulation.setDeviceMetricsOverride', { width: 393, height: 852, deviceScaleFactor: 2, mobile: true });
    await client.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/src/screens/trip/proposal.html` });
    await waitForProposalReady(client);

    const initialRender = await client.eval(`(() => ({
      title: document.getElementById('proposalPageTitle')?.textContent?.trim(),
      matchText: document.getElementById('proposalMatchText')?.textContent?.trim(),
      statusPill: document.getElementById('proposalStatusPill')?.textContent?.trim(),
      warningsCount: document.querySelectorAll('#proposalWarningsList .prop-warning-card').length,
      dayTabsCount: document.querySelectorAll('#proposalDayTabs .prop-day-tab').length,
      day1Stops: Array.from(document.querySelectorAll('#proposalTimelineWrap .prop-card-name')).map(e => e.textContent.trim()),
      hasCulturalNotes: document.querySelectorAll('#proposalTimelineWrap .prop-cultural-note').length > 0,
      budgetCategoriesCount: document.querySelectorAll('#propBudgetLegendGrid .prop-legend-item').length,
      checklistCount: document.querySelectorAll('#proposalChecklistList .prop-checklist-row').length
    }))()`);
    console.log('[TEST 2] Initial Dynamic Render (DRAFT v1):', initialRender);

    // 3. Switch to Day 2 + Tick a checklist item
    const interactiveChecks = await client.eval(`(() => {
      document.querySelector('#proposalDayTabs .prop-day-tab[data-day="2"]').click();
      const day2Stops = Array.from(document.querySelectorAll('#proposalTimelineWrap .prop-card-name')).map(e => e.textContent.trim());
      const firstCb = document.querySelector('#proposalChecklistList .prop-checklist-checkbox');
      firstCb.click();
      const chkCounter = document.getElementById('proposalChecklistCount')?.textContent?.trim();
      return { day2Stops, chkCounter };
    })()`);
    console.log('[TEST 3] Day 2 switch & Checklist tick:', interactiveChecks);

    // 4. Re-plan Feedback Modal validation + Submit 2 chips -> Loading -> Updated Proposal v2
    const replanValidation = await client.eval(`(() => {
      document.getElementById('btnOpenReplanModal').click();
      const modalOpen = document.getElementById('modalReplanFeedback').classList.contains('active');
      const chipsCount = document.querySelectorAll('#replanReasonChipsWrap .replan-reason-chip').length;
      document.getElementById('btnSubmitReplanFeedback').click();
      const emptyErr = document.getElementById('replanFeedbackError')?.textContent?.trim();
      return { modalOpen, chipsCount, emptyErr };
    })()`);
    console.log('[TEST 4a] Re-plan modal open & empty validation:', replanValidation);

    await client.eval(`(() => {
      const c1 = document.querySelector('.replan-reason-chip[data-reason="Phòng chưa đủ rộng"]');
      const c2 = document.querySelector('.replan-reason-chip[data-reason="Quá đông đúc"]');
      if (c1) c1.click();
      if (c2) c2.click();
      document.getElementById('replanCustomFeedback').value = 'Ưu tiên điểm có mái che và yên tĩnh hơn';
      document.getElementById('btnSubmitReplanFeedback').click();
    })()`);

    await wait(300);
    const replanLoading = await client.eval(`({
      overlayActive: document.getElementById('proposalAiLoadingOverlay')?.classList.contains('active'),
      modalClosed: !document.getElementById('modalReplanFeedback')?.classList.contains('active')
    })`);
    console.log('[TEST 4b] Re-plan loading state:', replanLoading);

    await wait(1500);
    const afterReplan = await client.eval(`(() => ({
      matchText: document.getElementById('proposalMatchText')?.textContent?.trim(),
      statusPill: document.getElementById('proposalStatusPill')?.textContent?.trim(),
      toastText: document.getElementById('proposalStatusToast')?.textContent?.trim(),
      day1StopsV2: Array.from(document.querySelectorAll('#proposalTimelineWrap .prop-card-name')).map(e => e.textContent.trim()),
      budgetEstimated: document.getElementById('propBudgetEstimatedVal')?.textContent?.trim(),
      budgetCategoriesCount: document.querySelectorAll('#propBudgetLegendGrid .prop-legend-item').length,
      warningsCountV2: document.querySelectorAll('#proposalWarningsList .prop-warning-card').length,
      noOverflowAfterReplan: document.documentElement.scrollWidth <= window.innerWidth
    }))()`);
    console.log('[TEST 4c] After Re-plan (DRAFT v2):', afterReplan);

    console.log('\n=== SUMMARY ===');
    console.log('404 Errors:', errors404.length, errors404);
    console.log('Console Exceptions:', consoleErrors.length, consoleErrors);

    const allPass =
      Object.values(responsive).every((r) => r.ok) &&
      initialRender.matchText.includes('91%') &&
      initialRender.budgetCategoriesCount === 6 &&
      initialRender.warningsCount >= 1 &&
      initialRender.checklistCount >= 3 &&
      initialRender.hasCulturalNotes &&
      interactiveChecks.day2Stops.some((s) => s.includes('Datanla')) &&
      interactiveChecks.chkCounter.startsWith('1/') &&
      replanValidation.modalOpen &&
      replanValidation.chipsCount >= 4 &&
      Boolean(replanValidation.emptyErr) &&
      replanLoading.overlayActive &&
      replanLoading.modalClosed &&
      afterReplan.matchText.includes('96%') &&
      afterReplan.day1StopsV2.some((s) => s.includes('Ga Đà Lạt')) &&
      afterReplan.toastText.includes('Đã cập nhật phương án lịch trình mới') &&
      afterReplan.noOverflowAfterReplan &&
      errors404.length === 0 &&
      consoleErrors.length === 0;

    console.log('OVERALL PROPOSAL E2E RESULT:', allPass ? 'PASS' : 'FAIL');
    client.close();
    if (!allPass) process.exitCode = 1;
  } finally {
    chrome.kill();
    server.close();
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => {
  console.error('[Proposal E2E Error]', err);
  process.exit(1);
});
