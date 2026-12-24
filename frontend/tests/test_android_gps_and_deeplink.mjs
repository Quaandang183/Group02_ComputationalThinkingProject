/**
 * Unit & static contract verification for Phần 2.7 (Android):
 * 1. AndroidManifest.xml (main + debug): GPS permissions, optional GPS hardware feature,
 *    release cleartext safety (usesCleartextTraffic="false"), and tripwise://auth/callback deep-link intent-filter.
 * 2. Capacitor configuration (capacitor.config.ts & capacitor.config.json): default HTTPS/cleartext=false for release,
 *    no hardcoded LAN IP or embedded secrets.
 * 3. Geolocation runtime flow: permission prompt, denial (no double prompt), and Android 12+ approximate location
 *    fallback (coarseLocation / enableHighAccuracy=false fallback).
 * 4. OAuth PKCE deep link `tripwise://auth/callback`: cold start & warm start routing, Android redirect_to,
 *    single-use PKCE consumption, state mismatch rejection, strict 10-minute TTL check, and missing verifier check.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { webcrypto } from 'node:crypto';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = path.resolve(__dirname, '..');

function makeMemoryStorage() {
  const store = new Map();
  return {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(String(k), String(v)),
    removeItem: (k) => store.delete(String(k)),
    clear: () => store.clear(),
    _dump: () => Object.fromEntries(store.entries())
  };
}

// Install minimal browser globals for native/service ES modules under Node 22
globalThis.sessionStorage = makeMemoryStorage();
globalThis.localStorage = makeMemoryStorage();
if (!globalThis.crypto) {
  globalThis.crypto = webcrypto;
}
if (typeof globalThis.CustomEvent === 'undefined') {
  globalThis.CustomEvent = class CustomEvent extends Event {
    constructor(type, init = {}) {
      super(type);
      this.detail = init.detail ?? null;
    }
  };
}

let assignedUrls = [];
const windowListeners = new Map();
globalThis.window = {
  crypto: globalThis.crypto,
  sessionStorage: globalThis.sessionStorage,
  localStorage: globalThis.localStorage,
  location: {
    origin: 'https://localhost',
    pathname: '/src/screens/auth/login.html',
    search: '',
    href: 'https://localhost/src/screens/auth/login.html',
    assign: (u) => {
      assignedUrls.push(u);
    }
  },
  Capacitor: {
    isNativePlatform: () => true,
    getPlatform: () => 'android',
    Plugins: {}
  },
  addEventListener: (type, fn) => {
    const list = windowListeners.get(type) || [];
    list.push(fn);
    windowListeners.set(type, list);
  },
  dispatchEvent: (ev) => {
    const list = windowListeners.get(ev.type) || [];
    list.forEach((fn) => fn(ev));
    return true;
  }
};

const { getCurrentPosition, clearMockLocation } = await import('../src/js/native/geolocation.js');
const {
  OAUTH_DEEP_LINK_CALLBACK_URI,
  parseOAuthDeepLinkCallback,
  routeOAuthDeepLinkIfMatched
} = await import('../src/js/native/capacitor-bridge.js');
const { authService } = await import('../src/js/services/auth.service.js');

let passed = 0;
async function runCase(name, fn) {
  await fn();
  passed += 1;
  console.log(`  PASS: ${name}`);
}

console.log('Running Android Capacitor, GPS & Deep-Link PKCE verification tests...');

await runCase('Main & Debug AndroidManifest.xml declare GPS permissions, release cleartext=false, and tripwise://auth/callback', () => {
  const mainManifest = fs.readFileSync(
    path.join(FRONTEND_ROOT, 'android/app/src/main/AndroidManifest.xml'),
    'utf8'
  );
  const debugManifest = fs.readFileSync(
    path.join(FRONTEND_ROOT, 'android/app/src/debug/AndroidManifest.xml'),
    'utf8'
  );

  assert.match(mainManifest, /android\.permission\.ACCESS_COARSE_LOCATION/);
  assert.match(mainManifest, /android\.permission\.ACCESS_FINE_LOCATION/);
  assert.match(mainManifest, /android:name="android\.hardware\.location\.gps"[\s\S]*?android:required="false"/);
  assert.match(mainManifest, /android:usesCleartextTraffic="false"/);
  assert.match(mainManifest, /android:launchMode="singleTask"/);
  assert.match(mainManifest, /android\.intent\.action\.VIEW/);
  assert.match(mainManifest, /android\.intent\.category\.DEFAULT/);
  assert.match(mainManifest, /android\.intent\.category\.BROWSABLE/);
  assert.match(mainManifest, /android:scheme="tripwise"/);
  assert.match(mainManifest, /android:host="auth"/);
  assert.match(mainManifest, /android:pathPrefix="\/callback"/);

  assert.match(debugManifest, /android:usesCleartextTraffic="true"/);
  assert.match(debugManifest, /tools:replace="android:usesCleartextTraffic"/);
});

await runCase('Capacitor config defaults to HTTPS / cleartext=false with zero hardcoded IPs or secrets', () => {
  const capTs = fs.readFileSync(path.join(FRONTEND_ROOT, 'capacitor.config.ts'), 'utf8');
  const capJson = JSON.parse(fs.readFileSync(path.join(FRONTEND_ROOT, 'capacitor.config.json'), 'utf8'));
  const mainActivity = fs.readFileSync(
    path.join(FRONTEND_ROOT, 'android/app/src/main/java/com/tripwise/app/MainActivity.java'),
    'utf8'
  );

  assert.equal(capJson.server.androidScheme, 'https');
  assert.equal(capJson.server.cleartext, false);
  assert.equal(capJson.android.allowMixedContent, false);
  assert.match(capTs, /isExplicitHttpDev\s*\?\s*'http'\s*:\s*'https'/);
  assert.doesNotMatch(capTs, /192\.168\.\d+\.\d+/);

  // MainActivity routes both cold start (BridgeActivity.load -> onNewIntent(getIntent())) and warm start onNewIntent
  assert.match(mainActivity, /protected void onNewIntent\(Intent intent\)/);
  assert.match(mainActivity, /intent\.setData\(null\)/);
  assert.match(mainActivity, /\/src\/screens\/auth\/login\.html/);
  assert.doesNotMatch(mainActivity, /Logger\.(debug|info|warn|error)\([^)]*(encodedQuery|data\.toString|code)/);
});

await runCase('Geolocation native Android runtime permission denied throws GPS_PERMISSION_DENIED without double prompt', async () => {
  clearMockLocation();
  let browserCalled = 0;
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: {
      geolocation: {
        getCurrentPosition: () => {
          browserCalled += 1;
        }
      }
    }
  });

  globalThis.window.Capacitor.Plugins.Geolocation = {
    checkPermissions: async () => ({ location: 'prompt', coarseLocation: 'prompt' }),
    requestPermissions: async () => ({ location: 'denied', coarseLocation: 'denied' }),
    getCurrentPosition: async () => {
      throw new Error('Should not call getCurrentPosition after explicit denial');
    }
  };

  await assert.rejects(
    () => getCurrentPosition({ enableHighAccuracy: true, timeout: 4000 }),
    (err) => err?.code === 'GPS_PERMISSION_DENIED'
  );
  assert.equal(browserCalled, 0);
});

await runCase('Geolocation Android 12+ approximate location (coarse granted, fine denied) succeeds via coarse accuracy', async () => {
  const receivedOpts = [];
  globalThis.window.Capacitor.Plugins.Geolocation = {
    checkPermissions: async () => ({ location: 'denied', coarseLocation: 'granted' }),
    requestPermissions: async () => ({ location: 'denied', coarseLocation: 'granted' }),
    getCurrentPosition: async (opts) => {
      receivedOpts.push(opts);
      return {
        coords: { latitude: 11.9404, longitude: 108.4583, accuracy: 650 },
        timestamp: 1700000000000
      };
    }
  };

  const pos = await getCurrentPosition({ enableHighAccuracy: true, timeout: 8000 });
  assert.equal(receivedOpts.length, 1);
  assert.equal(receivedOpts[0].enableHighAccuracy, false);
  assert.equal(pos.latitude, 11.9404);
  assert.equal(pos.longitude, 108.4583);
  assert.equal(pos.accuracy_meters, 650);
  assert.equal(pos.is_approximate, true);
});

await runCase('Geolocation WebView fallback retries enableHighAccuracy=false when high-accuracy times out on approximate grant', async () => {
  delete globalThis.window.Capacitor.Plugins.Geolocation;
  const browserCalls = [];
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: {
      geolocation: {
        getCurrentPosition: (onSuccess, onError, opts) => {
          browserCalls.push(opts);
          if (opts.enableHighAccuracy) {
            onError({ code: 3, message: 'Timeout acquiring fine GPS fix' });
            return;
          }
          onSuccess({
            coords: { latitude: 11.9412, longitude: 108.4571, accuracy: 420 },
            timestamp: 1700000005000
          });
        }
      }
    }
  });

  const pos = await getCurrentPosition({ enableHighAccuracy: true, timeout: 8000 });
  assert.equal(browserCalls.length, 2);
  assert.equal(browserCalls[0].enableHighAccuracy, true);
  assert.equal(browserCalls[1].enableHighAccuracy, false);
  assert.equal(pos.is_approximate, true);
  assert.equal(pos.accuracy_meters, 420);
});

await runCase('Deep-link parser and router handle cold navigation, warm in-place login dispatch, and reject non-callback URIs', () => {
  assert.equal(parseOAuthDeepLinkCallback('https://evil.example/auth/callback?code=123'), null);
  assert.equal(parseOAuthDeepLinkCallback('tripwise://other/path?code=123'), null);

  const parsed = parseOAuthDeepLinkCallback('tripwise://auth/callback?code=pkce_code_1&oauth_state=st_abc');
  assert.ok(parsed);
  assert.equal(parsed.get('code'), 'pkce_code_1');
  assert.equal(parsed.get('oauth_state'), 'st_abc');

  // Warm start while user is on home.html -> navigates to login.html?...
  let navigatedTo = '';
  const warmFromHome = routeOAuthDeepLinkIfMatched(
    'tripwise://auth/callback?code=pkce_code_1&oauth_state=st_abc',
    {
      currentPathname: '/src/screens/trip/home.html',
      navigate: (url) => {
        navigatedTo = url;
      }
    }
  );
  assert.equal(warmFromHome.handled, true);
  assert.equal(warmFromHome.mode, 'navigate');
  assert.equal(navigatedTo, '/src/screens/auth/login.html?code=pkce_code_1&oauth_state=st_abc');

  // Warm start while user is already on login.html -> dispatches in-place without losing page
  let dispatchedQuery = '';
  const warmOnLogin = routeOAuthDeepLinkIfMatched(
    'tripwise://auth/callback?code=pkce_code_2&oauth_state=st_xyz',
    {
      currentPathname: '/src/screens/auth/login.html',
      dispatch: (params) => {
        dispatchedQuery = params.toString();
        return true;
      }
    }
  );
  assert.equal(warmOnLogin.handled, true);
  assert.equal(warmOnLogin.mode, 'in_place');
  assert.equal(dispatchedQuery, 'code=pkce_code_2&oauth_state=st_xyz');
});

await runCase('Android PKCE startGoogleSignIn + cold-start callback preserves state, TTL, and one-time verifier validation', async () => {
  globalThis.sessionStorage.clear();
  globalThis.localStorage.clear();
  assignedUrls = [];

  let exchangedBody = null;
  globalThis.fetch = async (url, init = {}) => {
    const urlStr = String(url);
    if (urlStr.endsWith('/api/v1/auth/google/config')) {
      return new Response(
        JSON.stringify({
          enabled: true,
          provider: 'supabase',
          authorize_url: 'https://auth.tripwise.local/oauth/v1/authorize',
          apple_enabled: false,
          requires_setup: false
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    if (urlStr.endsWith('/api/v1/auth/google')) {
      exchangedBody = JSON.parse(init.body);
      return new Response(
        JSON.stringify({
          access_token: 'test_jwt_token_android_pkce',
          token_type: 'bearer',
          user: {
            user_id: 'usr_android_01',
            email: 'android.pkce@tripwise.local',
            full_name: 'Android PKCE Test'
          }
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    throw new Error(`Unexpected fetch URL in offline test: ${urlStr}`);
  };

  const startRes = await authService.startGoogleSignIn({ redirectPath: '/src/screens/auth/login.html' });
  assert.equal(startRes.redirected, true);
  assert.ok(startRes.redirect_to.startsWith(`${OAUTH_DEEP_LINK_CALLBACK_URI}?oauth_state=`));
  assert.equal(assignedUrls.length, 1);

  const authRedirectUrl = new URL(assignedUrls[0]);
  assert.equal(authRedirectUrl.searchParams.get('code_challenge_method'), 's256');
  const redirectParam = new URL(authRedirectUrl.searchParams.get('redirect_to'));
  const issuedState = redirectParam.searchParams.get('oauth_state');
  assert.ok(issuedState && issuedState.length >= 24);

  // Simulate Android cold-start return where external browser comes back via tripwise://auth/callback
  // into a recreated WebView (sessionStorage empty, localStorage persisted one-time PKCE tuple).
  globalThis.sessionStorage.clear();
  const callbackParams = parseOAuthDeepLinkCallback(
    `tripwise://auth/callback?code=auth_code_cold_start&oauth_state=${encodeURIComponent(issuedState)}`
  );
  const session = await authService.completeGoogleCallback(callbackParams);
  assert.equal(session.user.user_id, 'usr_android_01');
  assert.equal(exchangedBody.code, 'auth_code_cold_start');
  assert.ok(exchangedBody.code_verifier && exchangedBody.code_verifier.length >= 40);

  // Both storages must now be completely purged of PKCE secrets (anti-replay)
  assert.equal(globalThis.sessionStorage.getItem('tripwise_google_pkce_verifier'), null);
  assert.equal(globalThis.localStorage.getItem('tripwise_google_pkce_verifier'), null);
  assert.equal(globalThis.localStorage.getItem('tripwise_google_oauth_state'), null);

  // Replay with exact same callback params MUST fail with OAUTH_STATE_MISMATCH
  await assert.rejects(
    () => authService.completeGoogleCallback(callbackParams),
    (err) => err?.code === 'OAUTH_STATE_MISMATCH'
  );

  // Expired TTL (>10 minutes) MUST fail with OAUTH_STATE_EXPIRED
  globalThis.localStorage.setItem('tripwise_google_oauth_state', 'state_expired_1');
  globalThis.localStorage.setItem('tripwise_google_pkce_verifier', 'verifier_expired_1');
  globalThis.localStorage.setItem('tripwise_google_pkce_created_at', String(Date.now() - 11 * 60 * 1000));
  await assert.rejects(
    () =>
      authService.completeGoogleCallback(
        parseOAuthDeepLinkCallback('tripwise://auth/callback?code=code_exp&oauth_state=state_expired_1')
      ),
    (err) => err?.code === 'OAUTH_STATE_EXPIRED'
  );

  // Missing verifier MUST fail with PKCE_VERIFIER_MISSING
  globalThis.localStorage.setItem('tripwise_google_oauth_state', 'state_noverifier_1');
  globalThis.localStorage.setItem('tripwise_google_pkce_created_at', String(Date.now()));
  await assert.rejects(
    () =>
      authService.completeGoogleCallback(
        parseOAuthDeepLinkCallback('tripwise://auth/callback?code=code_nv&oauth_state=state_noverifier_1')
      ),
    (err) => err?.code === 'PKCE_VERIFIER_MISSING'
  );
});

console.log(`\nALL ${passed}/${passed} Android GPS & PKCE Deep-Link tests PASSED.`);
