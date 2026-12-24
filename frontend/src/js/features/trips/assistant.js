/**
 * // Đường dẫn: frontend/src/js/features/trips/assistant.js
 * TripWise - Embedded AI Travel Assistant Panel Controller (FE-03 / BE-02)
 * Tích hợp nút mở nhanh và bottom-sheet hỏi đáp ngay trong itinerary.html,
 * gắn ngữ cảnh theo trip_id hiện tại, hỗ trợ chip gợi ý nhanh,
 * trạng thái Loading, Error + nút Thử lại và chống XSS.
 */

import { escapeHtml } from '../../core/auth-storage.js';
import { tripsService } from '../../services/trips.service.js';
import mascotAiImg from '../../../images/avatars/Mascot_AI.png';

const QUICK_PROMPTS = [
  'Hôm nay đi đâu?',
  'Checklist còn thiếu gì?',
  'Ai chưa check-in?',
  'Tóm tắt ngân sách'
];

function formatInlineSafeMarkdown(escapedText) {
  return String(escapedText || '').replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
}

function formatAssistantMessageHtml(text) {
  const raw = String(text || '').replace(/\r\n?/g, '\n').trim();
  if (!raw) return '';

  const lines = raw.split('\n');
  const htmlParts = [];
  let listItems = [];

  const flushList = () => {
    if (listItems.length > 0) {
      htmlParts.push(`<ul class="tw-assistant-list">${listItems.join('')}</ul>`);
      listItems = [];
    }
  };

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      flushList();
      continue;
    }

    // Markdown heading (### Tiêu đề) or standalone bold heading (**Tiêu đề**)
    const mdHeading = trimmed.match(/^#{1,4}\s+(.+)$/);
    const boldHeading = trimmed.match(/^\*\*([^*\n]+)\*\*:?$/);
    if (mdHeading || boldHeading) {
      flushList();
      const headingText = mdHeading ? mdHeading[1] : boldHeading[1];
      htmlParts.push(`<div class="tw-assistant-heading">${escapeHtml(headingText)}</div>`);
      continue;
    }

    // Bullet item (- item, • item, * item)
    const bulletMatch = trimmed.match(/^(?:[-•*])\s+(.+)$/);
    if (bulletMatch) {
      listItems.push(`<li>${formatInlineSafeMarkdown(escapeHtml(bulletMatch[1]))}</li>`);
      continue;
    }

    flushList();
    htmlParts.push(`<p class="tw-assistant-para">${formatInlineSafeMarkdown(escapeHtml(trimmed))}</p>`);
  }

  flushList();
  return htmlParts.join('');
}

function normalizeForDedup(value) {
  return String(value || '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function getCurrentTripContext() {
  const params = new URLSearchParams(window.location.search);
  const urlTripId = (params.get('trip_id') || '').trim();
  const active = [tripsService.getActiveTrip(), tripsService.getCurrentDraftTrip()].find(
    (t) => t && (!urlTripId || t.trip_id === urlTripId)
  );
  return {
    tripId: urlTripId || active?.trip_id || '',
    title: active?.title || active?.destination || 'Chuyến đi hiện tại'
  };
}

function ensureAssistantDom() {
  const host = document.querySelector('.subpage-container') || document.querySelector('.app-container') || document.body;

  let triggerBtn = document.getElementById('btnOpenTripAssistant');
  if (!triggerBtn) {
    triggerBtn = document.createElement('button');
    triggerBtn.type = 'button';
    triggerBtn.id = 'btnOpenTripAssistant';
    triggerBtn.className = 'tw-assistant-fab';
    triggerBtn.setAttribute('aria-label', 'Mở trợ lý TripWise AI');
    triggerBtn.setAttribute('title', 'Trợ lý AI');
    triggerBtn.setAttribute('aria-haspopup', 'dialog');
    triggerBtn.setAttribute('aria-expanded', 'false');
    triggerBtn.innerHTML = `
      <span class="tw-assistant-fab-avatar" aria-hidden="true">
        <img src="${mascotAiImg}" alt="" class="tw-assistant-fab-mascot">
      </span>
      <span class="tw-assistant-fab-label">Trợ lý AI</span>
      <svg width="13" height="13" viewBox="0 0 24 24" fill="#F6C88F" class="tw-assistant-fab-sparkle" aria-hidden="true">
        <path d="m12 3-1.912 5.813a2 2 0 0 1-1.275 1.275L3 12l5.813 1.912a2 2 0 0 1 1.275 1.275L12 21l1.912-5.813a2 2 0 0 1 1.275-1.275L21 12l-5.813-1.912a2 2 0 0 1-1.275-1.275L12 3Z"/>
      </svg>
    `;
    host.appendChild(triggerBtn);
  }

  let backdrop = document.getElementById('tripAssistantBackdrop');
  if (!backdrop) {
    backdrop = document.createElement('div');
    backdrop.id = 'tripAssistantBackdrop';
    backdrop.className = 'tw-assistant-backdrop';
    backdrop.setAttribute('role', 'dialog');
    backdrop.setAttribute('aria-modal', 'true');
    backdrop.setAttribute('aria-hidden', 'true');
    backdrop.setAttribute('aria-labelledby', 'tripAssistantHeading');

    backdrop.innerHTML = `
      <div class="tw-assistant-sheet" id="tripAssistantSheet">
        <div class="tw-assistant-handle" aria-hidden="true"></div>
        <div class="tw-assistant-header">
          <div class="tw-assistant-head-left">
            <div class="tw-assistant-avatar" aria-hidden="true">
              <img src="${mascotAiImg}" alt="" class="tw-assistant-sheet-mascot">
            </div>
            <div class="tw-assistant-head-text">
              <h2 class="tw-assistant-title" id="tripAssistantHeading">TripWise AI Assistant</h2>
              <p class="tw-assistant-sub" id="tripAssistantTripLabel">Trợ lý theo lịch trình hiện tại</p>
            </div>
          </div>
          <button type="button" class="tw-assistant-close" id="btnCloseTripAssistant" aria-label="Đóng trợ lý AI">✕</button>
        </div>

        <div class="tw-assistant-chips" id="tripAssistantChips" aria-label="Câu hỏi gợi ý nhanh">
          ${QUICK_PROMPTS.map(
      (prompt) =>
        `<button type="button" class="tw-assistant-chip" data-assistant-prompt="${escapeHtml(prompt)}">${escapeHtml(prompt)}</button>`
    ).join('')}
        </div>

        <div class="tw-assistant-messages" id="tripAssistantMessages" aria-live="polite"></div>

        <form class="tw-assistant-form" id="tripAssistantForm" novalidate>
          <input
            type="text"
            id="inputTripAssistant"
            class="tw-assistant-input"
            placeholder="Hỏi về lịch trình, checklist, check-in..."
            maxlength="300"
            autocomplete="off"
            aria-label="Nhập câu hỏi cho TripWise AI"
          >
          <button type="submit" id="btnSendTripAssistant" class="tw-assistant-send" aria-label="Gửi câu hỏi">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <line x1="22" y1="2" x2="11" y2="13"></line>
              <polygon points="22 2 15 22 11 13 2 9 22 2"></polygon>
            </svg>
          </button>
        </form>
      </div>
    `;

    host.appendChild(backdrop);
  }

  return { triggerBtn, backdrop };
}

function initTripAssistant() {
  if (
    !document.getElementById('itineraryTimelineContainer') &&
    !document.querySelector('.home-app-container') &&
    !document.getElementById('budgetDonutSvg')
  ) {
    return;
  }

  const { triggerBtn, backdrop } = ensureAssistantDom();
  const btnClose = document.getElementById('btnCloseTripAssistant');
  const tripLabelEl = document.getElementById('tripAssistantTripLabel');
  const chipsWrap = document.getElementById('tripAssistantChips');
  const messagesEl = document.getElementById('tripAssistantMessages');
  const formEl = document.getElementById('tripAssistantForm');
  const inputEl = document.getElementById('inputTripAssistant');
  const sendBtn = document.getElementById('btnSendTripAssistant');

  let activeTripId = getCurrentTripContext().tripId;
  let activeTripTitle = getCurrentTripContext().title;
  let isSending = false;

  function updateTripContext(trip) {
    if (trip && typeof trip === 'object') {
      activeTripId = trip.trip_id || activeTripId;
      activeTripTitle = trip.title || trip.destination || activeTripTitle;
    } else {
      const ctx = getCurrentTripContext();
      activeTripId = ctx.tripId;
      activeTripTitle = ctx.title;
    }

    if (tripLabelEl) {
      tripLabelEl.textContent = activeTripId
        ? `Chuyến đi: ${activeTripTitle}`
        : 'Chưa chọn chuyến đi cụ thể';
    }
  }

  function scrollToBottom() {
    if (!messagesEl) return;
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function renderWelcomeIfEmpty() {
    if (!messagesEl || messagesEl.children.length > 0) return;
    const welcome = document.createElement('div');
    welcome.className = 'tw-assistant-msg is-bot';
    welcome.dataset.assistantState = 'welcome';
    welcome.innerHTML = `
      <div class="tw-assistant-bubble">
        Xin chào! Tôi là <strong>TripWise AI</strong>. Bạn có thể hỏi nhanh về lịch trình hôm nay, vật dụng checklist còn thiếu, tiến độ check-in nhóm hoặc ngân sách của chuyến đi <strong>${escapeHtml(activeTripTitle)}</strong>.
      </div>
    `;
    messagesEl.appendChild(welcome);
  }

  function setBusy(busy) {
    isSending = Boolean(busy);
    if (sendBtn) {
      sendBtn.disabled = isSending;
      sendBtn.setAttribute('aria-busy', isSending ? 'true' : 'false');
    }
    if (inputEl) {
      inputEl.disabled = isSending;
    }
    chipsWrap?.querySelectorAll('.tw-assistant-chip').forEach((chip) => {
      chip.disabled = isSending;
    });
  }

  function appendUserBubble(text) {
    const node = document.createElement('div');
    node.className = 'tw-assistant-msg is-user';
    node.innerHTML = `<div class="tw-assistant-bubble">${formatAssistantMessageHtml(text)}</div>`;
    messagesEl.appendChild(node);
    scrollToBottom();
    return node;
  }

  function appendLoadingBubble() {
    const node = document.createElement('div');
    node.className = 'tw-assistant-msg is-bot is-loading';
    node.dataset.assistantState = 'loading';
    node.innerHTML = `
      <div class="tw-assistant-bubble">
        <span class="tw-assistant-spinner" aria-hidden="true"></span>
        <span>TripWise AI đang tra cứu dữ liệu chuyến đi...</span>
      </div>
    `;
    messagesEl.appendChild(node);
    scrollToBottom();
    return node;
  }

  function replaceWithReplyBubble(loadingNode, payload) {
    const replyText =
      payload?.reply ||
      payload?.answer ||
      payload?.message ||
      'Tôi đã ghi nhận câu hỏi nhưng chưa có dữ liệu chi tiết cho yêu cầu này.';
    const extraNotes = Array.isArray(payload?.suggestions) ? payload.suggestions.slice(0, 3) : [];
    const replyNorm = normalizeForDedup(replyText);
    const reminders = Array.isArray(payload?.reminders)
      ? payload.reminders
          .filter(Boolean)
          .filter((r) => {
            const normItem = normalizeForDedup(r);
            return normItem && !replyNorm.includes(normItem);
          })
          .slice(0, 5)
      : [];
    const proposals = Array.isArray(payload?.proposals) ? payload.proposals.filter(Boolean) : [];
    const warningText = payload?.warning || '';

    const remindersHtml = reminders.length > 0
      ? `<div class="tw-assistant-meta-note" data-assistant-reminders="true"><ul class="tw-assistant-list">${reminders
          .map((r) => `<li>${escapeHtml(r)}</li>`)
          .join('')}</ul></div>`
      : '';

    const proposalsHtml = proposals.length > 0
      ? `<div class="tw-assistant-meta-note" data-assistant-proposals="true">
          <div><strong>Đề xuất thay đổi (chỉ xem · chưa tự động đổi lịch):</strong> Có ${proposals.length} phương án cần bạn xác nhận trong Thông báo thông minh.</div>
          <button type="button" class="tw-assistant-followup-chip" data-open-smart-notice="true" style="margin-top:6px;">Mở Thông báo để xác nhận</button>
        </div>`
      : '';

    loadingNode.className = 'tw-assistant-msg is-bot';
    loadingNode.dataset.assistantState = 'reply';
    loadingNode.innerHTML = `
      <div class="tw-assistant-bubble">
        <div>${formatAssistantMessageHtml(replyText)}</div>
        ${remindersHtml}
        ${proposalsHtml}
        ${warningText
        ? `<div class="tw-assistant-meta-note">${escapeHtml(warningText)}</div>`
        : ''
      }
        ${extraNotes.length > 0
        ? `<div class="tw-assistant-followup-row">
                ${extraNotes
          .map(
            (s) =>
              `<button type="button" class="tw-assistant-followup-chip" data-assistant-prompt="${escapeHtml(s)}">${escapeHtml(s)}</button>`
          )
          .join('')}
              </div>`
        : ''
      }
      </div>
    `;

    loadingNode.querySelectorAll('.tw-assistant-followup-chip[data-assistant-prompt]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const prompt = btn.dataset.assistantPrompt || '';
        if (prompt) sendQuestion(prompt);
      });
    });

    loadingNode.querySelector('[data-open-smart-notice]')?.addEventListener('click', () => {
      closePanel();
      document.getElementById('btnOpenNotification')?.click();
    });

    scrollToBottom();
  }

  function replaceWithErrorBubble(loadingNode, failedQuestion, errorMessage) {
    loadingNode.className = 'tw-assistant-msg is-bot is-error';
    loadingNode.dataset.assistantState = 'error';
    loadingNode.innerHTML = `
      <div class="tw-assistant-bubble">
        <div class="tw-assistant-error-title">Không thể kết nối TripWise AI</div>
        <div class="tw-assistant-error-desc">${escapeHtml(errorMessage || 'Hệ thống đang bận hoặc mất kết nối. Vui lòng thử lại.')}</div>
        <button type="button" class="tw-assistant-retry-btn" data-assistant-retry="true">Thử lại</button>
      </div>
    `;

    loadingNode.querySelector('[data-assistant-retry]')?.addEventListener('click', () => {
      if (isSending) return;
      loadingNode.remove();
      sendQuestion(failedQuestion, { skipUserEcho: true });
    });

    scrollToBottom();
  }

  async function sendQuestion(rawQuestion, options = {}) {
    const question = String(rawQuestion || '').trim();
    if (!question || isSending) return;

    updateTripContext();
    renderWelcomeIfEmpty();

    if (!options.skipUserEcho) {
      appendUserBubble(question);
    }

    if (inputEl) {
      inputEl.value = '';
    }

    const loadingNode = appendLoadingBubble();
    setBusy(true);

    try {
      const response = await tripsService.askTripAssistant(activeTripId, question);
      replaceWithReplyBubble(loadingNode, response);
    } catch (err) {
      replaceWithErrorBubble(
        loadingNode,
        question,
        err?.message || 'Không thể lấy phản hồi từ TripWise AI. Vui lòng thử lại.'
      );
    } finally {
      setBusy(false);
    }
  }

  function openPanel() {
    updateTripContext();
    renderWelcomeIfEmpty();
    backdrop.classList.add('open');
    backdrop.setAttribute('aria-hidden', 'false');
    triggerBtn.setAttribute('aria-expanded', 'true');
    document.body.style.overflow = 'hidden';
    setTimeout(() => {
      scrollToBottom();
      inputEl?.focus();
    }, 120);
  }

  function closePanel() {
    backdrop.classList.remove('open');
    backdrop.setAttribute('aria-hidden', 'true');
    triggerBtn.setAttribute('aria-expanded', 'false');
    document.body.style.overflow = '';
  }

  triggerBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    openPanel();
  });

  btnClose?.addEventListener('click', closePanel);

  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop) closePanel();
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && backdrop.classList.contains('open')) {
      closePanel();
    }
  });

  chipsWrap?.querySelectorAll('.tw-assistant-chip').forEach((chip) => {
    chip.addEventListener('click', () => {
      const prompt = chip.dataset.assistantPrompt || chip.textContent || '';
      if (prompt) sendQuestion(prompt);
    });
  });

  formEl?.addEventListener('submit', (e) => {
    e.preventDefault();
    const val = (inputEl?.value || '').trim();
    if (!val) {
      inputEl?.focus();
      return;
    }
    sendQuestion(val);
  });

  document.addEventListener('tripwise:itinerary-rendered', (e) => {
    const trip = e.detail?.trip;
    if (trip) updateTripContext(trip);
  });

  document.addEventListener('tripwise:trip-updated', (e) => {
    const trip = e.detail?.trip;
    if (trip) {
      const changed = trip.trip_id && trip.trip_id !== activeTripId;
      updateTripContext(trip);
      if (changed && messagesEl) {
        messagesEl.innerHTML = '';
        renderWelcomeIfEmpty();
      }
    }
  });

  updateTripContext();
  window.__TRIPWISE_ASSISTANT__ = {
    open: openPanel,
    close: closePanel,
    ask: sendQuestion
  };
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initTripAssistant);
} else {
  initTripAssistant();
}
