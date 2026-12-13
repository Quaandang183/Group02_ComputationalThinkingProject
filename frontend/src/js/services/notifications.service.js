/**
 * // Đường dẫn: frontend/src/js/services/notifications.service.js
 * TripWise - Smart Notice & Schedule Conflict Resolution Service
 * Kết nối GET /api/v1/notifications, PATCH /api/v1/notifications/{id}/read,
 * và POST /api/v1/trips/{trip_id}/resolve-conflict (hỗ trợ cả Mock Mode bền vững & FastAPI thật).
 */

import { isMockApiEnabled } from '../core/config.js';
import { apiRequest, ApiError } from '../core/api-client.js';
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

function replaceStopInTrip(trip, targetItemId, suggestedPlace) {
  const updated = deepClone(trip || MOCK_APPLIED_TRIP_ACTIVE);
  let replacedId = null;

  const replacementFields = {
    place_id: suggestedPlace.place_id,
    place_name: suggestedPlace.place_name,
    category: suggestedPlace.category || 'culture',
    address: suggestedPlace.address || 'TP. Đà Lạt',
    latitude: Number(suggestedPlace.latitude) || 11.9462,
    longitude: Number(suggestedPlace.longitude) || 108.4593,
    estimated_cost: Number(suggestedPlace.estimated_cost) || 0,
    cultural_note:
      suggestedPlace.cultural_note ||
      'Địa điểm trong nhà được TripWise Smart Notice đề xuất thay thế để tránh thời tiết xấu / ùn tắc.',
    image_url: suggestedPlace.image_url || '../../images/destinations/place_bao_tang.png'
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
   * Lấy danh sách thông báo thông minh (GET /api/v1/notifications?trip_id=...)
   */
  async fetchNotifications(tripId = '') {
    const active = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
    const resolvedTripId = tripId || active?.trip_id || '';

    if (isMockApiEnabled()) {
      const list = ensureMockNotifications(resolvedTripId);
      return {
        unread_count: computeUnreadCount(list),
        notifications: deepClone(list)
      };
    }

    const qs = resolvedTripId ? `?trip_id=${encodeURIComponent(resolvedTripId)}` : '';
    const res = await apiRequest(`/api/v1/notifications${qs}`, { method: 'GET' });
    if (Array.isArray(res?.notifications)) {
      writeStoredNotifications(res.notifications);
    }
    return {
      unread_count: typeof res?.unread_count === 'number' ? res.unread_count : computeUnreadCount(res?.notifications),
      notifications: res?.notifications || []
    };
  },

  /**
   * Đánh dấu 1 thông báo đã đọc (PATCH /api/v1/notifications/{notification_id}/read)
   */
  async markAsRead(notificationId) {
    if (!notificationId) return null;

    if (isMockApiEnabled()) {
      const list = ensureMockNotifications();
      const target = list.find((n) => n.notification_id === notificationId);
      if (target) {
        target.is_read = true;
        target.read_at = new Date().toISOString();
        writeStoredNotifications(list);
      }
      return {
        notification_id: notificationId,
        is_read: true,
        unread_count: computeUnreadCount(list),
        notifications: deepClone(list)
      };
    }

    const res = await apiRequest(`/api/v1/notifications/${encodeURIComponent(notificationId)}/read`, {
      method: 'PATCH',
      body: {}
    });
    const list = readStoredNotifications() || [];
    const target = list.find((n) => n.notification_id === notificationId);
    if (target) {
      target.is_read = true;
      writeStoredNotifications(list);
    }
    return {
      notification_id: notificationId,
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
   * Chấp nhận đổi điểm đến khi gặp xung đột thời tiết / tắc đường
   * (POST /api/v1/trips/{trip_id}/resolve-conflict)
   */
  async resolveScheduleConflict({ trip_id, notification_id, item_id, accept_alternative = true } = {}) {
    const active = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
    const resolvedTripId = trip_id || active?.trip_id || MOCK_APPLIED_TRIP_ACTIVE.trip_id;

    if (!isMockApiEnabled()) {
      const parsedNotifId = Number(notification_id);
      const requestBody = {
        notification_id: Number.isInteger(parsedNotifId) && parsedNotifId > 0 ? parsedNotifId : notification_id,
        accept_alternative: Boolean(accept_alternative)
      };
      if (item_id && String(item_id).trim()) {
        requestBody.item_id = String(item_id).trim();
      }

      const res = await apiRequest(`/api/v1/trips/${encodeURIComponent(resolvedTripId)}/resolve-conflict`, {
        method: 'POST',
        body: requestBody
      });

      if (res?.updated_trip) {
        res.updated_trip = tripsService.saveActiveTrip(res.updated_trip);
        tripsService.syncTripIntoHistory(res.updated_trip);
      }
      const list = readStoredNotifications() || [];
      const target = list.find((n) => String(n.notification_id) === String(notification_id));
      if (target) {
        target.is_read = true;
        target.action_required = false;
        target.resolved = Boolean(res?.resolved ?? accept_alternative);
        writeStoredNotifications(list);
      }
      return {
        ...res,
        unread_count: typeof res?.unread_count === 'number' ? res.unread_count : computeUnreadCount(list),
        notifications: deepClone(list)
      };
    }

    const list = ensureMockNotifications(resolvedTripId);
    const notif = list.find((n) => n.notification_id === notification_id);
    if (!notif) {
      throw new ApiError({
        status: 404,
        code: 'NOT_FOUND',
        message: 'Không tìm thấy thông báo xung đột cần xử lý.'
      });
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
