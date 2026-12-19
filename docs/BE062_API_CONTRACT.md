# TripWise Backend — BE06.2 API Contract (Selective AI Planning, Recommendation & Replanning Integration)

- **Branch:** `Backend`
- **Base commit:** `bb7aba2`
- **AI reference:** `origin/ai` (`8c00bfa`, PR #37)
- **Scope:** Selective AI planning integration, real remaining activity budget, logistics-aware generation/regeneration, budget/cluster-aware recommendation, combined feasibility validation, weather/replanning safeguards, and strict OCC (`expected_revision`).

---

## 1. Backward Compatibility & Request Schema Additions

The new revision fields accept positive JSON integers, null, or omission. Booleans, floats and numeric strings are rejected. GenerateTripRequest and EmptyApply preserve omitted keys in both Python and JSON serialization. The following **optional** fields were added to strengthen optimistic concurrency control (OCC):

| Endpoint | Schema | New Optional Field | Behavior when Stale |
| :--- | :--- | :--- | :--- |
| `POST /api/v1/trips/{trip_id}/generate` | `GenerateTripRequest` | `expected_revision: int \| None` (`>= 1`) | HTTP `409` with `error.code = "CONCURRENT_MODIFICATION"` |
| `POST /api/v1/trips/{trip_id}/apply` | `EmptyApply` / `PlanSubmission` | `expected_revision: int \| None` (`>= 1`) | HTTP `409` with `error.code = "CONCURRENT_MODIFICATION"` |
| `PUT /api/v1/trips/{trip_id}/manual-edit` | `ManualEdit` / `PlanSubmission` | `expected_revision: int \| None` (`>= 1`) | HTTP `409` with `error.code = "CONCURRENT_MODIFICATION"` |
| `POST /api/v1/trips/{trip_id}/resolve-conflict` | `ResolveConflictRequest` | `expected_revision: int \| None` (now enforced on **both** `accept_alternative=true` and `accept_alternative=false`) | HTTP `409` with `error.code = "CONCURRENT_MODIFICATION"` |

---

## 2. Generate & Regenerate Behavior (`POST /api/v1/trips/generate`, `POST /api/v1/trips/{trip_id}/generate`, `POST /api/v1/trips/{trip_id}/replan-feedback`)

### 2.1 Real Remaining Activity Budget (`activity_budget_vnd`)

Before calling Gemini, Backend computes real remaining budget via `compute_activity_budget_context()` (reusing `compute_trip_budget_summary()` — no duplicate budget engine) and serializes both `remaining_budget_for_activities_vnd` and structured `activity_budget_vnd` into the Gemini payload:

```json
{
  "currency": "VND",
  "total_trip_budget_vnd": 6000000.0,
  "transport_min_vnd": 2320000.0,
  "transport_max_vnd": 2800000.0,
  "accommodation_min_vnd": 600000.0,
  "accommodation_max_vnd": 1300000.0,
  "logistics_min_vnd": 2920000.0,
  "logistics_max_vnd": 4100000.0,
  "logistics_cost_status": "RANGE",
  "lower_bound_operator": null,
  "has_unknown_logistics_costs": false,
  "has_lower_bound_logistics_costs": false,
  "remaining_min_vnd": 1900000.0,
  "remaining_max_vnd": 3080000.0,
  "logistics_exceeds_budget": false,
  "shortfall_min_vnd": 0.0,
  "within_budget_certain": true,
  "scope_note": "Ngân sách hoạt động còn lại dành cho ăn uống, vé tham quan và trải nghiệm; phương tiện và lưu trú đã được tính riêng ở logistics_summary và không được trừ hai lần."
}
```

Rules enforced by Backend:
- **`EXACT`**: `remaining_min_vnd == remaining_max_vnd == max(0, total_budget - logistics_exact)`.
- **`RANGE`**: `remaining_min_vnd = max(0, total_budget - logistics_max)` and `remaining_max_vnd = max(0, total_budget - logistics_min)`.
- **`LOWER_BOUND`**: preserves `lower_bound_operator` (`">"` or `">="`). Upper logistics cost is `null`, so `remaining_min_vnd = null` (unless already exceeded) and `within_budget_certain` is NEVER `true` (`false` if strictly exceeded, else `null`).
- **`UNKNOWN` / `INSUFFICIENT_DATA`**: unknown costs are NEVER treated as `0 VND`; `has_unknown_logistics_costs = true`, `logistics_max_vnd = null`, `remaining_min_vnd = null`, `within_budget_certain = null` (or `false` if known minimum already exceeds budget).
- **`total_budget == 0` or `logistics_exceeds_budget == true`**: `remaining_min_vnd = 0.0`, `remaining_max_vnd = 0.0`, `shortfall_min_vnd = max(0, logistics_min - total_budget)`, `within_budget_certain = false`.

### 2.2 Sanitized `logistics_summary` Sent to Gemini

`planning_service.generate_plan()` forwards an allowlist-sanitized `logistics_summary` (excluding `CANCELLED` legs/stays and dropping dedicated notes, phone/email and `booking_reference` fields. The allowlist does not redact text embedded in names or addresses):
- `transportation[]`: `direction`, `transport_mode`, `provider_name`, `departure_location`, `arrival_location`, `meeting_location`, `meeting_at`, `departure_at`, `arrival_at`, `passenger_count`, `booking_status`, `selection_state`, `cost_status`.
- `accommodations[]`: `place_id`, `name`, `accommodation_type`, `address`, `checkin_at`, `checkout_at`, `nights`, `room_count`, `unit_count`, `guest_count`, `latitude`, `longitude`, `booking_status`, `selection_state`, `cost_status`.
- Active accommodation coordinates are passed as `location_anchor` for geographic proximity ranking in `shortlist_plan_places()`.
- DB `RouteCluster` membership (verified place IDs only, generic across cities) is propagated as candidate `route_cluster`.

### 2.3 Hard Validation on AI Draft & Zero Partial Writes

Before any DB write occurs on `POST /api/v1/trips/generate`, `POST /api/v1/trips/{trip_id}/generate`, or `POST /api/v1/trips/{trip_id}/replan-feedback` (`FrontendFeedback`):
1. `planning_service.generate_plan()` rejects (HTTP `502`, no retry):
   - Malformed JSON, missing required fields, wrong day count.
   - Unknown/excluded/missing-required `place_id` or duplicate non-repeatable `place_id`.
   - Stops placed on `transport_only_days` or outside `activity_windows`.
   - Stops outside known weekly opening hours (`opening_hours_fit(..., visit_date=...) is False`).
   - Activities whose guaranteed minimum cost (excluding `managed_accommodation_place_ids` to prevent double-counting) exceeds `remaining_max_vnd` (or `total_budget_vnd`).
2. Gemini 2.5 uses provider defaults for thinking. Gemini 3 requests use `thinkingLevel=LOW`. `planning_service.generate_plan()` handles provider transport/timeout errors with at most **1 bounded retry** within a 30s deadline (never infinite retry), raising HTTP `503` (timeout/unavailable) or `429` (rate limit).
3. `_check_plan_snapshot()` runs `check_plan_feasibility()` with combined logistics + activity budget (no double-counting managed stays) and verified routing travel-time checks. Hard violations (e.g., insufficient verified travel time between consecutive stops, overlap, closed place, fixed-event conflict) return HTTP `422` (`issues` in error details) and roll back — **never persisting broken itineraries**.
4. When pre-existing logistics alone exceed `total_budget` (`logistics_exceeds_budget = true`):
   - Paid AI stops are rejected (`502`).
   - Only stops with confirmed zero activity cost (including already accounted managed stays) may save a `DRAFT` with `budget_summary.within_budget_certain = false` and explicit deficit warnings; `POST /api/v1/trips/{trip_id}/apply` still enforces full feasibility and blocks activation (`409`).
5. `transport_only_days` remain fully supported with `stops = []`. All-transport-only trips skip Gemini and return valid empty stops (or `422` if `required_place_ids` are supplied).

---

## 3. Replanning & Smart Notice Behavior

### 3.1 Read-Only Preview (`POST /api/v1/trips/{trip_id}/replan-feedback` with `ReplanFeedbackRequest`)
- An optional nested `plan.expected_revision` that differs from the current revision returns HTTP 409 `CONCURRENT_MODIFICATION`. Protection for completed or checked-in stops uses the stored day and place ID even if the preview reordered the stops.
- Strictly read-only (never modifies itinerary, revision, logistics, checklist, or ledger).
- Rejects proposing a replacement for a stop already `COMPLETED`, `IN_PROGRESS`, `SKIPPED`, or checked-in (HTTP `409`).
- Evaluates candidates using combined logistics + activity budget, weekly opening hours on `visit_date`, GPS validity, and indoor-only constraint for rain.
- Excludes transit (`bus`/`flight`/`train`) and non-lodging-target lodging (`homestay`/`hotel`) candidates from sightseeing replacement.
- Returns `{"status": "no_replacement", "message": "Không có phương án thay thế khả thi"}` when no verified candidate exists.

### 3.2 Smart Notice Refresh & Resolution (`POST /api/v1/trips/{trip_id}/notices/refresh`, `POST /api/v1/trips/{trip_id}/resolve-conflict`)
- Weather provider failures (`HTTPException`, `ValueError`, `httpx.HTTPError`, `TimeoutError`) yield `available = false` (`weather_days_available = 0`) and **never** emit fabricated weather alerts.
- `resolve-conflict` requires explicit user confirmation (`accept_alternative=true`), enforces `expected_revision` (HTTP `409 CONCURRENT_MODIFICATION`), verifies combined budget + opening hours + schedule constraints, updates only the affected stop, and preserves `CONFIRMED` bookings, custom checklist items, expenses, and settlements.

---

## 4. Error Codes Reference

| HTTP Status | `error.code` | Meaning |
| :--- | :--- | :--- |
| `409` | `CONCURRENT_MODIFICATION` | Stale `expected_revision` or concurrent trip/itinerary modification during generate/apply/manual-edit/resolve-conflict |
| `409` | `HTTP_409` | Infeasible plan on `apply`/`manual-edit`, or attempting to replan a `COMPLETED`/checked-in stop |
| `422` | `TRIP_TOO_SHORT` | Trip duration too short for intercity roundtrip logistics |
| `422` | `LOGISTICS_TIME_CONFLICT` / `CONFIRMED_BOOKING_TIME_CONFLICT` | Fixed logistics/booking timing conflict |
| `422` | `HTTP_422` | Invalid request/windows, `no_plan`, or AI draft failed hard feasibility validation (e.g., insufficient verified travel time) |
| `429` | `HTTP_429` | AI endpoint rate limit or Gemini upstream 429 |
| `502` | `HTTP_502` | Gemini returned malformed JSON, fake/duplicate/excluded/closed/out-of-window/over-budget draft |
| `503` | `HTTP_503` | Gemini timeout, connection failure, or missing `GEMINI_API_KEY` |
