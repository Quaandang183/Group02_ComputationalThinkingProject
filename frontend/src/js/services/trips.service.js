/**
 * // Đường dẫn: frontend/src/js/services/trips.service.js
 * TripWise - Trips & AI Planning Service (Mock Mode + FastAPI thật)
 * Quản lý gọi API /api/v1/trips/* và lưu trữ bền vững draft/active trip qua localStorage & sessionStorage.
 */

import { apiRequest } from '../core/api-client.js';
import { AI_TIMEOUT_MS, isMockApiEnabled } from '../core/config.js';
import {
  MOCK_GENERATED_TRIP_DRAFT,
  MOCK_REPLANNED_TRIP_DRAFT,
  MOCK_APPLIED_TRIP_ACTIVE,
  MOCK_TRIPS_LIST
} from './mock-data.js';

export const TRIP_STORAGE_KEYS = {
  CURRENT_DRAFT: 'tripwise_current_draft',
  ACTIVE_TRIP: 'tripwise_active_trip',
  TRIPS_HISTORY: 'tripwise_trips_history',
  LEGACY_ACTIVE_PLAN: 'tripwise_active_plan'
};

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
    return (
      safeReadJson(typeof sessionStorage !== 'undefined' ? sessionStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP) ||
      safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.ACTIVE_TRIP)
    );
  },

  getTripsHistory() {
    const cached = safeReadJson(typeof localStorage !== 'undefined' ? localStorage : null, TRIP_STORAGE_KEYS.TRIPS_HISTORY);
    if (Array.isArray(cached) && cached.length > 0) return cached;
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
  }
};
