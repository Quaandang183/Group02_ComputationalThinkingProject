/**
 * // Đường dẫn: frontend/src/js/services/trips.service.js
 * TripWise - Trips & AI Planning Service (Mock Mode + FastAPI thật)
 * Quản lý gọi API /api/v1/trips/* và lưu trữ bền vững draft/active trip qua localStorage & sessionStorage.
 */

import { apiRequest, ApiError } from '../core/api-client.js';
import { AI_TIMEOUT_MS, isMockApiEnabled } from '../core/config.js';
import { getCurrentUser } from '../core/auth-storage.js';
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
  const q = normalizeSearch(destination);
  if (q.includes('hoi an') || q.includes('quang nam')) return '../../images/destinations/dest_hoian.png';
  if (q.includes('ninh binh')) return '../../images/destinations/dest_ninhbinh.png';
  if (q.includes('phu quoc') || q.includes('kien giang')) return '../../images/destinations/dest_phuquoc.png';
  if (q.includes('sa pa') || q.includes('sapa') || q.includes('lao cai')) return '../../images/destinations/dest_sapa.png';
  if (q.includes('ha giang')) return '../../images/destinations/dest_hagiang.png';
  return '../../images/destinations/dest_dalat.png';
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

  // Điều chỉnh danh sách ngày theo đúng start_date -> end_date
  const templateDays = draft.days;
  const generatedDays = [];
  for (let i = 0; i < dayCount; i++) {
    const tpl = deepClone(templateDays[i % templateDays.length]);
    tpl.day_number = i + 1;
    tpl.date = addDaysIso(startDate, i);
    tpl.items = tpl.items.map((item, idx) => ({
      ...item,
      item_id: `item_d${i + 1}_${String(idx + 1).padStart(2, '0')}`
    }));
    generatedDays.push(tpl);
  }
  draft.days = generatedDays;

  return draft;
}

function simulateDelay(ms = 1200) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export const tripsService = {
  saveDraftTrip(tripData) {
    safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CURRENT_DRAFT, tripData);
    safeWriteJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.CURRENT_DRAFT, tripData);
    return tripData;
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
    safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP, tripData);
    safeWriteJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP, tripData);
    return tripData;
  },

  getActiveTrip() {
    const trip =
      safeReadJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP) ||
      safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP);
    if (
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

  getTripsHistory() {
    const cached = safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.TRIPS_HISTORY);
    if (Array.isArray(cached) && cached.length > 0) {
      const hasLegacySeed = cached.some(
        (item) => item?.trip_id === 'trip_hoian_20270118_02' || item?.trip_id === 'trip_ninhbinh_20261010_03'
      );
      if (!hasLegacySeed) return cached;
      const fresh = deepClone(MOCK_TRIPS_LIST.items);
      this.saveTripsHistory(fresh);
      return fresh;
    }
    return deepClone(MOCK_TRIPS_LIST.items);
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
    const contractPayload = {
      destination: String(payload.destination || '').trim(),
      start_date: payload.start_date,
      end_date: payload.end_date,
      budget: Math.round(Number(payload.budget)),
      num_people: parseInt(payload.num_people, 10),
      travel_style: Array.isArray(payload.travel_style) ? payload.travel_style : [],
      preferences: Array.isArray(payload.preferences) ? payload.preferences : [],
      notes: String(payload.notes || '').trim()
    };

    let tripDraft;

    if (isMockApiEnabled()) {
      const delay = typeof options.mockDelayMs === 'number' ? options.mockDelayMs : 1200;
      await simulateDelay(delay);
      tripDraft = hydrateMockDraftFromPayload({
        ...contractPayload,
        title: payload.title,
        adults: payload.adults,
        children: payload.children,
        budget_per_person: payload.budget_per_person
      });
    } else {
      tripDraft = await apiRequest('/api/v1/trips/generate', {
        method: 'POST',
        body: contractPayload,
        timeoutMs: AI_TIMEOUT_MS
      });
    }

    this.saveDraftTrip(tripDraft);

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
   */
  async replanTripWithFeedback(tripId, feedbackPayload, options = {}) {
    const body = {
      selected_reasons: Array.isArray(feedbackPayload.selected_reasons) ? feedbackPayload.selected_reasons : [],
      custom_feedback: String(feedbackPayload.custom_feedback || '').trim(),
      rejected_item_ids: Array.isArray(feedbackPayload.rejected_item_ids) ? feedbackPayload.rejected_item_ids : []
    };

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
      updatedDraft = await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}/replan-feedback`, {
        method: 'POST',
        body,
        timeoutMs: AI_TIMEOUT_MS
      });
    }

    this.saveDraftTrip(updatedDraft);
    return updatedDraft;
  },

  /**
   * Áp dụng lịch trình chính thức (POST /api/v1/trips/{trip_id}/apply)
   */
  async applyTripPlan(tripId) {
    let activeTrip;
    if (isMockApiEnabled()) {
      await simulateDelay(450);
      const current = this.getCurrentDraftTrip() || deepClone(MOCK_APPLIED_TRIP_ACTIVE);
      activeTrip = {
        ...current,
        trip_id: tripId || current.trip_id,
        status: 'ACTIVE',
        applied_at: new Date().toISOString()
      };
    } else {
      activeTrip = await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}/apply`, {
        method: 'POST',
        body: {}
      });
    }

    this.saveActiveTrip(activeTrip);
    const history = this.getTripsHistory().filter((t) => t.trip_id !== activeTrip.trip_id);
    history.unshift({
      trip_id: activeTrip.trip_id,
      status: activeTrip.status,
      title: activeTrip.title,
      destination: activeTrip.destination,
      cover_image_url: activeTrip.cover_image_url,
      start_date: activeTrip.start_date,
      end_date: activeTrip.end_date,
      num_people: activeTrip.num_people,
      match_score: activeTrip.match_score,
      total_budget: activeTrip.budget_summary?.total_budget || 0,
      total_estimated: activeTrip.budget_summary?.total_estimated || 0,
      days_count: activeTrip.days?.length || 1,
      applied_at: activeTrip.applied_at
    });
    this.saveTripsHistory(history);
    return activeTrip;
  },

  /**
   * Lấy chi tiết 1 chuyến đi (GET /api/v1/trips/{trip_id})
   * Ưu tiên đọc từ getCurrentDraftTrip() nếu khớp tripId; fallback về MOCK_GENERATED_TRIP_DRAFT khi mở trực tiếp.
   */
  async getTripDetail(tripId = '') {
    const draft = this.getCurrentDraftTrip();
    if (draft && (!tripId || draft.trip_id === tripId)) {
      return { trip: draft, isDemoFallback: false };
    }

    if (!isMockApiEnabled() && tripId) {
      const remoteTrip = await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}`, { method: 'GET' });
      if (remoteTrip?.status === 'DRAFT') {
        this.saveDraftTrip(remoteTrip);
      }
      return { trip: remoteTrip, isDemoFallback: false };
    }

    const active = this.getActiveTrip();
    if (active && tripId && active.trip_id === tripId) {
      return { trip: active, isDemoFallback: false };
    }

    const fallbackDraft = deepClone(MOCK_GENERATED_TRIP_DRAFT);
    this.saveDraftTrip(fallbackDraft);
    return { trip: fallbackDraft, isDemoFallback: true };
  },

  /**
   * Lấy lịch trình chính thức ACTIVE cho itinerary.html
   * Ưu tiên: getActiveTrip() khớp tripId -> GET /api/v1/trips/{trip_id} (nếu Real API) -> getActiveTrip() -> fallback MOCK_APPLIED_TRIP_ACTIVE
   */
  async getActiveTripOrById(tripId = '') {
    const active = this.getActiveTrip();
    if (active && (!tripId || active.trip_id === tripId)) {
      return { trip: active, isDemoFallback: false };
    }

    if (!isMockApiEnabled() && tripId) {
      const remoteTrip = await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}`, { method: 'GET' });
      if (remoteTrip?.status === 'ACTIVE') {
        this.saveActiveTrip(remoteTrip);
      }
      return { trip: remoteTrip, isDemoFallback: false };
    }

    const draft = this.getCurrentDraftTrip();
    if (draft && tripId && draft.trip_id === tripId) {
      return { trip: draft, isDemoFallback: false };
    }

    // Kiểm tra trong Lịch sử chuyến đi (khi người dùng chọn chuyến đi từ profile.html hoặc dropdown map.html)
    if (tripId) {
      const historyMatch = this.getTripsHistory().find((h) => h.trip_id === tripId);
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
        this.saveActiveTrip(hydrated);
        return { trip: hydrated, isDemoFallback: false };
      }
    }

    if (active) {
      return { trip: active, isDemoFallback: false };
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
    return apiRequest(`/api/v1/trips${qs ? `?${qs}` : ''}`, { method: 'GET' });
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

    // Seed số bạn đồng hành đã đến trước đó (luôn < total để người dùng thấy rõ tăng tiến độ khi check-in)
    const basePeers = total >= 3 ? total - 1 : Math.max(0, total - 1);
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
        const userKey = user?.user_id || user?.email || 'usr_01JTRIPWISE001';
        store[`${tripId}::${itemId}::${userKey}`] = {
          user_checked_in: true,
          checked_in_count: res.checked_in_count || currentState.checked_in_count + 1,
          total_members: res.total_members || totalMembers,
          checked_in_at: res.checked_in_at || new Date().toISOString(),
          distance_meters: res.distance_meters
        };
        safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CHECKINS, store);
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
    const userKey = user?.user_id || user?.email || 'usr_01JTRIPWISE001';
    store[`${tripId}::${itemId}::${userKey}`] = {
      user_checked_in: true,
      checked_in_count: newCount,
      total_members: totalMembers,
      checked_in_at: checkedInAt,
      distance_meters: distanceMeters
    };
    safeWriteJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.CHECKINS, store);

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

  /**
   * Lưu chỉnh sửa lịch trình thủ công (PUT /api/v1/trips/{trip_id}/manual-edit)
   */
  async updateTripManualEdit(tripId, updatedDays) {
    if (!Array.isArray(updatedDays) || updatedDays.length === 0) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Lịch trình cần có ít nhất 1 ngày hợp lệ.'
      });
    }

    const active = this.getActiveTrip() || this.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
    const resolvedTripId = tripId || active.trip_id;

    if (!isMockApiEnabled()) {
      const res = await apiRequest(`/api/v1/trips/${encodeURIComponent(resolvedTripId)}/manual-edit`, {
        method: 'PUT',
        body: { days: updatedDays }
      });
      if (res?.updated_trip) {
        if (res.updated_trip.status === 'DRAFT') {
          this.saveDraftTrip(res.updated_trip);
        } else {
          this.saveActiveTrip(res.updated_trip);
        }
      }
      return res;
    }

    const updatedTrip = deepClone(active);
    updatedTrip.trip_id = resolvedTripId;
    updatedTrip.days = deepClone(updatedDays);
    updatedTrip.updated_at = new Date().toISOString();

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
      this.saveDraftTrip(updatedTrip);
    } else {
      updatedTrip.status = 'ACTIVE';
      this.saveActiveTrip(updatedTrip);
    }

    return {
      saved: true,
      updated_trip: updatedTrip,
      feasibility_warnings: warnings
    };
  },

  /**
   * Khám phá địa điểm & văn hóa bản địa (GET /api/v1/culture/explore)
   */
  async fetchExplorePlaces({ destination = '', category = 'ALL', query = '' } = {}) {
    if (!isMockApiEnabled()) {
      const params = new URLSearchParams();
      if (destination) params.set('destination', destination);
      if (category && category !== 'ALL') params.set('category', category);
      if (query) params.set('q', query);
      const qs = params.toString();
      return apiRequest(`/api/v1/culture/explore${qs ? `?${qs}` : ''}`, { method: 'GET', auth: false });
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

    return {
      destination: destination || MOCK_EXPLORE_PLACES.destination,
      total: places.length,
      places
    };
  },

  /**
   * Thêm mới hoặc thay thế 1 điểm đến từ Explore/Suggestion vào 1 ngày trong chuyến đi
   */
  async applyPlaceToTripDay(tripId, dayNumber = 1, place = {}, replaceItemId = '') {
    const active = this.getActiveTrip() || this.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
    const updatedTrip = deepClone(active);
    const resolvedTripId = tripId || updatedTrip.trip_id;
    const days = Array.isArray(updatedTrip.days) ? updatedTrip.days : [];
    const targetDay = days.find((d) => Number(d.day_number) === Number(dayNumber)) || days[0];

    if (!targetDay) {
      throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy ngày tương ứng trong lịch trình.' });
    }

    const newItemData = {
      item_id: replaceItemId || `item_d${targetDay.day_number}_${Date.now().toString().slice(-4)}`,
      start_time: '16:30',
      end_time: '18:00',
      place_id: place.place_id || `plc_${Date.now()}`,
      place_name: place.place_name || 'Địa điểm mới',
      category: place.category || 'culture',
      address: place.address || 'TP. Đà Lạt',
      estimated_cost: Number(place.estimated_cost) || 0,
      duration_minutes: 90,
      travel_time_minutes: 15,
      cultural_note: place.cultural_note || '',
      image_url: place.image_url || '../../images/destinations/dest_dalat.png',
      latitude: Number(place.latitude) || 11.9404,
      longitude: Number(place.longitude) || 108.4583
    };

    targetDay.items = Array.isArray(targetDay.items) ? targetDay.items : [];

    if (replaceItemId) {
      const idx = targetDay.items.findIndex((it) => it.item_id === replaceItemId);
      if (idx !== -1) {
        newItemData.start_time = targetDay.items[idx].start_time || newItemData.start_time;
        newItemData.end_time = targetDay.items[idx].end_time || newItemData.end_time;
        targetDay.items[idx] = newItemData;
      } else {
        targetDay.items.push(newItemData);
      }
    } else {
      targetDay.items.push(newItemData);
    }

    return this.updateTripManualEdit(resolvedTripId, days);
  }
};
