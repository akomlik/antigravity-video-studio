"""
tests/test_fit_speed_truth.py

Unit and integration tests for Garmin `.FIT` Ground-Truth Speed & Lap Precedence
(defeating Strava's 5-second `velocity_smooth` peak-shaving filter and 1-tick GPS lat/lon jumps).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from agvs_core.athlete_zones import compute_segment_summary_stats
from agvs_core.ride_combiner import write_combined_fit
from agvs_core.telemetry_gpx import (
    MPS_TO_MPH,
    load_gpx_track,
    load_project_telemetry,
    parse_garmin_fit_file,
    parse_gpx_laps,
    parse_gpx_with_summary,
    sanitize_1hz_speed_mps,
)

REAL_RIDE_DIR = Path("/Users/akomlik/Movies/2026/2026-12-28_Last_Ride_Z4_Intervals")
REAL_COMBINED_FIT = REAL_RIDE_DIR / "Full-ride-combined.fit"
REAL_PALM_SPRINGS_GPX = REAL_RIDE_DIR / "Palm_Springs.gpx"


def _build_descent_peak_records(t0: dt.datetime, *, inject_teleport_spike: bool = False) -> list[dict[str, Any]]:
    """
    Reproduces Alexander's monotonic 9-second acceleration to 45.73 mph (held for 2s)
    followed by touching the brakes for slower cars ahead:
      41.99 -> 42.33 -> 43.35 -> 44.06 -> 44.79 -> 45.42 -> 45.73 -> 45.73 -> 44.02 -> 43.14 -> 42.75 mph
    Note: A 5-second rolling window average across [44.79, 45.42, 45.73, 45.73, 44.02] shaves this down to 45.14..45.2 mph!
    """
    mph_profile = [
        38.50, 39.80, 41.10, 41.99, 42.33, 42.87, 43.35, 43.60,
        44.06, 44.79, 45.42, 45.73, 45.73, 44.02, 43.14, 42.75,
        42.98, 43.14, 42.50, 41.20, 40.10, 39.40,
    ]
    if inject_teleport_spike:
        # Impossible 1-tick GPS teleportation jump (+36 mph in 1s) at index 3
        mph_profile[3] = 78.50

    lat, lon = 33.8500000, -116.5750000
    cum_m = 0.0
    ele_m = 360.0
    recs: list[dict[str, Any]] = []
    for idx, mph in enumerate(mph_profile):
        mps = round(mph / MPS_TO_MPH, 3)
        if idx > 0:
            step_m = min(mps, 22.0)
            cum_m += step_m
            lat += step_m / 111320.0
            ele_m -= 1.1
        recs.append({
            "utc": t0 + dt.timedelta(seconds=idx),
            "lat": round(lat, 7),
            "lon": round(lon, 7),
            "ele_m": round(ele_m, 2),
            "dist_m": round(cum_m, 2),
            "speed_mps": mps,
            "power": 45 if mph > 43.0 else 130,
            "hr": 123,
            "cad": 0 if mph > 43.0 else 82,
            "temp_c": 21,
            "stamina": 74,
            "stamina_potential": 78,
            "perf_cond": 2,
        })
    return recs


def test_synthetic_45_73_mph_2s_peak_preserved_and_1tick_spike_discarded(tmp_path: Path) -> None:
    t0 = dt.datetime(2026, 12, 29, 23, 19, 0, tzinfo=dt.timezone.utc)
    recs = _build_descent_peak_records(t0, inject_teleport_spike=True)

    # Confirm Strava's 5-second rolling-window formula shaves the clean 45.73 mph peak down to ~45.1-45.2 mph
    clean_recs_ref = _build_descent_peak_records(t0, inject_teleport_spike=False)
    clean_mph_series = [r["speed_mps"] * MPS_TO_MPH for r in clean_recs_ref]
    rolling_5s_max = max(sum(clean_mph_series[i : i + 5]) / 5.0 for i in range(len(clean_mph_series) - 4))
    assert 45.1 <= round(rolling_5s_max, 1) <= 45.2

    # 1. Spike-sanity check removes the 78.5 mph 1-tick teleportation spike while preserving 45.73 mph 1:1
    sanitized_mps = sanitize_1hz_speed_mps([r["speed_mps"] for r in recs], [r["utc"] for r in recs])
    sanitized_mph = [round(v * MPS_TO_MPH, 2) for v in sanitized_mps]
    assert max(sanitized_mph) == pytest.approx(45.73, abs=0.02)
    assert sanitized_mph[3] < 43.0  # 78.5 mph 1-tick spike cleanly repaired!
    assert sanitized_mph[11] == pytest.approx(45.73, abs=0.02)
    assert sanitized_mph[12] == pytest.approx(45.73, abs=0.02)

    # 2. Write synthetic .FIT + companion GPX (with NO <speed> tag and slightly noisy lat/lon)
    fit_path = tmp_path / "descent.fit"
    lap_obj = {
        "start_time_utc": recs[0]["utc"],
        "end_time_utc": recs[-1]["utc"],
        "elapsed_time_s": float(len(recs) - 1),
        "timer_time_s": float(len(recs) - 1),
        "duration_s": float(len(recs) - 1),
        "distance_m": recs[-1]["dist_m"],
        "avg_speed_mps": recs[-1]["dist_m"] / float(len(recs) - 1),
        "max_speed_mps": 45.73 / MPS_TO_MPH,
        "avg_power_w": 65,
        "max_power_w": 130,
        "normalized_power_w": 75,
        "avg_hr_bpm": 123,
        "max_hr_bpm": 125,
        "avg_cadence": 40,
        "max_cadence": 82,
        "total_ascent_m": 0,
        "total_descent_m": 23,
        "start_lat": recs[0]["lat"],
        "start_lon": recs[0]["lon"],
        "end_lat": recs[-1]["lat"],
        "end_lon": recs[-1]["lon"],
        "lap_trigger": "manual",
    }
    write_combined_fit(
        {
            "start_time_utc": recs[0]["utc"],
            "end_time_utc": recs[-1]["utc"],
            "total_elapsed_time_s": float(len(recs) - 1),
            "total_timer_time_s": float(len(recs) - 1),
            "total_distance_m": recs[-1]["dist_m"],
            "max_speed_mps": 45.73 / MPS_TO_MPH,
            "records": recs,
            "laps": [lap_obj],
        },
        fit_path,
    )

    gpx_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="StravaNoSpeedExt"><trk><trkseg>',
    ]
    for r in clean_recs_ref:
        gpx_lines.append(
            f'<trkpt lat="{r["lat"]:.7f}" lon="{r["lon"]:.7f}">'
            f'<ele>{r["ele_m"]:.1f}</ele>'
            f'<time>{r["utc"].strftime("%Y-%m-%dT%H:%M:%SZ")}</time>'
            "</trkpt>"
        )
    gpx_lines.append("</trkseg></trk></gpx>")
    gpx_path = tmp_path / "strava_export.gpx"
    gpx_path.write_text("\n".join(gpx_lines), encoding="utf-8")

    # 3. Load GPX track — auto-fuses sibling .FIT ground-truth 1Hz speed!
    pts = load_gpx_track(gpx_path)
    assert len(pts) == len(clean_recs_ref)
    assert all(p["speed_source"] == "garmin_fit" for p in pts)
    assert max(p["spd_mph_exact"] for p in pts) == pytest.approx(45.73, abs=0.02)
    assert max(p["spd_mph"] for p in pts) == 45.7
    assert pts[11]["spd_mph"] == 45.7 and pts[12]["spd_mph"] == 45.7
    assert pts[11]["stamina"] == 74

    # 4. Lap Summary Card (`compute_segment_summary_stats`) preserves 45.73 mph (-> Max 45.7 mph, NOT 45.2 mph!)
    stats = compute_segment_summary_stats(pts, 0, len(pts) - 1)
    assert round(stats["max_spd_mph"], 1) == 45.7
    assert stats["max_spd_mph"] == pytest.approx(45.73, abs=0.02)


def test_garmin_fit_cache_autodiscovery_and_strava_smoothing_delta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agvs_core.strava_intel as si
    import agvs_core.telemetry_gpx as tgpx

    fake_cache = tmp_path / "garmin_fit_cache"
    fake_cache.mkdir()
    proj_dir = tmp_path / "2026-12-29_Tram_Way_Descent"
    proj_dir.mkdir()

    t0 = dt.datetime(2026, 12, 29, 23, 19, 0, tzinfo=dt.timezone.utc)
    recs = _build_descent_peak_records(t0, inject_teleport_spike=False)
    cached_fit = fake_cache / "99999999.fit"
    write_combined_fit(
        {
            "start_time_utc": recs[0]["utc"],
            "end_time_utc": recs[-1]["utc"],
            "total_elapsed_time_s": float(len(recs) - 1),
            "total_timer_time_s": float(len(recs) - 1),
            "total_distance_m": recs[-1]["dist_m"],
            "max_speed_mps": 45.73 / MPS_TO_MPH,
            "records": recs,
            "laps": [
                {
                    "start_time_utc": recs[0]["utc"],
                    "end_time_utc": recs[-1]["utc"],
                    "elapsed_time_s": float(len(recs) - 1),
                    "timer_time_s": float(len(recs) - 1),
                    "duration_s": float(len(recs) - 1),
                    "distance_m": recs[-1]["dist_m"],
                    "avg_speed_mps": recs[-1]["dist_m"] / float(len(recs) - 1),
                    "max_speed_mps": 45.73 / MPS_TO_MPH,
                    "lap_trigger": "manual",
                }
            ],
        },
        cached_fit,
    )

    monkeypatch.setattr(tgpx, "GARMIN_FIT_CACHE_DIR", fake_cache)
    monkeypatch.setattr(si, "GARMIN_FIT_CACHE_DIR", fake_cache)

    # GPX in project_dir has NO local .fit file and NO <speed> tags -> must auto-discover from GARMIN_FIT_CACHE_DIR!
    gpx_lines = ['<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1"><trk><trkseg>']
    for r in recs:
        gpx_lines.append(
            f'<trkpt lat="{r["lat"]:.7f}" lon="{r["lon"]:.7f}"><ele>{r["ele_m"]:.1f}</ele>'
            f'<time>{r["utc"].strftime("%Y-%m-%dT%H:%M:%SZ")}</time></trkpt>'
        )
    gpx_lines.append("</trkseg></trk></gpx>")
    (proj_dir / "ride.gpx").write_text("\n".join(gpx_lines), encoding="utf-8")

    pts, _, _ = parse_gpx_with_summary(proj_dir / "ride.gpx")
    assert pts[11]["speed_source"] == "garmin_fit"
    assert max(p["spd_mph_exact"] for p in pts) == pytest.approx(45.73, abs=0.02)

    # Mock Strava returning 5s-smoothed max_speed = 20.2 m/s (45.19 mph)
    fake_detail = {
        "id": 21515941931,
        "name": "Tram Way Descent Test",
        "sport_type": "Ride",
        "start_date_local": "2026-12-29T15:19:00Z",
        "start_date": "2026-12-29T23:19:00Z",
        "distance": 420.0,
        "total_elevation_gain": 0.0,
        "moving_time": 21,
        "elapsed_time": 21,
        "max_speed": 20.2,  # Strava's 5s rolling-window velocity_smooth = 45.19 mph!
        "segment_efforts": [],
    }
    monkeypatch.setattr(si, "find_activity_by_date_or_recent", lambda **_kw: fake_detail)
    (proj_dir / "project_manifest.json").write_text(
        json.dumps(
            {
                "project_name": proj_dir.name,
                "detected_genre": "cycling_ride",
                "gpx_file": "ride.gpx",
                "media_inventory": [],
            }
        ),
        encoding="utf-8",
    )

    matched = si.match_segments_to_clips(str(proj_dir), include_all_segments=True)
    assert matched["garmin_fit_fused"] is True
    assert matched["garmin_fit_file"] == "99999999.fit"
    assert matched["max_speed_source"] == "garmin_fit"
    assert matched["garmin_fit_max_speed_mph"] == pytest.approx(45.73, abs=0.02)
    assert matched["strava_max_speed_mph"] == pytest.approx(45.19, abs=0.02)
    assert matched["strava_5s_smoothing_delta_mph"] == pytest.approx(0.54, abs=0.03)


@pytest.mark.skipif(not REAL_COMBINED_FIT.exists(), reason="Real 2026-12-28_Last_Ride_Z4_Intervals media folder not mounted")
def test_real_2026_12_28_full_ride_combined_fit_and_gpx_ground_truth() -> None:
    fit_data = parse_garmin_fit_file(REAL_COMBINED_FIT)
    laps = fit_data["laps"]

    # 1. Exact 13 laps with fitfiletools `lap.timestamp <= lap.start_time` bug fixed!
    assert len(laps) == 13
    for lp in laps:
        assert lp["end_time_utc"] > lp["start_time_utc"]

    # 2. Lap 5: 10:00 (600.5s) Z4 interval @ 221W avg
    lap5 = laps[4]
    assert lap5["lap_number"] == 5
    assert lap5["duration_s"] == pytest.approx(600.464, abs=0.2)
    assert lap5["avg_power_w"] == 221

    # 3. Lap 10: Tram Way descent — 152.8s moving timer, 35.83 mph avg, 45.73 mph max!
    lap10 = laps[9]
    assert lap10["lap_number"] == 10
    assert lap10["duration_s"] == pytest.approx(152.785, abs=0.1)
    assert lap10["avg_speed_mph"] == pytest.approx(35.83, abs=0.05)
    assert lap10["max_speed_mph"] == pytest.approx(45.73, abs=0.02)
    assert lap10["end_time_utc"] == lap10["start_time_utc"] + dt.timedelta(seconds=lap10["elapsed_time_s"])

    # 4. Palm_Springs.gpx + Full-ride-combined.fit fusion:
    #    Eliminates old fake 48.1 mph lat/lon duplicate-fix spike at 23:17:46Z AND preserves true 45.73 mph at 23:19:11Z!
    if REAL_PALM_SPRINGS_GPX.exists():
        gpx_laps = parse_gpx_laps(REAL_PALM_SPRINGS_GPX)
        assert len(gpx_laps) == 13
        assert gpx_laps[9]["max_speed_mph"] == pytest.approx(45.73, abs=0.02)

        pts, tot_km, _ = parse_gpx_with_summary(REAL_PALM_SPRINGS_GPX)
        assert tot_km > 50.0
        best_pt = max(pts, key=lambda p: p["spd_mph_exact"])
        assert best_pt["spd_mph_exact"] == pytest.approx(45.73, abs=0.02)
        assert best_pt["spd_mph"] == 45.7
        assert best_pt["time"] in (
            dt.datetime(2026, 12, 29, 23, 19, 11, tzinfo=dt.timezone.utc),
            dt.datetime(2026, 12, 29, 23, 19, 12, tzinfo=dt.timezone.utc),
        )

        tel = load_project_telemetry(REAL_RIDE_DIR)
        assert tel["speed_source"] == "garmin_fit"
        assert tel["max_speed_mph"] == pytest.approx(45.73, abs=0.02)
        assert len(tel["laps"]) == 13
