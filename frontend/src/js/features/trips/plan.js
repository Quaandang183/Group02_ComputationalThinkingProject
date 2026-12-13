/**
 * // Đường dẫn: frontend/src/js/features/trips/plan.js
 * TripWise - Plan Trip Screen Controller (src/screens/trip/plan.html)
 * Kết nối form lập kế hoạch với POST /api/v1/trips/generate qua tripsService.
 */

import { tripsService } from '../../services/trips.service.js';
import '../../core/config.js';
import {
  setButtonLoading,
  showToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

const MIN_BUDGET_VND = 200000;

const PROVINCES_LIST = [
  'An Giang', 'Bà Rịa - Vũng Tàu', 'Bắc Giang', 'Bắc Kạn', 'Bạc Liêu',
  'Bắc Ninh', 'Bến Tre', 'Bình Định', 'Bình Dương', 'Bình Phước',
  'Bình Thuận', 'Cà Mau', 'Cần Thơ', 'Cao Bằng', 'Đà Lạt, Lâm Đồng',
  'Đà Nẵng', 'Đắk Lắk', 'Đắk Nông', 'Điện Biên', 'Đồng Nai',
  'Đồng Tháp', 'Gia Lai', 'Hà Giang', 'Hà Nam', 'Hà Nội',
  'Hà Tĩnh', 'Hải Dương', 'Hải Phòng', 'Hậu Giang', 'Hòa Bình',
  'Hưng Yên', 'Khánh Hòa (Nha Trang)', 'Kiên Giang (Phú Quốc)', 'Kon Tum', 'Lai Châu',
  'Lâm Đồng', 'Lạng Sơn', 'Lào Cai (Sa Pa)', 'Long An', 'Nam Định',
  'Nghệ An', 'Ninh Bình', 'Ninh Thuận', 'Phú Thọ', 'Phú Yên',
  'Quảng Bình', 'Quảng Nam (Hội An)', 'Quảng Ngãi', 'Quảng Ninh', 'Quảng Trị',
  'Sóc Trăng', 'Sơn La', 'Tây Ninh', 'Thái Bình', 'Thái Nguyên',
  'Thanh Hóa', 'Thừa Thiên Huế', 'Tiền Giang', 'TP. Hồ Chí Minh', 'Trà Vinh',
  'Tuyên Quang', 'Vĩnh Long', 'Vĩnh Phúc', 'Yên Bái'
];

function cleanStr(s) {
  return String(s || '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .trim();
}

function pad(n) {
  return n < 10 ? `0${n}` : String(n);
}

function formatDateVN(d) {
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()}`;
}

function formatDateISO(d) {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function parseSingleDate(raw) {
  const str = String(raw || '').trim();
  if (!str) return null;

  // DD/MM/YYYY
  const vnMatch = str.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/);
  if (vnMatch) {
    const day = parseInt(vnMatch[1], 10);
    const month = parseInt(vnMatch[2], 10);
    const year = parseInt(vnMatch[3], 10);
    const d = new Date(year, month - 1, day);
    if (d.getFullYear() === year && d.getMonth() === month - 1 && d.getDate() === day) {
      return d;
    }
    return null;
  }

  // YYYY-MM-DD
  const isoMatch = str.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  if (isoMatch) {
    const year = parseInt(isoMatch[1], 10);
    const month = parseInt(isoMatch[2], 10);
    const day = parseInt(isoMatch[3], 10);
    const d = new Date(year, month - 1, day);
    if (d.getFullYear() === year && d.getMonth() === month - 1 && d.getDate() === day) {
      return d;
    }
    return null;
  }

  return null;
}

function parseDateRangeText(text) {
  const raw = String(text || '').trim();
  if (!raw) return { start: null, end: null, formatError: false };

  const parts = raw.split(/\s+-\s+|(?<=\d{4})-(?=\d{1,2}\/|\d{4}-)/);
  if (parts.length !== 2) {
    return { start: null, end: null, formatError: true };
  }

  const start = parseSingleDate(parts[0]);
  const end = parseSingleDate(parts[1]);
  if (!start || !end) {
    return { start, end, formatError: true };
  }
  return { start, end, formatError: false };
}

function parseVndNumber(raw) {
  const str = String(raw || '').trim();
  if (!str) return NaN;
  if (str.startsWith('-')) return -Math.abs(parseInt(str.replace(/\D/g, ''), 10) || 0);
  const digits = str.replace(/\D/g, '');
  if (!digits) return NaN;
  return parseInt(digits, 10);
}

function setFieldError(fieldGroupEl, inputContainerEl, errorId, message) {
  if (!fieldGroupEl) return;
  let errEl = document.getElementById(errorId);
  if (!message) {
    if (errEl) {
      errEl.textContent = '';
      errEl.style.display = 'none';
    }
    if (inputContainerEl) inputContainerEl.classList.remove('has-error');
    return;
  }

  if (!errEl) {
    errEl = document.createElement('div');
    errEl.id = errorId;
    errEl.className = 'plan-field-error';
    errEl.setAttribute('role', 'alert');
    fieldGroupEl.appendChild(errEl);
  }
  errEl.textContent = message;
  errEl.style.display = 'block';
  if (inputContainerEl) inputContainerEl.classList.add('has-error');
}

function initPlanPage() {
  initGlobalNetworkAndKeyboardGuard();
  const formPlan = document.getElementById('planTripPageForm');
  const inputTripName = document.getElementById('planTripName');
  const inputDest = document.getElementById('planDestination');
  const destContainer = document.getElementById('destInputContainer');
  const departFrame = document.getElementById('departSuggestionFrame');
  const destSearchInput = document.getElementById('destinationSearchInput');
  const departList = document.getElementById('departProvincesList');

  const inputDates = document.getElementById('planDates');
  const datesContainer = document.getElementById('datesInputContainer');
  const popoverCal = document.getElementById('calendarPopover');
  const calMonthTitle = document.getElementById('calMonthTitle');
  const btnCalPrev = document.getElementById('btnCalPrev');
  const btnCalNext = document.getElementById('btnCalNext');
  const calDaysGrid = document.getElementById('calendarDaysGrid');
  const calSelectedInfo = document.getElementById('calSelectedInfo');
  const btnCalApply = document.getElementById('btnCalApply');

  const inputAdults = document.getElementById('planAdults');
  const inputChildren = document.getElementById('planChildren');
  const btnAdultsMinus = document.getElementById('btnAdultsMinus');
  const btnAdultsPlus = document.getElementById('btnAdultsPlus');
  const btnChildrenMinus = document.getElementById('btnChildrenMinus');
  const btnChildrenPlus = document.getElementById('btnChildrenPlus');

  const inputBudget = document.getElementById('planBudget');
  const budgetTotalHint = document.getElementById('planBudgetTotalHint');
  const inputNotes = document.getElementById('planNotes');
  const tagButtons = document.querySelectorAll('.plan-tag-btn');
  const btnSubmitPlan = document.getElementById('btnSubmitPlan');

  const loadingOverlay = document.getElementById('planAiLoadingOverlay');
  const submitErrorBanner = document.getElementById('planSubmitErrorBanner');
  const submitErrorText = document.getElementById('planSubmitErrorText');
  const btnRetryPlan = document.getElementById('btnRetryPlan');

  if (!formPlan || !inputDest || !inputDates || !inputAdults || !inputBudget || !btnSubmitPlan) {
    return;
  }

  const destGroup = destContainer?.closest('.plan-field-group');
  const datesGroup = datesContainer?.closest('.plan-field-group');
  const adultsContainer = inputAdults.closest('.plan-input-container');
  const adultsGroup = inputAdults.closest('.plan-field-group');
  const budgetContainer = inputBudget.closest('.plan-input-container');
  const budgetGroup = inputBudget.closest('.plan-field-group');

  // ---------------------------------------------------------------------------
  // 1. Pre-fill destination from URL query (?destination=...)
  // ---------------------------------------------------------------------------
  try {
    const params = new URLSearchParams(window.location.search);
    const destParam = params.get('destination');
    if (destParam && destParam.trim()) {
      const q = cleanStr(destParam);
      const matched = PROVINCES_LIST.find((p) => cleanStr(p) === q) ||
        PROVINCES_LIST.find((p) => cleanStr(p).includes(q));
      inputDest.value = matched || destParam.trim();
    }
  } catch {
    // Ignore invalid query string
  }

  // ---------------------------------------------------------------------------
  // 2. Destination Dropdown & Realtime Search
  // ---------------------------------------------------------------------------
  function renderProvinces(filterText = '') {
    if (!departList) return;
    departList.innerHTML = '';
    const q = cleanStr(filterText);
    const filtered = PROVINCES_LIST.filter((p) => cleanStr(p).includes(q));

    if (filtered.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'depart-no-results';
      empty.style.padding = '12px';
      empty.style.fontSize = '12px';
      empty.style.color = '#7A9485';
      empty.style.textAlign = 'center';
      empty.textContent = 'Không tìm thấy tỉnh thành phù hợp';
      departList.appendChild(empty);
      return;
    }

    filtered.forEach((prov) => {
      const item = document.createElement('div');
      item.className = 'depart-province-item';
      if (inputDest.value.trim() === prov) {
        item.classList.add('selected');
      }
      item.innerHTML = `
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0"></path>
          <circle cx="12" cy="10" r="3"></circle>
        </svg>
        <span>${prov}</span>
      `;
      item.addEventListener('click', (e) => {
        e.stopPropagation();
        inputDest.value = prov;
        departFrame?.classList.remove('open');
        setFieldError(destGroup, destContainer, 'errPlanDestination', '');
      });
      departList.appendChild(item);
    });
  }

  function normalizeDestinationOnBlur() {
    const val = inputDest.value.trim();
    if (!val) return;
    const q = cleanStr(val);
    const matched = PROVINCES_LIST.find((p) => cleanStr(p) === q) ||
      PROVINCES_LIST.find((p) => cleanStr(p).includes(q) && q.length >= 3);
    if (matched) {
      inputDest.value = matched;
      setFieldError(destGroup, destContainer, 'errPlanDestination', '');
    }
  }

  if (inputDest && departFrame) {
    inputDest.addEventListener('focus', () => {
      renderProvinces(destSearchInput ? destSearchInput.value : '');
      departFrame.classList.add('open');
      popoverCal?.classList.remove('open');
    });

    inputDest.addEventListener('input', () => {
      if (destSearchInput) destSearchInput.value = inputDest.value;
      renderProvinces(inputDest.value);
      departFrame.classList.add('open');
      setFieldError(destGroup, destContainer, 'errPlanDestination', '');
    });

    inputDest.addEventListener('blur', () => {
      setTimeout(normalizeDestinationOnBlur, 180);
    });

    destSearchInput?.addEventListener('input', (e) => {
      renderProvinces(e.target.value);
    });
  }

  // ---------------------------------------------------------------------------
  // 3. Interactive Calendar Picker (Start Date -> End Date)
  // ---------------------------------------------------------------------------
  let calYear = 2026;
  let calMonth = 11; // 0-indexed: 11 = Tháng 12, 2026
  let startDate = null;
  let endDate = null;

  function renderCalendar() {
    if (!calMonthTitle || !calDaysGrid) return;
    calMonthTitle.textContent = `Tháng ${calMonth + 1}, ${calYear}`;
    calDaysGrid.innerHTML = '';

    const firstDayDow = new Date(calYear, calMonth, 1).getDay();
    const startOffset = (firstDayDow + 6) % 7;
    const totalDays = new Date(calYear, calMonth + 1, 0).getDate();

    for (let i = 0; i < startOffset; i++) {
      const empty = document.createElement('div');
      empty.className = 'cal-day empty';
      calDaysGrid.appendChild(empty);
    }

    const startVal = startDate ? new Date(startDate.getFullYear(), startDate.getMonth(), startDate.getDate()).getTime() : null;
    const endVal = endDate ? new Date(endDate.getFullYear(), endDate.getMonth(), endDate.getDate()).getTime() : null;

    for (let day = 1; day <= totalDays; day++) {
      const cell = document.createElement('div');
      cell.className = 'cal-day';
      cell.textContent = day;

      const cellDate = new Date(calYear, calMonth, day);
      const cellVal = cellDate.getTime();

      if (startVal && cellVal === startVal) cell.classList.add('range-start');
      if (endVal && cellVal === endVal) cell.classList.add('range-end');
      if (startVal && endVal && cellVal > startVal && cellVal < endVal) cell.classList.add('in-range');

      cell.addEventListener('click', (e) => {
        e.stopPropagation();
        if (!startDate || (startDate && endDate)) {
          startDate = cellDate;
          endDate = null;
        } else if (startDate && !endDate) {
          endDate = cellDate;
        }
        updateDateValues();
        renderCalendar();
      });

      calDaysGrid.appendChild(cell);
    }
  }

  function updateDateValues() {
    if (startDate && endDate) {
      const textRange = `${formatDateVN(startDate)} - ${formatDateVN(endDate)}`;
      if (calSelectedInfo) calSelectedInfo.textContent = textRange;
      inputDates.value = textRange;
      inputDates.dataset.startDate = formatDateISO(startDate);
      inputDates.dataset.endDate = formatDateISO(endDate);
      if (endDate < startDate) {
        setFieldError(datesGroup, datesContainer, 'errPlanDates', 'Ngày kết thúc phải lớn hơn hoặc bằng ngày bắt đầu.');
      } else {
        setFieldError(datesGroup, datesContainer, 'errPlanDates', '');
      }
    } else if (startDate) {
      const textSingle = formatDateVN(startDate);
      if (calSelectedInfo) calSelectedInfo.textContent = `${textSingle} (chọn ngày về)`;
      inputDates.value = `${textSingle} - `;
      inputDates.dataset.startDate = formatDateISO(startDate);
      inputDates.dataset.endDate = '';
    } else {
      if (calSelectedInfo) calSelectedInfo.textContent = 'Chưa chọn ngày';
      inputDates.value = '';
      inputDates.dataset.startDate = '';
      inputDates.dataset.endDate = '';
    }
  }

  btnCalPrev?.addEventListener('click', (e) => {
    e.stopPropagation();
    calMonth--;
    if (calMonth < 0) {
      calMonth = 11;
      calYear--;
    }
    renderCalendar();
  });

  btnCalNext?.addEventListener('click', (e) => {
    e.stopPropagation();
    calMonth++;
    if (calMonth > 11) {
      calMonth = 0;
      calYear++;
    }
    renderCalendar();
  });

  if (datesContainer && popoverCal) {
    datesContainer.addEventListener('click', () => {
      renderCalendar();
      popoverCal.classList.toggle('open');
      departFrame?.classList.remove('open');
    });

    btnCalApply?.addEventListener('click', (e) => {
      e.stopPropagation();
      popoverCal.classList.remove('open');
    });
  }

  // ---------------------------------------------------------------------------
  // 4. Guest Steppers (- / +) & Live Budget Hint
  // ---------------------------------------------------------------------------
  function getAdultsCount() {
    const val = parseInt(inputAdults.value, 10);
    return Number.isNaN(val) ? 0 : val;
  }

  function getChildrenCount() {
    if (!inputChildren || inputChildren.value.trim() === '') return 0;
    const val = parseInt(inputChildren.value, 10);
    return Number.isNaN(val) ? 0 : Math.max(0, val);
  }

  function updateBudgetHint() {
    if (!budgetTotalHint) return;
    const perPerson = parseVndNumber(inputBudget.value);
    const totalPeople = Math.max(1, getAdultsCount() + getChildrenCount());
    if (!Number.isNaN(perPerson) && perPerson >= MIN_BUDGET_VND) {
      const total = perPerson * totalPeople;
      budgetTotalHint.textContent = `Tổng ngân sách dự kiến (${totalPeople} người): ${total.toLocaleString('vi-VN')}đ`;
      budgetTotalHint.style.display = 'block';
    } else {
      budgetTotalHint.textContent = '';
      budgetTotalHint.style.display = 'none';
    }
  }

  function stepValue(inputEl, delta, minVal, maxVal = 99) {
    if (!inputEl) return;
    const fallback = inputEl === inputAdults ? 1 : 0;
    const current = inputEl.value.trim() === '' ? fallback : parseInt(inputEl.value, 10);
    const safeCurrent = Number.isNaN(current) ? fallback : current;
    const next = Math.min(maxVal, Math.max(minVal, safeCurrent + delta));
    inputEl.value = String(next);
    if (inputEl === inputAdults) {
      setFieldError(adultsGroup, adultsContainer, 'errPlanAdults', '');
    }
    updateBudgetHint();
  }

  btnAdultsMinus?.addEventListener('click', () => stepValue(inputAdults, -1, 1));
  btnAdultsPlus?.addEventListener('click', () => stepValue(inputAdults, 1, 1));
  btnChildrenMinus?.addEventListener('click', () => stepValue(inputChildren, -1, 0));
  btnChildrenPlus?.addEventListener('click', () => stepValue(inputChildren, 1, 0));

  inputAdults.addEventListener('input', () => {
    setFieldError(adultsGroup, adultsContainer, 'errPlanAdults', '');
    updateBudgetHint();
  });

  inputChildren?.addEventListener('input', () => {
    if (inputChildren.value !== '' && parseInt(inputChildren.value, 10) < 0) {
      inputChildren.value = '0';
    }
    updateBudgetHint();
  });

  inputBudget.addEventListener('input', (e) => {
    const raw = e.target.value;
    if (raw.trim() === '0') {
      e.target.value = '0';
    } else {
      const digitsOnly = raw.replace(/\D/g, '');
      e.target.value = digitsOnly ? Number(digitsOnly).toLocaleString('vi-VN') : '';
    }
    setFieldError(budgetGroup, budgetContainer, 'errPlanBudget', '');
    updateBudgetHint();
  });

  // ---------------------------------------------------------------------------
  // 5. Preference Tags Toggle
  // ---------------------------------------------------------------------------
  tagButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      const isSelected = btn.classList.toggle('selected');
      btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
    });
  });

  // ---------------------------------------------------------------------------
  // 6. Strict Field-Level Validation
  // ---------------------------------------------------------------------------
  function resolveDates() {
    // Ưu tiên chuỗi trong ô inputDates (để hỗ trợ cả calendar lẫn nhập/set giá trị)
    const parsed = parseDateRangeText(inputDates.value);
    if (parsed.start && parsed.end) {
      return { start: parsed.start, end: parsed.end, formatError: false };
    }
    if (startDate && endDate) {
      return { start: startDate, end: endDate, formatError: false };
    }
    return { start: parsed.start, end: parsed.end, formatError: true };
  }

  function validateAllFields() {
    let isValid = true;
    let firstErrorEl = null;

    // 1. Điểm đến
    const destination = inputDest.value.trim();
    if (!destination) {
      setFieldError(destGroup, destContainer, 'errPlanDestination', 'Vui lòng chọn hoặc nhập điểm đến cho chuyến đi.');
      isValid = false;
      firstErrorEl = firstErrorEl || inputDest;
    } else {
      setFieldError(destGroup, destContainer, 'errPlanDestination', '');
    }

    // 2. Thời gian chuyến đi
    const { start, end, formatError } = resolveDates();
    if (!inputDates.value.trim() || formatError || !start || !end) {
      setFieldError(datesGroup, datesContainer, 'errPlanDates', 'Vui lòng chọn đầy đủ ngày đi và ngày về hợp lệ.');
      isValid = false;
      firstErrorEl = firstErrorEl || inputDates;
    } else if (end.getTime() < start.getTime()) {
      setFieldError(datesGroup, datesContainer, 'errPlanDates', 'Ngày kết thúc phải lớn hơn hoặc bằng ngày bắt đầu.');
      isValid = false;
      firstErrorEl = firstErrorEl || inputDates;
    } else {
      setFieldError(datesGroup, datesContainer, 'errPlanDates', '');
    }

    // 3. Số lượng người đi
    const adults = getAdultsCount();
    const children = getChildrenCount();
    const numPeople = adults + children;
    if (adults < 1 || numPeople < 1) {
      setFieldError(adultsGroup, adultsContainer, 'errPlanAdults', 'Số người lớn tối thiểu là 1.');
      isValid = false;
      firstErrorEl = firstErrorEl || inputAdults;
    } else {
      setFieldError(adultsGroup, adultsContainer, 'errPlanAdults', '');
    }

    // 4. Ngân sách
    const budgetPerPerson = parseVndNumber(inputBudget.value);
    if (Number.isNaN(budgetPerPerson) || budgetPerPerson <= 0) {
      setFieldError(budgetGroup, budgetContainer, 'errPlanBudget', 'Vui lòng nhập ngân sách dự kiến hợp lệ (lớn hơn 0).');
      isValid = false;
      firstErrorEl = firstErrorEl || inputBudget;
    } else if (budgetPerPerson < MIN_BUDGET_VND) {
      setFieldError(budgetGroup, budgetContainer, 'errPlanBudget', 'Ngân sách dự kiến tối thiểu từ 200.000 VNĐ.');
      isValid = false;
      firstErrorEl = firstErrorEl || inputBudget;
    } else {
      setFieldError(budgetGroup, budgetContainer, 'errPlanBudget', '');
    }

    if (!isValid && firstErrorEl && typeof firstErrorEl.scrollIntoView === 'function') {
      firstErrorEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }

    return {
      isValid,
      values: isValid
        ? {
            title: inputTripName ? inputTripName.value.trim() : '',
            destination,
            start_date: formatDateISO(start),
            end_date: formatDateISO(end),
            adults,
            children,
            num_people: numPeople,
            budget_per_person: budgetPerPerson,
            budget: budgetPerPerson * numPeople,
            travel_style: Array.from(document.querySelectorAll('.plan-tag-btn.selected')).map((b) => b.dataset.tag),
            preferences: Array.from(document.querySelectorAll('.plan-tag-btn.selected')).map((b) => b.dataset.tag),
            notes: inputNotes ? inputNotes.value.trim() : ''
          }
        : null
    };
  }

  // ---------------------------------------------------------------------------
  // 7. Submit + AI Loading State + Error Retry
  // ---------------------------------------------------------------------------
  let isSubmitting = false;

  function showSubmitError(msg) {
    if (!submitErrorBanner || !submitErrorText) return;
    if (!msg) {
      submitErrorBanner.style.display = 'none';
      submitErrorText.textContent = '';
      return;
    }
    submitErrorText.textContent = msg;
    submitErrorBanner.style.display = 'flex';
  }

  function setLoadingState(loading) {
    isSubmitting = loading;
    setButtonLoading(btnSubmitPlan, loading, 'AI đang thiết kế lịch trình...');
    btnSubmitPlan.classList.toggle('is-loading', loading);
    if (loadingOverlay) {
      loadingOverlay.classList.toggle('active', loading);
      loadingOverlay.setAttribute('aria-hidden', loading ? 'false' : 'true');
    }
  }

  async function executeGenerateTrip() {
    if (isSubmitting) return;
    showSubmitError('');

    const { isValid, values } = validateAllFields();
    if (!isValid || !values) return;

    setLoadingState(true);

    try {
      const tripDraft = await tripsService.generateTripPlan(values);
      window.location.href = `./proposal.html?trip_id=${encodeURIComponent(tripDraft.trip_id)}`;
    } catch (error) {
      setLoadingState(false);
      const errMsg = error?.message || 'Không thể tạo lịch trình lúc này. Vui lòng kiểm tra kết nối và thử lại.';
      showSubmitError(errMsg);
      showToast(errMsg, 'error');
    }
  }

  formPlan.addEventListener('submit', (e) => {
    e.preventDefault();
    executeGenerateTrip();
  });

  btnRetryPlan?.addEventListener('click', () => {
    executeGenerateTrip();
  });

  // Đóng dropdown khi click ra ngoài
  document.addEventListener('click', (e) => {
    if (departFrame && destContainer && !destContainer.contains(e.target) && !departFrame.contains(e.target)) {
      departFrame.classList.remove('open');
    }
    if (popoverCal && datesContainer && !datesContainer.contains(e.target) && !popoverCal.contains(e.target)) {
      popoverCal.classList.remove('open');
    }
  });

  // Khởi tạo ban đầu
  renderProvinces();
  renderCalendar();
  updateBudgetHint();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initPlanPage);
} else {
  initPlanPage();
}
