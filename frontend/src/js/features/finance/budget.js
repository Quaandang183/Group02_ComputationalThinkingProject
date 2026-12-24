/**
 * // Đường dẫn: frontend/src/js/features/finance/budget.js
 * TripWise - Dynamic 6-Category Budget Visualization & Trip Sync Controller
 * Kết nối trực tiếp dữ liệu chuyến đi thật/mock từ trips.service.js + chi tiêu thực tế qua expenses.js,
 * chuẩn hóa 6 hạng mục (Lưu trú, Ăn uống, Vé tham quan, Di chuyển, Mua sắm/Cà phê, Dự phòng),
 * vẽ biểu đồ SVG Donut & thanh tiến trình 100% động (0 hard-code, 0 NaN/undefined).
 */

import { isMockApiEnabled } from '../../core/config.js';
import { requireAuth } from '../../core/auth-storage.js';
import {
  tripsService,
  buildAuthoritativeBudgetCategories,
  evaluateBudgetDisplayModel
} from '../../services/trips.service.js';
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

  // Cộng dồn chi tiêu thực tế thành 1 Tổng chi thực tế chung (không phân chia theo 6 nhóm chi)
  let actualSpentTotal = 0;
  (Array.isArray(actualExpenses) ? actualExpenses : []).forEach((exp) => {
    const amt = safeNonNegativeNumber(exp?.amount, 0);
    if (amt > 0) {
      actualSpentTotal += amt;
    }
  });

  const display = evaluateBudgetDisplayModel(safeTrip);
  const hasBackendAuthoritative = display.isAuthoritative;

  const metaByKey = new Map(BUDGET_CATEGORIES_META.map((m) => [m.key, m]));
  let categories = [];
  let hasPartialCategoryBreakdown = false;

  if (hasBackendAuthoritative) {
    const authCats = buildAuthoritativeBudgetCategories(summary, safeTrip);
    hasPartialCategoryBreakdown = authCats.hasPartialCategoryBreakdown;
    const totalForBars = Math.max(authCats.componentSum, display.allocatedMin, 1);

    categories = authCats.categories.map((cat) => {
      const meta = metaByKey.get(cat.key) || {
        key: cat.key,
        label: cat.label || 'Chi phí khác',
        color: '#64748B',
        defaultRatio: 0
      };
      const sharePct = cat.percentage || 0;
      const usagePct = cat.estimated > 0 ? Math.min(100, Math.round((cat.estimated / totalForBars) * 100)) : 0;
      return {
        key: cat.key,
        label: cat.label || meta.label,
        color: meta.color,
        defaultRatio: meta.defaultRatio,
        allocated: cat.allocated,
        isGuidelineAllocation: Boolean(cat.isGuidelineAllocation),
        isContingencyReserve: Boolean(cat.isContingencyReserve),
        isPartialBucket: Boolean(cat.isPartialBucket),
        estimated: cat.estimated,
        actual: 0,
        percentage: sharePct,
        usagePct,
        isOverAllocated: false
      };
    });
  } else {
    // Legacy / Mock mode fallback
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

    const rawCategories = BUDGET_CATEGORIES_META.map((meta) => {
      const found = rawCategoryMap.get(meta.key);
      return {
        key: meta.key,
        label: meta.label,
        color: meta.color,
        defaultRatio: meta.defaultRatio,
        allocated: found ? found.allocated : 0,
        estimated: found ? found.estimated : 0,
        actual: 0,
        percentage: 0,
        usagePct: 0,
        isOverAllocated: false
      };
    });

    const sumEst = rawCategories.reduce((acc, c) => acc + c.estimated, 0);
    const sumAlloc = rawCategories.reduce((acc, c) => acc + c.allocated, 0);
    const basisValues = sumEst > 0
      ? rawCategories.map((c) => c.estimated)
      : sumAlloc > 0
        ? rawCategories.map((c) => c.allocated)
        : rawCategories.map(() => 0);
    const percentages = computeLargestRemainderPercentages(basisValues);

    categories = rawCategories.map((cat, idx) => {
      const cap = cat.allocated > 0 ? cat.allocated : totalBudget > 0 ? Math.round(totalBudget * cat.defaultRatio) : 0;
      const usagePct = cap > 0 ? Math.min(100, Math.round((cat.estimated / cap) * 100)) : cat.estimated > 0 ? 100 : 0;
      return {
        ...cat,
        percentage: percentages[idx] || 0,
        usagePct,
        isOverAllocated: cap > 0 && cat.estimated > cap
      };
    });
  }

  const categoryEstimatedSum = categories.reduce((acc, c) => acc + c.estimated, 0);
  const estimatedTotal = hasBackendAuthoritative
    ? display.allocatedMin
    : categoryEstimatedSum > 0
      ? categoryEstimatedSum
      : safeNonNegativeNumber(summary.total_estimated, 0);
  const expectedExpenditureTotal = hasBackendAuthoritative ? display.expectedMin : estimatedTotal;

  const perPersonBudget = numPeople > 0 ? Math.round(totalBudget / numPeople) : 0;
  const perPersonEstimated = hasBackendAuthoritative
    ? display.allocatedPerPersonMin
    : numPeople > 0
      ? Math.round(estimatedTotal / numPeople)
      : 0;
  const expectedPerPerson = hasBackendAuthoritative ? display.expectedPerPersonMin : perPersonEstimated;
  const remainingBudget = hasBackendAuthoritative ? display.remainingMax : totalBudget - estimatedTotal;
  const remainingPerPerson = perPersonBudget - perPersonEstimated;
  const isOverBudget = hasBackendAuthoritative
    ? display.isDefiniteOver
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

  return {
    tripId: safeTrip.trip_id || '',
    currency: summary.currency || 'VND',
    numPeople,
    totalBudget,
    estimatedTotal,
    categoryEstimatedSum,
    expectedExpenditureTotal,
    allocatedBudgetTotal: estimatedTotal,
    estimatedMinTotal: display.allocatedMin,
    estimatedMaxTotal: display.allocatedMax,
    expectedMinTotal: display.expectedMin,
    expectedMaxTotal: display.expectedMax,
    actualSpentTotal,
    remainingBudget,
    remainingBudgetMin: display.remainingMin,
    remainingBudgetMax: display.remainingMax,
    perPersonBudget,
    perPersonEstimated,
    expectedPerPerson,
    allocatedPerPerson: perPersonEstimated,
    remainingPerPerson,
    isOverBudget,
    withinBudgetCertain: display.withinBudgetCertain,
    hasUnknownCosts: display.hasUnknown,
    unknownCostItemsCount: display.unknownCount,
    hasPriceRangeCosts: display.hasRange,
    hasLowerBoundCosts: display.hasLowerBound,
    hasPartialCategoryBreakdown,
    budgetStatusMessage: display.budgetStatusMessage,
    budgetWarnings: display.budgetWarnings,
    reserves: display.reserves,
    mealReserveVnd: display.mealReserveVnd,
    localTransportReserveVnd: display.localTransportReserveVnd,
    contingencyReserveVnd: display.contingencyReserveVnd,
    mealAccountingMode: display.mealAccountingMode,
    hasBackendAuthoritative,
    displayModel: display,
    overallUsagePct,
    actualUsagePct,
    hasChartData: categories.some((c) => c.estimated > 0 || (!hasBackendAuthoritative && c.allocated > 0)),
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
        const useEstimated = data.hasBackendAuthoritative || data.estimatedTotal > 0;
        const arcVal = (c) => (useEstimated ? c.estimated : (c.allocated || 0));
        const sumForArc = data.categories.reduce((acc, c) => acc + Math.max(0, arcVal(c)), 0);
        let cumulativeLen = 0;
        const segments = data.categories
          .map((cat) => {
            const val = arcVal(cat);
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
        if (cat.isContingencyReserve) {
          subMetaParts.push('Quỹ dự phòng (không tính vào dự chi thực tế)');
        } else if (cat.isPartialBucket) {
          subMetaParts.push('Phần phân bổ tối thiểu chưa tách nhóm cụ thể');
        } else if (data.hasBackendAuthoritative) {
          subMetaParts.push(cat.estimated > 0 ? `Chiếm ${cat.percentage}% tổng phân bổ` : 'Chưa có chi phí ghi nhận');
        } else if (cat.allocated > 0) {
          subMetaParts.push(`Định mức tham khảo: ${formatVnd(cat.allocated)}`);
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
    const navBottomItineraryLink = document.querySelector('.dock-btn-row[data-tab="itinerary"]');
    const navMapLink = document.getElementById('navMapLink');
    if (navBottomItineraryLink) navBottomItineraryLink.href = `../trip/itinerary.html${tidQs}`;
    if (navMapLink) navMapLink.href = `../trip/map.html${tidQs}`;

    // Meta Strip & Main Card
    if (elParticipantsText) elParticipantsText.textContent = `${data.numPeople} người`;
    if (elTotalText) elTotalText.textContent = formatVnd(data.totalBudget);
    if (elHeroPeople) elHeroPeople.textContent = `${data.numPeople} người`;
    if (elHeroTotal) elHeroTotal.textContent = formatVnd(data.totalBudget);
    if (elPerPersonAmount) elPerPersonAmount.textContent = formatVnd(data.perPersonBudget);

    const dm = data.displayModel;

    if (elOverBudgetPill) {
      if (dm.isDefiniteOver) {
        elOverBudgetPill.style.display = 'inline-flex';
        elOverBudgetPill.textContent = dm.overrunLabel;
      } else if (dm.isRangeCrossing) {
        elOverBudgetPill.style.display = 'inline-flex';
        elOverBudgetPill.textContent = 'Có thể vượt ngân sách';
      } else {
        elOverBudgetPill.style.display = 'none';
      }
    }

    if (elOverallPctLabel) {
      if (data.totalBudget <= 0) {
        elOverallPctLabel.textContent = data.estimatedTotal > 0 ? 'Chưa thiết lập hạn mức ngân sách' : 'Ngân sách 0 ₫';
      } else if (dm.isUncertainUnbounded) {
        elOverallPctLabel.textContent = `Tối thiểu ${data.overallUsagePct}% ngân sách (chưa đủ dữ liệu giá)`;
      } else if (dm.isRangeCrossing) {
        elOverallPctLabel.textContent = `Từ ${data.overallUsagePct}% ngân sách (khoảng giá có thể vượt hạn mức)`;
      } else {
        elOverallPctLabel.textContent = `Dự kiến ${data.overallUsagePct}% ngân sách`;
      }
    }

    if (elOverallBarFill) {
      elOverallBarFill.style.width = `${data.overallUsagePct}%`;
      elOverallBarFill.classList.toggle('is-over', dm.isDefiniteOver);
    }

    if (elActualSpentChip) {
      elActualSpentChip.textContent = formatVnd(data.actualSpentTotal);
    }

    // Donut & Category Legend
    renderDonutChart(data);

    // Breakdown Footer (Concise Per-Person Summary aligned with Figma Chi phí.png — zero duplication with total-group card below)
    if (elEstPerPersonText) {
      elEstPerPersonText.textContent = dm.hasReserves
        ? `Dự chi ${dm.perPersonExpectedDisplay} · Phân bổ ${dm.perPersonAllocatedDisplay}`
        : dm.perPersonAllocatedDisplay;
    }
    if (elRemainWrap) {
      elRemainWrap.classList.toggle('budget-remain-over', dm.isDefiniteOver || dm.isRangeCrossing);
      elRemainWrap.innerHTML = `<strong id="budgetRemainPerPersonText">${escapeHtml(dm.perPersonRemainingLabel)}</strong>`;
    }

    // R1.5 / BUG-06: Show ONLY material non-duplicated reserve allocations, budget overruns,
    // and missing-price indicators here (total-group figures live ONCE in #budgetSummaryCard below).
    if (elAuthoritativePanel) {
      const hasReserves = Boolean(data.reserves || data.mealReserveVnd > 0 || data.localTransportReserveVnd > 0 || data.contingencyReserveVnd > 0);
      const hasUncertainties = Boolean(data.hasUnknownCosts || data.hasPriceRangeCosts || data.hasLowerBoundCosts);
      const unknownItemsCount = Number(
        trip.budget_summary?.unknown_cost_items_count ??
        trip.budget_summary?.unknown_cost_count ??
        0
      );

      if (!hasReserves && !hasUncertainties && !dm.isDefiniteOver && !dm.isRangeCrossing) {
        elAuthoritativePanel.style.display = 'none';
        elAuthoritativePanel.innerHTML = '';
      } else {
        const blocks = [];
        if (dm.isDefiniteOver) {
          blocks.push(
            `<div class="tw-budget-compact-flag" style="color:#B3261E;">${escapeHtml(dm.overrunLabel || 'Chi tiêu dự kiến đang vượt ngân sách đã đặt.')}</div>`
          );
        } else if (dm.isRangeCrossing) {
          blocks.push(
            `<div class="tw-budget-compact-flag" style="color:#B3261E;">Khoảng giá tham khảo có thể vượt hạn mức ngân sách.</div>`
          );
        }
        if (hasReserves) {
          const reserveParts = [
            data.mealReserveVnd > 0 ? `Ăn uống ${formatVnd(data.mealReserveVnd)}` : '',
            data.localTransportReserveVnd > 0 ? `Nội thành ${formatVnd(data.localTransportReserveVnd)}` : '',
            data.contingencyReserveVnd > 0 ? `Dự phòng ${formatVnd(data.contingencyReserveVnd)}` : ''
          ].filter(Boolean);
          if (reserveParts.length > 0) {
            blocks.push(
              `<div class="tw-budget-compact-sub">Khoản dự trù: ${escapeHtml(reserveParts.join(' · '))}</div>`
            );
          }
        }
        if (hasUncertainties) {
          const missingLabel =
            unknownItemsCount > 0
              ? `Còn ${unknownItemsCount} khoản chưa rõ giá — ngân sách còn lại là ước tính tối đa.`
              : 'Một số khoản chưa rõ giá cố định — ngân sách còn lại là ước tính tối đa.';
          blocks.push(`<div class="tw-budget-compact-flag">${escapeHtml(missingLabel)}</div>`);
        }
        elAuthoritativePanel.style.display = blocks.length > 0 ? 'block' : 'none';
        elAuthoritativePanel.innerHTML = blocks.join('');
      }
    }

    // 6-Category Detailed List + Count Badge (không gắn con số vào tiêu đề)
    if (elCategoriesCountBadge) {
      elCategoriesCountBadge.textContent = data.hasPartialCategoryBreakdown
        ? `${data.categories.length} hạng mục (tối thiểu)`
        : `${data.categories.length} hạng mục`;
    }
    renderCategoriesBreakdown(data);

    // Summary Card (Single Authoritative Total-Group Summary matching Figma Chi phí.png)
    if (elSummaryTotalVal) {
      const cleanGroupVal = String(dm.allocatedDisplay || '').replace(/\s*\(\+\d+\s+mục chưa rõ giá\)/i, '').trim() || dm.allocatedDisplay;
      elSummaryTotalVal.textContent = cleanGroupVal;
    }
    if (elSummaryActualVal) {
      elSummaryActualVal.textContent = formatVnd(data.actualSpentTotal);
    }
    if (elActualPerPersonVal && (!expensesController || !actualExpenses.length)) {
      const perPersonActual = data.numPeople > 0 ? Math.round(data.actualSpentTotal / data.numPeople) : data.actualSpentTotal;
      elActualPerPersonVal.textContent = formatVnd(perPersonActual);
    }
    if (elSummaryRemainPill) {
      elSummaryRemainPill.classList.toggle('is-over', dm.isDefiniteOver || dm.isRangeCrossing);
      elSummaryRemainPill.textContent = dm.remainingLabel;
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

  const participantsReadonlyNote = document.getElementById('budgetParticipantsReadonlyNote');

  function syncStepperButtons(val) {
    const isRealMode = !isMockApiEnabled();
    if (btnDec) {
      btnDec.disabled = isRealMode || val <= MIN_PARTICIPANTS;
      btnDec.classList.toggle('disabled', btnDec.disabled);
    }
    if (btnInc) {
      btnInc.disabled = isRealMode || val >= MAX_PARTICIPANTS;
      btnInc.classList.toggle('disabled', btnInc.disabled);
    }
    if (inputParticipants) {
      inputParticipants.readOnly = isRealMode;
      inputParticipants.setAttribute('aria-readonly', isRealMode ? 'true' : 'false');
    }
    if (participantsReadonlyNote) {
      participantsReadonlyNote.style.display = isRealMode ? 'block' : 'none';
    }
  }

  function updateModalPreview() {
    const isRealMode = !isMockApiEnabled();
    const serverParty = currentNormalized?.numPeople || 1;
    const rawP = parseInt(inputParticipants ? inputParticipants.value : serverParty, 10);
    const safeP = isRealMode
      ? serverParty
      : Number.isInteger(rawP) && rawP >= MIN_PARTICIPANTS
        ? Math.min(rawP, MAX_PARTICIPANTS)
        : 0;
    const b = parseDigits(inputPerPerson ? inputPerPerson.value : currentNormalized?.perPersonBudget || 0);
    const safeB = b >= 0 ? b : 0;

    syncStepperButtons(safeP || MIN_PARTICIPANTS);
    if (previewTotalBudget) previewTotalBudget.textContent = formatVnd(safeP * safeB);
    if (previewTotalEst) {
      previewTotalEst.textContent = isRealMode && currentNormalized?.displayModel
        ? currentNormalized.displayModel.allocatedDisplay
        : formatVnd(safeP * (currentNormalized?.perPersonEstimated || 0));
    }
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
    if (!isMockApiEnabled() && inputPerPerson) {
      inputPerPerson.focus();
    } else if (inputParticipants) {
      inputParticipants.focus();
    }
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
    if (!inputParticipants || !isMockApiEnabled()) return;
    const cur = parseInt(inputParticipants.value, 10) || MIN_PARTICIPANTS;
    inputParticipants.value = String(Math.max(MIN_PARTICIPANTS, cur - 1));
    clearModalError();
    updateModalPreview();
  });

  btnInc?.addEventListener('click', () => {
    if (!inputParticipants || !isMockApiEnabled()) return;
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

    const isRealMode = !isMockApiEnabled();
    const effectiveParticipants = isRealMode
      ? Math.max(1, currentNormalized.numPeople)
      : parseInt(inputParticipants ? inputParticipants.value : '', 10);
    const parsedPerPerson = parseDigits(inputPerPerson ? inputPerPerson.value : '');

    if (!Number.isInteger(effectiveParticipants) || effectiveParticipants < MIN_PARTICIPANTS || effectiveParticipants > MAX_PARTICIPANTS) {
      showModalError(`Số người tham gia phải là số nguyên từ ${MIN_PARTICIPANTS} đến ${MAX_PARTICIPANTS}.`);
      inputParticipants?.focus();
      return;
    }

    if (!Number.isFinite(parsedPerPerson) || parsedPerPerson < 0) {
      showModalError('Vui lòng nhập số tiền ngân sách hợp lệ.');
      inputPerPerson?.focus();
      return;
    }

    const newTotalBudget = effectiveParticipants * parsedPerPerson;
    const parsedParticipants = effectiveParticipants;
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
      currentTrip = null;
      if (tripNameEl) tripNameEl.textContent = 'Không thể tải ngân sách';
      if (tripSwitcherWrap) tripSwitcherWrap.style.display = 'none';
      showContentSections(false);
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
