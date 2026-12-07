/**
 * TripWise - Week 3 Group Collaboration E2E Test (QR Offline, Copy Link, Share, Join Code, ?join_code= Deep Link)
 * Verified on `vite preview` at 360x800 and 393x852.
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const PREVIEW_PORT = 4182;
const PREVIEW_BASE = `http://127.0.0.1:${PREVIEW_PORT}`;
const CDP_PORT = 9325;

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
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-group-w3-'));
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

    // 1. Open itinerary.html at 360x800, click "+ Mời", verify QR DataURL + code + members + no overflow
    await cdp.setViewport(360, 800);
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/itinerary.html` });
    await cdp.waitForExpr(`Boolean(document.getElementById('btnOpenGroupInvite'))`, 10000);
    await cdp.eval(`localStorage.clear();`);
    await cdp.send('Page.reload');
    await cdp.waitForExpr(`document.querySelectorAll('#itineraryGroupAvatars .itin-group-avatar').length >= 3`, 10000);

    await cdp.eval(`document.getElementById('btnOpenGroupInvite').click();`);
    await cdp.waitForExpr(`document.getElementById('twGroupInviteModal')?.classList.contains('open') && (document.getElementById('twGroupQrImg')?.src || '').startsWith('data:image/png;base64,')`, 8000);
    await sleep(250);

    const inviteModal360 = await cdp.eval(`(() => {
      const qr = document.getElementById('twGroupQrImg');
      const sheetRect = document.querySelector('.tw-group-sheet').getBoundingClientRect();
      return {
        qrIsOfflineDataUrl: Boolean(qr && qr.src.startsWith('data:image/png;base64,')),
        qrLoaded: Boolean(qr && qr.complete && qr.naturalWidth > 100),
        inviteCode: document.getElementById('twGroupInviteCode')?.textContent.trim(),
        membersCount: document.querySelectorAll('#twGroupMembersList .tw-member-row').length,
        sheetFits360: sheetRect.right <= window.innerWidth + 1 && sheetRect.bottom <= window.innerHeight + 1,
        noOverflow360: document.documentElement.scrollWidth <= window.innerWidth
      };
    })()`);

    // 2. Test Copy Link + Native Share button
    await cdp.eval(`document.getElementById('btnGroupCopyLink').click();`);
    await sleep(200);
    const copyFeedback = await cdp.eval(`({
      btnLabel: document.getElementById('lblGroupCopyLink')?.textContent.trim(),
      banner: document.getElementById('twInviteFeedback')?.textContent.trim()
    })`);

    await cdp.eval(`document.getElementById('btnGroupNativeShare').click();`);
    await sleep(200);
    const shareFeedback = await cdp.eval(`document.getElementById('twInviteFeedback')?.textContent.trim() || ''`);

    // 3. Test 393x852 overflow while modal open
    await cdp.setViewport(393, 852);
    const noOverflowModal393 = await cdp.eval(`document.documentElement.scrollWidth <= window.innerWidth`);

    // 4. Test Deep Link ?join_code=TW-DL88 on home.html as a new user -> auto opens Join tab -> confirm join -> 4 members
    await cdp.eval(`
      localStorage.setItem('tripwise_user', JSON.stringify({
        user_id: 'usr_joiner_999',
        full_name: 'Anh Khoa QA',
        email: 'anh.khoa@tripwise.vn',
        avatar_url: '../../images/avatars/render_1376_4347.png'
      }));
    `);
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/trip/home.html?join_code=TW-DL88` });
    await cdp.waitForExpr(`document.getElementById('twGroupInviteModal')?.classList.contains('open') && document.getElementById('paneGroupJoin')?.classList.contains('active')`, 10000);
    const deepLinkPrefill = await cdp.eval(`document.getElementById('inputJoinInviteCode')?.value || ''`);

    await cdp.eval(`document.getElementById('btnSubmitJoinCode').click();`);
    await cdp.waitForExpr(`document.querySelectorAll('#twGroupMembersList .tw-member-row').length === 4`, 8000);
    const joinResult = await cdp.eval(`({
      membersCount: document.querySelectorAll('#twGroupMembersList .tw-member-row').length,
      memberNames: Array.from(document.querySelectorAll('#twGroupMembersList .tw-member-name')).map(e => e.textContent.trim()),
      joinFeedback: document.getElementById('twJoinFeedback')?.textContent.trim(),
      noOverflowHome393: document.documentElement.scrollWidth <= window.innerWidth
    })`);

    await cdp.setViewport(360, 800);
    const noOverflowHome360 = await cdp.eval(`document.documentElement.scrollWidth <= window.innerWidth`);

    const allPass =
      preview404s.length === 0 &&
      consoleExceptions.length === 0 &&
      inviteModal360.qrIsOfflineDataUrl &&
      inviteModal360.qrLoaded &&
      inviteModal360.inviteCode === 'TW-DL88' &&
      inviteModal360.membersCount === 3 &&
      inviteModal360.sheetFits360 &&
      inviteModal360.noOverflow360 &&
      copyFeedback.btnLabel === 'Đã sao chép!' &&
      shareFeedback.length > 0 &&
      noOverflowModal393 &&
      deepLinkPrefill === 'TW-DL88' &&
      joinResult.membersCount === 4 &&
      joinResult.memberNames.includes('Anh Khoa QA') &&
      joinResult.noOverflowHome393 &&
      noOverflowHome360;

    console.log(JSON.stringify({
      allPass,
      preview404s,
      consoleExceptions,
      inviteModal360,
      copyFeedback,
      shareFeedback,
      noOverflowModal393,
      deepLinkPrefill,
      joinResult,
      noOverflowHome360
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
  console.error('GROUP E2E FATAL:', err);
  process.exit(1);
});
