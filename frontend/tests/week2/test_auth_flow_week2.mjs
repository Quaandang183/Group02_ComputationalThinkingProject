import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import os from 'node:os';
import { spawn } from 'node:child_process';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const ROOT_DIR = path.join(FRONTEND_DIR, 'dist');
const PORT = 4174;
const CHROME_PATH = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const CDP_PORT = 9308;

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

async function main() {
  const server = await startServer();
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-auth-e2e-'));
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

    // TEST 1: Register validation + success -> home.html
    await client.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/src/screens/auth/register.html` });
    for (let i = 0; i < 30; i++) {
      const ready = await client.eval(`Boolean(document.getElementById('authFeedbackBanner'))`);
      if (ready) break;
      await wait(150);
    }

    // Submit empty
    const regEmptyErr = await client.eval(`(() => {
      document.getElementById('btnSubmitRegister').click();
      const b = document.getElementById('authFeedbackBanner');
      return { visible: b && b.style.display !== 'none', text: b ? b.textContent : '' };
    })()`);
    console.log('[TEST 1a] Register empty validation:', regEmptyErr);

    // Fill valid registration
    await client.eval(`(() => {
      document.getElementById('reg-name').value = 'Minh Quân';
      document.getElementById('reg-email').value = 'minh.quan@tripwise.vn';
      document.getElementById('reg-pwd').value = 'TripWise@2026';
      document.getElementById('reg-confirm-pwd').value = 'TripWise@2026';
      document.getElementById('reg-bio').value = 'Đam mê khám phá cao nguyên';
      document.getElementById('btnSubmitRegister').click();
    })()`);
    await wait(1100);

    const afterReg = await client.eval(`(() => ({
      url: window.location.href,
      token: !!localStorage.getItem('tripwise_token'),
      user: JSON.parse(localStorage.getItem('tripwise_user') || 'null'),
      headerName: document.querySelector('.traveler-name')?.textContent?.trim()
    }))()`);
    console.log('[TEST 1b] After Register -> home.html:', {
      landedHome: afterReg.url.includes('/trip/home.html'),
      hasToken: afterReg.token,
      storedName: afterReg.user?.full_name,
      headerName: afterReg.headerName
    });

    // TEST 2: Profile hydration (/me) & Logout -> login.html
    await client.send('Page.navigate', { url: `http://127.0.0.1:${PORT}/src/screens/account/profile.html` });
    await wait(800);

    const profileCheck = await client.eval(`(() => ({
      profileName: document.querySelector('.profile-full-name')?.textContent?.trim(),
      profileBio: document.querySelector('.profile-bio-text')?.textContent?.trim(),
      modalEmail: document.querySelector('#modalChangeProfile input[type="email"]')?.value
    }))()`);
    console.log('[TEST 2a] Profile hydration:', profileCheck);

    // Click Logout -> confirm logout
    await client.eval(`(() => {
      document.getElementById('btnOpenLogout').click();
      document.getElementById('btnConfirmLogoutAction').click();
    })()`);
    await wait(900);

    const afterLogout = await client.eval(`(() => ({
      url: window.location.href,
      token: localStorage.getItem('tripwise_token'),
      user: localStorage.getItem('tripwise_user')
    }))()`);
    console.log('[TEST 2b] After Logout -> login.html:', {
      landedLogin: afterLogout.url.includes('/auth/login.html'),
      sessionCleared: afterLogout.token === null && afterLogout.user === null
    });

    // TEST 3: Login validation, wrong password error, and valid login -> home.html
    const loginEmptyErr = await client.eval(`(() => {
      document.getElementById('btnSubmitLogin').click();
      const b = document.getElementById('authFeedbackBanner');
      return { visible: b && b.style.display !== 'none', text: b ? b.textContent : '' };
    })()`);
    console.log('[TEST 3a] Login empty validation:', loginEmptyErr);

    await client.eval(`(() => {
      document.getElementById('login-identity').value = 'linh.nguyen@tripwise.vn';
      document.getElementById('login-pwd').value = '000000';
      document.getElementById('btnSubmitLogin').click();
    })()`);
    await wait(700);

    const loginWrongErr = await client.eval(`(() => {
      const b = document.getElementById('authFeedbackBanner');
      return { visible: b && b.style.display !== 'none', text: b ? b.textContent : '' };
    })()`);
    console.log('[TEST 3b] Login wrong password (401):', loginWrongErr);

    await client.eval(`(() => {
      document.getElementById('login-identity').value = 'linh.nguyen@tripwise.vn';
      document.getElementById('login-pwd').value = 'TripWise@2026';
      document.getElementById('btnSubmitLogin').click();
    })()`);
    await wait(1100);

    const afterLogin = await client.eval(`(() => ({
      url: window.location.href,
      hasToken: !!localStorage.getItem('tripwise_token'),
      headerName: document.querySelector('.traveler-name')?.textContent?.trim()
    }))()`);
    console.log('[TEST 3c] After Valid Login -> home.html:', {
      landedHome: afterLogin.url.includes('/trip/home.html'),
      hasToken: afterLogin.hasToken,
      headerName: afterLogin.headerName
    });

    console.log('\n=== SUMMARY ===');
    console.log('404 Errors:', errors404.length, errors404);
    console.log('Console Exceptions:', consoleErrors.length, consoleErrors);

    const allPass =
      regEmptyErr.visible &&
      afterReg.url.includes('/trip/home.html') &&
      afterReg.token &&
      afterReg.headerName === 'Minh Quân' &&
      profileCheck.profileName === 'Minh Quân' &&
      profileCheck.modalEmail === 'minh.quan@tripwise.vn' &&
      afterLogout.url.includes('/auth/login.html') &&
      afterLogout.token === null &&
      loginEmptyErr.visible &&
      loginWrongErr.visible &&
      afterLogin.url.includes('/trip/home.html') &&
      afterLogin.hasToken &&
      afterLogin.headerName === 'Linh Nguyễn' &&
      errors404.length === 0 &&
      consoleErrors.length === 0;

    console.log('OVERALL AUTH E2E RESULT:', allPass ? 'PASS' : 'FAIL');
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
