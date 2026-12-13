"""
TRIPWISE - AI tool schemas and orchestration
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import Annotated, Any, Literal, Protocol, cast

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from app.modules.planning.json_schemas import PlaceId, PlaceSearchRequest, ShortText

Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]
ToolName = Literal["search_places", "get_weather", "get_route"]


class ToolArguments(BaseModel):
    """Reject unknown fields and invalid types."""

    model_config = ConfigDict(extra="forbid", strict=True)


class Coordinates(ToolArguments):
    """Latitude and longitude for a point."""

    latitude: Latitude
    longitude: Longitude


class PlaceCandidate(BaseModel):
    """Catalog place data using ORM field names."""

    model_config = ConfigDict(from_attributes=True, strict=True, extra="forbid")

    id: PlaceId
    name: ShortText
    city: str | None = None
    category: str | None = None
    address: str | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    open_time: str | None = None
    close_time: str | None = None
    tags: list[str] | None = None

    @classmethod
    def from_nearby_row(cls, row: Mapping[str, Any]) -> "PlaceCandidate":
        """Map nearby search results to ORM field names."""
        return cls(
            id=row["place_id"],
            name=row["name"],
            category=row.get("category"),
            address=row.get("address"),
            latitude=row.get("lat"),
            longitude=row.get("lng"),
        )


class PlaceToolOutput(ToolArguments):
    """Validated place search results."""

    places: list[PlaceCandidate] = Field(max_length=20)


class WeatherArgs(ToolArguments):
    """Forecast request for coordinates and a local date range."""

    location: Coordinates
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def validate_date_range(self) -> "WeatherArgs":
        """Require a chronological range of 1 to 16 days."""
        if not 0 <= (self.end_date - self.start_date).days < 16:
            raise ValueError("Weather dates must span 1–16 days in chronological order")
        return self


class RouteArgs(ToolArguments):
    """Request route distance and duration between two points."""

    origin: Coordinates
    destination: Coordinates
    mode: Literal["driving", "walking", "cycling"]


@dataclass(frozen=True)

class ToolSpec:
    """Tool description and input model."""

    description: str
    arguments: type[BaseModel]


TOOLS: dict[ToolName, ToolSpec] = {
    "search_places": ToolSpec(
        "Find places in the TripWise catalog by city, category and preferences. "
        "Preserve each backend Place.id as the result id.",
        PlaceSearchRequest,
    ),
    "get_weather": ToolSpec(
        "Get weather for known coordinates and specific YYYY-MM-DD dates. "
        "A forecast outside the provider's range is unavailable.",
        WeatherArgs,
    ),
    "get_route": ToolSpec(
        "Get route distance and travel time. Treat verified=false as an estimate.",
        RouteArgs,
    ),
}


def tool_schemas() -> list[dict[str, Any]]:
    """Return tool definitions for the model."""
    return [
        {"name": name, "description": spec.description, "parameters": spec.arguments.model_json_schema()}
        for name, spec in TOOLS.items()
    ]


class ToolCall(ToolArguments):
    """A tool call requested by the model."""

    id: Annotated[str, Field(min_length=1, max_length=128)]
    name: ToolName
    arguments_json: Annotated[str, Field(min_length=2, max_length=12_000)]


class ToolResult(ToolArguments):
    """JSON data paired with its tool call."""

    call: ToolCall
    data: JsonValue


class AgentTurn(ToolArguments):
    """A model turn containing tool calls or a final answer."""

    calls: list[ToolCall] = Field(default_factory=list, max_length=3)
    answer: str | None = None

    @model_validator(mode="after")
    def validate_turn(self) -> "AgentTurn":
        """Require calls or an answer, never both."""
        if self.calls and self.answer is not None:
            raise ValueError("Return either tool calls or an answer")
        if not self.calls and (self.answer is None or not self.answer.strip()):
            raise ValueError("A turn without tool calls needs a final answer")
        return self


class ChooseTurn(Protocol):
    """Choose a tool or answer using earlier results."""

    def __call__(
        self, question: str, schemas: list[dict[str, Any]], results: tuple[ToolResult, ...]
    ) -> Awaitable[AgentTurn]:
        """Return the next model turn."""
        ...


@dataclass(frozen=True)

class ToolServices:
    """Async service functions provided by the backend."""

    search_places: Callable[[PlaceSearchRequest], Awaitable[PlaceToolOutput]]
    get_weather: Callable[[WeatherArgs], Awaitable[JsonValue]]
    get_route: Callable[[RouteArgs], Awaitable[JsonValue]]


async def _execute_validated_tool(
    call: ToolCall, request: BaseModel, services: ToolServices,
) -> ToolResult:
    """Dispatch a validated request without parsing it again."""
    if call.name == "search_places":
        search = cast(PlaceSearchRequest, request)
        places = PlaceToolOutput.model_validate(await services.search_places(search))
        if len(places.places) > search.limit:
            raise ValueError("Places service exceeded the requested result limit")
        data = places.model_dump(mode="json")
    elif call.name == "get_weather":
        data = await services.get_weather(cast(WeatherArgs, request))
    else:
        data = await services.get_route(cast(RouteArgs, request))
    return ToolResult(call=call, data=data)


async def execute_tool(call: ToolCall, services: ToolServices) -> ToolResult:
    """Validate and dispatch a single tool call."""
    request = TOOLS[call.name].arguments.model_validate_json(call.arguments_json)
    return await _execute_validated_tool(call, request, services)


_AGENT_FALLBACK = (
    "TripWise chưa kiểm tra được thông tin lúc này. "
    "Lịch đã lưu (nếu có) vẫn giữ nguyên. Bạn thử lại sau nhé."
)


async def run_tool_agent(
    question: str, choose_turn: ChooseTurn, services: ToolServices, *,
    timeout_seconds: float = 20.0,
) -> str:
    """Run at most six tool calls, reusing successful identical requests per run."""
    if not isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("Agent timeout must be positive and finite")
    results: list[ToolResult] = []
    seen_ids: set[str] = set()
    cache: dict[tuple[ToolName, str], ToolResult] = {}
    schemas = tool_schemas()
    try:
        async with asyncio.timeout(timeout_seconds):
            for _ in range(7):
                turn = await choose_turn(question, schemas, tuple(results))
                if turn.answer is not None:
                    return turn.answer
                ids = {call.id for call in turn.calls}
                if len(ids) != len(turn.calls) or ids & seen_ids:
                    raise ValueError("Tool call IDs must be unique")
                if len(results) + len(turn.calls) > 6:
                    return _AGENT_FALLBACK
                seen_ids.update(ids)
                for call in turn.calls:
                    request = TOOLS[call.name].arguments.model_validate_json(call.arguments_json)
                    key = (call.name, json.dumps(request.model_dump(mode="json"), sort_keys=True))
                    if key not in cache:
                        cache[key] = await _execute_validated_tool(call, request, services)
                    results.append(ToolResult(call=call, data=cache[key].data))
    except (TimeoutError, httpx.RequestError):
        return _AGENT_FALLBACK
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in {408, 429} and exc.response.status_code < 500:
            raise
    except HTTPException as exc:
        if exc.status_code not in {408, 429, 502, 503, 504}:
            raise
    return _AGENT_FALLBACK
