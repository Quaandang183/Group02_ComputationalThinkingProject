"""Rank TripWise places using the Colab MiniLM checkpoint or tag matching."""

from __future__ import annotations

import csv
import logging
import math
import os
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from numpy.typing import NDArray
    from sqlalchemy.orm import Session


logger = logging.getLogger(__name__)


class ColabRanker:
    """Score existing catalog IDs against a Vietnamese profile using cosine similarity."""

    def __init__(self, model_dir: Path, catalog_path: Path, *, encoder=None):
        import numpy as np

        self._np = np
        self._lock = Lock()
        catalog: dict[str, str] = {}
        with catalog_path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            if not {"place_id", "place_text"}.issubset(rows.fieldnames or ()):
                raise ValueError("Invalid TripWise Colab catalog columns")
            for row in rows:
                place_id = (row["place_id"] or "").strip()
                place_text = (row["place_text"] or "").strip()
                if not place_id or not place_text or place_id in catalog:
                    raise ValueError("Missing or duplicate value in TripWise Colab catalog")
                catalog[place_id] = place_text
        if not catalog:
            raise ValueError("TripWise Colab catalog is empty")

        if encoder is None:
            has_weights = any(model_dir.rglob("*.safetensors")) or any(
                model_dir.rglob("pytorch_model*.bin")
            )
            if not (model_dir / "modules.json").is_file() or not has_weights:
                raise FileNotFoundError("Exported TripWise MiniLM weights are missing")
            from sentence_transformers import SentenceTransformer

            encoder = SentenceTransformer(str(model_dir), device="cpu", local_files_only=True)

        self._encoder = encoder
        self._catalog = catalog
        self._vectors: dict[str, NDArray] = {}

    def _encode(self, texts: list[str]) -> NDArray:
        """Encode a batch while the caller holds the model lock."""
        np = self._np
        raw = self._encoder.encode(
            texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False
        )
        vectors = np.asarray(raw, dtype=np.float32)
        if vectors.ndim != 2 or vectors.shape[0] != len(texts) or not np.isfinite(vectors).all():
            raise ValueError("Invalid TripWise MiniLM embeddings")
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or (norms == 0).any():
            raise ValueError("Invalid TripWise MiniLM vector norm")
        return vectors / norms

    def score(self, profile: str, place_ids: Sequence[str]) -> dict[str, float] | None:
        """Score one batch; return None if the catalog cannot cover every candidate."""
        profile = profile.strip()
        if not profile or not place_ids or any(pid not in self._catalog for pid in place_ids):
            return None
        with self._lock:
            missing = [pid for pid in dict.fromkeys(place_ids) if pid not in self._vectors]
            encoded = self._encode([profile, *(self._catalog[pid] for pid in missing)])
            query = encoded[0]
            new_vectors = dict(zip(missing, encoded[1:]))
            vectors = self._np.stack([
                new_vectors[pid] if pid in new_vectors else self._vectors[pid]
                for pid in place_ids
            ])
            if query.shape[0] != vectors.shape[1]:
                raise ValueError("Incompatible TripWise MiniLM embeddings")
            self._vectors.update(new_vectors)
        values = self._np.clip(vectors @ query, -1.0, 1.0)
        return dict(zip(place_ids, (float(value) for value in values)))


@lru_cache(maxsize=1)
def _load(assets: Path) -> ColabRanker:
    return ColabRanker(assets / "tripwise-minilm", assets / "place_catalog.csv")


def configured_colab_ranker() -> ColabRanker | None:
    """Load the assets once per process when TRIPWISE_COLAB_ASSETS is set."""
    assets = os.environ.get("TRIPWISE_COLAB_ASSETS", "").strip()
    return _load(Path(assets).expanduser().resolve()) if assets else None


def field(obj: object, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)


def normalized(value: object) -> str:
    return " ".join(unicodedata.normalize("NFC", str(value)).casefold().split())


def tags(value: object) -> set[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return set()
    return {normalized(item) for item in value if isinstance(item, str) and item.strip()}


@dataclass(frozen=True)
class RankedPlace:
    place_id: str
    match_score: int | None
    rank_score: float
    place: object
    semantic_score: float | None = None
    disliked_tag_matches: int = 0


def _profile_text(profile: object) -> str:
    if isinstance(profile, str):
        return profile.strip()
    parts: list[str] = []
    for key in ("travel_styles", "food_preferences"):
        values = field(profile, key)
        if isinstance(values, (list, tuple, set, frozenset)):
            parts.extend(sorted({value.strip() for value in values if isinstance(value, str) and value.strip()}))
    return "Thích " + ", ".join(parts) if parts else ""


def rank_places(places: Iterable[object], profile: object = None, *,
                exclude_ids: Iterable[str] = (), previously_suggested_ids: Iterable[str] = (),
                prefer_new: bool = False) -> list[RankedPlace]:
    wanted = tags(field(profile, "travel_styles")) | tags(field(profile, "food_preferences"))
    disliked = tags(field(profile, "disliked_tags"))
    member_count = field(profile, "member_count")
    is_group = type(member_count) is int and member_count > 1
    seen, previous = set(exclude_ids), set(previously_suggested_ids)
    results = []
    adjustments: dict[str, float] = {}
    for place in places:
        pid = field(place, "id")
        if not isinstance(pid, str) or not pid.strip() or pid in seen:
            continue
        seen.add(pid)
        labels = tags(field(place, "tags"))
        category = field(place, "category")
        if isinstance(category, str) and category.strip():
            labels.add(normalized(category))
        conflicts = len(disliked & labels)
        penalty = 25 * min(conflicts, 2)
        match = max(0, round(100 * len(wanted & labels) / len(wanted)) - penalty) if wanted and labels else None
        score = float(match if match is not None else -penalty)
        if prefer_new and pid in previous:
            score -= 20
        adjustments[pid] = -float(penalty) - (20.0 if prefer_new and pid in previous else 0.0)
        results.append(RankedPlace(pid, match, score, place, disliked_tag_matches=conflicts))

    profile_text = _profile_text(profile)
    if results and profile_text:
        try:
            ranker = configured_colab_ranker()
            scores = ranker.score(profile_text, [item.place_id for item in results]) if ranker else None
        except Exception as exc:
            logger.warning("TripWise MiniLM unavailable (%s); using tag ranking", type(exc).__name__)
            scores = None
        if scores is not None:
            results = [
                replace(
                    item,
                    semantic_score=scores[item.place_id],
                    rank_score=100 * scores[item.place_id] + adjustments[item.place_id],
                )
                for item in results
            ]

    def rating(item: RankedPlace) -> float:
        try:
            value = float(field(item.place, "rating_score"))
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return value if math.isfinite(value) and 0 <= value <= 5 else 0.0

    return sorted(
        results,
        key=lambda item: (
            is_group and item.disliked_tag_matches > 0,
            -item.rank_score,
            -rating(item),
            item.place_id,
        ),
    )


def recommend_group_places(
    db: Session,
    *,
    trip_id: str,
    user_id: str,
    candidates: Iterable[object],
    exclude_ids: Iterable[str] = (),
    previously_suggested_ids: Iterable[str] = (),
    prefer_new: bool = False,
) -> list[RankedPlace]:
    """Rank candidates using the Backend's authorized, merged trip profile."""
    from ..memory.long_term import get_group_profile

    profile = get_group_profile(db, trip_id=trip_id, user_id=user_id)
    return rank_places(
        candidates,
        profile,
        exclude_ids=exclude_ids,
        previously_suggested_ids=previously_suggested_ids,
        prefer_new=prefer_new,
    )


_REPEATABLE_KINDS = frozenset({
    "hotel", "resort", "homestay", "hostel", "lodging", "accommodation",
    "stay", "villa", "bungalow", "hub",
    "khách sạn", "lưu trú", "nhà nghỉ",
})


def can_repeat_across_days(place: object) -> bool:
    """Permit repeat stops only for lodging and hubs identified by the trusted catalog."""
    if normalized(field(place, "kind")) in _REPEATABLE_KINDS:
        return True
    category = field(place, "category") or field(place, "source_category")
    raw = str(category or "")
    if not raw.strip():
        return False
    segments = {normalized(part) for part in re.split(r"[,/|;]+", raw) if part.strip()}
    return bool(segments & _REPEATABLE_KINDS)


def shortlist_plan_places(
    context: Mapping[str, Any], allowed: set[str], required: set[str], days: int,
    windows: dict[int, list[tuple[int, int]]] | None,
) -> list[dict[str, Any]]:
    """Keep a bounded, diverse catalog while retaining feasible mandatory places."""
    from ..planning.feasibility_checker import _coordinates, _minutes, _price
    from ..planning.opening_hours_service import (
        available_intervals_for_day,
        coerce_visit_date,
        summarize_day_opening_hours,
        trip_day_date,
    )
    from ..planning.place_cost_service import estimate_place_cost
    from ..tool_usage.maps_service import haversine_km

    transit = {"flight", "bus", "train", "intercity_transport", "chuyến bay", "xe khách", "tàu hỏa"}
    food_tokens = ("ẩm thực", "nhà hàng", "quán ăn", "quán nướng", "lẩu", "quán chay", "food", "restaurant", "dining")
    cafe_tokens = ("cà phê", "cafe", "café", "coffee", "trà", "bakery")
    raw = context.get("places", ())
    if not isinstance(raw, (list, tuple)):
        raise ValueError("places must contain catalog objects")
    start_date = coerce_visit_date(context.get("start_date"))
    desired = tags(context.get("preferred_categories"))
    anchor = _coordinates(context.get("location_anchor"))
    if anchor is None:
        anchor = next((_coordinates(p) for p in raw if field(p, "id") in required and _coordinates(p)), None)
    notes = str(context.get("user_notes") or "").splitlines()
    styles = next((line.partition(":")[2].split(",") for line in reversed(notes)
                   if line.startswith("Phong cách:")), ())
    food = next((line.partition(":")[2].split(",") for line in reversed(notes)
                 if line.startswith("Sở thích:")), ())
    profile = context.get("profile") or {
        "travel_styles": context.get("travel_styles") or styles,
        "food_preferences": context.get("preferences") or food,
    }
    raw_party = context.get("party_size", 1)
    party_size = raw_party if (isinstance(raw_party, int) and not isinstance(raw_party, bool) and raw_party >= 1) else 1
    activity_budget_cap: float | None = None
    if isinstance(context.get("activity_budget_vnd"), Mapping):
        activity_budget_cap = _price(context["activity_budget_vnd"].get("remaining_max_vnd"))
    if activity_budget_cap is None:
        activity_budget_cap = _price(context.get("remaining_budget_for_activities_vnd"))
    if activity_budget_cap is None:
        activity_budget_cap = _price(context.get("total_budget_vnd"))

    options: list[dict[str, Any]] = []
    for place in raw:
        if not isinstance(place, Mapping):
            continue
        pid = place.get("id")
        if not isinstance(pid, str) or pid not in allowed or place.get("verification_status", "verified") != "verified":
            continue
        category = place.get("category") or place.get("source_category")
        labels = {normalized(label) for label in str(category or "").split(",") if label.strip()}
        if labels & transit or place.get("kind") == "intercity_transport":
            continue
        repeatable = can_repeat_across_days(place)
        coordinates = _coordinates(place)
        duration = place.get("avg_duration_mins")
        if type(duration) is not int or not 1 <= duration < 1440:
            duration = None

        open_time, close_time = place.get("open_time"), place.get("close_time")
        has_valid_clock_pair = False
        try:
            a, b = _minutes(open_time), _minutes(close_time)
            if a != b:
                has_valid_clock_pair = True
        except ValueError:
            pass
        day_open_summary: dict[str, str] = {}
        available_days = None
        if windows is not None:
            available_days = []
            for day, periods in windows.items():
                visit_d = trip_day_date(start_date, day)
                day_ivs = available_intervals_for_day(place, visit_d)
                # Empty list means definitely CLOSED on this trip day; None means UNKNOWN (do not drop).
                if day_ivs is not None and len(day_ivs) == 0:
                    continue
                eff_ivs = day_ivs if day_ivs is not None else [(0, 1440)]
                if any(
                    min(b, ends) - max(a, starts) >= (duration or 1)
                    for a, b in periods
                    for starts, ends in eff_ivs
                ):
                    available_days.append(day)
                    if visit_d is not None:
                        day_open_summary[str(day)] = summarize_day_opening_hours(place, visit_d)["display"]
            if not available_days:
                continue
        elif start_date is not None:
            # Even without explicit activity windows, exclude days where place is explicitly CLOSED.
            open_any = False
            for day in range(1, days + 1):
                visit_d = trip_day_date(start_date, day)
                day_ivs = available_intervals_for_day(place, visit_d)
                if day_ivs is None or len(day_ivs) > 0:
                    open_any = True
                if visit_d is not None:
                    day_open_summary[str(day)] = summarize_day_opening_hours(place, visit_d)["display"]
            if not open_any and pid not in required:
                continue

        price = _price(place.get("ticket_price"))
        cost_est = estimate_place_cost(place, party_size=party_size)
        has_hours_info = bool(
            has_valid_clock_pair
            or (isinstance(place.get("opening_schedule"), Mapping) and place["opening_schedule"].get("status") not in (None, "unknown", "unparsed", "checkin_checkout_only", "temporary_status_only"))
        )
        candidate: dict[str, Any] = {
            "id": pid, "name": str(place.get("name") or pid)[:160], "category": category,
            "latitude": coordinates[0] if coordinates else None,
            "longitude": coordinates[1] if coordinates else None,
            "open_time": open_time if has_valid_clock_pair else None,
            "close_time": close_time if has_valid_clock_pair else None,
            "ticket_price": price, "avg_duration_mins": duration,
            "is_indoor": place.get("is_indoor") if isinstance(place.get("is_indoor"), bool) else None,
            "tags": sorted(tags(place.get("tags")))[:8],
            "rating_score": _price(place.get("rating_score")),
        }
        weather_suit = place.get("weather_suitability")
        if isinstance(weather_suit, str) and weather_suit.strip():
            candidate["weather_suitability"] = weather_suit.strip()
        if day_open_summary:
            candidate["opening_hours_by_day"] = day_open_summary
        if not cost_est.is_unknown:
            candidate["pricing_model"] = cost_est.pricing_model
            candidate["price_unit"] = cost_est.unit
            if cost_est.known_exact is not None:
                candidate["estimated_group_cost_min_vnd"] = float(cost_est.known_exact)
                candidate["estimated_group_cost_max_vnd"] = float(cost_est.known_exact)
            elif cost_est.min_total is not None:
                candidate["estimated_group_cost_min_vnd"] = float(cost_est.min_total)
                if cost_est.max_total is not None:
                    candidate["estimated_group_cost_max_vnd"] = float(cost_est.max_total)
        route_cluster = place.get("route_cluster")
        if isinstance(route_cluster, Mapping) and route_cluster.get("cluster_id"):
            candidate["route_cluster"] = {
                k: route_cluster[k]
                for k in ("cluster_id", "name", "cardinal_direction")
                if route_cluster.get(k)
            }
        elif isinstance(route_cluster, str) and route_cluster.strip():
            candidate["route_cluster"] = {"cluster_id": route_cluster.strip()}
        if has_hours_info and not candidate["open_time"]:
            candidate["has_weekly_schedule"] = True
        if repeatable:
            candidate["repeatable_across_days"] = True
        if available_days is not None:
            candidate["available_days"] = sorted(available_days)
        options.append(candidate)

    def _budget_penalty(place: Mapping[str, Any]) -> int:
        if activity_budget_cap is None:
            return 0
        min_group = _price(place.get("estimated_group_cost_min_vnd"))
        if min_group is None:
            return 1 if activity_budget_cap == 0 else 0
        if min_group > activity_budget_cap:
            return 2
        if activity_budget_cap == 0 and min_group == 0:
            return 0
        if activity_budget_cap > 0 and min_group > activity_budget_cap / max(1, days):
            return 1
        return 0

    def _is_food(place: Mapping[str, Any]) -> bool:
        cat = normalized(place.get("category") or "")
        return any(tok in cat for tok in food_tokens)

    def _is_cafe(place: Mapping[str, Any]) -> bool:
        cat = normalized(place.get("category") or "")
        return any(tok in cat for tok in cafe_tokens)

    def priority(item: RankedPlace) -> tuple:
        place = item.place
        labels = {normalized(label) for label in str(place["category"] or "").split(",")}
        coords = _coordinates(place)
        distance = haversine_km(anchor, coords) if anchor and coords else None
        has_hours = bool(place.get("open_time") or place.get("has_weekly_schedule"))
        has_price = place.get("ticket_price") is not None or place.get("pricing_model") is not None
        missing = int(not has_hours) + int(not has_price) + int(place["latitude"] is None)
        is_non_req_lodging = bool(place.get("repeatable_across_days") and item.place_id not in required)
        return (
            item.place_id not in required,
            _budget_penalty(place) if item.place_id not in required else 0,
            is_non_req_lodging,
            bool(desired and not labels & desired),
            item.disliked_tag_matches,
            -item.rank_score,
            missing,
            distance if distance is not None else float("inf"),
            -(place["rating_score"] or 0),
            item.place_id,
        )

    ordered = [item.place for item in sorted(rank_places(options, profile), key=priority)]
    limit = min(60, max(12, 6 * days, len(required)))
    chosen = {place["id"]: place for place in ordered if place["id"] in required}
    seen_names = {normalized(place["name"]) for place in chosen.values() if place.get("name")}
    if len(chosen) > limit:
        return []
    # Reserve a slot per available day before filling remaining seats by rank.
    if windows:
        for day in sorted(windows):
            if len(chosen) >= limit or any(day in p["available_days"] for p in chosen.values()):
                continue
            entry = next((p for p in ordered if day in p["available_days"]), None)
            if entry:
                chosen[entry["id"]] = entry
                if entry.get("name"):
                    seen_names.add(normalized(entry["name"]))
    def _is_evening_open(place: Mapping[str, Any]) -> bool:
        close_t = place.get("close_time")
        if isinstance(close_t, str):
            try:
                cm = _minutes(close_t)
                open_t = place.get("open_time")
                om = _minutes(open_t) if isinstance(open_t, str) else 0
                if cm < om or cm >= 19 * 60:
                    return True
            except ValueError:
                pass
        hours_map = place.get("opening_hours_by_day")
        if isinstance(hours_map, Mapping):
            for disp in hours_map.values():
                if isinstance(disp, str) and ("cả ngày" in disp.lower() or "21:" in disp or "22:" in disp or "23:" in disp or "00:00" in disp):
                    return True
        return False

    def _is_sunrise_open(place: Mapping[str, Any]) -> bool:
        open_t = place.get("open_time")
        if isinstance(open_t, str):
            try:
                if _minutes(open_t) <= 6 * 60 + 30:
                    return True
            except ValueError:
                pass
        return False

    notes_lower = str(context.get("user_notes") or "").casefold()
    wants_sunrise = any(tok in notes_lower for tok in ("săn mây", "san may", "bình minh", "binh minh", "dậy sớm", "day som", "sunrise"))
    has_evening_windows = bool(
        windows and any(w_e >= 18 * 60 for periods in windows.values() for _, w_e in periods)
    )

    # Reserve a bounded number of dining, cafe/rest, evening-open & sunrise options when available.
    food_quota = min(4, max(2, days))
    cafe_quota = min(3, max(1, days))
    evening_quota = min(4, max(2, days)) if has_evening_windows else 0
    sunrise_quota = 2 if wants_sunrise else 0
    food_added = sum(1 for p in chosen.values() if _is_food(p))
    cafe_added = sum(1 for p in chosen.values() if _is_cafe(p))
    evening_added = sum(1 for p in chosen.values() if _is_evening_open(p) and not p.get("repeatable_across_days"))
    sunrise_added = sum(1 for p in chosen.values() if _is_sunrise_open(p) and not p.get("repeatable_across_days"))
    for place in ordered:
        if len(chosen) >= limit:
            break
        if place["id"] in chosen:
            continue
        norm_name = normalized(place.get("name") or "")
        if norm_name and norm_name in seen_names:
            continue
        if sunrise_added < sunrise_quota and _is_sunrise_open(place) and not place.get("repeatable_across_days"):
            chosen[place["id"]] = place
            sunrise_added += 1
            if _is_food(place):
                food_added += 1
            if _is_evening_open(place):
                evening_added += 1
            if norm_name:
                seen_names.add(norm_name)
        elif food_added < food_quota and _is_food(place):
            chosen[place["id"]] = place
            food_added += 1
            if _is_evening_open(place):
                evening_added += 1
            if norm_name:
                seen_names.add(norm_name)
        elif evening_added < evening_quota and _is_evening_open(place) and not place.get("repeatable_across_days"):
            chosen[place["id"]] = place
            evening_added += 1
            if _is_cafe(place):
                cafe_added += 1
            if norm_name:
                seen_names.add(norm_name)
        elif cafe_added < cafe_quota and _is_cafe(place):
            chosen[place["id"]] = place
            cafe_added += 1
            if norm_name:
                seen_names.add(norm_name)
    for place in ordered:
        if len(chosen) >= limit:
            break
        if place["id"] in chosen:
            continue
        norm_name = normalized(place.get("name") or "")
        if norm_name and norm_name in seen_names:
            continue
        chosen[place["id"]] = place
        if norm_name:
            seen_names.add(norm_name)
    # If duplicate-name filtering left headroom and more places exist, backfill up to limit.
    for place in ordered:
        if len(chosen) >= limit:
            break
        chosen[place["id"]] = place
    return list(chosen.values())
