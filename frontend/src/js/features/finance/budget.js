/**
 * // Đường dẫn: frontend/src/js/features/finance/budget.js
 * TripWise - Dynamic 6-Category Budget Visualization & Trip Sync Controller
 * Kết nối trực tiếp dữ liệu chuyến đi thật/mock từ trips.service.js + chi tiêu thực tế qua expenses.js,
 * chuẩn hóa 6 hạng mục (Lưu trú, Ăn uống, Vé tham quan, Di chuyển, Mua sắm/Cà phê, Dự phòng),
 * vẽ biểu đồ SVG Donut & thanh tiến trình 100% động (0 hard-code, 0 NaN/undefined).
 */

import { isMockApiEnabled } from '../../core/config.js';
import { requireAuth } from '../../core/auth-storage.js';
import { tripsService } from '../../services/trips.service.js';
import { expensesService } from '../../services/expenses.service.js';
import { createExpensesController } from './expenses.js';
import {
  renderLoadingState,
  clearLoadingState,
  renderEmptyState,
  renderErrorState,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';
import { enhanceSelectWithMapsDropdown } from '../../components/custom-select.js';

const EXPENSES_STORE_PREFIX = 'tripwise_expenses_v1_';
const DONUT_RADIUS = 48;
const DONUT_CIRCUMFERENCE = 2 * Math.PI * DONUT_RADIUS; // ~301.5929

/**
 * 6 nhóm chi chuẩn khớp 100% Backend (budget_planner.py) & hệ màu TripWise Figma
 */
export const BUDGET_CATEGORIES_META = [
  {
    key: 'accommodation',
    aliases: ['accommodation', 'stay', 'hotel', 'homestay', 'luu_tru'],
    label: 'Lưu trú',
    color: '#162844',
    defaultRatio: 0.30
  },
  {
    key: 'food',
    aliases: ['food', 'dining', 'meal', 'am_thuc', 'an_uong'],
    label: 'Ăn uống',
    color: '#D85A2B',
    defaultRatio: 0.25
  },
  {
    key: 'tickets',
    aliases: ['tickets', 'ticket', 'sightseeing', 'tour', 've_tham_quan', 'culture', 'nature'],
    label: 'Vé tham quan',
    color: '#E5A14B',
    defaultRatio: 0.10
  },
  {
    key: 'transport',
    aliases: ['transport', 'transportation', 'move', 'di_chuyen'],
    label: 'Di chuyển',
    color: '#4F6F96',
    defaultRatio: 0.20
  },
  {
    key: 'shopping_cafe',
    aliases: ['shopping_cafe', 'activities', 'activity', 'cafe', 'coffee', 'shopping', 'mua_sam'],
    label: 'Mua sắm / Cà phê',
    color: '#EC7B46',
    defaultRatio: 0.10
  },
  {
    key: 'contingency',
    aliases: ['contingency', 'other', 'misc', 'du_phong', 'khac'],
    label: 'Dự phòng',
    color: '#94A3B8',
    defaultRatio: 0.05
  }
];

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function normalizeText(text) {
  return String(text || '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .trim();
}

function safeNonNegativeNumber(val, fallback = 0) {
  if (val === undefined || val === null || val === '') return fallback;
  const num = Number(val);
  if (!Number.isFinite(num)) return fallback;
  return Math.max(0, Math.round(num));
}

export function formatNumberDot(num) {
  const safe = safeNonNegativeNumber(Math.abs(Number(num) || 0), 0);
  return safe.toString().replace(/\B(?=(\d{3})+(?!\d))/g, '.');
}

export function formatVnd(amount) {
  const numeric = Number(amount);
  if (!Number.isFinite(numeric)) return '0 ₫';
  const sign = numeric < 0 ? '-' : '';
  return `${sign}${formatNumberDot(Math.round(Math.abs(numeric)))} ₫`;
}

export function formatCurrency(amount, currency = 'VND') {
  if (currency === 'VND') return formatVnd(amount);
  const safe = Number.isFinite(Number(amount)) ? Number(amount) : 0;
  return new Intl.NumberFormat('vi-VN', { style: 'currency', currency }).format(safe);
}

function formatDonutCenterAmount(amount) {
  const safe = safeNonNegativeNumber(amount, 0);
  if (safe === 0) return { num: '0', unit: '₫' };
  if (safe >= 1000000) {
    const millions = safe / 1000000;
    const formatted = Number.isInteger(millions)
      ? millions.toString()
      : millions.toFixed(2).replace(/0+$/, '').replace(/\.$/, '').replace('.', ',');
    return { num: formatted, unit: 'triệu' };
  }
  if (safe >= 1000) {
    const thousands = Math.round(safe / 1000);
    return { num: formatNumberDot(thousands), unit: 'nghìn' };
  }
  return { num: formatNumberDot(safe), unit: '₫' };
}

function formatIsoDateVN(isoStr) {
  if (!isoStr) return '';
  const m = String(isoStr).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return String(isoStr);
  return `${m[3]}/${m[2]}/${m[1]}`;
}

function readActualExpensesForTrip(tripId) {
  if (typeof localStorage === 'undefined') return [];
  const keys = tripId
    ? [`${EXPENSES_STORE_PREFIX}${tripId}`]
    : [`${EXPENSES_STORE_PREFIX}default`];
  for (const key of keys) {
    try {
      const raw = localStorage.getItem(key);
      if (!raw) continue;
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed;
    } catch {
      // Ignore invalid JSON
    }
  }
  return [];
}

function computeLargestRemainderPercentages(values) {
  const safeValues = values.map((v) => Math.max(0, Number(v) || 0));
  const total = safeValues.reduce((acc, v) => acc + v, 0);
  if (total <= 0) {
    return safeValues.map(() => 0);
  }
  const exact = safeValues.map((v) => (v / total) * 100);
  const floored = exact.map((v) => Math.floor(v));
  let remainder = 100 - floored.reduce((acc, v) => acc + v, 0);
  const ranked = exact
    .map((v, idx) => ({ idx, frac: v - floored[idx] }))
    .sort((a, b) => b.frac - a.frac);
  for (let i = 0; i < remainder && i < ranked.length; i++) {
    floored[ranked[i].idx] += 1;
  }
  return floored;
}

/**
 * Chuẩn hóa toàn bộ dữ liệu ngân sách 6 nhóm chi từ trip object + danh sách khoản chi thực tế.
 * An toàn tuyệt đối với giá trị thiếu, null, undefined, hoặc ngân sách = 0 (không sinh NaN/Infinity).
 */
export function normalizeBudgetData(trip, actualExpenses = []) {
  const safeTrip = trip && typeof trip === 'object' ? trip : {};
  const summary = safeTrip.budget_summary && typeof safeTrip.budget_summary === 'object'
    ? safeTrip.budget_summary
    : {};

  const numPeople = Math.max(1, safeNonNegativeNumber(safeTrip.num_people, 2) || 2);
  const totalBudget = safeNonNegativeNumber(
    summary.total_budget ?? safeTrip.total_budget ?? safeTrip.budget,
    0
  );

  // Hỗ trợ cả dạng mảng categories[] (mock/contract) lẫn dạng dict map (FastAPI allocate_budget)
  const rawCategoryMap = new Map();
  if (Array.isArray(summary.categories)) {
    summary.categories.forEach((cat) => {
      if (!cat || typeof cat !== 'object') return;
      const normKey = normalizeText(cat.key || cat.category || '');
      const matchedMeta = BUDGET_CATEGORIES_META.find((m) => m.aliases.includes(normKey));
      if (matchedMeta) {
        const prev = rawCategoryMap.get(matchedMeta.key) || { allocated: 0, estimated: 0 };
        rawCategoryMap.set(matchedMeta.key, {
          allocated: prev.allocated + safeNonNegativeNumber(cat.allocated, 0),
          estimated: prev.estimated + safeNonNegativeNumber(cat.estimated ?? cat.amount, 0)
        });
      }
    });
  } else {
    const dictSource = summary.allocation || safeTrip.budget_allocation || safeTrip.budget_breakdown || null;
    if (dictSource && typeof dictSource === 'object') {
      Object.entries(dictSource).forEach(([k, val]) => {
        const normKey = normalizeText(k);
        const matchedMeta = BUDGET_CATEGORIES_META.find((m) => m.aliases.includes(normKey));
        if (matchedMeta) {
          const amount = safeNonNegativeNumber(val, 0);
          rawCategoryMap.set(matchedMeta.key, { allocated: amount, estimated: amount });
        }
      });
    }
  }

  // Cộng dồn chi tiêu thực tế thành 1 Tổng chi thực tế chung (không phân chia theo 6 nhóm chi)
  let actualSpentTotal = 0;
  (Array.isArray(actualExpenses) ? actualExpenses : []).forEach((exp) => {
    const amt = safeNonNegativeNumber(exp?.amount, 0);
    if (amt > 0) {
      actualSpentTotal += amt;
    }
  });

  // Luôn tạo đủ 6 nhóm chi, fallback an toàn về 0đ nếu thiếu
  const rawCategories = BUDGET_CATEGORIES_META.map((meta) => {
    const found = rawCategoryMap.get(meta.key);
    const allocated = found ? found.allocated : 0;
    const estimated = found ? found.estimated : 0;
    return {
      key: meta.key,
      label: meta.label,
      color: meta.color,
      defaultRatio: meta.defaultRatio,
      allocated,
      estimated,
      actual: 0,
      percentage: 0,
      usagePct: 0,
      isOverAllocated: false
    };
  });

  const hasBackendAuthoritative =
    'known_estimated_total' in summary ||
    'allocated_budget_total' in summary ||
    'within_budget_certain' in summary;

  const sumEstimated = rawCategories.reduce((acc, c) => acc + c.estimated, 0);
  const sumAllocated = rawCategories.reduce((acc, c) => acc + c.allocated, 0);
  const estimatedTotal = hasBackendAuthoritative && Number.isFinite(Number(summary.allocated_budget_total ?? summary.total_estimated))
    ? safeNonNegativeNumber(summary.allocated_budget_total ?? summary.total_estimated, 0)
    : sumEstimated > 0
      ? sumEstimated
      : safeNonNegativeNumber(summary.total_estimated, 0);

  const expectedExpenditureTotal =
    hasBackendAuthoritative && Number.isFinite(Number(summary.expected_expenditure_total))
      ? safeNonNegativeNumber(summary.expected_expenditure_total, estimatedTotal)
      : estimatedTotal;

  // Tính % phân bổ biểu đồ theo estimated (nếu tất cả estimated = 0 nhưng allocated > 0 -> dùng allocated)
  const basisValues = sumEstimated > 0
    ? rawCategories.map((c) => c.estimated)
    : sumAllocated > 0
      ? rawCategories.map((c) => c.allocated)
      : rawCategories.map(() => 0);

  const percentages = computeLargestRemainderPercentages(basisValues);

  const categories = rawCategories.map((cat, idx) => {
    const pct = percentages[idx] || 0;
    const cap = cat.allocated > 0 ? cat.allocated : totalBudget > 0 ? Math.round(totalBudget * cat.defaultRatio) : 0;
    const activeSpend = cat.estimated;
    const usagePct = cap > 0
      ? Math.min(100, Math.round((activeSpend / cap) * 100))
      : activeSpend > 0
        ? 100
        : 0;
    const isOverAllocated = cap > 0 && activeSpend > cap;

    return {
      ...cat,
      allocated: cat.allocated,
      percentage: pct,
      usagePct,
      isOverAllocated
    };
  });

  const perPersonBudget = numPeople > 0 ? Math.round(totalBudget / numPeople) : 0;
  const perPersonEstimated =
    hasBackendAuthoritative && Number.isFinite(Number(summary.allocated_per_person ?? summary.per_person_estimated))
      ? Math.round(Number(summary.allocated_per_person ?? summary.per_person_estimated))
      : numPeople > 0
        ? Math.round(estimatedTotal / numPeople)
        : 0;
  const expectedPerPerson =
    hasBackendAuthoritative && Number.isFinite(Number(summary.expected_per_person))
      ? Math.round(Number(summary.expected_per_person))
      : perPersonEstimated;
  const remainingBudget =
    hasBackendAuthoritative && Number.isFinite(Number(summary.remaining_budget))
      ? Math.round(Number(summary.remaining_budget))
      : totalBudget - estimatedTotal;
  const remainingPerPerson = perPersonBudget - perPersonEstimated;
  const isOverBudget =
    hasBackendAuthoritative && typeof summary.within_budget_certain === 'boolean'
      ? summary.within_budget_certain === false
      : totalBudget > 0
        ? estimatedTotal > totalBudget
        : estimatedTotal > 0;
  const overallUsagePct = totalBudget > 0
    ? Math.min(100, Math.round((estimatedTotal / totalBudget) * 100))
    : estimatedTotal > 0
      ? 100
      : 0;
  const actualUsagePct = totalBudget > 0
    ? Math.min(100, Math.round((actualSpentTotal / totalBudget) * 100))
    : actualSpentTotal > 0
      ? 100
      : 0;

  const reserves = summary.budget_reserves || safeTrip.budget_reserves || null;

  return {
    tripId: safeTrip.trip_id || '',
    currency: summary.currency || 'VND',
    numPeople,
    totalBudget,
    estimatedTotal,
    expectedExpenditureTotal,
    allocatedBudgetTotal: estimatedTotal,
    estimatedMinTotal: Number.isFinite(Number(summary.estimated_min_total)) ? Number(summary.estimated_min_total) : estimatedTotal,
    estimatedMaxTotal:
      summary.estimated_max_total !== undefined && summary.estimated_max_total !== null && Number.isFinite(Number(summary.estimated_max_total))
        ? Number(summary.estimated_max_total)
        : null,
    actualSpentTotal,
    remainingBudget,
    remainingBudgetMin:
      summary.remaining_budget_min !== undefined && summary.remaining_budget_min !== null && Number.isFinite(Number(summary.remaining_budget_min))
        ? Number(summary.remaining_budget_min)
        : null,
    remainingBudgetMax:
      summary.remaining_budget_max !== undefined && summary.remaining_budget_max !== null && Number.isFinite(Number(summary.remaining_budget_max))
        ? Number(summary.remaining_budget_max)
        : remainingBudget,
    perPersonBudget,
    perPersonEstimated,
    expectedPerPerson,
    allocatedPerPerson: perPersonEstimated,
    remainingPerPerson,
    isOverBudget,
    withinBudgetCertain: typeof summary.within_budget_certain === 'boolean' ? summary.within_budget_certain : null,
    hasUnknownCosts: Boolean(summary.has_unknown_costs),
    unknownCostItemsCount: Number(summary.unknown_cost_items_count) || 0,
    hasPriceRangeCosts: Boolean(summary.has_price_range_costs),
    hasLowerBoundCosts: Boolean(summary.has_lower_bound_costs),
    budgetStatusMessage: String(summary.budget_status_message || ''),
    budgetWarnings: Array.isArray(summary.budget_warnings) ? summary.budget_warnings : [],
    reserves,
    mealReserveVnd: safeNonNegativeNumber(summary.meal_reserve_vnd ?? reserves?.meals_vnd, 0),
    localTransportReserveVnd: safeNonNegativeNumber(summary.local_transport_reserve_vnd ?? reserves?.local_transport_vnd, 0),
    contingencyReserveVnd: safeNonNegativeNumber(summary.contingency_reserve_vnd ?? reserves?.contingency_vnd, 0),
    mealAccountingMode: summary.meal_accounting_mode || reserves?.meal_accounting_mode || null,
    hasBackendAuthoritative,
    overallUsagePct,
    actualUsagePct,
    hasChartData: basisValues.some((v) => v > 0),
    categories
  };
}

function initBudgetPage() {
  initGlobalNetworkAndKeyboardGuard();
  if (!requireAuth()) return;

  const budgetContentWrap = document.getElementById('budgetDynamicContent');
  const budgetStateSlot = document.getElementById('budgetStateSlot');
  const tripNameEl = document.getElementById('budgetTripName') || document.querySelector('.trip-name-txt');
  const tripSwitcherWrap = document.getElementById('budgetTripSwitcherWrap');
  const tripSwitcherSelect = document.getElementById('budgetTripSwitcher');
  const statusBadgeEl = document.getElementById('budgetStatusBadge');
  const tripDestEl = document.getElementById('budgetTripDest');
  const tripDatesEl = document.getElementById('budgetTripDates');
  const tabItineraryLink = document.getElementById('tabItineraryLink');
  const tabBudgetLink = document.getElementById('tabBudgetLink');

  // Overview & Chart DOM
  const elParticipantsText = document.getElementById('budgetParticipantsText');
  const elTotalText = document.getElementById('budgetTotalText');
  const elHeroPeople = document.getElementById('budgetHeroPeople');
  const elHeroTotal = document.getElementById('budgetHeroTotal');
  const elPerPersonAmount = document.getElementById('budgetPerPersonAmount');
  const elOverBudgetPill = document.getElementById('budgetOverAlertPill');
  const elOverallPctLabel = document.getElementById('budgetOverallPctLabel');
  const elOverallBarFill = document.getElementById('budgetOverallProgressFill');
  const elActualSpentChip = document.getElementById('budgetActualSpentVal');

  const elDonutSvg = document.getElementById('budgetDonutSvg');
  const elDonutNum = document.getElementById('budgetDonutNum');
  const elDonutUnit = document.getElementById('budgetDonutUnit');
  const elDonutLegend = document.getElementById('budgetDonutLegend');
  const elEstPerPersonText = document.getElementById('budgetEstPerPersonText');
  const elRemainWrap = document.getElementById('budgetRemainWrap');

  const elCategoriesCard = document.getElementById('budgetCategoriesCard');
  const elCategoriesCountBadge = document.getElementById('budgetCategoriesCountBadge');
  const btnToggleCategoriesCollapse = document.getElementById('btnToggleCategoriesCollapse');
  const elCategoriesList = document.getElementById('budgetCategoriesList');
  const elSummaryTotalVal = document.getElementById('budgetSummaryTotalVal');
  const elSummaryActualVal = document.getElementById('budgetSummaryActualVal');
  const elSummaryRemainPill = document.getElementById('budgetSummaryRemainPill');
  const elActualPerPersonVal = document.getElementById('budgetActualPerPersonVal');
  const elAuthoritativePanel = document.getElementById('budgetAuthoritativePanel');

  // Edit Modal DOM
  const btnEditBudget = document.getElementById('btnEditBudget');
  const modalEditBudget = document.getElementById('modalEditBudget');
  const formEditBudget = document.getElementById('formEditBudget');
  const btnClose = document.getElementById('btnCloseEditBudget');
  const btnCancel = document.getElementById('btnCancelEditBudget');
  const btnDec = document.getElementById('btnDecParticipants');
  const btnInc = document.getElementById('btnIncParticipants');
  const inputParticipants = document.getElementById('inputBudgetParticipants');
  const inputPerPerson = document.getElementById('inputBudgetPerPerson');
  const inputReserveMeals = document.getElementById('inputReserveMeals');
  const inputReserveLocalTransport = document.getElementById('inputReserveLocalTransport');
  const inputReserveContingency = document.getElementById('inputReserveContingency');
  const chkReserveMealsIncludeFood = document.getElementById('chkReserveMealsIncludeFood');
  const previewTotalBudget = document.getElementById('previewTotalBudget');
  const previewTotalEst = document.getElementById('previewTotalEst');
  const errorBox = document.getElementById('budgetEditError');

  const MIN_PARTICIPANTS = 1;
  const MAX_PARTICIPANTS = 99;

  let currentTrip = null;
  let currentNormalized = null;
  let currentActualExpenses = [];

  if (typeof window !== 'undefined') {
    window.__TRIPWISE_BUDGET_MANAGED_EXPENSES__ = true;
  }

  const expensesController = createExpensesController({
    getTripId: () => currentTrip?.trip_id || '',
    onExpensesUpdated: ({ tripId, summary }) => {
      if (!currentTrip || (tripId && tripId !== currentTrip.trip_id)) return;
      const nextExpenses = Array.isArray(summary?.expenses) ? summary.expenses : [];
      currentActualExpenses = nextExpenses;
      renderBudgetView(currentTrip, nextExpenses);
    }
  });

  function parseDigits(val) {
    const cleaned = String(val || '').replace(/\D/g, '').slice(0, 12);
    return cleaned ? parseInt(cleaned, 10) : 0;
  }

  function showContentSections(visible) {
    if (budgetContentWrap) {
      budgetContentWrap.style.display = visible ? '' : 'none';
    }
    if (budgetStateSlot) {
      budgetStateSlot.style.display = visible ? 'none' : 'block';
    }
    if (btnEditBudget) {
      btnEditBudget.style.visibility = visible ? 'visible' : 'hidden';
    }
  }

  // ---------------------------------------------------------------------------
  // 1. Render Trip Switcher (when trips_history has > 1 trip)
  // ---------------------------------------------------------------------------
  function formatTripBadgeLabel(status) {
    const s = String(status || '').toUpperCase();
    if (s === 'COMPLETED' || s === 'DONE') return { text: 'Hoàn thành', variant: 'done' };
    if (s === 'DRAFT') return { text: 'Nháp', variant: 'muted' };
    return { text: 'Đang đi', variant: 'active' };
  }

  function renderTripSwitcher(activeTrip) {
    if (!tripSwitcherWrap || !tripSwitcherSelect) return;
    const history = tripsService.getTripsHistory();
    const seen = new Set();
    const options = [];

    const pushTripOpt = (t) => {
      if (!t?.trip_id || seen.has(t.trip_id)) return;
      seen.add(t.trip_id);
      const dates =
        t.start_date && t.end_date
          ? `${formatIsoDateVN(t.start_date)} – ${formatIsoDateVN(t.end_date)}`
          : `${t.days?.length || 1} ngày`;
      const badge = formatTripBadgeLabel(t.status);
      options.push({
        trip_id: t.trip_id,
        title: t.title || t.destination || 'Chuyến đi',
        dates,
        badgeText: badge.text,
        badgeVariant: badge.variant
      });
    };

    pushTripOpt(activeTrip);
    history.forEach(pushTripOpt);

    if (options.length === 0) {
      tripSwitcherWrap.style.display = 'none';
      return;
    }

    tripSwitcherWrap.style.display = 'flex';
    tripSwitcherSelect.disabled = false;
    tripSwitcherSelect.innerHTML = options
      .map(
        (opt) =>
          `<option value="${escapeHtml(opt.trip_id)}" data-subtitle="${escapeHtml(opt.dates)}" data-badge="${escapeHtml(opt.badgeText)}" data-badge-variant="${escapeHtml(opt.badgeVariant)}" ${opt.trip_id === activeTrip?.trip_id ? 'selected' : ''}>${escapeHtml(opt.title)}</option>`
      )
      .join('');

    enhanceSelectWithMapsDropdown(tripSwitcherSelect, {
      anchorEl: tripSwitcherWrap,
      placeholder: 'Chọn chuyến đi'
    });
  }

  // ---------------------------------------------------------------------------
  // 2. Render Dynamic SVG Donut Chart & 6-Category Legend
  // ---------------------------------------------------------------------------
  function renderDonutChart(data) {
    if (elDonutSvg) {
      const baseTrack = `
        <circle class="donut-track-ring" cx="65" cy="65" r="${DONUT_RADIUS}" fill="none" stroke="#EFECE6" stroke-width="19"></circle>
      `;

      if (!data.hasChartData) {
        elDonutSvg.innerHTML = baseTrack;
      } else {
        let cumulativeLen = 0;
        const sumForArc = data.categories.reduce((acc, c) => acc + (c.estimated > 0 ? c.estimated : c.allocated), 0);
        const segments = data.categories
          .map((cat) => {
            const val = data.estimatedTotal > 0 ? cat.estimated : cat.allocated;
            if (val <= 0 || sumForArc <= 0) return '';
            const segLen = (val / sumForArc) * DONUT_CIRCUMFERENCE;
            const dashArray = `${segLen.toFixed(2)} ${DONUT_CIRCUMFERENCE.toFixed(2)}`;
            const dashOffset = (-cumulativeLen).toFixed(2);
            cumulativeLen += segLen;
            return `
              <circle
                class="donut-segment"
                data-budget-cat="${escapeHtml(cat.key)}"
                cx="65"
                cy="65"
                r="${DONUT_RADIUS}"
                stroke="${escapeHtml(cat.color)}"
                stroke-dasharray="${dashArray}"
                stroke-dashoffset="${dashOffset}"
              >
                <title>${escapeHtml(cat.label)}: ${escapeHtml(formatVnd(val))} (${cat.percentage}%)</title>
              </circle>
            `;
          })
          .join('');
        elDonutSvg.innerHTML = baseTrack + segments;
      }
    }

    const donutCenter = formatDonutCenterAmount(data.perPersonEstimated);
    if (elDonutNum) elDonutNum.textContent = donutCenter.num;
    if (elDonutUnit) elDonutUnit.textContent = donutCenter.unit;

    if (elDonutLegend) {
      elDonutLegend.innerHTML = data.categories
        .map(
          (cat) => `
        <div class="legend-item" data-legend-cat="${escapeHtml(cat.key)}">
          <span class="legend-dot" style="background: ${escapeHtml(cat.color)};"></span>
          <span class="legend-name">${escapeHtml(cat.label)}</span>
          <span class="legend-pct">${cat.percentage}%</span>
        </div>
      `
        )
        .join('');
    }
  }

  // ---------------------------------------------------------------------------
  // 3. Render 6-Category Detailed Breakdown List + Progress Bars
  // ---------------------------------------------------------------------------
  function renderCategoriesBreakdown(data) {
    if (!elCategoriesList) return;

    elCategoriesList.innerHTML = data.categories
      .map((cat) => {
        const barColor = cat.isOverAllocated ? '#C93B3B' : cat.color;
        const barWidth = Math.max(0, Math.min(100, cat.usagePct));
        const subMetaParts = [];
        if (cat.allocated > 0) {
          subMetaParts.push(`Định mức: ${formatVnd(cat.allocated)}`);
        }
        if (subMetaParts.length === 0) {
          subMetaParts.push(cat.estimated > 0 ? `Chiếm ${cat.percentage}% tổng dự kiến` : 'Chưa có dự toán');
        }

        return `
          <div class="budget-cat-row" data-cat-row="${escapeHtml(cat.key)}">
            <div class="budget-cat-top">
              <div class="budget-cat-title-wrap">
                <span class="budget-cat-dot" style="background: ${escapeHtml(cat.color)};"></span>
                <span class="budget-cat-label">${escapeHtml(cat.label)}</span>
                <span class="budget-cat-pct-pill">${cat.percentage}%</span>
              </div>
              <strong class="budget-cat-amount ${cat.isOverAllocated ? 'is-over' : ''}">${escapeHtml(formatVnd(cat.estimated))}</strong>
            </div>
            <div class="budget-cat-bar-track" aria-hidden="true">
              <div class="budget-cat-bar-fill" style="width: ${barWidth}%; background: ${escapeHtml(barColor)};"></div>
            </div>
            <div class="budget-cat-subrow">
              <span>${escapeHtml(subMetaParts.join(' • '))}</span>
              ${cat.isOverAllocated ? '<span class="budget-cat-over-tag">Vượt mức</span>' : ''}
            </div>
          </div>
        `;
      })
      .join('');
  }

  // ---------------------------------------------------------------------------
  // 4. Master Render for Entire Budget Page
  // ---------------------------------------------------------------------------
  function renderBudgetView(trip, explicitActualExpenses = null) {
    if (!trip) return;
    currentTrip = trip;

    const actualExpenses = Array.isArray(explicitActualExpenses)
      ? explicitActualExpenses
      : currentActualExpenses.length > 0
        ? currentActualExpenses
        : readActualExpensesForTrip(trip.trip_id);
    currentActualExpenses = actualExpenses;
    const data = normalizeBudgetData(trip, actualExpenses);
    currentNormalized = data;

    showContentSections(true);
    clearLoadingState(budgetStateSlot);

    // Header & Trip Meta Sync
    if (tripNameEl) tripNameEl.textContent = trip.title || trip.destination || 'Chi phí chuyến đi';
    if (statusBadgeEl) statusBadgeEl.textContent = trip.status || 'ACTIVE';
    if (tripDestEl) tripDestEl.textContent = trip.destination || 'Việt Nam';
    if (tripDatesEl) {
      tripDatesEl.textContent =
        trip.start_date && trip.end_date
          ? `${formatIsoDateVN(trip.start_date)} – ${formatIsoDateVN(trip.end_date)}`
          : `${trip.days?.length || 1} ngày`;
    }

    const tidQs = trip.trip_id ? `?trip_id=${encodeURIComponent(trip.trip_id)}` : '';
    if (tabItineraryLink) tabItineraryLink.href = `../trip/itinerary.html${tidQs}`;
    if (tabBudgetLink) tabBudgetLink.href = `budget.html${tidQs}`;

    // Meta Strip & Main Card
    if (elParticipantsText) elParticipantsText.textContent = `${data.numPeople} người`;
    if (elTotalText) elTotalText.textContent = formatVnd(data.totalBudget);
    if (elHeroPeople) elHeroPeople.textContent = `${data.numPeople} người`;
    if (elHeroTotal) elHeroTotal.textContent = formatVnd(data.totalBudget);
    if (elPerPersonAmount) elPerPersonAmount.textContent = formatVnd(data.perPersonBudget);

    if (elOverBudgetPill) {
      if (data.isOverBudget) {
        elOverBudgetPill.style.display = 'inline-flex';
        elOverBudgetPill.textContent = `Vượt ${formatVnd(Math.abs(data.remainingBudget))}`;
      } else {
        elOverBudgetPill.style.display = 'none';
      }
    }

    if (elOverallPctLabel) {
      elOverallPctLabel.textContent = data.totalBudget > 0
        ? `Dự kiến ${data.overallUsagePct}% ngân sách`
        : data.estimatedTotal > 0
          ? 'Chưa thiết lập hạn mức ngân sách'
          : 'Ngân sách 0 ₫';
    }

    if (elOverallBarFill) {
      elOverallBarFill.style.width = `${data.overallUsagePct}%`;
      elOverallBarFill.classList.toggle('is-over', data.isOverBudget);
    }

    if (elActualSpentChip) {
      elActualSpentChip.textContent = formatVnd(data.actualSpentTotal);
    }

    // Donut & 6-Category Legend
    renderDonutChart(data);

    // Breakdown Footer (Per Person Estimated + Remaining / Over Budget)
    if (elEstPerPersonText) {
      elEstPerPersonText.textContent = `${formatVnd(data.perPersonEstimated)}/người`;
    }
    if (elRemainWrap) {
      if (data.remainingPerPerson >= 0) {
        elRemainWrap.classList.remove('budget-remain-over');
        elRemainWrap.innerHTML = `Còn lại: <strong id="budgetRemainPerPersonText">${escapeHtml(formatVnd(data.remainingPerPerson))}/người</strong>`;
      } else {
        elRemainWrap.classList.add('budget-remain-over');
        elRemainWrap.innerHTML = `Vượt ngân sách: <strong id="budgetRemainPerPersonText">${escapeHtml(formatVnd(Math.abs(data.remainingPerPerson)))}/người</strong>`;
      }
    }

    // Authoritative Reserves, Ranges, Unknowns & Over-Budget Panel (BE06.3 D-R3)
    if (elAuthoritativePanel) {
      const hasReserves = Boolean(data.reserves || data.mealReserveVnd > 0 || data.localTransportReserveVnd > 0 || data.contingencyReserveVnd > 0);
      const hasUncertainties = Boolean(data.hasUnknownCosts || data.hasPriceRangeCosts || data.hasLowerBoundCosts);
      const hasWarnings = data.budgetWarnings.length > 0 || Boolean(data.budgetStatusMessage) || data.isOverBudget;

      if (!hasReserves && !hasUncertainties && !hasWarnings) {
        elAuthoritativePanel.style.display = 'none';
        elAuthoritativePanel.innerHTML = '';
      } else {
        const blocks = [];
        if (hasReserves) {
          const modeLabel = data.mealAccountingMode === 'ADDITIVE'
            ? 'Cộng thêm ngoài quán trong lịch (ADDITIVE)'
            : 'Bao gồm quán ăn trong lịch (ENVELOPE_MAX)';
          blocks.push(`
            <div style="display:flex;justify-content:space-between;margin-bottom:4px;">
              <span>Dự chi thực tế (chưa tính dự phòng):</span>
              <strong>${escapeHtml(formatVnd(data.expectedExpenditureTotal))} (${escapeHtml(formatVnd(data.expectedPerPerson))}/người)</strong>
            </div>
            <div style="display:flex;justify-content:space-between;margin-bottom:4px;">
              <span>Tổng đã phân bổ (gồm dự phòng):</span>
              <strong>${escapeHtml(formatVnd(data.allocatedBudgetTotal))} (${escapeHtml(formatVnd(data.allocatedPerPerson))}/người)</strong>
            </div>
            <div style="font-size:11px;color:#475569;margin-bottom:6px;">
              Quỹ ăn uống: <strong>${escapeHtml(formatVnd(data.mealReserveVnd))}</strong> (${escapeHtml(modeLabel)}) ·
              Di chuyển nội thành: <strong>${escapeHtml(formatVnd(data.localTransportReserveVnd))}</strong> ·
              Dự phòng: <strong>${escapeHtml(formatVnd(data.contingencyReserveVnd))}</strong>
            </div>
          `);
        }
        if (hasUncertainties) {
          const rangeLine = data.estimatedMaxTotal !== null && data.estimatedMaxTotal > data.estimatedMinTotal
            ? `Khoảng chi dự kiến: ${formatVnd(data.estimatedMinTotal)} – ${formatVnd(data.estimatedMaxTotal)}`
            : `Chi tối thiểu đã biết: Từ ${formatVnd(data.estimatedMinTotal)} (còn ${data.unknownCostItemsCount} mục chưa rõ giá)`;
          blocks.push(`<div style="color:#92400E;margin-bottom:4px;"><strong>Lưu ý độ chắc chắn giá:</strong> ${escapeHtml(rangeLine)}</div>`);
        }
        if (data.budgetStatusMessage) {
          const color = data.isOverBudget ? '#B91C1C' : '#334155';
          blocks.push(`<div style="color:${color};font-weight:${data.isOverBudget ? '600' : '400'};">${escapeHtml(data.budgetStatusMessage)}</div>`);
        }
        elAuthoritativePanel.style.display = 'block';
        elAuthoritativePanel.innerHTML = blocks.join('');
      }
    }

    // 6-Category Detailed List + Count Badge (không gắn con số vào tiêu đề)
    if (elCategoriesCountBadge) {
      elCategoriesCountBadge.textContent = `${data.categories.length} hạng mục`;
    }
    renderCategoriesBreakdown(data);

    // Summary Card (Total Estimated + Actual Spent + Per-Person Actual Fallback + Remaining Badge)
    if (elSummaryTotalVal) {
      elSummaryTotalVal.textContent = formatVnd(data.estimatedTotal);
    }
    if (elSummaryActualVal) {
      elSummaryActualVal.textContent = formatVnd(data.actualSpentTotal);
    }
    if (elActualPerPersonVal && (!expensesController || !actualExpenses.length)) {
      const perPersonActual = data.numPeople > 0 ? Math.round(data.actualSpentTotal / data.numPeople) : data.actualSpentTotal;
      elActualPerPersonVal.textContent = formatVnd(perPersonActual);
    }
    if (elSummaryRemainPill) {
      if (data.remainingBudget >= 0) {
        elSummaryRemainPill.classList.remove('is-over');
        elSummaryRemainPill.textContent = `Còn lại: ${formatVnd(data.remainingBudget)}`;
      } else {
        elSummaryRemainPill.classList.add('is-over');
        elSummaryRemainPill.textContent = `Vượt: ${formatVnd(Math.abs(data.remainingBudget))}`;
      }
    }

    renderTripSwitcher(trip);

    // Expose debug/QA handle
    window.__TRIPWISE_BUDGET__ = {
      getTrip: () => currentTrip,
      getNormalized: () => currentNormalized,
      reload: () => loadBudgetTrip(currentTrip?.trip_id || '')
    };
  }

  // ---------------------------------------------------------------------------
  // 5. Edit Budget Modal (Live Recalculation + Sync 6 Categories to activeTrip)
  // ---------------------------------------------------------------------------
  function showModalError(msg) {
    if (!errorBox) return;
    errorBox.textContent = msg;
    errorBox.classList.add('active');
  }

  function clearModalError() {
    if (!errorBox) return;
    errorBox.textContent = '';
    errorBox.classList.remove('active');
  }

  function syncStepperButtons(val) {
    if (btnDec) btnDec.classList.toggle('disabled', val <= MIN_PARTICIPANTS);
    if (btnInc) btnInc.classList.toggle('disabled', val >= MAX_PARTICIPANTS);
  }

  function updateModalPreview() {
    const p = parseInt(inputParticipants ? inputParticipants.value : currentNormalized?.numPeople || 2, 10);
    const b = parseDigits(inputPerPerson ? inputPerPerson.value : currentNormalized?.perPersonBudget || 0);
    const safeP = Number.isInteger(p) && p >= MIN_PARTICIPANTS ? Math.min(p, MAX_PARTICIPANTS) : 0;
    const safeB = b >= 0 ? b : 0;
    const estPerPerson = currentNormalized?.perPersonEstimated || 0;

    syncStepperButtons(safeP || MIN_PARTICIPANTS);
    if (previewTotalBudget) previewTotalBudget.textContent = formatVnd(safeP * safeB);
    if (previewTotalEst) previewTotalEst.textContent = formatVnd(safeP * estPerPerson);
  }

  function openEditModal() {
    if (!modalEditBudget || !currentNormalized) return;
    if (inputParticipants) inputParticipants.value = String(currentNormalized.numPeople);
    if (inputPerPerson) inputPerPerson.value = formatNumberDot(currentNormalized.perPersonBudget);
    if (inputReserveMeals) inputReserveMeals.value = currentNormalized.mealReserveVnd > 0 ? formatNumberDot(currentNormalized.mealReserveVnd) : '';
    if (inputReserveLocalTransport) inputReserveLocalTransport.value = currentNormalized.localTransportReserveVnd > 0 ? formatNumberDot(currentNormalized.localTransportReserveVnd) : '';
    if (inputReserveContingency) inputReserveContingency.value = currentNormalized.contingencyReserveVnd > 0 ? formatNumberDot(currentNormalized.contingencyReserveVnd) : '';
    if (chkReserveMealsIncludeFood) {
      chkReserveMealsIncludeFood.checked = currentNormalized.reserves
        ? Boolean(currentNormalized.reserves.meals_includes_itinerary_food)
        : true;
    }
    clearModalError();
    updateModalPreview();
    modalEditBudget.classList.add('active');
    if (inputParticipants) inputParticipants.focus();
  }

  function closeEditModal() {
    if (!modalEditBudget) return;
    modalEditBudget.classList.remove('active');
    clearModalError();
  }

  if (btnEditBudget) {
    btnEditBudget.removeAttribute('onclick');
    btnEditBudget.addEventListener('click', (e) => {
      e.preventDefault();
      openEditModal();
    });
  }
  btnClose?.addEventListener('click', closeEditModal);
  btnCancel?.addEventListener('click', closeEditModal);
  modalEditBudget?.addEventListener('click', (e) => {
    if (e.target === modalEditBudget) closeEditModal();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && modalEditBudget?.classList.contains('active')) closeEditModal();
  });

  btnDec?.addEventListener('click', () => {
    if (!inputParticipants) return;
    const cur = parseInt(inputParticipants.value, 10) || MIN_PARTICIPANTS;
    inputParticipants.value = String(Math.max(MIN_PARTICIPANTS, cur - 1));
    clearModalError();
    updateModalPreview();
  });

  btnInc?.addEventListener('click', () => {
    if (!inputParticipants) return;
    const cur = parseInt(inputParticipants.value, 10) || MIN_PARTICIPANTS;
    inputParticipants.value = String(Math.min(MAX_PARTICIPANTS, cur + 1));
    clearModalError();
    updateModalPreview();
  });

  inputParticipants?.addEventListener('input', () => {
    clearModalError();
    updateModalPreview();
  });

  inputPerPerson?.addEventListener('input', (e) => {
    const amount = parseDigits(e.target.value);
    e.target.value = amount > 0 ? formatNumberDot(amount) : e.target.value.trim() === '0' ? '0' : '';
    clearModalError();
    updateModalPreview();
  });

  [inputReserveMeals, inputReserveLocalTransport, inputReserveContingency].forEach((el) => {
    el?.addEventListener('input', (e) => {
      const amount = parseDigits(e.target.value);
      e.target.value = amount > 0 ? formatNumberDot(amount) : e.target.value.trim() === '0' ? '0' : '';
      clearModalError();
    });
  });

  formEditBudget?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!currentTrip || !currentNormalized) return;

    const parsedParticipants = parseInt(inputParticipants ? inputParticipants.value : '', 10);
    const parsedPerPerson = parseDigits(inputPerPerson ? inputPerPerson.value : '');

    if (!Number.isInteger(parsedParticipants) || parsedParticipants < MIN_PARTICIPANTS || parsedParticipants > MAX_PARTICIPANTS) {
      showModalError(`Số người tham gia phải là số nguyên từ ${MIN_PARTICIPANTS} đến ${MAX_PARTICIPANTS}.`);
      inputParticipants?.focus();
      return;
    }

    if (!Number.isFinite(parsedPerPerson) || parsedPerPerson < 0) {
      showModalError('Vui lòng nhập số tiền ngân sách hợp lệ.');
      inputPerPerson?.focus();
      return;
    }

    const newTotalBudget = parsedParticipants * parsedPerPerson;
    const hasReserveValues = Boolean(
      (inputReserveMeals?.value || '').trim() ||
      (inputReserveLocalTransport?.value || '').trim() ||
      (inputReserveContingency?.value || '').trim()
    );
    const hadExistingReserves = Boolean(currentNormalized.reserves);
    const nextReserves = hasReserveValues
      ? {
          meals_vnd: parseDigits(inputReserveMeals?.value),
          local_transport_vnd: parseDigits(inputReserveLocalTransport?.value),
          contingency_vnd: parseDigits(inputReserveContingency?.value),
          meals_includes_itinerary_food: chkReserveMealsIncludeFood ? Boolean(chkReserveMealsIncludeFood.checked) : true
        }
      : hadExistingReserves
        ? null
        : undefined;

    if (!isMockApiEnabled()) {
      if (newTotalBudget <= 0) {
        showModalError('Tổng ngân sách chuyến đi phải lớn hơn 0 ₫.');
        inputPerPerson?.focus();
        return;
      }
      const submitBtn = document.getElementById('btnSubmitEditBudget');
      if (submitBtn) submitBtn.disabled = true;
      try {
        const patchPayload = {
          total_budget: newTotalBudget,
          ...(nextReserves !== undefined ? { budget_reserves: nextReserves } : {}),
          expected_revision: currentTrip.revision
        };
        const updatedTrip = await tripsService.updateTripBudgetReserves(currentTrip.trip_id, patchPayload);
        renderBudgetView(updatedTrip);
        document.dispatchEvent(new CustomEvent('tripwise:trip-updated', { detail: { trip: updatedTrip } }));
        closeEditModal();
        showToast('Đã đồng bộ ngân sách và quỹ dự trù lên máy chủ thành công!', 'success');
      } catch (err) {
        const errMsg = err?.message || 'Không thể cập nhật ngân sách lên máy chủ.';
        showModalError(errMsg);
        showToast(errMsg, 'error', 4000);
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
      return;
    }

    const peopleRatio = currentNormalized.numPeople > 0 ? parsedParticipants / currentNormalized.numPeople : 1;

    // Mock mode: Cập nhật đồng bộ activeTrip + định mức 6 nhóm chi
    const updatedTrip = JSON.parse(JSON.stringify(currentTrip));
    updatedTrip.num_people = parsedParticipants;
    updatedTrip.budget_per_person = parsedPerPerson;
    if (nextReserves !== undefined) {
      updatedTrip.budget_reserves = nextReserves
        ? {
            version: 1,
            currency: 'VND',
            ...nextReserves,
            non_contingency_reserves_vnd: nextReserves.meals_vnd + nextReserves.local_transport_vnd,
            total_reserves_vnd: nextReserves.meals_vnd + nextReserves.local_transport_vnd + nextReserves.contingency_vnd,
            meal_accounting_mode: nextReserves.meals_includes_itinerary_food ? 'ENVELOPE_MAX' : 'ADDITIVE'
          }
        : null;
    }

    const updatedCategories = currentNormalized.categories.map((cat) => {
      const nextAllocated = newTotalBudget > 0 ? Math.round((newTotalBudget * cat.defaultRatio) / 10000) * 10000 : 0;
      const nextEstimated = Math.round(cat.estimated * peopleRatio);
      return {
        key: cat.key,
        label: cat.label,
        allocated: nextAllocated,
        estimated: nextEstimated,
        percentage: cat.percentage
      };
    });

    const newTotalEst = updatedCategories.reduce((acc, c) => acc + c.estimated, 0);
    updatedTrip.budget_summary = {
      currency: 'VND',
      total_budget: newTotalBudget,
      total_estimated: newTotalEst,
      remaining_budget: newTotalBudget - newTotalEst,
      per_person_estimated: parsedParticipants > 0 ? Math.round(newTotalEst / parsedParticipants) : 0,
      categories: updatedCategories
    };

    const saved = tripsService.saveActiveTrip(updatedTrip);
    tripsService.syncTripIntoHistory(saved);
    renderBudgetView(saved);
    closeEditModal();
    showToast('Đã cập nhật ngân sách & phân bổ 6 hạng mục thành công!', 'success');
  });

  // Collapse / Expand Phân bổ nhóm chi inside Breakdown Card (mặc định thu gọn)
  let isCategoriesCollapsed = true;
  btnToggleCategoriesCollapse?.addEventListener('click', () => {
    isCategoriesCollapsed = !isCategoriesCollapsed;
    elCategoriesCard?.classList.toggle('is-collapsed', isCategoriesCollapsed);
    btnToggleCategoriesCollapse.setAttribute('aria-expanded', isCategoriesCollapsed ? 'false' : 'true');
    btnToggleCategoriesCollapse.setAttribute(
      'title',
      isCategoriesCollapsed ? 'Mở rộng phân bổ nhóm chi' : 'Thu gọn phân bổ nhóm chi'
    );
    btnToggleCategoriesCollapse.setAttribute(
      'aria-label',
      isCategoriesCollapsed ? 'Mở rộng phân bổ nhóm chi' : 'Thu gọn phân bổ nhóm chi'
    );
  });

  // ---------------------------------------------------------------------------
  // 6. Trip Switcher Change & Live Cross-Screen Events
  // ---------------------------------------------------------------------------
  tripSwitcherSelect?.addEventListener('change', async () => {
    const selectedId = tripSwitcherSelect.value;
    if (!selectedId) return;
    try {
      const nextUrl = new URL(window.location.href);
      nextUrl.searchParams.set('trip_id', selectedId);
      window.history.replaceState({}, '', nextUrl.toString());
    } catch {
      // Ignore history errors
    }
    await loadBudgetTrip(selectedId);
    if (currentTrip) {
      document.dispatchEvent(new CustomEvent('tripwise:trip-updated', { detail: { trip: currentTrip } }));
    }
    showToast(`Đang xem ngân sách: ${currentTrip?.title || 'Chuyến đi'}`, 'info', 2200);
  });

  document.addEventListener('tripwise:trip-updated', (e) => {
    const updated = e.detail?.trip;
    if (updated) {
      renderBudgetView(updated);
    }
  });

  window.addEventListener('storage', (e) => {
    if (!e.key || e.key.startsWith(EXPENSES_STORE_PREFIX) || e.key.includes('tripwise_active_trip')) {
      const latest = tripsService.getActiveTrip();
      if (latest) renderBudgetView(latest);
    }
  });

  // ---------------------------------------------------------------------------
  // 7. Bootstrap Data Load (Loading -> Data / Empty / Error + Retry)
  // ---------------------------------------------------------------------------
  async function loadBudgetTrip(explicitTripId = '') {
    showContentSections(false);
    if (budgetStateSlot) {
      renderLoadingState(budgetStateSlot, {
        message: 'Đang đồng bộ ngân sách 6 nhóm chi...',
        variant: 'skeleton',
        count: 3
      });
    }

    try {
      const params = new URLSearchParams(window.location.search);
      const urlTripId = explicitTripId || params.get('trip_id') || '';
      const forceEmpty = params.get('empty') === '1';

      if (forceEmpty) {
        renderNoTripState();
        return;
      }

      const { trip } = await tripsService.getActiveTripOrById(urlTripId);
      if (!trip) {
        renderNoTripState();
        return;
      }

      // Đồng bộ số liệu thực chi (actual_spent) trực tiếp từ GET /api/v1/trips/{id}/expenses
      let expSummary = null;
      let syncedExpenses = [];
      try {
        expSummary = await expensesService.fetchTripExpenses(trip.trip_id);
        syncedExpenses = Array.isArray(expSummary?.expenses) ? expSummary.expenses : [];
      } catch (expErr) {
        console.warn('[budget.js] Không thể đồng bộ thực chi từ API:', expErr?.message || expErr);
        syncedExpenses = readActualExpensesForTrip(trip.trip_id);
        showToast(
          expErr?.message || 'Chưa thể đồng bộ tổng thực chi mới nhất từ máy chủ.',
          'warning',
          3200
        );
      }

      currentActualExpenses = syncedExpenses;
      renderBudgetView(trip, syncedExpenses);
      expensesController.setTripAndSummary(trip.trip_id, expSummary);
    } catch (err) {
      const msg = err?.message || 'Không thể tải dữ liệu ngân sách lúc này. Vui lòng thử lại.';
      showToast(msg, 'error');
      renderErrorState(budgetStateSlot, {
        title: 'Không thể tải ngân sách chuyến đi',
        message: msg,
        onRetry: () => loadBudgetTrip(explicitTripId)
      });
    }
  }

  function renderNoTripState() {
    if (tripNameEl) tripNameEl.textContent = 'Chưa có chuyến đi';
    if (tripSwitcherWrap) tripSwitcherWrap.style.display = 'none';
    showContentSections(false);
    renderEmptyState(budgetStateSlot, {
      title: 'Chưa có ngân sách chuyến đi',
      description: 'Bạn chưa có chuyến đi nào đang hoạt động. Tạo kế hoạch mới để TripWise AI tự động lập dự toán 6 hạng mục chi phí!',
      icon: 'wallet',
      actionLabel: 'Tạo chuyến đi mới',
      onAction: () => {
        window.location.href = '../trip/plan.html';
      }
    });
  }

  loadBudgetTrip();
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initBudgetPage);
  } else {
    initBudgetPage();
  }
}
