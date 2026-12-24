/**
 * // Đường dẫn: frontend/src/js/native/capacitor-bridge.js
 * TripWise - Capacitor Bridge, Hardware Back Button & OAuth PKCE Deep-Link Router
 */

export const OAUTH_DEEP_LINK_CALLBACK_URI = 'tripwise://auth/callback';
const LOGIN_SCREEN_PATH = '/src/screens/auth/login.html';

let deepLinkBridgeInitialized = false;

/**
 * Phân tích an toàn URI deep link `tripwise://auth/callback?...` thành URLSearchParams.
 * Không ghi log mã xác thực (`code`) hoặc `oauth_state`.
 * @param {string} rawUrl
 * @returns {URLSearchParams | null}
 */
export function parseOAuthDeepLinkCallback(rawUrl) {
  const raw = String(rawUrl || '').trim();
  if (!raw) return null;

  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    return null;
  }

  const protocol = String(parsed.protocol || '').toLowerCase();
  const host = String(parsed.hostname || parsed.host || '').toLowerCase();
  const pathname = String(parsed.pathname || '');

  let isCallbackMatch = false;
  if (protocol === 'tripwise:') {
    if (host === 'auth' && (pathname === '/callback' || pathname.startsWith('/callback/'))) {
      isCallbackMatch = true;
    } else if (!host && /^\/{0,2}auth\/callback(?:\/|$)/i.test(pathname)) {
      isCallbackMatch = true;
    }
  }

  if (!isCallbackMatch) {
    return null;
  }

  const queryStr = parsed.search ? parsed.search.slice(1) : '';
  const hashStr = parsed.hash ? parsed.hash.slice(1) : '';
  const params = new URLSearchParams(queryStr || hashStr);
  if (queryStr && hashStr) {
    const hashParams = new URLSearchParams(hashStr);
    for (const [k, v] of hashParams.entries()) {
      if (!params.has(k)) {
        params.set(k, v);
      }
    }
  }
  return params;
}

/**
 * Định tuyến deep link `tripwise://auth/callback` về bộ xử lý PKCE trên màn hình đăng nhập
 * cho cả trường hợp mở mới (cold start) lẫn khi ứng dụng đang mở (warm start).
 * @param {string} rawUrl
 * @param {{ currentPathname?: string, navigate?: (url: string) => void, dispatch?: (params: URLSearchParams) => boolean }} options
 * @returns {{ handled: boolean, mode?: 'in_place' | 'navigate', targetUrl?: string }}
 */
export function routeOAuthDeepLinkIfMatched(rawUrl, options = {}) {
  const params = parseOAuthDeepLinkCallback(rawUrl);
  if (!params) {
    return { handled: false };
  }

  const currentPath = String(
    options.currentPathname ?? (typeof window !== 'undefined' ? window.location?.pathname || '' : '')
  );
  const qs = params.toString();
  const targetUrl = `${LOGIN_SCREEN_PATH}${qs ? `?${qs}` : ''}`;

  const isAlreadyOnLogin = /\/auth\/login\.html$/i.test(currentPath) || currentPath.endsWith('login.html');
  if (isAlreadyOnLogin) {
    const dispatchFn =
      options.dispatch ||
      ((cbParams) => {
        if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
          const ev = new CustomEvent('tripwise:oauth-callback-params', {
            detail: { query: cbParams.toString() }
          });
          window.dispatchEvent(ev);
          return true;
        }
        return false;
      });
    if (dispatchFn(params)) {
      return { handled: true, mode: 'in_place', targetUrl };
    }
  }

  const navFn =
    options.navigate ||
    ((url) => {
      if (typeof window !== 'undefined' && window.location) {
        window.location.assign(url);
      }
    });
  navFn(targetUrl);
  return { handled: true, mode: 'navigate', targetUrl };
}

/**
 * Khởi tạo một lần bộ lắng nghe deep link từ Capacitor App plugin (nếu có) và sự kiện cửa sổ.
 */
export function initNativeDeepLinkBridge() {
  if (deepLinkBridgeInitialized || typeof window === 'undefined') {
    return;
  }
  deepLinkBridgeInitialized = true;

  window.addEventListener('tripwise:oauth-deeplink', (event) => {
    const url = event?.detail?.url || '';
    if (url) {
      routeOAuthDeepLinkIfMatched(url);
    }
  });

  const appPlugin = window.Capacitor?.Plugins?.App;
  if (appPlugin) {
    if (typeof appPlugin.addListener === 'function') {
      try {
        appPlugin.addListener('appUrlOpen', (data) => {
          if (data?.url) {
            routeOAuthDeepLinkIfMatched(data.url);
          }
        });
      } catch {
        // Ignore listener registration error when App plugin is unavailable
      }
    }
    if (typeof appPlugin.getLaunchUrl === 'function') {
      Promise.resolve(appPlugin.getLaunchUrl())
        .then((launch) => {
          if (launch?.url) {
            routeOAuthDeepLinkIfMatched(launch.url);
          }
        })
        .catch(() => null);
    }
  }
}

export const CapacitorBridge = {
  isNative: () => typeof window !== 'undefined' && Boolean(window.Capacitor?.isNativePlatform?.()),
  getPlatform: () => (typeof window !== 'undefined' && window.Capacitor?.getPlatform?.()) || 'web',
  setupBackButton: (callback) => {
    if (typeof window !== 'undefined' && window.Capacitor?.Plugins?.App?.addListener) {
      window.Capacitor.Plugins.App.addListener('backButton', callback);
    }
  },
  parseOAuthDeepLinkCallback,
  routeOAuthDeepLinkIfMatched,
  initNativeDeepLinkBridge
};
