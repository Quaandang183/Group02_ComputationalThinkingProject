/**
 * // Đường dẫn: frontend/src/js/features/trips/export.js
 * TripWise - Dual-Mode Export PDF (Backend FastAPI PDF Endpoint + Client A4 Vietnamese PDF Fallback)
 * - Ưu tiên 1 (USE_MOCK_API = false): gọi GET /api/v1/trips/{trip_id}/export/pdf nhận Blob PDF từ Backend.
 * - Ưu tiên 2 (USE_MOCK_API = true hoặc Backend chưa sẵn sàng): sinh tệp A4 PDF trực tiếp tại Frontend
 *   bằng pdfmake + bộ font Roboto Unicode chuẩn tiếng Việt có dấu (100% offline, không lỗi ô vuông).
 */

import { buildEndpointUrl, isMockApiEnabled } from '../../core/config.js';
import { getToken } from '../../core/auth-storage.js';
import { tripsService } from '../../services/trips.service.js';
import { groupService } from '../../services/group.service.js';
import { expensesService } from '../../services/expenses.service.js';
import { shareOrDownloadPdf } from '../../native/share.js';
import { showToast, setButtonLoading } from '../../components/ui-state.js';

const PDF_TIMEOUT_MS = 20000;

const CATEGORY_LABELS_VN = {
  accommodation: 'Lưu trú',
  food: 'Ăn uống',
  tickets: 'Vé tham quan',
  transport: 'Di chuyển',
  shopping_cafe: 'Mua sắm & Cà phê',
  activities: 'Mua sắm & Cà phê',
  contingency: 'Dự phòng'
};

const ROLE_LABELS_VN = {
  OWNER: 'Trưởng nhóm',
  LEADER: 'Trưởng nhóm',
  MEMBER: 'Thành viên'
};

const STATUS_LABELS_VN = {
  ACTIVE: 'ĐANG ÁP DỤNG (ACTIVE)',
  DRAFT: 'BẢN NHÁP (DRAFT)',
  COMPLETED: 'HOÀN THÀNH (COMPLETED)'
};

let cachedPdfMake = null;

function formatVnd(amount) {
  const num = Number(amount);
  if (!Number.isFinite(num)) return '0 ₫';
  return `${Math.round(num).toLocaleString('vi-VN')} ₫`;
}

function formatDateVN(isoStr) {
  const m = String(isoStr || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return isoStr || 'Chưa xác định';
  return `${m[3]}/${m[2]}/${m[1]}`;
}

function stripVietnameseForFilename(text) {
  return String(text || 'Lich_Trinh')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .replace(/Đ/g, 'D')
    .replace(/[^a-zA-Z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 48);
}

/**
 * Tạo tên file PDF sạch chuẩn đa nền tảng: TripWise_<TenChuyenDi>.pdf
 */
export function buildTripPdfFilename(trip) {
  const slug = stripVietnameseForFilename(trip?.title || trip?.destination || 'Chuyen_Di');
  return `TripWise_${slug || 'Chuyen_Di'}.pdf`;
}

function loadChecklistCheckedMap(tripId) {
  if (!tripId || typeof localStorage === 'undefined') return {};
  try {
    const raw = localStorage.getItem(`tripwise_checklist_${tripId}`);
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

async function isValidPdfBlob(blob) {
  if (!(blob instanceof Blob) || blob.size < 16) return false;
  try {
    const headerBuf = await blob.slice(0, 5).arrayBuffer();
    const headerStr = String.fromCharCode(...new Uint8Array(headerBuf));
    return headerStr === '%PDF-';
  } catch {
    return blob.type === 'application/pdf' && blob.size > 0;
  }
}

/**
 * Ưu tiên 1: Thử tải PDF trực tiếp từ Backend FastAPI (GET /api/v1/trips/{trip_id}/export/pdf)
 */
async function tryFetchBackendPdf(tripId) {
  if (!tripId || isMockApiEnabled()) return null;

  const url = buildEndpointUrl(`/api/v1/trips/${encodeURIComponent(tripId)}/export/pdf`);
  const token = getToken();
  const headers = { Accept: 'application/pdf' };
  if (token) headers.Authorization = `Bearer ${token}`;

  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), PDF_TIMEOUT_MS) : null;

  try {
    const response = await fetch(url, {
      method: 'GET',
      headers,
      signal: controller ? controller.signal : undefined
    });
    if (timer) clearTimeout(timer);

    if (!response.ok) {
      console.warn(`[export.js] Backend PDF endpoint trả về HTTP ${response.status} — chuyển sang tạo PDF tại Frontend.`);
      return null;
    }

    const blob = await response.blob();
    if (await isValidPdfBlob(blob)) {
      return blob.type === 'application/pdf' ? blob : new Blob([blob], { type: 'application/pdf' });
    }
    return null;
  } catch (err) {
    if (timer) clearTimeout(timer);
    console.warn('[export.js] Không thể kết nối Backend PDF endpoint, dùng Client PDF Fallback:', err?.message || err);
    return null;
  }
}

/**
 * Lazy-load pdfmake + Roboto Unicode VFS (hỗ trợ đầy đủ dấu tiếng Việt 100% offline)
 */
async function getPdfMakeInstance() {
  if (cachedPdfMake) return cachedPdfMake;

  const [pdfMakeMod, vfsMod] = await Promise.all([
    import('pdfmake/build/pdfmake'),
    import('pdfmake/build/vfs_fonts')
  ]);

  const pdfMake = pdfMakeMod?.default || pdfMakeMod;
  const rawVfs = vfsMod?.default || vfsMod;
  const vfs = rawVfs?.pdfMake?.vfs || rawVfs?.vfs || rawVfs;

  if (typeof pdfMake.addVirtualFileSystem === 'function') {
    pdfMake.addVirtualFileSystem(vfs);
  } else {
    pdfMake.vfs = vfs;
  }

  cachedPdfMake = pdfMake;
  return pdfMake;
}

/**
 * Xây dựng định nghĩa tài liệu A4 chuẩn cho pdfmake (tiếng Việt Unicode chuẩn)
 */
export function buildTripPdfDocDefinition(rawTrip, { members = [], expensesSummary = null } = {}) {
  const trip = tripsService.normalizeTrip(rawTrip);
  const title = trip.title || 'Lịch trình chuyến đi TripWise';
  const destination = trip.destination || 'Việt Nam';
  const dateRange =
    trip.start_date && trip.end_date
      ? `${formatDateVN(trip.start_date)} – ${formatDateVN(trip.end_date)}`
      : `${trip.days?.length || 1} ngày`;
  const statusLabel = STATUS_LABELS_VN[String(trip.status || 'ACTIVE').toUpperCase()] || String(trip.status || 'ACTIVE');
  const days = Array.isArray(trip.days) ? trip.days : [];
  const totalStops = days.reduce((sum, d) => sum + (Array.isArray(d.items) ? d.items.length : 0), 0);

  const effectiveMembers = Array.isArray(members) && members.length > 0
    ? members
    : Array.isArray(trip.members) && trip.members.length > 0
      ? trip.members
      : [{ full_name: 'Linh Nguyễn', role: 'OWNER' }];

  const budget = trip.budget_summary || {};
  const totalBudget = Number(budget.total_budget) || 0;
  const totalEstimated = Number(budget.total_estimated) || 0;
  const actualSpent = Number(expensesSummary?.total_expenses) || 0;
  const remainingBudget = totalBudget - Math.max(totalEstimated, actualSpent);
  const categories = Array.isArray(budget.categories) ? budget.categories : [];

  const checklistCheckedMap = loadChecklistCheckedMap(trip.trip_id);
  const checklistItems = (Array.isArray(trip.checklist) ? trip.checklist : []).map((item, idx) => {
    if (typeof item === 'string') {
      return { id: `chk_${idx + 1}`, label: item, category: 'Chuẩn bị', reason: '', checked: Boolean(checklistCheckedMap[`chk_${idx + 1}`]) };
    }
    const id = item.checklist_id || `chk_${idx + 1}`;
    const checked = id in checklistCheckedMap ? Boolean(checklistCheckedMap[id]) : Boolean(item.checked);
    return {
      id,
      label: item.label || item.name || 'Vật dụng cần mang',
      category: item.category || 'Chuẩn bị',
      reason: item.reason || '',
      checked
    };
  });

  const content = [];

  // 1. Brand Banner Header
  content.push({
    table: {
      widths: ['*'],
      body: [
        [
          {
            fillColor: '#1E3F20',
            margin: [14, 14, 14, 14],
            stack: [
              { text: 'TRIPWISE · TRỢ LÝ DU LỊCH CÁ NHÂN HÓA & KHÁM PHÁ VĂN HÓA', style: 'brandKicker' },
              { text: title, style: 'docTitle', margin: [0, 4, 0, 6] },
              {
                text: `${destination}  |  ${dateRange}  |  ${days.length} ngày · ${totalStops} điểm dừng  |  ${effectiveMembers.length} thành viên`,
                style: 'docSubtitle'
              },
              { text: `Trạng thái: ${statusLabel}`, style: 'docStatus', margin: [0, 5, 0, 0] }
            ]
          }
        ]
      ]
    },
    layout: 'noBorders',
    margin: [0, 0, 0, 14]
  });

  // 2. Tổng quan & Thành viên nhóm
  const memberChipsText = effectiveMembers
    .map((m, idx) => {
      const name = m.full_name || m.name || `Thành viên ${idx + 1}`;
      const role = ROLE_LABELS_VN[String(m.role || '').toUpperCase()] || 'Thành viên';
      return `${idx + 1}. ${name} (${role})`;
    })
    .join('   •   ');

  content.push({ text: '1. TỔNG QUAN & THÀNH VIÊN NHÓM', style: 'sectionHeading' });
  content.push({
    table: {
      widths: ['28%', '72%'],
      body: [
        [{ text: 'Điểm đến', style: 'metaLabel' }, { text: destination, style: 'metaValue' }],
        [{ text: 'Thời gian', style: 'metaLabel' }, { text: `${dateRange} (${days.length} ngày)`, style: 'metaValue' }],
        [{ text: 'Quy mô nhóm', style: 'metaLabel' }, { text: `${effectiveMembers.length} thành viên — ${memberChipsText}`, style: 'metaValue' }],
        ...(Array.isArray(trip.travel_style) && trip.travel_style.length > 0
          ? [[{ text: 'Phong cách du lịch', style: 'metaLabel' }, { text: trip.travel_style.join(', '), style: 'metaValue' }]]
          : []),
        ...(trip.notes
          ? [[{ text: 'Ghi chú chuyến đi', style: 'metaLabel' }, { text: trip.notes, style: 'metaValue' }]]
          : [])
      ]
    },
    layout: {
      hLineWidth: () => 0.5,
      vLineWidth: () => 0,
      hLineColor: () => '#DCE5DD',
      paddingLeft: () => 8,
      paddingRight: () => 8,
      paddingTop: () => 5,
      paddingBottom: () => 5
    },
    margin: [0, 0, 0, 14]
  });

  // 3. Timeline chi tiết từng ngày
  content.push({ text: '2. LỊCH TRÌNH CHI TIẾT TỪNG NGÀY', style: 'sectionHeading' });

  if (days.length === 0) {
    content.push({ text: 'Chưa có hoạt động nào trong lịch trình.', style: 'mutedText', margin: [0, 0, 0, 12] });
  } else {
    days.forEach((day, dIdx) => {
      const dayNumber = day.day_number || dIdx + 1;
      const dayDate = day.date ? formatDateVN(day.date) : '';
      const dayTheme = day.theme ? ` — ${day.theme}` : '';
      const weatherText =
        day.weather_forecast && typeof day.weather_forecast === 'object'
          ? `  |  Thời tiết: ${day.weather_forecast.condition || 'Mát mẻ'} (${day.weather_forecast.temp_min_c ?? 16}°–${day.weather_forecast.temp_max_c ?? 24}°C)`
          : '';

      content.push({
        text: `Ngày ${dayNumber}${dayDate ? ` (${dayDate})` : ''}${dayTheme}${weatherText}`,
        style: 'dayHeading',
        margin: [0, dIdx === 0 ? 2 : 10, 0, 5]
      });

      const items = Array.isArray(day.items) ? day.items : [];
      if (items.length === 0) {
        content.push({ text: 'Chưa có điểm dừng trong ngày này.', style: 'mutedText', margin: [0, 0, 0, 6] });
        return;
      }

      const rows = [
        [
          { text: '#', style: 'tableHeader', alignment: 'center' },
          { text: 'Khung giờ', style: 'tableHeader' },
          { text: 'Địa điểm & Ghi chú văn hóa', style: 'tableHeader' },
          { text: 'Chi phí dự kiến', style: 'tableHeader', alignment: 'right' }
        ]
      ];

      items.forEach((item, iIdx) => {
        const placeStack = [
          { text: item.place_name || 'Địa điểm tham quan', style: 'placeTitle' }
        ];
        if (item.address) {
          placeStack.push({ text: `Địa chỉ: ${item.address}`, style: 'placeAddress', margin: [0, 2, 0, 0] });
        }
        const noteText = item.cultural_note || item.ai_reason || '';
        if (noteText) {
          placeStack.push({ text: `Ghi chú văn hóa: ${noteText}`, style: 'placeNote', margin: [0, 2, 0, 0] });
        }
        if (item.travel_time_minutes) {
          placeStack.push({
            text: `Di chuyển ước tính: ~${item.travel_time_minutes} phút${item.distance_km ? ` (${item.distance_km} km)` : ''}`,
            style: 'placeMeta',
            margin: [0, 2, 0, 0]
          });
        }

        const timeRange = `${item.start_time || '--:--'} – ${item.end_time || '--:--'}`;
        const costText = Number(item.estimated_cost) > 0 ? formatVnd(item.estimated_cost) : 'Miễn phí';

        rows.push([
          { text: String(iIdx + 1), style: 'tableCell', alignment: 'center', bold: true },
          { text: timeRange, style: 'tableCell', bold: true, color: '#0B8457' },
          { stack: placeStack },
          { text: costText, style: 'tableCell', alignment: 'right', bold: true }
        ]);
      });

      content.push({
        table: {
          headerRows: 1,
          dontBreakRows: true,
          widths: [22, 68, '*', 82],
          body: rows
        },
        layout: {
          fillColor: (rowIndex) => (rowIndex === 0 ? '#1E3F20' : rowIndex % 2 === 0 ? '#F4F8F5' : '#FFFFFF'),
          hLineWidth: (i, node) => (i === 0 || i === 1 || i === node.table.body.length ? 0.8 : 0.4),
          vLineWidth: () => 0,
          hLineColor: (i) => (i <= 1 ? '#1E3F20' : '#DCE5DD'),
          paddingLeft: () => 6,
          paddingRight: () => 6,
          paddingTop: () => 6,
          paddingBottom: () => 6
        },
        margin: [0, 0, 0, 8]
      });
    });
  }

  // 4. Tổng hợp Ngân sách 6 hạng mục
  content.push({ text: '3. DỰ TOÁN NGÂN SÁCH (6 NHÓM CHI)', style: 'sectionHeading', margin: [0, 10, 0, 6] });

  content.push({
    table: {
      widths: ['25%', '25%', '25%', '25%'],
      body: [
        [
          { stack: [{ text: 'Tổng ngân sách', style: 'kpiLabel' }, { text: formatVnd(totalBudget), style: 'kpiValue' }], fillColor: '#F4F8F5', margin: [6, 6, 6, 6] },
          { stack: [{ text: 'Chi phí dự kiến', style: 'kpiLabel' }, { text: formatVnd(totalEstimated), style: 'kpiValue' }], fillColor: '#F4F8F5', margin: [6, 6, 6, 6] },
          { stack: [{ text: 'Thực chi nhóm', style: 'kpiLabel' }, { text: formatVnd(actualSpent), style: 'kpiValue', color: '#0B8457' }], fillColor: '#F4F8F5', margin: [6, 6, 6, 6] },
          {
            stack: [
              { text: remainingBudget >= 0 ? 'Số dư còn lại' : 'Vượt ngân sách', style: 'kpiLabel' },
              { text: formatVnd(Math.abs(remainingBudget)), style: 'kpiValue', color: remainingBudget >= 0 ? '#1E3F20' : '#B91C1C' }
            ],
            fillColor: remainingBudget >= 0 ? '#E8F4EC' : '#FEF2F2',
            margin: [6, 6, 6, 6]
          }
        ]
      ]
    },
    layout: {
      hLineWidth: () => 0.6,
      vLineWidth: () => 0.6,
      hLineColor: () => '#D5E2D8',
      vLineColor: () => '#D5E2D8'
    },
    margin: [0, 0, 0, 8]
  });

  if (categories.length > 0) {
    const budgetRows = [
      [
        { text: 'Nhóm chi phí', style: 'tableHeader' },
        { text: 'Phân bổ ngân sách', style: 'tableHeader', alignment: 'right' },
        { text: 'Dự kiến chi', style: 'tableHeader', alignment: 'right' },
        { text: 'Tỷ trọng', style: 'tableHeader', alignment: 'right' }
      ]
    ];

    categories.forEach((cat) => {
      const label = cat.label || CATEGORY_LABELS_VN[cat.key] || cat.key;
      const pct = Number.isFinite(Number(cat.percentage)) ? `${Math.round(Number(cat.percentage))}%` : '0%';
      budgetRows.push([
        { text: label, style: 'tableCell', bold: true },
        { text: formatVnd(cat.allocated), style: 'tableCell', alignment: 'right' },
        { text: formatVnd(cat.estimated), style: 'tableCell', alignment: 'right', bold: true },
        { text: pct, style: 'tableCell', alignment: 'right', color: '#0B8457', bold: true }
      ]);
    });

    content.push({
      table: {
        headerRows: 1,
        dontBreakRows: true,
        widths: ['*', 110, 110, 56],
        body: budgetRows
      },
      layout: {
        fillColor: (rowIndex) => (rowIndex === 0 ? '#1E3F20' : rowIndex % 2 === 0 ? '#F4F8F5' : '#FFFFFF'),
        hLineWidth: (i, node) => (i === 0 || i === 1 || i === node.table.body.length ? 0.8 : 0.4),
        vLineWidth: () => 0,
        hLineColor: (i) => (i <= 1 ? '#1E3F20' : '#DCE5DD'),
        paddingLeft: () => 6,
        paddingRight: () => 6,
        paddingTop: () => 5,
        paddingBottom: () => 5
      },
      margin: [0, 0, 0, 12]
    });
  }

  // 5. Checklist vật dụng chuẩn bị
  content.push({ text: '4. CHECKLIST CHUẨN BỊ CHUYẾN ĐI', style: 'sectionHeading', margin: [0, 6, 0, 6] });

  if (checklistItems.length === 0) {
    content.push({ text: 'Chưa có danh sách vật dụng chuẩn bị.', style: 'mutedText', margin: [0, 0, 0, 10] });
  } else {
    const chkRows = [
      [
        { text: 'Trạng thái', style: 'tableHeader', alignment: 'center' },
        { text: 'Vật dụng & Lý do chuẩn bị', style: 'tableHeader' },
        { text: 'Phân loại', style: 'tableHeader', alignment: 'center' }
      ]
    ];

    checklistItems.forEach((item) => {
      const labelStack = [{ text: item.label, style: 'tableCell', bold: true }];
      if (item.reason) {
        labelStack.push({ text: item.reason, style: 'placeAddress', margin: [0, 2, 0, 0] });
      }
      chkRows.push([
        {
          text: item.checked ? 'Đã chuẩn bị' : 'Chưa xong',
          style: 'tableCell',
          alignment: 'center',
          bold: true,
          color: item.checked ? '#0B8457' : '#64748B'
        },
        { stack: labelStack },
        { text: item.category, style: 'tableCell', alignment: 'center', color: '#475569' }
      ]);
    });

    content.push({
      table: {
        headerRows: 1,
        dontBreakRows: true,
        widths: [74, '*', 82],
        body: chkRows
      },
      layout: {
        fillColor: (rowIndex) => (rowIndex === 0 ? '#1E3F20' : rowIndex % 2 === 0 ? '#F4F8F5' : '#FFFFFF'),
        hLineWidth: (i, node) => (i === 0 || i === 1 || i === node.table.body.length ? 0.8 : 0.4),
        vLineWidth: () => 0,
        hLineColor: (i) => (i <= 1 ? '#1E3F20' : '#DCE5DD'),
        paddingLeft: () => 6,
        paddingRight: () => 6,
        paddingTop: () => 5,
        paddingBottom: () => 5
      },
      margin: [0, 0, 0, 10]
    });
  }

  // 6. Lưu ý khả thi / thời tiết (nếu có)
  const warnings = Array.isArray(trip.feasibility_warnings) ? trip.feasibility_warnings : [];
  if (warnings.length > 0) {
    content.push({ text: '5. LƯU Ý & CẢNH BÁO HÀNH TRÌNH', style: 'sectionHeading', margin: [0, 6, 0, 4] });
    warnings.forEach((w) => {
      const msg = typeof w === 'string' ? w : `${w.title ? `${w.title}: ` : ''}${w.message || ''}${w.suggestion ? ` (${w.suggestion})` : ''}`;
      if (msg.trim()) {
        content.push({ text: `• ${msg.trim()}`, style: 'warningText', margin: [4, 0, 0, 3] });
      }
    });
  }

  const exportedAt = new Date().toLocaleString('vi-VN', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  });

  return {
    pageSize: 'A4',
    pageMargins: [34, 34, 34, 42],
    defaultStyle: {
      font: 'Roboto',
      fontSize: 9.5,
      color: '#1F2F24',
      lineHeight: 1.3
    },
    info: {
      title: `TripWise - ${title}`,
      author: 'TripWise',
      subject: `Lịch trình du lịch ${destination}`,
      creator: 'TripWise Frontend PDF Exporter'
    },
    footer: (currentPage, pageCount) => ({
      margin: [34, 10, 34, 0],
      columns: [
        { text: `TripWise · Xuất lúc ${exportedAt}`, fontSize: 8, color: '#5F7163' },
        { text: `Trang ${currentPage} / ${pageCount}`, fontSize: 8, color: '#1E3F20', bold: true, alignment: 'right' }
      ]
    }),
    content,
    styles: {
      brandKicker: { fontSize: 8, bold: true, color: '#A7E8C2', letterSpacing: 0.6 },
      docTitle: { fontSize: 18, bold: true, color: '#FFFFFF', lineHeight: 1.18 },
      docSubtitle: { fontSize: 9.5, color: '#E8F4EC' },
      docStatus: { fontSize: 8.5, bold: true, color: '#FDE68A' },
      sectionHeading: { fontSize: 11.5, bold: true, color: '#1E3F20', margin: [0, 4, 0, 6] },
      dayHeading: { fontSize: 10.5, bold: true, color: '#0B8457' },
      metaLabel: { fontSize: 9, bold: true, color: '#475D4B' },
      metaValue: { fontSize: 9.2, color: '#1E3F20' },
      tableHeader: { fontSize: 8.8, bold: true, color: '#FFFFFF' },
      tableCell: { fontSize: 8.8, color: '#1F2F24' },
      placeTitle: { fontSize: 9.4, bold: true, color: '#1E3F20' },
      placeAddress: { fontSize: 8.2, color: '#5A6D5E' },
      placeNote: { fontSize: 8.2, italics: true, color: '#2F5E41' },
      placeMeta: { fontSize: 7.8, color: '#64748B' },
      kpiLabel: { fontSize: 8, color: '#566A5A' },
      kpiValue: { fontSize: 11, bold: true, color: '#1E3F20', margin: [0, 2, 0, 0] },
      mutedText: { fontSize: 9, italics: true, color: '#64748B' },
      warningText: { fontSize: 8.8, color: '#92400E' }
    }
  };
}

/**
 * Ưu tiên 2: Tạo Blob PDF A4 tiếng Việt trực tiếp trên trình duyệt / WebView bằng pdfmake
 */
export async function generateClientTripPdf(trip, extra = {}) {
  const pdfMake = await getPdfMakeInstance();
  const docDefinition = buildTripPdfDocDefinition(trip, extra);
  const pdfDoc = pdfMake.createPdf(docDefinition);

  // pdfmake 0.3.x trả về Promise<Blob>; hỗ trợ luôn callback cho tương thích ngược
  const maybePromise = pdfDoc.getBlob();
  if (maybePromise && typeof maybePromise.then === 'function') {
    return await maybePromise;
  }
  return await new Promise((resolve, reject) => {
    try {
      pdfDoc.getBlob((blob) => resolve(blob));
    } catch (err) {
      reject(err);
    }
  });
}

/**
 * Luồng Dual-Mode Export PDF hoàn chỉnh:
 * 1. Nạp chuyến đi hiện tại, thành viên nhóm & chi tiêu thực tế.
 * 2. Thử Backend API (khi USE_MOCK_API = false) -> Fallback tự động sang Client PDF generator.
 * 3. Tải xuống (Web) hoặc lưu/chia sẻ native (Capacitor Android).
 */
export async function exportCurrentTripToPdf({ trip: providedTrip = null, skipDownload = false } = {}) {
  const params = typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null;
  const queryTripId = params ? params.get('trip_id') || '' : '';

  let trip = providedTrip;
  if (!trip) {
    const res = await tripsService.getActiveTripOrById(queryTripId);
    trip = res?.trip || null;
  }

  if (!trip || !Array.isArray(trip.days) || trip.days.length === 0) {
    throw new Error('Chưa có lịch trình chuyến đi để xuất PDF.');
  }

  const filename = buildTripPdfFilename(trip);
  let source = 'client';
  let blob = await tryFetchBackendPdf(trip.trip_id);

  if (blob) {
    source = 'backend';
  } else {
    let members = [];
    let expensesSummary = null;
    try {
      members = groupService.getTripMembers(trip.trip_id) || [];
    } catch {
      members = trip.members || [];
    }
    try {
      expensesSummary = await expensesService.fetchTripExpenses(trip.trip_id);
    } catch {
      expensesSummary = null;
    }

    blob = await generateClientTripPdf(trip, { members, expensesSummary });
    source = 'client';
  }

  if (!(await isValidPdfBlob(blob))) {
    throw new Error('Không thể khởi tạo tệp PDF hợp lệ. Vui lòng thử lại.');
  }

  let delivery = { method: 'blob', success: true, filename, size: blob.size };
  if (!skipDownload) {
    delivery = await shareOrDownloadPdf(blob, filename, {
      title: `Lịch trình ${trip.title || 'TripWise'}`,
      text: `Lịch trình du lịch ${trip.title || ''} (${trip.destination || ''}) xuất từ TripWise.`
    });
  }

  const result = {
    source,
    filename,
    size: blob.size,
    method: delivery.method,
    success: delivery.success,
    blob
  };

  if (typeof window !== 'undefined') {
    window.__TRIPWISE_LAST_EXPORT__ = {
      source,
      filename,
      size: blob.size,
      method: delivery.method,
      success: delivery.success,
      tripId: trip.trip_id,
      timestamp: Date.now()
    };
  }

  return result;
}

function initExportPdfFeature() {
  const btnExport = document.getElementById('btnExportPdf');
  if (!btnExport) return;

  let isExporting = false;

  btnExport.addEventListener('click', async () => {
    if (isExporting) return;
    isExporting = true;
    setButtonLoading(btnExport, true, 'Đang xuất...');
    showToast('Đang khởi tạo file PDF lịch trình...', 'info', 2500);

    try {
      const result = await exportCurrentTripToPdf();
      if (result.success) {
        const suffix = result.method === 'capacitor-share' ? ' và mở hộp thoại chia sẻ!' : ' thành công!';
        showToast(`Đã xuất file PDF${suffix}`, 'success', 3500);
      } else {
        showToast('Đã hủy chia sẻ tệp PDF.', 'info', 2500);
      }
    } catch (err) {
      console.error('[export.js] Lỗi xuất PDF:', err);
      showToast(err?.message || 'Không thể xuất file PDF lúc này. Vui lòng thử lại.', 'error', 4000);
    } finally {
      isExporting = false;
      setButtonLoading(btnExport, false);
    }
  });

  if (typeof window !== 'undefined') {
    window.__TRIPWISE_EXPORT__ = {
      exportCurrentTripToPdf,
      generateClientTripPdf,
      buildTripPdfFilename,
      buildTripPdfDocDefinition
    };
  }
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initExportPdfFeature);
  } else {
    initExportPdfFeature();
  }
}
