function minute(value) {
  const s = String(value || '').trim();
  const isoMatch = /^\d{4}-\d{2}-\d{2}T(\d{2}):(\d{2})/.exec(s);
  if (isoMatch) {
    const h = Number(isoMatch[1]);
    const m = Number(isoMatch[2]);
    return h <= 24 && m < 60 ? h * 60 + m : NaN;
  }
  const m = /^(\d{1,2}):(\d{2})/.exec(s);
  if (!m) return NaN;
  const h = Number(m[1]);
  const mins = Number(m[2]);
  if (h === 24 && mins === 0) return 1440;
  return h >= 0 && h <= 23 && mins >= 0 && mins < 60 ? h * 60 + mins : NaN;
}

const clock = (n) => {
  const clamped = Math.max(0, Math.min(1440, Math.round(n)));
  if (clamped === 1440) return '23:59';
  return [Math.floor(clamped / 60), clamped % 60]
    .map((x) => String(x).padStart(2, '0'))
    .join(':');
};

function haversineKm(aLat, aLng, bLat, bLng) {
  const lat1 = Number(aLat);
  const lon1 = Number(aLng);
  const lat2 = Number(bLat);
  const lon2 = Number(bLng);
  if (
    aLat == null ||
    aLng == null ||
    bLat == null ||
    bLng == null ||
    !Number.isFinite(lat1) ||
    !Number.isFinite(lon1) ||
    !Number.isFinite(lat2) ||
    !Number.isFinite(lon2)
  ) {
    return null;
  }
  const R = 6371;
  const toRad = (deg) => (deg * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const sinLat = Math.sin(dLat / 2);
  const sinLon = Math.sin(dLon / 2);
  const h =
    sinLat * sinLat +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * sinLon * sinLon;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)));
}

function travelBufferMinutes(other, place) {
  const basePad = Number(other?.buffer_mins) > 0 ? Number(other.buffer_mins) : 20;
  const km = haversineKm(
    other?.latitude ?? other?.lat,
    other?.longitude ?? other?.lng,
    place?.latitude ?? place?.lat,
    place?.longitude ?? place?.lng
  );
  if (km === null) return basePad;
  // Realistic urban mountain road factor (~1.4x distance at ~24 km/h + 12m transition)
  const estDrive = Math.ceil((km * 1.4 / 24) * 60) + 12;
  return Math.max(basePad, estDrive);
}

function extractOpeningIntervals(place, dayNumber) {
  const daySummary = place?.opening_hours_today || place?.opening_schedule_summary;
  if (daySummary && typeof daySummary === 'object') {
    const status = String(daySummary.status || '').toUpperCase();
    if (status === 'CLOSED') {
      throw new Error(
        `${place?.place_name || 'Địa điểm đã chọn'} đóng cửa vào Ngày ${dayNumber}. Vui lòng chọn ngày khác hoặc địa điểm khác.`
      );
    }
    if (Array.isArray(daySummary.intervals) && daySummary.intervals.length > 0) {
      const parsed = daySummary.intervals
        .map((iv) => {
          const s = minute(Array.isArray(iv) ? iv[0] : iv?.start || iv?.open);
          let e = minute(Array.isArray(iv) ? iv[1] : iv?.end || iv?.close);
          if (Number.isFinite(s) && Number.isFinite(e)) {
            if (e <= s) e = 1440;
            return [s, e];
          }
          return null;
        })
        .filter(Boolean);
      if (parsed.length > 0) return parsed;
    }
  }

  const rawText = String(
    daySummary?.display || place?.opening_hours || place?.opening_hours_raw || ''
  ).trim();
  if (/đóng\s*cửa|closed/i.test(rawText) && !/\d{1,2}:\d{2}/.test(rawText)) {
    throw new Error(
      `${place?.place_name || 'Địa điểm đã chọn'} đóng cửa vào Ngày ${dayNumber}. Vui lòng chọn ngày khác hoặc địa điểm khác.`
    );
  }
  const hours = [...rawText.matchAll(/(\d{1,2}:\d{2})\s*[-–—]\s*(\d{1,2}:\d{2})/g)]
    .map((m) => {
      const open = minute(m[1]);
      let close = minute(m[2]);
      if (!Number.isFinite(open) || !Number.isFinite(close)) return null;
      if (close <= open) close = 1440;
      return [open, close];
    })
    .filter(Boolean);
  return hours.length > 0 ? hours : [[0, 1440]];
}

function collectDayFixedBlocks(day, trip) {
  const blocks = [];
  const dayNum = Number(day?.day_number);
  const dayDate = String(day?.date || '').slice(0, 10);
  const seen = new Set();

  const pushEvent = (ev) => {
    if (!ev || typeof ev !== 'object') return;
    const evDay = ev.day_number != null ? Number(ev.day_number) : null;
    const evStartDate = String(ev.start_at || ev.date || '').slice(0, 10);
    if (evDay !== null && evDay !== dayNum) return;
    if (evDay === null && dayDate && evStartDate && evStartDate !== dayDate) return;

    const rawStart = minute(ev.start_time || ev.start_at);
    const rawEnd = minute(ev.end_time || ev.end_at);
    if (!Number.isFinite(rawStart)) return;
    const effEnd = Number.isFinite(rawEnd) && rawEnd >= rawStart ? rawEnd : rawStart + 30;
    const bufBefore = Math.max(0, Number(ev.buffer_before_mins) || 0);
    const bufAfter = Math.max(0, Number(ev.buffer_after_mins) || 0);
    const key = `${rawStart}-${effEnd}-${bufBefore}-${bufAfter}`;
    if (seen.has(key)) return;
    seen.add(key);
    blocks.push({
      start: Math.max(0, rawStart - bufBefore),
      end: Math.min(1440, effEnd + bufAfter),
      latitude: ev.latitude ?? ev.start_lat ?? null,
      longitude: ev.longitude ?? ev.start_lng ?? null,
      buffer_mins: 20
    });
  };

  (Array.isArray(day?.fixed_events) ? day.fixed_events : []).forEach(pushEvent);
  (Array.isArray(trip?.fixed_events) ? trip.fixed_events : []).forEach(pushEvent);
  return blocks;
}

function resolveDayWindows(day, trip) {
  const dayNum = Number(day?.day_number);
  if (Array.isArray(day?.activity_windows) && day.activity_windows.length > 0) {
    return day.activity_windows
      .map((x) => [minute(x.start_time), minute(x.end_time)])
      .filter(([a, b]) => Number.isFinite(a) && Number.isFinite(b) && a < b);
  }
  if (Array.isArray(trip?.activity_windows)) {
    const matched = trip.activity_windows
      .filter((w) => Number(w?.day_number) === dayNum)
      .map((x) => [minute(x.start_time), minute(x.end_time)])
      .filter(([a, b]) => Number.isFinite(a) && Number.isFinite(b) && a < b);
    if (matched.length > 0) return matched;
    throw new Error(
      `Ngày ${dayNum} không còn khung giờ trống ngoài lịch di chuyển/nhận trả phòng cố định. Vui lòng chọn ngày khác.`
    );
  }
  return [[480, 1320]];
}

// Pick a feasible free slot respecting activity_windows, fixed_events, opening hours, duration and travel buffers.
// The Backend remains the final authoritative validator for real routes, schedules and budget.
export function freeSlot(day, place = {}, trip = null) {
  const dayNum = Number(day?.day_number) || 1;
  const windows = resolveDayWindows(day, trip);
  const hours = extractOpeningIntervals(place, dayNum);
  const items = Array.isArray(day?.items) ? day.items : [];
  const itemBlocks = items
    .map((x) => ({
      start: minute(x.start_time),
      end: minute(x.end_time),
      latitude: x.latitude,
      longitude: x.longitude,
      buffer_mins: 20
    }))
    .filter((b) => Number.isFinite(b.start) && Number.isFinite(b.end));
  const fixedBlocks = collectDayFixedBlocks(day, trip);
  const allBlocks = [...itemBlocks, ...fixedBlocks];

  const suggestedDur = Number(place?.avg_duration_mins || place?.duration_minutes);
  const minReasonable =
    Number.isFinite(suggestedDur) && suggestedDur >= 30
      ? Math.max(30, Math.ceil(suggestedDur / 3))
      : 45;
  const baseCandidates = [
    ...(Number.isFinite(suggestedDur) && suggestedDur >= 45 && suggestedDur <= 180
      ? [Math.round(suggestedDur / 5) * 5]
      : []),
    90,
    60,
    45
  ];
  const durations = Array.from(new Set(baseCandidates)).filter((d) => d >= minReasonable);

  const lastItemEnd = Math.max(0, ...itemBlocks.map((b) => b.end));

  for (const duration of durations) {
    const slots = [];
    for (const [lo, hi] of windows) {
      for (const [open, close] of hours) {
        const effLo = Math.max(480, lo, open);
        const effHi = Math.min(1320, hi, close <= open ? 1440 : close);
        const start = Math.ceil(effLo / 5) * 5;
        for (let a = start; a + duration <= effHi; a += 5) {
          const fitsAll = allBlocks.every((blk) => {
            const pad = travelBufferMinutes(blk, place);
            return a >= blk.end + pad || a + duration + pad <= blk.start;
          });
          if (fitsAll) slots.push(a);
        }
      }
    }
    const chosen = slots.find((s) => s >= lastItemEnd) ?? slots[0];
    if (chosen != null) {
      return {
        start_time: clock(chosen),
        end_time: clock(chosen + duration),
        duration_minutes: duration
      };
    }
  }

  throw new Error(
    `Không tìm được khung giờ trống trong Ngày ${dayNum} phù hợp với giờ mở cửa và thời gian di chuyển cho "${place?.place_name || 'địa điểm đã chọn'}". Hãy chọn khung giờ khác hoặc chuyển sang ngày khác.`
  );
}

/**
 * Swap two stops on the same day while preserving their outer time envelope [s1, e2],
 * each stop's visit duration, and the exact travel gap between them.
 */
export function swapStopsPreservingEnvelope(items, idxA, idxB) {
  if (!Array.isArray(items)) return items;
  const lo = Math.min(idxA, idxB);
  const hi = Math.max(idxA, idxB);
  if (lo < 0 || hi >= items.length || lo === hi) return items;

  const first = items[lo];
  const second = items[hi];
  const s1 = minute(first?.start_time);
  const e1 = minute(first?.end_time);
  const s2 = minute(second?.start_time);
  const e2 = minute(second?.end_time);

  const next = items.map((it) => ({ ...it }));
  next[lo] = { ...second };
  next[hi] = { ...first };

  if (
    hi === lo + 1 &&
    Number.isFinite(s1) &&
    Number.isFinite(e1) &&
    Number.isFinite(s2) &&
    Number.isFinite(e2) &&
    e1 > s1 &&
    e2 > s2 &&
    s2 >= e1
  ) {
    const durFirst = e1 - s1;
    const durSecond = e2 - s2;
    next[lo].start_time = clock(s1);
    next[lo].end_time = clock(s1 + durSecond);
    next[hi].start_time = clock(e2 - durFirst);
    next[hi].end_time = clock(e2);
  }

  return next;
}

export function sameSchedule(actual, wanted) {
  return (
    Array.isArray(actual) &&
    Array.isArray(wanted) &&
    actual.length === wanted.length &&
    wanted.every((d) => {
      const got = actual.find((a) => Number(a.day_number) === Number(d.day_number))?.items;
      return (
        Array.isArray(got) &&
        got.length === d.items.length &&
        d.items.every(
          (x, i) =>
            x.place_id === got[i].place_id &&
            (!x.item_id || x.item_id === got[i].item_id) &&
            String(x.start_time || '').slice(0, 5) === String(got[i].start_time || '').slice(0, 5) &&
            String(x.end_time || '').slice(0, 5) === String(got[i].end_time || '').slice(0, 5)
        )
      );
    })
  );
}
