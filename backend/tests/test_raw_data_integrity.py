import json
import re
from pathlib import Path

RAW_DATA_DIR = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data"
TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _load_json(filename: str):
    path = RAW_DATA_DIR / filename
    assert path.exists(), f"Thiếu file {path}"
    return json.loads(path.read_text(encoding="utf-8"))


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
    valid_ids = {p["place_id"] for p in places}

    transport = _load_json("transport_reference.json")
    routes = transport.get("routes", [])
    directions = {r["direction"] for r in routes}
    assert {"outbound", "return"}.issubset(directions), "Phải có đủ chiều đi và chiều về TP.HCM <-> Đà Lạt"
    for r in routes:
        assert r["price_min"] >= 0 and r["price_max"] >= r["price_min"]
        assert TIME_PATTERN.match(r["departure_time"]) and TIME_PATTERN.match(r["arrival_time"])
        assert r["lookup_url"].startswith("https://")

    accom = _load_json("accommodation_reference.json")
    assert len(accom) == 16
    for a in accom:
        assert a["place_id"] in valid_ids, f"Accommodation {a['place_id']} không tồn tại trong dalat_places_cleaned.json"
        assert a["normalized_category"] == "accommodation"


def test_cross_file_links_and_demo_integrity():
    places = _load_json("dalat_places_cleaned.json")
    valid_ids = {p["place_id"] for p in places}

    # Demo seed data: 0 broken links
    demo = _load_json("demo_seed_data.json")
    for t in demo.get("trips", []):
        for it in t.get("itineraries", []):
            assert it["place_id"] in valid_ids, f"Demo itinerary gãy place_id: {it['place_id']}"

    # Clusters, benchmarks, tiktok: broken links must be explicitly marked unverified_missing_place
    clusters = _load_json("dalat_route_clusters.json")
    for cl in clusters:
        for kp in (cl.get("raw_json") or {}).get("key_places", []):
            pid = kp.get("place_id")
            if pid not in valid_ids:
                assert kp.get("link_status") == "unverified_missing_place"

    bench = _load_json("dalat_benchmark_itineraries.json")
    for it in bench:
        rj = it.get("raw_json") or {}
        stay_id = rj.get("recommended_stay_id")
        if stay_id and stay_id not in valid_ids:
            assert rj.get("recommended_stay_link_status") == "unverified_missing_place"

    tiktok = _load_json("dalat_tiktok_videos.json")
    for v in tiktok:
        pid = v.get("place_id")
        if not pid:
            assert v.get("link_status") == "empty"
        elif pid not in valid_ids:
            assert v.get("link_status") == "unverified_missing_place"
        else:
            assert v.get("link_status") == "verified"

    mig = _load_json("id_migration_map.json")
    assert mig["total_unmatched_broken"] == len(mig["entries"])
