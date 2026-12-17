/**
 * // Đường dẫn: frontend/src/js/services/expenses.service.js
 * TripWise - Group Expense Tracking & Greedy Net-Balance Debt Simplification Service
 * Hỗ trợ song song FastAPI Backend thật (GET/POST /api/v1/trips/{trip_id}/expenses)
 * và chế độ Mock độc lập (localStorage), xử lý chia tiền lẻ chính xác 100% không lệch 1đ.
 */

import { isMockApiEnabled } from '../core/config.js';
import { apiRequest, ApiError } from '../core/api-client.js';
import { groupService } from './group.service.js';
import { tripsService } from './trips.service.js';
import { MOCK_EXPENSES, MOCK_APPLIED_TRIP_ACTIVE } from './mock-data.js';

export const EXPENSES_STORE_PREFIX = 'tripwise_expenses_v1_';
export const SETTLEMENTS_STORE_PREFIX = 'tripwise_settlements_v1_';

export const EXPENSE_CATEGORIES = [
  { key: 'food', label: 'Ăn uống', color: '#DDA83B' },
  { key: 'accommodation', label: 'Lưu trú', color: '#2D4D32' },
  { key: 'transport', label: 'Di chuyển', color: '#CD7958' },
  { key: 'tickets', label: 'Vé tham quan', color: '#6799AD' },
  { key: 'shopping_cafe', label: 'Mua sắm / Cà phê', color: '#4F9A76' },
  { key: 'contingency', label: 'Dự phòng', color: '#B2A294' }
];

function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function getExpensesKey(tripId) {
  return `${EXPENSES_STORE_PREFIX}${tripId || 'default'}`;
}

function getSettlementsKey(tripId) {
  return `${SETTLEMENTS_STORE_PREFIX}${tripId || 'default'}`;
}

function readLocalJson(key) {
  if (typeof localStorage === 'undefined') return null;
  try {
    const raw = localStorage.getItem(key);
    return raw !== null ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function writeLocalJson(key, value) {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore storage quota errors
  }
}

export function getCategoryMeta(categoryKey) {
  const norm = String(categoryKey || '').toLowerCase().trim();
  const mapped = norm === 'activities' ? 'shopping_cafe' : norm;
  return EXPENSE_CATEGORIES.find((c) => c.key === mapped) || EXPENSE_CATEGORIES[EXPENSE_CATEGORIES.length - 1];
}

/**
 * Chia tiền đều theo nguyên tắc phân bổ phần dư nguyên (khớp 100% backend/budget_planner.py split_equal).
 * VD: 100.000 ₫ chia 3 người -> [33.334, 33.333, 33.333] -> Tổng = 100.000 ₫ chính xác tuyệt đối!
 * @param {number} amount - Số tiền VNĐ nguyên dương
 * @param {string[]} participantIds - Danh sách user_id tham gia chia
 * @returns {Array<{ user_id: string, owed_amount: number, is_settled: boolean }>}
 */
export function splitEqualExactVnd(amount, participantIds) {
  const safeAmount = Math.max(0, Math.round(Number(amount) || 0));
  const uniqueSorted = Array.from(new Set((Array.isArray(participantIds) ? participantIds : []).filter(Boolean))).sort();
  if (uniqueSorted.length === 0) return [];

  const n = uniqueSorted.length;
  const base = Math.floor(safeAmount / n);
  const remainder = safeAmount % n;

  return uniqueSorted.map((uid, idx) => ({
    user_id: uid,
    owed_amount: base + (idx < remainder ? 1 : 0),
    is_settled: false
  }));
}

/**
 * Chuẩn hóa 1 bản ghi khoản chi (tương thích cả Backend schema lẫn legacy spending.html record).
 */
function normalizeExpenseRecord(raw, members, tripId) {
  if (!raw || typeof raw !== 'object') return null;
  const memberIds = members.map((m) => m.user_id);
  const defaultPayerId = memberIds[0] || 'usr_01JTRIPWISE001';

  const amount = Math.max(0, Math.round(Number(raw.amount) || 0));
  const title = String(raw.title || raw.name || 'Khoản chi').trim();
  const payerId = raw.payer_id || defaultPayerId;
  const category = getCategoryMeta(raw.category).key;
  const splitType = raw.split_type === 'CUSTOM' ? 'CUSTOM' : 'EQUAL';

  let splits = [];
  if (Array.isArray(raw.splits) && raw.splits.length > 0) {
    splits = raw.splits.map((s) => ({
      user_id: s.user_id,
      owed_amount: Math.max(0, Math.round(Number(s.owed_amount ?? s.amount) || 0)),
      is_settled: Boolean(s.is_settled)
    }));
  } else {
    const pIds = Array.isArray(raw.participant_ids) && raw.participant_ids.length > 0
      ? raw.participant_ids
      : memberIds;
    splits = splitEqualExactVnd(amount, pIds);
  }

  return {
    expense_id: String(raw.expense_id || raw.id || `exp_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
    trip_id: raw.trip_id || tripId,
    payer_id: payerId,
    title,
    name: title, // Giữ alias tương thích ngược với budget.js
    amount,
    category,
    split_type: splitType,
    participant_ids: splits.map((s) => s.user_id),
    splits,
    created_at: raw.created_at || new Date().toISOString()
  };
}

/**
 * Thuật toán Tối giản hóa Công nợ (Greedy Net-Balance Settlement — khớp 100% backend/budget_planner.py).
 * Đảm bảo:
 * - Tổng net_amount toàn nhóm === 0 (0đ sai số)
 * - Tối đa (N - 1) giao dịch chuyển khoản giữa N thành viên
 * - Hỗ trợ đánh dấu "Đã thanh toán ✓" (Settle) theo settlement_id bền vững.
 *
 * @param {Array<object>} expenses
 * @param {Array<{ user_id: string, full_name: string, avatar_url?: string, role?: string }>} members
 * @param {Record<string, { settled_at: string, settled_amount: number }>} settledMap
 */
export function calculateMinimalSettlements(expenses = [], members = [], settledMap = {}) {
  const memberList = Array.isArray(members) && members.length > 0
    ? members
    : [{ user_id: 'usr_01JTRIPWISE001', full_name: 'Linh Nguyễn', role: 'OWNER' }];

  const memberById = new Map(memberList.map((m) => [m.user_id, m]));
  const paidByUser = new Map(memberList.map((m) => [m.user_id, 0]));
  const owedByUser = new Map(memberList.map((m) => [m.user_id, 0]));
  const netByUser = new Map(memberList.map((m) => [m.user_id, 0]));
  const byCategory = {};

  let totalExpenses = 0;

  (Array.isArray(expenses) ? expenses : []).forEach((exp) => {
    const amt = Math.max(0, Math.round(Number(exp?.amount) || 0));
    if (amt <= 0) return;

    totalExpenses += amt;
    const catKey = getCategoryMeta(exp.category).key;
    byCategory[catKey] = (byCategory[catKey] || 0) + amt;

    const payerId = exp.payer_id || memberList[0].user_id;
    if (!paidByUser.has(payerId)) {
      paidByUser.set(payerId, 0);
      owedByUser.set(payerId, 0);
      netByUser.set(payerId, 0);
      memberById.set(payerId, { user_id: payerId, full_name: exp.payer || 'Thành viên' });
    }
    paidByUser.set(payerId, paidByUser.get(payerId) + amt);

    const splits = Array.isArray(exp.splits) && exp.splits.length > 0
      ? exp.splits
      : splitEqualExactVnd(amt, exp.participant_ids || memberList.map((m) => m.user_id));

    splits.forEach((s) => {
      const uid = s.user_id;
      const owed = Math.max(0, Math.round(Number(s.owed_amount) || 0));
      if (!owedByUser.has(uid)) {
        paidByUser.set(uid, 0);
        owedByUser.set(uid, 0);
        netByUser.set(uid, 0);
        memberById.set(uid, { user_id: uid, full_name: 'Thành viên' });
      }
      owedByUser.set(uid, owedByUser.get(uid) + owed);

      if (!s.is_settled && uid !== payerId) {
        netByUser.set(uid, netByUser.get(uid) - owed);
        netByUser.set(payerId, netByUser.get(payerId) + owed);
      }
    });
  });

  // Tạo bảng số dư từng thành viên
  const balances = Array.from(memberById.values()).map((m) => ({
    user_id: m.user_id,
    full_name: m.full_name || 'Thành viên',
    role: m.role || 'MEMBER',
    total_paid: paidByUser.get(m.user_id) || 0,
    total_owed: owedByUser.get(m.user_id) || 0,
    net_amount: netByUser.get(m.user_id) || 0
  }));

  // Greedy netting: ghép người cần nhận lớn nhất với người cần trả lớn nhất
  const creditors = balances
    .filter((b) => b.net_amount > 0)
    .map((b) => ({ user_id: b.user_id, amount: b.net_amount }))
    .sort((a, b) => b.amount - a.amount || a.user_id.localeCompare(b.user_id));

  const debtors = balances
    .filter((b) => b.net_amount < 0)
    .map((b) => ({ user_id: b.user_id, amount: -b.net_amount }))
    .sort((a, b) => b.amount - a.amount || a.user_id.localeCompare(b.user_id));

  const transfers = [];
  let i = 0;
  let j = 0;

  while (i < debtors.length && j < creditors.length) {
    const debtor = debtors[i];
    const creditor = creditors[j];
    const transferAmt = Math.min(debtor.amount, creditor.amount);

    if (transferAmt > 0) {
      const settlementId = `stl_${debtor.user_id}__${creditor.user_id}`;
      const settledRec = settledMap && settledMap[settlementId];
      // Chỉ giữ trạng thái Đã thanh toán nếu khoản nợ hiện tại <= số tiền đã thanh toán
      const isSettled = Boolean(settledRec && settledRec.settled_amount >= transferAmt);

      transfers.push({
        settlement_id: settlementId,
        from_user_id: debtor.user_id,
        from_name: memberById.get(debtor.user_id)?.full_name || 'Thành viên',
        to_user_id: creditor.user_id,
        to_name: memberById.get(creditor.user_id)?.full_name || 'Thành viên',
        amount: transferAmt,
        is_settled: isSettled,
        settled_at: isSettled ? settledRec.settled_at : null
      });
    }

    debtor.amount -= transferAmt;
    creditor.amount -= transferAmt;
    if (debtor.amount <= 0) i += 1;
    if (creditor.amount <= 0) j += 1;
  }

  const netSumCheck = balances.reduce((acc, b) => acc + b.net_amount, 0);

  return {
    total_expenses: totalExpenses,
    by_category: byCategory,
    balances,
    transfers,
    unsettled_count: transfers.filter((t) => !t.is_settled).length,
    settled_count: transfers.filter((t) => t.is_settled).length,
    net_sum_zero: netSumCheck === 0
  };
}

function getResolvedTripContext(explicitTripId = '') {
  const active = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || (isMockApiEnabled() ? MOCK_APPLIED_TRIP_ACTIVE : null);
  const tripId = explicitTripId || active?.trip_id || (isMockApiEnabled() ? MOCK_APPLIED_TRIP_ACTIVE.trip_id : '');
  const members = tripId ? groupService.getTripMembers(tripId) : [];
  return { tripId, trip: active, members };
}

function ensureLocalExpenses(tripId, members) {
  const key = getExpensesKey(tripId);
  const stored = readLocalJson(key);
  if (Array.isArray(stored)) {
    return stored.map((item) => normalizeExpenseRecord(item, members, tripId)).filter(Boolean);
  }
  // Lần đầu mở ở Mock Mode: nạp bộ khoản chi mẫu đồng bộ thành viên
  const seeded = deepClone(MOCK_EXPENSES).map((exp) => {
    const cloned = { ...exp, trip_id: tripId };
    // Nếu OWNER đổi tên/id qua đăng nhập mới, map payer_id/splits về thành viên đầu tiên
    if (members.length > 0 && !members.some((m) => m.user_id === cloned.payer_id)) {
      const oldId = cloned.payer_id;
      const ownerId = members[0].user_id;
      cloned.payer_id = ownerId;
      cloned.participant_ids = (cloned.participant_ids || []).map((id) => (id === oldId ? ownerId : id));
      cloned.splits = (cloned.splits || []).map((s) => (s.user_id === oldId ? { ...s, user_id: ownerId } : s));
    }
    return normalizeExpenseRecord(cloned, members, tripId);
  });
  writeLocalJson(key, seeded);
  return seeded;
}

function readSettledMap(tripId) {
  const raw = readLocalJson(getSettlementsKey(tripId));
  return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
}

export const expensesService = {
  /**
   * Lấy danh sách khoản chi + bảng tối giản công nợ (GET /api/v1/trips/{trip_id}/expenses)
   */
  async fetchTripExpenses(explicitTripId = '') {
    const { tripId, trip, members } = getResolvedTripContext(explicitTripId);
    const settledMap = readSettledMap(tripId);

    if (isMockApiEnabled()) {
      const expenses = ensureLocalExpenses(tripId, members);
      const calc = calculateMinimalSettlements(expenses, members, settledMap);
      const totalBudget = Number(trip?.budget_summary?.total_budget) || 0;
      return {
        trip_id: tripId,
        currency: 'VND',
        total_budget: totalBudget,
        remaining_budget: totalBudget - calc.total_expenses,
        expenses,
        members,
        ...calc
      };
    }

    if (!tripId) {
      return {
        trip_id: '',
        currency: 'VND',
        total_budget: 0,
        remaining_budget: 0,
        expenses: [],
        members: [],
        ...calculateMinimalSettlements([], [], {})
      };
    }

    const remote = await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}/expenses`, { method: 'GET' });
    const remoteMembers = Array.isArray(remote?.members) && remote.members.length > 0 ? remote.members : members;
    const expenses = (Array.isArray(remote?.expenses) ? remote.expenses : [])
      .map((e) => normalizeExpenseRecord(e, remoteMembers, tripId))
      .filter(Boolean);

    // Đồng bộ trạng thái đã thanh toán (settlements) trực tiếp từ server (nếu API trả về)
    const serverSettledMap = {};
    let hasServerSettlementFlags = false;
    const serverTransferList = Array.isArray(remote?.settlements)
      ? remote.settlements
      : Array.isArray(remote?.transfers)
        ? remote.transfers
        : [];

    serverTransferList.forEach((tr) => {
      if (!tr || typeof tr !== 'object') return;
      const fromId = tr.from_user_id || tr.from_user || '';
      const toId = tr.to_user_id || tr.to_user || '';
      const sid = tr.settlement_id || tr.id || (fromId && toId ? `stl_${fromId}__${toId}` : '');
      if (typeof tr.is_settled === 'boolean') {
        hasServerSettlementFlags = true;
      }
      if (sid && tr.is_settled) {
        serverSettledMap[sid] = {
          settled_at: tr.settled_at || new Date().toISOString(),
          settled_amount: Math.max(0, Math.round(Number(tr.amount) || 0))
        };
      }
    });

    const effectiveSettledMap = hasServerSettlementFlags ? serverSettledMap : settledMap;
    writeLocalJson(getExpensesKey(tripId), expenses);
    if (hasServerSettlementFlags) {
      writeLocalJson(getSettlementsKey(tripId), serverSettledMap);
    }

    const calc = calculateMinimalSettlements(expenses, remoteMembers, effectiveSettledMap);

    // Nếu server trả về danh sách transfers kèm settlement_id riêng -> ánh xạ lại ID & trạng thái chính xác
    if (serverTransferList.length > 0) {
      const serverByPair = new Map();
      serverTransferList.forEach((tr) => {
        const pairKey = `${tr.from_user_id || tr.from_user}__${tr.to_user_id || tr.to_user}`;
        serverByPair.set(pairKey, tr);
      });
      calc.transfers = calc.transfers.map((t) => {
        const matched = serverByPair.get(`${t.from_user_id}__${t.to_user_id}`);
        if (!matched) return t;
        const resolvedId = String(matched.settlement_id || matched.id || t.settlement_id);
        const resolvedSettled = typeof matched.is_settled === 'boolean' ? matched.is_settled : t.is_settled;
        return {
          ...t,
          settlement_id: resolvedId,
          is_settled: resolvedSettled,
          settled_at: resolvedSettled ? (matched.settled_at || t.settled_at) : null
        };
      });
      calc.unsettled_count = calc.transfers.filter((t) => !t.is_settled).length;
      calc.settled_count = calc.transfers.filter((t) => t.is_settled).length;
    }

    const totalBudget = Number(remote?.total_budget ?? trip?.budget_summary?.total_budget) || 0;
    const totalExpenses = Number.isFinite(Number(remote?.total_expenses))
      ? Math.max(0, Math.round(Number(remote.total_expenses)))
      : calc.total_expenses;
    return {
      trip_id: tripId,
      currency: remote?.currency || 'VND',
      total_budget: totalBudget,
      remaining_budget: totalBudget - totalExpenses,
      expenses,
      members: remoteMembers,
      ...calc,
      total_expenses: totalExpenses
    };
  },

  /**
   * Thêm khoản chi mới (POST /api/v1/trips/{trip_id}/expenses)
   */
  async createTripExpense(explicitTripId, payload) {
    const { tripId, members } = getResolvedTripContext(explicitTripId);
    const title = String(payload?.title || '').trim();
    const amount = Math.round(Number(payload?.amount));
    const category = getCategoryMeta(payload?.category).key;
    const payerId = payload?.payer_id || members[0]?.user_id;
    const participantIds = Array.from(new Set((payload?.participant_ids || []).filter(Boolean)));

    if (!title) {
      throw new ApiError({ status: 422, code: 'VALIDATION_ERROR', message: 'Vui lòng nhập tên / mô tả khoản chi.' });
    }
    if (!Number.isFinite(amount) || amount <= 0) {
      throw new ApiError({ status: 422, code: 'VALIDATION_ERROR', message: 'Số tiền khoản chi phải lớn hơn 0 ₫.' });
    }
    if (participantIds.length === 0) {
      throw new ApiError({ status: 422, code: 'VALIDATION_ERROR', message: 'Vui lòng chọn ít nhất 1 thành viên tham gia chia tiền.' });
    }

    if (isMockApiEnabled()) {
      const existing = ensureLocalExpenses(tripId, members);
      const splits = splitEqualExactVnd(amount, participantIds);
      const newExpense = normalizeExpenseRecord(
        {
          expense_id: `exp_${Date.now()}`,
          trip_id: tripId,
          payer_id: payerId,
          title,
          amount,
          category,
          split_type: 'EQUAL',
          participant_ids: participantIds,
          splits,
          created_at: new Date().toISOString()
        },
        members,
        tripId
      );

      const nextList = [newExpense, ...existing];
      writeLocalJson(getExpensesKey(tripId), nextList);

      const summary = await this.fetchTripExpenses(tripId);
      return { expense: newExpense, ...summary };
    }

    const body = {
      title,
      amount,
      payer_id: payerId,
      category,
      split_type: 'EQUAL',
      participant_ids: participantIds
    };

    const res = await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}/expenses`, {
      method: 'POST',
      body
    });
    const summary = await this.fetchTripExpenses(tripId);
    return { expense: res?.expense || summary.expenses[0], ...summary };
  },

  /**
   * Xóa khoản chi & tính lại công nợ
   */
  async deleteTripExpense(explicitTripId, expenseId) {
    const { tripId, members } = getResolvedTripContext(explicitTripId);
    if (!isMockApiEnabled()) {
      if (!tripId) {
        throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy chuyến đi để xóa khoản chi.' });
      }
      try {
        await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}/expenses/${encodeURIComponent(expenseId)}`, {
          method: 'DELETE'
        });
      } catch (err) {
        if (err?.status === 404 || err?.status === 405) {
          throw new ApiError({
            status: err.status,
            code: err.code || 'METHOD_NOT_ALLOWED',
            message: 'Máy chủ hiện chưa hỗ trợ xóa khoản chi này. Khoản chi chưa bị xóa.'
          });
        }
        throw err;
      }
      return this.fetchTripExpenses(tripId);
    }

    const existing = ensureLocalExpenses(tripId, members);
    const nextList = existing.filter((e) => String(e.expense_id) !== String(expenseId));
    writeLocalJson(getExpensesKey(tripId), nextList);
    return this.fetchTripExpenses(tripId);
  },

  /**
   * Đánh dấu cặp công nợ đã thanh toán (Settle) — chờ API xác nhận thành công trước khi cập nhật UI
   */
  async settleDebt(explicitTripId, settlementId, transferAmount = 0, meta = {}) {
    const { tripId } = getResolvedTripContext(explicitTripId);
    const settledMap = readSettledMap(tripId);

    if (!isMockApiEnabled()) {
      if (!tripId) {
        throw new ApiError({ status: 404, code: 'NOT_FOUND', message: 'Không tìm thấy chuyến đi để tất toán công nợ.' });
      }
      try {
        await apiRequest(`/api/v1/trips/${encodeURIComponent(tripId)}/settlements/${encodeURIComponent(settlementId)}`, {
          method: 'PATCH',
          body: {
            is_settled: true,
            amount: Math.max(0, Math.round(Number(transferAmount) || 0)),
            ...(meta?.from_user_id ? { from_user_id: meta.from_user_id } : {}),
            ...(meta?.to_user_id ? { to_user_id: meta.to_user_id } : {})
          }
        });
      } catch (err) {
        if (err?.status === 404 || err?.status === 405) {
          throw new ApiError({
            status: err.status,
            code: err.code || 'METHOD_NOT_ALLOWED',
            message: 'Máy chủ hiện chưa hỗ trợ xác nhận tất toán công nợ (PATCH /settlements).'
          });
        }
        throw err;
      }
      // Chỉ cập nhật cache & đọc lại trạng thái chính thức sau khi API trả về 2xx
      settledMap[settlementId] = {
        settled_at: new Date().toISOString(),
        settled_amount: Math.max(0, Math.round(Number(transferAmount) || 0))
      };
      writeLocalJson(getSettlementsKey(tripId), settledMap);
      return this.fetchTripExpenses(tripId);
    }

    settledMap[settlementId] = {
      settled_at: new Date().toISOString(),
      settled_amount: Math.max(0, Math.round(Number(transferAmount) || 0))
    };
    writeLocalJson(getSettlementsKey(tripId), settledMap);
    return this.fetchTripExpenses(tripId);
  }
};
