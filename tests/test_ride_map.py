"""Unit tests for self-hosted zero-login AGVS Ride & Street View Map (`ride_map.py`) + two-way Video <-> Map sync."""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
from pathlib import Path

from agvs_core.ride_map import (
    _rdp_simplify_gpx,
    build_ride_map_payload_from_points,
    encode_payload_to_hash_token,
    extract_project_video_sync_metadata,
    inject_ride_map_into_description,
    trim_gpx_for_public_privacy,
)


def test_ride_map_html_uses_file_safe_streets_unclipped_flex_and_valid_js(tmp_path: Path) -> None:
    html_path = Path(__file__).resolve().parent.parent / "docs" / "ride-map" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    assert "World_Street_Map/MapServer/tile/{z}/{y}/{x}" in html
    assert "tile.openstreetmap.org" not in html
    assert "basemaps.cartocdn.com" not in html
    assert "min-height: 0" in html
    assert "flex: 0 0 88px" in html
    assert "https://www.youtube.com/iframe_api" in html
    assert "videoSecToPos" in html
    assert "posToVideoSec" in html

    # Syntax-check inline JavaScript via `node --check` if node is available
    node_bin = shutil.which("node")
    if node_bin:
        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html, flags=re.IGNORECASE)
        assert scripts, "Expected inline script block in docs/ride-map/index.html"
        js_file = tmp_path / "ride_map_inline.js"
        js_file.write_text("\n".join(scripts), encoding="utf-8")
        subprocess.run([node_bin, "--check", str(js_file)], check=True)


def test_3d_rdp_preserves_straight_road_elevation_crest() -> None:
    pts = []
    for i in range(41):
        lat = 33.8000 + i * 0.0005
        ele = 100.0 + (60.0 * (1.0 - abs(i - 20) / 20.0))
        pts.append({"lat": lat, "lon": -116.5000, "ele": ele})
    simp = _rdp_simplify_gpx(pts, tolerance_m=14.0)
    max_ele = max(p["ele"] for p in simp)
    # Must simplify a 2-segment triangular elevation ramp to exactly 3 vertices (start, apex, end)
    assert len(simp) == 3
    assert max_ele >= 158.0


def test_privacy_trim_strips_start_end_and_permanent_home_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    # Synthetic mock geofence coordinate (zero real private coordinates stored in Git)
    mock_lat, mock_lon = 37.4100, -122.0900
    monkeypatch.setenv("AGVS_HOME_GEOFENCE", json.dumps([{"lat": mock_lat, "lon": mock_lon, "radius_m": 400.0}]))
    pts = []
    for i in range(60):
        frac = 1.0 - abs(i - 30) / 30.0
        pts.append({"lat": mock_lat + frac * 0.035, "lon": mock_lon - frac * 0.02, "ele": 80.0})
    trimmed = trim_gpx_for_public_privacy(pts, start_end_radius_m=420.0)
    assert len(trimmed) >= 10
    from agvs_core.telemetry_gpx import haversine_m

    for p in trimmed:
        assert haversine_m(p["lat"], p["lon"], mock_lat, mock_lon) >= 400.0

    token = encode_payload_to_hash_token({"t": "Test Loop", "d": [[3380000, -11650000, 1200], [50, 40, 15]]})
    assert token.startswith("v1.")


def test_video_sync_extracts_monotonic_keyframes_and_chapters(tmp_path: Path) -> None:
    base_t = dt.datetime(2026, 12, 22, 20, 45, 0, tzinfo=dt.timezone.utc)
    simp_pts = [
        {
            "lat": 33.8000 + i * 0.001,
            "lon": -116.5200 + i * 0.001,
            "ele": 140.0 + i,
            "dist_km": i * 0.5,
            "time": base_t + dt.timedelta(seconds=i * 60),
        }
        for i in range(21)
    ]

    proj = tmp_path / "2026-12-22_Test_Sync_Ride"
    proj.mkdir()
    (proj / "project_manifest.json").write_text(
        json.dumps(
            {
                "media_inventory": [
                    {
                        "filename": "DJI_0001_D.MP4",
                        "media_type": "video",
                        "creation_time_utc": "2026-12-22T20:46:00Z",
                    },
                    {
                        "filename": "DJI_0002_D.MP4",
                        "media_type": "video",
                        "creation_time_utc": "2026-12-22T20:55:00Z",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (proj / "timeline_spec.json").write_text(
        json.dumps(
            {
                "cuts": [
                    {"cut_num": 1, "source": "bookend_intro_4K.mp4", "src_in": 0.0, "dur": 3.5},
                    {"cut_num": 2, "source": "DJI_0001_D.MP4", "src_in": 0.0, "dur": 30.0},
                    {"cut_num": 3, "source": "archival/IMG_2019.jpg", "src_in": 0.0, "dur": 5.0, "is_flashback": True},
                    {"cut_num": 4, "source": "DJI_0002_D.MP4", "src_in": 60.0, "dur": 60.0},
                    {"cut_num": 5, "source": "bookend_outro_4K.mp4", "src_in": 0.0, "dur": 5.5},
                ],
                "chapters": [
                    {"start_s": 0.0, "label": "Rollout onto CV Link"},
                    {"start_s": 38.5, "label": "Sunrise Way Underpass & Roadrunner"},
                ],
            }
        ),
        encoding="utf-8",
    )
    (proj / "youtube_metadata.json").write_text(
        json.dumps(
            {
                "published_video_id": "MrFvwYcX5ls",
                "edition_urls": {"ru": "https://youtu.be/tuln2Sp9_ow"},
            }
        ),
        encoding="utf-8",
    )

    sync = extract_project_video_sync_metadata(proj, simp_pts)
    assert sync["yt"] == "MrFvwYcX5ls"
    assert sync["yt_ru"] == "tuln2Sp9_ow"
    assert sync["dur"] == 104.0
    kf = sync["k"]
    assert len(kf) >= 3
    # Verify monotonic route index progression across cuts (flashback ignored!)
    for i in range(len(kf) - 1):
        assert kf[i + 1][0] >= kf[i][0]
        assert kf[i + 1][1] >= kf[i][1]
    assert len(sync["c"]) == 2
    assert sync["c"][0][2] == "Rollout onto CV Link"
    assert sync["c"][1][1] > sync["c"][0][1]


def test_inject_ride_map_places_link_on_line1_and_cleans_ride_notes() -> None:
    old_desc = (
        "Chasing a 16-second PR up Andreas Hill in Palm Springs.\n\n"
        "───\n"
        "📊 RIDE & TRIP NOTES (IMPERIAL & METRIC)\n"
        "📅 Project: 2026-12-10_Indian_Canyon_Directors_Cut\n"
        "📏 Distance & Elevation: 45.0 mi (72.4 km) · 1788 ft (545 m)\n"
        "🗺️ Route: DIRECTOR'S CUT · ANDREAS HILL PR · PALM CANYON GORGE · CANYON DESCENTS\n"
        "🧭 Street-by-Street Corridors (For Street View): S. Palm Canyon Dr → Andreas Hill → CV Link\n"
        "🚲 Bike: 2021 Trek Émonda SLR 9 Di2 · Cestbon Under-Garmin Mount\n"
        "🌐 Interactive GPS Map & Street View (No Login): https://akomlik.github.io/antigravity-video-studio/ride-map/#old\n"
        "🧡 Strava Ride & Telemetry: https://www.strava.com/activities/12345\n"
    )
    new_url = "https://akomlik.github.io/antigravity-video-studio/ride-map/#2026-12-10_Indian_Canyon_Directors_Cut"
    cleaned = inject_ride_map_into_description(old_desc, new_url, lang="en")
    lines = cleaned.splitlines()

    # Line 1 = map link; Line 2 = immediate story hook (no blank line eating above-the-fold preview!)
    assert lines[0] == f"🗺️ Interactive Map, Street View & Synced Video: {new_url}"
    assert lines[1] == "Chasing a 16-second PR up Andreas Hill in Palm Springs."
    assert "📅 Project:" not in cleaned
    assert "DIRECTOR'S CUT" not in cleaned
    assert "RIDE & TRIP NOTES" not in cleaned
    assert "📊 RIDE & GEAR" in cleaned
    assert "📏 45.0 mi (72.4 km) · +1,788 ft (545 m) · Dec 10, 2026" in cleaned
    assert "🧭 Corridors: S. Palm Canyon Dr → Andreas Hill → CV Link" in cleaned
    assert "🚲 2021 Trek Émonda SLR 9 Di2" in cleaned
    assert "Cestbon" not in cleaned
    assert "🧡 Strava: https://www.strava.com/activities/12345" in cleaned
    assert cleaned.count("akomlik.github.io/antigravity-video-studio/ride-map/") == 1


def test_build_ride_map_payload_from_points_enforces_privacy_and_chapters(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_lat, mock_lon = 37.4100, -122.0900
    monkeypatch.setenv("AGVS_HOME_GEOFENCE", f"{mock_lat},{mock_lon},400.0")
    pts = []
    for i in range(80):
        frac = 1.0 - abs(i - 40) / 40.0
        pts.append({"lat": mock_lat + frac * 0.04, "lon": mock_lon - frac * 0.025, "ele": 100.0 + frac * 420.0})
    desc = "Old Mallorca & Bay Area ride!\n\n00:00 — Rollout\n01:30 — Mt. Eden Climb\n03:45 — Summit Sprint\n"
    payload = build_ride_map_payload_from_points(
        pts,
        title="2025-09-14 SJBC Coffee Ride",
        distance_mi=38.4,
        elevation_ft=2150,
        yt_id="k8FfiCfcXEI",
        duration_s=280.0,
        description_for_chapters=desc,
    )
    assert payload is not None
    assert payload["yt"] == "k8FfiCfcXEI"
    assert payload["dur"] == 280.0
    assert len(payload["c"]) == 3
    assert payload["c"][1][2] == "Mt. Eden Climb"
    # Verify decoded delta coordinates never enter 400 m permanent home privacy exclusion
    la, lo = 0, 0
    from agvs_core.telemetry_gpx import haversine_m
    for d in payload["d"]:
        la += d[0]
        lo += d[1]
        assert haversine_m(la / 100_000.0, lo / 100_000.0, mock_lat, mock_lon) >= 399.0


