/**
 * // Đường dẫn: frontend/src/js/features/auth/travel-style-prefs.js
 * TripWise - Shared Travel Style Preferences Constants & Normalization Helper
 * Dùng chung giữa my_style.html và popup "Gu du lịch của tôi" trong profile.html.
 */

export const TRAVEL_STYLE_OPTIONS = [
  'Thiên nhiên',
  'Ẩm thực địa phương',
  'Văn hóa & Di sản',
  'Nghỉ dưỡng & Cà phê',
  'Chụp ảnh / Sống ảo',
  'Khám phá mới lạ'
];

export const PACE_OPTIONS = [
  { key: 'relaxed', label: 'Thong thả' },
  { key: 'moderate', label: 'Cân bằng' },
  { key: 'packed', label: 'Dày đặc' }
];

export const DAILY_BUDGET_OPTIONS = [
  { key: 'budget', label: 'Tiết kiệm' },
  { key: 'mid_range', label: '1 – 2 triệu' },
  { key: 'luxury', label: 'Thoải mái' }
];

const LEGACY_STYLE_ALIASES = new Map([
  ['thiên nhiên', 'Thiên nhiên'],
  ['ẩm thực địa phương', 'Ẩm thực địa phương'],
  ['ẩm thực bản địa', 'Ẩm thực địa phương'],
  ['văn hóa & di sản', 'Văn hóa & Di sản'],
  ['văn hóa', 'Văn hóa & Di sản'],
  ['nghỉ dưỡng & cà phê', 'Nghỉ dưỡng & Cà phê'],
  ['cà phê chill', 'Nghỉ dưỡng & Cà phê'],
  ['chụp ảnh / sống ảo', 'Chụp ảnh / Sống ảo'],
  ['khám phá mới lạ', 'Khám phá mới lạ'],
  ['khám phá mạo hiểm', 'Khám phá mới lạ']
]);

const PACE_ALIASES = new Map([
  ['relaxed', 'relaxed'],
  ['thong thả', 'relaxed'],
  ['moderate', 'moderate'],
  ['balanced', 'moderate'],
  ['cân bằng', 'moderate'],
  ['packed', 'packed'],
  ['dày đặc', 'packed']
]);

const BUDGET_ALIASES = new Map([
  ['budget', 'budget'],
  ['tiết kiệm', 'budget'],
  ['tiet kiem', 'budget'],
  ['mid_range', 'mid_range'],
  ['trung bình', 'mid_range'],
  ['trung binh', 'mid_range'],
  ['1 – 2 triệu', 'mid_range'],
  ['1 - 2 triệu', 'mid_range'],
  ['luxury', 'luxury'],
  ['thoải mái', 'luxury'],
  ['thoai mai', 'luxury']
]);

const BUDGET_LEVEL_TO_BACKEND = {
  budget: 'Tiết kiệm',
  mid_range: 'Trung bình',
  luxury: 'Thoải mái'
};

export function mapDailyBudgetToBudgetLevel(rawBudget) {
  const norm = BUDGET_ALIASES.get(String(rawBudget || '').trim().toLowerCase()) || 'mid_range';
  return BUDGET_LEVEL_TO_BACKEND[norm] || 'Trung bình';
}

export function normalizeTravelStyleTag(raw) {
  const clean = String(raw || '').replace(/^✓\s*/, '').trim();
  if (!clean) return '';
  return LEGACY_STYLE_ALIASES.get(clean.toLowerCase()) || clean;
}

export function normalizeUserPreferences(rawPrefs = {}) {
  const prefs = rawPrefs && typeof rawPrefs === 'object' ? rawPrefs : {};
  const rawStyles = Array.isArray(prefs.travel_styles)
    ? prefs.travel_styles
    : Array.isArray(prefs.interests)
      ? prefs.interests
      : [];

  const seen = new Set();
  const travelStyles = [];
  rawStyles.forEach((item) => {
    const mapped = normalizeTravelStyleTag(item);
    if (mapped && !seen.has(mapped.toLowerCase())) {
      seen.add(mapped.toLowerCase());
      travelStyles.push(mapped);
    }
  });

  const rawPace = String(prefs.pace || '').trim().toLowerCase();
  const pace = PACE_ALIASES.get(rawPace) || 'moderate';

  const rawBudget = String(prefs.daily_budget || prefs.budget_tier || prefs.budget_level || '').trim().toLowerCase();
  const dailyBudget = BUDGET_ALIASES.get(rawBudget) || 'mid_range';

  return {
    ...prefs,
    travel_styles: travelStyles,
    interests: [...travelStyles],
    pace,
    daily_budget: dailyBudget,
    budget_tier: dailyBudget,
    budget_level: mapDailyBudgetToBudgetLevel(dailyBudget)
  };
}

export function buildPreferencesPatch(existingPrefs = {}, { travel_styles, pace, daily_budget } = {}) {
  const base = existingPrefs && typeof existingPrefs === 'object' ? existingPrefs : {};
  const cleanStyles = Array.isArray(travel_styles)
    ? travel_styles.map((s) => normalizeTravelStyleTag(s)).filter(Boolean)
    : [];
  const cleanPace = PACE_ALIASES.get(String(pace || '').trim().toLowerCase()) || 'moderate';
  const cleanBudget = BUDGET_ALIASES.get(String(daily_budget || '').trim().toLowerCase()) || 'mid_range';

  return {
    ...base,
    travel_styles: cleanStyles,
    interests: [...cleanStyles],
    pace: cleanPace,
    daily_budget: cleanBudget,
    budget_tier: cleanBudget,
    budget_level: mapDailyBudgetToBudgetLevel(cleanBudget)
  };
}
