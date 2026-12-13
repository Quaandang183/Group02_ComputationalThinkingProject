"""Shared JSON contracts for TripWise place search, planning and trip APIs.

Schema validation is structural. Database ownership, verified place metadata,
weather, travel time and budget feasibility remain service/route responsibilities.
"""
from collections.abc import Collection
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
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
    """One non-empty itinerary day in chronological order."""

    day_number: DayNumber
    stops: list[DraftStop] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_stop_order(self) -> "DraftDay":
        """Reject overlapping or out-of-order stops."""
        if any(a.end_time > b.start_time for a, b in zip(self.stops, self.stops[1:])):
            raise ValueError("Stops must be chronological and must not overlap")
        return self


def _validate_day_numbers(days: list[DraftDay]) -> list[DraftDay]:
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
) -> PlanningResponse:
    """Validate a model response against the request's dates and candidates."""
    if not 1 <= expected_days <= MAX_TRIP_DAYS:
        raise ValueError("Expected days must be between 1 and 30")
    response = PlanningResponse.model_validate_json(raw_json)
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

    @model_validator(mode="after")
    def dates(self) -> "CreateTripRequest":
        if not 0 <= (self.end_date - self.start_date).days < MAX_TRIP_DAYS:
            raise ValueError("Chuyến đi phải từ 1 đến 30 ngày")
        return self


class GenerateTripRequest(RequestModel):
    notes: Note = ""
    party_size: PartySize = 1


class PlanSubmission(RequestModel):
    days: list[DraftDay] = Field(min_length=1, max_length=MAX_TRIP_DAYS)
    party_size: PartySize = 1

    def as_plan(self) -> PlanDraft:
        return PlanDraft.model_validate({"days": [d.model_dump() for d in self.days]})

    @model_validator(mode="after")
    def validate_plan(self) -> "PlanSubmission":
        self.as_plan()
        return self


class ReplanFeedbackRequest(RequestModel):
    plan: PlanSubmission
    day_number: int = Field(ge=1, le=MAX_TRIP_DAYS, strict=True)
    stop_index: int = Field(ge=0, strict=True)
    rejected_place_id: PlaceId
    feedback_reason: Reason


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
    items: list[FrontendItem] = Field(min_length=1, max_length=100)


class ManualEdit(RequestModel):
    days: list[FrontendDay] = Field(min_length=1, max_length=MAX_TRIP_DAYS)

    def as_plan(self) -> PlanDraft:
        return PlanDraft.model_validate({
            "days": [
                {
                    "day_number": day.day_number,
                    "stops": [
                        item.model_dump(exclude={"item_id"}) for item in day.items
                    ],
                }
                for day in self.days
            ]
        })

    @model_validator(mode="after")
    def validate_plan(self) -> "ManualEdit":
        self.as_plan()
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


class EmptyApply(RequestModel):
    """An empty object applies a previously persisted draft."""
