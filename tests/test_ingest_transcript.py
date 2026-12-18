"""Unit tests for Strava 1Hz GPX auto-fetch and synchronized multi-camera `transcript.md` generation during `/ingest-media`."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from agvs_core.roadtrip_offline import render_synchronized_project_transcript_md
from agvs_core.storage_hygiene import RECIPE_EXACT_FILENAMES
from agvs_core.strava_intel import fetch_and_write_strava_gpx
from agvs_core.telemetry_gpx import parse_gpx_with_summary


def test_transcript_md_is_protected_gdrive_recipe() -> None:
    assert "transcript.md" in RECIPE_EXACT_FILENAMES


def test_fetch_and_write_strava_gpx_roundtrips_1hz_telemetry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "2026-12-17_CV_Link_Opener"
    proj.mkdir()

    def _fake_find_act(*, activity_id: Any = None, date: Any = None, **_: Any) -> dict[str, Any]:
        assert date == "2026-12-17"
        return {
            "id": 21383182207,
            "name": "Post Mexico trip CV Link opener",
            "sport_type": "Ride",
            "start_date": "2026-12-17T21:47:01Z",
        }

    def _fake_strava_get(path: str, params: Any = None) -> dict[str, Any]:
        assert path == "/activities/21383182207/streams"
        return {
            "time": {"data": [0, 5, 10]},
            "latlng": {"data": [[33.847638, -116.550870], [33.847900, -116.551200], [33.848200, -116.551600]]},
            "altitude": {"data": [183.0, 184.2, 185.5]},
            "watts": {"data": [145, 188, 210]},
            "heartrate": {"data": [112, 128, 134]},
            "cadence": {"data": [78, 84, 86]},
        }

    monkeypatch.setattr("agvs_core.strava_intel.find_activity_by_date_or_recent", _fake_find_act)
    monkeypatch.setattr("agvs_core.strava_intel.strava_get", _fake_strava_get)

    gpx_path = fetch_and_write_strava_gpx(proj)
    assert gpx_path is not None and gpx_path.exists()
    assert gpx_path.name == "Post_Mexico_trip_CV_Link_opener.gpx"

    pts, tot_km, _ = parse_gpx_with_summary(gpx_path)
    assert len(pts) == 3
    assert tot_km > 0.0
    assert pts[1]["power"] == 188
    assert pts[2]["hr"] == 134


def test_render_synchronized_transcript_merges_telemetry_and_dedups_multicam(tmp_path: Path) -> None:
    studio = tmp_path / "studio"
    proj = tmp_path / "Movies" / "2026" / "2026-12-17_CV_Link_Opener"
    proj.mkdir(parents=True)

    t0 = dt.datetime(2026, 12, 17, 21, 47, 0, tzinfo=dt.timezone.utc)
    gpx_points = [
        {
            "time": t0 + dt.timedelta(seconds=i * 60),
            "lat": 33.8476 + i * 0.01,
            "lon": -116.5508 - i * 0.01,
            "dist_km": round(i * 0.5, 2),
            "dist_mi": round(i * 0.5 * 0.621371, 2),
            "speed_kmh": 30.0,
            "spd_mph": 18.6,
            "gradient_pct": 2.4,
            "power": 175,
            "hr": 136,
        }
        for i in range(20)
    ]

    # DJI and BleeqUP overlap at 21:57:10Z (10 min into ride); DJI Mic Mini should win primary slot!
    media_items = [
        {
            "filename": "DJI_20261217135700_0005_D.MP4",
            "media_type": "video",
            "source_device": "DJI_Osmo_Action_5_Pro",
            "creation_time_utc": "2026-12-17T21:57:00Z",
            "duration_s": 60.0,
        },
        {
            "filename": "VIDEO_1797544625000.MP4",
            "media_type": "video",
            "source_device": "BleeqUP_Ranger_AI",
            "creation_time_utc": "2026-12-17T21:57:05Z",
            "duration_s": 60.0,
        },
        {
            "filename": "IMG_0163.MOV",
            "media_type": "video",
            "source_device": "iPhone_15_Pro",
            "creation_time_utc": "2026-12-17T22:02:00Z",
            "duration_s": 25.0,
        },
    ]
    transcripts = {
        "VIDEO_1797544625000.MP4": {
            "language": "en",
            "segments": [
                {"start_s": 5.0, "end_s": 11.0, "text": "Zone 2 target feels smooth on this CV Link ramp."},
            ],
            "full_text": "Zone 2 target feels smooth on this CV Link ramp.",
        },
        "DJI_20261217135700_0005_D.MP4": {
            "language": "en",
            "segments": [
                {"start_s": 10.0, "end_s": 16.0, "text": "Zone 2 target feels super smooth on this CV Link ramp."},
            ],
            "full_text": "Zone 2 target feels super smooth on this CV Link ramp.",
        },
        "IMG_0163.MOV": {
            "language": "en",
            "segments": [
                {"start_s": 2.0, "end_s": 6.5, "text": "Quick water stop at the trailhead turnaround."},
            ],
            "full_text": "Quick water stop at the trailhead turnaround.",
        },
    }

    md_out = render_synchronized_project_transcript_md(
        proj,
        transcripts=transcripts,
        media_items=media_items,
        gpx_points=gpx_points,
        gpx_file_name="Post_Mexico_trip_CV_Link_opener.gpx",
        studio_root=studio,
    )
    assert md_out.exists()
    cat_md = studio / "04_Project_Catalog" / "2026" / "2026-12-17_CV_Link_Opener" / "transcript.md"
    assert cat_md.exists()

    text = md_out.read_text(encoding="utf-8")
    # 2 deduplicated chronological utterances in Section 1, 3 raw clips in Section 2
    assert "`2` chronological utterances" in text
    assert "Zone 2 target feels super smooth on this CV Link ramp." in text
    assert "Simultaneous angle: `VIDEO_1797544625000.MP4`" in text
    assert "175 W" in text
    assert "136 bpm" in text
    assert "mi 3.11" in text
    assert "Quick water stop at the trailhead turnaround." in text


def test_sanitize_whisper_segments_collapses_wind_loops_and_sfx_markers() -> None:
    from agvs_core.roadtrip_offline import _sanitize_whisper_segments

    raw = [
        {"start_s": 0.0, "end_s": 1.0, "text": "*shrie*"},
        {"start_s": 1.0, "end_s": 4.0, "text": "*shrie* Alright, I should not get lost again."},
        {"start_s": 10.0, "end_s": 13.0, "text": "And we're about to kick the sprints."},
        *[
            {"start_s": 13.0 + i * 2.0, "end_s": 15.0 + i * 2.0, "text": "And we're about to kick the sprints."}
            for i in range(25)
        ],
        {"start_s": 70.0, "end_s": 74.0, "text": "i'll see you in the next couple of minutes"},
        {"start_s": 75.0, "end_s": 79.0, "text": "*music* *music* *music*"},
        {"start_s": 80.0, "end_s": 85.0, "text": "Let's take some. Let's take some. Let's take some. Let's take some."},
    ]
    cleaned = _sanitize_whisper_segments(raw)
    assert [s["text"] for s in cleaned] == [
        "Alright, I should not get lost again.",
        "And we're about to kick the sprints.",
        "Let's take some.",
    ]

