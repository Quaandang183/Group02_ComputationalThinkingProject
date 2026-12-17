import json
import re
from pathlib import Path

import pytest

RAW_DATA_DIR = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data"
TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _load_json(filename: str):
    path = RAW_DATA_DIR / filename
    assert path.exists(), f"Thiếu file {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def validate_cross_file_links(places: list, clusters: list, bench: list, tiktok: list, demo: dict) -> None:
    """Kiểm tra toàn bộ tham chiếu lồng nhau giữa các file JSON; ném AssertionError nếu có ID gãy chưa đánh dấu."""
    valid_ids = {p["place_id"] for p in places}

    for t in demo.get("trips", []):
        for it in t.get("itineraries", []):
            assert it["place_id"] in valid_ids, f"Demo itinerary gãy place_id: {it['place_id']}"

    for cl in clusters:
        for kp in (cl.get("raw_json") or {}).get("key_places", []):
            pid = kp.get("place_id")
            if pid not in valid_ids:
                assert kp.get("link_status") == "unverified_missing_place", f"Cluster {cl['cluster_id']} gãy {pid}"

    for it in bench:
        rj = it.get("raw_json") or {}
        stay_id = rj.get("recommended_stay_id")
        if stay_id and stay_id not in valid_ids:
            assert rj.get("recommended_stay_link_status") == "unverified_missing_place", (
                f"Benchmark {it['itinerary_id']} gãy recommended_stay_id: {stay_id}"
            )
        for d_idx, day in enumerate(rj.get("itinerary_breakdown", [])):
            for slot, blk in day.items():
                if not isinstance(blk, dict):
                    continue
                mpid = blk.get("matched_place_id")
                if mpid and mpid not in valid_ids:
                    assert blk.get("matched_place_link_status") == "unverified_missing_place", (
                        f"Benchmark {it['itinerary_id']} day[{d_idx}].{slot} gãy matched_place_id: {mpid}"
                    )

    for v in tiktok:
        pid = v.get("place_id")
        if not pid:
            assert v.get("link_status") == "empty"
        elif pid not in valid_ids:
            assert v.get("link_status") == "unverified_missing_place", f"TikTok {v['video_id']} gãy {pid}"
        else:
            assert v.get("link_status") == "verified"


def test_dalat_places_cleaned_schema_and_uniqueness():
    places = _load_json("dalat_places_cleaned.json")
    assert len(places) == 266

    seen_ids = set()
    excluded = []
    for idx, p in enumerate(places):
        pid = p.get("place_id")
        assert pid and pid not in seen_ids, f"Item #{idx} trùng hoặc thiếu place_id: {pid}"
        seen_ids.add(pid)
        assert p.get("name"), f"Item #{idx} thiếu name"
        assert p.get("category"), f"Item #{idx} thiếu category"

        lat, lng = p.get("lat"), p.get("lng")
        if lat is not None and lng is not None:
            assert 8.0 <= float(lat) <= 24.0, f"{pid} lat ngoài biên VN: {lat}"
            assert 102.0 <= float(lng) <= 110.0, f"{pid} lng ngoài biên VN: {lng}"

        if p.get("verification_status") != "verified":
            excluded.append(pid)

    assert "dalat_1b3b5eff95" in excluded, "dalat_1b3b5eff95 phải được tạm loại khỏi verified"


def test_transport_and_accommodation_references():
    places = _load_json("dalat_places_cleaned.json")
    by_id = {p["place_id"]: p for p in places}

    transport = _load_json("transport_reference.json")
    assert transport.get("primary_source_for_intercity_roundtrip") is True
    routes = transport.get("routes", [])
    directions = {r["direction"] for r in routes}
    assert {"outbound", "return"}.issubset(directions), "Phải có đủ chiều đi và chiều về TP.HCM <-> Đà Lạt"
    for r in routes:
        assert "/" not in r["pickup_point"] and "/" not in r["dropoff_point"], "Mỗi tuyến chỉ chọn 1 điểm đón/trả cụ thể"
        assert r["pickup_address"] and r["dropoff_address"]
        assert r["price_min"] >= 0 and r["price_max"] >= r["price_min"]
        assert TIME_PATTERN.match(r["departure_time"]) and TIME_PATTERN.match(r["arrival_time"])
        if r["departure_time"] == "23:00" and r["arrival_time"] == "06:00":
            assert r["overnight"] is True and r["duration_mins"] == 420
        assert r["lookup_url"].startswith("https://")
        assert r.get("checked_at")

    accom = _load_json("accommodation_reference.json")
    assert len(accom) == 16
    missing_gps_ids = set()
    for a in accom:
        assert a["place_id"] in by_id, f"Accommodation {a['place_id']} không tồn tại trong dalat_places_cleaned.json"
        assert a["normalized_category"] == "accommodation"
        if not a["has_gps"]:
            missing_gps_ids.add(a["place_id"])
            assert a["gps_status"] == "unverified_missing_gps"
    assert missing_gps_ids == {"fc_dl_23f04fc700", "fc_dl_2c0d6f8090", "fc_dl_a5e917ce34", "fc_dl_5e2eeb0851"}


def test_cross_file_links_and_demo_integrity():
    places = _load_json("dalat_places_cleaned.json")
    clusters = _load_json("dalat_route_clusters.json")
    bench = _load_json("dalat_benchmark_itineraries.json")
    tiktok = _load_json("dalat_tiktok_videos.json")
    demo = _load_json("demo_seed_data.json")

    validate_cross_file_links(places, clusters, bench, tiktok, demo)

    # R05: Every demo itinerary & rain fallback place must have verified GPS
    by_id = {p["place_id"]: p for p in places}
    for t in demo.get("trips", []):
        for it in t.get("itineraries", []):
            p = by_id[it["place_id"]]
            assert p.get("lat") is not None and p.get("lng") is not None, f"Demo {it['place_id']} thiếu GPS"
            assert p.get("verification_status") == "verified"

    mig = _load_json("id_migration_map.json")
    assert mig["total_broken_references"] == len(mig["entries"]) == 51
    assert mig["unique_broken_ids_count"] == 30
    assert mig["empty_tiktok_place_id_count"] == 16
    for entry in mig["entries"]:
        assert entry["source_file"] and entry["json_path"] and entry["reason"]

    # R05 negative test: unmarked broken nested ID in morning slot MUST fail
    bad_bench = json.loads(json.dumps(bench))
    bad_bench[0]["raw_json"]["itinerary_breakdown"][0]["morning"]["matched_place_id"] = "unmarked_bad_id"
    bad_bench[0]["raw_json"]["itinerary_breakdown"][0]["morning"].pop("matched_place_link_status", None)
    with pytest.raises(AssertionError, match="unmarked_bad_id"):
        validate_cross_file_links(places, clusters, bad_bench, tiktok, demo)
