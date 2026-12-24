"""Shared JSON contracts for TripWise place search, planning and trip APIs.

Schema validation is structural. Database ownership, verified place metadata,
weather, travel time and budget feasibility remain service/route responsibilities.
"""
from collections.abc import Collection, Mapping
from datetime import date, datetime
from decimal import Decimal
import math
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_serializer,
    model_validator,
)

# Limits aligned with Place ORM, existing tool contracts and trip_routes.py.
MAX_PLACE_RESULTS = 20
MAX_TRIP_DAYS = 30
MAX_PARTY_SIZE = 30

PlaceId = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^\S+$")
]
ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
]
PlaceCity = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]
# The seed catalog has multilingual and compound categories, not a fixed enum.
PlaceCategory = PlaceCity
Reason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]
Clock = Annotated[
    str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
]
EndClock = Annotated[
    str, StringConstraints(pattern=r"^(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00)$")
]
FixedEventType = Literal[
    "MEETING",
    "OUTBOUND_TRANSPORT",
    "RETURN_TRANSPORT",
    "TRANSFER",
    "LUGGAGE_DROP",
    "HOTEL_CHECKIN",
    "HOTEL_CHECKOUT",
    "PERSONAL_BLOCK",
]
TransportDirection = Literal["OUTBOUND", "RETURN"]
TransportMode = Literal["BUS", "FLIGHT", "TRAIN", "PRIVATE_CAR", "MOTORBIKE", "OTHER", "UNDECIDED"]
AccommodationType = Literal["HOTEL", "HOMESTAY", "HOSTEL", "RESORT", "VILLA", "BUNGALOW", "OTHER"]
BookingStatus = Literal["UNKNOWN", "NOT_BOOKED", "PENDING", "CONFIRMED", "CANCELLED", "NOT_REQUIRED"]
SelectionState = Literal["SUGGESTED", "USER_SELECTED", "USER_CONFIRMED"]
DataSource = Literal["CATALOG", "USER_PROVIDED", "USER_CONFIRMED", "AI_SUGGESTED", "ESTIMATED", "UNKNOWN"]
VerificationStatus = Literal["VERIFIED", "UNVERIFIED", "USER_CONFIRMED", "ESTIMATED", "UNKNOWN"]
PlanNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
DayNumber = Annotated[int, Field(ge=1, le=MAX_TRIP_DAYS)]
PartySize = Annotated[int, Field(ge=1, le=MAX_PARTY_SIZE, strict=True)]


class StrictModel(BaseModel):
    """Reject unexpected fields and coercion at the AI/tool boundary."""

    model_config = ConfigDict(extra="forbid", strict=True)


class APIModel(BaseModel):
    """Reject unknown request fields; strictness is set per field."""

    model_config = ConfigDict(extra="forbid")


# 1. Place recommendation -----------------------------------------------------
class PlaceSearchRequest(StrictModel):
    """Search arguments shared with the AI tool dispatcher."""

    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]
    city: PlaceCity
    category: PlaceCategory | None = None
    preferences: list[ShortText] = Field(max_length=MAX_PLACE_RESULTS)
    limit: int = Field(ge=1, le=MAX_PLACE_RESULTS)


class PlaceSuggestion(StrictModel):
    """A suggestion referring to an existing backend Place.id."""

    id: PlaceId = Field(description="Exact value of Place.id from the backend candidates")
    name: ShortText
    category: PlaceCategory | None
    reason: Reason


class PlaceSearchResponse(StrictModel):
    """A bounded list of unique suggestions; an empty list is valid."""

    places: list[PlaceSuggestion] = Field(max_length=MAX_PLACE_RESULTS)

    @field_validator("places")
    @classmethod
    def reject_duplicate_ids(cls, places: list[PlaceSuggestion]) -> list[PlaceSuggestion]:
        """Reject repeated identifiers in one response."""
        if len({place.id for place in places}) != len(places):
            raise ValueError("Place IDs must be unique")
        return places


def validate_place_response(
    raw_json: str, request: PlaceSearchRequest, allowed_place_ids: Collection[str]
) -> PlaceSearchResponse:
    """Reject invalid JSON, excess results and IDs outside the candidate set."""
    response = PlaceSearchResponse.model_validate_json(raw_json)
    if len(response.places) > request.limit:
        raise ValueError("The number of places exceeds the request limit")
    allowed_ids = set(allowed_place_ids)
    if any(place.id not in allowed_ids for place in response.places):
        raise ValueError("The response contains an ID outside the backend candidates")
    return response


# 2. AI planning -------------------------------------------------------------
class DraftModel(StrictModel):
    """Preserve the existing strict, frozen draft model configuration."""

    model_config = ConfigDict(frozen=True)


class DraftStop(DraftModel):
    """One stop in local HH:MM time; overnight stays are not time blocks."""

    place_id: PlaceId
    start_time: Clock
    end_time: Clock
    ai_reason: Reason

    @model_validator(mode="after")
    def validate_time_order(self) -> "DraftStop":
        """Require positive duration within the same day."""
        if self.start_time >= self.end_time:
            raise ValueError("A stop must end after it starts on the same day")
        return self


class DraftDay(DraftModel):
    """One itinerary day in chronological order; empty stops require Backend transport_only_days context."""

    day_number: DayNumber
    stops: list[DraftStop]

    @model_validator(mode="after")
    def validate_stop_order(self, info: ValidationInfo) -> "DraftDay":
        """Reject empty sightseeing days, stops on transport-only days, and overlapping stops."""
        ctx = info.context if isinstance(info.context, Mapping) else {}
        transport_only = ctx.get("transport_only_days")
        if not self.stops:
            if transport_only is None or self.day_number not in transport_only:
                raise ValueError("A sightseeing day must contain at least one stop")
        elif transport_only is not None and self.day_number in transport_only:
            raise ValueError("A transport-only day cannot contain sightseeing stops")
        if any(a.end_time > b.start_time for a, b in zip(self.stops, self.stops[1:])):
            raise ValueError("Stops must be chronological and must not overlap")
        return self


def _validate_day_numbers(days: list) -> list:
    """Require consecutive 1-based day numbers in both AI and API payloads."""
    if any(day.day_number != index for index, day in enumerate(days, start=1)):
        raise ValueError("Day numbers must be consecutive and start at 1")
    return days


class PlanDraft(DraftModel):
    """Draft itinerary; bounds match the backend's supported trip duration."""

    days: list[DraftDay] = Field(min_length=1, max_length=MAX_TRIP_DAYS)

    @model_validator(mode="after")
    def validate_day_order(self) -> "PlanDraft":
        """Validate numbering without creating temporary lists."""
        _validate_day_numbers(self.days)
        return self


class NoPlan(DraftModel):
    """Explain why no draft can be generated from the available evidence."""

    reason: Reason


class PlanningResponse(DraftModel):
    """Preserve the Gemini JSON shape, including required nullable fields."""

    status: Literal["draft", "no_plan"]
    plan: PlanDraft | None
    failure: NoPlan | None

    @model_validator(mode="after")
    def validate_status(self) -> "PlanningResponse":
        """Exactly one of plan and failure must match the selected status."""
        if self.status == "draft" and self.plan is not None and self.failure is None:
            return self
        if self.status == "no_plan" and self.failure is not None and self.plan is None:
            return self
        raise ValueError("Status does not match plan and failure")


def validate_planning_response(
    raw_json: str,
    *,
    allowed_place_ids: Collection[str],
    expected_days: int,
    required_place_ids: Collection[str] = (),
    excluded_place_ids: Collection[str] = (),
    transport_only_days: Collection[int] | None = None,
) -> PlanningResponse:
    """Validate a model response against the request's dates, candidates and schedule context."""
    if not 1 <= expected_days <= MAX_TRIP_DAYS:
        raise ValueError("Expected days must be between 1 and 30")
    validation_context: dict[str, set[int]] | None = None
    if transport_only_days is not None:
        normalized_transport: set[int] = set()
        for day_num in transport_only_days:
            if type(day_num) is not int or not 1 <= day_num <= expected_days:
                raise ValueError("Invalid transport-only day")
            normalized_transport.add(day_num)
        validation_context = {"transport_only_days": normalized_transport}
    response = PlanningResponse.model_validate_json(raw_json, context=validation_context)
    if response.plan is None:
        return response
    if len(response.plan.days) != expected_days:
        raise ValueError("Wrong number of itinerary days")
    ids = {stop.place_id for day in response.plan.days for stop in day.stops}
    if ids - set(allowed_place_ids) or ids.intersection(excluded_place_ids):
        raise ValueError("The plan contains a disallowed place")
    if set(required_place_ids) - ids:
        raise ValueError("The plan omits a required place")
    return response


# 3. Public API requests (Weeks 2, 3 and 4) ------------------------------------
# Reuse existing common types and retain the request shapes used by trip_routes.
Text = ShortText
Note = PlanNote
Id = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Amount = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2, allow_inf_nan=False)]
Share = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2, allow_inf_nan=False)]


class RequestModel(APIModel):
    """Common request configuration, compatible with the Week 3/4 API."""


class BudgetReservesInput(RequestModel):
    """Optional full-trip budget reserves for meals, local transport, and contingency (BE06.3 D-R3)."""

    meals_vnd: Share = Decimal("0.00")
    local_transport_vnd: Share = Decimal("0.00")
    contingency_vnd: Share = Decimal("0.00")
    meals_includes_itinerary_food: bool = Field(default=True, strict=True)

    @field_validator("meals_vnd", "local_transport_vnd", "contingency_vnd", mode="before")
    @classmethod
    def validate_reserve_amount(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Giá trị dự trù ngân sách không được là boolean")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Giá trị dự trù ngân sách phải là số hữu hạn")
        if isinstance(value, Decimal) and not value.is_finite():
            raise ValueError("Giá trị dự trù ngân sách phải là số hữu hạn")
        return value


class BudgetReservesUpdateRequest(RequestModel):
    """Owner-only update for trip budget reserves and/or total budget with OCC guard (BE06.3 D-R3)."""

    budget_reserves: BudgetReservesInput | None = None
    total_budget: Amount | None = None
    expected_revision: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def require_at_least_one_field(self) -> "BudgetReservesUpdateRequest":
        if "budget_reserves" not in self.model_fields_set and "total_budget" not in self.model_fields_set:
            raise ValueError("Cần cung cấp budget_reserves hoặc total_budget để cập nhật")
        return self


class FixedEventInput(RequestModel):
    """Fixed trip milestone (transport, meeting, check-in/out, personal block)."""

    event_id: Id
    event_type: FixedEventType
    title: ShortText
    start_at: datetime
    end_at: datetime
    location_name: ShortText | None = None
    notes: PlanNote = ""
    buffer_before_mins: int = Field(default=0, ge=0, le=240, strict=True)
    buffer_after_mins: int = Field(default=0, ge=0, le=240, strict=True)

    @model_validator(mode="after")
    def validate_bounds(self) -> "FixedEventInput":
        if self.start_at.tzinfo is None or self.start_at.utcoffset() is None:
            raise ValueError("start_at phải có múi giờ rõ ràng (ví dụ +07:00)")
        if self.end_at.tzinfo is None or self.end_at.utcoffset() is None:
            raise ValueError("end_at phải có múi giờ rõ ràng (ví dụ +07:00)")
        if self.start_at >= self.end_at:
            raise ValueError("start_at phải nhỏ hơn end_at")
        return self


class ActivityWindowInput(RequestModel):
    """Optional client-provided daytime sightseeing window; validated against Backend limits."""

    day_number: DayNumber
    start_time: Clock
    end_time: EndClock

    @model_validator(mode="after")
    def validate_order(self) -> "ActivityWindowInput":
        sh, sm = map(int, self.start_time.split(":"))
        start_m = sh * 60 + sm
        end_m = 1440 if self.end_time == "24:00" else int(self.end_time[:2]) * 60 + int(self.end_time[3:])
        if start_m >= end_m:
            raise ValueError("end_time phải lớn hơn start_time trong cùng ngày")
        return self


class TransportLegInput(RequestModel):
    """Outbound or return transport information (BE-03)."""

    transport_id: Id | None = None
    direction: TransportDirection
    transport_mode: TransportMode = "UNDECIDED"
    provider_name: ShortText | None = None
    service_name: ShortText | None = None
    departure_location: ShortText | None = None
    arrival_location: ShortText | None = None
    departure_latitude: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    departure_longitude: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    arrival_latitude: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    arrival_longitude: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    departure_at: datetime | None = None
    arrival_at: datetime | None = None
    meeting_location: ShortText | None = None
    meeting_at: datetime | None = None
    meeting_duration_mins: int = Field(default=30, ge=5, le=180, strict=True)
    buffer_before_mins: int = Field(default=0, ge=0, le=240, strict=True)
    buffer_after_mins: int = Field(default=0, ge=0, le=240, strict=True)
    passenger_count: int | None = Field(default=None, ge=1, le=100, strict=True)
    price_per_person: Share | None = None
    price_min_per_person: Share | None = None
    price_max_per_person: Share | None = None
    total_cost: Share | None = None
    currency: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10)] = "VND"
    booking_status: BookingStatus = "UNKNOWN"
    selection_state: SelectionState = "USER_SELECTED"
    data_source: DataSource = "USER_PROVIDED"
    verification_status: VerificationStatus = "UNVERIFIED"
    lookup_url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] | None = None
    checked_at: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = None
    source_name: ShortText | None = None
    meeting_time_source: Literal["SYSTEM_SUGGESTED", "USER_PROVIDED", "CARRIER_CONFIRMED"] | None = None
    notes: PlanNote = ""


class AccommodationInput(RequestModel):
    """Trip accommodation information (catalog or USER_PROVIDED, BE-03)."""

    accommodation_id: Id | None = None
    place_id: PlaceId | None = None
    accommodation_type: AccommodationType | None = None
    name: ShortText | None = None
    address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    longitude: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    checkin_at: datetime | None = None
    checkout_at: datetime | None = None
    luggage_drop_at: datetime | None = None
    checkin_duration_mins: int = Field(default=45, ge=10, le=180, strict=True)
    checkout_duration_mins: int = Field(default=45, ge=10, le=180, strict=True)
    room_count: int | None = Field(default=None, ge=1, le=50, strict=True)
    room_capacity: int | None = Field(default=None, ge=1, le=50, strict=True)
    unit_count: int | None = Field(default=None, ge=1, le=20, strict=True)
    pricing_mode: Literal["PER_ROOM_PER_NIGHT", "PER_WHOLE_UNIT_PER_NIGHT"] | None = None
    guest_count: int | None = Field(default=None, ge=1, le=100, strict=True)
    price_per_room_per_night: Share | None = None
    price_per_unit_per_night: Share | None = None
    price_min_per_night: Share | None = None
    price_max_per_night: Share | None = None
    nights: int | None = Field(default=None, ge=1, le=MAX_TRIP_DAYS, strict=True)
    total_cost: Share | None = None
    currency: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10)] = "VND"
    booking_status: BookingStatus = "UNKNOWN"
    selection_state: SelectionState = "USER_SELECTED"
    data_source: DataSource | None = None
    verification_status: VerificationStatus = "UNVERIFIED"
    notes: PlanNote = ""


class TripLogisticsUpdateRequest(RequestModel):
    """Owner-only update for trip transportation and accommodation logistics (BE-03)."""

    origin_city: PlaceCity | None = None
    transportation: list[TransportLegInput] = Field(default_factory=list, max_length=20)
    accommodations: list[AccommodationInput] = Field(default_factory=list, max_length=20)
    accommodation_required: bool | None = None
    budget_reserves: BudgetReservesInput | None = None
    expected_revision: int | None = Field(default=None, ge=1, strict=True)
    allow_schedule_conflicts: bool = False


class BookingStatusUpdateRequest(RequestModel):
    """Update booking status on a single logistics resource (BE-03)."""

    booking_status: BookingStatus
    expected_revision: int | None = Field(default=None, ge=1, strict=True)


class TripScheduleUpdateRequest(RequestModel):
    """Update Backend-owned schedule constraints (origin, fixed events, transport-only days)."""

    origin_city: PlaceCity | None = None
    transport_only_days: list[DayNumber] | None = None
    fixed_events: list[FixedEventInput] = Field(default_factory=list, max_length=100)
    activity_windows: list[ActivityWindowInput] | None = None
    expected_revision: int | None = Field(default=None, ge=1, strict=True)


class LogisticsPreferencesInput(RequestModel):
    """Minimal optional user preferences for automatic transport & accommodation recommendation (BE05.3)."""

    departure_point: ShortText | None = None
    preferred_transport_mode: TransportMode | None = None
    preferred_departure_time: Clock | None = None
    preferred_return_time: Clock | None = None
    preferred_accommodation_type: AccommodationType | None = None
    preferred_room_count: int | None = Field(default=None, ge=1, le=50, strict=True)
    preferred_room_capacity: int | None = Field(default=None, ge=1, le=50, strict=True)
    auto_recommend_transport: bool = True
    auto_recommend_accommodation: bool = True


class CreateTripRequest(RequestModel):
    destination: PlaceCity
    start_date: date
    end_date: date
    budget: Amount
    num_people: PartySize = 1
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    travel_style: list[Text] = Field(default_factory=list, max_length=20)
    preferences: list[Text] = Field(default_factory=list, max_length=20)
    notes: Note = ""
    origin_city: PlaceCity | None = None
    transport_only_days: list[DayNumber] | None = None
    fixed_events: list[FixedEventInput] = Field(default_factory=list, max_length=100)
    activity_windows: list[ActivityWindowInput] | None = None
    transportation: list[TransportLegInput] = Field(default_factory=list, max_length=20)
    accommodations: list[AccommodationInput] = Field(default_factory=list, max_length=20)
    accommodation_required: bool | None = None
    logistics_preferences: LogisticsPreferencesInput | None = None
    budget_reserves: BudgetReservesInput | None = None

    @model_validator(mode="after")
    def dates(self) -> "CreateTripRequest":
        if not 0 <= (self.end_date - self.start_date).days < MAX_TRIP_DAYS:
            raise ValueError("Chuyến đi phải từ 1 đến 30 ngày")
        merged_fixed = list(self.fixed_events)
        if self.transportation or self.accommodations:
            from .logistics_service import (
                build_logistics_fixed_events,
                merge_schedule_fixed_events,
                normalize_accommodations,
                normalize_transport_legs,
            )

            norm_t = normalize_transport_legs(
                self.transportation,
                start_date=self.start_date,
                end_date=self.end_date,
                default_party_size=self.num_people,
            )
            norm_a = normalize_accommodations(
                self.accommodations,
                start_date=self.start_date,
                end_date=self.end_date,
                default_party_size=self.num_people,
            )
            logi_events = build_logistics_fixed_events(
                norm_t, norm_a, start_date=self.start_date, end_date=self.end_date
            )
            merged_fixed = merge_schedule_fixed_events(
                [e.model_dump() for e in self.fixed_events], logi_events
            )
        if merged_fixed or self.transport_only_days is not None or self.activity_windows is not None:
            from .schedule_constraints import resolve_trip_schedule

            resolve_trip_schedule(
                start_date=self.start_date,
                end_date=self.end_date,
                origin_city=self.origin_city,
                fixed_events=merged_fixed,
                transport_only_days=self.transport_only_days,
                client_activity_windows=self.activity_windows,
            )
        return self


class _OptionalRevisionRequest(RequestModel):
    """Preserve legacy payloads in both Python and JSON serialization."""

    expected_revision: int | None = Field(default=None, ge=1, strict=True)

    @model_serializer(mode="wrap")
    def _serialize_revision(self, handler):
        data = handler(self)
        if "expected_revision" not in self.model_fields_set:
            data.pop("expected_revision", None)
        return data


class GenerateTripRequest(_OptionalRevisionRequest):
    notes: Note = ""
    party_size: PartySize = 1
    budget_reserves: BudgetReservesInput | None = None

    @model_serializer(mode="wrap")
    def _serialize_generate_request(self, handler):
        data = handler(self)
        if "expected_revision" not in self.model_fields_set:
            data.pop("expected_revision", None)
        if "budget_reserves" not in self.model_fields_set:
            data.pop("budget_reserves", None)
        return data


class SubmissionDay(RequestModel):
    """API day payload; empty stops are validated against Backend schedule context in route handlers."""

    day_number: DayNumber
    stops: list[DraftStop] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_stop_order(self) -> "SubmissionDay":
        if any(a.end_time > b.start_time for a, b in zip(self.stops, self.stops[1:])):
            raise ValueError("Stops must be chronological and must not overlap")
        return self


class PlanSubmission(RequestModel):
    days: list[SubmissionDay] = Field(min_length=1, max_length=MAX_TRIP_DAYS)
    party_size: PartySize = 1
    expected_revision: int | None = Field(default=None, ge=1, strict=True)

    def as_plan(self, *, transport_only_days: Collection[int] | None = None) -> PlanDraft:
        ctx = {"transport_only_days": set(transport_only_days)} if transport_only_days is not None else None
        return PlanDraft.model_validate({"days": [d.model_dump() for d in self.days]}, context=ctx)

    @model_validator(mode="after")
    def validate_plan(self) -> "PlanSubmission":
        _validate_day_numbers(self.days)
        return self


class ReplanFeedbackRequest(RequestModel):
    plan: PlanSubmission
    day_number: int = Field(ge=1, le=MAX_TRIP_DAYS, strict=True)
    stop_index: int = Field(ge=0, strict=True)
    rejected_place_id: PlaceId
    feedback_reason: Reason
    verify_place_id: PlaceId | None = None


class FrontendFeedback(RequestModel):
    selected_reasons: list[Text] = Field(default_factory=list, max_length=20)
    custom_feedback: Note = ""
    rejected_item_ids: list[Id] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def nonempty(self) -> "FrontendFeedback":
        if not (self.selected_reasons or self.custom_feedback or self.rejected_item_ids):
            raise ValueError("Cần phản hồi hoặc điểm muốn thay")
        if len(set(self.rejected_item_ids)) != len(self.rejected_item_ids):
            raise ValueError("Trùng item_id")
        return self


class FrontendItem(BaseModel):
    """Ignore display-only metadata; read trusted place information from the DB."""

    model_config = ConfigDict(extra="ignore")
    item_id: Id | None = None
    place_id: PlaceId
    start_time: Clock
    end_time: Clock
    ai_reason: Reason = "Điểm đến do người dùng chọn."


class FrontendDay(BaseModel):
    model_config = ConfigDict(extra="ignore")
    day_number: int = Field(ge=1, le=MAX_TRIP_DAYS, strict=True)
    items: list[FrontendItem] = Field(default_factory=list, max_length=100)


class ManualEdit(RequestModel):
    days: list[FrontendDay] = Field(min_length=1, max_length=MAX_TRIP_DAYS)
    expected_revision: int | None = Field(default=None, ge=1, strict=True)

    def as_plan(self, *, transport_only_days: Collection[int] | None = None) -> PlanDraft:
        ctx = {"transport_only_days": set(transport_only_days)} if transport_only_days is not None else None
        return PlanDraft.model_validate(
            {
                "days": [
                    {
                        "day_number": day.day_number,
                        "stops": [
                            item.model_dump(exclude={"item_id"}) for item in day.items
                        ],
                    }
                    for day in self.days
                ]
            },
            context=ctx,
        )

    @model_validator(mode="after")
    def validate_plan(self) -> "ManualEdit":
        _validate_day_numbers(self.days)
        for day in self.days:
            stops = [DraftStop.model_validate(item.model_dump(exclude={"item_id"})) for item in day.items]
            if any(a.end_time > b.start_time for a, b in zip(stops, stops[1:])):
                raise ValueError("Stops must be chronological and must not overlap")
        ids = [item.item_id for day in self.days for item in day.items if item.item_id]
        if len(set(ids)) != len(ids):
            raise ValueError("Trùng item_id")
        return self


class InviteRequest(RequestModel):
    expires_in_hours: int | None = Field(default=None, ge=1, le=720, strict=True)


class CheckinRequest(RequestModel):
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False, strict=True)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False, strict=True)
    accuracy_meters: float | None = Field(default=None, ge=0, allow_inf_nan=False, strict=True)


class ResolveConflictRequest(RequestModel):
    notification_id: int = Field(gt=0)
    item_id: Id | None = None
    accept_alternative: bool = True
    expected_revision: int | None = Field(default=None, ge=1, strict=True)


class CustomShare(RequestModel):
    user_id: Id
    amount: Share


class ExpenseRequest(RequestModel):
    title: Text
    amount: Amount
    payer_id: Id | None = None
    category: PlaceCategory | None = None
    itinerary_id: Id | None = None
    split_type: Literal["EQUAL", "CUSTOM"] = "EQUAL"
    participant_ids: list[Id] | None = Field(default=None, min_length=1, max_length=MAX_PARTY_SIZE)
    splits: list[CustomShare] | None = Field(default=None, min_length=1, max_length=MAX_PARTY_SIZE)

    @model_validator(mode="after")
    def valid_split(self) -> "ExpenseRequest":
        if self.split_type == "EQUAL" and self.splits is not None:
            raise ValueError("EQUAL không nhận splits")
        if self.split_type == "CUSTOM" and (not self.splits or self.participant_ids is not None):
            raise ValueError("CUSTOM yêu cầu splits, không dùng participant_ids")
        ids = self.participant_ids or [share.user_id for share in self.splits or []]
        if len(set(ids)) != len(ids):
            raise ValueError("Trùng thành viên chia tiền")
        return self


class EmptyApply(_OptionalRevisionRequest):
    """An empty object applies a previously persisted draft."""


class ChecklistItemInput(RequestModel):
    """Single checklist entry submitted by owner or member (BE04.5-01)."""

    checklist_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] = "Chuẩn bị"
    checked: bool = Field(..., strict=True)
    is_custom: bool | None = Field(default=None, strict=True)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)] | None = None


class ChecklistUpdateRequest(RequestModel):
    """Shared checklist update payload with optional expected_revision OCC guard (BE04.5-01)."""

    checklist: list[ChecklistItemInput] = Field(max_length=200)
    expected_revision: int | None = Field(default=None, ge=1, strict=True)


class SettlementConfirmRequest(RequestModel):
    """Debt settlement confirmation payload (BE04.5-05); Backend remains source of truth."""

    is_settled: Literal[True]
    amount: Amount | None = None
    from_user_id: Id | None = None
    to_user_id: Id | None = None
    expected_ledger_version: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = None
