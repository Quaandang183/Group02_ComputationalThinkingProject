import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import os from 'node:os';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const ROOT_DIR = path.join(FRONTEND_DIR, 'dist');
const PORT = 4175;
const CHROME_PATH = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const CDP_PORT = 9309;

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

async function waitForPlanInit(client) {
  for (let i = 0; i < 60; i++) {
    const ok = await client.eval(`document.querySelectorAll('#departProvincesList .depart-province-item').length > 0`);
    if (ok) return true;
    await wait(150);
  }
  return false;
}

async function main() {
  const server = await startServer();
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-plan-e2e-'));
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

    // 0. Responsive overflow check across 360x800, 393x852, 412x915
    const responsiveChecks = {};
    for (const vp of [{ l: '360x800', w: 360, h: 800 }, { l: '393x852', w: 393, h: 852 }, { l: '412x915', w: 412, h: 915 }]) {
      await client.send('Emulation.setDeviceMetricsOverride', { width: vp.w, height: vp.h, deviceScaleFactor: 2, mobile: true });
      await client.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/src/screens/trip/plan.html` });
      await waitForPlanInit(client);
      const ov = await client.eval(`({ vw: window.innerWidth, sw: document.documentElement.scrollWidth, ok: document.documentElement.scrollWidth <= window.innerWidth })`);
      responsiveChecks[vp.l] = ov;
    }
    console.log('[CHECK 0] Responsive 3 viewports on plan.html:', responsiveChecks);

    // Pre-fill query check (?destination=Hội An)
    await client.send('Emulation.setDeviceMetricsOverride', { width: 393, height: 852, deviceScaleFactor: 2, mobile: true });
    await client.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/src/screens/trip/plan.html?destination=${encodeURIComponent('Hội An')}` });
    await waitForPlanInit(client);
    const prefilledDest = await client.eval(`document.getElementById('planDestination').value`);
    console.log('[CHECK 0b] Query param prefill (?destination=Hội An):', prefilledDest);

    // Navigate fresh to plan.html for Cases 1-3
    await client.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/src/screens/trip/plan.html` });
    const initialized = await waitForPlanInit(client);
    if (!initialized) {
      console.log('DEBUG NOT INITIALIZED! 404s:', errors404, 'Console:', consoleErrors);
    }

    // CASE 1: Invalid form (empty destination, end < start, budget = 0)
    const case1 = await client.eval(`(() => {
      document.getElementById('planDestination').value = '';
      document.getElementById('planDates').value = '15/12/2026 - 12/12/2026';
      document.getElementById('planBudget').value = '0';
      document.getElementById('btnSubmitPlan').click();
      return {
        stayedOnPlan: window.location.href.includes('plan.html'),
        destErr: document.getElementById('errPlanDestination')?.textContent || '',
        dateErr: document.getElementById('errPlanDates')?.textContent || '',
        budgetErr: document.getElementById('errPlanBudget')?.textContent || ''
      };
    })()`);
    console.log('[CASE 1] Invalid form validation:', case1);

    // CASE 2: UI interactions (guest steppers + tag chips)
    const case2 = await client.eval(`(() => {
      const aPlus = document.getElementById('btnAdultsPlus');
      const aMinus = document.getElementById('btnAdultsMinus');
      const cPlus = document.getElementById('btnChildrenPlus');
      const cMinus = document.getElementById('btnChildrenMinus');
      aPlus.click();
      const adultsAfterPlus = document.getElementById('planAdults').value;
      aMinus.click();
      const adultsAfterMinus = document.getElementById('planAdults').value;
      cPlus.click();
      const childrenAfterPlus = document.getElementById('planChildren').value;
      cMinus.click();
      const childrenAfterMinus = document.getElementById('planChildren').value;

      const cafeBtn = document.querySelector('.plan-tag-btn[data-tag="Cà phê"]');
      const foodBtn = document.querySelector('.plan-tag-btn[data-tag="Ẩm thực"]');
      cafeBtn.click();
      foodBtn.click();
      const selectedTags = Array.from(document.querySelectorAll('.plan-tag-btn.selected')).map(b => b.dataset.tag);
      return { adultsAfterPlus, adultsAfterMinus, childrenAfterPlus, childrenAfterMinus, selectedTags };
    })()`);
    console.log('[CASE 2] Steppers & Tag Chips:', case2);

    // CASE 3: Valid form -> Loading overlay -> redirect proposal.html?trip_id=...
    await client.eval(`(() => {
      document.getElementById('planTripName').value = 'Đà Lạt Cuối Năm Chill';
      const dest = document.getElementById('planDestination');
      dest.value = 'Đà Lạt, Lâm Đồng';
      dest.dispatchEvent(new Event('input'));

      // Pick range on calendar: 12 -> 14 of Dec 2026
      document.getElementById('datesInputContainer').click();
      const cells = Array.from(document.querySelectorAll('#calendarDaysGrid .cal-day:not(.empty)'));
      const d12 = cells.find(c => c.textContent.trim() === '12');
      const d14 = cells.find(c => c.textContent.trim() === '14');
      d12.click();
      d14.click();
      document.getElementById('btnCalApply').click();

      const budget = document.getElementById('planBudget');
      budget.value = '5000000';
      budget.dispatchEvent(new Event('input'));

      document.getElementById('planNotes').value = 'Không dậy quá sớm trước 7h30';
      document.getElementById('btnSubmitPlan').click();
    })()`);

    await wait(300);
    const loadingCheck = await client.eval(`({
      overlayActive: document.getElementById('planAiLoadingOverlay')?.classList.contains('active'),
      btnDisabled: document.getElementById('btnSubmitPlan')?.disabled,
      btnText: document.getElementById('btnSubmitPlan')?.querySelector('span')?.textContent?.trim(),
      formattedBudget: document.getElementById('planBudget')?.value
    })`);
    console.log('[CASE 3a] Loading State during AI generation:', loadingCheck);

    await wait(1600);
    const afterSubmit = await client.eval(`(() => ({
      url: window.location.href,
      draft: JSON.parse(localStorage.getItem('tripwise_current_draft') || 'null')
    }))()`);
    console.log('[CASE 3b] After Submit -> proposal.html:', {
      landedProposal: afterSubmit.url.includes('proposal.html?trip_id='),
      tripId: afterSubmit.draft?.trip_id,
      status: afterSubmit.draft?.status,
      title: afterSubmit.draft?.title,
      destination: afterSubmit.draft?.destination,
      start_date: afterSubmit.draft?.start_date,
      end_date: afterSubmit.draft?.end_date,
      num_people: afterSubmit.draft?.num_people,
      total_budget: afterSubmit.draft?.budget_summary?.total_budget,
      budget_per_person: afterSubmit.draft?.budget_per_person,
      notes: afterSubmit.draft?.notes,
      daysCount: afterSubmit.draft?.days?.length
    });

    console.log('\n=== SUMMARY ===');
    console.log('404 Errors:', errors404.length, errors404);
    console.log('Console Exceptions:', consoleErrors.length, consoleErrors);

    const allPass =
      Object.values(responsiveChecks).every((r) => r.ok) &&
      prefilledDest === 'Quảng Nam (Hội An)' &&
      case1.stayedOnPlan && Boolean(case1.destErr) && Boolean(case1.dateErr) && Boolean(case1.budgetErr) &&
      case2.adultsAfterPlus === '3' && case2.adultsAfterMinus === '2' &&
      case2.childrenAfterPlus === '1' && case2.childrenAfterMinus === '0' &&
      case2.selectedTags.includes('Cà phê') && case2.selectedTags.includes('Ẩm thực') &&
      loadingCheck.overlayActive && loadingCheck.btnDisabled &&
      afterSubmit.url.includes('proposal.html?trip_id=') &&
      afterSubmit.draft?.status === 'DRAFT' &&
      afterSubmit.draft?.start_date === '2026-12-12' &&
      afterSubmit.draft?.end_date === '2026-12-14' &&
      afterSubmit.draft?.num_people === 2 &&
      afterSubmit.draft?.budget_summary?.total_budget === 10000000 &&
      errors404.length === 0 &&
      consoleErrors.length === 0;

    console.log('OVERALL PLAN E2E RESULT:', allPass ? 'PASS' : 'FAIL');
    client.close();
    if (!allPass) process.exitCode = 1;
  } finally {
    chrome.kill();
    server.close();
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => {
  console.error('[Plan E2E Error]', err);
  process.exit(1);
});
