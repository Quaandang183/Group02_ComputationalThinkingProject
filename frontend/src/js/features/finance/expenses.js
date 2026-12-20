/**
 * // Đường dẫn: frontend/src/js/features/finance/expenses.js
 * TripWise - Group Expense Tracker, Exact Remainder Splitting & Debt Simplification UI
 * Tích hợp trực tiếp vào src/screens/finance/budget.html (ô Tổng thực tế đã chi, Popup Thêm khoản chi mới & Ai trả cho ai).
 */

import { requireAuth } from '../../core/auth-storage.js';
import { tripsService } from '../../services/trips.service.js';
import {
  expensesService,
  EXPENSE_CATEGORIES,
  splitEqualExactVnd
} from '../../services/expenses.service.js';
import {
  renderLoadingState,
  clearLoadingState,
  renderEmptyState,
  renderErrorState,
  showToast,
  setButtonLoading
} from '../../components/ui-state.js';

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatVnd(amount) {
  const num = Number(amount);
  if (!Number.isFinite(num)) return '0 ₫';
  const sign = num < 0 ? '-' : '';
  const rounded = Math.round(Math.abs(num));
  return `${sign}${rounded.toString().replace(/\B(?=(\d{3})+(?!\d))/g, '.')} ₫`;
}

function formatExpenseTime(isoStr) {
  if (!isoStr) return 'Vừa xong';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return '';
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  const mo = String(d.getMonth() + 1).padStart(2, '0');
  return `${hh}:${mm} · ${dd}/${mo}`;
}

function parseDigits(val) {
  const cleaned = String(val || '').replace(/\D/g, '').slice(0, 12);
  return cleaned ? parseInt(cleaned, 10) : 0;
}

/**
 * Khởi tạo bộ điều khiển Khoản chi thực tế + Popup Thêm khoản chi + Tối giản công nợ trên budget.html.
 * @param {{
 *   getTripId?: () => string,
 *   onExpensesUpdated?: (payload: { tripId: string, summary: any }) => void
 * }} [options]
 */
export function createExpensesController(options = {}) {
  const form = document.getElementById('formAddExpense');
  const nameInput = document.getElementById('inputExpenseName');
  const amountInput = document.getElementById('inputExpenseAmount');
  const categorySelect = document.getElementById('selectExpenseCategory');
  const categoryChipsWrap = document.getElementById('expenseCatChips');
  const payerSelect = document.getElementById('selectExpensePayer');
  const participantsWrap = document.getElementById('expenseParticipantsWrap');
  const btnToggleAll = document.getElementById('btnToggleAllParticipants');
  const splitPreviewEl = document.getElementById('expenseSplitPreview');
  const formErrorEl = document.getElementById('expenseFormError');
  const btnSubmit = document.getElementById('btnSubmitExpense');

  // Integrated Popup Modal & Summary Card Controls (budget.html)
  const modalAddExpense = document.getElementById('modalAddExpense');
  const btnOpenAddModal = document.getElementById('btnOpenAddExpenseModal');
  const btnCloseAddModal = document.getElementById('btnCloseAddExpenseModal');
  const modalSplitDetail = document.getElementById('modalSplitDetail');
  const btnOpenSplitDetailModal = document.getElementById('btnOpenSplitDetailModal');
  const btnCloseSplitDetailModal = document.getElementById('btnCloseSplitDetailModal');
  const actualSectionEl = document.getElementById('budgetActualSection');
  const btnToggleCollapse = document.getElementById('btnToggleActualCollapse');

  const membersPillEl = document.getElementById('spendingMembersPill');
  const labelCount = document.getElementById('labelExpenseCount');
  const actualPerPersonEl = document.getElementById('budgetActualPerPersonVal');
  const settlementsListEl = document.getElementById('spendingSettlementsList');
  const balancesListEl = document.getElementById('spendingBalancesList');
  const recordedBadgeEl = document.getElementById('recordedExpensesBadge');
  const recordedListEl = document.getElementById('recordedExpensesList');

  if (!form || !nameInput || !amountInput) {
    return {
      setTripAndSummary: () => {},
      loadExpenses: async () => {},
      openAddModal: () => {},
      closeAddModal: () => {}
    };
  }

  let resolvedTripId = '';
  let currentSummary = null;
  let currentMembers = [];
  let selectedParticipants = new Set();
  let isCollapsed = true;

  function syncCategoryChips(activeKey) {
    if (!categoryChipsWrap) return;
    const key = activeKey || categorySelect?.value || 'food';
    categoryChipsWrap.querySelectorAll('.expense-cat-chip').forEach((chip) => {
      const isMatch = chip.dataset.expenseCat === key;
      chip.classList.toggle('active', isMatch);
      chip.setAttribute('aria-pressed', isMatch ? 'true' : 'false');
    });
  }

  if (categorySelect) {
    categorySelect.innerHTML = EXPENSE_CATEGORIES.map(
      (c) => `<option value="${escapeHtml(c.key)}">${escapeHtml(c.label)}</option>`
    ).join('');
    categorySelect.addEventListener('change', () => syncCategoryChips(categorySelect.value));
  }

  if (categoryChipsWrap) {
    categoryChipsWrap.innerHTML = EXPENSE_CATEGORIES.map(
      (c, idx) =>
        `<button type="button" class="expense-cat-chip ${idx === 0 ? 'active' : ''}" data-expense-cat="${escapeHtml(c.key)}" aria-pressed="${idx === 0 ? 'true' : 'false'}">${escapeHtml(c.label)}</button>`
    ).join('');
    categoryChipsWrap.querySelectorAll('.expense-cat-chip').forEach((chip) => {
      chip.addEventListener('click', () => {
        const key = chip.dataset.expenseCat || 'food';
        if (categorySelect) categorySelect.value = key;
        syncCategoryChips(key);
        showFormError('');
      });
    });
  }

  function getActiveTripId() {
    if (typeof options.getTripId === 'function') {
      const id = options.getTripId();
      if (id) {
        resolvedTripId = id;
        return id;
      }
    }
    if (resolvedTripId) return resolvedTripId;
    const active = tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip();
    return active?.trip_id || '';
  }

  function showFormError(msg) {
    if (!formErrorEl) return;
    if (!msg) {
      formErrorEl.style.display = 'none';
      formErrorEl.textContent = '';
      return;
    }
    formErrorEl.textContent = msg;
    formErrorEl.style.display = 'block';
  }

  function setCollapseState(collapsed) {
    isCollapsed = Boolean(collapsed);
    if (actualSectionEl) {
      actualSectionEl.classList.toggle('is-collapsed', isCollapsed);
    }
    if (btnToggleCollapse) {
      btnToggleCollapse.setAttribute('aria-expanded', isCollapsed ? 'false' : 'true');
      btnToggleCollapse.setAttribute(
        'title',
        isCollapsed ? 'Mở rộng danh sách khoản chi' : 'Thu gọn danh sách khoản chi'
      );
      btnToggleCollapse.setAttribute(
        'aria-label',
        isCollapsed ? 'Mở rộng danh sách khoản chi' : 'Thu gọn danh sách khoản chi'
      );
    }
  }

  function openAddModal() {
    if (!modalAddExpense) return;
    showFormError('');
    if (currentMembers.length === 0) {
      renderPayerAndParticipants([]);
    }
    syncCategoryChips(categorySelect?.value || 'food');
    updateSplitPreview();
    modalAddExpense.classList.add('active');
    modalAddExpense.setAttribute('aria-hidden', 'false');
    setTimeout(() => nameInput?.focus(), 60);
  }

  function closeAddModal() {
    if (!modalAddExpense) return;
    modalAddExpense.classList.remove('active');
    modalAddExpense.setAttribute('aria-hidden', 'true');
    showFormError('');
  }

  function openSplitDetailModal() {
    if (!modalSplitDetail) return;
    modalSplitDetail.classList.add('active');
    modalSplitDetail.setAttribute('aria-hidden', 'false');
  }

  function closeSplitDetailModal() {
    if (!modalSplitDetail) return;
    modalSplitDetail.classList.remove('active');
    modalSplitDetail.setAttribute('aria-hidden', 'true');
  }

  function updateSplitPreview() {
    if (!splitPreviewEl) return;
    const amt = parseDigits(amountInput.value);
    const chosenIds = Array.from(selectedParticipants);
    if (amt <= 0 || chosenIds.length === 0) {
      splitPreviewEl.textContent =
        chosenIds.length === 0
          ? 'Chọn ít nhất 1 thành viên để tính phần chia.'
          : 'Nhập số tiền để xem mức chia chính xác từng người.';
      return;
    }

    const splits = splitEqualExactVnd(amt, chosenIds);
    const amounts = splits.map((s) => s.owed_amount);
    const minShare = Math.min(...amounts);
    const maxShare = Math.max(...amounts);

    if (minShare === maxShare) {
      splitPreviewEl.textContent = `Chia đều ${chosenIds.length} người: ${formatVnd(minShare)}/người (Tổng ${formatVnd(amt)})`;
    } else {
      const detailText = amounts.map((a) => formatVnd(a)).join(' + ');
      splitPreviewEl.textContent = `Chia lẻ chính xác (${chosenIds.length} người): ${detailText} = ${formatVnd(amt)}`;
    }
  }

  function syncToggleAllLabel() {
    if (!btnToggleAll) return;
    const allSelected = currentMembers.length > 0 && selectedParticipants.size === currentMembers.length;
    btnToggleAll.textContent = allSelected ? 'Bỏ chọn tất cả' : 'Chọn tất cả';
  }

  function renderParticipantsCheckboxes() {
    if (!participantsWrap) return;
    participantsWrap.innerHTML = currentMembers
      .map((m) => {
        const isChecked = selectedParticipants.has(m.user_id);
        return `
          <label class="spending-participant-chip ${isChecked ? 'is-selected' : ''}" data-participant-chip="${escapeHtml(m.user_id)}">
            <input type="checkbox" class="spending-participant-cb" value="${escapeHtml(m.user_id)}" ${isChecked ? 'checked' : ''}>
            <span>${escapeHtml(m.full_name)}</span>
          </label>
        `;
      })
      .join('');

    participantsWrap.querySelectorAll('.spending-participant-cb').forEach((cb) => {
      cb.addEventListener('change', () => {
        if (cb.checked) selectedParticipants.add(cb.value);
        else selectedParticipants.delete(cb.value);
        cb.closest('.spending-participant-chip')?.classList.toggle('is-selected', cb.checked);
        syncToggleAllLabel();
        showFormError('');
        updateSplitPreview();
      });
    });

    syncToggleAllLabel();
    updateSplitPreview();
  }

  function renderPayerAndParticipants(members) {
    const prevPayer = payerSelect?.value;
    currentMembers =
      Array.isArray(members) && members.length > 0
        ? members
        : [{ user_id: 'usr_01JTRIPWISE001', full_name: 'Linh Nguyễn', role: 'OWNER' }];

    if (payerSelect) {
      payerSelect.innerHTML = currentMembers
        .map(
          (m) =>
            `<option value="${escapeHtml(m.user_id)}">${escapeHtml(m.full_name)}${m.role === 'OWNER' ? ' (Trưởng nhóm)' : ''}</option>`
        )
        .join('');
      if (prevPayer && currentMembers.some((m) => m.user_id === prevPayer)) {
        payerSelect.value = prevPayer;
      }
    }

    if (selectedParticipants.size === 0) {
      currentMembers.forEach((m) => selectedParticipants.add(m.user_id));
    } else {
      const validIds = new Set(currentMembers.map((m) => m.user_id));
      selectedParticipants = new Set(Array.from(selectedParticipants).filter((id) => validIds.has(id)));
      if (selectedParticipants.size === 0) {
        currentMembers.forEach((m) => selectedParticipants.add(m.user_id));
      }
    }

    renderParticipantsCheckboxes();
  }

  function notifyUpdated(summary) {
    const tid = getActiveTripId();
    if (typeof options.onExpensesUpdated === 'function') {
      options.onExpensesUpdated({ tripId: tid, summary });
    }
    document.dispatchEvent(new CustomEvent('tripwise:expenses-updated', { detail: { tripId: tid, summary } }));
  }

  function renderSummaryUI(summary) {
    if (!summary) return;
    currentSummary = summary;
    const members = summary.members || [];
    const memberNameById = new Map(members.map((m) => [m.user_id, m.full_name || 'Thành viên']));
    const expenses = Array.isArray(summary.expenses) ? summary.expenses : [];
    const transfers = Array.isArray(summary.transfers) ? summary.transfers : [];
    const balances = Array.isArray(summary.balances) ? summary.balances : [];

    renderPayerAndParticipants(members);

    if (membersPillEl) membersPillEl.textContent = `${members.length} thành viên`;
    if (labelCount) labelCount.textContent = `${expenses.length} khoản chi`;
    if (actualPerPersonEl) {
      const divisor = members.length > 0 ? members.length : 1;
      const perPersonActual = Math.round((Number(summary.total_expenses) || 0) / divisor);
      actualPerPersonEl.textContent = formatVnd(perPersonActual);
    }
    if (recordedBadgeEl) recordedBadgeEl.textContent = `${expenses.length} mục`;

    // 1. Render "Ai trả cho ai" (Minimal Settlements)
    if (settlementsListEl) {
      clearLoadingState(settlementsListEl);
      if (expenses.length === 0) {
        settlementsListEl.innerHTML = `
          <div class="spending-notice-box" style="margin-top: 0;">
            <div class="spending-notice-title">Chưa có khoản cần thanh toán</div>
            <div class="spending-notice-desc">Bấm nút + để thêm khoản chi đầu tiên, hệ thống sẽ tự động tối giản công nợ nhóm.</div>
          </div>
        `;
      } else if (transfers.length === 0) {
        settlementsListEl.innerHTML = `
          <div class="spending-notice-box is-balanced" style="margin-top: 0;">
            <div class="spending-notice-title">✓ Mọi khoản chi đã cân bằng hoàn hảo</div>
            <div class="spending-notice-desc">Không có thành viên nào cần chuyển khoản thêm.</div>
          </div>
        `;
      } else {
        settlementsListEl.innerHTML = transfers
          .map(
            (t) => `
          <div class="spending-settlement-row ${t.is_settled ? 'is-settled' : ''}" data-settlement-id="${escapeHtml(t.settlement_id)}">
            <div class="spending-settlement-info">
              <div class="spending-settlement-pair">
                <strong>${escapeHtml(t.from_name)}</strong>
                <span class="spending-arrow" aria-hidden="true">→</span>
                <strong>${escapeHtml(t.to_name)}</strong>
              </div>
              <div class="spending-settlement-amount">${escapeHtml(formatVnd(t.amount))}</div>
            </div>
            <div class="spending-settlement-action">
              ${
                t.is_settled
                  ? `<span class="spending-settled-pill" data-settled-badge="${escapeHtml(t.settlement_id)}">Đã thanh toán ✓</span>`
                  : `<button type="button" class="btn-settle-debt" data-settle-id="${escapeHtml(t.settlement_id)}" data-settle-amount="${t.amount}" data-settle-from="${escapeHtml(t.from_user_id)}" data-settle-to="${escapeHtml(t.to_user_id)}">Đánh dấu đã trả</button>`
              }
            </div>
          </div>
        `
          )
          .join('');

        settlementsListEl.querySelectorAll('.btn-settle-debt').forEach((btn) => {
          btn.addEventListener('click', async () => {
            const tid = getActiveTripId();
            const stlId = btn.dataset.settleId;
            const stlAmt = Number(btn.dataset.settleAmount) || 0;
            const fromUserId = btn.dataset.settleFrom || '';
            const toUserId = btn.dataset.settleTo || '';
            showFormError('');
            setButtonLoading(btn, true, 'Đang lưu...');
            try {
              const updated = await expensesService.settleDebt(tid, stlId, stlAmt, {
                from_user_id: fromUserId,
                to_user_id: toUserId
              });
              renderSummaryUI(updated);
              notifyUpdated(updated);
              showToast('Đã đánh dấu thanh toán thành công ✓', 'success', 2400);
            } catch (err) {
              setButtonLoading(btn, false);
              const errMsg = err?.message || 'Không thể cập nhật trạng thái thanh toán. Vui lòng thử lại.';
              showFormError(errMsg);
              showToast(errMsg, 'error', 3600);
            }
          });
        });
      }
    }

    // 2. Render Per-Member Balances
    if (balancesListEl) {
      balancesListEl.innerHTML = balances
        .map((b, idx) => {
          const net = Math.round(Number(b.net_amount) || 0);
          const netClass = net > 0 ? 'is-positive' : net < 0 ? 'is-negative' : 'is-neutral';
          const netLabel =
            net > 0 ? `Nhận lại +${formatVnd(net)}` : net < 0 ? `Cần trả ${formatVnd(Math.abs(net))}` : 'Đã cân bằng (0 ₫)';
          return `
            ${idx > 0 ? '<div class="spending-row-divider"></div>' : ''}
            <div class="spending-person-row" data-balance-user="${escapeHtml(b.user_id)}">
              <div class="spending-person-left">
                <div class="spending-person-name">${escapeHtml(b.full_name)}</div>
                <div class="spending-person-paid">Đã trả: ${escapeHtml(formatVnd(b.total_paid))} · Phần chia: ${escapeHtml(formatVnd(b.total_owed))}</div>
              </div>
              <div class="spending-share-col">
                <span class="spending-net-pill ${netClass}">${escapeHtml(netLabel)}</span>
              </div>
            </div>
          `;
        })
        .join('');
    }

    // 3. Render Recorded Expenses List (bên trong thẻ Tổng thực tế đã chi trên budget.html)
    if (recordedListEl) {
      clearLoadingState(recordedListEl);
      if (expenses.length === 0) {
        renderEmptyState(recordedListEl, {
          title: 'Chưa có khoản chi nào',
          description: 'Bấm nút + phía trên để ghi nhận khoản chi thực tế đầu tiên.',
          icon: 'wallet',
          compact: true
        });
      } else {
        recordedListEl.innerHTML = expenses
          .map((exp) => {
            const payerName = memberNameById.get(exp.payer_id) || exp.payer || 'Thành viên';
            const splits = Array.isArray(exp.splits) ? exp.splits : [];
            const splitNames = splits
              .map((s) => `${memberNameById.get(s.user_id) || 'TV'} (${formatVnd(s.owed_amount)})`)
              .join(', ');
            const timeStr = formatExpenseTime(exp.created_at);

            return `
              <article class="spending-recorded-item spending-recorded-item-v4" data-expense-id="${escapeHtml(exp.expense_id)}">
                <div class="spending-rec-left">
                  <div class="spending-rec-title-row">
                    <span class="spending-rec-name">${escapeHtml(exp.title || exp.name)}</span>
                  </div>
                  <div class="spending-rec-meta-line">
                    <span>${escapeHtml(payerName)} đã trả${timeStr ? ` · ${escapeHtml(timeStr)}` : ''}</span>
                  </div>
                  ${splitNames ? `<div class="spending-rec-splits">Chia (${splits.length} người): ${escapeHtml(splitNames)}</div>` : ''}
                </div>
                <div class="spending-rec-right">
                  <span class="spending-rec-val">${escapeHtml(formatVnd(exp.amount))}</span>
                  <button type="button" class="btn-rec-delete" data-delete-expense="${escapeHtml(exp.expense_id)}" title="Xóa khoản chi" aria-label="Xóa khoản chi">✕</button>
                </div>
              </article>
            `;
          })
          .join('');

        recordedListEl.querySelectorAll('.btn-rec-delete').forEach((btn) => {
          btn.addEventListener('click', async () => {
            const tid = getActiveTripId();
            const expId = btn.dataset.deleteExpense;
            showFormError('');
            btn.disabled = true;
            try {
              const updated = await expensesService.deleteTripExpense(tid, expId);
              renderSummaryUI(updated);
              notifyUpdated(updated);
              showToast('Đã xóa khoản chi và cập nhật lại ngân sách.', 'info', 2400);
            } catch (err) {
              btn.disabled = false;
              const errMsg = err?.message || 'Không thể xóa khoản chi lúc này. Vui lòng thử lại.';
              showFormError(errMsg);
              showToast(errMsg, 'error', 3600);
            }
          });
        });
      }
    }

    if (typeof window !== 'undefined') {
      window.__TRIPWISE_EXPENSES__ = {
        getSummary: () => currentSummary,
        reload: () => loadExpenses(getActiveTripId())
      };
    }
  }

  async function loadExpenses(explicitTripId = '') {
    const tid = explicitTripId || getActiveTripId();
    if (!tid) return null;
    resolvedTripId = tid;
    if (recordedListEl) {
      renderLoadingState(recordedListEl, { message: 'Đang tải danh sách chi tiêu nhóm...', variant: 'skeleton', count: 2 });
    }
    try {
      const summary = await expensesService.fetchTripExpenses(tid);
      renderSummaryUI(summary);
      return summary;
    } catch (err) {
      const msg = err?.message || 'Không thể tải danh sách chi tiêu. Vui lòng thử lại.';
      showToast(msg, 'error');
      renderErrorState(recordedListEl, {
        title: 'Không thể tải dữ liệu chi tiêu',
        message: msg,
        onRetry: () => loadExpenses(tid),
        compact: true
      });
      return null;
    }
  }

  // Event bindings
  btnToggleCollapse?.addEventListener('click', () => {
    setCollapseState(!isCollapsed);
  });

  btnOpenAddModal?.addEventListener('click', openAddModal);
  btnCloseAddModal?.addEventListener('click', closeAddModal);
  modalAddExpense?.addEventListener('click', (e) => {
    if (e.target === modalAddExpense) closeAddModal();
  });

  btnOpenSplitDetailModal?.addEventListener('click', openSplitDetailModal);
  btnCloseSplitDetailModal?.addEventListener('click', closeSplitDetailModal);
  modalSplitDetail?.addEventListener('click', (e) => {
    if (e.target === modalSplitDetail) closeSplitDetailModal();
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (modalAddExpense?.classList.contains('active')) closeAddModal();
      if (modalSplitDetail?.classList.contains('active')) closeSplitDetailModal();
    }
  });

  btnToggleAll?.addEventListener('click', () => {
    const allSelected = currentMembers.length > 0 && selectedParticipants.size === currentMembers.length;
    if (allSelected) {
      selectedParticipants.clear();
    } else {
      currentMembers.forEach((m) => selectedParticipants.add(m.user_id));
    }
    renderParticipantsCheckboxes();
    showFormError('');
  });

  amountInput.addEventListener('input', (e) => {
    const num = parseDigits(e.target.value);
    e.target.value = num > 0 ? num.toString().replace(/\B(?=(\d{3})+(?!\d))/g, '.') : '';
    showFormError('');
    updateSplitPreview();
  });

  nameInput.addEventListener('input', () => showFormError(''));

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    showFormError('');

    const tid = getActiveTripId();
    const title = nameInput.value.trim();
    const amount = parseDigits(amountInput.value);
    const category = categorySelect?.value || 'food';
    const payerId = payerSelect?.value || currentMembers[0]?.user_id;
    const participantIds = Array.from(selectedParticipants);

    if (!title) {
      showFormError('Vui lòng nhập tên hoặc mô tả khoản chi.');
      nameInput.focus();
      return;
    }
    if (!Number.isFinite(amount) || amount <= 0) {
      showFormError('Số tiền phải lớn hơn 0 ₫.');
      amountInput.focus();
      return;
    }
    if (participantIds.length === 0) {
      showFormError('Vui lòng chọn ít nhất 1 thành viên tham gia chia tiền.');
      return;
    }

    setButtonLoading(btnSubmit, true, 'Đang ghi nhận...');
    try {
      const updated = await expensesService.createTripExpense(tid, {
        title,
        amount,
        category,
        payer_id: payerId,
        participant_ids: participantIds
      });
      nameInput.value = '';
      amountInput.value = '';
      renderSummaryUI(updated);
      notifyUpdated(updated);
      closeAddModal();
      showToast(`Đã ghi nhận "${title}" (${formatVnd(amount)}) và đồng bộ ngân sách!`, 'success', 2800);
    } catch (err) {
      const msg = err?.message || 'Không thể ghi nhận khoản chi lúc này. Vui lòng thử lại.';
      showFormError(msg);
      showToast(msg, 'error');
    } finally {
      setButtonLoading(btnSubmit, false);
    }
  });

  setCollapseState(true);

  return {
    setTripAndSummary(tripId, summary) {
      if (tripId) resolvedTripId = tripId;
      if (summary) {
        renderSummaryUI(summary);
      } else if (tripId) {
        loadExpenses(tripId);
      }
    },
    loadExpenses,
    openAddModal,
    closeAddModal
  };
}

// Standalone safeguard nếu file được gắn trực tiếp mà không có budget.js
if (typeof document !== 'undefined' && !window.__TRIPWISE_BUDGET_MANAGED_EXPENSES__) {
  // Được budget.js khởi tạo qua createExpensesController
  void requireAuth;
}
