/**
 * TripWise - Week 3 Step 1 Verification (Mock Data Schema, Coordinates, Image Integrity & Native Modules)
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as mockData from '../../src/js/services/mock-data.js';
import * as platformMod from '../../src/js/native/platform.js';
import * as geoMod from '../../src/js/native/geolocation.js';
import * as shareMod from '../../src/js/native/share.js';

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');

// 1. Check all Week 2 + Week 3 exports exist in mock-data.js
const REQUIRED_EXPORTS = [
  'MOCK_USER',
  'MOCK_AUTH_RESPONSE',
  'MOCK_GENERATED_TRIP_DRAFT',
  'MOCK_REPLANNED_TRIP_DRAFT',
  'MOCK_APPLIED_TRIP_ACTIVE',
  'MOCK_TRIPS_LIST',
  'MOCK_ERROR_RESPONSES',
  'MOCK_GROUP_INVITE',
  'MOCK_NOTIFICATIONS',
  'MOCK_EXPLORE_PLACES',
  'MOCK_CHECKIN_RESPONSE'
];
const missingExports = REQUIRED_EXPORTS.filter((k) => !(k in mockData));

// 2. Verify every trip item & explore place has valid numeric latitude/longitude
const invalidCoords = [];
for (const tripKey of ['MOCK_GENERATED_TRIP_DRAFT', 'MOCK_REPLANNED_TRIP_DRAFT', 'MOCK_APPLIED_TRIP_ACTIVE']) {
  const trip = mockData[tripKey];
  for (const day of trip.days || []) {
    for (const item of day.items || []) {
      if (!Number.isFinite(Number(item.latitude)) || !Number.isFinite(Number(item.longitude))) {
        invalidCoords.push(`${tripKey}.${item.item_id}`);
      }
    }
  }
}
for (const place of mockData.MOCK_EXPLORE_PLACES.places || []) {
  if (!Number.isFinite(Number(place.latitude)) || !Number.isFinite(Number(place.longitude))) {
    invalidCoords.push(`MOCK_EXPLORE_PLACES.${place.place_id}`);
  }
}

// 3. Verify EVERY image_url / avatar_url / cover_image_url in mock-data.js exists on disk
const mockSrc = fs.readFileSync(path.join(FRONTEND_DIR, 'src/js/services/mock-data.js'), 'utf8');
const imgUrls = [...new Set([...mockSrc.matchAll(/['"](\.\.\/\.\.\/images\/[^'"]+)['"]/g)].map((m) => m[1]))];
const missingImages = imgUrls.filter((rel) => {
  const abs = path.join(FRONTEND_DIR, 'src', rel.replace(/^\.\.\/\.\.\//, ''));
  return !fs.existsSync(abs);
});

// 4. Verify Native Modules exports & behavior
const platformExportsOk =
  typeof platformMod.isNativeAndroid === 'function' &&
  typeof platformMod.isWeb === 'function' &&
  typeof platformMod.getPlatformName === 'function' &&
  platformMod.getPlatformName() === 'web' &&
  platformMod.isWeb() === true &&
  platformMod.isNativeAndroid() === false;

const distNear = geoMod.calculateHaversineMeters(11.9304, 108.4297, 11.9306, 108.4299);
const distFar = geoMod.calculateHaversineMeters(11.9304, 108.4297, 11.9462, 108.4593);
const geoExportsOk =
  typeof geoMod.getCurrentPosition === 'function' &&
  typeof geoMod.calculateHaversineMeters === 'function' &&
  typeof geoMod.setMockLocation === 'function' &&
  typeof geoMod.clearMockLocation === 'function' &&
  distNear > 20 && distNear < 50 &&
  distFar > 3000;

// Test mock sessionStorage override in geolocation.js
const memStore = new Map();
globalThis.sessionStorage = {
  getItem: (k) => (memStore.has(k) ? memStore.get(k) : null),
  setItem: (k, v) => memStore.set(k, String(v)),
  removeItem: (k) => memStore.delete(k)
};
geoMod.setMockLocation({ latitude: 11.9306, longitude: 108.4299 });
const mockedPos = await geoMod.getCurrentPosition();
geoMod.clearMockLocation();
const mockGpsOk = mockedPos.latitude === 11.9306 && mockedPos.longitude === 108.4299 && mockedPos.is_mock === true;

const mapsUrl = shareMod.openExternalMapDirections(11.9304, 108.4297, 'Dinh III Bảo Đại');
const shareExportsOk =
  typeof shareMod.shareContent === 'function' &&
  typeof shareMod.openExternalMapDirections === 'function' &&
  mapsUrl.startsWith('https://www.google.com/maps/dir/?api=1&destination=11.9304%2C108.4297');

const allPass =
  missingExports.length === 0 &&
  invalidCoords.length === 0 &&
  missingImages.length === 0 &&
  platformExportsOk &&
  geoExportsOk &&
  mockGpsOk &&
  shareExportsOk;

console.log(JSON.stringify({
  allPass,
  mockExportsTotal: REQUIRED_EXPORTS.length,
  missingExports,
  invalidCoords,
  uniqueImageUrlsChecked: imgUrls.length,
  missingImages,
  nativeChecks: {
    platformExportsOk,
    geoExportsOk,
    distNearMeters: distNear,
    distFarMeters: distFar,
    mockGpsOk,
    shareExportsOk,
    sampleMapsUrl: mapsUrl
  }
}, null, 2));

if (!allPass) process.exit(1);
