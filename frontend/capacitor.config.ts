import type { CapacitorConfig } from '@capacitor/cli';

/**
 * Cấu hình Capacitor Android linh hoạt cho 3 môi trường:
 * 1. Android Emulator local:  VITE_API_BASE_URL=http://10.0.2.2:8000  -> androidScheme: 'http' (tránh lỗi Mixed Content)
 * 2. Điện thoại thật qua LAN: VITE_API_BASE_URL=http://<IP-LAN>:8000 -> androidScheme: 'http' + cleartext: true
 * 3. Production HTTPS:        CAP_ANDROID_SCHEME=https (hoặc VITE_API_BASE_URL=https://...) -> androidScheme: 'https'
 */
const apiBaseUrl = String(process.env.VITE_API_BASE_URL || '').trim();
const explicitScheme = String(process.env.CAP_ANDROID_SCHEME || '').trim().toLowerCase();
const isHttpsProduction =
  explicitScheme === 'https' ||
  (explicitScheme !== 'http' && /^https:\/\//i.test(apiBaseUrl));

const androidScheme: 'http' | 'https' = isHttpsProduction ? 'https' : 'http';

const config: CapacitorConfig = {
  appId: 'com.tripwise.app',
  appName: 'TripWise',
  webDir: 'dist',
  server: {
    androidScheme,
    cleartext: !isHttpsProduction
  },
  android: {
    allowMixedContent: !isHttpsProduction
  }
};

export default config;
