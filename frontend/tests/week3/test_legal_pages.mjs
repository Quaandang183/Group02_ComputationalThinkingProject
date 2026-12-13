/**
 * TripWise - Legal Pages E2E Verification (register.html <-> terms.html <-> privacy.html)
 * Verifies on `vite preview` across 360x800, 393x852, 412x915:
 * - dist/src/screens/auth/{terms,privacy}.html generated
 * - Clickable links from register.html -> terms.html & privacy.html -> back to register.html
 * - Form draft preservation (name, email, bio) across navigation (no raw password stored)
 * - 0 HTTP 404, 0 JS Console exceptions, 0 horizontal overflow on all 3 viewports.
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const PREVIEW_PORT = 4186;
const PREVIEW_BASE = `http://127.0.0.1:${PREVIEW_PORT}`;
const CDP_PORT = 9333;

const VIEWPORTS = [
  { label: '360x800', width: 360, height: 800 },
  { label: '393x852', width: 393, height: 852 },
  { label: '412x915', width: 412, height: 915 }
];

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
    await sleep(120);
  }
  async waitForExpr(expr, timeoutMs = 10000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      try {
        if (await this.eval(`Boolean(${expr})`)) return true;
      } catch {}
      await sleep(140);
    }
    throw new Error(`waitForExpr timed out: ${expr}`);
  }
  async auditThreeViewports() {
    const res = {};
    for (const vp of VIEWPORTS) {
      await this.setViewport(vp.width, vp.height);
      res[vp.label] = await this.eval(`({
        sw: document.documentElement.scrollWidth,
        iw: window.innerWidth,
        ok: document.documentElement.scrollWidth <= window.innerWidth
      })`);
    }
    return { viewports: res, ok: Object.values(res).every((v) => v.ok) };
  }
  close() { try { this.ws.close(); } catch {} }
}

async function main() {
  const distTermsExists = fs.existsSync(path.join(FRONTEND_DIR, 'dist/src/screens/auth/terms.html'));
  const distPrivacyExists = fs.existsSync(path.join(FRONTEND_DIR, 'dist/src/screens/auth/privacy.html'));

  const previewProc = spawn('cmd.exe', ['/c', `npx.cmd vite preview --host 127.0.0.1 --port ${PREVIEW_PORT} --strictPort`], {
    cwd: FRONTEND_DIR,
    stdio: ['ignore', 'pipe', 'pipe']
  });
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tripwise-legal-'));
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

    // 1. Open register.html, fill draft data, audit 3 viewports
    await cdp.setViewport(393, 852);
    await cdp.send('Page.navigate', { url: `${PREVIEW_BASE}/src/screens/auth/register.html` });
    await cdp.waitForExpr(`document.readyState === 'complete' && Boolean(document.getElementById('linkTermsOfUse') && document.getElementById('linkPrivacyPolicy'))`, 10000);
    await sleep(250);
    await cdp.eval(`
      sessionStorage.clear();
      const setVal = (id, v) => { const el = document.getElementById(id); el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); };
      setVal('reg-name', 'Minh Thư');
      setVal('reg-email', 'minh.thu@tripwise.vn');
      setVal('reg-bio', 'Mê Đà Lạt và văn hóa bản địa');
    `);
    const regAudit = await cdp.auditThreeViewports();

    // 2. Click "Điều khoản sử dụng" -> terms.html
    await cdp.eval(`document.getElementById('linkTermsOfUse').click();`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/terms.html') && document.readyState === 'complete' && document.querySelectorAll('.legal-card').length === 7 && Array.from(document.querySelectorAll('img')).every(i => i.complete && i.naturalWidth > 0)`, 12000);
    const termsCheck = await cdp.eval(`({
      title: document.querySelector('.legal-page-title')?.textContent.trim(),
      sections: document.querySelectorAll('.legal-card').length,
      brokenImgs: Array.from(document.querySelectorAll('img')).filter(i => !i.complete || i.naturalWidth === 0).map(i => i.src)
    })`);
    const termsAudit = await cdp.auditThreeViewports();

    // 3. Click "Đã hiểu & Quay lại Đăng ký" -> register.html & verify draft preserved
    await cdp.eval(`document.getElementById('btnLegalAcceptBack').click();`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/register.html') && document.getElementById('reg-name')?.value === 'Minh Thư'`, 10000);
    const draftAfterTerms = await cdp.eval(`({
      name: document.getElementById('reg-name')?.value,
      email: document.getElementById('reg-email')?.value,
      bio: document.getElementById('reg-bio')?.value,
      termsChecked: document.getElementById('reg-terms')?.checked
    })`);

    // 4. Click "Chính sách bảo mật" -> privacy.html
    await cdp.eval(`document.getElementById('linkPrivacyPolicy').click();`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/privacy.html') && document.querySelectorAll('.legal-card').length === 7`, 10000);
    const privacyCheck = await cdp.eval(`({
      title: document.querySelector('.legal-page-title')?.textContent.trim(),
      sections: document.querySelectorAll('.legal-card').length,
      brokenImgs: Array.from(document.querySelectorAll('img')).filter(i => !i.complete || i.naturalWidth === 0).map(i => i.src)
    })`);
    const privacyAudit = await cdp.auditThreeViewports();

    // 5. Click Header Back button -> register.html
    await cdp.eval(`document.getElementById('btnLegalBack').click();`);
    await cdp.waitForExpr(`window.location.pathname.endsWith('/register.html') && document.getElementById('reg-email')?.value === 'minh.thu@tripwise.vn'`, 10000);
    const backFromPrivacyOk = await cdp.eval(`window.location.pathname.endsWith('/register.html')`);

    const allPass =
      distTermsExists &&
      distPrivacyExists &&
      preview404s.length === 0 &&
      consoleExceptions.length === 0 &&
      regAudit.ok &&
      termsAudit.ok &&
      privacyAudit.ok &&
      termsCheck.sections === 7 &&
      termsCheck.brokenImgs.length === 0 &&
      privacyCheck.sections === 7 &&
      privacyCheck.brokenImgs.length === 0 &&
      draftAfterTerms.name === 'Minh Thư' &&
      draftAfterTerms.email === 'minh.thu@tripwise.vn' &&
      draftAfterTerms.bio === 'Mê Đà Lạt và văn hóa bản địa' &&
      backFromPrivacyOk;

    console.log(JSON.stringify({
      allPass,
      distTermsExists,
      distPrivacyExists,
      preview404s,
      consoleExceptions,
      regAudit,
      termsCheck,
      termsAudit,
      draftAfterTerms,
      privacyCheck,
      privacyAudit,
      backFromPrivacyOk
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
  console.error('LEGAL E2E FATAL:', err);
  process.exit(1);
});
