import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import os from 'node:os';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const ROOT_DIR = path.join(FRONTEND_DIR, 'dist');
const PORT = 4177;
const CHROME_PATH = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const CDP_PORT = 9311;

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

async function waitForExpr(client, expr, maxTries = 60) {
  for (let i = 0; i < maxTries; i++) {
    try {
      if (await client.eval(expr)) return true;
    } catch {}
    await wait(150);
  }
  return false;
}

async function main() {
  const server = await startServer();
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-apply-e2e-'));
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
    await client.send('Emulation.setDeviceMetricsOverride', {
      width: 393,
      height: 852,
      deviceScaleFactor: 2,
      mobile: true
    });

    client.on('Network.responseReceived', (p) => {
      if (p.response.status === 404) errors404.push(p.response.url);
    });
    client.on('Runtime.exceptionThrown', (p) => {
      consoleErrors.push(p.exceptionDetails.text + ': ' + (p.exceptionDetails.exception?.description || ''));
    });

    // STEP 1: plan.html -> generate -> proposal.html
    await client.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/src/screens/trip/plan.html` });
    await waitForExpr(client, `document.querySelectorAll('#departProvincesList .depart-province-item').length > 0`);

    await client.eval(`(() => {
      document.getElementById('planTripName').value = 'Đà Lạt Mùa Đông Nhóm 2';
      const dest = document.getElementById('planDestination');
      dest.value = 'Đà Lạt, Lâm Đồng';
      dest.dispatchEvent(new Event('input'));
      document.getElementById('planDates').value = '12/12/2026 - 14/12/2026';
      const budget = document.getElementById('planBudget');
      budget.value = '3000000';
      budget.dispatchEvent(new Event('input'));
      document.getElementById('btnSubmitPlan').click();
    })()`);

    await waitForExpr(client, `window.location.href.includes('proposal.html?trip_id=') && document.getElementById('proposalPageTitle')?.textContent?.includes('Đà Lạt Mùa Đông Nhóm 2')`);
    const proposalState = await client.eval(`({
      url: window.location.href,
      title: document.getElementById('proposalPageTitle')?.textContent?.trim(),
      statusPill: document.getElementById('proposalStatusPill')?.textContent?.trim()
    })`);
    console.log('[STEP 1] plan.html -> proposal.html:', proposalState);

    // STEP 2: proposal.html -> Apply -> itinerary.html
    await client.eval(`document.getElementById('btnApplyProposal').click()`);
    await waitForExpr(client, `window.location.href.includes('itinerary.html?trip_id=') && document.querySelector('.trip-name-txt')?.textContent?.includes('Đà Lạt Mùa Đông Nhóm 2')`);

    const itineraryState = await client.eval(`(() => ({
      url: window.location.href,
      title: document.querySelector('.trip-name-txt')?.textContent?.trim(),
      statusBadge: document.querySelector('.itin-status-badge')?.textContent?.trim(),
      dayPillsCount: document.querySelectorAll('#itineraryWeekDatesTrack .date-pill-item').length,
      day1Stops: Array.from(document.querySelectorAll('#itineraryTimelineContainer .timeline-card-main h2')).map(e => e.textContent.trim()),
      hasCulturalNotes: document.querySelectorAll('#itineraryTimelineContainer .itin-cultural-note').length > 0,
      budgetHref: document.getElementById('tabBudgetLink')?.getAttribute('href'),
      mapHref: document.getElementById('navMapLink')?.getAttribute('href'),
      suggestionHref: document.getElementById('btnAiPillGreen')?.getAttribute('href'),
      checklistCount: document.querySelectorAll('#itineraryChecklistList .itin-checklist-cb').length,
      noOverflow393: document.documentElement.scrollWidth <= window.innerWidth
    }))()`);
    console.log('[STEP 2] proposal.html -> Apply -> itinerary.html:', itineraryState);

    // Switch to Day 2 & Tick Checklist + Reload Persistence
    await client.eval(`(() => {
      document.querySelectorAll('#itineraryWeekDatesTrack .date-pill-item')[1].click();
      document.querySelector('#itineraryChecklistList .itin-checklist-cb').click();
    })()`);
    const day2Stops = await client.eval(`Array.from(document.querySelectorAll('#itineraryTimelineContainer .timeline-card-main h2')).map(e => e.textContent.trim())`);
    await client.send('Page.reload');
    await waitForExpr(client, `document.getElementById('itineraryChecklistCount')?.textContent?.startsWith('1/')`);
    const persistedChecklist = await client.eval(`document.getElementById('itineraryChecklistCount')?.textContent?.trim()`);
    console.log('[STEP 2b] Day 2 switch & Checklist reload persistence:', { day2Stops, persistedChecklist });

    // Responsive 360x800 check on itinerary.html
    await client.send('Emulation.setDeviceMetricsOverride', { width: 360, height: 800, deviceScaleFactor: 2, mobile: true });
    await wait(250);
    const itin360Ok = await client.eval(`document.documentElement.scrollWidth <= window.innerWidth`);
    console.log('[STEP 2c] itinerary.html 360x800 noOverflow:', itin360Ok);

    // STEP 3: home.html sync + click active card back to itinerary.html + destination card -> plan.html
    await client.send('Emulation.setDeviceMetricsOverride', { width: 393, height: 852, deviceScaleFactor: 2, mobile: true });
    await client.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/src/screens/trip/home.html` });
    await waitForExpr(client, `document.querySelector('.upcoming-trip-card')?.getAttribute('href')?.includes('itinerary.html?trip_id=')`);

    const homeState = await client.eval(`(() => {
      const card = document.querySelector('.upcoming-trip-card');
      const hoiAnCard = Array.from(document.querySelectorAll('.destination-article-card')).find(c => c.querySelector('.dest-card-h3')?.textContent?.trim() === 'Hội An');
      return {
        cardHref: card?.getAttribute('href'),
        cardLabel: card?.querySelector('.upcoming-label')?.textContent?.trim(),
        cardTitle: card?.querySelector('.upcoming-title')?.textContent?.trim(),
        cardDay: card?.querySelector('.upcoming-day-num')?.textContent?.trim(),
        cardMonth: card?.querySelector('.upcoming-month-lbl')?.textContent?.trim(),
        cardDuration: card?.querySelector('.upcoming-duration-badge')?.textContent?.trim(),
        hoiAnPlanHref: hoiAnCard?.querySelector('.btn-dest-explore-round')?.getAttribute('href'),
        noOverflowHome: document.documentElement.scrollWidth <= window.innerWidth
      };
    })()`);
    console.log('[STEP 3a] home.html Active Trip & Destination Cards:', homeState);

    // Click active trip card -> open back itinerary.html
    await client.eval(`document.querySelector('.upcoming-trip-card').click()`);
    await waitForExpr(client, `window.location.href.includes('itinerary.html?trip_id=') && document.querySelector('.trip-name-txt')?.textContent?.includes('Đà Lạt Mùa Đông Nhóm 2')`);
    const backToItinerary = await client.eval(`({
      url: window.location.href,
      title: document.querySelector('.trip-name-txt')?.textContent?.trim()
    })`);
    console.log('[STEP 3b] home.html -> click active trip card -> itinerary.html:', backToItinerary);

    console.log('\n=== SUMMARY ===');
    console.log('404 Errors:', errors404.length, errors404);
    console.log('Console Exceptions:', consoleErrors.length, consoleErrors);

    const allPass =
      proposalState.title === 'Đà Lạt Mùa Đông Nhóm 2' &&
      itineraryState.title === 'Đà Lạt Mùa Đông Nhóm 2' &&
      itineraryState.statusBadge === 'ACTIVE' &&
      itineraryState.dayPillsCount === 3 &&
      itineraryState.hasCulturalNotes &&
      itineraryState.budgetHref?.includes('budget.html?trip_id=') &&
      itineraryState.mapHref?.includes('map.html?trip_id=') &&
      itineraryState.suggestionHref?.includes('suggestion.html?trip_id=') &&
      itineraryState.noOverflow393 &&
      itin360Ok &&
      day2Stops.some((s) => s.includes('Datanla')) &&
      persistedChecklist.startsWith('1/') &&
      homeState.cardHref?.includes('itinerary.html?trip_id=') &&
      homeState.cardTitle?.includes('Đà Lạt Mùa Đông Nhóm 2') &&
      homeState.cardDay === '12' &&
      homeState.cardMonth === 'TH12' &&
      homeState.hoiAnPlanHref?.includes('plan.html?destination=') &&
      homeState.noOverflowHome &&
      backToItinerary.url.includes('itinerary.html?trip_id=') &&
      backToItinerary.title === 'Đà Lạt Mùa Đông Nhóm 2' &&
      errors404.length === 0 &&
      consoleErrors.length === 0;

    console.log('OVERALL APPLY -> ITINERARY -> HOME E2E RESULT:', allPass ? 'PASS' : 'FAIL');
    client.close();
    if (!allPass) process.exitCode = 1;
  } finally {
    chrome.kill();
    server.close();
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => {
  console.error('[E2E Error]', err);
  process.exit(1);
});
