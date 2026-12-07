/**
 * // Đường dẫn: frontend/src/js/services/group.service.js
 * TripWise - Group Collaboration Service (Invite QR/Link + Join by Invite Code + Members Store)
 * Hỗ trợ song song Mock Mode (localStorage) và FastAPI Backend thật.
 */

import { isMockApiEnabled } from '../core/config.js';
import { apiRequest, ApiError } from '../core/api-client.js';
import { getCurrentUser } from '../core/auth-storage.js';
import { MOCK_GROUP_INVITE, MOCK_APPLIED_TRIP_ACTIVE } from './mock-data.js';
import { tripsService } from './trips.service.js';

const GROUP_STORE_KEY = 'tripwise_group_invites_v1';

function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function readGroupStore() {
  if (typeof localStorage === 'undefined') return {};
  try {
    const raw = localStorage.getItem(GROUP_STORE_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function writeGroupStore(store) {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(GROUP_STORE_KEY, JSON.stringify(store));
  } catch {
    // Ignore quota errors
  }
}

function buildWebJoinUrl(inviteCode) {
  const code = encodeURIComponent(String(inviteCode || 'TW-DL88').trim().toUpperCase());
  if (typeof window !== 'undefined' && window.location && /^https?:$/i.test(window.location.protocol)) {
    const base = window.location.href.split('?')[0].replace(/[^/]+$/, 'home.html');
    return `${base}?join_code=${code}`;
  }
  return `https://tripwise.app/join/${code}`;
}

function ensureMockGroupRecord(tripId) {
  const activeTrip = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
  const resolvedTripId = tripId || activeTrip.trip_id || MOCK_GROUP_INVITE.trip_id;
  const store = readGroupStore();

  if (!store[resolvedTripId]) {
    const seeded = deepClone(MOCK_GROUP_INVITE);
    seeded.trip_id = resolvedTripId;
    seeded.invite_link = buildWebJoinUrl(seeded.invite_code);
    seeded.deep_link = `tripwise://join/${seeded.invite_code}`;
    store[resolvedTripId] = seeded;
    writeGroupStore(store);
  } else {
    store[resolvedTripId].invite_link = buildWebJoinUrl(store[resolvedTripId].invite_code);
    writeGroupStore(store);
  }

  return store[resolvedTripId];
}

export const groupService = {
  /**
   * Tạo hoặc lấy thông tin lời mời nhóm (POST /api/v1/trips/{trip_id}/invite)
   */
  async createOrGetInvite(tripId) {
    const activeTrip = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
    const resolvedTripId = tripId || activeTrip.trip_id;

    if (isMockApiEnabled()) {
      const record = ensureMockGroupRecord(resolvedTripId);
      return deepClone(record);
    }

    const data = await apiRequest(`/api/v1/trips/${encodeURIComponent(resolvedTripId)}/invite`, {
      method: 'POST',
      body: {}
    });

    const store = readGroupStore();
    store[resolvedTripId] = data;
    writeGroupStore(store);
    return data;
  },

  /**
   * Lấy danh sách thành viên hiện tại của chuyến đi (từ cache localStorage hoặc Mock mặc định)
   */
  getTripMembers(tripId) {
    const record = ensureMockGroupRecord(tripId);
    return deepClone(record.members || []);
  },

  /**
   * Tham gia chuyến đi nhóm qua mã mời (POST /api/v1/trips/join/{invite_code})
   */
  async joinTripByCode(inviteCode) {
    const cleanCode = String(inviteCode || '').trim().toUpperCase();
    if (!cleanCode || cleanCode.length < 4) {
      throw new ApiError({
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'Vui lòng nhập mã mời hợp lệ (ví dụ: TW-DL88).'
      });
    }

    if (isMockApiEnabled()) {
      const activeTrip = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
      const store = readGroupStore();

      // Tìm bản ghi khớp mã mời trong store hoặc khởi tạo cho activeTrip nếu là mã chuẩn TW-DL88 / TW-*
      let targetTripId = Object.keys(store).find(
        (tid) => String(store[tid]?.invite_code || '').toUpperCase() === cleanCode
      );

      if (!targetTripId) {
        if (cleanCode === MOCK_GROUP_INVITE.invite_code || /^TW-[A-Z0-9]{3,8}$/.test(cleanCode)) {
          const rec = ensureMockGroupRecord(activeTrip.trip_id);
          if (cleanCode !== rec.invite_code) {
            rec.invite_code = cleanCode;
            rec.invite_link = buildWebJoinUrl(cleanCode);
            rec.deep_link = `tripwise://join/${cleanCode}`;
            store[rec.trip_id] = rec;
            writeGroupStore(store);
          }
          targetTripId = rec.trip_id;
        } else {
          throw new ApiError({
            status: 404,
            code: 'NOT_FOUND',
            message: `Mã mời "${cleanCode}" không tồn tại hoặc đã hết hạn. Thử mã mẫu: TW-DL88.`
          });
        }
      }

      const freshStore = readGroupStore();
      const record = freshStore[targetTripId] || ensureMockGroupRecord(targetTripId);
      const currentUser = getCurrentUser();

      const candidateMember = currentUser
        ? {
            user_id: currentUser.user_id || `usr_${Date.now()}`,
            full_name: currentUser.full_name || currentUser.name || 'Thành viên mới',
            avatar_url: currentUser.avatar_url || '../../images/avatars/render_1376_4347.png',
            role: 'MEMBER',
            joined_at: new Date().toISOString()
          }
        : {
            user_id: `usr_guest_${Date.now()}`,
            full_name: 'Bạn đồng hành mới',
            avatar_url: '../../images/avatars/render_1376_4347.png',
            role: 'MEMBER',
            joined_at: new Date().toISOString()
          };

      const alreadyMember = (record.members || []).some(
        (m) => m.user_id === candidateMember.user_id || m.full_name === candidateMember.full_name
      );

      let addedNew = false;
      if (!alreadyMember) {
        record.members = [...(record.members || []), candidateMember];
        freshStore[targetTripId] = record;
        writeGroupStore(freshStore);
        addedNew = true;
      }

      // Đồng bộ chuyến đi nhóm vào active trip để người dùng xem ngay
      const syncedTrip = deepClone(activeTrip);
      syncedTrip.trip_id = targetTripId;
      syncedTrip.status = 'ACTIVE';
      syncedTrip.num_people = Math.max(syncedTrip.num_people || 1, record.members.length);
      tripsService.saveActiveTrip(syncedTrip);

      return {
        trip_id: targetTripId,
        joined: true,
        already_member: alreadyMember,
        added_new: addedNew,
        trip_summary: {
          trip_id: syncedTrip.trip_id,
          status: syncedTrip.status,
          title: syncedTrip.title,
          destination: syncedTrip.destination,
          cover_image_url: syncedTrip.cover_image_url || '../../images/destinations/dest_dalat.png',
          start_date: syncedTrip.start_date,
          end_date: syncedTrip.end_date,
          num_people: syncedTrip.num_people,
          days_count: syncedTrip.days?.length || 3
        },
        members: deepClone(record.members)
      };
    }

    const res = await apiRequest(`/api/v1/trips/join/${encodeURIComponent(cleanCode)}`, {
      method: 'POST',
      body: {}
    });

    if (res?.trip_id && Array.isArray(res.members)) {
      const store = readGroupStore();
      store[res.trip_id] = {
        ...(store[res.trip_id] || {}),
        trip_id: res.trip_id,
        invite_code: cleanCode,
        invite_link: buildWebJoinUrl(cleanCode),
        members: res.members
      };
      writeGroupStore(store);
    }

    return res;
  }
};
