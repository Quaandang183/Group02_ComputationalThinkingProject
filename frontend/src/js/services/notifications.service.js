/**
 * // Đường dẫn: frontend/src/js/services/notifications.service.js
 * TripWise - Smart Notice & Schedule Conflict Resolution Service
 * Kết nối GET /api/v1/notifications, PATCH /api/v1/notifications/{id}/read,
 * và POST /api/v1/trips/{trip_id}/resolve-conflict (hỗ trợ cả Mock Mode bền vững & FastAPI thật).
 */

import { isMockApiEnabled } from '../core/config.js';
import { apiRequest, ApiError } from '../core/api-client.js';
import { resolvePlaceImageUrl } from '../core/place-image-mapper.js';
import { MOCK_NOTIFICATIONS, MOCK_APPLIED_TRIP_ACTIVE } from './mock-data.js';
import { tripsService } from './trips.service.js';

const NOTIF_STORAGE_KEY = 'tripwise_notifications_v1';

function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function readStoredNotifications() {
  if (typeof localStorage === 'undefined') return null;
  try {
    const raw = localStorage.getItem(NOTIF_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function writeStoredNotifications(list) {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(NOTIF_STORAGE_KEY, JSON.stringify(list));
  } catch {
    // Ignore storage quota errors
  }
}

function ensureMockNotifications(tripId) {
  let list = readStoredNotifications();
  if (!list || list.length === 0) {
    list = deepClone(MOCK_NOTIFICATIONS.notifications || []);
  }
  if (tripId) {
    let changed = false;
    list.forEach((n) => {
      if (n.trip_id !== tripId) {
        n.trip_id = tripId;
        changed = true;
      }
    });
    if (changed || !readStoredNotifications()) {
      writeStoredNotifications(list);
    }
  } else if (!readStoredNotifications()) {
    writeStoredNotifications(list);
  }
  return list;
}

function computeUnreadCount(list) {
  return (list || []).filter((n) => !n.is_read).length;
}

const REASON_LABELS = {
  WEATHER_RAIN: 'Dự báo mưa lớn / Thời tiết xấu',
  TRAFFIC_DELAY: 'Ùn tắc giao thông trên tuyến',
  PLACE_UNVERIFIED: 'Địa điểm cần xác minh lại trạng thái hoạt động',
  SCHEDULE_DELAY: 'Trễ lịch trình so với dự kiến'
};

function normalizeNotificationItem(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const resolvedId = String(raw.notification_id ?? raw.id ?? '').trim();
  const conflict = raw.conflict_payload && typeof raw.conflict_payload === 'object' ? { ...raw.conflict_payload } : null;

  if (conflict) {
    if (!conflict.reason_label) {
      conflict.reason_label = REASON_LABELS[conflict.reason] || conflict.reason || 'Cảnh báo lịch trình';
    }
    if (conflict.suggested_place && typeof conflict.suggested_place === 'object') {
      conflict.suggested_place = {
        ...conflict.suggested_place,
        image_url: resolvePlaceImageUrl(
          conflict.suggested_place.image_url || conflict.suggested_place.cover_image_url,
          conflict.suggested_place.place_name || conflict.suggested_place.name,
          'Đà Lạt'
        )
      };
    }
  }

  return {
    ...raw,
    notification_id: resolvedId,
    id: resolvedId,
    is_read: Boolean(raw.is_read),
    resolved: Boolean(raw.resolved),
    dismissed: Boolean(raw.dismissed),
    action_required: Boolean(raw.action_required),
    conflict_payload: conflict
  };
}

function replaceStopInTrip(trip, targetItemId, suggestedPlace) {
  const updated = deepClone(trip || MOCK_APPLIED_TRIP_ACTIVE);
  let replacedId = null;

  const replacementFields = {
    place_id: suggestedPlace.place_id,
    place_name: suggestedPlace.place_name,
    category: suggestedPlace.category || 'culture',
    address: suggestedPlace.address || '',
    latitude:
      suggestedPlace.latitude !== null && suggestedPlace.latitude !== undefined && Number.isFinite(Number(suggestedPlace.latitude))
        ? Number(suggestedPlace.latitude)
        : null,
    longitude:
      suggestedPlace.longitude !== null && suggestedPlace.longitude !== undefined && Number.isFinite(Number(suggestedPlace.longitude))
        ? Number(suggestedPlace.longitude)
        : null,
    estimated_cost:
      suggestedPlace.estimated_cost !== null &&
      suggestedPlace.estimated_cost !== undefined &&
      Number.isFinite(Number(suggestedPlace.estimated_cost))
        ? Number(suggestedPlace.estimated_cost)
        : null,
    cultural_note:
      suggestedPlace.cultural_note ||
      'Địa điểm trong nhà được TripWise Smart Notice đề xuất thay thế để tránh thời tiết xấu / ùn tắc.',
    image_url: resolvePlaceImageUrl(
      suggestedPlace.image_url || suggestedPlace.cover_image_url,
      suggestedPlace.place_name || suggestedPlace.name,
      trip?.destination || ''
    )
  };

  for (const day of updated.days || []) {
    const idx = (day.items || []).findIndex(
      (it) => it.item_id === targetItemId || it.place_id === targetItemId
    );
    if (idx !== -1) {
      const prev = day.items[idx];
      day.items[idx] = {
        ...prev,
        ...replacementFields
      };
      replacedId = prev.item_id;
      break;
    }
  }

  // Fallback an toàn nếu trip mới tạo có item_id dạng item_d1_03 thay vì item_d1_03_v2
  if (!replacedId && updated.days?.length > 0) {
    const dayIdx = String(targetItemId || '').includes('d2') && updated.days[1] ? 1 : 0;
    const items = updated.days[dayIdx]?.items || [];
    if (items.length > 0) {
      const targetIdx = dayIdx === 0 ? items.length - 1 : 0;
      const prev = items[targetIdx];
      items[targetIdx] = {
        ...prev,
        ...replacementFields
      };
      replacedId = prev.item_id;
    }
  }

  // Xóa cảnh báo cũ gắn với item vừa thay thế nếu có
  if (Array.isArray(updated.feasibility_warnings) && replacedId) {
    updated.feasibility_warnings = updated.feasibility_warnings.filter(
      (w) => w.item_id !== replacedId && w.item_id !== targetItemId
    );
  }

  return { updatedTrip: updated, replacedItemId: replacedId || targetItemId };
}

export const notificationsService = {
  /**
   * Lấy danh sách thông báo thông minh (GET /api/v1/notifications?trip_id=...&refresh=...)
   */
  async fetchNotifications(tripId = '', options = {}) {
    const cleanTripId = String(tripId || '').trim();
    const active =
      [tripsService.getActiveTrip(), tripsService.getCurrentDraftTrip()].find(
        (t) => t && (!cleanTripId || t.trip_id === cleanTripId)
      ) || (isMockApiEnabled() && !cleanTripId ? MOCK_APPLIED_TRIP_ACTIVE : null);
    const resolvedTripId = cleanTripId || active?.trip_id || '';

    if (isMockApiEnabled()) {
      const list = ensureMockNotifications(resolvedTripId).map(normalizeNotificationItem).filter(Boolean);
      return {
        unread_count: computeUnreadCount(list),
        notifications: deepClone(list)
      };
    }

    const params = new URLSearchParams();
    if (resolvedTripId) params.set('trip_id', resolvedTripId);
    if (options?.refresh && resolvedTripId && String(active?.status || '').toUpperCase() === 'ACTIVE') {
      params.set('refresh', 'true');
    }
    const qs = params.toString() ? `?${params.toString()}` : '';
    const res = await apiRequest(`/api/v1/notifications${qs}`, { method: 'GET' });
    const rawList = Array.isArray(res?.notifications) ? res.notifications : Array.isArray(res) ? res : [];
    const normalizedList = rawList.map(normalizeNotificationItem).filter(Boolean);
    writeStoredNotifications(normalizedList);
    return {
      unread_count: typeof res?.unread_count === 'number' ? res.unread_count : computeUnreadCount(normalizedList),
      notifications: normalizedList
    };
  },

  /**
   * Đánh dấu 1 thông báo đã đọc (PATCH /api/v1/notifications/{notification_id}/read)
   */
  async markAsRead(notificationId) {
    const cleanId = String(notificationId ?? '').trim();
    if (!cleanId || cleanId === 'undefined' || cleanId === 'null') return null;

    if (isMockApiEnabled()) {
      const list = ensureMockNotifications().map(normalizeNotificationItem).filter(Boolean);
      const target = list.find((n) => String(n.notification_id) === cleanId);
      if (target) {
        target.is_read = true;
        target.read_at = new Date().toISOString();
        writeStoredNotifications(list);
      }
      return {
        notification_id: cleanId,
        is_read: true,
        unread_count: computeUnreadCount(list),
        notifications: deepClone(list)
      };
    }

    const res = await apiRequest(`/api/v1/notifications/${encodeURIComponent(cleanId)}/read`, {
      method: 'PATCH',
      body: {}
    });
    const list = (readStoredNotifications() || []).map(normalizeNotificationItem).filter(Boolean);
    const target = list.find((n) => String(n.notification_id) === cleanId);
    if (target) {
      target.is_read = true;
      writeStoredNotifications(list);
    }
    return {
      notification_id: cleanId,
      is_read: true,
      unread_count: typeof res?.unread_count === 'number' ? res.unread_count : computeUnreadCount(list),
      notifications: deepClone(list)
    };
  },

  /**
   * Đánh dấu toàn bộ thông báo đã đọc
   */
  async markAllAsRead() {
    if (isMockApiEnabled()) {
      const list = ensureMockNotifications();
      const now = new Date().toISOString();
      list.forEach((n) => {
        n.is_read = true;
        if (!n.read_at) n.read_at = now;
      });
      writeStoredNotifications(list);
      return { unread_count: 0, notifications: deepClone(list) };
    }

    const list = readStoredNotifications() || [];
    const unreadIds = list.filter((n) => !n.is_read).map((n) => n.notification_id);
    await Promise.allSettled(unreadIds.map((id) => this.markAsRead(id)));
    list.forEach((n) => {
      n.is_read = true;
    });
    writeStoredNotifications(list);
    return { unread_count: 0, notifications: deepClone(list) };
  },

  /**
   * Chấp nhận hoặc từ chối đổi điểm đến khi gặp xung đột thời tiết / tắc đường / đóng cửa
   * (POST /api/v1/trips/{trip_id}/resolve-conflict) — luôn truyền expected_revision khi có.
   */
  async resolveScheduleConflict({ trip_id, notification_id, item_id, accept_alternative = true, expected_revision } = {}) {
    const cleanTripId = String(trip_id || '').trim();
    const active =
      [tripsService.getActiveTrip(), tripsService.getCurrentDraftTrip()].find(
        (t) => t && (!cleanTripId || t.trip_id === cleanTripId)
      ) || (isMockApiEnabled() && !cleanTripId ? MOCK_APPLIED_TRIP_ACTIVE : null);
    const resolvedTripId = cleanTripId || active?.trip_id || (isMockApiEnabled() ? MOCK_APPLIED_TRIP_ACTIVE.trip_id : '');
    const resolvedRevision =
      Number.isInteger(expected_revision) && expected_revision >= 1
        ? expected_revision
        : active && active.trip_id === resolvedTripId && Number.isInteger(active.revision) && active.revision >= 1
          ? active.revision
          : undefined;

    if (!isMockApiEnabled()) {
      if (!resolvedTripId) {
        throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy chuyến đi tương ứng.' });
      }
      const parsedNotifId = Number(notification_id);
      const requestBody = {
        notification_id: Number.isInteger(parsedNotifId) && parsedNotifId > 0 ? parsedNotifId : notification_id,
        accept_alternative: Boolean(accept_alternative)
      };
      if (item_id && String(item_id).trim()) {
        requestBody.item_id = String(item_id).trim();
      }
      if (resolvedRevision) {
        requestBody.expected_revision = resolvedRevision;
      }

      const res = await apiRequest(`/api/v1/trips/${encodeURIComponent(resolvedTripId)}/resolve-conflict`, {
        method: 'POST',
        body: requestBody
      });

      if (res?.updated_trip && accept_alternative) {
        res.updated_trip = tripsService.saveActiveTrip(res.updated_trip);
        tripsService.syncTripIntoHistory(res.updated_trip);
      }
      const list = (readStoredNotifications() || []).map(normalizeNotificationItem).filter(Boolean);
      const target = list.find((n) => String(n.notification_id) === String(notification_id));
      if (target) {
        target.is_read = true;
        target.action_required = false;
        target.resolved = Boolean(res?.resolved ?? accept_alternative);
        target.dismissed = Boolean(res?.dismissed ?? !accept_alternative);
        writeStoredNotifications(list);
      }
      return {
        ...res,
        unread_count: typeof res?.unread_count === 'number' ? res.unread_count : computeUnreadCount(list),
        notifications: deepClone(list)
      };
    }

    const list = ensureMockNotifications(resolvedTripId).map(normalizeNotificationItem).filter(Boolean);
    const notif = list.find((n) => String(n.notification_id) === String(notification_id));
    if (!notif) {
      throw new ApiError({
        status: 404,
        code: 'NOT_FOUND',
        message: 'Không tìm thấy thông báo xung đột cần xử lý.'
      });
    }

    if (!accept_alternative) {
      notif.is_read = true;
      notif.action_required = false;
      notif.resolved = false;
      notif.dismissed = true;
      writeStoredNotifications(list);
      return {
        resolved: false,
        dismissed: true,
        notification_id: String(notification_id),
        summary: 'Đã từ chối đề xuất đổi điểm đến. Lịch trình giữ nguyên.',
        updated_trip: active,
        unread_count: computeUnreadCount(list),
        notifications: deepClone(list)
      };
    }

    const suggestedPlace = notif.conflict_payload?.suggested_place;
    if (!suggestedPlace) {
      throw new ApiError({
        status: 400,
        code: 'BAD_REQUEST',
        message: 'Thông báo này không có địa điểm thay thế kèm theo.'
      });
    }

    const targetItemId = item_id || notif.conflict_payload?.item_id;
    const { updatedTrip: replacedTrip, replacedItemId } = replaceStopInTrip(active, targetItemId, suggestedPlace);
    const recalculatedTrip = tripsService.recalculateTripBudget(replacedTrip, active);
    const updatedTrip = tripsService.saveActiveTrip(recalculatedTrip);
    tripsService.syncTripIntoHistory(updatedTrip);

    notif.is_read = true;
    notif.action_required = false;
    notif.resolved = true;
    notif.resolved_at = new Date().toISOString();
    writeStoredNotifications(list);

    return {
      resolved: true,
      notification_id,
      replaced_item_id: replacedItemId,
      suggested_place_name: suggestedPlace.place_name,
      summary: `Đã tự động đổi điểm đến sang "${suggestedPlace.place_name}" để tránh sự cố!`,
      updated_trip: updatedTrip,
      unread_count: computeUnreadCount(list),
      notifications: deepClone(list)
    };
  }
};
