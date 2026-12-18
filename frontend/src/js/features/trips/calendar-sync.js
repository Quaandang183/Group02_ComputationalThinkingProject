/**
 * // Đường dẫn: frontend/src/js/features/trips/calendar-sync.js
 * TripWise - Google Calendar Sync Controller (src/screens/trip/itinerary.html)
 * Thay thế tính năng Xuất PDF bằng Áp dụng vào Google Calendar:
 * - Cách 1: Xuất / mở tệp lịch chuẩn RFC 5545 (.ics, UTC+7 Asia/Ho_Chi_Minh, kèm nhắc lịch 30 phút) cho toàn bộ chuyến đi
 * - Cách 2: Mở trực tiếp từng sự kiện lên Google Calendar (action=TEMPLATE) trên Web & Android
 */

import { escapeHtml } from '../../core/auth-storage.js';
import { tripsService, formatTripCost } from '../../services/trips.service.js';
import { shareOrDownloadCalendarFile } from '../../native/share.js';
import { showToast, setButtonLoading } from '../../components/ui-state.js';
import calendarIconUrl from '../../../images/icons/icon-ggcalendar.svg';

const VN_TZ = 'Asia/Ho_Chi_Minh';
const DEFAULT_EVENT_DURATION_MIN = 60;

function stripVietnameseForFilename(text) {
  return String(text || 'Lich_Trinh')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .replace(/Đ/g, 'D')
    .replace(/[^a-zA-Z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 48);
}

/**
 * Tạo tên file .ics chuẩn đa nền tảng: TripWise_<TenChuyenDi>.ics
 */
export function buildTripCalendarFilename(trip) {
  const slug = stripVietnameseForFilename(trip?.title || trip?.destination || 'Chuyen_Di');
  return `TripWise_${slug || 'Chuyen_Di'}.ics`;
}

function parseIsoDateParts(isoStr) {
  const m = String(isoStr || '').trim().match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  const day = Number(m[3]);
  if (!Number.isFinite(year) || !Number.isFinite(month) || !Number.isFinite(day)) return null;
  if (month < 1 || month > 12 || day < 1 || day > 31) return null;
  return { year, month, day };
}

function getTodayIsoLocal() {
  const now = new Date();
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function addDaysToIso(baseIso, offsetDays = 0) {
  const parts = parseIsoDateParts(baseIso) || parseIsoDateParts(getTodayIsoLocal());
  const utcMs = Date.UTC(parts.year, parts.month - 1, parts.day + (Number(offsetDays) || 0));
  const dt = new Date(utcMs);
  const y = dt.getUTCFullYear();
  const m = String(dt.getUTCMonth() + 1).padStart(2, '0');
  const d = String(dt.getUTCDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function formatDateVN(isoStr) {
  const parts = parseIsoDateParts(isoStr);
  if (!parts) return String(isoStr || '');
  return `${String(parts.day).padStart(2, '0')}/${String(parts.month).padStart(2, '0')}/${parts.year}`;
}

/**
 * Chuyển chuỗi giờ ("08:30", "8:30 AM", "02:30 PM", "14h30") thành tổng số phút trong ngày.
 */
function parseTimeToMinutes(rawTime) {
  const str = String(rawTime || '').trim();
  if (!str) return null;
  const match = str.match(/^(\d{1,2})\s*[:hH]\s*(\d{2})(?:\s*(AM|PM))?$/i);
  if (!match) return null;
  let hours = Number(match[1]);
  const minutes = Number(match[2]);
  const meridiem = match[3] ? match[3].toUpperCase() : '';
  if (!Number.isFinite(hours) || !Number.isFinite(minutes) || minutes < 0 || minutes > 59) return null;
  if (meridiem) {
    if (hours < 1 || hours > 12) return null;
    if (meridiem === 'AM' && hours === 12) hours = 0;
    if (meridiem === 'PM' && hours < 12) hours += 12;
  } else if (hours < 0 || hours > 23) {
    return null;
  }
  return hours * 60 + minutes;
}

function formatMinutesAsHHMM(totalMinutes) {
  const normalized = ((Math.floor(totalMinutes) % 1440) + 1440) % 1440;
  const hh = String(Math.floor(normalized / 60)).padStart(2, '0');
  const mm = String(normalized % 60).padStart(2, '0');
  return `${hh}:${mm}`;
}

function formatDateTimeStamp(isoDate, totalMinutes) {
  const dayOffset = Math.floor(totalMinutes / 1440);
  const clampedMins = ((Math.floor(totalMinutes) % 1440) + 1440) % 1440;
  const targetIso = addDaysToIso(isoDate, dayOffset);
  const compactDate = targetIso.replace(/-/g, '');
  const hh = String(Math.floor(clampedMins / 60)).padStart(2, '0');
  const mm = String(clampedMins % 60).padStart(2, '0');
  return `${compactDate}T${hh}${mm}00`;
}

function buildGoogleCalendarTemplateUrl(ev) {
  const params = new URLSearchParams({
    action: 'TEMPLATE',
    text: ev.summary,
    dates: `${ev.startStamp}/${ev.endStamp}`,
    ctz: VN_TZ,
    location: ev.location,
    details: ev.description
  });
  return `https://calendar.google.com/calendar/render?${params.toString()}`;
}

function escapeIcsText(val) {
  return String(val || '')
    .replace(/\\/g, '\\\\')
    .replace(/\r\n|\r|\n/g, '\\n')
    .replace(/;/g, '\\;')
    .replace(/,/g, '\\,');
}

function foldIcsLine(line) {
  const str = String(line || '');
  if (str.length <= 72) return str;
  const chunks = [];
  let i = 0;
  while (i < str.length) {
    chunks.push(i === 0 ? str.slice(i, i + 72) : ` ${str.slice(i, i + 71)}`);
    i += i === 0 ? 72 : 71;
  }
  return chunks.join('\r\n');
}

function formatUtcTimestampNow() {
  const now = new Date();
  const y = now.getUTCFullYear();
  const m = String(now.getUTCMonth() + 1).padStart(2, '0');
  const d = String(now.getUTCDate()).padStart(2, '0');
  const hh = String(now.getUTCHours()).padStart(2, '0');
  const mm = String(now.getUTCMinutes()).padStart(2, '0');
  const ss = String(now.getUTCSeconds()).padStart(2, '0');
  return `${y}${m}${d}T${hh}${mm}${ss}Z`;
}

/**
 * Chuẩn hóa toàn bộ hoạt động trong chuyến đi thành danh sách sự kiện Google Calendar hợp lệ.
 * Tự động xử lý thiếu giờ kết thúc (+60p hoặc duration_minutes) và lịch qua đêm.
 */
export function buildTripCalendarEvents(trip) {
  if (!trip || !Array.isArray(trip.days)) return [];
  const baseStartDate = parseIsoDateParts(trip.start_date) ? trip.start_date : getTodayIsoLocal();
  const tripTitle = String(trip.title || trip.destination || 'Chuyến đi TripWise').trim();
  const tripDest = String(trip.destination || '').trim();
  const events = [];

  trip.days.forEach((day, dayIdx) => {
    const dayNumber = Number(day?.day_number) || dayIdx + 1;
    const dateIso = parseIsoDateParts(day?.date) ? day.date : addDaysToIso(baseStartDate, dayNumber - 1);
    const dateLabel = formatDateVN(dateIso);
    const items = Array.isArray(day?.items) ? day.items : [];

    items.forEach((item, itemIdx) => {
      const placeName = String(item?.place_name || item?.title || `Hoạt động ${itemIdx + 1}`).trim();
      let startMin = parseTimeToMinutes(item?.start_time);
      if (startMin === null) {
        startMin = Math.min(20 * 60, 9 * 60 + itemIdx * 120);
      }

      let endMin = parseTimeToMinutes(item?.end_time);
      const fallbackDuration =
        Number(item?.duration_minutes) > 0 ? Math.round(Number(item.duration_minutes)) : DEFAULT_EVENT_DURATION_MIN;

      if (endMin === null) {
        endMin = startMin + fallbackDuration;
      } else if (endMin <= startMin) {
        // Hỗ trợ hoạt động qua đêm (VD: 22:00 -> 01:30 hôm sau) hoặc end === start
        endMin = item?.end_time === item?.start_time ? startMin + fallbackDuration : endMin + 1440;
      }

      const startStamp = formatDateTimeStamp(dateIso, startMin);
      const endStamp = formatDateTimeStamp(dateIso, endMin);
      const startTimeStr = formatMinutesAsHHMM(startMin);
      const endTimeStr = formatMinutesAsHHMM(endMin);
      const isOvernight = endMin >= 1440;

      const location = String(item?.address || tripDest || placeName).trim();
      const costVal = Number(item?.estimated_cost);
      const detailParts = [`Chuyến đi: ${tripTitle} (Ngày ${dayNumber} · ${dateLabel})`];
      if (Number.isFinite(costVal) && costVal > 0) {
        detailParts.push(`Chi phí dự kiến: ${formatTripCost(costVal)}`);
      }
      if (item?.cultural_note) {
        detailParts.push(`Ghi chú văn hóa: ${String(item.cultural_note).trim()}`);
      }
      const description = detailParts.join('\n');
      const summary = `${placeName} — ${tripTitle}`;

      const eventObj = {
        id: String(item?.item_id || `d${dayNumber}_${itemIdx + 1}`),
        dayNumber,
        dateIso,
        dateLabel,
        placeName,
        summary,
        location,
        description,
        startTimeStr,
        endTimeStr,
        isOvernight,
        startStamp,
        endStamp
      };
      eventObj.gcalUrl = buildGoogleCalendarTemplateUrl(eventObj);
      events.push(eventObj);
    });
  });

  return events;
}

/**
 * Sinh chuỗi .ics chuẩn RFC 5545 UTF-8 gồm đủ VTIMEZONE Asia/Ho_Chi_Minh, các VEVENT và VALARM 30 phút.
 */
export function buildTripIcsContent(trip, precomputedEvents = null) {
  const events = Array.isArray(precomputedEvents) ? precomputedEvents : buildTripCalendarEvents(trip);
  if (!events.length) {
    throw new Error('Chuyến đi chưa có hoạt động nào để đồng bộ vào Google Calendar.');
  }

  const tripId = String(trip?.trip_id || 'tripwise').replace(/[^a-zA-Z0-9_-]/g, '');
  const tripTitle = String(trip?.title || trip?.destination || 'Lịch trình TripWise').trim();
  const dtStamp = formatUtcTimestampNow();

  const lines = [
    'BEGIN:VCALENDAR',
    'VERSION:2.0',
    'PRODID:-//TripWise//Itinerary//VN',
    'CALSCALE:GREGORIAN',
    'METHOD:PUBLISH',
    foldIcsLine(`X-WR-CALNAME:${escapeIcsText(tripTitle)}`),
    'X-WR-TIMEZONE:Asia/Ho_Chi_Minh',
    'BEGIN:VTIMEZONE',
    'TZID:Asia/Ho_Chi_Minh',
    'X-LIC-LOCATION:Asia/Ho_Chi_Minh',
    'BEGIN:STANDARD',
    'TZOFFSETFROM:+0700',
    'TZOFFSETTO:+0700',
    'TZNAME:+07',
    'DTSTART:19700101T000000',
    'END:STANDARD',
    'END:VTIMEZONE'
  ];

  events.forEach((ev, idx) => {
    lines.push(
      'BEGIN:VEVENT',
      foldIcsLine(`UID:tripwise-${tripId || 'plan'}-${idx + 1}-${ev.startStamp}@tripwise.vn`),
      `DTSTAMP:${dtStamp}`,
      `DTSTART;TZID=Asia/Ho_Chi_Minh:${ev.startStamp}`,
      `DTEND;TZID=Asia/Ho_Chi_Minh:${ev.endStamp}`,
      foldIcsLine(`SUMMARY:${escapeIcsText(ev.summary)}`),
      foldIcsLine(`LOCATION:${escapeIcsText(ev.location)}`),
      foldIcsLine(`DESCRIPTION:${escapeIcsText(ev.description)}`),
      'STATUS:CONFIRMED',
      'BEGIN:VALARM',
      'ACTION:DISPLAY',
      'TRIGGER:-PT30M',
      foldIcsLine(`DESCRIPTION:${escapeIcsText(`Nhắc lịch TripWise: ${ev.placeName}`)}`),
      'END:VALARM',
      'END:VEVENT'
    );
  });

  lines.push('END:VCALENDAR', '');
  return lines.join('\r\n');
}

async function resolveCurrentTripForCalendar() {
  const params = new URLSearchParams(window.location.search);
  const urlTripId = params.get('trip_id') || '';
  let trip = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip();

  if (urlTripId && (!trip || trip.trip_id !== urlTripId)) {
    const history = tripsService.getTripsHistory();
    trip = history.find((item) => item && item.trip_id === urlTripId) || trip;
    if (!trip || trip.trip_id !== urlTripId || !Array.isArray(trip.days) || !trip.days.length) {
      try {
        const fetched = await tripsService.getTripDetail(urlTripId);
        if (fetched) trip = fetched;
      } catch {
        // Fallback giữ dữ liệu cục bộ nếu có
      }
    }
  }
  return trip;
}

function ensureCalendarSyncModal() {
  const host = document.querySelector('.app-container') || document.body;
  let backdrop = document.getElementById('googleCalendarBackdrop');
  if (backdrop) return backdrop;

  backdrop = document.createElement('div');
  backdrop.id = 'googleCalendarBackdrop';
  backdrop.className = 'gcal-modal-backdrop';
  backdrop.setAttribute('role', 'dialog');
  backdrop.setAttribute('aria-modal', 'true');
  backdrop.setAttribute('aria-hidden', 'true');
  backdrop.setAttribute('aria-labelledby', 'googleCalendarModalTitle');

  backdrop.innerHTML = `
    <div class="gcal-modal-sheet" id="googleCalendarSheet">
      <div class="gcal-modal-header">
        <div class="gcal-modal-head-left">
          <div class="gcal-modal-icon-badge" aria-hidden="true">
            <img src="${escapeHtml(calendarIconUrl)}" alt="" width="18" height="18">
          </div>
          <div class="gcal-modal-head-text">
            <h2 class="gcal-modal-title" id="googleCalendarModalTitle">Áp dụng vào Google Calendar</h2>
            <p class="gcal-modal-sub" id="googleCalendarModalSub">Đồng bộ lịch trình chuyến đi</p>
          </div>
        </div>
        <button type="button" class="gcal-modal-close" id="btnCloseGoogleCalendarModal" aria-label="Đóng hộp thoại Google Calendar">✕</button>
      </div>

      <div class="gcal-modal-body">
        <section class="gcal-bulk-card" aria-label="Đồng bộ toàn bộ lịch trình">
          <span class="gcal-section-badge">Đồng bộ toàn bộ chuyến đi (.ics)</span>
          <p class="gcal-bulk-desc" id="googleCalendarBulkDesc">
            Tạo tệp lịch chuẩn Google Calendar (.ics, múi giờ UTC+7, tự động nhắc trước 30 phút) để nhập toàn bộ lịch trình chỉ với 1 chạm.
          </p>
          <button type="button" class="btn-gcal-sync-all" id="btnSyncAllGoogleCalendar">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect>
              <line x1="16" y1="2" x2="16" y2="6"></line>
              <line x1="8" y1="2" x2="8" y2="6"></line>
              <line x1="3" y1="10" x2="21" y2="10"></line>
            </svg>
            <span>Thêm toàn bộ lịch trình vào Google Calendar</span>
          </button>
        </section>
      </div>
    </div>
  `;

  host.appendChild(backdrop);
  return backdrop;
}

function initGoogleCalendarSync() {
  const triggerBtn = document.getElementById('btn-sync-google-calendar');
  if (!triggerBtn) return;

  const backdrop = ensureCalendarSyncModal();
  const sheet = document.getElementById('googleCalendarSheet');
  const closeBtn = document.getElementById('btnCloseGoogleCalendarModal');
  const subEl = document.getElementById('googleCalendarModalSub');
  const bulkDescEl = document.getElementById('googleCalendarBulkDesc');
  const btnSyncAll = document.getElementById('btnSyncAllGoogleCalendar');

  let currentTrip = null;
  let currentEvents = [];
  let isSyncingAll = false;

  function setModalOpen(open) {
    backdrop.classList.toggle('open', open);
    backdrop.setAttribute('aria-hidden', open ? 'false' : 'true');
  }

  function renderModalEvents(trip, events) {
    if (subEl) {
      const title = trip?.title || trip?.destination || 'Lịch trình chuyến đi';
      subEl.textContent = `${title} • ${events.length} hoạt động`;
    }
    if (bulkDescEl) {
      bulkDescEl.textContent = `Xuất tệp .ics chuẩn Google Calendar gồm toàn bộ ${events.length} sự kiện theo múi giờ Việt Nam (UTC+7), tự động nhắc trước 30 phút.`;
    }
  }

  async function handleSyncAll() {
    if (isSyncingAll || !currentTrip || !currentEvents.length) return;
    isSyncingAll = true;
    setButtonLoading(btnSyncAll, true, 'Đang tạo lịch .ics...');

    try {
      const icsContent = buildTripIcsContent(currentTrip, currentEvents);
      const filename = buildTripCalendarFilename(currentTrip);
      const delivery = await shareOrDownloadCalendarFile(icsContent, filename, {
        title: `Lịch trình ${currentTrip.title || currentTrip.destination || 'TripWise'}`,
        text: `Đồng bộ ${currentEvents.length} hoạt động vào Google Calendar`
      });

      if (typeof window !== 'undefined') {
        window.__TRIPWISE_LAST_CALENDAR_EXPORT__ = {
          filename: delivery.filename,
          size: delivery.size,
          eventCount: currentEvents.length,
          icsContent,
          method: delivery.method,
          success: delivery.success,
          timestamp: Date.now()
        };
      }

      if (delivery.success) {
        const msg =
          delivery.method === 'capacitor-share'
            ? `Đã mở chia sẻ tệp ${delivery.filename} — chọn Google Calendar để nhập ${currentEvents.length} sự kiện!`
            : `Đã tải tệp ${delivery.filename} (${currentEvents.length} sự kiện) — mở tệp hoặc nhập vào Google Calendar.`;
        showToast(msg, 'success', 4000);
      } else {
        showToast('Đã hủy chia sẻ tệp lịch .ics.', 'info', 2500);
      }
    } catch (err) {
      console.error('[calendar-sync.js] Lỗi xuất .ics:', err);
      showToast(err?.message || 'Không thể tạo tệp Google Calendar lúc này.', 'error', 3800);
    } finally {
      isSyncingAll = false;
      setButtonLoading(btnSyncAll, false);
    }
  }

  triggerBtn.addEventListener('click', async () => {
    setButtonLoading(triggerBtn, true, '');
    try {
      const trip = await resolveCurrentTripForCalendar();
      const events = buildTripCalendarEvents(trip);
      if (!trip || !events.length) {
        showToast('Chưa có dữ liệu lịch trình hợp lệ để đồng bộ vào Google Calendar.', 'warning', 3200);
        return;
      }
      currentTrip = trip;
      currentEvents = events;
      renderModalEvents(currentTrip, currentEvents);
      setModalOpen(true);
    } finally {
      setButtonLoading(triggerBtn, false);
    }
  });

  btnSyncAll?.addEventListener('click', handleSyncAll);
  closeBtn?.addEventListener('click', () => setModalOpen(false));
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) setModalOpen(false);
  });
  sheet?.addEventListener('click', (e) => e.stopPropagation());
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && backdrop.classList.contains('open')) {
      setModalOpen(false);
    }
  });

  if (typeof window !== 'undefined') {
    window.__TRIPWISE_CALENDAR_SYNC__ = {
      buildTripCalendarEvents,
      buildTripIcsContent,
      buildTripCalendarFilename
    };
  }
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initGoogleCalendarSync);
  } else {
    initGoogleCalendarSync();
  }
}
