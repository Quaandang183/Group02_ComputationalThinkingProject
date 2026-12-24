/**
 * // Đường dẫn: frontend/src/js/features/map/map.js
 * TripWise - Interactive Leaflet + OpenStreetMap / CartoDB Map Controller
 * Hiển thị marker đánh số thứ tự (L.divIcon), Polyline lộ trình, lọc ngày (Tất cả / Ngày 1..N),
 * định vị GPS (geolocation.js), chuyển lớp bản đồ, và Bottom Card chi tiết + Chỉ đường ngoài.
 */

import L from 'leaflet';
import 'leaflet/dist/leaflet.css';

import { isMockApiEnabled } from '../../core/config.js';
import { requireAuth } from '../../core/auth-storage.js';
import { tripsService, formatTripCost } from '../../services/trips.service.js';
import { groupService } from '../../services/group.service.js';
import { MOCK_APPLIED_TRIP_ACTIVE } from '../../services/mock-data.js';
import { getCurrentPosition, calculateHaversineMeters } from '../../native/geolocation.js';
import { openExternalMapDirections } from '../../native/share.js';
import {
  renderLoadingState,
  clearLoadingState,
  renderEmptyState,
  renderErrorState,
  showToast as showGlobalToast,
  initGlobalNetworkAndKeyboardGuard
} from '../../components/ui-state.js';

const FALLBACK_IMAGE = '../../images/destinations/dest_dalat.png';
const DEFAULT_DALAT_CENTER = [11.9404, 108.4583];

const TILE_LAYERS = [
  {
    id: 'osm',
    label: 'Bản đồ Đường phố (OpenStreetMap)',
    url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    options: {
      maxZoom: 19,
      attribution: '&copy; OpenStreetMap contributors'
    }
  },
  {
    id: 'esri-street',
    label: 'Bản đồ Địa hình & Đường phố (Esri Street)',
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}',
    options: {
      maxZoom: 18,
      attribution: '&copy; Esri'
    }
  },
  {
    id: 'satellite',
    label: 'Bản đồ Vệ tinh (Esri Imagery)',
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    options: {
      maxZoom: 18,
      attribution: '&copy; Esri'
    }
  }
];

const DAY_COLORS = ['#162844', '#D85A2B', '#EC7B46', '#2E5077', '#D4AF37'];

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatVnd(amount) {
  return formatTripCost(amount);
}

function formatDateVN(isoStr) {
  if (!isoStr) return '';
  const m = String(isoStr).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return isoStr;
  return `${m[3]}/${m[2]}/${m[1]}`;
}

function formatDistanceLabel(meters) {
  if (!Number.isFinite(meters)) return 'Chạm Định vị để tính khoảng cách';
  if (meters < 1000) return `Cách bạn ${Math.round(meters)} m`;
  return `Cách bạn ${(meters / 1000).toFixed(1)} km`;
}

function createNumberedMarkerIcon(orderNum, isSelected, colorHex = '#162844') {
  return L.divIcon({
    className: 'tw-leaflet-marker-shell',
    html: `
      <div class="tw-map-marker ${isSelected ? 'is-active' : ''}" style="--marker-bg: ${colorHex};" data-order="${orderNum}">
        <span class="tw-map-marker-num">${orderNum}</span>
      </div>
    `,
    iconSize: [34, 34],
    iconAnchor: [17, 17]
  });
}

function createUserLocationIcon() {
  return L.divIcon({
    className: 'tw-user-loc-shell',
    html: '<div class="tw-user-dot"><span class="tw-user-dot-pulse"></span></div>',
    iconSize: [22, 22],
    iconAnchor: [11, 11]
  });
}

function initMapPage() {
  initGlobalNetworkAndKeyboardGuard();
  const mapEl = document.getElementById('tripwiseLeafletMap');
  if (!mapEl) return;

  const toastEl = document.getElementById('mapToast');
  const tripNameEl = document.getElementById('currentTripName');
  const tripDatesEl = document.getElementById('currentTripDates');
  const btnTripSelector = document.getElementById('btnTripSelector');
  const tripDropdownMenu = document.getElementById('tripDropdownMenu');
  const btnCompass = document.getElementById('btnCompass');
  const compassIcon = document.getElementById('compassIcon');
  const btnLayers = document.getElementById('btnLayers');
  const btnLocate = document.getElementById('btnLocate');

  const dayFilterBar = document.getElementById('mapDayFilterBar');
  const selectedPlaceCardEl = document.getElementById('mapSelectedPlaceCard');
  const placeCardImg = document.getElementById('mapCardImg');
  const placeCardBadge = document.getElementById('mapCardBadge');
  const placeCardTitle = document.getElementById('mapCardTitle');
  const placeCardTime = document.getElementById('mapCardTime');
  const placeCardCost = document.getElementById('mapCardCost');
  const placeCardDistance = document.getElementById('mapCardDistance');
  const btnCardDirections = document.getElementById('btnSelectedPlaceDirections');
  const stopsTrackEl = document.getElementById('mapStopsTrack');
  const navItineraryLink = document.getElementById('mapNavItineraryLink') || document.querySelector('.dock-btn-row[data-tab="itinerary"]');
  const navMapLink = document.getElementById('navMapLink');

  function setPlaceDetailVisible(visible) {
    if (selectedPlaceCardEl) selectedPlaceCardEl.style.display = visible ? '' : 'none';
    if (btnCardDirections) btnCardDirections.style.display = visible ? '' : 'none';
  }

  let toastTimer = null;
  function showToast(message) {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.classList.add('show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove('show'), 2800);
  }

  // ---------------------------------------------------------------------------
  // 1. Initialize Leaflet Map
  // ---------------------------------------------------------------------------
  const map = L.map(mapEl, {
    center: DEFAULT_DALAT_CENTER,
    zoom: 13,
    zoomControl: false,
    attributionControl: true
  });

  if (map.attributionControl) {
    map.attributionControl.setPrefix(false);
  }

  let currentTileIndex = 0;
  let activeTileLayer = L.tileLayer(TILE_LAYERS[0].url, TILE_LAYERS[0].options).addTo(map);

  const routeLayerGroup = L.layerGroup().addTo(map);
  const userLayerGroup = L.layerGroup().addTo(map);

  // State
  let currentTrip = null;
  let selectedDayFilter = 1; // 'ALL' | 1 | 2 | 3 ...
  let visibleStops = [];
  let selectedStopKey = null;
  let userLocation = null; // { latitude, longitude, accuracy_meters }
  const markerMap = new Map();

  // ---------------------------------------------------------------------------
  // 2. Flatten stops according to selectedDayFilter ('ALL' or day_number)
  // ---------------------------------------------------------------------------
  function buildVisibleStops(trip, dayFilter) {
    const days = Array.isArray(trip?.days) ? trip.days : [];
    const list = [];
    let runningIndex = 1;

    days.forEach((dayObj, dIdx) => {
      if (dayFilter !== 'ALL' && Number(dayObj.day_number) !== Number(dayFilter)) {
        return;
      }
      const color = DAY_COLORS[dIdx % DAY_COLORS.length];
      (dayObj.items || []).forEach((item) => {
        const lat = Number(item.latitude);
        const lng = Number(item.longitude);
        if (!Number.isFinite(lat) || !Number.isFinite(lng)) return;

        list.push({
          key: `${dayObj.day_number}::${item.item_id || item.place_id || runningIndex}`,
          order: runningIndex++,
          dayNumber: dayObj.day_number,
          dayDate: dayObj.date,
          color,
          item: {
            ...item,
            latitude: lat,
            longitude: lng
          }
        });
      });
    });

    return list;
  }

  function resolveDefaultDayWithStops(trip) {
    if (buildVisibleStops(trip, 1).length > 0) {
      return 1;
    }
    const days = Array.isArray(trip?.days) ? trip.days : [];
    const firstWithGps = days.find((d) => buildVisibleStops(trip, Number(d.day_number)).length > 0);
    return firstWithGps ? Number(firstWithGps.day_number) : 1;
  }

  // ---------------------------------------------------------------------------
  // 3. Render Bottom Selected Place Detail Card
  // ---------------------------------------------------------------------------
  function renderSelectedPlaceCard(stopEntry) {
    if (!stopEntry) return;
    const { order, dayNumber, item } = stopEntry;

    if (placeCardImg) {
      placeCardImg.src = item.image_url || FALLBACK_IMAGE;
      placeCardImg.alt = item.place_name || 'Địa điểm';
      placeCardImg.onerror = () => {
        placeCardImg.onerror = null;
        placeCardImg.src = FALLBACK_IMAGE;
      };
    }

    if (placeCardBadge) {
      const membersCount = Math.max(1, groupService.getTripMembers(currentTrip?.trip_id).length || currentTrip?.num_people || 3);
      const chkState = tripsService.getItemCheckinState(currentTrip?.trip_id, item.item_id, membersCount);
      placeCardBadge.textContent = chkState.user_checked_in
        ? `Điểm #${order} · Đã Check-in ✓ (${chkState.checked_in_count}/${chkState.total_members})`
        : `Điểm #${order} · Ngày ${dayNumber} · ${chkState.checked_in_count}/${chkState.total_members} đến`;
    }
    if (placeCardTitle) {
      placeCardTitle.textContent = item.place_name || 'Điểm dừng';
    }
    if (placeCardTime) {
      placeCardTime.textContent = `${item.start_time || '--:--'} - ${item.end_time || '--:--'}`;
    }
    if (placeCardCost) {
      placeCardCost.textContent = formatVnd(item.estimated_cost);
    }

    if (placeCardDistance) {
      if (userLocation) {
        const dist = calculateHaversineMeters(
          userLocation.latitude,
          userLocation.longitude,
          item.latitude,
          item.longitude
        );
        placeCardDistance.textContent = formatDistanceLabel(dist);
        placeCardDistance.classList.add('has-distance');
      } else {
        placeCardDistance.textContent = 'Chạm Định vị để tính khoảng cách';
        placeCardDistance.classList.remove('has-distance');
      }
    }

    if (btnCardDirections) {
      btnCardDirections.onclick = (e) => {
        e.preventDefault();
        openExternalMapDirections(item.latitude, item.longitude, item.place_name);
        showToast(`🧭 Mở chỉ đường Google Maps tới ${item.place_name}`);
      };
    }
  }

  // ---------------------------------------------------------------------------
  // 4. Select Stop (Highlight Marker + Bottom Card + Stop Row)
  // ---------------------------------------------------------------------------
  function selectStopByKey(key, panToMarker = true) {
    const target = visibleStops.find((s) => s.key === key) || visibleStops[0];
    if (!target) return;

    selectedStopKey = target.key;

    // Update marker icons
    visibleStops.forEach((s) => {
      const m = markerMap.get(s.key);
      if (m) {
        const isSel = s.key === selectedStopKey;
        m.setIcon(createNumberedMarkerIcon(s.order, isSel, s.color));
        m.setZIndexOffset(isSel ? 500 : 100);
      }
    });

    // Update stop rows in sheet
    if (stopsTrackEl) {
      stopsTrackEl.querySelectorAll('.map-stop-row').forEach((row) => {
        const isSel = row.dataset.stopKey === selectedStopKey;
        row.classList.toggle('active', isSel);
        const node = row.querySelector('.map-stop-node');
        const card = row.querySelector('.map-stop-card');
        if (node) node.classList.toggle('node-active', isSel);
        if (card) card.classList.toggle('card-active', isSel);
      });
    }

    renderSelectedPlaceCard(target);

    if (panToMarker) {
      map.panTo([target.item.latitude, target.item.longitude], { animate: true, duration: 0.45 });
    }
  }

  // ---------------------------------------------------------------------------
  // 5. Render Markers, Polylines & Stop List for Active Filter
  // ---------------------------------------------------------------------------
  function renderMapAndStops(preferredPlaceId = '') {
    routeLayerGroup.clearLayers();
    markerMap.clear();

    visibleStops = buildVisibleStops(currentTrip, selectedDayFilter);

    if (visibleStops.length === 0) {
      setPlaceDetailVisible(false);
      if (stopsTrackEl) {
        const tid = encodeURIComponent(currentTrip?.trip_id || '');
        renderEmptyState(stopsTrackEl, {
          title: 'Chưa có tọa độ điểm đến',
          description: 'Ngày này chưa có điểm dừng nào có vị trí GPS trên bản đồ.',
          icon: 'mapPin',
          actionLabel: 'Thêm điểm dừng',
          onAction: () => {
            window.location.href = `suggestion.html?trip_id=${tid}&day=${selectedDayFilter === 'ALL' ? 1 : selectedDayFilter}&mode=add&return_to=itinerary`;
          },
          compact: true
        });
      }
      return;
    }

    setPlaceDetailVisible(true);
    clearLoadingState(stopsTrackEl);

    // Determine initial selected stop
    let initialTarget = visibleStops.find((s) => s.key === selectedStopKey);
    if (preferredPlaceId) {
      const matched = visibleStops.find(
        (s) => s.item.place_id === preferredPlaceId || s.item.item_id === preferredPlaceId
      );
      if (matched) initialTarget = matched;
    }
    if (!initialTarget) initialTarget = visibleStops[0];
    selectedStopKey = initialTarget.key;

    // Draw Polylines grouped by day (so "Tất cả" draws clean route segments per day)
    const coordsByDay = new Map();
    visibleStops.forEach((s) => {
      const arr = coordsByDay.get(s.dayNumber) || { color: s.color, points: [] };
      arr.points.push([s.item.latitude, s.item.longitude]);
      coordsByDay.set(s.dayNumber, arr);
    });

    coordsByDay.forEach(({ color, points }) => {
      if (points.length >= 2) {
        L.polyline(points, {
          color,
          weight: 4,
          opacity: 0.85,
          dashArray: selectedDayFilter === 'ALL' ? '6 6' : null,
          lineJoin: 'round',
          lineCap: 'round'
        }).addTo(routeLayerGroup);
      }
    });

    // Draw Numbered Markers
    const allLatLngs = [];
    visibleStops.forEach((stopEntry) => {
      const { key, order, color, item } = stopEntry;
      const latLng = [item.latitude, item.longitude];
      allLatLngs.push(latLng);

      const isSel = key === selectedStopKey;
      const marker = L.marker(latLng, {
        icon: createNumberedMarkerIcon(order, isSel, color),
        zIndexOffset: isSel ? 500 : 100,
        title: `${order}. ${item.place_name}`
      }).addTo(routeLayerGroup);

      marker.on('click', () => {
        selectStopByKey(key, true);
        showToast(`📍 #${order} ${item.place_name}`);
      });

      markerMap.set(key, marker);
    });

    // Fit map bounds neatly
    if (allLatLngs.length === 1) {
      map.setView(allLatLngs[0], 15, { animate: true });
    } else if (allLatLngs.length > 1) {
      const bounds = L.latLngBounds(allLatLngs);
      if (userLocation) {
        bounds.extend([userLocation.latitude, userLocation.longitude]);
      }
      map.fitBounds(bounds, {
        paddingTopLeft: [36, 98],
        paddingBottomRight: [60, 28],
        maxZoom: 15,
        animate: true
      });
    }

    // Render compact stop list in Bottom Sheet
    if (stopsTrackEl) {
      stopsTrackEl.innerHTML = visibleStops
        .map((s) => {
          const isSel = s.key === selectedStopKey;
          return `
            <button type="button" class="map-stop-row ${isSel ? 'active' : ''}" data-stop-key="${escapeHtml(s.key)}">
              <span class="map-stop-node ${isSel ? 'node-active' : ''}">${s.order}</span>
              <span class="map-stop-card ${isSel ? 'card-active' : ''}">
                <span class="map-stop-name">${escapeHtml(s.item.place_name)}</span>
                <span class="map-stop-time">${escapeHtml(s.item.start_time || '')}</span>
              </span>
            </button>
          `;
        })
        .join('');

      stopsTrackEl.querySelectorAll('.map-stop-row').forEach((row) => {
        row.addEventListener('click', () => {
          const key = row.dataset.stopKey;
          selectStopByKey(key, true);
        });
      });
    }

    renderSelectedPlaceCard(initialTarget);
  }

  // ---------------------------------------------------------------------------
  // 6. Render Day Filter Pills (Tất cả | Ngày 1 | Ngày 2 | ...)
  // ---------------------------------------------------------------------------
  function renderDayFilterBar(trip) {
    if (!dayFilterBar) return;
    const days = Array.isArray(trip?.days) ? trip.days : [];

    const pills = [
      { value: 'ALL', label: 'Tất cả' },
      ...days.map((d) => ({ value: Number(d.day_number), label: `Ngày ${d.day_number}` }))
    ];

    dayFilterBar.innerHTML = pills
      .map((p) => {
        const isActive = String(selectedDayFilter) === String(p.value);
        return `
          <button type="button" class="map-day-pill ${isActive ? 'active' : ''}" data-day-filter="${p.value}" aria-pressed="${isActive ? 'true' : 'false'}">
            ${escapeHtml(p.label)}
          </button>
        `;
      })
      .join('');

    dayFilterBar.querySelectorAll('.map-day-pill').forEach((btn) => {
      btn.addEventListener('click', () => {
        const rawVal = btn.dataset.dayFilter;
        selectedDayFilter = rawVal === 'ALL' ? 'ALL' : Number(rawVal);
        selectedStopKey = null;
        if (navItineraryLink && currentTrip?.trip_id) {
          const dayQs = selectedDayFilter !== 'ALL' ? `&day=${encodeURIComponent(selectedDayFilter)}` : '';
          navItineraryLink.href = `itinerary.html?trip_id=${encodeURIComponent(currentTrip.trip_id)}${dayQs}`;
        }
        renderDayFilterBar(currentTrip);
        renderMapAndStops();
        showToast(selectedDayFilter === 'ALL' ? '🗺️ Hiển thị toàn bộ lộ trình chuyến đi' : `📍 Lộ trình Ngày ${selectedDayFilter}`);
      });
    });
  }

  // ---------------------------------------------------------------------------
  // 7. Render Trip Selector Header & Dropdown
  // ---------------------------------------------------------------------------
  function renderTripSelector(trip) {
    if (tripNameEl) {
      tripNameEl.textContent = trip.title || trip.destination || 'Lịch trình Đà Lạt';
    }
    if (tripDatesEl) {
      tripDatesEl.textContent =
        trip.start_date && trip.end_date
          ? `${formatDateVN(trip.start_date)} – ${formatDateVN(trip.end_date)}`
          : `${trip.days?.length || 1} ngày`;
    }
    if (navItineraryLink && trip.trip_id) {
      const dayQs = selectedDayFilter !== 'ALL' ? `&day=${encodeURIComponent(selectedDayFilter)}` : '';
      navItineraryLink.href = `itinerary.html?trip_id=${encodeURIComponent(trip.trip_id)}${dayQs}`;
    }
    if (navMapLink && trip.trip_id) {
      const dayQs = selectedDayFilter !== 'ALL' ? `&day=${encodeURIComponent(selectedDayFilter)}` : '';
      navMapLink.href = `map.html?trip_id=${encodeURIComponent(trip.trip_id)}${dayQs}`;
    }

    if (tripDropdownMenu) {
      const history = tripsService.getTripsHistory();
      const items = history.some((h) => h.trip_id === trip.trip_id)
        ? history
        : [
            {
              trip_id: trip.trip_id,
              title: trip.title,
              start_date: trip.start_date,
              end_date: trip.end_date,
              status: trip.status || 'ACTIVE'
            },
            ...history
          ];

      tripDropdownMenu.innerHTML = items
        .map((t) => {
          const isCurrent = t.trip_id === trip.trip_id;
          const dateRange =
            t.start_date && t.end_date ? `${formatDateVN(t.start_date)} – ${formatDateVN(t.end_date)}` : '';
          return `
            <div class="trip-option-item ${isCurrent ? 'active' : ''}" role="option" aria-selected="${isCurrent ? 'true' : 'false'}" data-trip-id="${escapeHtml(t.trip_id)}">
              <div class="trip-option-icon">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"></path>
                  <circle cx="12" cy="10" r="3"></circle>
                </svg>
              </div>
              <div class="trip-option-details">
                <div class="trip-option-title">${escapeHtml(t.title || 'Chuyến đi')}</div>
                <div class="trip-option-date">${escapeHtml(dateRange)}</div>
              </div>
              ${t.status === 'ACTIVE' ? '<span class="trip-option-badge">Đang đi</span>' : ''}
            </div>
          `;
        })
        .join('');

      tripDropdownMenu.querySelectorAll('.trip-option-item').forEach((el) => {
        el.addEventListener('click', async () => {
          const tid = el.dataset.tripId;
          tripDropdownMenu.classList.remove('open');
          btnTripSelector?.classList.remove('open');
          btnTripSelector?.setAttribute('aria-expanded', 'false');
          try {
            const { trip: loaded } = await tripsService.getActiveTripOrById(tid);
            currentTrip = loaded || null;
            if (currentTrip?.trip_id) {
              try {
                const nextUrl = new URL(window.location.href);
                nextUrl.searchParams.set('trip_id', currentTrip.trip_id);
                nextUrl.searchParams.delete('place_id');
                window.history.replaceState(null, '', nextUrl.toString());
              } catch {}
            }
          } catch (err) {
            currentTrip = null;
            setPlaceDetailVisible(false);
            if (dayFilterBar) dayFilterBar.innerHTML = '';
            if (tripNameEl) tripNameEl.textContent = 'Không thể tải chuyến đi';
            if (tripDatesEl) tripDatesEl.textContent = '';
            renderErrorState(stopsTrackEl, {
              title: 'Không thể tải lộ trình bản đồ',
              message: err?.message || 'Không thể kết nối tới máy chủ.',
              onRetry: () => loadMapTrip(),
              compact: true
            });
            return;
          }
          if (!currentTrip) {
            setPlaceDetailVisible(false);
            renderEmptyState(stopsTrackEl, {
              title: 'Không tải được chuyến đi',
              description: 'Chuyến đi bạn chọn hiện không có dữ liệu điểm dừng.',
              icon: 'mapPin',
              compact: true
            });
            return;
          }
          selectedDayFilter = resolveDefaultDayWithStops(currentTrip);
          selectedStopKey = null;
          renderTripSelector(currentTrip);
          renderDayFilterBar(currentTrip);
          renderMapAndStops();
          showToast(`🗺️ Đang xem: ${currentTrip.title}`);
        });
      });
    }
  }

  // Dropdown toggle
  if (btnTripSelector && tripDropdownMenu) {
    btnTripSelector.addEventListener('click', (e) => {
      e.stopPropagation();
      const isOpen = tripDropdownMenu.classList.toggle('open');
      btnTripSelector.classList.toggle('open', isOpen);
      btnTripSelector.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    });

    document.addEventListener('click', (e) => {
      if (!tripDropdownMenu.contains(e.target) && !btnTripSelector.contains(e.target)) {
        tripDropdownMenu.classList.remove('open');
        btnTripSelector.classList.remove('open');
        btnTripSelector.setAttribute('aria-expanded', 'false');
      }
    });
  }

  // ---------------------------------------------------------------------------
  // 8. Floating Action Controls: Compass (Fit Bounds), Layers, GPS Locate
  // ---------------------------------------------------------------------------
  let compassDeg = 0;
  btnCompass?.addEventListener('click', () => {
    compassDeg += 360;
    if (compassIcon) {
      compassIcon.style.transition = 'transform 0.55s cubic-bezier(0.34, 1.56, 0.64, 1)';
      compassIcon.style.transform = `rotate(${compassDeg}deg)`;
    }
    if (visibleStops.length > 0) {
      const bounds = L.latLngBounds(visibleStops.map((s) => [s.item.latitude, s.item.longitude]));
      map.fitBounds(bounds, { paddingTopLeft: [36, 98], paddingBottomRight: [60, 28], maxZoom: 15, animate: true });
    }
    showToast('🧭 Đã căn giữa toàn bộ điểm dừng hướng Bắc');
  });

  btnLayers?.addEventListener('click', () => {
    currentTileIndex = (currentTileIndex + 1) % TILE_LAYERS.length;
    const nextCfg = TILE_LAYERS[currentTileIndex];
    if (activeTileLayer) {
      map.removeLayer(activeTileLayer);
    }
    activeTileLayer = L.tileLayer(nextCfg.url, nextCfg.options).addTo(map);
    showToast(`🗺️ ${nextCfg.label}`);
  });

  function renderUserMarker(coords) {
    userLayerGroup.clearLayers();
    const latLng = [coords.latitude, coords.longitude];

    L.circle(latLng, {
      radius: Math.min(Math.max(coords.accuracy_meters || 30, 25), 300),
      color: '#2563EB',
      weight: 1.5,
      fillColor: '#3B82F6',
      fillOpacity: 0.16
    }).addTo(userLayerGroup);

    L.marker(latLng, {
      icon: createUserLocationIcon(),
      zIndexOffset: 700,
      title: 'Vị trí hiện tại của bạn'
    }).addTo(userLayerGroup);
  }

  btnLocate?.addEventListener('click', async () => {
    btnLocate.classList.add('is-locating');
    btnLocate.disabled = true;
    showToast('📡 Đang xác định vị trí GPS của bạn...');

    try {
      const pos = await getCurrentPosition({ enableHighAccuracy: true, timeout: 10000 });
      userLocation = pos;
      renderUserMarker(pos);

      const activeStop = visibleStops.find((s) => s.key === selectedStopKey) || visibleStops[0];
      if (activeStop) {
        renderSelectedPlaceCard(activeStop);
        const dist = calculateHaversineMeters(
          pos.latitude,
          pos.longitude,
          activeStop.item.latitude,
          activeStop.item.longitude
        );
        const bounds = L.latLngBounds([
          [pos.latitude, pos.longitude],
          [activeStop.item.latitude, activeStop.item.longitude]
        ]);
        map.fitBounds(bounds, { paddingTopLeft: [44, 100], paddingBottomRight: [60, 36], maxZoom: 15, animate: true });
        showToast(`🎯 Đã định vị! ${formatDistanceLabel(dist)} tới ${activeStop.item.place_name}`);
      } else {
        map.setView([pos.latitude, pos.longitude], 15, { animate: true });
        showToast('🎯 Đã xác định vị trí hiện tại của bạn');
      }
    } catch (err) {
      const isDenied = err?.code === 'GPS_PERMISSION_DENIED';
      const msg = err?.message || 'Không thể lấy vị trí GPS lúc này.';
      showToast(`⚠️ ${msg}`);
      showGlobalToast(msg, isDenied ? 'warning' : 'error', 3800);
      if (placeCardDistance && !userLocation) {
        placeCardDistance.textContent = isDenied
          ? 'Chưa cấp quyền GPS — bật vị trí để đo khoảng cách'
          : 'Không xác định được GPS — chạm Định vị để thử lại';
      }
    } finally {
      btnLocate.classList.remove('is-locating');
      btnLocate.disabled = false;
      btnLocate.removeAttribute('aria-busy');
    }
  });

  // ---------------------------------------------------------------------------
  // 9. Bootstrap Trip & Safe Map Resize Handling (Skeleton + Error/Retry)
  // ---------------------------------------------------------------------------
  async function loadMapTrip() {
    setPlaceDetailVisible(false);
    if (dayFilterBar) dayFilterBar.innerHTML = '';
    if (tripNameEl) tripNameEl.textContent = 'Đang tải chuyến đi...';
    if (tripDatesEl) tripDatesEl.textContent = '';
    if (stopsTrackEl) {
      renderLoadingState(stopsTrackEl, { message: 'Đang tải điểm dừng trên bản đồ...', variant: 'skeleton', count: 2 });
    }
    try {
      const params = new URLSearchParams(window.location.search);
      const tripIdParam = params.get('trip_id') || '';
      const placeIdParam = params.get('place_id') || '';

      const active = tripsService.getActiveTrip();
      const draft = tripsService.getCurrentDraftTrip();

      if (!requireAuth()) return;
      if (!isMockApiEnabled()) {
        const { trip } = await tripsService.getActiveTripOrById(tripIdParam);
        currentTrip = trip || null;
      } else if (tripIdParam) {
        const { trip } = await tripsService.getActiveTripOrById(tripIdParam);
        currentTrip = trip || active || draft || MOCK_APPLIED_TRIP_ACTIVE;
      } else {
        currentTrip = active || draft || MOCK_APPLIED_TRIP_ACTIVE;
      }

      if (!currentTrip) {
        routeLayerGroup.clearLayers();
        markerMap.clear();
        setPlaceDetailVisible(false);
        if (tripNameEl) tripNameEl.textContent = 'Chưa có chuyến đi';
        if (tripDatesEl) tripDatesEl.textContent = '';
        renderEmptyState(stopsTrackEl, {
          title: 'Chưa có chuyến đi trên bản đồ',
          description: 'Hãy lập kế hoạch chuyến đi mới để xem lộ trình và vị trí các điểm dừng.',
          icon: 'mapPin',
          actionLabel: 'Tạo chuyến đi mới',
          onAction: () => {
            window.location.href = './plan.html';
          },
          compact: true
        });
        return;
      }

      const dayParam = parseInt(params.get('day') || '', 10);
      if (placeIdParam && Array.isArray(currentTrip.days)) {
        const matchingDay = currentTrip.days.find((d) =>
          (d.items || []).some((it) => it.place_id === placeIdParam || it.item_id === placeIdParam)
        );
        selectedDayFilter = matchingDay ? Number(matchingDay.day_number) : resolveDefaultDayWithStops(currentTrip);
      } else if (
        Number.isInteger(dayParam) &&
        Array.isArray(currentTrip.days) &&
        currentTrip.days.some((d) => Number(d.day_number) === dayParam)
      ) {
        selectedDayFilter = dayParam;
      } else {
        selectedDayFilter = resolveDefaultDayWithStops(currentTrip);
      }

      renderTripSelector(currentTrip);
      renderDayFilterBar(currentTrip);
      renderMapAndStops(placeIdParam);

      // Đảm bảo Leaflet tính đúng kích thước sau khi font/layout mobile hoàn tất
      setTimeout(() => map.invalidateSize(), 120);
      setTimeout(() => map.invalidateSize(), 450);
    } catch (err) {
      currentTrip = null;
      routeLayerGroup.clearLayers();
      markerMap.clear();
      setPlaceDetailVisible(false);
      if (dayFilterBar) dayFilterBar.innerHTML = '';
      if (tripNameEl) tripNameEl.textContent = 'Không thể tải chuyến đi';
      if (tripDatesEl) tripDatesEl.textContent = '';
      const msg = err?.message || 'Không thể tải lộ trình bản đồ lúc này. Vui lòng thử lại.';
      showGlobalToast(msg, 'error');
      renderErrorState(stopsTrackEl, {
        title: 'Không thể tải lộ trình bản đồ',
        message: msg,
        onRetry: loadMapTrip,
        compact: true
      });
    }
  }

  loadMapTrip();

  window.addEventListener('resize', () => {
    map.invalidateSize();
  });

  // Lắng nghe cập nhật lịch trình trực tiếp từ Smart Notice (resolve-conflict)
  document.addEventListener('tripwise:trip-updated', (e) => {
    const updated = e.detail?.trip;
    if (!updated) return;
    currentTrip = updated;
    renderTripSelector(currentTrip);
    renderDayFilterBar(currentTrip);
    renderMapAndStops();
    showToast('✨ Bản đồ đã cập nhật theo địa điểm thay thế mới!');
  });

  // Expose debug handle for automated QA verification
  window.__TRIPWISE_MAP__ = {
    getMap: () => map,
    getVisibleStops: () => visibleStops,
    getSelectedStopKey: () => selectedStopKey,
    getCurrentTileId: () => TILE_LAYERS[currentTileIndex].id
  };
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initMapPage);
} else {
  initMapPage();
}
