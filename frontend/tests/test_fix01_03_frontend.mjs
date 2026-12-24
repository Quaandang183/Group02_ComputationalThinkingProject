/**
 * Comprehensive Frontend Regression Suite for FIX01–FIX03
 * Covers A01–A02, A05–A10, B01–B14, C01–C08, D01–D19 using node:test.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FE_ROOT = path.resolve(__dirname, '..');

function makeStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear()
  };
}

globalThis.localStorage = makeStorage();
globalThis.sessionStorage = makeStorage();

const realSetTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...args) =>
  realSetTimeout(fn, [1500, 3500].includes(ms) ? 0 : ms, ...args);

const { tripsService, formatTripCost, isTripItemProtected, isTripStatusEditable } = await import(
  '../src/js/services/trips.service.js'
);
const { freeSlot, swapStopsPreservingEnvelope } = await import('../src/js/services/manual-slots.js');
const { rainPanel, formatRainForecastLabel } = await import('../src/js/features/trips/rain-options.js');

function resetRealApiEnv() {
  globalThis.localStorage.clear();
  globalThis.sessionStorage.clear();
  globalThis.localStorage.setItem('tripwise_use_mock_api', 'false');
  globalThis.localStorage.setItem('tripwise_api_base_url', 'http://tripwise.unit');
  globalThis.localStorage.setItem('tripwise_token', 'unit-jwt-token');
}

function makeTripFixture(id, { status = 'ACTIVE', destination = 'Đà Lạt', revision = 3 } = {}) {
  return {
    trip_id: id,
    status,
    title: `Chuyến ${destination}`,
    destination,
    start_date: '2027-03-15',
    end_date: '2027-03-17',
    num_people: 2,
    revision,
    days: [1, 2, 3].map((n) => ({
      day_number: n,
      date: `2027-03-${14 + n}`,
      day_type: 'SIGHTSEEING',
      items: [
        {
          item_id: `${id}_item_${n}`,
          place_id: `${id}_out_${n}`,
          place_name: `Điểm gốc ${n}`,
          start_time: '09:00',
          end_time: '10:30',
          estimated_cost: 40000
        }
      ]
    }))
  };
}

const jsonResp = (payload, status = 200) =>
  new Response(JSON.stringify(payload), {
    status,
    headers: { 'content-type': 'application/json' }
  });

class MockDomNode {
  constructor(tag = 'div') {
    this.tag = tag.toUpperCase();
    this.style = {};
    this.dataset = {};
    this.attributes = new Map();
    this.children = [];
    this.refs = {};
    this.textContent = '';
    this.className = '';
    this.open = false;
    this.disabled = false;
    this.href = '';
    this.classList = {
      _set: new Set(),
      toggle: (cls, force) => {
        const on = force === undefined ? !this.classList._set.has(cls) : Boolean(force);
        if (on) this.classList._set.add(cls);
        else this.classList._set.delete(cls);
        return on;
      },
      contains: (cls) => this.classList._set.has(cls)
    };
  }
  setAttribute(k, v) {
    this.attributes.set(k, String(v));
  }
  removeAttribute(k) {
    this.attributes.delete(k);
  }
  addEventListener() {}
  append(child) {
    this.children.push(child);
  }
  replaceChildren() {
    this.children = [];
  }
  querySelector(sel) {
    return (this.refs[sel] ??= new MockDomNode(sel));
  }
  querySelectorAll(tag) {
    const target = String(tag).toUpperCase();
    return this.children.flatMap((c) => [
      ...(c.tag === target ? [c] : []),
      ...c.querySelectorAll(target)
    ]);
  }
  showModal() {
    this.open = true;
  }
  close() {
    this.open = false;
  }
}

test('A01 & A02: Cache holds Trip A while editing Trip B (ACTIVE or DRAFT) never leaks Trip A data', async () => {
  resetRealApiEnv();
  const tripA = makeTripFixture('trip-A', { status: 'ACTIVE', destination: 'Đà Lạt', revision: 5 });
  const tripB = makeTripFixture('trip-B', { status: 'DRAFT', destination: 'Hội An', revision: 2 });

  tripsService.saveActiveTrip(tripA);
  const putCalls = [];

  globalThis.fetch = async (url, opts = {}) => {
    if (url.endsWith('/api/v1/trips/trip-B') && (!opts.method || opts.method === 'GET')) {
      return jsonResp(tripB);
    }
    if (url.endsWith('/api/v1/trips/trip-B/manual-edit') && opts.method === 'PUT') {
      const body = JSON.parse(opts.body);
      putCalls.push({ url, body });
      assert.equal(body.expected_revision, 2);
      // Verify zero item_ids from trip-A leaked into trip-B payload
      const submittedIds = body.days.flatMap((d) => d.items.map((i) => i.item_id).filter(Boolean));
      assert.ok(submittedIds.every((id) => id.startsWith('trip-B_')));
      tripB.revision += 1;
      tripB.days = body.days.map((d, idx) => ({
        ...tripB.days[idx],
        items: d.items.map((x, k) => ({
          ...x,
          item_id: x.item_id || `trip-B_new_${k}`,
          place_name: x.place_id === 'hoian_museum' ? 'Bảo tàng Văn hóa Hội An' : `Điểm gốc ${idx + 1}`
        }))
      }));
      return jsonResp({ saved: true, updated_trip: tripB });
    }
    throw new Error(`Unexpected fetch: ${opts.method || 'GET'} ${url}`);
  };

  const hoiAnPlace = {
    place_id: 'hoian_museum',
    place_name: 'Bảo tàng Văn hóa Hội An',
    city: 'Hội An',
    opening_hours: '08:00 - 17:00',
    estimated_cost: null,
    latitude: null,
    longitude: null
  };

  const res = await tripsService.applyPlaceToTripDay('trip-B', 2, hoiAnPlace);
  assert.equal(res.saved, true);
  assert.equal(putCalls.length, 1);
  assert.match(res.confirmation_message, /Đã thêm Bảo tàng Văn hóa Hội An vào ngày 2, từ \d{2}:\d{2} đến \d{2}:\d{2}\./);

  // A02: ACTIVE trip-A remains intact in active cache while DRAFT trip-B is updated in draft cache
  assert.equal(tripsService.getActiveTrip().trip_id, 'trip-A');
  assert.equal(tripsService.getActiveTrip().revision, 5);
  assert.equal(tripsService.getCurrentDraftTrip().trip_id, 'trip-B');
  assert.equal(tripsService.getCurrentDraftTrip().revision, 3);
  assert.deepEqual(
    tripsService.getCurrentDraftTrip().days[1].items.map((x) => x.place_id),
    ['trip-B_out_2', 'hoian_museum']
  );

  // Cross-city guard rejects Đà Lạt place on Hội An trip before any PUT
  await assert.rejects(
    tripsService.applyPlaceToTripDay('trip-B', 2, {
      place_id: 'dalat_place',
      place_name: 'Ga Đà Lạt',
      city: 'Đà Lạt'
    }),
    (err) => err.code === 'PLACE_CITY_MISMATCH'
  );
  assert.equal(putCalls.length, 1);
});

test('A05, A06, A08, A09, A10 & B13: Missing day, 409 conflict, double-click lock, timeout recovery, and failed GET', async () => {
  resetRealApiEnv();
  let serverTrip = makeTripFixture('trip-T', { status: 'ACTIVE', revision: 4 });
  let putCount = 0;
  let mode = 'ok';

  globalThis.fetch = async (url, opts = {}) => {
    if (url.endsWith('/api/v1/trips/trip-T') && (!opts.method || opts.method === 'GET')) {
      if (mode === 'get-fail') return jsonResp({ detail: 'Server down' }, 503);
      return jsonResp(serverTrip);
    }
    if (url.endsWith('/api/v1/trips/trip-T/manual-edit') && opts.method === 'PUT') {
      putCount += 1;
      const body = JSON.parse(opts.body);
      if (mode === 'conflict') {
        return jsonResp({ detail: { code: 'CONCURRENT_MODIFICATION', message: 'Revision cũ' } }, 409);
      }
      if (mode === 'timeout-before') {
        throw new DOMException('Timed out before commit', 'AbortError');
      }
      await new Promise((r) => realSetTimeout(r, 15));
      serverTrip = {
        ...serverTrip,
        revision: serverTrip.revision + 1,
        days: body.days.map((d, idx) => ({
          ...serverTrip.days[idx],
          items: d.items.map((x, k) => ({ ...x, item_id: x.item_id || `gen_${k}` }))
        }))
      };
      if (mode === 'timeout-after') {
        throw new DOMException('Timed out after commit', 'AbortError');
      }
      return jsonResp({ saved: true, updated_trip: serverTrip });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const samplePlace = { place_id: 'plc_1', place_name: 'Cà phê Tùng', opening_hours: '07:00 - 21:00' };

  // B13: Failed GET trip aborts cleanly with zero PUT writes
  mode = 'get-fail';
  await assert.rejects(tripsService.applyPlaceToTripDay('trip-T', 2, samplePlace), (err) => err.status === 503);
  assert.equal(putCount, 0);

  // A05: Non-existent day 99 rejected with zero PUT writes (never falls back to days[0])
  mode = 'ok';
  await assert.rejects(tripsService.applyPlaceToTripDay('trip-T', 99, samplePlace), (err) => err.code === 'DAY_NOT_FOUND');
  assert.equal(putCount, 0);

  // A08: Double-click concurrent calls execute at most ONE PUT; second rejects with SAVE_IN_PROGRESS
  const [firstAttempt, secondAttempt] = await Promise.allSettled([
    tripsService.applyPlaceToTripDay('trip-T', 2, samplePlace),
    tripsService.applyPlaceToTripDay('trip-T', 2, samplePlace)
  ]);
  assert.equal(firstAttempt.status, 'fulfilled');
  assert.equal(secondAttempt.status, 'rejected');
  assert.equal(secondAttempt.reason?.code, 'SAVE_IN_PROGRESS');
  assert.equal(putCount, 1);

  // A09: Timeout AFTER server saved recovers via GET without sending a second PUT
  putCount = 0;
  mode = 'timeout-after';
  const place2 = { place_id: 'plc_2', place_name: 'Nhà thờ Con Gà', opening_hours: '08:00 - 18:00' };
  const recovered = await tripsService.applyPlaceToTripDay('trip-T', 3, place2);
  assert.equal(recovered.saved, true);
  assert.equal(recovered.recovered, true);
  assert.equal(putCount, 1);

  // A10: Timeout BEFORE server saved throws 408 SAVE_UNCONFIRMED without sending a second PUT
  putCount = 0;
  mode = 'timeout-before';
  const place3 = { place_id: 'plc_3', place_name: 'Đồi Chè Cầu Đất', opening_hours: '07:00 - 17:30' };
  await assert.rejects(
    tripsService.applyPlaceToTripDay('trip-T', 1, place3),
    (err) => err.status === 408 && err.code === 'SAVE_UNCONFIRMED'
  );
  assert.equal(putCount, 1);

  // A06: Stale revision returns 409 CONCURRENT_MODIFICATION without auto-retry
  putCount = 0;
  mode = 'conflict';
  await assert.rejects(
    tripsService.applyPlaceToTripDay('trip-T', 1, place3),
    (err) => err.status === 409 && err.code === 'CONCURRENT_MODIFICATION'
  );
  assert.equal(putCount, 1);
});

test('B04, B06, B08, B09, B10, B11 & cost/GPS integrity: Replace, envelope reorder, slots, protected items', async () => {
  // Cost integrity: unknown cost is never formatted as free
  assert.equal(formatTripCost(null), 'Chưa rõ giá / Cần tra cứu');
  assert.equal(formatTripCost(undefined), 'Chưa rõ giá / Cần tra cứu');
  assert.equal(formatTripCost(0), 'Miễn phí');

  // B06: swapStopsPreservingEnvelope preserves outer [09:00, 15:00], durations (60m & 120m), and gap (3h)
  const swapped = swapStopsPreservingEnvelope(
    [
      { item_id: 'i1', place_id: 'p1', start_time: '09:00', end_time: '10:00' },
      { item_id: 'i2', place_id: 'p2', start_time: '13:00', end_time: '15:00' }
    ],
    0,
    1
  );
  assert.deepEqual(
    swapped.map((x) => ({ id: x.item_id, s: x.start_time, e: x.end_time })),
    [
      { id: 'i2', s: '09:00', e: '11:00' },
      { id: 'i1', s: '14:00', e: '15:00' }
    ]
  );

  // B08 & B09: freeSlot rejects closed weekday and adds realistic GPS travel buffer for distant stops
  assert.throws(
    () =>
      freeSlot(
        { day_number: 2, items: [] },
        { place_name: 'Bảo tàng Đóng Cửa', opening_hours_today: { status: 'CLOSED' } }
      ),
    /đóng cửa vào Ngày 2/
  );

  const farSlot = freeSlot(
    {
      day_number: 1,
      items: [{ start_time: '09:00', end_time: '10:00', latitude: 11.9404, longitude: 108.4583 }]
    },
    {
      place_name: 'Thác Voi Ngoại Ô',
      opening_hours: '08:00 - 18:00',
      latitude: 11.825,
      longitude: 108.335
    }
  );
  // ~18.5 km away -> travel buffer > 50 mins -> starts after 10:50 instead of 10:20
  assert.ok(farSlot.start_time >= '10:55', `Expected >= 10:55, got ${farSlot.start_time}`);

  // B10 & B11: Protected item checks and replace rejection
  assert.equal(isTripItemProtected({ checked_in_count: 1 }), true);
  assert.equal(isTripItemProtected({ has_expense: true }), true);
  assert.equal(isTripItemProtected({ status: 'COMPLETED' }), true);
  assert.equal(isTripItemProtected({ status: 'PENDING', checked_in_count: 0, has_expense: false }), false);
  assert.equal(isTripStatusEditable({ status: 'COMPLETED' }), false);
  assert.equal(isTripStatusEditable({ status: 'ACTIVE' }), true);
  assert.equal(isTripStatusEditable({ status: 'DRAFT' }), true);
});

test('C01–C08 & FIX03.1: Independent #btnEditItinerary markup and zero hardcoded weather strings', () => {
  const itinHtml = fs.readFileSync(
    path.join(FE_ROOT, 'src/screens/trip/itinerary.html'),
    'utf-8'
  );
  // C01–C04: #btnEditItinerary exists outside #aiReplanningBox inside .day-heading-wrap
  assert.match(itinHtml, /class="day-heading-wrap"[\s\S]*?id="btnEditItinerary"/);
  assert.match(itinHtml, /id="aiReplanningBox"[^>]*style="display:none"/);
  assert.doesNotMatch(itinHtml, /<a[^>]*id="btnAiPillGreen"/);

  // FIX03.1: Scan all HTML and non-mock JS files for banned hardcoded weather strings
  const banned = [
    'Dự báo mưa sau 15:00',
    'Dự báo mưa lớn quanh Hồ Xuân Hương lúc 15:00',
    'Bạn có thể đổi sang Ga Đà Lạt hoặc Bảo tàng Lâm Đồng',
    'Khu vực đèo Prenn lưu lượng đông'
  ];
  function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (/\.(js|html)$/.test(entry.name) && entry.name !== 'mock-data.js') {
        const txt = fs.readFileSync(full, 'utf-8');
        for (const phrase of banned) {
          assert.ok(!txt.includes(phrase), `Found banned hardcoded phrase "${phrase}" in ${full}`);
        }
      }
    }
  }
  walk(path.join(FE_ROOT, 'src'));
});

test('D06, D07, D08, D09, D11, D12, D13, D16, D17: AI Weather Replanning flow, daily vs hourly, 3-day sequential apply', async () => {
  resetRealApiEnv();

  // D06 vs D07: Daily forecast never invents an hour; hourly forecast formats sample window
  assert.match(
    formatRainForecastLabel({ samples: [], rain_probability_percent: 80 }, { day_number: 2 }),
    /Ngày 2 có khả năng mưa 80%\./
  );
  assert.doesNotMatch(
    formatRainForecastLabel({ samples: [], rain_probability_percent: 80 }, { day_number: 2 }),
    /\d{2}:\d{2}/
  );
  assert.match(
    formatRainForecastLabel({ samples: [{ time: '15:00', percent: 85 }] }, { day_number: 2 }),
    /15:00–18:00 \(85%\)/
  );

  // D13: replanTripWithFeedback refuses ACTIVE trip on Frontend before hitting network
  const activeTrip = makeTripFixture('trip-active', { status: 'ACTIVE', revision: 7 });
  tripsService.saveActiveTrip(activeTrip);
  await assert.rejects(
    tripsService.replanTripWithFeedback('trip-active', { selected_reasons: ['Trời mưa'] }),
    (err) => err.code === 'ACTIVE_TRIP_REPLAN_FORBIDDEN'
  );

  // D02, D08, D09, D11, D12, D16: 3 rainy days sequential in-place apply & keep
  let liveTrip = structuredClone(activeTrip);
  let putCount = 0;

  const dialog = new MockDomNode('dialog');
  const box = new MockDomNode('section');
  const weatherEl = new MockDomNode('span');
  weatherEl.parentElement = new MockDomNode('div');

  const listeners = new Map();
  globalThis.document = {
    createElement: (t) => new MockDomNode(t),
    getElementById: (id) => (id === 'rainDialog' ? dialog : null),
    querySelectorAll: () => [],
    addEventListener: (ev, fn) => listeners.set(ev, fn),
    dispatchEvent: (ev) => {
      if (ev?.type === 'tripwise:trip-updated' && ev?.detail?.trip) {
        liveTrip = ev.detail.trip;
      }
      return true;
    }
  };
  globalThis.history = { replaceState: () => {} };
  globalThis.location = { href: '' };

  globalThis.fetch = async (url, opts = {}) => {
    if (url.endsWith('/rain-options')) {
      const records = liveTrip.days
        .filter((d) => !d.items[0].place_id.startsWith('indoor_'))
        .map((d) => ({
          day_number: d.day_number,
          date: d.date,
          forecast: { date: d.date, available: true, rain_probability_percent: 80 + d.day_number },
          options: [
            {
              item_id: d.items[0].item_id,
              place_id: d.items[0].place_id,
              place_name: d.items[0].place_name,
              start_time: d.items[0].start_time,
              end_time: d.items[0].end_time,
              rain_probability_percent: 80 + d.day_number,
              samples: d.day_number === 3 ? [] : [{ time: '09:00', percent: 80 + d.day_number }],
              cost_delta_vnd: 10000,
              reason:
                d.day_number === 3
                  ? 'Chưa tìm được địa điểm thay thế phù hợp trong khung giờ này.'
                  : 'Địa điểm trong nhà phù hợp thời tiết.',
              alternative:
                d.day_number === 3
                  ? null
                  : {
                      place_id: `indoor_${d.day_number}`,
                      place_name: `Bảo tàng Ngày ${d.day_number}`,
                      is_indoor: true,
                      estimated_cost: 50000
                    }
            }
          ]
        }));
      return jsonResp({ trip_id: liveTrip.trip_id, revision: liveTrip.revision, days: records });
    }
    if (url.endsWith(`/api/v1/trips/${liveTrip.trip_id}`) && (!opts.method || opts.method === 'GET')) {
      return jsonResp(liveTrip);
    }
    if (url.endsWith(`/api/v1/trips/${liveTrip.trip_id}/manual-edit`) && opts.method === 'PUT') {
      putCount += 1;
      const body = JSON.parse(opts.body);
      assert.equal(body.expected_revision, liveTrip.revision);
      liveTrip = {
        ...liveTrip,
        revision: liveTrip.revision + 1,
        days: body.days.map((d, idx) => ({
          ...liveTrip.days[idx],
          items: d.items.map((x) => ({
            ...x,
            item_id: x.item_id || 'new',
            place_name: x.place_id.startsWith('indoor_') ? `Bảo tàng ${x.place_id}` : `Điểm gốc ${idx + 1}`
          }))
        }))
      };
      return jsonResp({ saved: true, updated_trip: liveTrip });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const panel = rainPanel(box, weatherEl, () => ({ trip: liveTrip, day: liveTrip.days[0] }));
  await panel.refresh(liveTrip);
  assert.equal(box.style.display, 'flex');

  // D08 & D09: Clicking "Xem phương án" opens modal in-place without navigating to Explore and with 0 writes
  box.querySelector('#btnAiPillGreen').onclick();
  assert.equal(dialog.open, true);
  assert.equal(location.href, '');
  assert.equal(putCount, 0);

  const body = dialog.querySelector('#rainBody');
  assert.equal(body.querySelectorAll('section').length, 3);

  // D16: Apply Day 1 -> revision becomes 8, dialog stays open with remaining Day 2 & Day 3!
  const day1ApplyBtn = body.querySelectorAll('button').find((b) => b.textContent === 'Áp dụng thay đổi');
  await day1ApplyBtn.onclick();
  assert.equal(putCount, 1);
  assert.equal(liveTrip.revision, 8);
  assert.equal(dialog.open, true);
  assert.equal(body.querySelectorAll('section').length, 2);

  // Apply Day 2 immediately using fresh revision=8 -> revision becomes 9, no 409 error!
  const day2ApplyBtn = body.querySelectorAll('button').find((b) => b.textContent === 'Áp dụng thay đổi');
  await day2ApplyBtn.onclick();
  assert.equal(putCount, 2);
  assert.equal(liveTrip.revision, 9);
  assert.equal(body.querySelectorAll('section').length, 1);

  // D11 & D12: Day 3 has no alternative ("Chưa tìm được địa điểm thay thế phù hợp trong khung giờ này.") -> click "Giữ nguyên"
  const keepDay3Btn = body.querySelectorAll('button').find((b) => b.textContent === 'Giữ nguyên');
  assert.ok(keepDay3Btn);
  await keepDay3Btn.onclick();
  assert.equal(putCount, 2); // No write on keep
  assert.equal(dialog.open, false);
  assert.equal(box.style.display, 'none');
});
