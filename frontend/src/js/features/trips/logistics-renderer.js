/**
 * // Đường dẫn: frontend/src/js/features/trips/logistics-renderer.js
 * TripWise - Shared Full-Trip Logistics & Fixed-Event Chronological Renderer (BE-01 / FE-02 / F-R1.3)
 * Hiển thị đầy đủ:
 * - Tất cả điểm tập trung (meeting_points), tất cả chặng di chuyển (transport_legs),
 *   tất cả nơi lưu trú (accommodation_stays), các sự kiện cố định độc lập (fixed_events),
 *   trạng thái đặt chỗ (bao gồm CANCELLED / NOT_REQUIRED) gắn đúng booking_id,
 *   và trình tự thời gian chuẩn giữa sự kiện cố định & điểm tham quan mà KHÔNG bịa giờ 14:00/12:00
 *   hay tự dịch mốc giờ đã được Backend duyệt.
 */

import { escapeHtml } from '../../core/auth-storage.js';
import {
  formatTripCost,
  renderTrustBadgeHtml,
  normalizeBookingStatus,
  buildExternalLookupUrl,
  parseTimeToMinutes
} from '../../services/trips.service.js';

function formatShortDateVN(isoStr) {
  const m = String(isoStr || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return '';
  return `${m[3]}/${m[2]}/${m[1]}`;
}

function extractIsoDateTimeLiteral(isoStr) {
  const m = String(isoStr || '').trim().match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/);
  if (!m) {
    const dOnly = String(isoStr || '').trim().match(/^(\d{4}-\d{2}-\d{2})$/);
    return { date: dOnly ? dOnly[1] : '', time: '' };
  }
  return { date: m[1], time: m[2] };
}

function getSafeExternalHref(rawUrl, fallbackUrl) {
  const candidate = String(rawUrl || '').trim();
  if (/^https?:\/\//i.test(candidate)) return candidate;
  return fallbackUrl;
}

function formatCostOrRange(exactCost, minCost, maxCost) {
  if (exactCost !== null && exactCost !== undefined && exactCost !== '' && Number.isFinite(Number(exactCost))) {
    return formatTripCost(exactCost);
  }
  const hasMin = minCost !== null && minCost !== undefined && Number.isFinite(Number(minCost));
  const hasMax = maxCost !== null && maxCost !== undefined && Number.isFinite(Number(maxCost));
  if (hasMin && hasMax && Number(maxCost) > Number(minCost)) {
    return `${formatTripCost(minCost)} – ${formatTripCost(maxCost)}`;
  }
  if (hasMin && hasMax && Number(maxCost) === Number(minCost)) {
    return formatTripCost(minCost);
  }
  if (hasMin && !hasMax) {
    return `Từ ${formatTripCost(minCost)} (chưa rõ trần)`;
  }
  return 'Chưa rõ giá / Cần tra cứu';
}

function formatLegScheduleHonest(leg) {
  const depTime = leg?.departure_time || '';
  const depDay = leg?.departure_day;
  const depDate = leg?.departure_date || '';
  const arrTime = leg?.arrival_time || '';
  const arrDay = leg?.arrival_day;
  const arrDate = leg?.arrival_date || '';

  const depPart = depTime || depDay || depDate
    ? `${depTime || 'Chưa rõ giờ'}${depDay ? ` Ngày ${depDay}` : depDate ? ` (${formatShortDateVN(depDate)})` : ''}`
    : '';
  const arrPart = arrTime || arrDay || arrDate
    ? `${arrTime || 'Chưa rõ giờ'}${arrDay ? ` Ngày ${arrDay}` : arrDate ? ` (${formatShortDateVN(arrDate)})` : ''}`
    : '';

  if (!depPart && !arrPart) return 'Chưa rõ ngày/giờ';
  if (depPart && arrPart) return `${depPart} → ${arrPart}`;
  return depPart ? `${depPart} → Chưa rõ giờ đến` : `Chưa rõ giờ đi → ${arrPart}`;
}

function formatStayCheckInOutHonest(stay) {
  const ciTime = stay?.check_in_time || '';
  const ciDay = stay?.check_in_day;
  const ciDate = stay?.check_in_date || '';
  const coTime = stay?.check_out_time || '';
  const coDay = stay?.check_out_day;
  const coDate = stay?.check_out_date || '';

  const ciLabel = ciTime || ciDay || ciDate
    ? `Check-in: ${ciTime || 'Chưa rõ giờ'}${ciDay ? ` (Ngày ${ciDay})` : ciDate ? ` (${formatShortDateVN(ciDate)})` : ''}`
    : 'Check-in: Chưa rõ ngày/giờ';
  const coLabel = coTime || coDay || coDate
    ? `Check-out: ${coTime || 'Chưa rõ giờ'}${coDay ? ` (Ngày ${coDay})` : coDate ? ` (${formatShortDateVN(coDate)})` : ''}`
    : 'Check-out: Chưa rõ ngày/giờ';

  return `${ciLabel} · ${coLabel}`;
}

function renderBookingControlHtml(target, rawStatus, editableBooking, bookingId = '') {
  const normalized = normalizeBookingStatus(rawStatus);
  if (!editableBooking) {
    return `<span class="tw-booking-pill ${normalized.className}">${escapeHtml(normalized.label)}</span>`;
  }
  const currentVal = normalized.code || 'not_booked';
  return `
    <div class="tw-booking-control-wrap">
      <span class="tw-booking-pill ${normalized.className}" data-booking-pill="${escapeHtml(target)}">${escapeHtml(normalized.label)}</span>
      <select
        class="tw-booking-select"
        data-booking-target="${escapeHtml(target)}"
        data-booking-id="${escapeHtml(bookingId || '')}"
        data-prev-status="${escapeHtml(currentVal)}"
        aria-label="Cập nhật trạng thái đặt chỗ (${escapeHtml(target)})"
      >
        <option value="not_booked" ${currentVal === 'not_booked' ? 'selected' : ''}>Chưa đặt</option>
        <option value="pending" ${currentVal === 'pending' ? 'selected' : ''}>Đang chờ</option>
        <option value="booked" ${currentVal === 'booked' ? 'selected' : ''}>Đã đặt</option>
        <option value="not_required" ${currentVal === 'not_required' ? 'selected' : ''}>Không cần đặt</option>
        <option value="cancelled" ${currentVal === 'cancelled' ? 'selected' : ''}>Đã hủy</option>
      </select>
    </div>
  `;
}

const FIXED_EVENT_TYPE_LABELS = {
  MEETING: 'Điểm tập trung',
  OUTBOUND_TRANSPORT: 'Di chuyển chiều đi',
  RETURN_TRANSPORT: 'Di chuyển chiều về',
  HOTEL_CHECKIN: 'Nhận phòng lưu trú',
  HOTEL_CHECKOUT: 'Trả phòng lưu trú',
  TRANSFER: 'Trung chuyển',
  LUGGAGE_DROP: 'Gửi hành lý',
  PERSONAL_BLOCK: 'Lịch cá nhân cố định',
  OTHER: 'Sự kiện cố định'
};

/**
 * Render thẻ Thông tin toàn chuyến đi:
 * Render ĐẦY ĐỦ tất cả điểm tập trung, tất cả chặng di chuyển (kể cả CANCELLED / NOT_REQUIRED),
 * tất cả chỗ lưu trú, sự kiện cố định độc lập và chi phí chi tiết.
 */
export function renderTripLogisticsCard(containerEl, trip, options = {}) {
  const { editableBooking = false, onBookingChange = null } = options || {};
  if (!containerEl) return;
  if (!trip || typeof trip !== 'object') {
    containerEl.style.display = 'none';
    containerEl.innerHTML = '';
    return;
  }

  const meetings =
    Array.isArray(trip.meeting_points) && trip.meeting_points.length > 0
      ? trip.meeting_points
      : trip.meeting_point
        ? [trip.meeting_point]
        : [];

  const transportLegs =
    Array.isArray(trip.transport_legs) && trip.transport_legs.length > 0
      ? trip.transport_legs
      : [
          trip.outbound_leg ? { direction: 'OUTBOUND', ...trip.outbound_leg } : null,
          trip.return_leg ? { direction: 'RETURN', ...trip.return_leg } : null
        ].filter(Boolean);

  const stays =
    Array.isArray(trip.accommodation_stays) && trip.accommodation_stays.length > 0
      ? trip.accommodation_stays
      : trip.stay
        ? [trip.stay]
        : [];

  const standaloneFixedEvents = (Array.isArray(trip.fixed_events) ? trip.fixed_events : []).filter((ev) => {
    const et = String(ev?.event_type || '').toUpperCase();
    return et && !['MEETING', 'OUTBOUND_TRANSPORT', 'RETURN_TRANSPORT', 'HOTEL_CHECKIN', 'HOTEL_CHECKOUT'].includes(et);
  });

  const breakdown = Array.isArray(trip.cost_breakdown) ? trip.cost_breakdown : [];

  const hasAny = Boolean(
    trip.origin_city ||
    meetings.length > 0 ||
    transportLegs.length > 0 ||
    stays.length > 0 ||
    standaloneFixedEvents.length > 0 ||
    breakdown.length > 0
  );

  if (!hasAny) {
    containerEl.style.display = 'none';
    containerEl.innerHTML = '';
    return;
  }

  const originLabel = trip.origin_city || trip.origin_address || 'Chưa rõ điểm xuất phát';
  const destLabel = String(trip.destination || '').split(',')[0].trim() || 'Điểm đến';
  const rows = [];

  // 1. Tất cả điểm & giờ tập trung
  meetings.forEach((mp, idx) => {
    const mpDate = mp.date ? ` · ${formatShortDateVN(mp.date)}` : '';
    const dayTag = mp.day_number ? `Ngày ${mp.day_number}` : '';
    const timeAndDate = [mp.time || 'Chưa rõ giờ', dayTag ? `(${dayTag}${mpDate})` : mpDate ? `(${mpDate.replace(/^ · /, '')})` : '']
      .filter(Boolean)
      .join(' ');
    const heading = meetings.length > 1 ? `Điểm & giờ tập trung #${idx + 1}` : 'Điểm & giờ tập trung';
    rows.push(`
      <div class="tw-logistics-row" data-logistics-block="meeting_point" data-meeting-index="${idx}">
        <div class="tw-logistics-row-top">
          <span class="tw-logistics-row-label">${escapeHtml(heading)}</span>
          ${renderTrustBadgeHtml(mp.data_status || (mp.time ? 'estimated' : 'unknown'))}
        </div>
        <div class="tw-logistics-row-main">${escapeHtml(timeAndDate)} · ${escapeHtml(mp.location || mp.title || originLabel)}</div>
        ${mp.note ? `<div class="tw-logistics-row-sub">${escapeHtml(mp.note)}</div>` : ''}
      </div>
    `);
  });

  // 2. Tất cả chặng di chuyển (outbound trước, return sau, giữ đủ mọi chặng kể cả CANCELLED / NOT_REQUIRED)
  const orderedLegs = [
    ...transportLegs.filter((l) => String(l.direction || '').toUpperCase() !== 'RETURN'),
    ...transportLegs.filter((l) => String(l.direction || '').toUpperCase() === 'RETURN')
  ];
  const outboundCount = orderedLegs.filter((l) => String(l.direction || '').toUpperCase() !== 'RETURN').length;
  const returnCount = orderedLegs.filter((l) => String(l.direction || '').toUpperCase() === 'RETURN').length;
  let outSeq = 0;
  let retSeq = 0;

  orderedLegs.forEach((leg, idx) => {
    const isReturn = String(leg.direction || '').toUpperCase() === 'RETURN';
    if (isReturn) retSeq += 1;
    else outSeq += 1;
    const isCancelled = String(leg.booking_status || '').toUpperCase() === 'CANCELLED';
    const isNotRequired = String(leg.booking_status || '').toUpperCase() === 'NOT_REQUIRED';
    const targetKey = isReturn
      ? returnCount > 1
        ? `return_leg_${retSeq}`
        : 'return_leg'
      : outboundCount > 1
        ? `outbound_leg_${outSeq}`
        : 'outbound_leg';
    const dirTitle = isReturn
      ? returnCount > 1
        ? `Chặng về #${retSeq}`
        : 'Chặng về'
      : outboundCount > 1
        ? `Chặng đi #${outSeq}`
        : 'Chặng đi';
    const legHref = getSafeExternalHref(
      leg.lookup_url,
      buildExternalLookupUrl('transport', {
        originCity: isReturn ? trip.destination : trip.origin_city,
        destination: isReturn ? trip.origin_city : trip.destination,
        startDate: leg.departure_date || (isReturn ? trip.end_date : trip.start_date),
        transportMode: leg.mode || trip.transport_mode
      })
    );
    const scheduleLine = formatLegScheduleHonest(leg);
    const routeMain = `${leg.from_station || (isReturn ? destLabel : originLabel)} → ${leg.to_station || (isReturn ? originLabel : destLabel)}`;
    const costLine = isCancelled
      ? 'Đã hủy (không tính vào chi phí)'
      : formatCostOrRange(leg.estimated_cost, leg.total_cost_min, leg.total_cost_max);

    rows.push(`
      <div class="tw-logistics-row ${isCancelled ? 'is-cancelled' : ''}" data-logistics-block="${isReturn ? 'return_leg' : 'outbound_leg'}" data-transport-id="${escapeHtml(leg.booking_id || leg.transport_id || `leg_${idx}`)}" data-booking-status="${escapeHtml(String(leg.booking_status || '').toUpperCase())}">
        <div class="tw-logistics-row-top">
          <span class="tw-logistics-row-label">${escapeHtml(dirTitle)} · ${escapeHtml(leg.mode_label || leg.mode || trip.transport_mode || 'Di chuyển')}</span>
          <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
            ${leg.is_overnight ? '<span class="tw-overnight-pill">Chặng qua đêm</span>' : ''}
            ${isCancelled ? '<span class="tw-booking-pill is-unbooked">Đã hủy</span>' : ''}
            ${renderTrustBadgeHtml(leg.data_status || (leg.estimated_cost != null ? 'estimated' : 'unknown'))}
          </div>
        </div>
        <div class="tw-logistics-row-main" ${isCancelled ? 'style="text-decoration:line-through;opacity:0.7;"' : ''}>${escapeHtml(routeMain)}</div>
        <div class="tw-logistics-row-sub">Khởi hành / Đến nơi: <strong>${escapeHtml(scheduleLine)}</strong> · Chi phí: <strong>${escapeHtml(costLine)}</strong></div>
        <div class="tw-logistics-row-footer">
          ${renderBookingControlHtml(targetKey, leg.booking_status || trip.booking_status, editableBooking, leg.booking_id || leg.transport_id || '')}
          ${!isCancelled && !isNotRequired ? `<a href="${escapeHtml(legHref)}" class="tw-lookup-link" target="_blank" rel="noopener noreferrer">${isReturn ? 'Tra cứu vé về ↗' : 'Tra cứu vé đi ↗'}</a>` : ''}
        </div>
      </div>
    `);
  });

  // 3. Tất cả nơi lưu trú (KHÔNG bịa 14:00 / 12:00 khi thiếu dữ liệu)
  stays.forEach((stay, idx) => {
    const isCancelled = String(stay.booking_status || '').toUpperCase() === 'CANCELLED';
    const isNotRequired = String(stay.booking_status || '').toUpperCase() === 'NOT_REQUIRED';
    const targetKey = stays.length > 1 ? `stay_${idx + 1}` : 'stay';
    const stayHref = getSafeExternalHref(
      stay.lookup_url,
      buildExternalLookupUrl('stay', {
        destination: trip.destination,
        startDate: stay.check_in_date || trip.start_date,
        endDate: stay.check_out_date || trip.end_date,
        stayName: stay.name || stay.type
      })
    );
    const roomsPart = stay.rooms !== null && stay.rooms !== undefined ? `${stay.rooms} phòng` : 'Chưa rõ số phòng';
    const nightsPart = stay.nights !== null && stay.nights !== undefined ? `${stay.nights} đêm` : 'Chưa rõ số đêm';
    const roomsInfo = `${roomsPart} · ${nightsPart}`;
    const checkInOut = formatStayCheckInOutHonest(stay);
    const stayHeading = stays.length > 1 ? `Nơi lưu trú #${idx + 1} (${roomsInfo})` : `Nơi lưu trú (${roomsInfo})`;
    const costLine = isCancelled
      ? 'Đã hủy (không tính vào chi phí)'
      : formatCostOrRange(stay.estimated_cost, stay.total_cost_min, stay.total_cost_max);

    rows.push(`
      <div class="tw-logistics-row ${isCancelled ? 'is-cancelled' : ''}" data-logistics-block="stay" data-accommodation-id="${escapeHtml(stay.booking_id || stay.accommodation_id || `stay_${idx}`)}" data-booking-status="${escapeHtml(String(stay.booking_status || '').toUpperCase())}">
        <div class="tw-logistics-row-top">
          <span class="tw-logistics-row-label">${escapeHtml(stayHeading)}</span>
          <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
            ${isCancelled ? '<span class="tw-booking-pill is-unbooked">Đã hủy</span>' : ''}
            ${renderTrustBadgeHtml(stay.data_status || (stay.estimated_cost != null ? 'estimated' : 'unknown'))}
          </div>
        </div>
        <div class="tw-logistics-row-main" ${isCancelled ? 'style="text-decoration:line-through;opacity:0.7;"' : ''}>${escapeHtml(stay.name || stay.type || 'Lưu trú địa phương')}</div>
        <div class="tw-logistics-row-sub">${escapeHtml(checkInOut)} · Dự kiến: <strong>${escapeHtml(costLine)}</strong></div>
        <div class="tw-logistics-row-footer">
          ${renderBookingControlHtml(targetKey, stay.booking_status || trip.booking_status, editableBooking, stay.booking_id || stay.accommodation_id || '')}
          ${!isCancelled && !isNotRequired ? `<a href="${escapeHtml(stayHref)}" class="tw-lookup-link" target="_blank" rel="noopener noreferrer">Tra cứu phòng ↗</a>` : ''}
        </div>
      </div>
    `);
  });

  // 4. Các sự kiện cố định độc lập (TRANSFER, LUGGAGE_DROP, PERSONAL_BLOCK...)
  standaloneFixedEvents.forEach((ev, idx) => {
    const s = extractIsoDateTimeLiteral(ev.start_at);
    const e = extractIsoDateTimeLiteral(ev.end_at);
    const et = String(ev.event_type || 'OTHER').toUpperCase();
    const timeRange = s.time
      ? `${s.time}${e.time ? ` – ${e.time}` : ''}${s.date ? ` (${formatShortDateVN(s.date)})` : ''}`
      : 'Chưa rõ ngày/giờ';
    rows.push(`
      <div class="tw-logistics-row" data-logistics-block="fixed_event" data-event-id="${escapeHtml(ev.event_id || `fe_${idx}`)}">
        <div class="tw-logistics-row-top">
          <span class="tw-logistics-row-label">${escapeHtml(FIXED_EVENT_TYPE_LABELS[et] || 'Sự kiện cố định')}</span>
          ${renderTrustBadgeHtml('estimated')}
        </div>
        <div class="tw-logistics-row-main">${escapeHtml(ev.title || FIXED_EVENT_TYPE_LABELS[et] || 'Sự kiện cố định')}</div>
        <div class="tw-logistics-row-sub">${escapeHtml(timeRange)}${ev.location_name ? ` · ${escapeHtml(ev.location_name)}` : ''}</div>
      </div>
    `);
  });

  const breakdownHtml = breakdown.length > 0
    ? `
      <div class="tw-cost-breakdown-box" data-logistics-block="cost_breakdown">
        <div class="tw-cost-breakdown-title">Chi phí chi tiết theo nhóm (tham khảo &amp; xác minh)</div>
        ${breakdown.map((c) => `
          <div class="tw-cost-breakdown-row">
            <div class="tw-cost-breakdown-left">
              <span>${escapeHtml(c.label || c.key)}</span>
              ${renderTrustBadgeHtml(c.data_status || (c.amount != null ? 'estimated' : 'unknown'))}
            </div>
            <span class="tw-cost-breakdown-amt">${escapeHtml(formatCostOrRange(c.amount, c.min_amount, c.max_amount))}</span>
          </div>
        `).join('')}
      </div>
    `
    : '';

  containerEl.style.display = 'flex';
  containerEl.innerHTML = `
    <div class="tw-logistics-head">
      <h2 class="tw-logistics-title">Hành trình toàn chuyến đi</h2>
      <span class="tw-logistics-route">${escapeHtml(originLabel)} ↔ ${escapeHtml(destLabel)}</span>
    </div>
    <div class="tw-logistics-grid">
      ${rows.join('')}
    </div>
    ${breakdownHtml}
  `;

  if (editableBooking && typeof onBookingChange === 'function') {
    containerEl.querySelectorAll('.tw-booking-select').forEach((sel) => {
      sel.addEventListener('change', () => {
        const target = sel.dataset.bookingTarget || '';
        const bookingId = sel.dataset.bookingId || '';
        const prevStatus = sel.dataset.prevStatus || 'not_booked';
        const nextStatus = sel.value || 'not_booked';
        onBookingChange(target, nextStatus, prevStatus, sel, bookingId);
      });
    });
  }
}

function fixedEventTieOrder(eventType) {
  const et = String(eventType || '').toUpperCase();
  if (et === 'RETURN_TRANSPORT' || et === 'HOTEL_CHECKOUT') return 2;
  return 0;
}

/**
 * Thu thập các sự kiện cố định cho một ngày cụ thể (ưu tiên dữ liệu authoritative từ Backend,
 * khử trùng lặp theo event_id, giữ nguyên mốc giờ Backend, chỉ fallback sang legacy mock khi không có fixed_events).
 */
export function collectDayFixedEvents(trip, dayObj) {
  if (!trip || !dayObj) return [];
  const dayNumber = Number(dayObj.day_number) || 1;
  const dayDate = String(dayObj.date || '').slice(0, 10);

  const hasAuthoritativeFixedEvents =
    (Array.isArray(dayObj.fixed_events) && dayObj.fixed_events.length > 0) ||
    (Array.isArray(trip.fixed_events) && trip.fixed_events.length > 0) ||
    Boolean(trip.logistics);

  const result = [];
  const seen = new Set();

  const pushUnique = (ev) => {
    if (!ev) return;
    const dedupKey = ev.event_id
      ? `id:${ev.event_id}`
      : `sig:${String(ev.event_type || '').toUpperCase()}::${ev.start_at || ev.start_time || ''}::${String(ev.title || '').trim().toLowerCase()}`;
    if (seen.has(dedupKey)) return;
    seen.add(dedupKey);
    result.push(ev);
  };

  if (hasAuthoritativeFixedEvents) {
    const rawDayEvents =
      Array.isArray(dayObj.fixed_events) && dayObj.fixed_events.length > 0
        ? dayObj.fixed_events
        : (Array.isArray(trip.fixed_events) ? trip.fixed_events : []).filter((ev) => {
            if (!dayDate) return false;
            const s = extractIsoDateTimeLiteral(ev.start_at);
            const e = extractIsoDateTimeLiteral(ev.end_at);
            if (!s.date) return false;
            if (s.date === dayDate) return true;
            if (e.date && s.date < dayDate && dayDate <= e.date) return true;
            return false;
          });

    rawDayEvents.forEach((ev) => {
      const s = extractIsoDateTimeLiteral(ev.start_at);
      const e = extractIsoDateTimeLiteral(ev.end_at);
      const isOvernightContinuation = Boolean(
        ev.is_overnight_continuation || (dayDate && s.date && s.date < dayDate)
      );
      const isOvernightStart = Boolean(s.date && e.date && e.date > s.date && (!dayDate || s.date === dayDate));
      const sortMinutes = isOvernightContinuation ? 0 : parseTimeToMinutes(s.time) ?? 0;

      pushUnique({
        event_id: ev.event_id || null,
        event_type: String(ev.event_type || 'OTHER').toUpperCase(),
        title: ev.title || FIXED_EVENT_TYPE_LABELS[String(ev.event_type || '').toUpperCase()] || 'Sự kiện cố định',
        location_name: ev.location_name || '',
        notes: ev.notes || '',
        start_at: ev.start_at || null,
        end_at: ev.end_at || null,
        start_date: s.date,
        start_time: s.time,
        end_date: e.date,
        end_time: e.time,
        is_overnight: isOvernightStart || isOvernightContinuation,
        is_overnight_continuation: isOvernightContinuation,
        sort_minutes: sortMinutes,
        tie_order: fixedEventTieOrder(ev.event_type)
      });
    });

    return result;
  }

  // Legacy Mock-mode fallback (ONLY when trip has neither fixed_events nor Backend logistics)
  const meetings =
    Array.isArray(trip.meeting_points) && trip.meeting_points.length > 0
      ? trip.meeting_points
      : trip.meeting_point
        ? [trip.meeting_point]
        : [];
  meetings.forEach((mp, idx) => {
    if (Number(mp.day_number || 0) === dayNumber) {
      pushUnique({
        event_id: mp.event_id || `legacy_meeting_${idx}`,
        event_type: 'MEETING',
        title: mp.title || 'Tập trung xuất phát',
        location_name: mp.location || trip.origin_address || trip.origin_city || '',
        notes: mp.note || '',
        start_time: mp.time || '',
        end_time: '',
        is_overnight: false,
        is_overnight_continuation: false,
        sort_minutes: parseTimeToMinutes(mp.time) ?? 0,
        tie_order: 0
      });
    }
  });

  const legs =
    Array.isArray(trip.transport_legs) && trip.transport_legs.length > 0
      ? trip.transport_legs
      : [
          trip.outbound_leg ? { direction: 'OUTBOUND', ...trip.outbound_leg } : null,
          trip.return_leg ? { direction: 'RETURN', ...trip.return_leg } : null
        ].filter(Boolean);

  legs.forEach((leg, idx) => {
    if (String(leg.booking_status || '').toUpperCase() === 'CANCELLED') return;
    const isReturn = String(leg.direction || '').toUpperCase() === 'RETURN';
    const depDay = Number(leg.departure_day || 0);
    const arrDay = Number(leg.arrival_day || depDay);
    if (depDay === dayNumber) {
      pushUnique({
        event_id: leg.booking_id ? `${isReturn ? 'ret' : 'out'}_dep_${leg.booking_id}` : `legacy_leg_dep_${idx}`,
        event_type: isReturn ? 'RETURN_TRANSPORT' : 'OUTBOUND_TRANSPORT',
        title: `${isReturn ? 'Chặng về' : 'Khởi hành'} (${leg.mode_label || leg.mode || 'Di chuyển'}): ${leg.from_station || ''} → ${leg.to_station || ''}`,
        location_name: leg.from_station || '',
        notes: leg.is_overnight
          ? `Di chuyển xuyên đêm${leg.arrival_time ? `, dự kiến đến nơi lúc ${leg.arrival_time} Ngày ${arrDay}` : ''}.`
          : leg.arrival_time
            ? `Dự kiến đến nơi lúc ${leg.arrival_time}.`
            : '',
        start_time: leg.departure_time || '',
        end_time: leg.is_overnight ? '' : leg.arrival_time || '',
        is_overnight: Boolean(leg.is_overnight),
        is_overnight_continuation: false,
        sort_minutes: parseTimeToMinutes(leg.departure_time) ?? (isReturn ? 23 * 60 : 0),
        tie_order: isReturn ? 2 : 0
      });
    }
    if (leg.is_overnight && arrDay === dayNumber && arrDay !== depDay) {
      pushUnique({
        event_id: leg.booking_id ? `${isReturn ? 'ret' : 'out'}_arr_${leg.booking_id}` : `legacy_leg_arr_${idx}`,
        event_type: isReturn ? 'RETURN_TRANSPORT' : 'OUTBOUND_TRANSPORT',
        title: `Đến nơi: ${leg.to_station || trip.destination || 'Điểm đến'}`,
        location_name: leg.to_station || '',
        notes: leg.arrival_time ? `Hoàn tất chặng qua đêm lúc ${leg.arrival_time}.` : 'Hoàn tất chặng qua đêm.',
        start_time: '',
        end_time: leg.arrival_time || '',
        is_overnight: true,
        is_overnight_continuation: true,
        sort_minutes: 0,
        tie_order: 0
      });
    }
  });

  const stays =
    Array.isArray(trip.accommodation_stays) && trip.accommodation_stays.length > 0
      ? trip.accommodation_stays
      : trip.stay
        ? [trip.stay]
        : [];
  stays.forEach((stay, idx) => {
    if (String(stay.booking_status || '').toUpperCase() === 'CANCELLED') return;
    if (Number(stay.check_in_day || 0) === dayNumber) {
      pushUnique({
        event_id: stay.booking_id ? `checkin_${stay.booking_id}` : `legacy_checkin_${idx}`,
        event_type: 'HOTEL_CHECKIN',
        title: `Nhận phòng: ${stay.name || stay.type || 'Lưu trú'}`,
        location_name: stay.address || stay.name || '',
        notes: [stay.rooms ? `${stay.rooms} phòng` : '', stay.nights ? `${stay.nights} đêm` : ''].filter(Boolean).join(' · '),
        start_time: stay.check_in_time || '',
        end_time: '',
        is_overnight: false,
        is_overnight_continuation: false,
        sort_minutes: parseTimeToMinutes(stay.check_in_time) ?? 14 * 60,
        tie_order: 0
      });
    }
    if (Number(stay.check_out_day || 0) === dayNumber) {
      pushUnique({
        event_id: stay.booking_id ? `checkout_${stay.booking_id}` : `legacy_checkout_${idx}`,
        event_type: 'HOTEL_CHECKOUT',
        title: `Trả phòng: ${stay.name || stay.type || 'Lưu trú'}`,
        location_name: stay.address || stay.name || '',
        notes: 'Kiểm tra hành lý và giấy tờ trước khi di chuyển.',
        start_time: stay.check_out_time || '',
        end_time: '',
        is_overnight: false,
        is_overnight_continuation: false,
        sort_minutes: parseTimeToMinutes(stay.check_out_time) ?? 12 * 60,
        tie_order: 2
      });
    }
  });

  return result;
}

/**
 * Hợp nhất các sự kiện cố định (fixed_events) và các điểm tham quan (items) của một ngày
 * theo đúng thứ tự thời gian (chronological), không dịch giờ, không tạo thẻ trùng lặp.
 */
export function buildChronologicalDayEntries(trip, dayObj) {
  const fixedEvents = collectDayFixedEvents(trip, dayObj);
  const items = Array.isArray(dayObj?.items) ? dayObj.items : [];

  const entries = [];
  fixedEvents.forEach((ev, idx) => {
    entries.push({
      kind: 'fixed_event',
      sortMinutes: Number.isFinite(ev.sort_minutes) ? ev.sort_minutes : 0,
      tieOrder: Number.isFinite(ev.tie_order) ? ev.tie_order : 0,
      origIndex: idx,
      data: ev
    });
  });

  items.forEach((item, idx) => {
    const startMin = parseTimeToMinutes(item?.start_time);
    entries.push({
      kind: 'stop',
      sortMinutes: startMin !== null ? startMin : 24 * 60 + idx,
      tieOrder: 1,
      origIndex: idx,
      data: item
    });
  });

  entries.sort((a, b) => {
    if (a.sortMinutes !== b.sortMinutes) return a.sortMinutes - b.sortMinutes;
    if (a.tieOrder !== b.tieOrder) return a.tieOrder - b.tieOrder;
    return a.origIndex - b.origIndex;
  });

  return entries;
}

/**
 * Render một thẻ mốc sự kiện cố định (fixed_event) trong dòng thời gian của ngày.
 */
export function renderFixedEventMilestoneHtml(ev) {
  if (!ev) return '';
  const et = String(ev.event_type || 'OTHER').toUpperCase();
  const typeLabel = FIXED_EVENT_TYPE_LABELS[et] || 'Sự kiện cố định';
  let timeLabel = '';
  if (ev.is_overnight_continuation) {
    timeLabel = ev.end_time ? `Tiếp nối qua đêm → ${ev.end_time}` : 'Tiếp nối chặng qua đêm';
  } else if (ev.start_time && ev.end_time) {
    timeLabel =
      ev.end_date && ev.start_date && ev.end_date > ev.start_date
        ? `${ev.start_time} → ${ev.end_time} (${formatShortDateVN(ev.end_date)})`
        : `${ev.start_time} – ${ev.end_time}`;
  } else if (ev.start_time) {
    timeLabel = ev.start_time;
  } else if (ev.end_time) {
    timeLabel = `Đến ${ev.end_time}`;
  } else {
    timeLabel = 'Chưa rõ giờ';
  }

  return `
    <div class="tw-day-milestone ${ev.is_overnight ? 'is-overnight' : ''}" data-milestone="${escapeHtml(et.toLowerCase())}" data-event-id="${escapeHtml(ev.event_id || '')}">
      <div class="tw-day-milestone-head">
        <span class="tw-day-milestone-time">${escapeHtml(timeLabel)} · ${escapeHtml(typeLabel)}</span>
        ${ev.is_overnight ? '<span class="tw-overnight-pill">Chặng qua đêm</span>' : ''}
      </div>
      <div class="tw-day-milestone-title">${escapeHtml(ev.title || typeLabel)}</div>
      ${ev.location_name && !String(ev.title || '').includes(ev.location_name) ? `<div class="tw-day-milestone-desc">${escapeHtml(ev.location_name)}</div>` : ''}
      ${ev.notes ? `<div class="tw-day-milestone-desc">${escapeHtml(ev.notes)}</div>` : ''}
    </div>
  `;
}

/**
 * Backward-compatible wrapper cho các caller cũ cần beforeHtml / afterHtml.
 */
export function buildDayLogisticsMilestones(trip, dayNumber) {
  const numDay = Number(dayNumber) || 1;
  const dayObj = (Array.isArray(trip?.days) ? trip.days : []).find((d) => Number(d.day_number) === numDay) || {
    day_number: numDay,
    date: ''
  };
  const fixedEvents = collectDayFixedEvents(trip, dayObj);
  const beforeBlocks = [];
  const afterBlocks = [];
  fixedEvents.forEach((ev) => {
    const html = renderFixedEventMilestoneHtml(ev);
    if (ev.tie_order === 2) afterBlocks.push(html);
    else beforeBlocks.push(html);
  });
  return {
    beforeHtml: beforeBlocks.join(''),
    afterHtml: afterBlocks.join(''),
    hasAny: fixedEvents.length > 0
  };
}
