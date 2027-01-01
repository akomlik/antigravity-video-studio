"""
tests/test_ride_combiner.py

Unit and integration tests for `agvs_core.ride_combiner` (`agvs-combine-rides` / `/combine-rides`):
  - Out-of-order mixed `.fit` + `.tcx` + `.gpx` inputs + 0-distance dummy ConnectIQ file
  - Chronological auto-ordering (1st, 2nd, 3rd) regardless of filename order
  - Continuous cumulative distance re-accumulation across split boundaries
  - 100% Lap preservation (plus clean synthesized split lap for un-lapped GPX segments)
  - Binary `.FIT` CRC-enforced `fitdecode` round-trip & 1Hz `.GPX` `<gpxdata:lap>` round-trip
  - 45.73 mph 2-second monotonic speed peak preservation
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import fitdecode
import pytest

from agvs_core.ride_combiner import (
    combine_ride_files,
    discover_split_ride_files,
    main as ride_combiner_cli_main,
    write_combined_fit,
)
from agvs_core.telemetry_gpx import (
    GARMIN_FIT_CACHE_DIR,
    MPS_TO_MPH,
    parse_garmin_fit_file,
    parse_gpx_laps,
    parse_gpx_with_summary,
)


def _write_sample_tcx_part1(path: Path, t0: dt.datetime) -> Path:
    """Writes Part 1 (.tcx) with 2 explicit <Lap> blocks (~400m each, 800m total)."""
    laps_xml: list[str] = []
    lat, lon = 33.8460000, -116.5510000
    cum_m = 0.0
    cur_t = t0
    for lap_idx in range(2):
        lap_start_iso = cur_t.strftime("%Y-%m-%dT%H:%M:%SZ")
        tps_xml: list[str] = []
        lap_start_m = cum_m
        pwr_val = 155 if lap_idx == 0 else 190
        spd_mps = 8.0 if lap_idx == 0 else 9.0
        for s in range(50):
            if s > 0 or lap_idx > 0:
                cum_m += spd_mps
                lat += spd_mps / 111320.0
            ts_iso = cur_t.strftime("%Y-%m-%dT%H:%M:%SZ")
            tps_xml.append(
                f"""          <Trackpoint>
            <Time>{ts_iso}</Time>
            <Position><LatitudeDegrees>{lat:.7f}</LatitudeDegrees><LongitudeDegrees>{lon:.7f}</LongitudeDegrees></Position>
            <AltitudeMeters>{180.0 + lap_idx * 5.0 + s * 0.1:.1f}</AltitudeMeters>
            <DistanceMeters>{cum_m:.2f}</DistanceMeters>
            <HeartRateBpm><Value>{118 + lap_idx * 10}</Value></HeartRateBpm>
            <Cadence>84</Cadence>
            <Extensions><TPX xmlns="http://www.garmin.com/xmlschemas/ActivityExtension/v2"><Speed>{spd_mps:.3f}</Speed><Watts>{pwr_val}</Watts></TPX></Extensions>
          </Trackpoint>"""
            )
            cur_t += dt.timedelta(seconds=1)
        lap_dist = cum_m - lap_start_m
        laps_xml.append(
            f"""      <Lap StartTime="{lap_start_iso}">
        <TotalTimeSeconds>50.0</TotalTimeSeconds>
        <DistanceMeters>{lap_dist:.2f}</DistanceMeters>
        <MaximumSpeed>{spd_mps:.3f}</MaximumSpeed>
        <AverageHeartRateBpm><Value>{118 + lap_idx * 10}</Value></AverageHeartRateBpm>
        <MaximumHeartRateBpm><Value>{122 + lap_idx * 10}</Value></MaximumHeartRateBpm>
        <Cadence>84</Cadence>
        <TriggerMethod>Manual</TriggerMethod>
        <Extensions><LX xmlns="http://www.garmin.com/xmlschemas/ActivityExtension/v2"><AvgSpeed>{spd_mps:.3f}</AvgSpeed><AvgWatts>{pwr_val}</AvgWatts><MaxWatts>{pwr_val + 25}</MaxWatts></LX></Extensions>
        <Track>
{chr(10).join(tps_xml)}
        </Track>
      </Lap>"""
        )

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
  <Activities>
    <Activity Sport="Biking">
      <Id>{t0.strftime("%Y-%m-%dT%H:%M:%SZ")}</Id>
      <Notes>Morning Warmup &amp; Tempo</Notes>
{chr(10).join(laps_xml)}
    </Activity>
  </Activities>
</TrainingCenterDatabase>
"""
    path.write_text(xml, encoding="utf-8")
    return path


def _write_sample_unlapped_gpx_part2(path: Path, t0: dt.datetime) -> Path:
    """Writes Part 2 (.gpx) with NO <gpxdata:lap> tags (~600m Z4 interval @ 225W) -> combiner synthesizes 1 split lap."""
    lat, lon = 33.8540000, -116.5510000
    spd_mps = 10.0
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="TestGPX" xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">',
        "  <trk><name>Midday Z4 Interval</name><trkseg>",
    ]
    for s in range(61):
        if s > 0:
            lat += spd_mps / 111320.0
        ts_iso = (t0 + dt.timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(
            f'    <trkpt lat="{lat:.7f}" lon="{lon:.7f}">'
            f"<ele>{200.0 + s * 0.4:.1f}</ele><time>{ts_iso}</time>"
            f"<extensions><power>225</power><speed>{spd_mps:.3f}</speed>"
            "<gpxtpx:TrackPointExtension><gpxtpx:hr>142</gpxtpx:hr><gpxtpx:cad>88</gpxtpx:cad>"
            f"<gpxtpx:speed>{spd_mps:.3f}</gpxtpx:speed></gpxtpx:TrackPointExtension></extensions></trkpt>"
        )
    lines.append("  </trkseg></trk></gpx>")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _write_sample_fit_part3_with_45_73_peak(path: Path, t0: dt.datetime) -> Path:
    """Writes Part 3 (.fit) with 2 laps, Firstbeat stamina, and a 2-second 45.73 mph peak before braking."""
    mph_lap1 = [22.0] * 30
    mph_lap2 = [
        38.0, 40.5, 42.33, 43.60, 44.06, 44.79, 45.42, 45.73, 45.73, 44.02, 43.14, 42.50,
    ] + [35.0] * 18
    all_mph = mph_lap1 + mph_lap2
    lat, lon = 33.8600000, -116.5510000
    cum_m = 0.0
    recs: list[dict[str, Any]] = []
    for idx, mph in enumerate(all_mph):
        mps = round(mph / MPS_TO_MPH, 3)
        if idx > 0:
            cum_m += mps
            lat += mps / 111320.0
        recs.append({
            "utc": t0 + dt.timedelta(seconds=idx),
            "lat": round(lat, 7),
            "lon": round(lon, 7),
            "ele_m": round(320.0 - idx * 1.2, 2),
            "dist_m": round(cum_m, 2),
            "speed_mps": mps,
            "power": 180 if idx < 30 else 45,
            "hr": 134 if idx < 30 else 122,
            "cad": 85 if idx < 30 else 0,
            "temp_c": 20,
            "stamina": max(65, 85 - idx // 4),
            "stamina_potential": 86,
            "perf_cond": 3,
        })

    lap1_dist = recs[29]["dist_m"]
    lap2_dist = recs[-1]["dist_m"] - lap1_dist
    laps = [
        {
            "start_time_utc": recs[0]["utc"],
            "end_time_utc": recs[29]["utc"],
            "elapsed_time_s": 29.0,
            "timer_time_s": 29.0,
            "duration_s": 29.0,
            "distance_m": lap1_dist,
            "avg_speed_mps": lap1_dist / 29.0,
            "max_speed_mps": 22.0 / MPS_TO_MPH,
            "avg_power_w": 180,
            "max_power_w": 180,
            "avg_hr_bpm": 134,
            "max_hr_bpm": 136,
            "lap_trigger": "manual",
        },
        {
            "start_time_utc": recs[30]["utc"],
            "end_time_utc": recs[-1]["utc"],
            "elapsed_time_s": 29.0,
            "timer_time_s": 29.0,
            "duration_s": 29.0,
            "distance_m": lap2_dist,
            "avg_speed_mps": lap2_dist / 29.0,
            "max_speed_mps": 45.73 / MPS_TO_MPH,
            "avg_power_w": 45,
            "max_power_w": 90,
            "avg_hr_bpm": 122,
            "max_hr_bpm": 125,
            "lap_trigger": "session_end",
        },
    ]
    return write_combined_fit(
        {
            "start_time_utc": recs[0]["utc"],
            "end_time_utc": recs[-1]["utc"],
            "total_elapsed_time_s": 59.0,
            "total_timer_time_s": 58.0,
            "total_distance_m": recs[-1]["dist_m"],
            "max_speed_mps": 45.73 / MPS_TO_MPH,
            "records": recs,
            "laps": laps,
        },
        path,
    )


def _write_dummy_zero_distance_fit(path: Path, t0: dt.datetime) -> Path:
    """Writes a 0-distance ConnectIQ registration dummy .fit save (should be auto-skipped!)."""
    recs = [
        {
            "utc": t0 + dt.timedelta(seconds=i),
            "lat": 33.8460000,
            "lon": -116.5510000,
            "ele_m": 180.0,
            "dist_m": 0.0,
            "speed_mps": 0.0,
            "power": 0,
            "hr": 72,
        }
        for i in range(10)
    ]
    return write_combined_fit(
        {
            "start_time_utc": recs[0]["utc"],
            "end_time_utc": recs[-1]["utc"],
            "total_elapsed_time_s": 10.0,
            "total_timer_time_s": 10.0,
            "total_distance_m": 0.0,
            "max_speed_mps": 0.0,
            "records": recs,
            "laps": [
                {
                    "start_time_utc": recs[0]["utc"],
                    "end_time_utc": recs[-1]["utc"],
                    "elapsed_time_s": 10.0,
                    "timer_time_s": 10.0,
                    "duration_s": 10.0,
                    "distance_m": 0.0,
                    "avg_speed_mps": 0.0,
                    "max_speed_mps": 0.0,
                    "lap_trigger": "session_end",
                }
            ],
        },
        path,
    )


def test_combine_out_of_order_mixed_fit_tcx_gpx_and_skip_dummy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base_t = dt.datetime(2026, 12, 29, 20, 0, 0, tzinfo=dt.timezone.utc)
    # Deliberately name alphabetically opposite to chronological order!
    dummy_fit = _write_dummy_zero_distance_fit(tmp_path / "a_dummy_connectiq.fit", base_t - dt.timedelta(minutes=6))
    part3_fit = _write_sample_fit_part3_with_45_73_peak(tmp_path / "b_final_descent.fit", base_t + dt.timedelta(minutes=40))
    part2_gpx = _write_sample_unlapped_gpx_part2(tmp_path / "c_mid_z4.gpx", base_t + dt.timedelta(minutes=15))
    part1_tcx = _write_sample_tcx_part1(tmp_path / "z_morning_start.tcx", base_t)

    out_fit = tmp_path / "out" / "Combined_Master.fit"
    out_gpx = tmp_path / "out" / "Combined_Master.gpx"

    # Pass inputs in scrambled order via CLI with --json
    rc = ride_combiner_cli_main(
        [
            str(part3_fit),
            str(dummy_fit),
            str(part2_gpx),
            str(part1_tcx),
            "--no-garmin-cache",
            "--title",
            "Mixed Format Split Ride",
            "--out-fit",
            str(out_fit),
            "--out-gpx",
            str(out_gpx),
            "--json",
        ]
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)

    # 1. Dummy 0-distance save was automatically skipped with explanation
    assert len(summary["skipped_files"]) == 1
    assert summary["skipped_files"][0]["file"] == "a_dummy_connectiq.fit"
    assert "dummy_short_or_zero_distance_save" in summary["skipped_files"][0]["reason"]

    # 2. Chronological auto-ordering: 1st = z_morning_start.tcx, 2nd = c_mid_z4.gpx, 3rd = b_final_descent.fit
    assert [p["file"] for p in summary["ordered_parts"]] == [
        "z_morning_start.tcx",
        "c_mid_z4.gpx",
        "b_final_descent.fit",
    ]
    assert [p["laps_preserved"] for p in summary["ordered_parts"]] == [2, 1, 2]
    assert summary["ordered_parts"][1]["synthesized_split_lap"] is True

    # 3. 5 total laps preserved in chronological order & 45.73 mph peak preserved
    assert summary["laps_count"] == 5
    assert summary["max_speed_mph"] == pytest.approx(45.73, abs=0.02)

    # 4. Strict CRC-enforced binary .FIT round-trip via fitdecode!
    assert out_fit.exists()
    with fitdecode.FitReader(str(out_fit), check_crc=fitdecode.CrcCheck.RAISE) as fr:
        frames = [f for f in fr if isinstance(f, fitdecode.FitDataMessage)]
    assert any(f.name == "file_id" for f in frames)
    assert any(f.name == "session" for f in frames)
    assert any(f.name == "activity" for f in frames)

    roundtrip_fit = parse_garmin_fit_file(out_fit)
    assert len(roundtrip_fit["laps"]) == 5
    assert roundtrip_fit["max_speed_mph"] == pytest.approx(45.73, abs=0.02)
    # Continuous monotonic cumulative distance across all 3 files!
    dists = [r["dist_m"] for r in roundtrip_fit["records"]]
    assert dists == sorted(dists)
    assert dists[-1] > 2000.0
    assert roundtrip_fit["total_distance_m"] == pytest.approx(dists[-1], abs=2.0)
    # Firstbeat stamina survived binary FIT round-trip on Part 3 records!
    assert any(r.get("stamina") is not None for r in roundtrip_fit["records"])
    for lp in roundtrip_fit["laps"]:
        assert lp["end_time_utc"] > lp["start_time_utc"]

    # 5. GPX round-trip (standalone without .fit fusion) preserves all 5 <gpxdata:lap> blocks and 45.73 mph <gpxtpx:speed>
    assert out_gpx.exists()
    gpx_pts, _, _ = parse_gpx_with_summary(out_gpx, prefer_fit=False)
    gpx_laps = parse_gpx_laps(out_gpx)
    assert len(gpx_laps) == 5
    assert max(p["spd_mph_exact"] for p in gpx_pts) == pytest.approx(45.73, abs=0.02)


@pytest.mark.skipif(
    not (GARMIN_FIT_CACHE_DIR / "25549968182.fit").exists(),
    reason="Real 2026-12-29 cached Garmin .FIT split files not present on disk",
)
def test_real_2026_12_29_split_garmin_cache_matches_13_laps_and_45_73_mph(tmp_path: Path) -> None:
    """
    Combines Alexander's real 2026-12-29 split Garmin Edge 1040 files directly from `garmin_fit` cache:
      - `25548859884.fit` (21.5m ConnectIQ dummy save -> auto-skipped!)
      - `25548952740.fit` (#1: 20:56:14Z, 1 lap, 2.49 km)
      - `25549968182.fit` (#2: 21:06:33Z, 12 laps, 49.79 km, 45.73 mph peak)
    Verifies identical 13 laps & 52.28 km total as fitfiletools.com while fixing every lap's end_time_utc!
    """
    candidates = discover_split_ride_files(date_iso="2026-12-29", include_cache=True)
    assert len(candidates) >= 2

    out_fit = tmp_path / "Recombined_2026_12_29.fit"
    out_gpx = tmp_path / "Recombined_2026_12_29.gpx"
    bundle = combine_ride_files(candidates, out_fit_path=out_fit, out_gpx_path=out_gpx)

    assert any(sk["file"] == "25548859884.fit" for sk in bundle["skipped_files"])
    assert [p["file"] for p in bundle["ordered_parts"]] == ["25548952740.fit", "25549968182.fit"]
    assert bundle["laps_count"] == 13
    assert bundle["total_distance_km"] == pytest.approx(52.28, abs=0.05)
    assert bundle["max_speed_mph"] == pytest.approx(45.73, abs=0.02)

    rt = parse_garmin_fit_file(out_fit)
    assert len(rt["laps"]) == 13
    assert rt["laps"][4]["avg_power_w"] == 221
    assert rt["laps"][9]["duration_s"] == pytest.approx(152.785, abs=0.1)
    assert rt["laps"][9]["avg_speed_mph"] == pytest.approx(35.83, abs=0.05)
    assert rt["laps"][9]["max_speed_mph"] == pytest.approx(45.73, abs=0.02)
