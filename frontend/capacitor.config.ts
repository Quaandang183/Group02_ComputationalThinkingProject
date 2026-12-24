import type { CapacitorConfig } from '@capacitor/cli';

/**
 * Cấu hình Capacitor Android an toàn theo môi trường (mặc định HTTPS cho bản phát hành):
 * 1. Mặc định / Release HTTPS: androidScheme: 'https', cleartext: false, allowMixedContent: false
 * 2. Local Debug (Emulator 10.0.2.2 / LAN) chỉ bật HTTP khi cấu hình tường minh:
 *    CAP_ANDROID_SCHEME=http hoặc VITE_API_BASE_URL=http://... (khi CAP_ANDROID_SCHEME !== 'https')
 */
const apiBaseUrl = String(process.env.VITE_API_BASE_URL || '').trim();
const explicitScheme = String(process.env.CAP_ANDROID_SCHEME || '').trim().toLowerCase();
const isExplicitHttpDev =
  explicitScheme === 'http' ||
  (explicitScheme !== 'https' && /^http:\/\//i.test(apiBaseUrl));

const androidScheme: 'http' | 'https' = isExplicitHttpDev ? 'http' : 'https';

const config: CapacitorConfig = {
  appId: 'com.tripwise.app',
  appName: 'TripWise',
  webDir: 'dist',
  server: {
    androidScheme,
    cleartext: isExplicitHttpDev
  },
  android: {
    allowMixedContent: isExplicitHttpDev
  }
};

export default config;
