import { freeSlot, sameSchedule } from './manual-slots.js';
/**
 * // Đường dẫn: frontend/src/js/services/trips.service.js
 * TripWise - Trips & AI Planning Service (Mock Mode + FastAPI thật)
 * Quản lý gọi API /api/v1/trips/* và lưu trữ bền vững draft/active trip qua localStorage & sessionStorage.
 */

import { apiRequest, ApiError } from '../core/api-client.js';
import { AI_TIMEOUT_MS, MANUAL_EDIT_TIMEOUT_MS, isMockApiEnabled } from '../core/config.js';
import { getCurrentUser, sanitizeImageUrl, escapeHtml } from '../core/auth-storage.js';
import { resolveDestinationCoverUrl, resolvePlaceImageUrl } from '../core/place-image-mapper.js';
import { calculateHaversineMeters } from '../native/geolocation.js';
import {
  MOCK_GENERATED_TRIP_DRAFT,
  MOCK_REPLANNED_TRIP_DRAFT,
  MOCK_APPLIED_TRIP_ACTIVE,
  MOCK_TRIPS_LIST,
  MOCK_EXPLORE_PLACES
} from './mock-data.js';

export const TRIP_STORAGE_KEYS = {
  CURRENT_DRAFT: 'tripwise_current_draft',
  ACTIVE_TRIP: 'tripwise_active_trip',
  TRIPS_HISTORY: 'tripwise_trips_history',
  LEGACY_ACTIVE_PLAN: 'tripwise_active_plan',
  CHECKINS: 'tripwise_checkins_v1'
};

export const CHECKIN_MAX_RADIUS_METERS = 300;

export const TRUST_STATUS_META = {
  verified: { key: 'verified', label: 'Đã xác minh', className: 'is-verified' },
  estimated: { key: 'estimated', label: 'Ước tính tham khảo', className: 'is-estimated' },
  unknown: { key: 'unknown', label: 'Chưa có dữ liệu', className: 'is-unknown' }
};

export function normalizeTrustStatus(rawStatus, hasValue = true) {
  const s = String(rawStatus || '').trim().toLowerCase();
  if (s === 'verified' || s === 'confirmed' || s === 'exact') return 'verified';
  if (s === 'estimated' || s === 'approx' || s === 'reference') return 'estimated';
  if (s === 'unknown' || s === 'missing' || s === 'unavailable') return 'unknown';
  return hasValue ? 'estimated' : 'unknown';
}

export function renderTrustBadgeHtml(rawStatus, customLabel = '') {
  const key = normalizeTrustStatus(rawStatus, rawStatus !== null && rawStatus !== undefined);
  const meta = TRUST_STATUS_META[key] || TRUST_STATUS_META.unknown;
  const label = customLabel || meta.label;
  return `<span class="tw-trust-badge ${meta.className}" data-trust-status="${meta.key}">${escapeHtml(label)}</span>`;
}

/**
 * Định dạng chi phí chuẩn BE-01/FE-02:
 * - null / undefined / NaN -> "Chưa rõ giá / Cần tra cứu" (TUYỆT ĐỐI không hiện "Miễn phí" hay "0 ₫")
 * - 0 -> "Miễn phí"
 * - > 0 -> "80.000 ₫"
 */
export function formatTripCost(amount, { prefix = '' } = {}) {
  if (amount === null || amount === undefined || amount === '') {
    return 'Chưa rõ giá / Cần tra cứu';
  }
  const num = Number(amount);
  if (!Number.isFinite(num) || num < 0) {
    return 'Chưa rõ giá / Cần tra cứu';
  }
  if (num === 0) {
    return 'Miễn phí';
  }
  return `${prefix}${Math.round(num).toLocaleString('vi-VN')} ₫`;
}

export function parseTimeToMinutes(hhmm) {
  const m = String(hhmm || '').trim().match(/^(\d{1,2}):(\d{2})/);
  if (!m) return null;
  const h = Number(m[1]);
  const min = Number(m[2]);
  if (h < 0 || h > 23 || min < 0 || min > 59) return null;
  return h * 60 + min;
}

export function formatMinutesToHHMM(totalMins) {
  const clamped = Math.max(0, Math.min(23 * 60 + 59, Math.round(totalMins)));
  const h = String(Math.floor(clamped / 60)).padStart(2, '0');
  const m = String(clamped % 60).padStart(2, '0');
  return `${h}:${m}`;
}

export function normalizeBookingStatus(raw) {
  const s = String(raw || '').trim().toLowerCase();
  if (s === 'booked' || s === 'confirmed' || s === 'paid') {
    return { code: 'booked', backendCode: 'CONFIRMED', label: 'Đã đặt', className: 'is-booked' };
  }
  if (s === 'pending' || s === 'holding') {
    return { code: 'pending', backendCode: 'PENDING', label: 'Đang giữ chỗ', className: 'is-pending' };
  }
  if (s === 'cancelled' || s === 'canceled') {
    return { code: 'cancelled', backendCode: 'CANCELLED', label: 'Đã hủy', className: 'is-unbooked' };
  }
  if (s === 'not_required' || s === 'none') {
    return { code: 'not_required', backendCode: 'NOT_REQUIRED', label: 'Không cần đặt', className: 'is-none' };
  }
  if (s === 'unknown') {
    return { code: 'not_booked', backendCode: 'UNKNOWN', label: 'Chưa xác định', className: 'is-unbooked' };
  }
  return { code: 'not_booked', backendCode: 'NOT_BOOKED', label: 'Chưa đặt · Cần tra cứu', className: 'is-unbooked' };
}

export function toBackendBookingStatus(raw) {
  const s = String(raw || '').trim().toUpperCase();
  if (s === 'BOOKED' || s === 'CONFIRMED' || s === 'PAID') return 'CONFIRMED';
  if (s === 'PENDING' || s === 'HOLDING') return 'PENDING';
  if (s === 'CANCELLED' || s === 'CANCELED') return 'CANCELLED';
  if (s === 'NOT_REQUIRED' || s === 'NONE') return 'NOT_REQUIRED';
  if (s === 'UNKNOWN') return 'UNKNOWN';
  return 'NOT_BOOKED';
}

const BACKEND_TRANSPORT_MODE_MAP = {
  bus_sleeper: 'BUS',
  bus_day: 'BUS',
  bus: 'BUS',
  flight: 'FLIGHT',
  plane: 'FLIGHT',
  train: 'TRAIN',
  car: 'PRIVATE_CAR',
  private_car: 'PRIVATE_CAR',
  motorbike: 'MOTORBIKE',
  other: 'OTHER',
  undecided: 'UNDECIDED'
};

const TRANSPORT_MODE_LABELS_VN = {
  BUS: 'Xe khách',
  FLIGHT: 'Máy bay',
  TRAIN: 'Tàu hỏa',
  PRIVATE_CAR: 'Ô tô cá nhân',
  MOTORBIKE: 'Xe máy',
  OTHER: 'Phương tiện khác',
  UNDECIDED: 'Chưa chốt phương tiện'
};

const BACKEND_ACCOMMODATION_TYPE_MAP = {
  hotel: 'HOTEL',
  'khách sạn': 'HOTEL',
  'khach san': 'HOTEL',
  homestay: 'HOMESTAY',
  hostel: 'HOSTEL',
  resort: 'RESORT',
  villa: 'VILLA',
  bungalow: 'BUNGALOW',
  other: 'OTHER'
};

export function mapTransportModeToBackend(raw) {
  const key = String(raw || '').trim().toLowerCase();
  if (!key) return null;
  return BACKEND_TRANSPORT_MODE_MAP[key] || null;
}

export function mapAccommodationTypeToBackend(raw) {
  const key = String(raw || '').trim().toLowerCase();
  if (!key) return null;
  return BACKEND_ACCOMMODATION_TYPE_MAP[key] || null;
}

export function sanitizeBudgetReservesInput(raw) {
  if (raw === null) return null;
  if (!raw || typeof raw !== 'object') return undefined;
  const parseAmount = (v) => {
    if (v === undefined || v === null || v === '') return 0;
    const num = Number(v);
    if (!Number.isFinite(num) || num < 0) return null;
    return Math.round(num);
  };
  const meals = parseAmount(raw.meals_vnd);
  const localTransport = parseAmount(raw.local_transport_vnd);
  const contingency = parseAmount(raw.contingency_vnd);
  if (meals === null || localTransport === null || contingency === null) {
    throw new ApiError({
      status: 422,
      code: 'VALIDATION_ERROR',
      message: 'Các khoản dự trù ngân sách phải là số không âm hợp lệ.'
    });
  }
  return {
    meals_vnd: meals,
    local_transport_vnd: localTransport,
    contingency_vnd: contingency,
    meals_includes_itinerary_food:
      typeof raw.meals_includes_itinerary_food === 'boolean' ? raw.meals_includes_itinerary_food : true
  };
}

function extractIsoDateAndTime(isoStr) {
  const s = String(isoStr || '').trim();
  const m = s.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/);
  if (!m) return { date: '', time: '' };
  return { date: m[1], time: m[2] };
}

function dayIndexFromStartDate(startDateIso, targetDateIso, fallback = 1) {
  if (!startDateIso || !targetDateIso) return fallback;
  const s = new Date(`${String(startDateIso).slice(0, 10)}T00:00:00`);
  const t = new Date(`${String(targetDateIso).slice(0, 10)}T00:00:00`);
  if (Number.isNaN(s.getTime()) || Number.isNaN(t.getTime())) return fallback;
  const diff = Math.round((t.getTime() - s.getTime()) / 86400000) + 1;
  return diff >= 1 ? diff : fallback;
}

function buildBackendLogisticsAdapters(trip) {
  const logi = trip?.logistics && typeof trip.logistics === 'object' ? trip.logistics : null;
  const fixedEvents = Array.isArray(trip?.fixed_events) ? trip.fixed_events : [];
  const startDate = trip?.start_date || '';
  const totalDays = Array.isArray(trip?.days) && trip.days.length > 0 ? trip.days.length : 1;

  if (!trip.origin_city && logi?.origin_city) {
    trip.origin_city = logi.origin_city;
  }

  const transportLegs = Array.isArray(logi?.transportation) ? logi.transportation : [];
  const activeLegs = transportLegs.filter((l) => String(l?.booking_status || '').toUpperCase() !== 'CANCELLED');

  const adaptLeg = (leg) => {
    if (!leg || typeof leg !== 'object') return null;
    const dep = extractIsoDateAndTime(leg.departure_at);
    const arr = extractIsoDateAndTime(leg.arrival_at);
    const hasDep = Boolean(dep.date || dep.time);
    const hasArr = Boolean(arr.date || arr.time);
    const depDay = dep.date ? dayIndexFromStartDate(startDate, dep.date, null) : null;
    const arrDay = arr.date ? dayIndexFromStartDate(startDate, arr.date, null) : null;
    const isOvernight = Boolean(
      (depDay !== null && arrDay !== null && arrDay > depDay) ||
      (dep.time && arr.time && arr.time <= dep.time && depDay !== null && arrDay === depDay)
    );
    const mode = String(leg.transport_mode || 'UNDECIDED').toUpperCase();
    const estCost = leg.total_cost !== null && leg.total_cost !== undefined ? Number(leg.total_cost) : null;
    const dir = String(leg.direction || '').toUpperCase();
    return {
      booking_id: leg.transport_id || null,
      transport_id: leg.transport_id || null,
      direction: dir || 'OUTBOUND',
      mode: mode.toLowerCase(),
      transport_mode: mode,
      mode_label: TRANSPORT_MODE_LABELS_VN[mode] || mode,
      provider_name: leg.provider_name || '',
      service_name: leg.service_name || '',
      from_station: leg.departure_location || (dir === 'RETURN' ? trip.destination : trip.origin_city) || '',
      to_station: leg.arrival_location || (dir === 'RETURN' ? trip.origin_city : trip.destination) || '',
      departure_day: depDay,
      departure_date: dep.date || '',
      departure_time: dep.time || '',
      requested_departure_time: leg.requested_departure_time || null,
      catalog_departure_time: leg.catalog_departure_time || null,
      schedule_time_mismatch: Boolean(leg.schedule_time_mismatch),
      has_departure_time: hasDep,
      arrival_day: arrDay,
      arrival_date: arr.date || '',
      arrival_time: arr.time || '',
      has_arrival_time: hasArr,
      departure_at: leg.departure_at || null,
      arrival_at: leg.arrival_at || null,
      meeting_at: leg.meeting_at || null,
      meeting_location: leg.meeting_location || '',
      is_overnight: isOvernight,
      estimated_cost: estCost,
      total_cost_min: leg.total_cost_min ?? null,
      total_cost_max: leg.total_cost_max ?? null,
      cost_status: leg.cost_status || (estCost !== null ? 'EXACT' : 'UNKNOWN'),
      booking_status: leg.booking_status || 'UNKNOWN',
      verification_status: leg.verification_status || 'UNVERIFIED',
      data_status: normalizeTrustStatus(
        leg.verification_status || leg.data_source,
        estCost !== null || leg.total_cost_min != null
      ),
      lookup_url: leg.lookup_url || null,
      notes: leg.notes || ''
    };
  };

  // Preserve ALL transport legs (multiple outbound/return, including CANCELLED and NOT_REQUIRED)
  const adaptedTransportLegs = transportLegs.map(adaptLeg).filter(Boolean);
  if (adaptedTransportLegs.length > 0) {
    trip.transport_legs = adaptedTransportLegs;
  } else if (!Array.isArray(trip.transport_legs)) {
    const legacyLegs = [];
    if (trip.outbound_leg) legacyLegs.push({ direction: 'OUTBOUND', ...trip.outbound_leg });
    if (trip.return_leg) legacyLegs.push({ direction: 'RETURN', ...trip.return_leg });
    trip.transport_legs = legacyLegs;
  }

  // Backward-compatible single aliases (first non-cancelled outbound/return)
  if (!trip.outbound_leg) {
    const out =
      adaptedTransportLegs.find((l) => l.direction === 'OUTBOUND' && String(l.booking_status).toUpperCase() !== 'CANCELLED') ||
      adaptedTransportLegs.find((l) => l.direction === 'OUTBOUND');
    if (out) {
      trip.outbound_leg = out;
      if (!trip.transport_mode && out.transport_mode) {
        trip.transport_mode = String(out.transport_mode).toLowerCase();
      }
    }
  }

  if (!trip.return_leg) {
    const ret =
      adaptedTransportLegs.find((l) => l.direction === 'RETURN' && String(l.booking_status).toUpperCase() !== 'CANCELLED') ||
      adaptedTransportLegs.find((l) => l.direction === 'RETURN');
    if (ret) {
      trip.return_leg = ret;
    }
  }

  // Preserve ALL meeting points (from fixed_events MEETING and transport legs meeting_at), deduplicated cleanly
  const meetingPoints = [];
  const seenMeetings = new Set();
  const pushMeeting = (mp) => {
    if (!mp) return;
    const key = `${mp.event_id || ''}::${mp.date || ''}::${mp.time || ''}::${String(mp.location || '').trim().toLowerCase()}`;
    const timeLocKey = `${mp.date || ''}::${mp.time || ''}::${String(mp.location || '').trim().toLowerCase()}`;
    if (seenMeetings.has(key) || (mp.time && seenMeetings.has(timeLocKey))) return;
    seenMeetings.add(key);
    if (mp.time) seenMeetings.add(timeLocKey);
    meetingPoints.push(mp);
  };

  fixedEvents
    .filter((ev) => String(ev?.event_type || '').toUpperCase() === 'MEETING')
    .forEach((ev) => {
      const mt = extractIsoDateAndTime(ev.start_at);
      pushMeeting({
        event_id: ev.event_id || null,
        title: ev.title || 'Điểm tập trung',
        location: ev.location_name || ev.title || trip.origin_city || '',
        time: mt.time || '',
        day_number: mt.date ? dayIndexFromStartDate(startDate, mt.date, null) : null,
        date: mt.date || '',
        start_at: ev.start_at || null,
        end_at: ev.end_at || null,
        note: ev.notes || '',
        data_status: 'estimated'
      });
    });

  activeLegs.forEach((leg) => {
    if (leg.meeting_at || leg.meeting_location) {
      const mt = extractIsoDateAndTime(leg.meeting_at);
      pushMeeting({
        event_id: leg.transport_id ? `meeting:${leg.transport_id}` : null,
        title: leg.direction === 'RETURN' ? 'Tập trung chiều về' : 'Tập trung xuất phát',
        location: leg.meeting_location || leg.departure_location || '',
        time: mt.time || '',
        day_number: mt.date ? dayIndexFromStartDate(startDate, mt.date, null) : null,
        date: mt.date || '',
        start_at: leg.meeting_at || null,
        note: leg.notes || '',
        data_status: normalizeTrustStatus(leg.verification_status, Boolean(mt.time))
      });
    }
  });

  if (meetingPoints.length > 0) {
    trip.meeting_points = meetingPoints;
    if (!trip.meeting_point) {
      trip.meeting_point = meetingPoints[0];
    }
  } else if (trip.meeting_point) {
    trip.meeting_points = [trip.meeting_point];
  } else {
    trip.meeting_points = [];
  }

  // Preserve ALL accommodations (multiple stays, CANCELLED/NOT_REQUIRED, NEVER synthesize 14:00/12:00 when absent!)
  const accommodations = Array.isArray(logi?.accommodations) ? logi.accommodations : [];
  const adaptStay = (stay) => {
    if (!stay || typeof stay !== 'object') return null;
    const ci = extractIsoDateAndTime(stay.checkin_at);
    const co = extractIsoDateAndTime(stay.checkout_at);
    const ciDay = ci.date ? dayIndexFromStartDate(startDate, ci.date, null) : null;
    const coDay = co.date ? dayIndexFromStartDate(startDate, co.date, null) : null;
    const estCost = stay.total_cost !== null && stay.total_cost !== undefined ? Number(stay.total_cost) : null;
    return {
      booking_id: stay.accommodation_id || null,
      accommodation_id: stay.accommodation_id || null,
      place_id: stay.place_id || null,
      name: stay.name || stay.accommodation_type || 'Lưu trú',
      type: stay.accommodation_type || 'HOTEL',
      address: stay.address || '',
      rooms: stay.room_count ?? stay.unit_count ?? null,
      room_capacity: stay.room_capacity ?? null,
      guest_count: stay.guest_count ?? null,
      nights: stay.nights ?? (ciDay !== null && coDay !== null && coDay > ciDay ? coDay - ciDay : null),
      check_in_day: ciDay,
      check_in_date: ci.date || '',
      check_in_time: ci.time || '',
      checkin_at: stay.checkin_at || null,
      check_out_day: coDay,
      check_out_date: co.date || '',
      check_out_time: co.time || '',
      checkout_at: stay.checkout_at || null,
      price_per_night: stay.price_per_room_per_night ?? stay.price_per_unit_per_night ?? null,
      estimated_cost: estCost,
      total_cost_min: stay.total_cost_min ?? null,
      total_cost_max: stay.total_cost_max ?? null,
      cost_status: stay.cost_status || (estCost !== null ? 'EXACT' : 'UNKNOWN'),
      booking_status: stay.booking_status || 'UNKNOWN',
      verification_status: stay.verification_status || 'UNVERIFIED',
      data_status: normalizeTrustStatus(
        stay.verification_status || stay.data_source,
        estCost !== null || stay.total_cost_min != null
      ),
      notes: stay.notes || ''
    };
  };

  const adaptedStays = accommodations.map(adaptStay).filter(Boolean);
  if (adaptedStays.length > 0) {
    trip.accommodation_stays = adaptedStays;
    if (!trip.stay) {
      trip.stay =
        adaptedStays.find((a) => String(a.booking_status).toUpperCase() !== 'CANCELLED') ||
        adaptedStays[0];
    }
  } else if (trip.stay) {
    trip.accommodation_stays = [trip.stay];
  } else {
    trip.accommodation_stays = [];
  }

  // Build authoritative cost_breakdown from Backend budget_summary when not supplied explicitly.
  const bs = trip?.budget_summary;
  if (!Array.isArray(trip.cost_breakdown) && bs && typeof bs === 'object' && ('known_estimated_total' in bs || 'allocated_budget_total' in bs)) {
    const rows = [];
    const activeStayExists = adaptedStays.some((a) => String(a.booking_status).toUpperCase() !== 'CANCELLED');
    if (bs.transport_min_total > 0 || bs.known_transport_total > 0 || activeLegs.length > 0) {
      rows.push({
        key: 'round_trip_transport',
        label: 'Di chuyển liên tỉnh',
        amount:
          bs.transport_max_total !== null && bs.transport_max_total !== undefined && bs.transport_max_total === bs.transport_min_total
            ? bs.transport_min_total
            : bs.transport_max_total === null && bs.transport_min_total > 0
              ? null
              : bs.known_transport_total > 0 && (bs.transport_max_total === undefined || bs.transport_max_total === bs.known_transport_total)
                ? bs.known_transport_total
                : null,
        min_amount: bs.transport_min_total ?? null,
        max_amount: bs.transport_max_total ?? null,
        data_status: bs.transport_max_total === null ? 'unknown' : 'estimated'
      });
    }
    if (bs.accommodation_min_total > 0 || bs.known_accommodation_total > 0 || activeStayExists) {
      rows.push({
        key: 'accommodation',
        label: 'Lưu trú',
        amount:
          bs.accommodation_max_total !== null && bs.accommodation_max_total !== undefined && bs.accommodation_max_total === bs.accommodation_min_total
            ? bs.accommodation_min_total
            : bs.accommodation_max_total === null && bs.accommodation_min_total > 0
              ? null
              : bs.known_accommodation_total > 0 && (bs.accommodation_max_total === undefined || bs.accommodation_max_total === bs.known_accommodation_total)
                ? bs.known_accommodation_total
                : null,
        min_amount: bs.accommodation_min_total ?? null,
        max_amount: bs.accommodation_max_total ?? null,
        data_status: bs.accommodation_max_total === null ? 'unknown' : 'estimated'
      });
    }
    if (bs.known_non_food_activity_total > 0 || bs.known_ticket_total > 0) {
      rows.push({
        key: 'activities',
        label: 'Tham quan & hoạt động',
        amount: bs.known_non_food_activity_total ?? bs.known_ticket_total ?? 0,
        data_status: bs.has_unknown_costs ? 'estimated' : 'verified'
      });
    }
    if (bs.effective_food_total > 0 || bs.meal_reserve_vnd > 0 || bs.known_food_activity_total > 0) {
      rows.push({
        key: 'food',
        label:
          bs.meal_reserve_vnd > 0
            ? bs.meal_accounting_mode === 'ENVELOPE_MAX'
              ? 'Ăn uống (định mức gộp)'
              : 'Ăn uống (dự trù + lịch trình)'
            : 'Ăn uống theo lịch trình',
        amount: bs.effective_food_total ?? bs.known_food_activity_total ?? 0,
        data_status: 'estimated'
      });
    }
    if (bs.local_transport_reserve_vnd > 0) {
      rows.push({
        key: 'local_transport',
        label: 'Dự trù di chuyển nội thành',
        amount: bs.local_transport_reserve_vnd,
        data_status: 'estimated'
      });
    }
    if (bs.contingency_reserve_vnd > 0) {
      rows.push({
        key: 'contingency',
        label: 'Dự phòng (không tính vào dự chi)',
        amount: bs.contingency_reserve_vnd,
        data_status: 'estimated'
      });
    }
    if (rows.length > 0) {
      trip.cost_breakdown = rows;
    }
  }
}

/**
 * Kiểm tra quyền quản lý chuyến đi (Trưởng nhóm OWNER / người được cấp quyền).
 * Dùng cho phân quyền xác nhận Smart Notice và cập nhật lịch chung.
 */
export function canManageTrip(trip, user = null) {
  const currentUser = user || getCurrentUser();
  if (!trip || typeof trip !== 'object') return false;
  if (typeof trip.can_manage === 'boolean') return trip.can_manage;

  const userRole = String(trip.user_role || trip.current_user_role || '').toUpperCase();
  if (userRole === 'OWNER' || userRole === 'ADMIN') return true;
  if (userRole === 'MEMBER' || userRole === 'VIEWER') return false;

  if (!currentUser) return isMockApiEnabled();

  const uid = String(currentUser.user_id || currentUser.id || '').trim();
  const uEmail = String(currentUser.email || '').trim().toLowerCase();

  if (trip.owner_id && uid && String(trip.owner_id).trim() === uid) {
    return true;
  }

  if (Array.isArray(trip.members) && trip.members.length > 0) {
    const matched = trip.members.find((m) => {
      const mid = String(m?.user_id || m?.id || '').trim();
      const mEmail = String(m?.email || '').trim().toLowerCase();
      return (uid && mid && mid === uid) || (uEmail && mEmail && mEmail === uEmail);
    });
    if (matched) {
      const role = String(matched.role || '').toUpperCase();
      return role === 'OWNER' || role === 'ADMIN' || matched.can_manage === true;
    }
    // Nếu chuyến đi có owner_id rõ ràng và user không phải owner -> chỉ xem
    if (trip.owner_id) return false;
  }

  return isMockApiEnabled();
}

export function buildExternalLookupUrl(type, { originCity = '', destination = '', startDate = '', endDate = '', stayName = '', transportMode = '' } = {}) {
  const orig = String(originCity || 'TP. Hồ Chí Minh').trim();
  const dest = String(destination || 'Đà Lạt').split(',')[0].trim();
  if (type === 'stay') {
    const q = encodeURIComponent(`${stayName || 'Khách sạn'} ${dest} ${startDate || ''}`.trim());
    return `https://www.google.com/travel/search?q=${q}`;
  }
  if (transportMode === 'flight') {
    const q = encodeURIComponent(`vé máy bay ${orig} đi ${dest} ${startDate || ''}`.trim());
    return `https://www.google.com/travel/flights?q=${q}`;
  }
  const q = encodeURIComponent(`vé xe khách ${orig} đi ${dest} ${startDate || ''}`.trim());
  return `https://www.google.com/search?q=${q}`;
}

/**
 * Chuẩn hóa chặng qua đêm (ví dụ 22:00 Ngày 1 -> 06:00 Ngày 2):
 * - Gắn cờ is_overnight, departure_day, arrival_day, arrival_time rõ ràng.
 * - Đảm bảo không có hoạt động tham quan nào trên ngày đến (arrival_day) bắt đầu trước giờ đến nơi!
 */
export function alignOvernightTimeline(trip) {
  if (!trip || !Array.isArray(trip.days) || trip.days.length === 0) return trip;
  // Never shift Backend-validated itinerary timestamps client-side.
  if (trip.logistics || (Array.isArray(trip.fixed_events) && trip.fixed_events.length > 0)) {
    return trip;
  }

  const outLeg = trip.outbound_leg;
  if (outLeg && typeof outLeg === 'object') {
    const depMin = parseTimeToMinutes(outLeg.departure_time);
    const arrMin = parseTimeToMinutes(outLeg.arrival_time);
    const depDay = Number(outLeg.departure_day) || 1;
    let arrDay = Number(outLeg.arrival_day);
    if (!Number.isFinite(arrDay) || arrDay < depDay) {
      arrDay = depMin !== null && arrMin !== null && arrMin <= depMin ? depDay + 1 : depDay;
    }
    const isOvernight = Boolean(outLeg.is_overnight || arrDay > depDay || (depMin !== null && arrMin !== null && arrMin <= depMin));
    outLeg.departure_day = depDay;
    outLeg.arrival_day = isOvernight ? Math.max(depDay + 1, arrDay) : arrDay;
    outLeg.is_overnight = isOvernight;

    // Nếu là chặng qua đêm (khởi hành tối Ngày 1 -> đến sáng Ngày 2):
    // 1. Đảm bảo không có điểm tham quan trước giờ đến nơi trên arrival_day
    if (arrMin !== null) {
      const arrivalDayObj = trip.days.find((d) => Number(d.day_number) === outLeg.arrival_day);
      if (arrivalDayObj && Array.isArray(arrivalDayObj.items)) {
        let cursorMin = arrMin + 30; // 30 phút nghỉ/vệ sinh/di chuyển từ bến
        arrivalDayObj.items = arrivalDayObj.items
          .map((item) => {
            const sMin = parseTimeToMinutes(item.start_time);
            const eMin = parseTimeToMinutes(item.end_time);
            const dur = sMin !== null && eMin !== null && eMin > sMin ? eMin - sMin : Number(item.duration_minutes) || 90;
            if (sMin !== null && sMin < arrMin) {
              const shiftedStart = Math.max(cursorMin, arrMin + 30);
              const shiftedEnd = Math.min(22 * 60 + 30, shiftedStart + dur);
              cursorMin = shiftedEnd + 15;
              return {
                ...item,
                start_time: formatMinutesToHHMM(shiftedStart),
                end_time: formatMinutesToHHMM(shiftedEnd)
              };
            }
            if (eMin !== null) {
              cursorMin = Math.max(cursorMin, eMin + 15);
            }
            return item;
          })
          .sort((a, b) => (parseTimeToMinutes(a.start_time) ?? 0) - (parseTimeToMinutes(b.start_time) ?? 0));
      }
    }
  }

  return trip;
}

function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function safeReadJson(storage, key) {
  try {
    if (!storage) return null;
    const raw = storage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function safeWriteJson(storage, key, value) {
  try {
    if (!storage) return;
    if (value === null || value === undefined) {
      storage.removeItem(key);
    } else {
      storage.setItem(key, JSON.stringify(value));
    }
  } catch (err) {
    console.warn(`[trips.service] Không thể ghi storage (${key}):`, err);
  }
}

function normalizeSearch(text) {
  return String(text || '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .trim();
}

function pickCoverImage(destination = '') {
  return resolveDestinationCoverUrl(destination);
}

function computeDayCount(startDateStr, endDateStr) {
  if (!startDateStr || !endDateStr) return 3;
  const start = new Date(`${startDateStr}T00:00:00`);
  const end = new Date(`${endDateStr}T00:00:00`);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || end < start) return 3;
  const diffDays = Math.round((end.getTime() - start.getTime()) / 86400000) + 1;
  return Math.max(1, Math.min(diffDays, 14));
}

function addDaysIso(startDateStr, offset) {
  const base = new Date(`${startDateStr}T00:00:00`);
  if (Number.isNaN(base.getTime())) return startDateStr;
  base.setDate(base.getDate() + offset);
  const y = base.getFullYear();
  const m = String(base.getMonth() + 1).padStart(2, '0');
  const d = String(base.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function buildScaledBudgetSummary(totalBudget, numPeople, templateSummary) {
  const safeBudget = Math.max(200000, Math.round(Number(totalBudget) || 6000000));
  const safePeople = Math.max(1, parseInt(numPeople, 10) || 1);
  const baseTotal = templateSummary.total_budget || 6000000;
  const ratio = safeBudget / baseTotal;

  let allocatedAcc = 0;
  let estimatedAcc = 0;
  const categories = templateSummary.categories.map((cat, idx) => {
    const isLast = idx === templateSummary.categories.length - 1;
    const allocated = isLast
      ? Math.max(0, safeBudget - allocatedAcc)
      : Math.round((cat.allocated * ratio) / 10000) * 10000;
    allocatedAcc += allocated;

    const estRatio = cat.allocated > 0 ? cat.estimated / cat.allocated : 0.9;
    const estimated = Math.min(allocated, Math.round((allocated * estRatio) / 10000) * 10000);
    estimatedAcc += estimated;

    return {
      ...cat,
      allocated,
      estimated
    };
  });

  // Cập nhật tỷ trọng % dựa trên estimated
  let pctAcc = 0;
  categories.forEach((cat, idx) => {
    if (idx === categories.length - 1) {
      cat.percentage = Math.max(0, 100 - pctAcc);
    } else {
      cat.percentage = estimatedAcc > 0 ? Math.round((cat.estimated / estimatedAcc) * 100) : cat.percentage;
      pctAcc += cat.percentage;
    }
  });

  return {
    currency: 'VND',
    total_budget: safeBudget,
    total_estimated: estimatedAcc,
    remaining_budget: Math.max(0, safeBudget - estimatedAcc),
    per_person_estimated: Math.round(estimatedAcc / safePeople),
    categories
  };
}

function hydrateMockDraftFromPayload(payload) {
  const draft = deepClone(MOCK_GENERATED_TRIP_DRAFT);
  const destination = String(payload.destination || draft.destination).trim();
  const startDate = payload.start_date || draft.start_date;
  const endDate = payload.end_date || draft.end_date;
  const numPeople = Math.max(1, parseInt(payload.num_people, 10) || draft.num_people);
  const totalBudget = Math.max(200000, Math.round(Number(payload.budget) || draft.budget_summary.total_budget));
  const dayCount = computeDayCount(startDate, endDate);
  const nights = Math.max(0, dayCount - 1);

  const slug = normalizeSearch(destination)
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_|_$/g, '')
    .slice(0, 20) || 'trip';
  const dateCompact = String(startDate).replace(/-/g, '');
  const shortSuffix = String(Date.now()).slice(-4);

  draft.trip_id = `trip_${slug}_${dateCompact}_${shortSuffix}`;
  draft.status = 'DRAFT';
  draft.revision = 1;
  draft.title = payload.title?.trim()
    ? payload.title.trim()
    : `${destination} ${dayCount}N${nights}Đ`;
  draft.destination = destination;
  draft.cover_image_url = pickCoverImage(destination);
  draft.start_date = startDate;
  draft.end_date = endDate;
  draft.num_people = numPeople;
  draft.adults = payload.adults ?? numPeople;
  draft.children = payload.children ?? 0;
  draft.budget_per_person = payload.budget_per_person ?? Math.round(totalBudget / numPeople);
  draft.travel_style = Array.isArray(payload.travel_style) && payload.travel_style.length > 0
    ? [...payload.travel_style]
    : draft.travel_style;
  draft.preferences = Array.isArray(payload.preferences) && payload.preferences.length > 0
    ? [...payload.preferences]
    : [...draft.travel_style];
  draft.notes = String(payload.notes || '').trim();
  draft.applied_at = null;
  draft.budget_summary = buildScaledBudgetSummary(totalBudget, numPeople, draft.budget_summary);

  // Bổ sung đầy đủ thông tin toàn chuyến đi chuẩn BE-01 / FE-02 (tập trung -> chặng đi -> lưu trú -> tham quan -> chặng về)
  const originCity = String(payload.origin_city || payload.origin || 'TP. Hồ Chí Minh').trim();
  const transportMode = String(payload.transport_mode || 'bus_sleeper').trim();
  const isFlight = transportMode === 'flight';
  const isSleeper = transportMode === 'bus_sleeper';
  const isCar = transportMode === 'car' || transportMode === 'motorbike';
  const originHub = String(payload.origin_address || '').trim() || (
    isFlight ? 'Sân bay Tân Sơn Nhất (SGN)' : isCar ? `Trung tâm ${originCity}` : `Bến xe Miền Đông mới (${originCity})`
  );
  const destHub = isFlight ? 'Sân bay Liên Khương (DLI)' : isCar ? `Trung tâm ${destination.split(',')[0]}` : 'Bến xe Liên tỉnh Đà Lạt';
  const departureTime = payload.departure_time || (isSleeper ? '22:00' : isFlight ? '07:30' : '06:00');
  const arrivalTime = payload.arrival_time || (isSleeper ? '06:00' : isFlight ? '08:30' : '12:30');
  const isOvernight = isSleeper || (parseTimeToMinutes(arrivalTime) ?? 0) <= (parseTimeToMinutes(departureTime) ?? 0);
  const arrivalDay = isOvernight && dayCount >= 2 ? 2 : 1;
  const roomsCount = Math.max(1, parseInt(payload.stay?.rooms ?? payload.stay_rooms, 10) || Math.ceil(numPeople / 2));
  const stayType = String(payload.stay?.type || payload.stay_type || 'Khách sạn / Homestay').trim();
  const roundTripTicketPerPerson = isFlight ? 1850000 : isCar ? 350000 : 640000;
  const roundTripTotal = roundTripTicketPerPerson * numPeople;
  const stayNights = Math.max(1, nights);
  const stayPerNight = Math.round((draft.budget_summary.categories[0]?.estimated || 1800000) / Math.max(1, stayNights * roomsCount));

  draft.origin_city = originCity;
  draft.origin_address = originHub;
  draft.transport_mode = transportMode;
  draft.booking_status = 'not_booked';
  draft.meeting_point = {
    location: originHub,
    time: isSleeper ? '21:15' : isFlight ? '06:00' : '05:30',
    day_number: 1,
    date: startDate,
    note: isFlight ? 'Có mặt trước giờ bay 90 phút để làm thủ tục.' : 'Tập trung trước giờ xe chạy 45 phút để nhận vé & gửi hành lý.',
    data_status: 'estimated'
  };
  draft.outbound_leg = {
    mode: transportMode,
    mode_label: isFlight ? 'Máy bay' : isSleeper ? 'Xe khách giường nằm' : transportMode === 'bus_day' ? 'Xe khách ghế ngồi' : transportMode === 'motorbike' ? 'Xe máy' : 'Ô tô cá nhân',
    from_station: originHub,
    to_station: destHub,
    departure_day: 1,
    departure_date: startDate,
    departure_time: departureTime,
    arrival_day: arrivalDay,
    arrival_date: addDaysIso(startDate, arrivalDay - 1),
    arrival_time: arrivalTime,
    is_overnight: isOvernight && arrivalDay > 1,
    estimated_cost: Math.round(roundTripTotal / 2),
    booking_status: 'not_booked',
    data_status: 'estimated',
    lookup_url: buildExternalLookupUrl('transport', { originCity, destination, startDate, transportMode })
  };
  draft.return_leg = {
    mode: transportMode,
    mode_label: draft.outbound_leg.mode_label,
    from_station: destHub,
    to_station: originHub,
    departure_day: dayCount,
    departure_date: endDate,
    departure_time: isFlight ? '17:30' : '14:00',
    arrival_day: dayCount,
    arrival_date: endDate,
    arrival_time: isFlight ? '18:30' : '21:30',
    is_overnight: false,
    estimated_cost: Math.round(roundTripTotal / 2),
    booking_status: 'not_booked',
    data_status: 'estimated',
    lookup_url: buildExternalLookupUrl('transport', { originCity: destination, destination: originCity, startDate: endDate, transportMode })
  };
  draft.stay = stayType === 'Không cần lưu trú'
    ? null
    : {
        name: `Lưu trú ${stayType} trung tâm ${destination.split(',')[0]}`,
        type: stayType,
        address: `Khu vực trung tâm ${destination}`,
        rooms: roomsCount,
        nights: stayNights,
        check_in_day: arrivalDay,
        check_in_date: addDaysIso(startDate, arrivalDay - 1),
        check_in_time: '14:00',
        check_out_day: dayCount,
        check_out_date: endDate,
        check_out_time: '12:00',
        price_per_night: stayPerNight,
        estimated_cost: stayPerNight * stayNights * roomsCount,
        booking_status: 'not_booked',
        data_status: 'estimated',
        lookup_url: buildExternalLookupUrl('stay', { destination, startDate, endDate, stayName: stayType })
      };

  const bCats = draft.budget_summary.categories || [];
  const catEst = (k) => bCats.find((c) => c.key === k)?.estimated ?? null;
  draft.cost_breakdown = [
    { key: 'round_trip_transport', label: 'Vé khứ hồi / Di chuyển liên tỉnh', amount: roundTripTotal, note: `${draft.outbound_leg.mode_label} (${numPeople} người)`, data_status: 'estimated' },
    { key: 'accommodation', label: `Lưu trú (${stayNights} đêm · ${roomsCount} phòng)`, amount: draft.stay ? draft.stay.estimated_cost : 0, note: draft.stay ? `${stayPerNight.toLocaleString('vi-VN')} ₫/đêm/phòng` : 'Không cần lưu trú', data_status: draft.stay ? 'estimated' : 'verified' },
    { key: 'food', label: 'Ăn uống', amount: catEst('food'), note: 'Các bữa chính & đặc sản địa phương', data_status: 'estimated' },
    { key: 'tickets', label: 'Vé tham quan', amount: catEst('tickets'), note: 'Vé vào cổng các điểm có giá niêm yết', data_status: 'verified' },
    { key: 'local_transport', label: 'Di chuyển địa phương', amount: catEst('transport'), note: 'Thuê xe / taxi nội thành', data_status: 'estimated' },
    { key: 'contingency', label: 'Dự phòng', amount: catEst('contingency'), note: 'Chi phí phát sinh', data_status: 'estimated' }
  ];

  // Điều chỉnh danh sách ngày theo đúng start_date -> end_date
  const templateDays = draft.days;
  const generatedDays = [];
  for (let i = 0; i < dayCount; i++) {
    const tpl = deepClone(templateDays[i % templateDays.length]);
    tpl.day_number = i + 1;
    tpl.date = addDaysIso(startDate, i);
    // Nếu khởi hành qua đêm 22:00 Ngày 1 -> Ngày 1 chỉ tập trung & lên xe, không xếp điểm tham quan Đà Lạt vào Ngày 1
    if (draft.outbound_leg.is_overnight && i === 0 && dayCount >= 2) {
      tpl.theme = `Tập trung & Khởi hành qua đêm từ ${originCity}`;
      tpl.items = [];
    } else {
      tpl.items = tpl.items.map((item, idx) => ({
        ...item,
        item_id: `item_d${i + 1}_${String(idx + 1).padStart(2, '0')}`,
        data_status: item.data_status || (item.estimated_cost !== null && item.estimated_cost !== undefined ? 'verified' : 'unknown')
      }));
    }
    generatedDays.push(tpl);
  }
  draft.days = generatedDays;

  return alignOvernightTimeline(draft);
}

const DEFAULT_BUDGET_CATEGORIES = [
  { key: 'accommodation', label: 'Lưu trú', ratio: 0.35 },
  { key: 'transport', label: 'Di chuyển', ratio: 0.12 },
  { key: 'food', label: 'Ăn uống', ratio: 0.25 },
  { key: 'tickets', label: 'Vé tham quan', ratio: 0.1 },
  { key: 'shopping_cafe', label: 'Hoạt động / cà phê', ratio: 0.1 },
  { key: 'contingency', label: 'Dự phòng', ratio: 0.08 }
];

function mapItemCategoryToBudgetKey(category = '') {
  const norm = normalizeSearch(category);
  if (norm.includes('accommodation') || norm.includes('hotel') || norm.includes('homestay') || norm.includes('luu tru')) {
    return 'accommodation';
  }
  if (norm.includes('transport') || norm.includes('di chuyen')) {
    return 'transport';
  }
  if (norm.includes('food') || norm.includes('am thuc') || norm.includes('nha hang')) {
    return 'food';
  }
  if (norm.includes('shopping') || norm.includes('cafe') || norm.includes('coffee') || norm.includes('ca phe') || norm.includes('activities')) {
    return 'shopping_cafe';
  }
  if (norm.includes('contingency') || norm.includes('du phong')) {
    return 'contingency';
  }
  return 'tickets';
}

function sumItemCostsByBudgetKey(days = []) {
  const totals = {
    accommodation: 0,
    transport: 0,
    food: 0,
    tickets: 0,
    shopping_cafe: 0,
    contingency: 0
  };
  for (const day of Array.isArray(days) ? days : []) {
    for (const item of Array.isArray(day?.items) ? day.items : []) {
      const key = mapItemCategoryToBudgetKey(item?.category);
      const cost = Number(item?.estimated_cost);
      if (Number.isFinite(cost) && cost > 0) {
        totals[key] += cost;
      }
    }
  }
  return totals;
}

function computeLargestRemainderPct(values) {
  const safe = values.map((v) => Math.max(0, Number(v) || 0));
  const total = safe.reduce((a, b) => a + b, 0);
  if (total <= 0) return safe.map(() => 0);
  const exact = safe.map((v) => (v / total) * 100);
  const floored = exact.map((v) => Math.floor(v));
  const rem = 100 - floored.reduce((a, b) => a + b, 0);
  const ranked = exact
    .map((v, idx) => ({ idx, frac: v - floored[idx] }))
    .sort((a, b) => b.frac - a.frac);
  for (let i = 0; i < rem && i < ranked.length; i++) {
    floored[ranked[i].idx] += 1;
  }
  return floored;
}

function finiteOrNull(val) {
  if (val === undefined || val === null || val === '') return null;
  const num = Number(val);
  return Number.isFinite(num) ? num : null;
}

/**
 * Xây dựng danh mục chi phí chính xác theo dữ liệu Backend (F-R1.1):
 * - Dùng trực tiếp tổng hợp thành phần từ Backend (lưu trú, di chuyển liên tỉnh + nội thành,
 *   ăn uống hiệu dụng không tính trùng, vé/hoạt động phi ẩm thực, dự phòng).
 * - KHÔNG bịa tỷ lệ định mức mặc định (0.35 / 0.12 / ...) làm dữ liệu chính thức của Backend.
 * - Khi thông tin phân nhóm chưa đủ so với tổng phân bổ Backend -> gắn mục "Khác / chưa phân nhóm" trung thực.
 */
export function buildAuthoritativeBudgetCategories(rawBudgetSummary, trip) {
  const bs = rawBudgetSummary && typeof rawBudgetSummary === 'object' ? rawBudgetSummary : {};
  const existingCats = Array.isArray(bs.categories) ? bs.categories : [];
  const existingByKey = new Map();
  existingCats.forEach((c) => {
    if (!c || !c.key) return;
    const normKey = c.key === 'activities' ? 'shopping_cafe' : c.key;
    existingByKey.set(normKey, c);
  });

  const numOrZero = (v) => {
    const n = finiteOrNull(v);
    return n !== null && n > 0 ? Math.round(n) : 0;
  };

  // Authoritative component amounts (supporting exact + range minimums without double-counting)
  const catEst = (k) => numOrZero(existingByKey.get(k)?.estimated);
  const hasExplicitAccom = bs.accommodation_min_total !== undefined || bs.known_accommodation_total !== undefined;
  const accomAmount = hasExplicitAccom
    ? Math.max(numOrZero(bs.accommodation_min_total), numOrZero(bs.known_accommodation_total), catEst('accommodation'))
    : catEst('accommodation');

  const localTransportReserve = numOrZero(bs.local_transport_reserve_vnd ?? bs.budget_reserves?.local_transport_vnd);
  const hasExplicitTransport =
    bs.transport_min_total !== undefined || bs.known_transport_total !== undefined || localTransportReserve > 0;
  const intercityTransport = Math.max(numOrZero(bs.transport_min_total), numOrZero(bs.known_transport_total));
  const transportAmount = hasExplicitTransport
    ? Math.max(intercityTransport + localTransportReserve, catEst('transport'))
    : catEst('transport');

  // Effective food total (already applies max(meals_vnd, scheduled_food) in ENVELOPE_MAX or additive in ADDITIVE)
  const hasExplicitFood =
    bs.effective_food_total !== undefined ||
    bs.meal_reserve_vnd !== undefined ||
    bs.known_food_activity_total !== undefined;
  let foodAmount = catEst('food');
  if (bs.effective_food_total !== undefined && bs.effective_food_total !== null) {
    foodAmount = numOrZero(bs.effective_food_total);
  } else if (hasExplicitFood) {
    const mealRes = numOrZero(bs.meal_reserve_vnd ?? bs.budget_reserves?.meals_vnd);
    const schedFood = numOrZero(bs.known_food_activity_total);
    const isAdditive = bs.meal_accounting_mode === 'ADDITIVE' || bs.budget_reserves?.meals_includes_itinerary_food === false;
    foodAmount = mealRes > 0 ? (isAdditive ? mealRes + schedFood : Math.max(mealRes, schedFood)) : Math.max(schedFood, foodAmount);
  }

  // Non-food activities split into tickets & shopping_cafe without losing known_non_food_activity_total
  const knownNonFood = finiteOrNull(bs.known_non_food_activity_total);
  let ticketsAmount = catEst('tickets');
  let shoppingCafeAmount = catEst('shopping_cafe');
  if (knownNonFood !== null && Math.round(knownNonFood) > ticketsAmount + shoppingCafeAmount) {
    ticketsAmount += Math.round(knownNonFood) - (ticketsAmount + shoppingCafeAmount);
  } else if (knownNonFood === null && bs.known_ticket_total !== undefined && ticketsAmount + shoppingCafeAmount === 0) {
    const nonFoodFallback = Math.max(0, numOrZero(bs.known_ticket_total) - numOrZero(bs.known_food_activity_total));
    ticketsAmount = nonFoodFallback;
  }

  const contingencyReserve = numOrZero(bs.contingency_reserve_vnd ?? bs.budget_reserves?.contingency_vnd);
  const contingencyAmount = Math.max(contingencyReserve, catEst('contingency'));

  const categories = DEFAULT_BUDGET_CATEGORIES.map((def) => {
    const found = existingByKey.get(def.key);
    const amountByKey = {
      accommodation: accomAmount,
      transport: transportAmount,
      food: foodAmount,
      tickets: ticketsAmount,
      shopping_cafe: shoppingCafeAmount,
      contingency: contingencyAmount
    };
    const hasBackendGuideline =
      found?.allocated !== undefined && found?.allocated !== null && Number.isFinite(Number(found.allocated));
    return {
      key: def.key,
      label: found?.label || def.label,
      allocated: hasBackendGuideline ? Math.max(0, Math.round(Number(found.allocated))) : null,
      isGuidelineAllocation: hasBackendGuideline,
      estimated: amountByKey[def.key] || 0,
      percentage: 0,
      isContingencyReserve: def.key === 'contingency' && contingencyReserve > 0
    };
  });

  // Reconcile against authoritative allocated minimum total so no Backend allocation silently disappears
  const authoritativeTarget = finiteOrNull(
    bs.allocated_budget_min_total ?? bs.estimated_min_total ?? bs.allocated_budget_total ?? bs.total_estimated
  );
  const componentSum = categories.reduce((acc, c) => acc + c.estimated, 0);
  let hasPartialCategoryBreakdown = false;
  if (authoritativeTarget !== null && Math.round(authoritativeTarget) > componentSum + 1) {
    hasPartialCategoryBreakdown = true;
    const residual = Math.round(authoritativeTarget) - componentSum;
    categories.push({
      key: 'unallocated_other',
      label: 'Chi phí khác / chưa phân nhóm',
      allocated: null,
      isGuidelineAllocation: false,
      estimated: residual,
      percentage: 0,
      isPartialBucket: true
    });
  }

  const pcts = computeLargestRemainderPct(categories.map((c) => c.estimated));
  categories.forEach((c, idx) => {
    c.percentage = pcts[idx] || 0;
  });

  return {
    categories,
    componentSum: categories.reduce((acc, c) => acc + c.estimated, 0),
    hasPartialCategoryBreakdown:
      hasPartialCategoryBreakdown || Boolean(bs.has_unknown_costs || bs.has_lower_bound_costs || bs.has_price_range_costs)
  };
}

/**
 * Mô hình hiển thị ngân sách thống nhất & trung thực (F-R1.2) dùng chung cho budget.js, proposal.js, itinerary.js.
 * Phân biệt rõ:
 * - EXACT / RANGE / RANGE_CROSSING / UNKNOWN / STRICT_LOWER_BOUND_OVER / DEFINITE_OVER
 * - Không bao giờ gán remaining_budget_max là số dư chắc chắn khi còn giá chưa rõ hoặc khoảng giá.
 * - Không bao giờ dùng abs(remaining_budget) làm mức vượt chắc chắn khi estimated_min_total khác known_estimated_total.
 * - Tách bạch Expected Expenditure vs Allocated Budget (cả toàn chuyến và bình quân/người).
 */
export function evaluateBudgetDisplayModel(trip) {
  const safeTrip = trip && typeof trip === 'object' ? trip : {};
  const bs = safeTrip.budget_summary && typeof safeTrip.budget_summary === 'object' ? safeTrip.budget_summary : {};
  const numPeople = Math.max(1, parseInt(safeTrip.num_people, 10) || 1);
  const totalBudget = Math.max(0, Math.round(finiteOrNull(bs.total_budget ?? safeTrip.total_budget ?? safeTrip.budget) ?? 0));

  const isAuthoritative =
    'known_estimated_total' in bs ||
    'allocated_budget_total' in bs ||
    'expected_expenditure_total' in bs ||
    'within_budget_certain' in bs;

  const reserves = bs.budget_reserves || safeTrip.budget_reserves || null;
  const mealReserveVnd = Math.max(0, Math.round(finiteOrNull(bs.meal_reserve_vnd ?? reserves?.meals_vnd) ?? 0));
  const localTransportReserveVnd = Math.max(
    0,
    Math.round(finiteOrNull(bs.local_transport_reserve_vnd ?? reserves?.local_transport_vnd) ?? 0)
  );
  const contingencyReserveVnd = Math.max(
    0,
    Math.round(finiteOrNull(bs.contingency_reserve_vnd ?? reserves?.contingency_vnd) ?? 0)
  );
  const hasReserves = Boolean(reserves || mealReserveVnd > 0 || localTransportReserveVnd > 0 || contingencyReserveVnd > 0);
  const mealAccountingMode = bs.meal_accounting_mode || reserves?.meal_accounting_mode || null;

  const allocatedKnown = Math.max(0, Math.round(finiteOrNull(bs.allocated_budget_total ?? bs.total_estimated) ?? 0));
  const allocatedMin = Math.max(0, Math.round(finiteOrNull(bs.allocated_budget_min_total ?? bs.estimated_min_total) ?? allocatedKnown));
  const rawAllocMax = finiteOrNull(bs.allocated_budget_max_total !== undefined ? bs.allocated_budget_max_total : bs.estimated_max_total);
  const hasUnknown = Boolean(bs.has_unknown_costs);
  const hasLowerBound = Boolean(bs.has_lower_bound_costs);
  const hasRange = Boolean(bs.has_price_range_costs || (rawAllocMax !== null && Math.round(rawAllocMax) > allocatedMin));
  const allocatedMax = hasUnknown || hasLowerBound ? null : rawAllocMax !== null ? Math.round(rawAllocMax) : allocatedMin;

  const expectedKnown = Math.max(0, Math.round(finiteOrNull(bs.expected_expenditure_total) ?? Math.max(0, allocatedKnown - contingencyReserveVnd)));
  const expectedMin = Math.max(0, Math.round(finiteOrNull(bs.expected_expenditure_min_total) ?? Math.max(0, allocatedMin - contingencyReserveVnd)));
  const rawExpMax = finiteOrNull(bs.expected_expenditure_max_total);
  const expectedMax =
    hasUnknown || hasLowerBound
      ? null
      : rawExpMax !== null
        ? Math.round(rawExpMax)
        : allocatedMax !== null
          ? Math.max(0, allocatedMax - contingencyReserveVnd)
          : null;

  const remainingMin =
    finiteOrNull(bs.remaining_budget_min) !== null
      ? Math.round(Number(bs.remaining_budget_min))
      : allocatedMax !== null
        ? totalBudget - allocatedMax
        : null;
  const remainingMax =
    finiteOrNull(bs.remaining_budget_max) !== null
      ? Math.round(Number(bs.remaining_budget_max))
      : totalBudget - allocatedMin;
  const remainingKnown =
    finiteOrNull(bs.remaining_budget) !== null
      ? Math.round(Number(bs.remaining_budget))
      : totalBudget - allocatedKnown;

  const withinBudgetCertain = typeof bs.within_budget_certain === 'boolean' ? bs.within_budget_certain : null;
  const unknownCount = Math.max(0, Number(bs.unknown_cost_items_count) || 0);

  const fmt = (n) => `${Math.round(Math.abs(Number(n) || 0)).toLocaleString('vi-VN')} ₫`;
  const fmtSigned = (n) => `${Number(n) < 0 ? '-' : ''}${fmt(n)}`;

  // Authoritative status classification
  const isStrictLowerBoundOver =
    withinBudgetCertain === false && totalBudget > 0 && allocatedMin <= totalBudget;
  const isDefiniteOver =
    withinBudgetCertain === false || (totalBudget > 0 && allocatedMin > totalBudget);
  const isRangeCrossing =
    !isDefiniteOver &&
    totalBudget > 0 &&
    allocatedMax !== null &&
    allocatedMin <= totalBudget &&
    allocatedMax > totalBudget;
  const isUncertainUnbounded = !isDefiniteOver && (hasUnknown || hasLowerBound || allocatedMax === null);
  const isBoundedWithin =
    !isDefiniteOver && !isUncertainUnbounded && allocatedMax !== null && allocatedMax > allocatedMin;

  let statusKind = 'EXACT_WITHIN';
  let allocatedDisplay = fmt(allocatedMin);
  let expectedDisplay = fmt(expectedMin);
  let remainingLabel = `Còn lại: ${fmtSigned(remainingMax)}`;
  let overrunLabel = '';
  let definiteOverrunMin = 0;
  let definiteOverrunMax = null;

  if (isStrictLowerBoundOver) {
    allocatedDisplay = `Hơn ${fmt(allocatedMin)}`;
    expectedDisplay = `Hơn ${fmt(expectedMin)}`;
  } else if (isUncertainUnbounded || (isDefiniteOver && allocatedMax === null)) {
    allocatedDisplay = hasUnknown && unknownCount > 0 ? `Từ ${fmt(allocatedMin)} (+${unknownCount} mục chưa rõ giá)` : `Từ ${fmt(allocatedMin)}`;
    expectedDisplay =
      expectedMax !== null && expectedMax > expectedMin
        ? `${fmt(expectedMin)} – ${fmt(expectedMax)}`
        : expectedMax === null
          ? `Từ ${fmt(expectedMin)}`
          : fmt(expectedMin);
  } else if (allocatedMax !== null && allocatedMax > allocatedMin) {
    allocatedDisplay = `${fmt(allocatedMin)} – ${fmt(allocatedMax)}`;
    expectedDisplay = expectedMax !== null && expectedMax > expectedMin ? `${fmt(expectedMin)} – ${fmt(expectedMax)}` : fmt(expectedMin);
  }

  if (isDefiniteOver) {
    if (isStrictLowerBoundOver) {
      statusKind = 'STRICT_LOWER_BOUND_OVER';
      definiteOverrunMin = 0;
      definiteOverrunMax = null;
      overrunLabel = `Chắc chắn vượt ngân sách (> ${fmt(totalBudget)})`;
      remainingLabel = overrunLabel;
    } else {
      statusKind = 'DEFINITE_OVER';
      definiteOverrunMin = Math.max(0, allocatedMin - totalBudget);
      definiteOverrunMax = allocatedMax !== null ? Math.max(definiteOverrunMin, allocatedMax - totalBudget) : null;
      if (definiteOverrunMax !== null && definiteOverrunMax > definiteOverrunMin) {
        overrunLabel = `Vượt ${fmt(definiteOverrunMin)} – ${fmt(definiteOverrunMax)}`;
      } else if (definiteOverrunMax === null) {
        overrunLabel = `Vượt ít nhất ${fmt(definiteOverrunMin)}`;
      } else {
        overrunLabel = `Vượt ${fmt(definiteOverrunMin)}`;
      }
      remainingLabel = overrunLabel;
    }
  } else if (isRangeCrossing) {
    statusKind = 'RANGE_CROSSING';
    const maxPotentialOver = Math.max(0, allocatedMax - totalBudget);
    remainingLabel = `Có thể vượt tới ${fmt(maxPotentialOver)} (tối đa còn ${fmt(Math.max(0, remainingMax))})`;
  } else if (isUncertainUnbounded) {
    statusKind = 'UNKNOWN_UNCERTAIN';
    remainingLabel =
      remainingMax >= 0
        ? `Còn tối đa ${fmt(remainingMax)} (chưa xác định do thiếu giá)`
        : `Vượt ít nhất ${fmt(Math.abs(remainingMax))}`;
  } else if (isBoundedWithin) {
    statusKind = 'RANGE_WITHIN';
    remainingLabel = `Còn lại: ${fmt(remainingMin ?? remainingMax)} – ${fmt(remainingMax)}`;
  } else {
    statusKind = 'EXACT_WITHIN';
    remainingLabel = `Còn lại: ${fmt(Math.max(0, remainingMin ?? remainingMax))}`;
  }

  const perPersonBudget = numPeople > 0 ? Math.round(totalBudget / numPeople) : 0;
  const allocatedPerPersonMin = Math.round(allocatedMin / numPeople);
  const allocatedPerPersonMax = allocatedMax !== null ? Math.round(allocatedMax / numPeople) : null;
  const expectedPerPersonMin = Math.round(expectedMin / numPeople);
  const expectedPerPersonMax = expectedMax !== null ? Math.round(expectedMax / numPeople) : null;

  const perPersonAllocatedDisplay = isStrictLowerBoundOver
    ? `Hơn ${fmt(allocatedPerPersonMin)}/người`
    : allocatedPerPersonMax !== null && allocatedPerPersonMax > allocatedPerPersonMin
      ? `${fmt(allocatedPerPersonMin)} – ${fmt(allocatedPerPersonMax)}/người`
      : isUncertainUnbounded || (isDefiniteOver && allocatedPerPersonMax === null)
        ? `Từ ${fmt(allocatedPerPersonMin)}/người`
        : `${fmt(allocatedPerPersonMin)}/người`;

  const perPersonExpectedDisplay = isStrictLowerBoundOver
    ? `Hơn ${fmt(expectedPerPersonMin)}/người`
    : expectedPerPersonMax !== null && expectedPerPersonMax > expectedPerPersonMin
      ? `${fmt(expectedPerPersonMin)} – ${fmt(expectedPerPersonMax)}/người`
      : isUncertainUnbounded || (isDefiniteOver && expectedPerPersonMax === null)
        ? `Từ ${fmt(expectedPerPersonMin)}/người`
        : `${fmt(expectedPerPersonMin)}/người`;

  let perPersonRemainingLabel = '';
  if (isDefiniteOver) {
    if (isStrictLowerBoundOver) {
      perPersonRemainingLabel = `Chắc chắn vượt (> ${fmt(perPersonBudget)}/người)`;
    } else if (definiteOverrunMax !== null && definiteOverrunMax > definiteOverrunMin) {
      perPersonRemainingLabel = `Vượt ${fmt(Math.round(definiteOverrunMin / numPeople))} – ${fmt(Math.round(definiteOverrunMax / numPeople))}/người`;
    } else if (definiteOverrunMax === null) {
      perPersonRemainingLabel = `Vượt ít nhất ${fmt(Math.round(definiteOverrunMin / numPeople))}/người`;
    } else {
      perPersonRemainingLabel = `Vượt ${fmt(Math.round(definiteOverrunMin / numPeople))}/người`;
    }
  } else if (isRangeCrossing) {
    perPersonRemainingLabel = `Có thể vượt tới ${fmt(Math.round((allocatedMax - totalBudget) / numPeople))}/người (tối đa còn ${fmt(Math.round(Math.max(0, remainingMax) / numPeople))}/người)`;
  } else if (isUncertainUnbounded) {
    perPersonRemainingLabel = `Còn tối đa ${fmt(Math.round(Math.max(0, remainingMax) / numPeople))}/người (chưa xác định)`;
  } else if (isBoundedWithin) {
    perPersonRemainingLabel = `Còn lại: ${fmt(Math.round((remainingMin ?? remainingMax) / numPeople))} – ${fmt(Math.round(remainingMax / numPeople))}/người`;
  } else {
    perPersonRemainingLabel = `Còn lại: ${fmt(Math.round(Math.max(0, remainingMin ?? remainingMax) / numPeople))}/người`;
  }

  return {
    isAuthoritative,
    statusKind,
    numPeople,
    totalBudget,
    hasReserves,
    mealReserveVnd,
    localTransportReserveVnd,
    contingencyReserveVnd,
    mealAccountingMode,
    reserves,
    expectedKnown,
    expectedMin,
    expectedMax,
    allocatedKnown,
    allocatedMin,
    allocatedMax,
    remainingKnown,
    remainingMin,
    remainingMax,
    withinBudgetCertain,
    hasUnknown,
    unknownCount,
    hasLowerBound,
    hasRange,
    isDefiniteOver,
    isStrictLowerBoundOver,
    isRangeCrossing,
    isUncertainUnbounded,
    definiteOverrunMin,
    definiteOverrunMax,
    allocatedDisplay,
    expectedDisplay,
    remainingLabel,
    overrunLabel,
    perPersonBudget,
    allocatedPerPersonMin,
    allocatedPerPersonMax,
    expectedPerPersonMin,
    expectedPerPersonMax,
    perPersonAllocatedDisplay,
    perPersonExpectedDisplay,
    perPersonRemainingLabel,
    budgetStatusMessage: String(bs.budget_status_message || ''),
    budgetWarnings: Array.isArray(bs.budget_warnings) ? bs.budget_warnings : []
  };
}

export function normalizeTripData(rawTrip) {
  if (!rawTrip || typeof rawTrip !== 'object') return rawTrip;
  const trip = deepClone(rawTrip);
  const mockEnabled = isMockApiEnabled();
  trip.trip_id = trip.trip_id || trip.id || (mockEnabled ? MOCK_APPLIED_TRIP_ACTIVE.trip_id : '');
  trip.status = trip.status || 'ACTIVE';
  trip.destination = trip.destination || (mockEnabled ? 'Đà Lạt, Lâm Đồng' : '');
  trip.title = trip.title || (trip.destination ? `Khám phá ${trip.destination}` : 'Chuyến đi của bạn');
  const defaultCover = pickCoverImage(trip.destination);
  trip.cover_image_url = resolvePlaceImageUrl(trip.cover_image_url, trip.title || trip.destination, trip.destination);
  trip.num_people = Math.max(1, parseInt(trip.num_people, 10) || 1);
  trip.revision = Math.max(1, parseInt(trip.revision, 10) || 1);
  trip.travel_style = Array.isArray(trip.travel_style) ? trip.travel_style : [];
  trip.preferences = Array.isArray(trip.preferences) ? trip.preferences : [];
  trip.notes = typeof trip.notes === 'string' ? trip.notes : '';
  trip.checklist = Array.isArray(trip.checklist) ? trip.checklist : [];
  trip.feasibility_warnings = Array.isArray(trip.feasibility_warnings) ? trip.feasibility_warnings : [];
  trip.members = Array.isArray(trip.members) ? trip.members : [];
  trip.days = (Array.isArray(trip.days) ? trip.days : []).map((day, dIdx) => ({
    ...day,
    day_number: Number(day?.day_number) || dIdx + 1,
    date: day?.date || (trip.start_date ? addDaysIso(trip.start_date, dIdx) : ''),
    theme: day?.theme || `Ngày ${dIdx + 1}`,
    items: (Array.isArray(day?.items) ? day.items : []).map((item, iIdx) => {
      const hasExplicitCost =
        item?.estimated_cost !== null &&
        item?.estimated_cost !== undefined &&
        item?.estimated_cost !== '' &&
        Number.isFinite(Number(item.estimated_cost));
      const normalizedCost = hasExplicitCost ? Number(item.estimated_cost) : null;
      const inferredStatus = normalizeTrustStatus(
        item?.data_status || item?.trust_status || item?.verification_status || item?.price_status,
        hasExplicitCost
      );
      return {
        ...item,
        item_id: item?.item_id || (mockEnabled ? `item_d${dIdx + 1}_${String(iIdx + 1).padStart(2, '0')}` : ''),
        place_id: item?.place_id || (mockEnabled ? `plc_d${dIdx + 1}_${iIdx + 1}` : ''),
        place_name: item?.place_name || 'Địa điểm tham quan',
        category: item?.category || 'tickets',
        estimated_cost: normalizedCost,
        data_status: inferredStatus,
        image_url: resolvePlaceImageUrl(item?.image_url, item?.place_name || item?.title, trip.destination || defaultCover)
      };
    })
  }));

  // Bảo toàn toàn bộ trường hành trình toàn chuyến chuẩn BE-01/BE05/BE06.3
  if (rawTrip.origin_city !== undefined) trip.origin_city = rawTrip.origin_city;
  if (rawTrip.origin_address !== undefined) trip.origin_address = rawTrip.origin_address;
  if (rawTrip.meeting_point !== undefined) trip.meeting_point = rawTrip.meeting_point;
  if (rawTrip.transport_mode !== undefined) trip.transport_mode = rawTrip.transport_mode;
  if (rawTrip.outbound_leg !== undefined) trip.outbound_leg = rawTrip.outbound_leg;
  if (rawTrip.return_leg !== undefined) trip.return_leg = rawTrip.return_leg;
  if (rawTrip.stay !== undefined) trip.stay = rawTrip.stay;
  if (rawTrip.booking_status !== undefined) trip.booking_status = rawTrip.booking_status;
  if (Array.isArray(rawTrip.cost_breakdown)) trip.cost_breakdown = rawTrip.cost_breakdown;
  if (rawTrip.logistics !== undefined) trip.logistics = rawTrip.logistics;
  if (Array.isArray(rawTrip.bookings)) trip.bookings = rawTrip.bookings;
  if (Array.isArray(rawTrip.fixed_events)) trip.fixed_events = rawTrip.fixed_events;
  if (Array.isArray(rawTrip.transport_only_days)) trip.transport_only_days = rawTrip.transport_only_days;
  if (rawTrip.activity_windows !== undefined) trip.activity_windows = rawTrip.activity_windows;
  if (rawTrip.scheduling_status !== undefined) trip.scheduling_status = rawTrip.scheduling_status;
  if (rawTrip.generation_source !== undefined) trip.generation_source = rawTrip.generation_source;
  if (rawTrip.generation_diagnostics !== undefined) trip.generation_diagnostics = rawTrip.generation_diagnostics;
  if (rawTrip.budget_reserves !== undefined) trip.budget_reserves = rawTrip.budget_reserves;
  if (rawTrip.assistant_bookings_snapshot !== undefined) trip.assistant_bookings_snapshot = rawTrip.assistant_bookings_snapshot;

  buildBackendLogisticsAdapters(trip);
  alignOvernightTimeline(trip);

  const rawBudgetSummary = rawTrip.budget_summary && typeof rawTrip.budget_summary === 'object' ? rawTrip.budget_summary : {};
  const isAuthoritativeBackendBudget =
    'known_estimated_total' in rawBudgetSummary ||
    'allocated_budget_total' in rawBudgetSummary ||
    'expected_expenditure_total' in rawBudgetSummary ||
    'within_budget_certain' in rawBudgetSummary;

  const rawTotalBudgetCandidate = rawBudgetSummary.total_budget ?? trip.total_budget ?? trip.budget;
  const hasExplicitTotalBudget =
    rawTotalBudgetCandidate !== undefined &&
    rawTotalBudgetCandidate !== null &&
    rawTotalBudgetCandidate !== '' &&
    Number.isFinite(Number(rawTotalBudgetCandidate));
  const fallbackTotalBudget = hasExplicitTotalBudget
    ? Math.max(0, Math.round(Number(rawTotalBudgetCandidate)))
    : (isAuthoritativeBackendBudget ? 0 : 6000000);

  let categories;
  let totalEstimated;
  let hasPartialCategoryBreakdown = false;

  if (isAuthoritativeBackendBudget) {
    const authCats = buildAuthoritativeBudgetCategories(rawBudgetSummary, trip);
    categories = authCats.categories;
    hasPartialCategoryBreakdown = authCats.hasPartialCategoryBreakdown;
    const rawTotalEst =
      rawBudgetSummary.allocated_budget_min_total ??
      rawBudgetSummary.estimated_min_total ??
      rawBudgetSummary.allocated_budget_total ??
      rawBudgetSummary.total_estimated;
    totalEstimated =
      rawTotalEst !== undefined && rawTotalEst !== null && Number.isFinite(Number(rawTotalEst))
        ? Math.max(0, Math.round(Number(rawTotalEst)))
        : authCats.componentSum;
  } else {
    const existingCats = Array.isArray(rawBudgetSummary.categories) ? rawBudgetSummary.categories : [];
    const existingByKey = new Map();
    existingCats.forEach((c) => {
      if (!c || !c.key) return;
      const normKey = c.key === 'activities' ? 'shopping_cafe' : c.key;
      existingByKey.set(normKey, c);
    });
    const itemCosts = sumItemCostsByBudgetKey(trip.days);

    categories = DEFAULT_BUDGET_CATEGORIES.map((def) => {
      const found = existingByKey.get(def.key);
      const hasFoundAlloc =
        found?.allocated !== undefined && found?.allocated !== null && Number.isFinite(Number(found.allocated));
      const hasFoundEst =
        found?.estimated !== undefined && found?.estimated !== null && Number.isFinite(Number(found.estimated));
      const allocated = hasFoundAlloc
        ? Math.max(0, Math.round(Number(found.allocated)))
        : fallbackTotalBudget > 0
          ? Math.round((fallbackTotalBudget * def.ratio) / 10000) * 10000
          : 0;
      const estimated = hasFoundEst
        ? Math.max(0, Math.round(Number(found.estimated)))
        : Math.max(0, Math.round(itemCosts[def.key] || 0));
      return {
        key: def.key,
        label: found?.label || def.label,
        allocated,
        estimated,
        percentage: Number.isFinite(Number(found?.percentage)) ? Math.max(0, Number(found.percentage)) : 0
      };
    });

    const sumEstimatedCats = categories.reduce((acc, c) => acc + c.estimated, 0);
    const rawTotalEst = rawBudgetSummary.total_estimated;
    totalEstimated =
      rawTotalEst !== undefined && rawTotalEst !== null && Number.isFinite(Number(rawTotalEst))
        ? Math.max(0, Math.round(Number(rawTotalEst)))
        : sumEstimatedCats;

    const pcts = computeLargestRemainderPct(categories.map((c) => c.estimated));
    categories.forEach((cat, idx) => {
      cat.percentage = pcts[idx] || 0;
    });
  }

  const authoritativeRemaining =
    rawBudgetSummary.remaining_budget !== undefined &&
    rawBudgetSummary.remaining_budget !== null &&
    Number.isFinite(Number(rawBudgetSummary.remaining_budget))
      ? Number(rawBudgetSummary.remaining_budget)
      : fallbackTotalBudget - totalEstimated;

  const authoritativePerPerson =
    rawBudgetSummary.per_person_estimated !== undefined &&
    rawBudgetSummary.per_person_estimated !== null &&
    Number.isFinite(Number(rawBudgetSummary.per_person_estimated))
      ? Math.round(Number(rawBudgetSummary.per_person_estimated))
      : trip.num_people > 0
        ? Math.round(totalEstimated / trip.num_people)
        : 0;

  trip.budget_summary = {
    ...rawBudgetSummary,
    currency: rawBudgetSummary.currency || 'VND',
    total_budget: fallbackTotalBudget,
    total_estimated: totalEstimated,
    remaining_budget: authoritativeRemaining,
    per_person_estimated: authoritativePerPerson,
    has_partial_category_breakdown: hasPartialCategoryBreakdown,
    categories
  };

  if (trip.budget_reserves === undefined && rawBudgetSummary.budget_reserves !== undefined) {
    trip.budget_reserves = rawBudgetSummary.budget_reserves;
  }

  return trip;
}

function recalculateTripBudget(updatedTrip, previousTrip = null) {
  const normalized = normalizeTripData(updatedTrip);
  const prevDays = Array.isArray(previousTrip?.days) ? previousTrip.days : null;

  if (prevDays) {
    const prevByCat = sumItemCostsByBudgetKey(prevDays);
    const nextByCat = sumItemCostsByBudgetKey(normalized.days);

    let totalEst = 0;
    normalized.budget_summary.categories = normalized.budget_summary.categories.map((cat) => {
      const delta = (nextByCat[cat.key] || 0) - (prevByCat[cat.key] || 0);
      const nextEst = Math.max(0, Math.round((Number(cat.estimated) || 0) + delta));
      totalEst += nextEst;
      return {
        ...cat,
        estimated: nextEst
      };
    });

    let pctAcc = 0;
    normalized.budget_summary.categories = normalized.budget_summary.categories.map((cat, idx, arr) => {
      if (idx === arr.length - 1) {
        return { ...cat, percentage: Math.max(0, 100 - pctAcc) };
      }
      const pct = totalEst > 0 ? Math.round((cat.estimated / totalEst) * 100) : cat.percentage;
      pctAcc += pct;
      return { ...cat, percentage: pct };
    });

    normalized.budget_summary.total_estimated = totalEst;
    normalized.budget_summary.remaining_budget = normalized.budget_summary.total_budget - totalEst;
    normalized.budget_summary.per_person_estimated = Math.round(totalEst / normalized.num_people);
  }

  return normalized;
}

function sanitizeManualEditDays(updatedDays = []) {
  return updatedDays.map((day, dIdx) => ({
    day_number: Number(day?.day_number) || dIdx + 1,
    items: (Array.isArray(day?.items) ? day.items : []).map((it) => {
      const payloadItem = {
        place_id: String(it?.place_id || '').trim(),
        start_time: String(it?.start_time || '09:00').trim().slice(0, 5),
        end_time: String(it?.end_time || '11:00').trim().slice(0, 5),
        ai_reason: String(it?.ai_reason || it?.cultural_note || 'Điểm đến do người dùng chọn.').trim().slice(0, 500) || 'Điểm đến do người dùng chọn.'
      };
      if (it?.item_id && String(it.item_id).trim()) {
        payloadItem.item_id = String(it.item_id).trim();
      }
      return payloadItem;
    })
  }));
}

function buildHistorySummaryFromTrip(trip) {
  const normalized = normalizeTripData(trip);
  const placesCount = (normalized.days || []).reduce((acc, d) => acc + (Array.isArray(d?.items) ? d.items.length : 0), 0);
  return {
    trip_id: normalized.trip_id,
    status: normalized.status,
    title: normalized.title,
    destination: normalized.destination,
    cover_image_url: normalized.cover_image_url,
    start_date: normalized.start_date,
    end_date: normalized.end_date,
    num_people: normalized.num_people,
    match_score: normalized.match_score ?? null,
    total_budget: normalized.budget_summary?.total_budget || 0,
    total_estimated: normalized.budget_summary?.total_estimated || 0,
    days_count: normalized.days?.length || 1,
    places_count: placesCount || undefined,
    applied_at: normalized.applied_at || null
  };
}

function simulateDelay(ms = 1200) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

const inFlightTripMutations = new Set();

function normalizeCityToken(raw) {
  return String(raw || '')
    .split(',')[0]
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .replace(/\b(?:tp\.?|thanh pho|tinh)\b/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function isRepeatableAccommodationPlace(place) {
  const cat = String(place?.category || place?.source_category || '').toLowerCase();
  return /accommodation|hotel|homestay|lưu trú|luu tru|khách sạn|khach san|resort|villa|bungalow|hostel/.test(cat);
}

export function isTripItemProtected(item) {
  if (!item || typeof item !== 'object') return false;
  if (item.is_protected === true || item.has_expense === true || item.user_checked_in === true) return true;
  if (Number(item.checked_in_count) > 0) return true;
  const st = String(item.status || '').trim().toUpperCase();
  return Boolean(st && st !== 'PENDING');
}

export function isTripStatusEditable(trip) {
  if (!trip || typeof trip !== 'object') return false;
  const st = String(trip.status || 'ACTIVE').trim().toUpperCase();
  return st === 'ACTIVE' || st === 'DRAFT';
}

export const tripsService = {
  normalizeTrip(tripData) {
    return normalizeTripData(tripData);
  },

  recalculateTripBudget(updatedTrip, previousTrip = null) {
    return recalculateTripBudget(updatedTrip, previousTrip);
  },

  syncTripIntoHistory(tripData) {
    if (!tripData || !tripData.trip_id) return;
    const summary = buildHistorySummaryFromTrip(tripData);
    const history = this.getTripsHistory();
    const idx = history.findIndex((t) => t.trip_id === summary.trip_id);
    if (idx >= 0) {
      history[idx] = { ...history[idx], ...summary };
    } else {
      history.unshift(summary);
    }
    this.saveTripsHistory(history);
  },

  saveDraftTrip(tripData) {
    const normalized = tripData ? normalizeTripData(tripData) : tripData;
    safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CURRENT_DRAFT, normalized);
    safeWriteJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.CURRENT_DRAFT, normalized);
    return normalized;
  },

  getCurrentDraftTrip() {
    return (
      safeReadJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.CURRENT_DRAFT) ||
      safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CURRENT_DRAFT)
    );
  },

  clearDraftTrip() {
    safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CURRENT_DRAFT, null);
    safeWriteJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.CURRENT_DRAFT, null);
  },

  saveActiveTrip(tripData) {
    const normalized = tripData ? normalizeTripData(tripData) : tripData;
    if (normalized && typeof localStorage !== 'undefined') {
      try {
        localStorage.removeItem('tripwise_trips_empty');
      } catch {
        // Ignore storage error
      }
    }
    safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP, normalized);
    safeWriteJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP, normalized);
    return normalized;
  },

  getActiveTrip() {
    const trip =
      safeReadJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP) ||
      safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP);
    if (
      isMockApiEnabled() &&
      trip &&
      trip.trip_id === 'trip_dalat_20261212_01' &&
      (trip.title === 'Đà Lạt Di Sản, Cà Phê Chill & Hoàng Hôn 3N2Đ' || trip.title === 'Đà Lạt Săn Mây & Cà Phê Chill 3N2Đ')
    ) {
      const migrated = deepClone(MOCK_APPLIED_TRIP_ACTIVE);
      this.saveActiveTrip(migrated);
      return migrated;
    }
    return trip;
  },

  clearActiveTrip() {
    safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP, null);
    safeWriteJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP, null);
  },

  getTripsHistory() {
    const normalizeSummaryList = (arr) =>
      (Array.isArray(arr) ? arr : []).map((item) =>
        item && typeof item === 'object'
          ? {
              ...item,
              cover_image_url: resolvePlaceImageUrl(item.cover_image_url, item.title || item.destination, item.destination)
            }
          : item
      );

    const cached = safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.TRIPS_HISTORY);
    if (!isMockApiEnabled()) {
      return normalizeSummaryList(cached);
    }

    const isExplicitlyEmpty = (() => {
      try {
        return typeof localStorage !== 'undefined' && localStorage.getItem('tripwise_trips_empty') === 'true';
      } catch {
        return false;
      }
    })();

    if (Array.isArray(cached)) {
      if (cached.length === 0) return [];
      const hasLegacySeed = cached.some(
        (item) => item?.trip_id === 'trip_hoian_20270118_02' || item?.trip_id === 'trip_ninhbinh_20261010_03'
      );
      if (!hasLegacySeed) return normalizeSummaryList(cached);
      const fresh = deepClone(MOCK_TRIPS_LIST.items);
      this.saveTripsHistory(fresh);
      return normalizeSummaryList(fresh);
    }
    if (isExplicitlyEmpty) return [];
    return normalizeSummaryList(deepClone(MOCK_TRIPS_LIST.items));
  },

  saveTripsHistory(items) {
    if (!Array.isArray(items)) return;
    safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.TRIPS_HISTORY, items);
  },

  /**
   * Tạo đề xuất lịch trình AI (POST /api/v1/trips/generate)
   * @param {object} payload - Chuẩn schema docs/api-contract-frontend.md
   * @param {object} options - { mockDelayMs }
   */
  async generateTripPlan(payload, options = {}) {
    const originCity = String(payload.origin_city || payload.origin || '').trim();
    const originAddress = String(payload.origin_address || '').trim();
    const transportMode = String(payload.transport_mode || '').trim();
    const stayObj = payload.stay && typeof payload.stay === 'object' ? payload.stay : null;
    const rawStayType = String(stayObj?.type || payload.stay_type || '').trim();
    const noStayRequested = rawStayType === 'Không cần lưu trú' || payload.accommodation_required === false;
    const stayRoomsRaw = parseInt(stayObj?.rooms ?? payload.stay_rooms, 10);
    const stayRooms = Number.isInteger(stayRoomsRaw) && stayRoomsRaw >= 1 ? stayRoomsRaw : null;

    // Build strict CreateTripRequest payload for Backend (extra='forbid')
    const mappedTransportMode = mapTransportModeToBackend(transportMode);
    const mappedAccomType = noStayRequested ? null : mapAccommodationTypeToBackend(rawStayType);
    const depTimeStr = String(payload.departure_time || '').trim();
    const validDepTime = /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(depTimeStr) ? depTimeStr : null;
    const retTimeStr = String(payload.return_time || '').trim();
    const validRetTime = /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(retTimeStr) ? retTimeStr : null;

    const logisticsPrefs = {
      ...(originAddress ? { departure_point: originAddress.slice(0, 255) } : {}),
      ...(mappedTransportMode ? { preferred_transport_mode: mappedTransportMode } : {}),
      ...(validDepTime ? { preferred_departure_time: validDepTime } : {}),
      ...(validRetTime ? { preferred_return_time: validRetTime } : {}),
      ...(mappedAccomType ? { preferred_accommodation_type: mappedAccomType } : {}),
      ...(!noStayRequested && stayRooms ? { preferred_room_count: stayRooms } : {}),
      auto_recommend_transport: payload.auto_recommend_transport !== false,
      auto_recommend_accommodation: noStayRequested ? false : payload.auto_recommend_accommodation !== false
    };

    const hasLogisticsPrefs =
      Boolean(originAddress || mappedTransportMode || validDepTime || validRetTime || mappedAccomType || stayRooms || noStayRequested) ||
      Boolean(payload.logistics_preferences);

    const sanitizedReserves =
      payload.budget_reserves !== undefined && payload.budget_reserves !== null
        ? sanitizeBudgetReservesInput(payload.budget_reserves)
        : undefined;

    const backendPayload = {
      destination: String(payload.destination || '').trim(),
      start_date: payload.start_date,
      end_date: payload.end_date,
      budget: Math.round(Number(payload.budget)),
      num_people: parseInt(payload.num_people, 10),
      ...(payload.title && String(payload.title).trim() ? { title: String(payload.title).trim().slice(0, 200) } : {}),
      ...(originCity ? { origin_city: originCity } : {}),
      ...(noStayRequested ? { accommodation_required: false } : {}),
      ...(payload.logistics_preferences && typeof payload.logistics_preferences === 'object'
        ? { logistics_preferences: payload.logistics_preferences }
        : hasLogisticsPrefs
          ? { logistics_preferences: logisticsPrefs }
          : {}),
      ...(Array.isArray(payload.transportation) && payload.transportation.length > 0
        ? { transportation: payload.transportation }
        : {}),
      ...(Array.isArray(payload.accommodations) && payload.accommodations.length > 0
        ? { accommodations: payload.accommodations }
        : {}),
      ...(Array.isArray(payload.fixed_events) && payload.fixed_events.length > 0
        ? { fixed_events: payload.fixed_events }
        : {}),
      ...(Array.isArray(payload.transport_only_days)
        ? { transport_only_days: payload.transport_only_days }
        : {}),
      ...(sanitizedReserves ? { budget_reserves: sanitizedReserves } : {}),
      travel_style: Array.isArray(payload.travel_style) ? payload.travel_style.filter(Boolean).slice(0, 20) : [],
      preferences: Array.isArray(payload.preferences) ? payload.preferences.filter(Boolean).slice(0, 20) : [],
      notes: String(payload.notes || '').trim().slice(0, 4000)
    };

    let tripDraft;

    if (isMockApiEnabled()) {
      const delay = typeof options.mockDelayMs === 'number' ? options.mockDelayMs : 1200;
      await simulateDelay(delay);
      tripDraft = hydrateMockDraftFromPayload({
        ...backendPayload,
        origin_address: originAddress,
        transport_mode: transportMode,
        departure_time: payload.departure_time,
        stay: stayObj,
        title: payload.title,
        adults: payload.adults,
        children: payload.children,
        budget_per_person: payload.budget_per_person,
        stay_type: stayObj?.type || payload.stay_type,
        stay_rooms: stayObj?.rooms || payload.stay_rooms
      });
      if (sanitizedReserves) {
        tripDraft.budget_reserves = {
          version: 1,
          currency: 'VND',
          ...sanitizedReserves,
          non_contingency_reserves_vnd: sanitizedReserves.meals_vnd + sanitizedReserves.local_transport_vnd,
          total_reserves_vnd:
            sanitizedReserves.meals_vnd + sanitizedReserves.local_transport_vnd + sanitizedReserves.contingency_vnd,
          meal_accounting_mode: sanitizedReserves.meals_includes_itinerary_food ? 'ENVELOPE_MAX' : 'ADDITIVE'
        };
      }
    } else {
      const remote = await apiRequest('/api/v1/trips/generate', {
        method: 'POST',
        body: backendPayload,
        timeoutMs: AI_TIMEOUT_MS
      });
      tripDraft = normalizeTripData({
        ...remote,
        origin_city: remote?.origin_city ?? originCity
      });
    }

    tripDraft = this.saveDraftTrip(tripDraft);

    // Đồng bộ thêm key cũ cho proposal.html nếu cần
    safeWriteJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.LEGACY_ACTIVE_PLAN, {
      trip_id: tripDraft.trip_id,
      name: tripDraft.title,
      destination: tripDraft.destination,
      dates: `${tripDraft.start_date} - ${tripDraft.end_date}`,
      adults: payload.adults ?? tripDraft.num_people,
      children: payload.children ?? 0,
      budgetPerPerson: Number(payload.budget_per_person || tripDraft.budget_summary.per_person_estimated).toLocaleString('vi-VN'),
      budgetRaw: String(tripDraft.budget_summary.total_budget),
      tags: tripDraft.travel_style
    });

    return tripDraft;
  },

  /**
   * Tạo lại kế hoạch theo phản hồi chê (POST /api/v1/trips/{trip_id}/replan-feedback)
   * Tuân thủ nghiêm ngặt FrontendFeedback(extra='forbid'): chỉ gửi selected_reasons, custom_feedback, rejected_item_ids.
   */
  async replanTripWithFeedback(tripId, feedbackPayload, options = {}) {
    const selectedCategories = Array.isArray(feedbackPayload.categories)
      ? feedbackPayload.categories.map((c) => String(c || '').trim()).filter(Boolean)
      : [];
    const primaryCategory = String(feedbackPayload.category || '').trim();
    const rawReasons = Array.isArray(feedbackPayload.selected_reasons)
      ? feedbackPayload.selected_reasons.map((r) => String(r || '').trim()).filter(Boolean)
      : [];
    const categoryTags = Array.from(new Set([...selectedCategories, ...(primaryCategory ? [primaryCategory] : [])]));
    const mergedReasons = Array.from(new Set([...rawReasons, ...categoryTags])).slice(0, 20);

    const body = {
      selected_reasons: mergedReasons,
      custom_feedback: String(feedbackPayload.custom_feedback || '').trim().slice(0, 4000),
      rejected_item_ids: Array.isArray(feedbackPayload.rejected_item_ids)
        ? Array.from(new Set(feedbackPayload.rejected_item_ids.map((id) => String(id || '').trim()).filter(Boolean))).slice(0, 100)
        : []
    };

    if (body.selected_reasons.length === 0 && !body.custom_feedback && body.rejected_item_ids.length === 0) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Vui lòng chọn ít nhất một lý do, phản hồi hoặc điểm cần thay thế.'
      });
    }

    const matchingCached = [this.getActiveTrip(), this.getCurrentDraftTrip()].find(
      (t) => t && tripId && t.trip_id === tripId
    );
    if (matchingCached && String(matchingCached.status || '').toUpperCase() === 'ACTIVE') {
      throw new ApiError({
        status: 409,
        code: 'ACTIVE_TRIP_REPLAN_FORBIDDEN',
        message: 'Lịch trình đã áp dụng không thể tạo lại toàn bộ như bản nháp. Vui lòng dùng xem trước đổi điểm hoặc chỉnh sửa thủ công.'
      });
    }

    let updatedDraft;
    if (isMockApiEnabled()) {
      const delay = typeof options.mockDelayMs === 'number' ? options.mockDelayMs : 1200;
      await simulateDelay(delay);
      const current = this.getCurrentDraftTrip();
      updatedDraft = deepClone(MOCK_REPLANNED_TRIP_DRAFT);
      if (current) {
        updatedDraft.trip_id = current.trip_id || tripId;
        updatedDraft.revision = (current.revision || 1) + 1;
        if (current.title) {
          updatedDraft.title = current.title;
        }
        updatedDraft.destination = current.destination;
        updatedDraft.start_date = current.start_date;
        updatedDraft.end_date = current.end_date;
        updatedDraft.num_people = current.num_people;
        updatedDraft.adults = current.adults ?? current.num_people;
        updatedDraft.children = current.children ?? 0;
        updatedDraft.cover_image_url = current.cover_image_url || pickCoverImage(current.destination);
        updatedDraft.budget_summary = buildScaledBudgetSummary(
          current.budget_summary?.total_budget || updatedDraft.budget_summary.total_budget,
          current.num_people,
          updatedDraft.budget_summary
        );

        // Đồng bộ ngày thực tế của current draft sang bản replan
        const dayCount = computeDayCount(updatedDraft.start_date, updatedDraft.end_date);
        const tplDays = updatedDraft.days;
        const rebuiltDays = [];
        for (let i = 0; i < dayCount; i++) {
          const tpl = deepClone(tplDays[i % tplDays.length]);
          tpl.day_number = i + 1;
          tpl.date = addDaysIso(updatedDraft.start_date, i);
          rebuiltDays.push(tpl);
        }
        updatedDraft.days = rebuiltDays;
      }

      if (body.selected_reasons.length > 0) {
        updatedDraft.replan_summary = `AI đã tối ưu lại lịch trình theo phản hồi (${body.selected_reasons.join(', ')}): thay điểm đông đúc bằng Ga Đà Lạt, Bảo tàng Lâm Đồng và Tiệm Cà Phê Túi Mơ To yên tĩnh hơn.`;
      }
      updatedDraft.last_feedback = body;
    } else {
      const remoteReplan = await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}/replan-feedback`, {
        method: 'POST',
        body,
        timeoutMs: AI_TIMEOUT_MS
      });
      updatedDraft = normalizeTripData(remoteReplan);
    }

    updatedDraft = this.saveDraftTrip(updatedDraft);
    return updatedDraft;
  },

  /**
   * Xem trước phương án thay thế 1 điểm (read-only, KHÔNG tự ghi DB — ReplanFeedbackRequest)
   */
  async previewReplanStop(tripId, { plan, day_number, stop_index, rejected_place_id, feedback_reason, verify_place_id } = {}) {
    if (!tripId) {
      throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy chuyến đi.' });
    }
    return apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}/replan-feedback`, {
      method: 'POST',
      body: {
        plan,
        day_number: Number(day_number),
        stop_index: Number(stop_index),
        rejected_place_id: String(rejected_place_id || '').trim(),
        ...(verify_place_id ? { verify_place_id } : {}),
        feedback_reason: String(feedback_reason || '').trim().slice(0, 500)
      },
      timeoutMs: AI_TIMEOUT_MS
    });
  },

  /**
   * Áp dụng lịch trình chính thức (POST /api/v1/trips/{trip_id}/apply)
   */
  async applyTripPlan(tripId, options = {}) {
    const current = this.getCurrentDraftTrip() || this.getActiveTrip();
    const expectedRevision =
      Number.isInteger(options?.expected_revision) && options.expected_revision >= 1
        ? options.expected_revision
        : current && current.trip_id === tripId && Number.isInteger(current.revision) && current.revision >= 1
          ? current.revision
          : undefined;

    let activeTrip;
    if (isMockApiEnabled()) {
      await simulateDelay(450);
      const mockCurrent = this.getCurrentDraftTrip() || deepClone(MOCK_APPLIED_TRIP_ACTIVE);
      const currentUser = getCurrentUser();
      const ownerMember = currentUser
        ? {
            user_id: currentUser.user_id || currentUser.id || 'usr_01JTRIPWISE001',
            full_name: currentUser.full_name || currentUser.name || 'Linh Nguyễn',
            avatar_url: currentUser.avatar_url || '../../images/avatars/avatar.png',
            role: 'OWNER'
          }
        : null;
      const baseMembers = Array.isArray(mockCurrent.members) && mockCurrent.members.length > 0
        ? mockCurrent.members
        : ownerMember
          ? [ownerMember]
          : [];
      activeTrip = normalizeTripData({
        ...mockCurrent,
        trip_id: tripId || mockCurrent.trip_id,
        status: 'ACTIVE',
        members: baseMembers,
        applied_at: new Date().toISOString()
      });
    } else {
      const applyBody = expectedRevision ? { expected_revision: expectedRevision } : {};
      const remoteApplied = await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}/apply`, {
        method: 'POST',
        body: applyBody
      });
      activeTrip = normalizeTripData(remoteApplied);
    }

    activeTrip = this.saveActiveTrip(activeTrip);
    this.syncTripIntoHistory(activeTrip);
    return activeTrip;
  },

  /**
   * Lấy chi tiết 1 chuyến đi (GET /api/v1/trips/{trip_id})
   * Trong Real API Mode: luôn tải đúng trip_id từ Backend và chỉ cập nhật đúng ngăn cache theo status.
   */
  async getTripDetail(tripId = '', options = {}) {
    const cleanTripId = String(tripId || '').trim();
    const preferDraft = options?.preferDraft !== false;
    const draft = this.getCurrentDraftTrip();
    const active = this.getActiveTrip();

    if (!isMockApiEnabled()) {
      const targetId =
        cleanTripId ||
        (preferDraft ? draft?.trip_id || active?.trip_id : active?.trip_id || draft?.trip_id) ||
        '';
      if (targetId) {
        const remoteTrip = normalizeTripData(
          await apiRequest(`/api/v1/trips/${encodeURIComponent(targetId)}`, { method: 'GET', dedupe: false })
        );
        if (cleanTripId && remoteTrip?.trip_id && remoteTrip.trip_id !== cleanTripId) {
          throw new ApiError({
            status: 409,
            code: 'TRIP_ID_MISMATCH',
            message: 'Dữ liệu chuyến đi trả về không khớp mã chuyến đi đang thao tác.'
          });
        }
        if (remoteTrip?.status === 'DRAFT') {
          this.saveDraftTrip(remoteTrip);
        } else if (remoteTrip?.status === 'ACTIVE') {
          this.saveActiveTrip(remoteTrip);
          this.syncTripIntoHistory(remoteTrip);
        } else if (remoteTrip) {
          this.syncTripIntoHistory(remoteTrip);
        }
        return { trip: remoteTrip, isDemoFallback: false };
      }
      return { trip: null, isDemoFallback: false };
    }

    if (cleanTripId) {
      if (draft && draft.trip_id === cleanTripId) {
        return { trip: draft, isDemoFallback: false };
      }
      if (active && active.trip_id === cleanTripId) {
        return { trip: active, isDemoFallback: false };
      }
      if (MOCK_GENERATED_TRIP_DRAFT.trip_id === cleanTripId) {
        const seededDraft = deepClone(MOCK_GENERATED_TRIP_DRAFT);
        this.saveDraftTrip(seededDraft);
        return { trip: seededDraft, isDemoFallback: false };
      }
      if (MOCK_APPLIED_TRIP_ACTIVE.trip_id === cleanTripId) {
        const seededActive = deepClone(MOCK_APPLIED_TRIP_ACTIVE);
        this.saveActiveTrip(seededActive);
        return { trip: seededActive, isDemoFallback: false };
      }
      const historyMatch = this.getTripsHistory().find((h) => h.trip_id === cleanTripId);
      if (historyMatch) {
        const hydrated = hydrateMockDraftFromPayload({
          title: historyMatch.title,
          destination: historyMatch.destination,
          start_date: historyMatch.start_date,
          end_date: historyMatch.end_date,
          budget: historyMatch.total_budget || 6000000,
          num_people: historyMatch.num_people || 2
        });
        hydrated.trip_id = historyMatch.trip_id;
        hydrated.status = historyMatch.status || 'ACTIVE';
        return { trip: hydrated, isDemoFallback: false };
      }
      throw new ApiError({
        status: 404,
        code: 'NOT_FOUND',
        message: 'Không tìm thấy chuyến đi cần thao tác.'
      });
    }

    if (preferDraft && draft) {
      return { trip: draft, isDemoFallback: false };
    }
    if (active) {
      return { trip: active, isDemoFallback: false };
    }
    if (draft) {
      return { trip: draft, isDemoFallback: false };
    }

    const fallbackDraft = deepClone(MOCK_GENERATED_TRIP_DRAFT);
    this.saveDraftTrip(fallbackDraft);
    return { trip: fallbackDraft, isDemoFallback: true };
  },

  /**
   * Lấy lịch trình theo tripId tường minh (DRAFT hoặc ACTIVE) hoặc chuyến ACTIVE hiện tại khi không có tripId.
   * Tuyệt đối KHÔNG trả về chuyến đi khác khi caller truyền tripId cụ thể, và KHÔNG lấy mock data trong Real API Mode.
   */
  async getActiveTripOrById(tripId = '', options = {}) {
    const cleanTripId = String(tripId || '').trim();
    const preferDraft = Boolean(options?.preferDraft);
    const isExplicitlyEmpty = (() => {
      try {
        if (typeof localStorage === 'undefined') return false;
        const flag = localStorage.getItem('tripwise_trips_empty');
        const rawActive = localStorage.getItem(TRIP_STORAGE_KEYS.ACTIVE_TRIP);
        return flag === 'true' || rawActive === 'null' || rawActive === '{}';
      } catch {
        return false;
      }
    })();

    const active = this.getActiveTrip();
    const draft = this.getCurrentDraftTrip();

    if (!isMockApiEnabled()) {
      const targetId =
        cleanTripId ||
        (preferDraft ? draft?.trip_id || active?.trip_id : active?.trip_id || '') ||
        '';
      if (targetId) {
        const remoteTrip = normalizeTripData(
          await apiRequest(`/api/v1/trips/${encodeURIComponent(targetId)}`, { method: 'GET', dedupe: false })
        );
        if (cleanTripId && remoteTrip?.trip_id && remoteTrip.trip_id !== cleanTripId) {
          throw new ApiError({
            status: 409,
            code: 'TRIP_ID_MISMATCH',
            message: 'Dữ liệu chuyến đi trả về không khớp mã chuyến đi yêu cầu.'
          });
        }
        if (remoteTrip?.status === 'DRAFT') {
          this.saveDraftTrip(remoteTrip);
        } else if (remoteTrip?.status === 'ACTIVE') {
          this.saveActiveTrip(remoteTrip);
          this.syncTripIntoHistory(remoteTrip);
        } else if (remoteTrip) {
          this.syncTripIntoHistory(remoteTrip);
        }
        return { trip: remoteTrip, isDemoFallback: false };
      }
      const listRes = await apiRequest('/api/v1/trips', { method: 'GET' });
      const items = Array.isArray(listRes?.items)
        ? listRes.items
        : Array.isArray(listRes?.trips)
          ? listRes.trips
          : Array.isArray(listRes)
            ? listRes
            : [];
      this.saveTripsHistory(items.map((it) => buildHistorySummaryFromTrip(it)));
      if (items.length === 0) {
        this.clearActiveTrip();
        return { trip: null, isDemoFallback: false };
      }
      const preferredSummary =
        (preferDraft
          ? items.find((it) => String(it?.status || '').toUpperCase() === 'DRAFT')
          : items.find((it) => String(it?.status || '').toUpperCase() === 'ACTIVE')) || items[0];
      const firstTripId = preferredSummary?.trip_id || preferredSummary?.id;
      if (firstTripId) {
        const detail = normalizeTripData(
          await apiRequest(`/api/v1/trips/${encodeURIComponent(firstTripId)}`, { method: 'GET' })
        );
        if (detail?.status === 'DRAFT') {
          this.saveDraftTrip(detail);
        } else if (detail?.status === 'ACTIVE') {
          this.saveActiveTrip(detail);
        }
        return { trip: detail, isDemoFallback: false };
      }
      this.clearActiveTrip();
      return { trip: null, isDemoFallback: false };
    }

    if (cleanTripId) {
      if (draft && draft.trip_id === cleanTripId) {
        return { trip: draft, isDemoFallback: false };
      }
      if (active && Object.keys(active).length > 0 && active.trip_id === cleanTripId) {
        return { trip: active, isDemoFallback: false };
      }
      const historyMatch = this.getTripsHistory().find((h) => h.trip_id === cleanTripId);
      if (historyMatch) {
        const hydrated = hydrateMockDraftFromPayload({
          title: historyMatch.title,
          destination: historyMatch.destination,
          start_date: historyMatch.start_date,
          end_date: historyMatch.end_date,
          budget: historyMatch.total_budget || 6000000,
          num_people: historyMatch.num_people || 2
        });
        hydrated.trip_id = historyMatch.trip_id;
        hydrated.status = historyMatch.status || 'ACTIVE';
        hydrated.match_score = historyMatch.match_score || hydrated.match_score;
        hydrated.cover_image_url = historyMatch.cover_image_url || hydrated.cover_image_url;
        if (hydrated.status === 'DRAFT') this.saveDraftTrip(hydrated);
        else this.saveActiveTrip(hydrated);
        return { trip: hydrated, isDemoFallback: false };
      }
      if (MOCK_APPLIED_TRIP_ACTIVE.trip_id === cleanTripId) {
        const fallbackActive = deepClone(MOCK_APPLIED_TRIP_ACTIVE);
        this.saveActiveTrip(fallbackActive);
        return { trip: fallbackActive, isDemoFallback: false };
      }
      if (MOCK_GENERATED_TRIP_DRAFT.trip_id === cleanTripId) {
        const fallbackDraft = deepClone(MOCK_GENERATED_TRIP_DRAFT);
        this.saveDraftTrip(fallbackDraft);
        return { trip: fallbackDraft, isDemoFallback: false };
      }
      throw new ApiError({
        status: 404,
        code: 'NOT_FOUND',
        message: 'Không tìm thấy chuyến đi yêu cầu.'
      });
    }

    if (preferDraft && draft && Object.keys(draft).length > 0) {
      return { trip: draft, isDemoFallback: false };
    }

    if (active && Object.keys(active).length > 0) {
      return { trip: active, isDemoFallback: false };
    }

    if (isExplicitlyEmpty) {
      return { trip: null, isDemoFallback: false };
    }

    if (draft && Object.keys(draft).length > 0) {
      return { trip: draft, isDemoFallback: false };
    }

    const fallbackActive = deepClone(MOCK_APPLIED_TRIP_ACTIVE);
    this.saveActiveTrip(fallbackActive);
    return { trip: fallbackActive, isDemoFallback: true };
  },

  async getTripById(tripId) {
    const { trip } = await this.getActiveTripOrById(tripId);
    return trip;
  },

  /**
   * Lấy danh sách chuyến đi (GET /api/v1/trips)
   */
  async listTrips(params = {}) {
    if (isMockApiEnabled()) {
      let items = this.getTripsHistory();
      if (params.status) {
        items = items.filter((t) => t.status === params.status);
      }
      return { total: items.length, items };
    }
    const qs = new URLSearchParams(params).toString();
    const res = await apiRequest(`/api/v1/trips${qs ? `?${qs}` : ''}`, { method: 'GET' });
    const rawItems = Array.isArray(res?.items) ? res.items : Array.isArray(res) ? res : [];
    const normalizedItems = rawItems.map((it) => buildHistorySummaryFromTrip(it));
    if (!params.status) {
      this.saveTripsHistory(normalizedItems);
      if (normalizedItems.length === 0) {
        this.clearActiveTrip();
      }
    }
    return {
      total: typeof res?.total === 'number' ? res.total : normalizedItems.length,
      items: normalizedItems
    };
  },

  /**
   * Đọc trạng thái Check-in GPS của 1 địa điểm (bền vững qua localStorage theo user hiện tại)
   */
  getItemCheckinState(tripId, itemId, totalMembers = 3) {
    const store = safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CHECKINS) || {};
    const user = getCurrentUser();
    const userKey = user?.user_id || user?.email || 'usr_01JTRIPWISE001';
    const recordKey = `${tripId}::${itemId}::${userKey}`;
    const saved = store[recordKey];
    const total = Math.max(1, Number(totalMembers) || 3);

    if (saved && saved.user_checked_in) {
      const count = Math.min(total, Math.max(1, Number(saved.checked_in_count) || 1));
      return {
        user_checked_in: true,
        checked_in_count: count,
        total_members: total,
        progress_label: `${count}/${total} thành viên đã đến`,
        checked_in_at: saved.checked_in_at || null,
        distance_meters: Number.isFinite(Number(saved.distance_meters)) ? Number(saved.distance_meters) : null
      };
    }

    // Chỉ seed số bạn đồng hành đã đến ở Mock Mode; ở Real API Mode bắt đầu từ 0
    const basePeers = isMockApiEnabled() ? (total >= 3 ? total - 1 : Math.max(0, total - 1)) : 0;
    return {
      user_checked_in: false,
      checked_in_count: basePeers,
      total_members: total,
      progress_label: `${basePeers}/${total} thành viên đã đến`,
      checked_in_at: null,
      distance_meters: null
    };
  },

  /**
   * GPS Check-in tại 1 điểm đến trong lịch trình (POST /api/v1/trips/{trip_id}/items/{item_id}/checkin)
   * Xác thực bán kính <= 300m và chống check-in trùng 1 tài khoản / 1 điểm.
   */
  async checkInAtPlace(tripId, itemId, coords = {}, options = {}) {
    const latitude = Number(coords.latitude);
    const longitude = Number(coords.longitude);
    const accuracy_meters = Math.round(Number(coords.accuracy_meters) || 15);

    if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Tọa độ GPS không hợp lệ. Vui lòng thử định vị lại.'
      });
    }

    const totalMembers = Math.max(1, Number(options.totalMembers) || 3);
    const currentState = this.getItemCheckinState(tripId, itemId, totalMembers);

    if (!isMockApiEnabled()) {
      const res = await apiRequest(
        `/api/v1/trips/${encodeURIComponent(tripId)}/items/${encodeURIComponent(itemId)}/checkin`,
        {
          method: 'POST',
          body: { latitude, longitude, accuracy_meters }
        }
      );

      if (res?.checked_in) {
        const store = safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CHECKINS) || {};
        const user = getCurrentUser();
        const userKey = user?.user_id || user?.id || user?.email || 'usr_01JTRIPWISE001';
        const finalCount = res.checked_in_count || currentState.checked_in_count + 1;
        const finalTotal = res.total_members || totalMembers;
        store[`${tripId}::${itemId}::${userKey}`] = {
          user_checked_in: true,
          checked_in_count: finalCount,
          total_members: finalTotal,
          checked_in_at: res.checked_in_at || new Date().toISOString(),
          distance_meters: res.distance_meters
        };
        safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CHECKINS, store);
        this.syncItemCheckinOnActiveTrip(tripId, itemId, {
          user_checked_in: true,
          checked_in_count: finalCount,
          total_members: finalTotal,
          checked_in_at: res.checked_in_at || new Date().toISOString()
        });
      }
      return res;
    }

    // Mock Mode: 1. Chống check-in trùng (HTTP 409 Conflict)
    if (currentState.user_checked_in) {
      throw new ApiError({
        status: 409,
        code: 'ALREADY_CHECKED_IN',
        message: 'Bạn đã check-in tại địa điểm này trước đó rồi.'
      });
    }

    // 2. Tìm tọa độ điểm đến trong activeTrip / draftTrip / mock
    const active = this.getActiveTrip() || this.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
    let targetItem = null;
    for (const day of active?.days || []) {
      const found = (day.items || []).find((it) => it.item_id === itemId || it.place_id === itemId);
      if (found) {
        targetItem = found;
        break;
      }
    }

    if (!targetItem || !Number.isFinite(Number(targetItem.latitude)) || !Number.isFinite(Number(targetItem.longitude))) {
      throw new ApiError({
        status: 404,
        code: 'NOT_FOUND',
        message: 'Không tìm thấy tọa độ địa điểm để xác thực Check-in GPS.'
      });
    }

    const distanceMeters = Math.round(
      calculateHaversineMeters(latitude, longitude, targetItem.latitude, targetItem.longitude)
    );

    // 3. Kiểm tra bán kính Geofencing <= 300m
    if (distanceMeters > CHECKIN_MAX_RADIUS_METERS) {
      const err = new ApiError({
        status: 400,
        code: 'CHECKIN_OUT_OF_RANGE',
        message: `Bạn đang cách ${targetItem.place_name} ${distanceMeters.toLocaleString('vi-VN')}m. Hãy di chuyển vào trong bán kính ${CHECKIN_MAX_RADIUS_METERS}m để Check-in.`,
        details: [
          { field: 'distance_meters', actual: distanceMeters, max_allowed: CHECKIN_MAX_RADIUS_METERS }
        ]
      });
      err.distance_meters = distanceMeters;
      throw err;
    }

    // 4. Hợp lệ (<= 300m): lưu trạng thái bền vững vào localStorage & cập nhật tiến độ
    const newCount = Math.min(totalMembers, currentState.checked_in_count + 1);
    const checkedInAt = new Date().toISOString();
    const progressLabel = `${newCount}/${totalMembers} thành viên đã đến`;

    const store = safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CHECKINS) || {};
    const user = getCurrentUser();
    const userKey = user?.user_id || user?.id || user?.email || 'usr_01JTRIPWISE001';
    store[`${tripId}::${itemId}::${userKey}`] = {
      user_checked_in: true,
      checked_in_count: newCount,
      total_members: totalMembers,
      checked_in_at: checkedInAt,
      distance_meters: distanceMeters
    };
    safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CHECKINS, store);
    this.syncItemCheckinOnActiveTrip(tripId, itemId, {
      user_checked_in: true,
      checked_in_count: newCount,
      total_members: totalMembers,
      checked_in_at: checkedInAt
    });

    return {
      trip_id: tripId,
      item_id: itemId,
      checked_in: true,
      checked_in_at: checkedInAt,
      distance_meters: distanceMeters,
      checked_in_count: newCount,
      total_members: totalMembers,
      progress_label: progressLabel,
      time_status: 'ON_TIME',
      schedule_adjusted: false,
      updated_items: []
    };
  },

  syncItemCheckinOnActiveTrip(tripId, itemId, state = {}) {
    const active = this.getActiveTrip();
    if (!active || (tripId && active.trip_id !== tripId)) return;
    let mutated = false;
    for (const day of active.days || []) {
      for (const item of day.items || []) {
        if (item.item_id === itemId || item.place_id === itemId) {
          item.user_checked_in = Boolean(state.user_checked_in);
          if (Number.isFinite(Number(state.checked_in_count))) item.checked_in_count = Number(state.checked_in_count);
          if (Number.isFinite(Number(state.total_members))) item.total_members = Number(state.total_members);
          if (state.checked_in_at) item.checked_in_at = state.checked_in_at;
          item.status = 'IN_PROGRESS';
          mutated = true;
          break;
        }
      }
      if (mutated) break;
    }
    if (mutated) {
      this.saveActiveTrip(active);
    }
  },

  /**
   * Lưu chỉnh sửa lịch trình thủ công (PUT /api/v1/trips/{trip_id}/manual-edit)
   */
  async updateTripManualEdit(tripId, updatedDays, options = {}) {
    if (!Array.isArray(updatedDays) || updatedDays.length === 0) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Lịch trình cần có ít nhất 1 ngày hợp lệ.'
      });
    }

    const cleanTripId = String(tripId || '').trim();
    const active =
      [this.getActiveTrip(), this.getCurrentDraftTrip()].find((t) => t && (!cleanTripId || t.trip_id === cleanTripId)) ||
      (isMockApiEnabled() && (!cleanTripId || cleanTripId === MOCK_APPLIED_TRIP_ACTIVE.trip_id)
        ? MOCK_APPLIED_TRIP_ACTIVE
        : null);
    const resolvedTripId = cleanTripId || (isMockApiEnabled() ? active?.trip_id || '' : '');
    let expectedRevision =
      Number.isInteger(options?.expected_revision) && options.expected_revision >= 1
        ? options.expected_revision
        : active && active.trip_id === resolvedTripId && Number.isInteger(active.revision) && active.revision >= 1
          ? active.revision
          : undefined;

    if (!isMockApiEnabled()) {
      if (!resolvedTripId) {
        throw new ApiError({
          status: 404,
          code: 'NOT_FOUND',
          message: 'Không tìm thấy mã chuyến đi để lưu chỉnh sửa.'
        });
      }
      const lockOwnedHere = !options?._lockHeld;
      if (lockOwnedHere) {
        if (inFlightTripMutations.has(resolvedTripId)) {
          throw new ApiError({
            status: 409,
            code: 'SAVE_IN_PROGRESS',
            message: 'Đang lưu thay đổi cho chuyến đi này. Vui lòng chờ phản hồi trước khi thao tác tiếp.'
          });
        }
        inFlightTripMutations.add(resolvedTripId);
      }

      try {
        const path = `/api/v1/trips/${encodeURIComponent(resolvedTripId)}`;
        if (!expectedRevision) {
          const fresh = await apiRequest(path, { method: 'GET', dedupe: false });
          if (Number.isInteger(fresh?.revision) && fresh.revision >= 1) {
            expectedRevision = fresh.revision;
          }
        }
        if (!expectedRevision) {
          throw new ApiError({
            status: 422,
            code: 'MISSING_REVISION',
            message: 'Không xác định được phiên bản lịch trình hiện tại (expected_revision). Vui lòng tải lại trang.'
          });
        }
        const days = sanitizeManualEditDays(updatedDays);
        const matches = (t) =>
          t?.trip_id === resolvedTripId &&
          (!expectedRevision || t.revision > expectedRevision) &&
          sameSchedule(t.days, days);
        let res;
        try {
          res = await apiRequest(path + '/manual-edit', {
            method: 'PUT',
            timeoutMs: MANUAL_EDIT_TIMEOUT_MS,
            dedupe: false,
            body: { days, expected_revision: expectedRevision }
          });
        } catch (err) {
          if (!['TIMEOUT', 'NETWORK_ERROR'].includes(err?.code)) throw err;
        }
        // A timeout can happen after COMMIT. Never resend a write automatically.
        if (!res?.saved || !matches(res.updated_trip)) {
          for (const wait of [0, 1500, 3500]) {
            if (wait) await new Promise((resolve) => setTimeout(resolve, wait));
            let stored;
            try {
              stored = await apiRequest(path, { method: 'GET', timeoutMs: 5000, dedupe: false });
            } catch (err) {
              if (!['TIMEOUT', 'NETWORK_ERROR'].includes(err?.code)) throw err;
              continue;
            }
            if (matches(stored)) {
              res = { saved: true, updated_trip: stored, recovered: true };
              break;
            }
            if (expectedRevision && stored?.revision > expectedRevision) {
              throw new ApiError({
                status: 409,
                code: 'CONCURRENT_MODIFICATION',
                message: 'Lịch đã thay đổi bởi thao tác khác. Hãy tải lại để kiểm tra trước khi chỉnh tiếp.'
              });
            }
          }
          if (!res?.saved || !matches(res.updated_trip)) {
            throw new ApiError({
              status: 408,
              code: 'SAVE_UNCONFIRMED',
              message: 'Chưa xác nhận được thay đổi sau khi quá thời gian chờ. Mở lại lịch trình để kiểm tra trước khi lưu lần nữa.'
            });
          }
        }
        if (res?.updated_trip) {
          const normalized = normalizeTripData(res.updated_trip);
          res.updated_trip = normalized;
          if (normalized.status === 'DRAFT') {
            this.saveDraftTrip(normalized);
            this.syncTripIntoHistory(normalized);
          } else {
            this.saveActiveTrip(normalized);
            this.syncTripIntoHistory(normalized);
          }
        }
        return res;
      } finally {
        if (lockOwnedHere) {
          inFlightTripMutations.delete(resolvedTripId);
        }
      }
    }

    let updatedTrip = deepClone(active);
    updatedTrip.trip_id = resolvedTripId;
    updatedTrip.days = deepClone(updatedDays);
    updatedTrip.updated_at = new Date().toISOString();
    updatedTrip = recalculateTripBudget(updatedTrip, active);

    // Kiểm tra cảnh báo khả thi đơn giản trên khung giờ vừa chỉnh
    const warnings = [];
    updatedTrip.days.forEach((day) => {
      (day.items || []).forEach((it) => {
        if (it.start_time && it.end_time && it.end_time < it.start_time) {
          warnings.push({
            warning_id: `warn_time_${day.day_number}_${it.item_id}`,
            type: 'OPENING_HOURS',
            severity: 'MEDIUM',
            day_number: day.day_number,
            item_id: it.item_id,
            title: 'Khung giờ chưa hợp lý',
            message: `${it.place_name} có giờ kết thúc (${it.end_time}) sớm hơn giờ bắt đầu (${it.start_time}).`,
            suggestion: 'Vui lòng điều chỉnh lại giờ kết thúc lớn hơn giờ bắt đầu.'
          });
        }
      });
    });

    if (warnings.length > 0) {
      updatedTrip.feasibility_warnings = warnings;
    }

    if (updatedTrip.status === 'DRAFT') {
      updatedTrip = this.saveDraftTrip(updatedTrip);
    } else {
      updatedTrip.status = 'ACTIVE';
      updatedTrip = this.saveActiveTrip(updatedTrip);
      this.syncTripIntoHistory(updatedTrip);
    }

    return {
      saved: true,
      updated_trip: updatedTrip,
      feasibility_warnings: warnings
    };
  },

  /**
   * Khám phá địa điểm & văn hóa bản địa (GET /api/v1/culture/explore)
   * Hỗ trợ phân trang đầy đủ (limit, offset, total, has_more) và chế độ Khám phá độc lập.
   */
  async fetchExplorePlaces({ destination = '', category = 'ALL', query = '', limit = 6, offset = 0 } = {}) {
    const safeLimit = Math.max(1, Math.min(100, Number(limit) || 6));
    const safeOffset = Math.max(0, Number(offset) || 0);

    if (!isMockApiEnabled()) {
      const params = new URLSearchParams();
      if (destination) params.set('destination', destination);
      if (category && category !== 'ALL') params.set('category', category);
      if (query) params.set('q', query);
      params.set('limit', String(safeLimit));
      params.set('offset', String(safeOffset));
      const qs = params.toString();
      const res = await apiRequest(`/api/v1/culture/explore?${qs}`, { method: 'GET', auth: false });
      const resolvedDest = res?.destination || destination || 'Đà Lạt';
      const places = (Array.isArray(res?.places) ? res.places : []).map((p) =>
        p && typeof p === 'object'
          ? {
              ...p,
              image_url: resolvePlaceImageUrl(p.image_url || p.cover_image_url, p.place_name || p.name, resolvedDest)
            }
          : p
      );
      const total = Number.isFinite(Number(res?.total)) ? Number(res.total) : safeOffset + places.length;
      const hasMore =
        typeof res?.has_more === 'boolean'
          ? res.has_more
          : safeOffset + places.length < total;
      return {
        destination: resolvedDest,
        total,
        limit: safeLimit,
        offset: safeOffset,
        has_more: hasMore,
        places
      };
    }

    const normalize = (str) =>
      String(str || '')
        .toLowerCase()
        .normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '')
        .replace(/đ/g, 'd')
        .trim();

    let places = deepClone(MOCK_EXPLORE_PLACES.places || []);

    if (category && category !== 'ALL') {
      const catNorm = String(category).toLowerCase();
      places = places.filter((p) => String(p.category || '').toLowerCase() === catNorm);
    }

    const qNorm = normalize(query);
    if (qNorm) {
      places = places.filter((p) => {
        const hay = normalize(`${p.place_name} ${p.address} ${p.cultural_note} ${p.category}`);
        return hay.includes(qNorm);
      });
    }

    const total = places.length;
    const sliced = places.slice(safeOffset, safeOffset + safeLimit);
    return {
      destination: destination || MOCK_EXPLORE_PLACES.destination,
      total,
      limit: safeLimit,
      offset: safeOffset,
      has_more: safeOffset + sliced.length < total,
      places: sliced
    };
  },

  /**
   * Thêm mới hoặc thay thế 1 điểm đến từ Explore/Suggestion/Rain Options vào 1 ngày trong chuyến đi
   */
  async applyPlaceToTripDay(tripId, dayNumber = 1, place = {}, replaceItemId = '', expectedRevision, options = {}) {
    const cleanTripId = String(tripId || '').trim();
    const cleanPlaceId = String(place?.place_id || '').trim();
    if (!cleanTripId || !cleanPlaceId) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Thiếu mã chuyến đi hoặc mã địa điểm hợp lệ.'
      });
    }
    const parsedDay = Number(dayNumber);
    if (!Number.isInteger(parsedDay) || parsedDay < 1) {
      throw new ApiError({
        status: 422,
        code: 'INVALID_DAY',
        message: 'Ngày được chọn không hợp lệ. Vui lòng chọn lại ngày cần chỉnh sửa.'
      });
    }
    if (inFlightTripMutations.has(cleanTripId)) {
      throw new ApiError({
        status: 409,
        code: 'SAVE_IN_PROGRESS',
        message: 'Đang lưu thay đổi cho chuyến đi này. Vui lòng chờ phản hồi trước khi nhấn tiếp.'
      });
    }

    inFlightTripMutations.add(cleanTripId);
    try {
      const { trip } = await this.getTripDetail(cleanTripId);
      if (!trip || trip.trip_id !== cleanTripId || !['ACTIVE', 'DRAFT'].includes(String(trip.status || '').toUpperCase())) {
        throw new ApiError({
          status: 409,
          code: 'TRIP_NOT_EDITABLE',
          message: 'Không tìm thấy đúng chuyến đi đang ở trạng thái có thể chỉnh sửa.'
        });
      }
      if (expectedRevision != null && trip.revision !== expectedRevision) {
        throw new ApiError({
          status: 409,
          code: 'CONCURRENT_MODIFICATION',
          message: 'Lịch đã thay đổi. Hãy tải lại trước khi áp dụng phương án.'
        });
      }
      if (place?.city && trip?.destination) {
        const placeCityNorm = normalizeCityToken(place.city);
        const tripCityNorm = normalizeCityToken(trip.destination);
        if (placeCityNorm && tripCityNorm && !placeCityNorm.includes(tripCityNorm) && !tripCityNorm.includes(placeCityNorm)) {
          throw new ApiError({
            status: 422,
            code: 'PLACE_CITY_MISMATCH',
            message: `Địa điểm "${place.place_name || cleanPlaceId}" thuộc ${place.city}, không thuộc điểm đến ${trip.destination} của chuyến đi.`
          });
        }
      }

      const days = deepClone(trip.days || []);
      const day = days.find((d) => Number(d.day_number) === parsedDay);
      if (!day) {
        throw new ApiError({
          status: 404,
          code: 'DAY_NOT_FOUND',
          message: `Ngày đã chọn (Ngày ${parsedDay}) không tồn tại trong lịch trình chuyến đi. Vui lòng chọn ngày khác.`
        });
      }
      if (
        String(day.day_type || '').toUpperCase() === 'TRANSPORT_ONLY' ||
        (Array.isArray(trip.transport_only_days) && trip.transport_only_days.includes(parsedDay))
      ) {
        throw new ApiError({
          status: 409,
          code: 'TRANSPORT_ONLY_DAY',
          message: 'Ngày đã chọn chỉ dành cho di chuyển cố định, không có khung giờ tham quan. Hãy chọn ngày khác.'
        });
      }

      day.items = Array.isArray(day.items) ? day.items : [];
      const cleanReplaceId = String(replaceItemId || '').trim();
      const idx = cleanReplaceId ? day.items.findIndex((x) => x.item_id === cleanReplaceId) : -1;
      if (cleanReplaceId && idx < 0) {
        throw new ApiError({
          status: 409,
          code: 'STALE_ITEM_ID',
          message: 'Điểm cần thay không tồn tại hoặc đã thay đổi. Hãy tải lại lịch trình.'
        });
      }

      const old = idx >= 0 ? day.items[idx] : null;
      if (old && isTripItemProtected(old)) {
        throw new ApiError({
          status: 409,
          code: 'PROTECTED_ITEM',
          message: 'Không thể thay thế điểm đã check-in, đã hoàn thành hoặc đã ghi nhận chi phí.'
        });
      }

      if (day.items.some((x, i) => i !== idx && x.place_id === cleanPlaceId)) {
        throw new ApiError({
          status: 409,
          code: 'DUPLICATE_PLACE',
          message: 'Địa điểm này đã có trong ngày bạn chọn.'
        });
      }
      if (!isRepeatableAccommodationPlace(place)) {
        const existsOtherDay = days.some(
          (d) =>
            Number(d.day_number) !== parsedDay &&
            Array.isArray(d.items) &&
            d.items.some((x) => x.place_id === cleanPlaceId)
        );
        if (existsOtherDay) {
          throw new ApiError({
            status: 409,
            code: 'DUPLICATE_PLACE',
            message: 'Địa điểm này đã có ở một ngày khác trong lịch trình chuyến đi.'
          });
        }
      }

      const customSlot =
        options?.customSlot && options.customSlot.start_time && options.customSlot.end_time
          ? {
              start_time: String(options.customSlot.start_time).slice(0, 5),
              end_time: String(options.customSlot.end_time).slice(0, 5)
            }
          : null;

      const slot = old
        ? {
            item_id: old.item_id,
            start_time: customSlot ? customSlot.start_time : old.start_time,
            end_time: customSlot ? customSlot.end_time : old.end_time
          }
        : customSlot || freeSlot(day, place, trip);

      const hasKnownCost =
        place.estimated_cost !== null &&
        place.estimated_cost !== undefined &&
        place.estimated_cost !== '' &&
        Number.isFinite(Number(place.estimated_cost));
      const hasLat = place.latitude !== null && place.latitude !== undefined && Number.isFinite(Number(place.latitude));
      const hasLng = place.longitude !== null && place.longitude !== undefined && Number.isFinite(Number(place.longitude));

      const item = {
        ...place,
        place_id: cleanPlaceId,
        place_name: place.place_name || place.name || cleanPlaceId,
        estimated_cost: hasKnownCost ? Number(place.estimated_cost) : null,
        latitude: hasLat ? Number(place.latitude) : null,
        longitude: hasLng ? Number(place.longitude) : null,
        ...slot,
        ai_reason: place.ai_reason || place.cultural_note || 'Điểm đến do bạn chọn.'
      };

      if (old) {
        day.items[idx] = item;
        if (customSlot) {
          day.items.sort((a, b) => String(a.start_time).localeCompare(String(b.start_time)));
        }
      } else {
        if (isMockApiEnabled()) item.item_id = `item_${Date.now()}`;
        else delete item.item_id;
        day.items.push(item);
        day.items.sort((a, b) => String(a.start_time).localeCompare(String(b.start_time)));
      }

      const res = await this.updateTripManualEdit(cleanTripId, days, {
        expected_revision: trip.revision,
        _lockHeld: true
      });
      const savedDay = res?.updated_trip?.days?.find((d) => Number(d.day_number) === parsedDay);
      const confirmedItem =
        savedDay?.items?.find(
          (it) =>
            it.place_id === cleanPlaceId &&
            String(it.start_time || '').slice(0, 5) === String(slot.start_time || '').slice(0, 5)
        ) || savedDay?.items?.find((it) => it.place_id === cleanPlaceId);
      if (confirmedItem) {
        res.confirmed_item = confirmedItem;
        res.confirmation_message = old
          ? `Đã thay bằng ${confirmedItem.place_name} vào ngày ${parsedDay}, từ ${confirmedItem.start_time} đến ${confirmedItem.end_time}.`
          : `Đã thêm ${confirmedItem.place_name} vào ngày ${parsedDay}, từ ${confirmedItem.start_time} đến ${confirmedItem.end_time}.`;
      }
      return res;
    } finally {
      inFlightTripMutations.delete(cleanTripId);
    }
  },

  /**
   * Đọc tiến độ Check-in thật từ server (GET /api/v1/trips/{trip_id}/items/{item_id}/checkin)
   */
  async fetchItemCheckinProgress(tripId, itemId) {
    if (!tripId || !itemId) return null;
    if (isMockApiEnabled()) {
      return this.getItemCheckinState(tripId, itemId);
    }
    const res = await apiRequest(
      `/api/v1/trips/${encodeURIComponent(tripId)}/items/${encodeURIComponent(itemId)}/checkin`,
      { method: 'GET' }
    );
    if (res && typeof res === 'object') {
      const store = safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CHECKINS) || {};
      const user = getCurrentUser();
      const userKey = user?.user_id || user?.id || user?.email || 'anon';
      store[`${tripId}::${itemId}::${userKey}`] = {
        user_checked_in: Boolean(res.user_checked_in),
        checked_in_count: Number(res.checked_in_count) || 0,
        total_members: Math.max(1, Number(res.total_members) || 1),
        checked_in_at: res.checked_in_at || null
      };
      safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CHECKINS, store);
    }
    return res;
  },

  /**
   * Áp dụng các mốc giờ đã tự động dời lịch từ response check-in (schedule_adjusted: true, updated_items)
   */
  applyCheckinScheduleAdjustments(trip, updatedItems = []) {
    if (!trip || !Array.isArray(updatedItems) || updatedItems.length === 0) return trip;
    const updatedTrip = deepClone(trip);
    const byId = new Map(updatedItems.map((u) => [String(u.item_id), u]));
    let mutated = false;

    for (const day of updatedTrip.days || []) {
      for (const item of day.items || []) {
        const adj = byId.get(String(item.item_id));
        if (adj) {
          if (adj.start_time) item.start_time = adj.start_time;
          if (adj.end_time) item.end_time = adj.end_time;
          mutated = true;
        }
      }
    }

    if (mutated) {
      return this.saveActiveTrip(updatedTrip);
    }
    return trip;
  },

  /**
   * Đọc thông tin hành trình / phương tiện / lưu trú / dự trù ngân sách (GET /api/v1/trips/{trip_id}/logistics)
   */
  async fetchTripLogistics(tripId, { preferredAccommodationType = '' } = {}) {
    const active = [this.getActiveTrip(), this.getCurrentDraftTrip()].find((t) => t && (!tripId || t.trip_id === tripId));
    const resolvedTripId = tripId || active?.trip_id || '';
    if (!resolvedTripId) {
      throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy chuyến đi.' });
    }
    if (isMockApiEnabled()) {
      return {
        trip_id: resolvedTripId,
        revision: active?.revision || 1,
        origin_city: active?.origin_city || null,
        transportation: active?.logistics?.transportation || [],
        accommodations: active?.logistics?.accommodations || [],
        bookings: active?.bookings || [],
        budget_reserves: active?.budget_reserves || null,
        budget_summary: active?.budget_summary || null
      };
    }
    const qs = preferredAccommodationType
      ? `?preferred_accommodation_type=${encodeURIComponent(preferredAccommodationType)}`
      : '';
    return apiRequest(`/api/v1/trips/${encodeURIComponent(resolvedTripId)}/logistics${qs}`, {
      method: 'GET'
    });
  },

  /**
   * Cập nhật thông tin di chuyển, lưu trú và tùy chọn dự trù ngân sách (PUT /api/v1/trips/{trip_id}/logistics)
   */
  async updateTripLogistics(tripId, payload = {}) {
    const active = [this.getActiveTrip(), this.getCurrentDraftTrip()].find((t) => t && (!tripId || t.trip_id === tripId));
    const resolvedTripId = tripId || active?.trip_id || '';
    if (!resolvedTripId) {
      throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy chuyến đi để cập nhật logistics.' });
    }
    const expectedRevision =
      Number.isInteger(payload?.expected_revision) && payload.expected_revision >= 1
        ? payload.expected_revision
        : active && active.trip_id === resolvedTripId && Number.isInteger(active.revision) && active.revision >= 1
          ? active.revision
          : undefined;

    const body = {
      ...(payload.origin_city !== undefined ? { origin_city: payload.origin_city } : {}),
      ...(Array.isArray(payload.transportation) ? { transportation: payload.transportation } : {}),
      ...(Array.isArray(payload.accommodations) ? { accommodations: payload.accommodations } : {}),
      ...(payload.accommodation_required !== undefined ? { accommodation_required: payload.accommodation_required } : {}),
      ...(payload.allow_schedule_conflicts !== undefined ? { allow_schedule_conflicts: Boolean(payload.allow_schedule_conflicts) } : {}),
      ...(expectedRevision ? { expected_revision: expectedRevision } : {})
    };
    if ('budget_reserves' in payload) {
      body.budget_reserves =
        payload.budget_reserves === null ? null : sanitizeBudgetReservesInput(payload.budget_reserves);
    }

    const remote = await apiRequest(`/api/v1/trips/${encodeURIComponent(resolvedTripId)}/logistics`, {
      method: 'PUT',
      body
    });
    const detail = await this.getActiveTripOrById(resolvedTripId);
    return { ...remote, updated_trip: detail?.trip || null };
  },

  /**
   * Cập nhật ngân sách tổng và/hoặc các khoản dự trù ngân sách (PATCH /api/v1/trips/{trip_id}/budget-reserves)
   * Tuân thủ OCC expected_revision và Backend authoritative budget_summary.
   */
  async updateTripBudgetReserves(tripId, payload = {}) {
    const active = [this.getActiveTrip(), this.getCurrentDraftTrip()].find((t) => t && (!tripId || t.trip_id === tripId));
    const resolvedTripId = tripId || active?.trip_id || '';
    if (!resolvedTripId) {
      throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy chuyến đi để cập nhật ngân sách.' });
    }
    const expectedRevision =
      Number.isInteger(payload?.expected_revision) && payload.expected_revision >= 1
        ? payload.expected_revision
        : active && active.trip_id === resolvedTripId && Number.isInteger(active.revision) && active.revision >= 1
          ? active.revision
          : undefined;

    const body = {};
    if ('total_budget' in payload && payload.total_budget !== undefined && payload.total_budget !== null) {
      const tb = Number(payload.total_budget);
      if (!Number.isFinite(tb) || tb <= 0) {
        throw new ApiError({ status: 422, code: 'VALIDATION_ERROR', message: 'Tổng ngân sách phải lớn hơn 0 ₫.' });
      }
      body.total_budget = Math.round(tb);
    }
    if ('budget_reserves' in payload) {
      body.budget_reserves =
        payload.budget_reserves === null ? null : sanitizeBudgetReservesInput(payload.budget_reserves);
    }
    if (expectedRevision) {
      body.expected_revision = expectedRevision;
    }

    if (!('total_budget' in body) && !('budget_reserves' in body)) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Cần cung cấp ngân sách hoặc khoản dự trù cần cập nhật.'
      });
    }

    if (isMockApiEnabled()) {
      const target = deepClone(active || MOCK_APPLIED_TRIP_ACTIVE);
      if (body.total_budget) {
        target.budget_summary = {
          ...(target.budget_summary || {}),
          total_budget: body.total_budget
        };
      }
      if ('budget_reserves' in body) {
        target.budget_reserves = body.budget_reserves
          ? {
              version: 1,
              currency: 'VND',
              ...body.budget_reserves,
              non_contingency_reserves_vnd:
                body.budget_reserves.meals_vnd + body.budget_reserves.local_transport_vnd,
              total_reserves_vnd:
                body.budget_reserves.meals_vnd +
                body.budget_reserves.local_transport_vnd +
                body.budget_reserves.contingency_vnd,
              meal_accounting_mode: body.budget_reserves.meals_includes_itinerary_food ? 'ENVELOPE_MAX' : 'ADDITIVE'
            }
          : null;
      }
      target.revision = (Number(target.revision) || 1) + 1;
      const saved = target.status === 'DRAFT' ? this.saveDraftTrip(target) : this.saveActiveTrip(target);
      if (saved.status !== 'DRAFT') this.syncTripIntoHistory(saved);
      return saved;
    }

    const remote = await apiRequest(`/api/v1/trips/${encodeURIComponent(resolvedTripId)}/budget-reserves`, {
      method: 'PATCH',
      body
    });
    const normalized = normalizeTripData(remote);
    if (normalized.status === 'DRAFT') {
      return this.saveDraftTrip(normalized);
    }
    const saved = this.saveActiveTrip(normalized);
    this.syncTripIntoHistory(saved);
    return saved;
  },

  /**
   * Đồng bộ Checklist lên server (PATCH /api/v1/trips/{trip_id}/checklist)
   * Real API Mode: nếu API lỗi -> NÉM LỖI để UI hoàn tác (rollback), tuyệt đối không báo lưu thành công giả.
   */
  async updateTripChecklist(tripId, checklistItems = [], options = {}) {
    const cleanList = (Array.isArray(checklistItems) ? checklistItems : [])
      .filter((item) => item && typeof item === 'object' && String(item.checklist_id || '').trim() && String(item.label || '').trim())
      .map((item) => {
        const out = {
          checklist_id: String(item.checklist_id).trim().slice(0, 100),
          label: String(item.label).trim().slice(0, 300),
          category: String(item.category || 'Chuẩn bị').trim().slice(0, 80) || 'Chuẩn bị',
          checked: Boolean(item.checked)
        };
        if (typeof item.is_custom === 'boolean') out.is_custom = item.is_custom;
        if (typeof item.reason === 'string' && item.reason.trim()) out.reason = item.reason.trim().slice(0, 500);
        if (typeof item.source === 'string' && item.source.trim()) out.source = item.source.trim().slice(0, 30);
        return out;
      });
    const active = [this.getActiveTrip(), this.getCurrentDraftTrip()].find((t) => t && (!tripId || t.trip_id === tripId));
    const resolvedTripId = tripId || active?.trip_id || '';
    const expectedRevision =
      Number.isInteger(options?.expected_revision) && options.expected_revision >= 1
        ? options.expected_revision
        : active && active.trip_id === resolvedTripId && Number.isInteger(active.revision) && active.revision >= 1
          ? active.revision
          : undefined;

    if (!isMockApiEnabled()) {
      if (!resolvedTripId) {
        throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy chuyến đi để lưu checklist.' });
      }
      const res = await apiRequest(`/api/v1/trips/${encodeURIComponent(resolvedTripId)}/checklist`, {
        method: 'PATCH',
        body: {
          checklist: cleanList,
          ...(expectedRevision ? { expected_revision: expectedRevision } : {})
        }
      });
      const finalChecklist = Array.isArray(res?.checklist)
        ? res.checklist
        : Array.isArray(res?.items)
          ? res.items
          : cleanList;
      let updatedTrip = null;
      if (active && active.trip_id === resolvedTripId) {
        const nextTrip = deepClone(active);
        nextTrip.checklist = finalChecklist;
        if (Number.isInteger(res?.revision)) nextTrip.revision = res.revision;
        updatedTrip = nextTrip.status === 'DRAFT' ? this.saveDraftTrip(nextTrip) : this.saveActiveTrip(nextTrip);
      }
      return { saved: true, checklist: finalChecklist, revision: res?.revision, trip: updatedTrip };
    }

    if (active) {
      const nextTrip = deepClone(active);
      nextTrip.checklist = cleanList;
      this.saveActiveTrip(nextTrip);
    }
    return { saved: true, checklist: cleanList };
  },

  /**
   * Cập nhật trạng thái đặt vé/phòng (PATCH /api/v1/trips/{trip_id}/bookings/{booking_id})
   * Real API Mode: nếu API lỗi -> NÉM LỖI để UI hoàn tác, không báo thành công giả.
   */
  async updateTripBookingStatus(tripId, targetOrBookingId, bookingStatus, options = {}) {
    const active = [this.getActiveTrip(), this.getCurrentDraftTrip()].find((t) => t && (!tripId || t.trip_id === tripId));
    const resolvedTripId = tripId || active?.trip_id || '';
    const allowedTargets = ['outbound_leg', 'return_leg', 'stay', 'trip'];
    const isTargetKey = allowedTargets.includes(targetOrBookingId);
    const backendStatus = toBackendBookingStatus(bookingStatus);

    const resolveBookingId = () => {
      if (options?.booking_id) return String(options.booking_id).trim();
      if (!isTargetKey && targetOrBookingId) return String(targetOrBookingId).trim();
      if (targetOrBookingId === 'outbound_leg') {
        return (
          active?.outbound_leg?.booking_id ||
          active?.outbound_leg?.transport_id ||
          active?.bookings?.find((b) => b.resource_type === 'TRANSPORT' && b.direction === 'OUTBOUND')?.booking_id ||
          ''
        );
      }
      if (targetOrBookingId === 'return_leg') {
        return (
          active?.return_leg?.booking_id ||
          active?.return_leg?.transport_id ||
          active?.bookings?.find((b) => b.resource_type === 'TRANSPORT' && b.direction === 'RETURN')?.booking_id ||
          ''
        );
      }
      if (targetOrBookingId === 'stay') {
        return (
          active?.stay?.booking_id ||
          active?.stay?.accommodation_id ||
          active?.bookings?.find((b) => b.resource_type === 'ACCOMMODATION')?.booking_id ||
          ''
        );
      }
      return '';
    };

    if (!isMockApiEnabled()) {
      if (!resolvedTripId) {
        throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy chuyến đi để cập nhật trạng thái đặt.' });
      }
      const bookingId = resolveBookingId();
      if (!bookingId) {
        throw new ApiError({
          status: 404,
          code: 'BOOKING_NOT_FOUND',
          message: 'Chưa có mã đặt chỗ (booking_id) trên máy chủ cho mục này.'
        });
      }
      const expectedRevision =
        Number.isInteger(options?.expected_revision) && options.expected_revision >= 1
          ? options.expected_revision
          : active && active.trip_id === resolvedTripId && Number.isInteger(active.revision) && active.revision >= 1
            ? active.revision
            : undefined;

      const res = await apiRequest(
        `/api/v1/trips/${encodeURIComponent(resolvedTripId)}/bookings/${encodeURIComponent(bookingId)}`,
        {
          method: 'PATCH',
          body: {
            booking_status: backendStatus,
            ...(expectedRevision ? { expected_revision: expectedRevision } : {})
          }
        }
      );

      let updatedTrip = null;
      if (active && active.trip_id === resolvedTripId) {
        const nextTrip = deepClone(active);
        if (Number.isInteger(res?.revision)) nextTrip.revision = res.revision;
        if (Array.isArray(res?.checklist)) nextTrip.checklist = res.checklist;
        if (res?.budget_summary) nextTrip.budget_summary = res.budget_summary;
        if (res?.assistant_bookings_snapshot) nextTrip.assistant_bookings_snapshot = res.assistant_bookings_snapshot;
        if (isTargetKey && targetOrBookingId !== 'trip' && nextTrip[targetOrBookingId]) {
          nextTrip[targetOrBookingId].booking_status = backendStatus;
        }
        if (Array.isArray(nextTrip.bookings)) {
          nextTrip.bookings = nextTrip.bookings.map((b) =>
            b.booking_id === bookingId ? { ...b, booking_status: backendStatus } : b
          );
        }
        if (Array.isArray(nextTrip.logistics?.transportation)) {
          nextTrip.logistics.transportation = nextTrip.logistics.transportation.map((l) =>
            l.transport_id === bookingId ? { ...l, booking_status: backendStatus } : l
          );
          delete nextTrip.transport_legs;
          delete nextTrip.outbound_leg;
          delete nextTrip.return_leg;
        }
        if (Array.isArray(nextTrip.logistics?.accommodations)) {
          nextTrip.logistics.accommodations = nextTrip.logistics.accommodations.map((a) =>
            a.accommodation_id === bookingId ? { ...a, booking_status: backendStatus } : a
          );
          delete nextTrip.accommodation_stays;
          delete nextTrip.stay;
        }
        if (Array.isArray(nextTrip.transport_legs)) {
          nextTrip.transport_legs = nextTrip.transport_legs.map((l) =>
            l.booking_id === bookingId || l.transport_id === bookingId ? { ...l, booking_status: backendStatus } : l
          );
        }
        if (Array.isArray(nextTrip.accommodation_stays)) {
          nextTrip.accommodation_stays = nextTrip.accommodation_stays.map((a) =>
            a.booking_id === bookingId || a.accommodation_id === bookingId ? { ...a, booking_status: backendStatus } : a
          );
        }
        updatedTrip = nextTrip.status === 'DRAFT' ? this.saveDraftTrip(nextTrip) : this.saveActiveTrip(nextTrip);
      }
      return {
        saved: true,
        booking: res?.booking || null,
        revision: res?.revision,
        updated_trip: updatedTrip,
        trip: updatedTrip
      };
    }

    const safeTarget = isTargetKey ? targetOrBookingId : 'trip';
    if (active) {
      const nextTrip = deepClone(active);
      if (safeTarget === 'trip') nextTrip.booking_status = bookingStatus;
      else if (nextTrip[safeTarget]) nextTrip[safeTarget].booking_status = bookingStatus;
      const normalized = this.saveActiveTrip(nextTrip);
      return { saved: true, updated_trip: normalized, trip: normalized };
    }
    return { saved: true, updated_trip: null, trip: null };
  },

  /**
   * Gửi câu hỏi tới TripWise AI Assistant theo ngữ cảnh trip_id (POST /api/v1/trips/{trip_id}/assistant/chat)
   * Chỉ đọc (read-only) — không tự động sửa đổi lịch trình; mọi đề xuất (proposals) đều cần xác nhận qua Smart Notice.
   */
  async askTripAssistant(tripId, message, options = {}) {
    const cleanMsg = String(message || '').trim();
    if (!cleanMsg) {
      throw new ApiError({ status: 422, code: 'VALIDATION_ERROR', message: 'Vui lòng nhập câu hỏi cho trợ lý TripWise.' });
    }
    const active = [this.getActiveTrip(), this.getCurrentDraftTrip()].find((t) => t && (!tripId || t.trip_id === tripId));
    const resolvedTripId = tripId || active?.trip_id || '';
    const currentItemId = options?.current_item_id ? String(options.current_item_id).trim() : '';

    if (!isMockApiEnabled()) {
      if (!resolvedTripId) {
        throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Chưa có chuyến đi đang mở để hỏi trợ lý.' });
      }
      const res = await apiRequest(`/api/v1/trips/${encodeURIComponent(resolvedTripId)}/assistant/chat`, {
        method: 'POST',
        body: {
          message: cleanMsg.slice(0, 1000),
          ...(currentItemId ? { current_item_id: currentItemId.slice(0, 64) } : {})
        },
        timeoutMs: AI_TIMEOUT_MS
      });
      const answerText = String(
        res?.answer || res?.reply || res?.message || 'Trợ lý đã nhận yêu cầu nhưng chưa có nội dung phản hồi.'
      );
      return {
        trip_id: res?.trip_id || resolvedTripId,
        reply: answerText,
        answer: answerText,
        reminders: Array.isArray(res?.reminders) ? res.reminders : [],
        proposals: Array.isArray(res?.proposals) ? res.proposals : [],
        requires_confirmation: Boolean(res?.requires_confirmation),
        revision: res?.revision ?? null,
        generated_at: res?.generated_at ?? null,
        suggestions: Array.isArray(res?.suggestions) ? res.suggestions : []
      };
    }

    await simulateDelay(420);
    const q = normalizeSearch(cleanMsg);
    const trip = active || MOCK_APPLIED_TRIP_ACTIVE;
    let reply = '';
    if (q.includes('checklist') || q.includes('thieu') || q.includes('chuan bi')) {
      const remaining = (trip.checklist || []).filter((c) => !c.checked).map((c) => `• ${c.label}`);
      reply = remaining.length > 0
        ? `Checklist chuyến "${trip.title}" còn ${remaining.length} mục chưa chuẩn bị:\n${remaining.join('\n')}`
        : `Tuyệt vời! Bạn đã chuẩn bị xong toàn bộ checklist cho chuyến "${trip.title}".`;
    } else if (q.includes('check-in') || q.includes('checkin') || q.includes('ai chua')) {
      const day1 = trip.days?.[0];
      const firstStop = day1?.items?.[0];
      const membersCount = Array.isArray(trip.members) && trip.members.length > 0 ? trip.members.length : trip.num_people || 1;
      reply = firstStop
        ? `Điểm tiếp theo "${firstStop.place_name}" (${firstStop.start_time} - ${firstStop.end_time}) hiện có ${firstStop.checked_in_count || 0}/${membersCount} thành viên đã check-in.`
        : `Chuyến đi hiện chưa có điểm check-in nào trong ngày đầu tiên.`;
    } else if (q.includes('ngan sach') || q.includes('chi phi') || q.includes('tien')) {
      const total = trip.budget_summary?.total_budget || 0;
      const est = trip.budget_summary?.total_estimated || 0;
      reply = `Ngân sách chuyến "${trip.title}": ${formatTripCost(total)}. Dự kiến chi tiêu: ${formatTripCost(est)} (còn lại ${formatTripCost(Math.max(0, total - est))}).`;
    } else {
      const dayWithStops = (trip.days || []).find((d) => Array.isArray(d.items) && d.items.length > 0) || trip.days?.[0];
      const lines = (dayWithStops?.items || []).map((it) => `• ${it.start_time}–${it.end_time}: ${it.place_name}`);
      reply = lines.length > 0
        ? `Lịch trình Ngày ${dayWithStops.day_number} của chuyến "${trip.title}":\n${lines.join('\n')}`
        : `Chuyến "${trip.title}" hiện đang ở chặng di chuyển; bạn có thể chuyển sang Ngày 2 để xem các điểm tham quan.`;
    }
    return {
      trip_id: trip.trip_id,
      reply,
      answer: reply,
      reminders: [],
      proposals: [],
      requires_confirmation: false,
      revision: trip.revision || 1,
      suggestions: []
    };
  }
};
