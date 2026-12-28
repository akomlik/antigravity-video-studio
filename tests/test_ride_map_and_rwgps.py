"""Unit tests for self-hosted zero-login AGVS Ride Map (`ride_map.py`) and RideWithGPS sync (`ridewithgps_intel.py`)."""

from __future__ import annotations

from pathlib import Path

from agvs_core.ride_map import (
    _rdp_simplify_gpx,
    encode_payload_to_hash_token,
    trim_gpx_for_public_privacy,
)
from agvs_core.ridewithgps_intel import (
    clean_rwgps_title_from_video_title,
    is_generic_rwgps_trip_name,
)


def test_ride_map_html_uses_file_safe_streets_and_unclipped_elevation_flex() -> None:
    html_path = Path(__file__).resolve().parent.parent / "docs" / "ride-map" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    assert "World_Street_Map/MapServer/tile/{z}/{y}/{x}" in html
    assert "tile.openstreetmap.org" not in html
    assert "basemaps.cartocdn.com" not in html
    assert "min-height: 0" in html
    assert "flex: 0 0 88px" in html


def test_3d_rdp_preserves_straight_road_elevation_crest() -> None:
    # Straight north-bound road (zero lateral bend) climbing from 100m up to 160m and back to 100m
    pts = []
    for i in range(41):
        lat = 33.8000 + i * 0.0005
        ele = 100.0 + (60.0 * (1.0 - abs(i - 20) / 20.0))
        pts.append({"lat": lat, "lon": -116.5000, "ele": ele})
    simp = _rdp_simplify_gpx(pts, tolerance_m=14.0)
    max_ele = max(p["ele"] for p in simp)
    assert len(simp) >= 3
    assert max_ele >= 158.0


def test_privacy_trim_strips_start_end_and_permanent_home_zone() -> None:
    # Loop starting inside West San Jose permanent privacy zone (37.3072, -121.9938), riding 4 km out and back
    pts = []
    for i in range(60):
        frac = 1.0 - abs(i - 30) / 30.0
        pts.append({"lat": 37.3072 + frac * 0.035, "lon": -121.9938 - frac * 0.02, "ele": 80.0})
    trimmed = trim_gpx_for_public_privacy(pts, start_end_radius_m=420.0)
    assert len(trimmed) >= 10
    for p in trimmed:
        assert abs(p["lat"] - 37.3072) > 0.003 or abs(p["lon"] - (-121.9938)) > 0.003

    token = encode_payload_to_hash_token({"t": "Test Loop", "d": [[3380000, -11650000, 1200], [50, 40, 15]]})
    assert token.startswith("v1.")


def test_rwgps_generic_name_detection_and_title_cleaning() -> None:
    assert is_generic_rwgps_trip_name("Palm Springs Cycling") is True
    assert is_generic_rwgps_trip_name("Alcúdia Road Cycling") is True
    assert is_generic_rwgps_trip_name("San Jose e-Biking") is True
    assert is_generic_rwgps_trip_name("09/16/25") is True
    assert is_generic_rwgps_trip_name("Morning Ride") is True
    assert is_generic_rwgps_trip_name("Palm Springs - B-Z7 Sprints") is False
    assert is_generic_rwgps_trip_name("Our Last Sunny Ride in Palm Springs") is False

    cleaned = clean_rwgps_title_from_video_title(
        "2026-12-27 · Our Last Sunny Ride in Palm Springs: Winter Mallorca | Palm Springs (18.8 mi)"
    )
    assert cleaned == "Our Last Sunny Ride in Palm Springs: Winter Mallorca"
