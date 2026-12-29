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
    encode_payload_to_hash_token,
    extract_project_video_sync_metadata,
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
    assert len(simp) >= 3
    assert max_ele >= 158.0


def test_privacy_trim_strips_start_end_and_permanent_home_zone() -> None:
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
