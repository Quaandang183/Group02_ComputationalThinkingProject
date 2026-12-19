/**
 * // Đường dẫn: frontend/src/js/features/trips/logistics-renderer.js
 * TripWise - Shared Full-Trip Logistics & Overnight Milestone Renderer (BE-01 / FE-02)
 * Hiển thị: Điểm tập trung (meeting_point), Chặng đi (outbound_leg), Chặng về (return_leg),
 * Lưu trú (stay + check-in/check-out), Trạng thái đặt vé/phòng (booking_status),
 * Chi phí theo nhóm (cost_breakdown), link tra cứu ngoài (không thanh toán giả),
 * và nhãn độ tin cậy dữ liệu (verified / estimated / unknown).
 */

import { escapeHtml } from '../../core/auth-storage.js';
import {
  formatTripCost,
  renderTrustBadgeHtml,
  normalizeBookingStatus,
  buildExternalLookupUrl
} from '../../services/trips.service.js';

function formatShortDateVN(isoStr) {
  const m = String(isoStr || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return '';
  return `${m[3]}/${m[2]}/${m[1]}`;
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
  if (hasMin && !hasMax) {
    return `Từ ${formatTripCost(minCost)} (chưa rõ trần)`;
  }
  return 'Chưa rõ giá / Cần tra cứu';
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
      </select>
    </div>
  `;
}

/**
 * Render thẻ Thông tin toàn chuyến đi (Điểm tập trung -> Chặng đi -> Lưu trú -> Chặng về -> Chi phí chi tiết).
 */
export function renderTripLogisticsCard(containerEl, trip, options = {}) {
  const { editableBooking = false, onBookingChange = null } = options || {};
  if (!containerEl) return;
  if (!trip || typeof trip !== 'object') {
    containerEl.style.display = 'none';
    containerEl.innerHTML = '';
    return;
  }

  const hasAny = Boolean(
    trip.origin_city ||
    trip.meeting_point ||
    trip.outbound_leg ||
    trip.return_leg ||
    trip.stay ||
    (Array.isArray(trip.cost_breakdown) && trip.cost_breakdown.length > 0)
  );

  if (!hasAny) {
    containerEl.style.display = 'none';
    containerEl.innerHTML = '';
    return;
  }

  const originLabel = trip.origin_city || trip.origin_address || 'Chưa rõ điểm xuất phát';
  const destLabel = String(trip.destination || '').split(',')[0].trim() || 'Điểm đến';
  const mp = trip.meeting_point;
  const outLeg = trip.outbound_leg;
  const retLeg = trip.return_leg;
  const stay = trip.stay;
  const breakdown = Array.isArray(trip.cost_breakdown) ? trip.cost_breakdown : [];

  const rows = [];

  // 1. Điểm & giờ tập trung
  if (mp) {
    const mpDate = mp.date ? ` · ${formatShortDateVN(mp.date)}` : '';
    rows.push(`
      <div class="tw-logistics-row" data-logistics-block="meeting_point">
        <div class="tw-logistics-row-top">
          <span class="tw-logistics-row-label">Điểm &amp; giờ tập trung</span>
          ${renderTrustBadgeHtml(mp.data_status || 'estimated')}
        </div>
        <div class="tw-logistics-row-main">${escapeHtml(mp.time || 'Chưa rõ giờ')} (Ngày ${escapeHtml(mp.day_number || 1)}${escapeHtml(mpDate)}) · ${escapeHtml(mp.location || originLabel)}</div>
        ${mp.note ? `<div class="tw-logistics-row-sub">${escapeHtml(mp.note)}</div>` : ''}
      </div>
    `);
  }

  // 2. Chặng đi (outbound_leg)
  if (outLeg) {
    const outBooking = normalizeBookingStatus(outLeg.booking_status || trip.booking_status);
    const outHref = getSafeExternalHref(
      outLeg.lookup_url,
      buildExternalLookupUrl('transport', {
        originCity: trip.origin_city,
        destination: trip.destination,
        startDate: outLeg.departure_date || trip.start_date,
        transportMode: outLeg.mode || trip.transport_mode
      })
    );
    const depDay = Number(outLeg.departure_day) || 1;
    const arrDay = Number(outLeg.arrival_day) || depDay;
    const scheduleLine = `${outLeg.departure_time || '--:--'} Ngày ${depDay} → ${outLeg.arrival_time || '--:--'} Ngày ${arrDay}`;

    rows.push(`
      <div class="tw-logistics-row" data-logistics-block="outbound_leg">
        <div class="tw-logistics-row-top">
          <span class="tw-logistics-row-label">Chặng đi · ${escapeHtml(outLeg.mode_label || outLeg.mode || trip.transport_mode || 'Di chuyển')}</span>
          <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
            ${outLeg.is_overnight ? '<span class="tw-overnight-pill">Chặng qua đêm</span>' : ''}
            ${renderTrustBadgeHtml(outLeg.data_status || (outLeg.estimated_cost != null ? 'estimated' : 'unknown'))}
          </div>
        </div>
        <div class="tw-logistics-row-main">${escapeHtml(outLeg.from_station || originLabel)} → ${escapeHtml(outLeg.to_station || destLabel)}</div>
        <div class="tw-logistics-row-sub">Khởi hành / Đến nơi: <strong>${escapeHtml(scheduleLine)}</strong> · Chi phí: <strong>${escapeHtml(formatCostOrRange(outLeg.estimated_cost, outLeg.total_cost_min, outLeg.total_cost_max))}</strong></div>
        <div class="tw-logistics-row-footer">
          ${renderBookingControlHtml('outbound_leg', outLeg.booking_status || trip.booking_status, editableBooking, outLeg.booking_id || outLeg.transport_id || '')}
          <a href="${escapeHtml(outHref)}" class="tw-lookup-link" target="_blank" rel="noopener noreferrer">Tra cứu vé đi ↗</a>
        </div>
      </div>
    `);
  }

  // 3. Nơi lưu trú (stay)
  if (stay) {
    const stayBooking = normalizeBookingStatus(stay.booking_status || trip.booking_status);
    const stayHref = getSafeExternalHref(
      stay.lookup_url,
      buildExternalLookupUrl('stay', {
        destination: trip.destination,
        startDate: stay.check_in_date || trip.start_date,
        endDate: stay.check_out_date || trip.end_date,
        stayName: stay.name || stay.type
      })
    );
    const roomsInfo = `${stay.rooms || 1} phòng · ${stay.nights || 1} đêm`;
    const checkInOut = `Check-in: ${stay.check_in_time || '14:00'} (Ngày ${stay.check_in_day || 1}) · Check-out: ${stay.check_out_time || '12:00'} (Ngày ${stay.check_out_day || trip.days?.length || 1})`;

    rows.push(`
      <div class="tw-logistics-row" data-logistics-block="stay">
        <div class="tw-logistics-row-top">
          <span class="tw-logistics-row-label">Nơi lưu trú (${escapeHtml(roomsInfo)})</span>
          ${renderTrustBadgeHtml(stay.data_status || (stay.estimated_cost != null ? 'estimated' : 'unknown'))}
        </div>
        <div class="tw-logistics-row-main">${escapeHtml(stay.name || stay.type || 'Lưu trú địa phương')}</div>
        <div class="tw-logistics-row-sub">${escapeHtml(checkInOut)} · Dự kiến: <strong>${escapeHtml(formatCostOrRange(stay.estimated_cost, stay.total_cost_min, stay.total_cost_max))}</strong></div>
        <div class="tw-logistics-row-footer">
          ${renderBookingControlHtml('stay', stay.booking_status || trip.booking_status, editableBooking, stay.booking_id || stay.accommodation_id || '')}
          <a href="${escapeHtml(stayHref)}" class="tw-lookup-link" target="_blank" rel="noopener noreferrer">Tra cứu phòng ↗</a>
        </div>
      </div>
    `);
  }

  // 4. Chặng về (return_leg)
  if (retLeg) {
    const retBooking = normalizeBookingStatus(retLeg.booking_status || trip.booking_status);
    const retHref = getSafeExternalHref(
      retLeg.lookup_url,
      buildExternalLookupUrl('transport', {
        originCity: trip.destination,
        destination: trip.origin_city,
        startDate: retLeg.departure_date || trip.end_date,
        transportMode: retLeg.mode || trip.transport_mode
      })
    );
    const retDay = Number(retLeg.departure_day) || trip.days?.length || 1;
    const retArrDay = Number(retLeg.arrival_day) || retDay;
    const retSchedule = `${retLeg.departure_time || '--:--'} Ngày ${retDay} → ${retLeg.arrival_time || '--:--'} Ngày ${retArrDay}`;

    rows.push(`
      <div class="tw-logistics-row" data-logistics-block="return_leg">
        <div class="tw-logistics-row-top">
          <span class="tw-logistics-row-label">Chặng về · ${escapeHtml(retLeg.mode_label || retLeg.mode || trip.transport_mode || 'Di chuyển')}</span>
          ${renderTrustBadgeHtml(retLeg.data_status || (retLeg.estimated_cost != null ? 'estimated' : 'unknown'))}
        </div>
        <div class="tw-logistics-row-main">${escapeHtml(retLeg.from_station || destLabel)} → ${escapeHtml(retLeg.to_station || originLabel)}</div>
        <div class="tw-logistics-row-sub">Khởi hành / Về tới: <strong>${escapeHtml(retSchedule)}</strong> · Chi phí: <strong>${escapeHtml(formatCostOrRange(retLeg.estimated_cost, retLeg.total_cost_min, retLeg.total_cost_max))}</strong></div>
        <div class="tw-logistics-row-footer">
          ${renderBookingControlHtml('return_leg', retLeg.booking_status || trip.booking_status, editableBooking, retLeg.booking_id || retLeg.transport_id || '')}
          <a href="${escapeHtml(retHref)}" class="tw-lookup-link" target="_blank" rel="noopener noreferrer">Tra cứu vé về ↗</a>
        </div>
      </div>
    `);
  }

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

/**
 * Tạo các mốc hành trình gắn trực tiếp vào từng ngày (Tập trung, Chặng đi qua đêm, Đến nơi, Nhận phòng, Trả phòng, Chặng về).
 */
export function buildDayLogisticsMilestones(trip, dayNumber) {
  const numDay = Number(dayNumber) || 1;
  const beforeBlocks = [];
  const afterBlocks = [];
  if (!trip || typeof trip !== 'object') {
    return { beforeHtml: '', afterHtml: '', hasAny: false };
  }

  const mp = trip.meeting_point;
  const outLeg = trip.outbound_leg;
  const retLeg = trip.return_leg;
  const stay = trip.stay;

  if (mp && Number(mp.day_number || 1) === numDay) {
    beforeBlocks.push(`
      <div class="tw-day-milestone" data-milestone="meeting_point">
        <div class="tw-day-milestone-head">
          <span class="tw-day-milestone-time">${escapeHtml(mp.time || '--:--')} · Tập trung xuất phát</span>
          ${renderTrustBadgeHtml(mp.data_status || 'estimated')}
        </div>
        <div class="tw-day-milestone-title">${escapeHtml(mp.location || trip.origin_address || trip.origin_city || '')}</div>
        ${mp.note ? `<div class="tw-day-milestone-desc">${escapeHtml(mp.note)}</div>` : ''}
      </div>
    `);
  }

  if (outLeg && Number(outLeg.departure_day || 1) === numDay) {
    const depDay = Number(outLeg.departure_day) || 1;
    const arrDay = Number(outLeg.arrival_day) || depDay;
    beforeBlocks.push(`
      <div class="tw-day-milestone ${outLeg.is_overnight ? 'is-overnight' : ''}" data-milestone="outbound_departure">
        <div class="tw-day-milestone-head">
          <span class="tw-day-milestone-time">${escapeHtml(outLeg.departure_time || '--:--')} Ngày ${depDay} → ${escapeHtml(outLeg.arrival_time || '--:--')} Ngày ${arrDay}</span>
          ${outLeg.is_overnight ? '<span class="tw-overnight-pill">Chặng qua đêm</span>' : ''}
        </div>
        <div class="tw-day-milestone-title">Khởi hành (${escapeHtml(outLeg.mode_label || outLeg.mode || 'Di chuyển')}): ${escapeHtml(outLeg.from_station || '')} → ${escapeHtml(outLeg.to_station || '')}</div>
        <div class="tw-day-milestone-desc">${outLeg.is_overnight ? `Di chuyển xuyên đêm, dự kiến đến nơi lúc ${escapeHtml(outLeg.arrival_time || '06:00')} Ngày ${arrDay}.` : `Dự kiến đến nơi lúc ${escapeHtml(outLeg.arrival_time || '--:--')}.`}</div>
      </div>
    `);
  }

  if (outLeg && outLeg.is_overnight && Number(outLeg.arrival_day) === numDay) {
    beforeBlocks.push(`
      <div class="tw-day-milestone is-overnight" data-milestone="outbound_arrival">
        <div class="tw-day-milestone-head">
          <span class="tw-day-milestone-time">${escapeHtml(outLeg.arrival_time || '06:00')} · Đến nơi (Ngày ${numDay})</span>
          <span class="tw-overnight-pill">Hoàn tất chặng qua đêm</span>
        </div>
        <div class="tw-day-milestone-title">Có mặt tại ${escapeHtml(outLeg.to_station || trip.destination || 'Điểm đến')}</div>
        <div class="tw-day-milestone-desc">Gửi hành lý / vệ sinh cá nhân và bắt đầu lịch trình tham quan sau ${escapeHtml(outLeg.arrival_time || '06:00')}.</div>
      </div>
    `);
  }

  if (stay && Number(stay.check_in_day || (outLeg?.is_overnight ? 2 : 1)) === numDay) {
    beforeBlocks.push(`
      <div class="tw-day-milestone" data-milestone="stay_checkin">
        <div class="tw-day-milestone-head">
          <span class="tw-day-milestone-time">Check-in ${escapeHtml(stay.check_in_time || '14:00')}</span>
          ${renderTrustBadgeHtml(stay.data_status || 'estimated')}
        </div>
        <div class="tw-day-milestone-title">Nhận phòng: ${escapeHtml(stay.name || stay.type || 'Lưu trú')}</div>
        <div class="tw-day-milestone-desc">${escapeHtml(stay.rooms || 1)} phòng · ${escapeHtml(stay.nights || 1)} đêm${stay.address ? ` · ${escapeHtml(stay.address)}` : ''}</div>
      </div>
    `);
  }

  if (stay && Number(stay.check_out_day || trip.days?.length || 1) === numDay) {
    afterBlocks.push(`
      <div class="tw-day-milestone" data-milestone="stay_checkout">
        <div class="tw-day-milestone-head">
          <span class="tw-day-milestone-time">Check-out ${escapeHtml(stay.check_out_time || '12:00')}</span>
          ${renderTrustBadgeHtml(stay.data_status || 'estimated')}
        </div>
        <div class="tw-day-milestone-title">Trả phòng: ${escapeHtml(stay.name || stay.type || 'Lưu trú')}</div>
        <div class="tw-day-milestone-desc">Kiểm tra hành lý và giấy tờ trước khi ra bến/sân bay.</div>
      </div>
    `);
  }

  if (retLeg && Number(retLeg.departure_day || trip.days?.length || 1) === numDay) {
    const depDay = Number(retLeg.departure_day) || numDay;
    const arrDay = Number(retLeg.arrival_day) || depDay;
    afterBlocks.push(`
      <div class="tw-day-milestone ${retLeg.is_overnight ? 'is-overnight' : ''}" data-milestone="return_leg">
        <div class="tw-day-milestone-head">
          <span class="tw-day-milestone-time">${escapeHtml(retLeg.departure_time || '--:--')} Ngày ${depDay} → ${escapeHtml(retLeg.arrival_time || '--:--')} Ngày ${arrDay}</span>
          ${retLeg.is_overnight ? '<span class="tw-overnight-pill">Chặng qua đêm</span>' : ''}
        </div>
        <div class="tw-day-milestone-title">Chặng về (${escapeHtml(retLeg.mode_label || retLeg.mode || 'Di chuyển')}): ${escapeHtml(retLeg.from_station || '')} → ${escapeHtml(retLeg.to_station || '')}</div>
        <div class="tw-day-milestone-desc">Kết thúc hành trình, trở về ${escapeHtml(trip.origin_city || 'điểm xuất phát')}.</div>
      </div>
    `);
  }

  return {
    beforeHtml: beforeBlocks.join(''),
    afterHtml: afterBlocks.join(''),
    hasAny: beforeBlocks.length > 0 || afterBlocks.length > 0
  };
}
