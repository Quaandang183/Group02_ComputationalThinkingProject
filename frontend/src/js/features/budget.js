/**
 * // Đường dẫn: frontend/src/js/features/budget.js
 * TripWise - Budget Formatting, Active Trip Sync (Title, ACTIVE Meta, Group Bar)
 * & Edit Modal Real-Time Recalculation Controller
 */

import { tripsService } from '../services/trips.service.js';
import { MOCK_APPLIED_TRIP_ACTIVE } from '../services/mock-data.js';

export function formatCurrency(amount, currency = 'VND') {
  return new Intl.NumberFormat('vi-VN', { style: 'currency', currency }).format(amount);
}

function formatIsoDateVN(isoStr) {
  if (!isoStr) return '';
  const m = String(isoStr).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return isoStr;
  return `${m[3]}/${m[2]}/${m[1]}`;
}

async function resolveCurrentBudgetTrip() {
  const params = new URLSearchParams(window.location.search);
  const urlTripId = params.get('trip_id') || '';
  try {
    const { trip } = await tripsService.getActiveTripOrById(urlTripId);
    if (trip) return trip;
  } catch {
    // Fallback to cached active or mock trip
  }
  return tripsService.getActiveTrip() || tripsService.getCurrentDraftTrip() || MOCK_APPLIED_TRIP_ACTIVE;
}

async function initBudgetEditFeature() {
  const activeTrip = await resolveCurrentBudgetTrip();

  const tripNameEl = document.getElementById('budgetTripName') || document.querySelector('.trip-name-txt');
  const statusBadgeEl = document.getElementById('budgetStatusBadge');
  const tripDestEl = document.getElementById('budgetTripDest');
  const tripDatesEl = document.getElementById('budgetTripDates');
  const tabItineraryLink = document.getElementById('tabItineraryLink') || document.querySelector('.pill-tab-toggle a[href*="itinerary.html"]');
  const tabBudgetLink = document.getElementById('tabBudgetLink') || document.querySelector('.pill-tab-toggle a[href*="budget.html"]');

  if (activeTrip) {
    if (tripNameEl && activeTrip.title) {
      tripNameEl.textContent = activeTrip.title;
    }
    if (statusBadgeEl) {
      statusBadgeEl.textContent = activeTrip.status || 'ACTIVE';
    }
    if (tripDestEl) {
      tripDestEl.textContent = activeTrip.destination || 'Đà Lạt, Lâm Đồng';
    }
    if (tripDatesEl) {
      tripDatesEl.textContent =
        activeTrip.start_date && activeTrip.end_date
          ? `${formatIsoDateVN(activeTrip.start_date)} – ${formatIsoDateVN(activeTrip.end_date)}`
          : `${activeTrip.days?.length || 3} ngày`;
    }
    const tid = activeTrip.trip_id ? `?trip_id=${encodeURIComponent(activeTrip.trip_id)}` : '';
    if (tabItineraryLink && tid) tabItineraryLink.href = `../trip/itinerary.html${tid}`;
    if (tabBudgetLink && tid) tabBudgetLink.href = `budget.html${tid}`;
  }

  const btnEditBudget = document.getElementById('btnEditBudget');
  const modalEditBudget = document.getElementById('modalEditBudget');
  const formEditBudget = document.getElementById('formEditBudget');

  if (!btnEditBudget || !modalEditBudget || !formEditBudget) {
    return;
  }

  btnEditBudget.removeAttribute('onclick');

  const btnClose = document.getElementById('btnCloseEditBudget');
  const btnCancel = document.getElementById('btnCancelEditBudget');
  const btnDec = document.getElementById('btnDecParticipants');
  const btnInc = document.getElementById('btnIncParticipants');
  const inputParticipants = document.getElementById('inputBudgetParticipants');
  const inputPerPerson = document.getElementById('inputBudgetPerPerson');
  const previewTotalBudget = document.getElementById('previewTotalBudget');
  const previewTotalEst = document.getElementById('previewTotalEst');
  const errorBox = document.getElementById('budgetEditError');

  const elParticipantsText = document.getElementById('budgetParticipantsText');
  const elTotalText = document.getElementById('budgetTotalText');
  const elPerPersonAmount = document.getElementById('budgetPerPersonAmount');
  const elDonutNum = document.getElementById('budgetDonutNum');
  const elDonutUnit = document.getElementById('budgetDonutUnit');
  const elEstPerPersonText = document.getElementById('budgetEstPerPersonText');
  const elRemainWrap = document.getElementById('budgetRemainWrap');
  const elSummaryTotalVal = document.getElementById('budgetSummaryTotalVal');

  const STORAGE_KEY = 'tripwise_budget_state';
  const ESTIMATED_PER_PERSON =
    Number(activeTrip?.budget_summary?.per_person_estimated) > 0
      ? Math.round(Number(activeTrip.budget_summary.per_person_estimated))
      : 2850000;
  const MIN_PARTICIPANTS = 1;
  const MAX_PARTICIPANTS = 99;

  const initialParticipants = Number(activeTrip?.num_people) >= 1 ? Number(activeTrip.num_people) : 2;
  const initialTotalBudget = Number(activeTrip?.budget_summary?.total_budget) || initialParticipants * 3000000;

  const state = {
    participants: initialParticipants,
    budgetPerPerson: Math.max(100000, Math.round(initialTotalBudget / initialParticipants))
  };

  const formatNumberDot = (num) => {
    const safeNum = Math.round(Number(num) || 0);
    return safeNum.toString().replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  };

  const formatVND = (num) => `${formatNumberDot(num)}đ`;
  const formatVNDSpaced = (num) => `${formatNumberDot(num)} đ`;

  const parseDigits = (val) => {
    const cleaned = String(val || '').replace(/\D/g, '').slice(0, 12);
    return cleaned ? parseInt(cleaned, 10) : 0;
  };

  const formatDonutAmount = (amount) => {
    if (amount >= 1000000) {
      const millions = amount / 1000000;
      const formatted = Number.isInteger(millions)
        ? millions.toString()
        : millions.toFixed(2).replace(/0+$/, '').replace(/\.$/, '').replace('.', ',');
      return { num: formatted, unit: 'triệu' };
    }
    const thousands = Math.round(amount / 1000);
    return { num: formatNumberDot(thousands), unit: 'nghìn' };
  };

  const loadSavedState = () => {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const parsed = JSON.parse(raw);
      // Only restore local override if it matches the active trip_id (or legacy record)
      if (parsed.tripId && activeTrip?.trip_id && parsed.tripId !== activeTrip.trip_id) {
        return;
      }
      const p = parseInt(parsed.participants, 10);
      const b = parseInt(parsed.budgetPerPerson, 10);
      if (Number.isInteger(p) && p >= MIN_PARTICIPANTS && p <= MAX_PARTICIPANTS) {
        state.participants = p;
      }
      if (Number.isFinite(b) && b > 0) {
        state.budgetPerPerson = b;
      }
    } catch {
      // Ignore storage access errors
    }
  };

  const saveState = () => {
    const totalBudget = state.participants * state.budgetPerPerson;
    try {
      window.localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({
          tripId: activeTrip?.trip_id || '',
          participants: state.participants,
          budgetPerPerson: state.budgetPerPerson
        })
      );
    } catch {
      // Ignore storage access errors
    }

    // Sync updated participants & total budget back into activeTrip so itinerary.html stays 100% in sync!
    if (activeTrip) {
      activeTrip.num_people = state.participants;
      activeTrip.budget_per_person = state.budgetPerPerson;
      if (activeTrip.budget_summary) {
        activeTrip.budget_summary.total_budget = totalBudget;
        activeTrip.budget_summary.total_estimated = state.participants * ESTIMATED_PER_PERSON;
        activeTrip.budget_summary.remaining_budget = totalBudget - activeTrip.budget_summary.total_estimated;
      }
      tripsService.saveActiveTrip(activeTrip);

      // Keep history entry in sync too
      const history = tripsService.getTripsHistory();
      const idx = history.findIndex((item) => item.trip_id === activeTrip.trip_id);
      if (idx >= 0) {
        history[idx] = {
          ...history[idx],
          num_people: state.participants,
          total_budget: totalBudget,
          total_estimated: state.participants * ESTIMATED_PER_PERSON
        };
        tripsService.saveTripsHistory(history);
      }
    }
  };

  const renderBudgetPage = () => {
    const totalBudget = state.participants * state.budgetPerPerson;
    const estimatedPerPerson = ESTIMATED_PER_PERSON;
    const remainingPerPerson = state.budgetPerPerson - estimatedPerPerson;
    const totalEstimated = state.participants * estimatedPerPerson;
    const donut = formatDonutAmount(estimatedPerPerson);

    if (elParticipantsText) {
      elParticipantsText.textContent = `${state.participants} người`;
    }
    if (elTotalText) {
      elTotalText.textContent = formatVNDSpaced(totalBudget);
    }
    if (elPerPersonAmount) {
      elPerPersonAmount.textContent = formatVND(state.budgetPerPerson);
    }
    if (elDonutNum) {
      elDonutNum.textContent = donut.num;
    }
    if (elDonutUnit) {
      elDonutUnit.textContent = donut.unit;
    }
    if (elEstPerPersonText) {
      elEstPerPersonText.textContent = `${formatVND(estimatedPerPerson)}/người`;
    }
    if (elRemainWrap) {
      if (remainingPerPerson >= 0) {
        elRemainWrap.classList.remove('budget-remain-over');
        elRemainWrap.innerHTML = `Còn lại: <strong id="budgetRemainPerPersonText">${formatVND(remainingPerPerson)}/người</strong>`;
      } else {
        elRemainWrap.classList.add('budget-remain-over');
        elRemainWrap.innerHTML = `Vượt ngân sách: <strong id="budgetRemainPerPersonText">${formatVND(Math.abs(remainingPerPerson))}/người</strong>`;
      }
    }
    if (elSummaryTotalVal) {
      elSummaryTotalVal.textContent = formatVND(totalEstimated);
    }
  };

  const showError = (msg) => {
    if (!errorBox) return;
    errorBox.textContent = msg;
    errorBox.classList.add('active');
  };

  const clearError = () => {
    if (!errorBox) return;
    errorBox.textContent = '';
    errorBox.classList.remove('active');
  };

  const syncStepperButtons = (val) => {
    if (btnDec) btnDec.classList.toggle('disabled', val <= MIN_PARTICIPANTS);
    if (btnInc) btnInc.classList.toggle('disabled', val >= MAX_PARTICIPANTS);
  };

  const updateLivePreview = () => {
    const p = parseInt(inputParticipants ? inputParticipants.value : state.participants, 10);
    const b = parseDigits(inputPerPerson ? inputPerPerson.value : state.budgetPerPerson);
    const safeP = Number.isInteger(p) && p >= MIN_PARTICIPANTS ? Math.min(p, MAX_PARTICIPANTS) : 0;
    const safeB = b > 0 ? b : 0;

    syncStepperButtons(safeP || MIN_PARTICIPANTS);

    if (previewTotalBudget) previewTotalBudget.textContent = formatVND(safeP * safeB);
    if (previewTotalEst) previewTotalEst.textContent = formatVND(safeP * ESTIMATED_PER_PERSON);
  };

  const openModal = () => {
    if (inputParticipants) inputParticipants.value = String(state.participants);
    if (inputPerPerson) inputPerPerson.value = formatNumberDot(state.budgetPerPerson);
    clearError();
    updateLivePreview();
    modalEditBudget.classList.add('active');
    if (inputParticipants) inputParticipants.focus();
  };

  const closeModal = () => {
    modalEditBudget.classList.remove('active');
    clearError();
  };

  btnEditBudget.addEventListener('click', (e) => {
    e.preventDefault();
    openModal();
  });

  if (btnClose) btnClose.addEventListener('click', closeModal);
  if (btnCancel) btnCancel.addEventListener('click', closeModal);

  modalEditBudget.addEventListener('click', (e) => {
    if (e.target === modalEditBudget) closeModal();
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && modalEditBudget.classList.contains('active')) closeModal();
  });

  if (btnDec && inputParticipants) {
    btnDec.addEventListener('click', () => {
      const current = parseInt(inputParticipants.value, 10) || MIN_PARTICIPANTS;
      inputParticipants.value = String(Math.max(MIN_PARTICIPANTS, current - 1));
      clearError();
      updateLivePreview();
    });
  }

  if (btnInc && inputParticipants) {
    btnInc.addEventListener('click', () => {
      const current = parseInt(inputParticipants.value, 10) || MIN_PARTICIPANTS;
      inputParticipants.value = String(Math.min(MAX_PARTICIPANTS, current + 1));
      clearError();
      updateLivePreview();
    });
  }

  if (inputParticipants) {
    inputParticipants.addEventListener('input', () => {
      clearError();
      updateLivePreview();
    });
  }

  if (inputPerPerson) {
    inputPerPerson.addEventListener('input', (e) => {
      const amount = parseDigits(e.target.value);
      e.target.value = amount > 0 ? formatNumberDot(amount) : '';
      clearError();
      updateLivePreview();
    });
  }

  formEditBudget.addEventListener('submit', (e) => {
    e.preventDefault();
    const parsedParticipants = parseInt(inputParticipants ? inputParticipants.value : '', 10);
    const parsedPerPerson = parseDigits(inputPerPerson ? inputPerPerson.value : '');

    if (!Number.isInteger(parsedParticipants) || parsedParticipants < MIN_PARTICIPANTS || parsedParticipants > MAX_PARTICIPANTS) {
      showError(`Số người tham gia phải là số nguyên từ ${MIN_PARTICIPANTS} đến ${MAX_PARTICIPANTS}.`);
      if (inputParticipants) inputParticipants.focus();
      return;
    }

    if (!Number.isFinite(parsedPerPerson) || parsedPerPerson <= 0) {
      showError('Vui lòng nhập số tiền chi tiêu mỗi người lớn hơn 0 VND.');
      if (inputPerPerson) inputPerPerson.focus();
      return;
    }

    state.participants = parsedParticipants;
    state.budgetPerPerson = parsedPerPerson;
    saveState();
    renderBudgetPage();
    closeModal();
  });

  loadSavedState();
  renderBudgetPage();
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      initBudgetEditFeature();
    });
  } else {
    initBudgetEditFeature();
  }
}
