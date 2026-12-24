import { apiRequest } from '../../core/api-client.js';
import { isMockApiEnabled } from '../../core/config.js';
import { tripsService, formatTripCost } from '../../services/trips.service.js';
import { notificationsService } from '../../services/notifications.service.js';

const dateLabel = (d) => String(d?.date || '').split('-').reverse().join('/');
const manualUrl = (id, d) =>
  'edit_plan.html?' +
  new URLSearchParams({
    trip_id: id,
    tab: 'manual',
    day: d.day_number,
    date: d.date || '',
    return_to: 'itinerary'
  });
const exploreReplaceUrl = (id, d, itemId) =>
  'suggestion.html?' +
  new URLSearchParams({
    trip_id: id,
    day: d.day_number,
    replace_item_id: itemId,
    return_to: 'itinerary'
  });

function add(parent, tag, text, cls) {
  const el = document.createElement(tag);
  if (text !== undefined && text !== null && text !== '') {
    el.textContent = text;
  }
  if (cls) el.className = cls;
  parent.append(el);
  return el;
}

function addMinutesToClock(hhmm, deltaMins) {
  const m = /^(\d{1,2}):(\d{2})/.exec(String(hhmm || ''));
  if (!m) return '';
  const total = Math.min(24 * 60, Number(m[1]) * 60 + Number(m[2]) + deltaMins);
  if (total >= 24 * 60) return '24:00';
  return [Math.floor(total / 60), total % 60].map((v) => String(v).padStart(2, '0')).join(':');
}

export function formatRainForecastLabel(row, dayObj = null) {
  const samples = Array.isArray(row?.samples) ? row.samples : [];
  if (samples.length > 0) {
    const parts = samples.map((s) => {
      const endWin = addMinutesToClock(s.time, 180);
      const rangeStr = endWin ? `${s.time}–${endWin}` : s.time;
      return `${rangeStr} (${s.percent}%)`;
    });
    return `Khung dự báo mưa • ${parts.join(', ')}`;
  }
  const dayNum = dayObj?.day_number ?? row?.day_number ?? '';
  const pop = row?.rain_probability_percent ?? dayObj?.forecast?.rain_probability_percent;
  if (pop != null && Number.isFinite(Number(pop))) {
    return dayNum
      ? `Ngày ${dayNum} có khả năng mưa ${Number(pop)}%. (Dự báo theo ngày, chưa có giờ mưa cụ thể)`
      : `Khả năng mưa ${Number(pop)}%. (Dự báo theo ngày, chưa có giờ mưa cụ thể)`;
  }
  return 'Dự báo theo ngày, chưa có giờ mưa cụ thể';
}

function formatCostDeltaText(row) {
  const delta =
    row?.cost_delta_vnd !== undefined && row?.cost_delta_vnd !== null
      ? Number(row.cost_delta_vnd)
      : row?.alternative?.cost_delta_vnd !== undefined && row?.alternative?.cost_delta_vnd !== null
        ? Number(row.alternative.cost_delta_vnd)
        : null;
  if (delta !== null && Number.isFinite(delta)) {
    if (delta === 0) return 'Chênh lệch chi phí: Không đổi';
    const sign = delta > 0 ? '+' : '-';
    return `Chênh lệch chi phí: ${sign}${formatTripCost(Math.abs(delta))}`;
  }
  const altCost = row?.alternative?.estimated_cost;
  if (altCost !== undefined && altCost !== null && Number.isFinite(Number(altCost))) {
    return `Chi phí điểm thay thế: ${formatTripCost(altCost)} / người`;
  }
  return '';
}

export function rainPanel(box, weather, current, opts = {}) {
  const notifyToast = typeof opts?.onToast === 'function' ? opts.onToast : () => {};
  if (!box) {
    return { render() {}, async refresh() {} };
  }
  let data = [];
  let request = 0;
  let saving = false;
  let statusBannerMsg = '';
  const dismissedKeys = new Set();

  const detailsBtn = box.querySelector('#btnAiPillGreen');
  const dialog = typeof document !== 'undefined' ? document.getElementById('rainDialog') : null;
  const title = box.querySelector('#aiReplanningTitleText');
  const desc = box.querySelector('#aiReplanningDesc');
  const edit = box.querySelector('#btnAiManualEdit');

  const dismissKey = (tripId, revision, itemId) => `${tripId}::${revision}::${itemId}`;

  function getActiveOptionsForDay(dayRecord, trip) {
    if (!dayRecord || !Array.isArray(dayRecord.options)) return [];
    const seenItems = new Set();
    const out = [];
    for (const opt of dayRecord.options) {
      const iid = String(opt?.item_id || '');
      if (!iid || seenItems.has(iid)) continue;
      if (trip && dismissedKeys.has(dismissKey(trip.trip_id, trip.revision, iid))) continue;
      seenItems.add(iid);
      out.push(opt);
    }
    return out;
  }

  function getAffectedDayRecords(trip) {
    return data
      .map((d) => ({
        ...d,
        activeOptions: getActiveOptionsForDay(d, trip)
      }))
      .filter((d) => d.activeOptions.length > 0);
  }

  function render(day) {
    const { trip } = current() || {};
    if (!trip || !day) {
      box.style.display = 'none';
      return;
    }
    const record = data.find((x) => Number(x.day_number) === Number(day.day_number) && x.date === day.date);
    const f = record?.forecast;
    if (weather && f?.available) {
      const fields = [];
      if (f.temp_max_c != null) fields.push(f.temp_max_c + '°C');
      if (f.rain_probability_percent != null) fields.push('Mưa ' + f.rain_probability_percent + '%');
      if (fields.length) weather.textContent = fields.join(' · ');
      if (weather.parentElement) {
        weather.parentElement.title = f.condition || fields.join(' · ');
      }
    }

    const affectedDays = getAffectedDayRecords(trip);
    if (typeof document !== 'undefined' && typeof document.querySelectorAll === 'function') {
      for (const pill of document.querySelectorAll('#itineraryWeekDatesTrack [data-day-number]') || []) {
        const rainy = affectedDays.some((x) => Number(x.day_number) === Number(pill.dataset?.dayNumber));
        pill.classList?.toggle('rain-affected', rainy);
        if (rainy) pill.title = 'Có phương án khi trời mưa';
        else pill.removeAttribute?.('title');
      }
    }

    const dayRecordWithActive = affectedDays.find(
      (x) => Number(x.day_number) === Number(day.day_number) && x.date === day.date
    );
    const row = dayRecordWithActive?.activeOptions?.[0];

    if (row) {
      box.style.display = 'flex';
      const extraCount = dayRecordWithActive.activeOptions.length - 1;
      const otherDaysCount = affectedDays.length - 1;
      const suffixParts = [];
      if (extraCount > 0) suffixParts.push(`+${extraCount} hoạt động khác trong ngày`);
      if (otherDaysCount > 0) suffixParts.push(`${otherDaysCount} ngày mưa khác`);
      if (title) {
        title.textContent = `Ngày ${day.day_number} · ${dateLabel(day)} · Dự báo có mưa`;
      }
      if (desc) {
        const altSummary = row.alternative
          ? ` → ${row.alternative.place_name}`
          : ' · Chưa tìm được địa điểm thay thế phù hợp trong khung giờ này.';
        const extraNote = suffixParts.length ? ` (${suffixParts.join(', ')})` : '';
        desc.textContent = `${formatRainForecastLabel(row, record)}. ${row.start_time}–${row.end_time} · ${row.place_name}${altSummary}${extraNote}`;
      }
      if (edit) edit.href = manualUrl(trip.trip_id, day);
      return;
    }

    if (affectedDays.length > 0) {
      box.style.display = 'flex';
      const dayNums = affectedDays.map((d) => `Ngày ${d.day_number}`).join(', ');
      if (title) {
        title.textContent = `${affectedDays.length} ngày trong chuyến đi có dự báo mưa`;
      }
      if (desc) {
        desc.textContent = `${dayNums} có hoạt động ngoài trời bị ảnh hưởng bởi mưa. Nhấn "Xem phương án" để kiểm tra từng ngày.`;
      }
      if (edit) edit.href = manualUrl(trip.trip_id, day);
      return;
    }

    box.style.display = 'none';
  }

  function renderDialogContents() {
    if (!dialog) return;
    const { trip, day } = current() || {};
    if (!trip) return;
    const affected = getAffectedDayRecords(trip);
    const content = dialog.querySelector('#rainBody');
    if (!content) return;
    content.replaceChildren();

    if (statusBannerMsg) {
      const banner = add(content, 'p', statusBannerMsg, 'rain-caption');
      banner.setAttribute('role', 'status');
    }

    if (affected.length === 0) {
      add(content, 'p', 'Tất cả hoạt động ngoài trời bị ảnh hưởng bởi mưa đã được xử lý.', 'rain-caption');
      return;
    }

    add(
      content,
      'p',
      `Chuyến đi có ${affected.length} ngày có hoạt động ngoài trời cần xem lại khi trời mưa. Hệ thống kiểm tra giờ mở cửa, đường đi và ngân sách trước khi lưu.`,
      'rain-caption'
    );

    const orderedDays = [
      ...(day ? affected.filter((x) => x.date === day.date) : []),
      ...affected.filter((x) => !day || x.date !== day.date)
    ];

    for (const d of orderedDays) {
      const section = add(content, 'section', '', 'rain-day-section');
      const detailsWrap = add(section, 'details', '', 'rain-day-details');
      detailsWrap.open = true;
      detailsWrap.setAttribute('open', '');

      const summary = add(detailsWrap, 'summary', '');
      const popBadge =
        d.forecast?.rain_probability_percent != null
          ? ` · Mưa ${d.forecast.rain_probability_percent}%`
          : '';
      add(summary, 'h3', `Ngày ${d.day_number} · ${dateLabel(d)}${popBadge}`);
      add(summary, 'span', `${d.activeOptions.length} mục`, 'rain-day-toggle-hint');

      for (const row of d.activeOptions) {
        const card = add(detailsWrap, 'article', '');
        add(card, 'small', formatRainForecastLabel(row, d));
        add(card, 'strong', `${row.start_time}–${row.end_time} · ${row.place_name}`);

        const alt = row.alternative;
        if (!alt) {
          add(
            card,
            'p',
            row.reason || 'Chưa tìm được địa điểm thay thế phù hợp trong khung giờ này.'
          );
          const actions = add(card, 'div', '', 'rain-actions-row');
          const keepBtn = add(actions, 'button', 'Giữ nguyên', 'btn-rain-keep');
          keepBtn.type = 'button';
          keepBtn.onclick = async () => {
            if (saving) return;
            const liveTrip = current()?.trip || trip;
            if (row.notification_id) {
              try {
                await notificationsService.resolveScheduleConflict({
                  trip_id: liveTrip.trip_id,
                  notification_id: row.notification_id,
                  item_id: row.item_id,
                  accept_alternative: false,
                  expected_revision: liveTrip.revision
                });
              } catch {
                // Keep UI dismissal responsive even if notification was already dismissed
              }
            }
            dismissedKeys.add(dismissKey(liveTrip.trip_id, liveTrip.revision, row.item_id));
            statusBannerMsg = `Đã giữ nguyên ${row.place_name} (Ngày ${d.day_number}).`;
            const currDay = current()?.day || day;
            if (currDay) render(currDay);
            if (getAffectedDayRecords(liveTrip).length === 0) {
              dialog.close();
            } else {
              renderDialogContents();
            }
          };

          const exploreLink = add(card, 'a', 'Tự chọn địa điểm khác', 'rain-explore-link');
          exploreLink.href = exploreReplaceUrl(trip.trip_id, d, row.item_id);
          continue;
        }

        add(card, 'p', `→ ${alt.place_name} · Trong nhà`);
        const reasonText = row.reason || alt.reason || alt.cultural_note || '';
        if (reasonText) {
          add(card, 'p', reasonText, 'rain-caption');
        }
        const costDeltaText = formatCostDeltaText(row);
        if (costDeltaText) {
          add(card, 'p', costDeltaText, 'rain-caption');
        } else if (alt.address) {
          add(card, 'p', alt.address, 'rain-caption');
        }

        const actions = add(card, 'div', '', 'rain-actions-row');
        const applyBtn = add(actions, 'button', 'Áp dụng thay đổi', 'btn-rain-apply btn-ai-pill-navy');
        applyBtn.type = 'button';

        const keepBtn = add(actions, 'button', 'Giữ nguyên', 'btn-rain-keep');
        keepBtn.type = 'button';

        const exploreLink = add(card, 'a', 'Tự chọn địa điểm khác', 'rain-explore-link');
        exploreLink.href = exploreReplaceUrl(trip.trip_id, d, row.item_id);

        const message = add(card, 'p', '', 'rain-error');
        message.setAttribute('role', 'status');

        keepBtn.onclick = async () => {
          if (saving) return;
          const liveTrip = current()?.trip || trip;
          if (row.notification_id) {
            try {
              await notificationsService.resolveScheduleConflict({
                trip_id: liveTrip.trip_id,
                notification_id: row.notification_id,
                item_id: row.item_id,
                accept_alternative: false,
                expected_revision: liveTrip.revision
              });
            } catch {
              // Ignore if already dismissed
            }
          }
          dismissedKeys.add(dismissKey(liveTrip.trip_id, liveTrip.revision, row.item_id));
          statusBannerMsg = `Đã giữ nguyên ${row.place_name} trong Ngày ${d.day_number}.`;
          const currDay = current()?.day || day;
          if (currDay) render(currDay);
          if (getAffectedDayRecords(liveTrip).length === 0) {
            dialog.close();
          } else {
            renderDialogContents();
          }
        };

        applyBtn.onclick = async () => {
          if (saving) return;
          const liveTrip = current()?.trip || trip;
          saving = true;
          dialog.querySelectorAll('button').forEach((b) => {
            b.disabled = true;
          });
          message.textContent = 'Đang kiểm tra và lưu…';

          try {
            let updatedTrip = null;
            if (row.notification_id) {
              const res = await notificationsService.resolveScheduleConflict({
                trip_id: liveTrip.trip_id,
                notification_id: row.notification_id,
                item_id: row.item_id,
                accept_alternative: true,
                expected_revision: liveTrip.revision
              });
              if (!res?.resolved) throw new Error('Chưa xác nhận được thay đổi từ thông báo.');
              updatedTrip = res.updated_trip || null;
            } else {
              const res = await tripsService.applyPlaceToTripDay(
                liveTrip.trip_id,
                d.day_number,
                alt,
                row.item_id,
                liveTrip.revision
              );
              if (!res?.saved) throw new Error('Chưa xác nhận được thay đổi.');
              updatedTrip = res.updated_trip || null;
            }

            if (!updatedTrip) {
              const detail = await tripsService.getTripDetail(liveTrip.trip_id);
              updatedTrip = detail?.trip || null;
            }

            const confirmMsg = `Đã thay ${row.place_name} bằng ${alt.place_name} tại ngày ${d.day_number}, từ ${row.start_time} đến ${row.end_time}.`;
            statusBannerMsg = `✓ ${confirmMsg}`;

            const canDispatchInPlace =
              typeof document !== 'undefined' &&
              typeof document.dispatchEvent === 'function' &&
              typeof CustomEvent === 'function';

            const nextQuery = new URLSearchParams({
              trip_id: liveTrip.trip_id,
              day: String(d.day_number)
            });

            if (canDispatchInPlace && updatedTrip) {
              try {
                if (typeof history !== 'undefined' && typeof history.replaceState === 'function') {
                  history.replaceState(null, '', `itinerary.html?${nextQuery.toString()}`);
                }
              } catch {}
              document.dispatchEvent(
                new CustomEvent('tripwise:trip-updated', {
                  detail: {
                    trip: updatedTrip,
                    source: 'rain-options',
                    dayNumber: d.day_number,
                    savedPlaceId: alt.place_id
                  }
                })
              );
              notifyToast(confirmMsg, 'success', 3200);
              saving = false;
              await refresh(updatedTrip, { preserveDialog: true });
              if (getAffectedDayRecords(updatedTrip).length === 0) {
                dialog.close();
              } else {
                renderDialogContents();
              }
            } else {
              nextQuery.set('saved_place', alt.place_id);
              nextQuery.set('saved_action', 'replace');
              if (typeof location !== 'undefined') {
                location.href = `itinerary.html?${nextQuery.toString()}`;
              }
              saving = false;
            }
          } catch (err) {
            saving = false;
            dialog.querySelectorAll('button').forEach((b) => {
              b.disabled = false;
            });
            const isConflict = err?.status === 409 && err?.code === 'CONCURRENT_MODIFICATION';
            message.textContent = isConflict
              ? 'Lịch trình đã được cập nhật bởi thao tác khác. Nhấn "Tải lại phương án" bên dưới để đồng bộ bản mới nhất.'
              : err?.issues?.[0] || err?.message || 'Không thể đổi địa điểm.';

            if (isConflict) {
              const reloadBtn = add(card, 'button', 'Tải lại phương án mới nhất', 'btn-rain-keep');
              reloadBtn.type = 'button';
              reloadBtn.style.marginTop = '8px';
              reloadBtn.onclick = async () => {
                reloadBtn.disabled = true;
                reloadBtn.textContent = 'Đang tải lại…';
                try {
                  const { trip: freshTrip } = await tripsService.getTripDetail(liveTrip.trip_id);
                  if (freshTrip && typeof document !== 'undefined' && typeof document.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
                    document.dispatchEvent(
                      new CustomEvent('tripwise:trip-updated', {
                        detail: { trip: freshTrip, source: 'rain-options' }
                      })
                    );
                  }
                  statusBannerMsg = 'Đã tải lại lịch trình và kiểm tra lại hiệu lực các phương án.';
                  if (freshTrip) {
                    await refresh(freshTrip, { preserveDialog: true });
                    renderDialogContents();
                  }
                } catch (reloadErr) {
                  reloadBtn.disabled = false;
                  reloadBtn.textContent = 'Tải lại phương án mới nhất';
                  message.textContent = reloadErr?.message || 'Không thể tải lại lịch trình.';
                }
              };
            }
          }
        };
      }
    }
  }

  async function refresh(trip, options = {}) {
    const seq = ++request;
    const preserveDialog = Boolean(options?.preserveDialog);
    data = [];
    box.style.display = 'none';
    if (!preserveDialog && dialog?.open) {
      dialog.close();
    }
    if (!trip || isMockApiEnabled() || String(trip.status || '').toUpperCase() !== 'ACTIVE') {
      return;
    }
    const revision = trip.revision;
    try {
      const res = await apiRequest(
        '/api/v1/trips/' + encodeURIComponent(trip.trip_id) + '/rain-options',
        { timeoutMs: 22000, dedupe: false }
      );
      const active = current() || {};
      if (
        seq !== request ||
        active.trip?.trip_id !== res?.trip_id ||
        active.trip?.revision !== revision ||
        revision !== res?.revision
      ) {
        return;
      }
      data = (Array.isArray(res?.days) ? res.days : []).filter(
        (r) =>
          r.forecast?.available &&
          r.date === r.forecast.date &&
          (trip.days || []).some(
            (d) =>
              Number(d.day_number) === Number(r.day_number) &&
              d.date === r.date &&
              String(d.day_type || '').toUpperCase() !== 'TRANSPORT_ONLY'
          )
      );
      if (active.day) render(active.day);
    } catch {
      // The itinerary and manual editing stay available even when the weather provider fails.
      if (seq === request && weather?.parentElement) {
        weather.parentElement.title = 'Không tải được dự báo. Tải lại để thử lại.';
      }
    }
  }

  if (detailsBtn) {
    detailsBtn.onclick = () => {
      const { trip, day } = current() || {};
      if (!trip || !day || saving || !dialog) return;
      statusBannerMsg = '';
      renderDialogContents();
      dialog.showModal();
      dialog.scrollTop = 0;
    };
  }
  if (dialog) {
    const closeBtn = dialog.querySelector('#rainClose');
    if (closeBtn) closeBtn.onclick = () => dialog.close();
    dialog.addEventListener?.('cancel', (e) => {
      if (saving) e.preventDefault();
    });
  }
  return { render, refresh };
}
