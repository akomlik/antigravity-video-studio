"""
agvs_core/ride_combiner.py

Offline Multi-Format Split-Ride Combiner (`agvs-combine-rides` / `/combine-rides`):
  - Accepts `2..N` (or `1..N`) files of ANY mix of `.fit`, `.tcx`, and `.gpx`
    (or `--dir <folder>` / `--date YYYY-MM-DD` scanning `<folder>` + `garmin_fit` cache).
  - Auto-orders files `1st, 2nd, ..., Nth` chronologically by true UTC start timestamp
    (ignoring alphabetical filename order) and automatically skips empty/0-trackpoint or
    dummy ConnectIQ-registration saves (`< 50m` stationary saves), reporting exact ordering & skip reasons.
  - Monotonically merges all 1Hz records across files `1..N`, re-accumulating continuous
    cumulative `distance` (`m`) while preserving native `enhanced_speed`, `power`, `heart_rate`,
    `cadence`, `enhanced_altitude`, `temperature`, and Firstbeat stamina/performance_condition fields.
  - Preserves 100% of Lap marks across all input files in chronological order (fixing
    `fitfiletools.com`'s `lap.timestamp == session.start_time` bug by writing each lap's true
    `end_time = start_time + total_elapsed_time`, preserving `manual` vs `session_end` triggers,
    and synthesizing a clean lap boundary for any un-lapped `.gpx`/`.tcx` segment).
  - Writes BOTH a standards-compliant binary Garmin `.fit` file (14-byte header + CRC-16 +
    `file_id`, `record`, `lap`, `session`, `activity` messages + file CRC-16) AND a rich 1Hz
    `.gpx` file (`<power>`, `<speed>`, `<gpxtpx:TrackPointExtension>`, `<gpxdata:lap>`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import struct
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

from agvs_core.telemetry_gpx import (
    GARMIN_FIT_CACHE_DIR,
    MPS_TO_KMH,
    MPS_TO_MPH,
    _peek_fit_time_created,
    haversine_m,
    parse_garmin_fit_file,
    parse_gpx_laps,
    sanitize_1hz_speed_mps,
)

FIT_EPOCH_OFFSET = 631065600  # Seconds between 1970-01-01T00:00:00Z and 1989-12-31T00:00:00Z
DEG_TO_SEMICIRCLES = 2147483648.0 / 180.0

_LAP_TRIGGER_TO_FIT_ENUM: dict[str, int] = {
    "manual": 0,
    "time": 1,
    "distance": 2,
    "position_start": 3,
    "location": 3,
    "position_lap": 4,
    "position_waypoint": 5,
    "position_marked": 6,
    "session_end": 7,
    "fitness_equipment": 8,
}


@dataclass
class ParsedRidePart:
    source_path: Path
    source_format: str
    start_time_utc: Optional[dt.datetime]
    end_time_utc: Optional[dt.datetime]
    records: list[dict[str, Any]] = field(default_factory=list)
    laps: list[dict[str, Any]] = field(default_factory=list)
    total_distance_m: float = 0.0
    total_timer_time_s: float = 0.0
    total_elapsed_time_s: float = 0.0
    serial_number: Optional[int] = None
    title: Optional[str] = None
    skip_reason: Optional[str] = None


def _ensure_utc(val: dt.datetime) -> dt.datetime:
    return val.astimezone(dt.timezone.utc) if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)


def _parse_iso_utc(raw: str) -> Optional[dt.datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        return _ensure_utc(dt.datetime.fromisoformat(s.replace("Z", "+00:00")))
    except ValueError:
        return None


def _compute_elevation_ascent_descent_m(eles: list[float], hysteresis_m: float = 1.0) -> tuple[int, int]:
    if len(eles) < 2:
        return 0, 0
    anchor = eles[0]
    asc, desc = 0.0, 0.0
    for ev in eles[1:]:
        diff = ev - anchor
        if diff >= hysteresis_m:
            asc += diff
            anchor = ev
        elif diff <= -hysteresis_m:
            desc += -diff
            anchor = ev
    net = eles[-1] - eles[0]
    if net > 0 and asc < net:
        asc = net
    elif net < 0 and desc < -net:
        desc = -net
    return int(round(asc)), int(round(desc))


def _compute_normalized_power(powers: list[int]) -> Optional[int]:
    if not powers:
        return None
    win = min(30, max(1, len(powers)))
    if len(powers) < win:
        return int(round(sum(powers) / len(powers)))
    rolling = [sum(powers[i - win + 1 : i + 1]) / float(win) for i in range(win - 1, len(powers))]
    return int(round((sum(x**4 for x in rolling) / len(rolling)) ** 0.25))


def _summarize_records_as_lap(
    records: list[dict[str, Any]],
    *,
    start_utc: Optional[dt.datetime] = None,
    end_utc: Optional[dt.datetime] = None,
    lap_trigger: str = "manual",
    overrides: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    ov = overrides or {}
    st = start_utc or (records[0]["utc"] if records else dt.datetime.now(dt.timezone.utc))
    ed = end_utc or (records[-1]["utc"] if records else st)
    if ed < st:
        ed = st

    elapsed_s = float(ov.get("elapsed_time_s") or max(0.0, (ed - st).total_seconds()))
    # Moving/timer seconds: sum active intervals (<= 10s between consecutive samples) if not provided
    if ov.get("timer_time_s") is not None and float(ov["timer_time_s"]) > 0:
        timer_s = float(ov["timer_time_s"])
    elif len(records) >= 2:
        act_s = 0.0
        for idx in range(1, len(records)):
            gap = (records[idx]["utc"] - records[idx - 1]["utc"]).total_seconds()
            if 0.0 < gap <= 10.0:
                act_s += gap
        timer_s = act_s if act_s > 0.0 else elapsed_s
    else:
        timer_s = elapsed_s

    if ov.get("distance_m") is not None and float(ov["distance_m"]) > 0:
        dist_m = float(ov["distance_m"])
    elif len(records) >= 2 and records[0].get("dist_m") is not None and records[-1].get("dist_m") is not None:
        dist_m = max(0.0, float(records[-1]["dist_m"]) - float(records[0]["dist_m"]))
    else:
        dist_m = 0.0
        for idx in range(1, len(records)):
            r0, r1 = records[idx - 1], records[idx]
            if r0.get("lat") is not None and r1.get("lat") is not None:
                dist_m += haversine_m(r0["lat"], r0["lon"], r1["lat"], r1["lon"])

    spds = [float(r["speed_mps"]) for r in records if r.get("speed_mps") is not None]
    avg_mps = float(ov["avg_speed_mps"]) if ov.get("avg_speed_mps") is not None else ((dist_m / timer_s) if timer_s > 0 else 0.0)
    rec_max_mps = max(spds, default=0.0)
    ov_max_mps = float(ov["max_speed_mps"]) if ov.get("max_speed_mps") is not None else 0.0
    max_mps = max(ov_max_mps, rec_max_mps, avg_mps if dist_m > 0 else 0.0)

    pwrs = [int(r["power"]) for r in records if r.get("power") is not None]
    hrs = [int(r["hr"]) for r in records if r.get("hr")]
    cads = [int(r["cad"]) for r in records if r.get("cad") is not None]
    eles = [float(r["ele_m"]) for r in records if r.get("ele_m") is not None]
    asc_m, desc_m = _compute_elevation_ascent_descent_m(eles)

    avg_pwr = ov.get("avg_power_w") if ov.get("avg_power_w") is not None else (int(round(sum(pwrs) / len(pwrs))) if pwrs else None)
    max_pwr = ov.get("max_power_w") if ov.get("max_power_w") is not None else (max(pwrs) if pwrs else None)
    np_pwr = ov.get("normalized_power_w") if ov.get("normalized_power_w") is not None else _compute_normalized_power(pwrs)
    avg_hr = ov.get("avg_hr_bpm") if ov.get("avg_hr_bpm") is not None else (int(round(sum(hrs) / len(hrs))) if hrs else None)
    max_hr = ov.get("max_hr_bpm") if ov.get("max_hr_bpm") is not None else (max(hrs) if hrs else None)
    avg_cad = ov.get("avg_cadence") if ov.get("avg_cadence") is not None else (int(round(sum(cads) / len(cads))) if cads else None)
    max_cad = ov.get("max_cadence") if ov.get("max_cadence") is not None else (max(cads) if cads else None)

    s_lat = ov.get("start_lat") if ov.get("start_lat") is not None else next((r["lat"] for r in records if r.get("lat") is not None), None)
    s_lon = ov.get("start_lon") if ov.get("start_lon") is not None else next((r["lon"] for r in records if r.get("lon") is not None), None)
    e_lat = ov.get("end_lat") if ov.get("end_lat") is not None else next((r["lat"] for r in reversed(records) if r.get("lat") is not None), None)
    e_lon = ov.get("end_lon") if ov.get("end_lon") is not None else next((r["lon"] for r in reversed(records) if r.get("lon") is not None), None)

    return {
        "start_time_utc": st,
        "end_time_utc": ed,
        "elapsed_time_s": round(elapsed_s, 3),
        "timer_time_s": round(timer_s, 3),
        "duration_s": round(timer_s, 3),
        "distance_m": round(dist_m, 2),
        "distance_km": round(dist_m / 1000.0, 3),
        "distance_mi": round(dist_m / 1609.344, 3),
        "avg_speed_mps": round(avg_mps, 3),
        "avg_speed_mph": round(avg_mps * MPS_TO_MPH, 2),
        "avg_speed_kmh": round(avg_mps * MPS_TO_KMH, 2),
        "max_speed_mps": round(max_mps, 3),
        "max_speed_mph": round(max_mps * MPS_TO_MPH, 2),
        "max_speed_kmh": round(max_mps * MPS_TO_KMH, 2),
        "avg_power_w": avg_pwr,
        "max_power_w": max_pwr,
        "normalized_power_w": np_pwr,
        "avg_hr_bpm": avg_hr,
        "max_hr_bpm": max_hr,
        "avg_cadence": avg_cad,
        "max_cadence": max_cad,
        "total_ascent_m": ov.get("total_ascent_m") if ov.get("total_ascent_m") is not None else asc_m,
        "total_descent_m": ov.get("total_descent_m") if ov.get("total_descent_m") is not None else desc_m,
        "start_lat": s_lat,
        "start_lon": s_lon,
        "end_lat": e_lat,
        "end_lon": e_lon,
        "lap_trigger": str(ov.get("lap_trigger") or lap_trigger or "manual"),
    }


def _parse_tcx_part(tcx_path: Path) -> ParsedRidePart:
    root = ET.parse(tcx_path).getroot()
    raw_records: list[dict[str, Any]] = []
    raw_laps: list[dict[str, Any]] = []
    title: Optional[str] = None

    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag == "Notes" and elem.text and not title:
            title = elem.text.strip()
        elif tag == "Lap":
            st_utc = _parse_iso_utc(elem.attrib.get("StartTime", ""))
            lap_timer_s = 0.0
            lap_dist_m: Optional[float] = None
            lap_max_mps: Optional[float] = None
            lap_avg_mps: Optional[float] = None
            lap_avg_hr: Optional[int] = None
            lap_max_hr: Optional[int] = None
            lap_avg_cad: Optional[int] = None
            lap_avg_w: Optional[int] = None
            lap_max_w: Optional[int] = None
            lap_trigger = "manual"
            lap_tps: list[dict[str, Any]] = []

            for ch in elem:
                ctag = ch.tag.split("}")[-1]
                txt = (ch.text or "").strip()
                if ctag == "TotalTimeSeconds" and txt:
                    lap_timer_s = float(txt)
                elif ctag == "DistanceMeters" and txt:
                    lap_dist_m = float(txt)
                elif ctag == "MaximumSpeed" and txt:
                    lap_max_mps = float(txt)
                elif ctag == "AverageHeartRateBpm":
                    val_el = next((x for x in ch.iter() if x.tag.split("}")[-1] == "Value" and x.text), None)
                    if val_el is not None and val_el.text:
                        lap_avg_hr = int(round(float(val_el.text)))
                elif ctag == "MaximumHeartRateBpm":
                    val_el = next((x for x in ch.iter() if x.tag.split("}")[-1] == "Value" and x.text), None)
                    if val_el is not None and val_el.text:
                        lap_max_hr = int(round(float(val_el.text)))
                elif ctag == "Cadence" and txt:
                    lap_avg_cad = int(round(float(txt)))
                elif ctag == "TriggerMethod" and txt:
                    lap_trigger = txt.strip().lower()
                elif ctag == "Extensions":
                    for ext_el in ch.iter():
                        etag = ext_el.tag.split("}")[-1]
                        etxt = (ext_el.text or "").strip()
                        if not etxt:
                            continue
                        if etag == "AvgSpeed":
                            lap_avg_mps = float(etxt)
                        elif etag == "AvgWatts":
                            lap_avg_w = int(round(float(etxt)))
                        elif etag == "MaxWatts":
                            lap_max_w = int(round(float(etxt)))
                elif ctag == "Track":
                    for tp in ch:
                        if tp.tag.split("}")[-1] != "Trackpoint":
                            continue
                        rec: dict[str, Any] = {}
                        for tp_ch in tp:
                            ttag = tp_ch.tag.split("}")[-1]
                            ttxt = (tp_ch.text or "").strip()
                            if ttag == "Time" and ttxt:
                                ts = _parse_iso_utc(ttxt)
                                if ts is not None:
                                    rec["utc"] = ts
                            elif ttag == "Position":
                                for pos_ch in tp_ch:
                                    ptag = pos_ch.tag.split("}")[-1]
                                    if ptag == "LatitudeDegrees" and pos_ch.text:
                                        rec["lat"] = round(float(pos_ch.text), 7)
                                    elif ptag == "LongitudeDegrees" and pos_ch.text:
                                        rec["lon"] = round(float(pos_ch.text), 7)
                            elif ttag == "AltitudeMeters" and ttxt:
                                rec["ele_m"] = round(float(ttxt), 2)
                            elif ttag == "DistanceMeters" and ttxt:
                                rec["dist_m"] = round(float(ttxt), 2)
                            elif ttag == "HeartRateBpm":
                                val_el = next((x for x in tp_ch.iter() if x.tag.split("}")[-1] == "Value" and x.text), None)
                                if val_el is not None and val_el.text:
                                    rec["hr"] = int(round(float(val_el.text)))
                            elif ttag == "Cadence" and ttxt:
                                rec["cad"] = int(round(float(ttxt)))
                            elif ttag == "Extensions":
                                for ext_el in tp_ch.iter():
                                    etag = ext_el.tag.split("}")[-1]
                                    etxt = (ext_el.text or "").strip()
                                    if not etxt:
                                        continue
                                    if etag == "Speed":
                                        rec["speed_mps"] = float(etxt)
                                    elif etag in ("Watts", "Power"):
                                        rec["power"] = int(round(float(etxt)))
                        if "utc" in rec:
                            lap_tps.append(rec)
                            raw_records.append(rec)

            if st_utc is None and lap_tps:
                st_utc = lap_tps[0]["utc"]
            if st_utc is not None and (lap_tps or lap_timer_s > 0):
                ed_utc = (
                    max(lap_tps[-1]["utc"], st_utc + dt.timedelta(seconds=lap_timer_s))
                    if lap_tps
                    else (st_utc + dt.timedelta(seconds=lap_timer_s))
                )
                elapsed_s = max(lap_timer_s, (ed_utc - st_utc).total_seconds())
                raw_laps.append({
                    "start_time_utc": st_utc,
                    "end_time_utc": ed_utc,
                    "elapsed_time_s": elapsed_s,
                    "timer_time_s": lap_timer_s if lap_timer_s > 0 else elapsed_s,
                    "distance_m": lap_dist_m,
                    "avg_speed_mps": lap_avg_mps,
                    "max_speed_mps": lap_max_mps,
                    "avg_power_w": lap_avg_w,
                    "max_power_w": lap_max_w,
                    "avg_hr_bpm": lap_avg_hr,
                    "max_hr_bpm": lap_max_hr,
                    "avg_cadence": lap_avg_cad,
                    "lap_trigger": lap_trigger,
                })

    raw_records.sort(key=lambda r: r["utc"])
    dedup: list[dict[str, Any]] = []
    for r in raw_records:
        if dedup and dedup[-1]["utc"] == r["utc"]:
            dedup[-1].update(r)
        else:
            dedup.append(r)

    # Backfill cumulative dist_m and Haversine speed_mps where missing, then spike-sanitize
    cum_m = 0.0
    raw_spds: list[float] = []
    for idx, r in enumerate(dedup):
        hav_mps = 0.0
        if idx > 0 and r.get("lat") is not None and dedup[idx - 1].get("lat") is not None:
            d = haversine_m(dedup[idx - 1]["lat"], dedup[idx - 1]["lon"], r["lat"], r["lon"])
            dts = max(0.5, (r["utc"] - dedup[idx - 1]["utc"]).total_seconds())
            hav_mps = d / dts
            cum_m += d
        if r.get("dist_m") is None:
            r["dist_m"] = round(cum_m, 2)
        else:
            cum_m = max(cum_m, float(r["dist_m"]))
        raw_spds.append(float(r["speed_mps"]) if r.get("speed_mps") is not None else hav_mps)

    if dedup:
        clean_spds = sanitize_1hz_speed_mps(raw_spds, [r["utc"] for r in dedup])
        for idx, r in enumerate(dedup):
            r["speed_mps"] = round(clean_spds[idx], 3)

    final_laps: list[dict[str, Any]] = []
    for lp_ov in raw_laps:
        st_u, ed_u = lp_ov["start_time_utc"], lp_ov["end_time_utc"]
        sub_recs = [r for r in dedup if st_u - dt.timedelta(seconds=0.5) <= r["utc"] <= ed_u + dt.timedelta(seconds=0.5)]
        final_laps.append(_summarize_records_as_lap(sub_recs, start_utc=st_u, end_utc=ed_u, lap_trigger=lp_ov["lap_trigger"], overrides=lp_ov))

    tot_dist = max(
        (float(dedup[-1].get("dist_m") or 0.0) if dedup else 0.0),
        sum(float(l["distance_m"]) for l in final_laps),
    )
    tot_timer = sum(float(l["timer_time_s"]) for l in final_laps) or (
        (dedup[-1]["utc"] - dedup[0]["utc"]).total_seconds() if len(dedup) >= 2 else 0.0
    )
    st_all = dedup[0]["utc"] if dedup else (final_laps[0]["start_time_utc"] if final_laps else None)
    ed_all = dedup[-1]["utc"] if dedup else (final_laps[-1]["end_time_utc"] if final_laps else st_all)
    tot_el = (ed_all - st_all).total_seconds() if (st_all and ed_all) else tot_timer

    return ParsedRidePart(
        source_path=tcx_path.resolve(),
        source_format="tcx",
        start_time_utc=st_all,
        end_time_utc=ed_all,
        records=dedup,
        laps=final_laps,
        total_distance_m=round(tot_dist, 2),
        total_timer_time_s=round(tot_timer, 3),
        total_elapsed_time_s=round(tot_el, 3),
        title=title,
    )


def _parse_gpx_part(gpx_path: Path) -> ParsedRidePart:
    root = ET.parse(gpx_path).getroot()
    raw_records: list[dict[str, Any]] = []
    title: Optional[str] = None

    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag == "name" and elem.text and not title:
            title = elem.text.strip()
        elif tag == "trkpt":
            lat = float(elem.attrib["lat"])
            lon = float(elem.attrib["lon"])
            rec: dict[str, Any] = {"lat": round(lat, 7), "lon": round(lon, 7)}
            for ch in elem.iter():
                ctag = ch.tag.split("}")[-1]
                txt = (ch.text or "").strip()
                if not txt:
                    continue
                if ctag == "ele":
                    rec["ele_m"] = round(float(txt), 2)
                elif ctag == "time":
                    ts = _parse_iso_utc(txt)
                    if ts is not None:
                        rec["utc"] = ts
                elif ctag == "hr":
                    rec["hr"] = int(round(float(txt)))
                elif ctag == "cad":
                    rec["cad"] = int(round(float(txt)))
                elif ctag in ("power", "watts"):
                    rec["power"] = int(round(float(txt)))
                elif ctag == "atemp":
                    rec["temp_c"] = int(round(float(txt)))
                elif ctag == "speed":
                    rec["speed_mps"] = float(txt)
            if "utc" in rec:
                raw_records.append(rec)

    raw_records.sort(key=lambda r: r["utc"])
    dedup: list[dict[str, Any]] = []
    for r in raw_records:
        if dedup and dedup[-1]["utc"] == r["utc"]:
            dedup[-1].update(r)
        else:
            dedup.append(r)

    cum_m = 0.0
    raw_spds: list[float] = []
    for idx, r in enumerate(dedup):
        hav_mps = 0.0
        if idx > 0:
            d = haversine_m(dedup[idx - 1]["lat"], dedup[idx - 1]["lon"], r["lat"], r["lon"])
            dts = max(0.5, (r["utc"] - dedup[idx - 1]["utc"]).total_seconds())
            hav_mps = d / dts
            cum_m += d
        r["dist_m"] = round(cum_m, 2)
        raw_spds.append(float(r["speed_mps"]) if r.get("speed_mps") is not None else hav_mps)

    if dedup:
        clean_spds = sanitize_1hz_speed_mps(raw_spds, [r["utc"] for r in dedup])
        for idx, r in enumerate(dedup):
            r["speed_mps"] = round(clean_spds[idx], 3)

    gpx_laps_raw = parse_gpx_laps(gpx_path)
    final_laps: list[dict[str, Any]] = []
    for lp_ov in gpx_laps_raw:
        st_u, ed_u = lp_ov["start_time_utc"], lp_ov["end_time_utc"]
        sub_recs = [r for r in dedup if st_u - dt.timedelta(seconds=0.5) <= r["utc"] <= ed_u + dt.timedelta(seconds=0.5)]
        final_laps.append(_summarize_records_as_lap(sub_recs, start_utc=st_u, end_utc=ed_u, lap_trigger=lp_ov["lap_trigger"], overrides=lp_ov))

    act_timer_s = 0.0
    for idx in range(1, len(dedup)):
        gap = (dedup[idx]["utc"] - dedup[idx - 1]["utc"]).total_seconds()
        if 0.0 < gap <= 10.0:
            act_timer_s += gap

    st_all = dedup[0]["utc"] if dedup else None
    ed_all = dedup[-1]["utc"] if dedup else None
    tot_el = (ed_all - st_all).total_seconds() if (st_all and ed_all) else 0.0

    return ParsedRidePart(
        source_path=gpx_path.resolve(),
        source_format="gpx",
        start_time_utc=st_all,
        end_time_utc=ed_all,
        records=dedup,
        laps=final_laps,
        total_distance_m=round(cum_m, 2),
        total_timer_time_s=round(act_timer_s if act_timer_s > 0 else tot_el, 3),
        total_elapsed_time_s=round(tot_el, 3),
        title=title,
    )


def parse_ride_part(filepath: Path, *, min_distance_m: float = 50.0) -> ParsedRidePart:
    """Parses any `.fit`, `.tcx`, or `.gpx` file into a normalized `ParsedRidePart` with dummy-save flagging."""
    p = Path(filepath).expanduser().resolve()
    ext = p.suffix.lower()
    if ext == ".fit":
        fit_d = parse_garmin_fit_file(p)
        part = ParsedRidePart(
            source_path=p,
            source_format="fit",
            start_time_utc=fit_d["start_time_utc"],
            end_time_utc=fit_d["end_time_utc"],
            records=fit_d["records"],
            laps=fit_d["laps"],
            total_distance_m=float(fit_d["total_distance_m"]),
            total_timer_time_s=float(fit_d["total_timer_time_s"]),
            total_elapsed_time_s=float(fit_d["total_elapsed_time_s"]),
            serial_number=fit_d.get("serial_number"),
        )
    elif ext == ".tcx":
        part = _parse_tcx_part(p)
    elif ext == ".gpx":
        part = _parse_gpx_part(p)
    else:
        raise ValueError(f"Unsupported telemetry file format {p.suffix!r} ({p.name}); expected .fit, .tcx, or .gpx")

    has_sustained_indoor_power = bool(
        part.total_timer_time_s >= 120.0 and any((r.get("power") or 0) > 50 for r in part.records)
    )
    if len(part.records) == 0 or part.start_time_utc is None:
        part.skip_reason = "empty_0_trackpoints"
    elif part.total_distance_m < float(min_distance_m) and not has_sustained_indoor_power:
        part.skip_reason = (
            f"dummy_short_or_zero_distance_save ({part.total_distance_m:.1f}m < {min_distance_m:.0f}m, "
            f"{part.total_timer_time_s:.1f}s moving)"
        )
    return part


def _dt_to_fit_ts(val: dt.datetime) -> int:
    return max(0, int(round(_ensure_utc(val).timestamp())) - FIT_EPOCH_OFFSET)


def _deg_to_semicircles_or_inv(deg: Optional[float]) -> int:
    if deg is None:
        return 0x7FFFFFFF
    return int(round(float(deg) * DEG_TO_SEMICIRCLES))


def write_combined_fit(bundle: dict[str, Any], out_fit_path: Path) -> Path:
    """
    Encodes a merged ride bundle into a standards-compliant binary Garmin `.FIT` file
    (14-byte FIT 2.0 header + header CRC-16 + `file_id`, `record`, `lap`, `session`, `activity`
    definition/data frames + 16-bit FIT file CRC) readable offline by Garmin, Strava,
    TrainingPeaks, and `fitdecode`.
    """
    from fitdecode.utils import compute_crc  # type: ignore

    records: list[dict[str, Any]] = bundle["records"]
    laps: list[dict[str, Any]] = bundle["laps"]
    if not records:
        raise ValueError("Cannot write combined .FIT file with 0 records")

    start_utc: dt.datetime = bundle["start_time_utc"]
    end_utc: dt.datetime = bundle["end_time_utc"]
    serial_num = int(bundle.get("serial_number") or 3605142286)

    payload = bytearray()

    def _emit_def(local_num: int, global_mesg_num: int, fields: list[tuple[int, int, int]]) -> None:
        payload.append(0x40 | (local_num & 0x0F))
        payload.extend(struct.pack("<BBHB", 0, 0, global_mesg_num, len(fields)))
        for def_num, size, base_type_id in fields:
            payload.extend(struct.pack("<BBB", def_num, size, base_type_id))

    # 1. Local Mesg 0 -> file_id (Global Mesg 0)
    _emit_def(
        0,
        0,
        [
            (3, 4, 0x8C),  # serial_number (uint32z)
            (4, 4, 0x86),  # time_created (uint32)
            (1, 2, 0x84),  # manufacturer (uint16: 1 = garmin)
            (2, 2, 0x84),  # product (uint16: 3843 = edge_1040)
            (0, 1, 0x00),  # type (enum: 4 = activity)
        ],
    )
    payload.append(0x00)
    payload.extend(struct.pack("<IIHHB", serial_num, _dt_to_fit_ts(start_utc), 1, 3843, 4))

    # 2. Local Mesg 1 -> record (Global Mesg 20)
    _emit_def(
        1,
        20,
        [
            (253, 4, 0x86),  # timestamp (uint32)
            (0, 4, 0x85),    # position_lat (sint32)
            (1, 4, 0x85),    # position_long (sint32)
            (5, 4, 0x86),    # distance (uint32, scale 100)
            (73, 4, 0x86),   # enhanced_speed (uint32, scale 1000)
            (78, 4, 0x86),   # enhanced_altitude (uint32, scale 5, offset 500)
            (6, 2, 0x84),    # speed (uint16, scale 1000)
            (7, 2, 0x84),    # power (uint16)
            (3, 1, 0x02),    # heart_rate (uint8)
            (4, 1, 0x02),    # cadence (uint8)
            (13, 1, 0x01),   # temperature (sint8)
            (90, 1, 0x01),   # performance_condition (sint8)
            (137, 1, 0x02),  # stamina_potential (uint8)
            (138, 1, 0x02),  # stamina (uint8)
        ],
    )
    for r in records:
        ts_fit = _dt_to_fit_ts(r["utc"])
        lat_sc = _deg_to_semicircles_or_inv(r.get("lat"))
        lon_sc = _deg_to_semicircles_or_inv(r.get("lon"))
        dist_raw = int(round(float(r["dist_m"]) * 100.0)) if r.get("dist_m") is not None else 0xFFFFFFFF
        if r.get("speed_mps") is not None:
            enh_spd_raw = max(0, int(round(float(r["speed_mps"]) * 1000.0)))
            spd16_raw = min(0xFFFE, enh_spd_raw)
        else:
            enh_spd_raw = 0xFFFFFFFF
            spd16_raw = 0xFFFF
        ele_raw = max(0, int(round((float(r["ele_m"]) + 500.0) * 5.0))) if r.get("ele_m") is not None else 0xFFFFFFFF
        pwr_raw = max(0, min(0xFFFE, int(round(float(r["power"]))))) if r.get("power") is not None else 0xFFFF
        hr_raw = max(0, min(0xFE, int(round(float(r["hr"]))))) if r.get("hr") is not None else 0xFF
        cad_raw = max(0, min(0xFE, int(round(float(r["cad"]))))) if r.get("cad") is not None else 0xFF
        tmp_raw = max(-126, min(126, int(round(float(r["temp_c"]))))) if r.get("temp_c") is not None else 0x7F
        pc_raw = max(-126, min(126, int(round(float(r["perf_cond"]))))) if r.get("perf_cond") is not None else 0x7F
        sp_raw = max(0, min(100, int(round(float(r["stamina_potential"]))))) if r.get("stamina_potential") is not None else 0xFF
        st_raw = max(0, min(100, int(round(float(r["stamina"]))))) if r.get("stamina") is not None else 0xFF

        payload.append(0x01)
        payload.extend(
            struct.pack(
                "<IiiIIIHHBBbbBB",
                ts_fit,
                lat_sc,
                lon_sc,
                dist_raw,
                enh_spd_raw,
                ele_raw,
                spd16_raw,
                pwr_raw,
                hr_raw,
                cad_raw,
                tmp_raw,
                pc_raw,
                sp_raw,
                st_raw,
            )
        )

    # 3. Local Mesg 2 -> lap (Global Mesg 19)
    _emit_def(
        2,
        19,
        [
            (253, 4, 0x86),  # timestamp (TRUE end_time_utc!)
            (2, 4, 0x86),    # start_time
            (3, 4, 0x85),    # start_position_lat
            (4, 4, 0x85),    # start_position_long
            (5, 4, 0x85),    # end_position_lat
            (6, 4, 0x85),    # end_position_long
            (7, 4, 0x86),    # total_elapsed_time (scale 1000)
            (8, 4, 0x86),    # total_timer_time (scale 1000)
            (9, 4, 0x86),    # total_distance (scale 100)
            (110, 4, 0x86),  # enhanced_avg_speed (scale 1000)
            (111, 4, 0x86),  # enhanced_max_speed (scale 1000)
            (13, 2, 0x84),   # avg_speed (scale 1000)
            (14, 2, 0x84),   # max_speed (scale 1000)
            (19, 2, 0x84),   # avg_power
            (20, 2, 0x84),   # max_power
            (33, 2, 0x84),   # normalized_power
            (21, 2, 0x84),   # total_ascent
            (22, 2, 0x84),   # total_descent
            (254, 2, 0x84),  # message_index
            (0, 1, 0x00),    # event (9 = lap)
            (1, 1, 0x00),    # event_type (1 = stop)
            (15, 1, 0x02),   # avg_heart_rate
            (16, 1, 0x02),   # max_heart_rate
            (17, 1, 0x02),   # avg_cadence
            (18, 1, 0x02),   # max_cadence
            (24, 1, 0x00),   # lap_trigger
            (25, 1, 0x00),   # sport (2 = cycling)
            (39, 1, 0x00),   # sub_sport (7 = road)
        ],
    )
    for idx_l, lp in enumerate(laps):
        l_st = _dt_to_fit_ts(lp["start_time_utc"])
        l_ed = _dt_to_fit_ts(lp["end_time_utc"])
        el_raw = max(0, int(round(float(lp["elapsed_time_s"]) * 1000.0)))
        tm_raw = max(0, int(round(float(lp["timer_time_s"]) * 1000.0)))
        dst_raw = max(0, int(round(float(lp["distance_m"]) * 100.0)))
        avg_s_raw = max(0, int(round(float(lp["avg_speed_mps"]) * 1000.0)))
        max_s_raw = max(0, int(round(float(lp["max_speed_mps"]) * 1000.0)))
        avg_p = min(0xFFFE, int(lp["avg_power_w"])) if lp.get("avg_power_w") is not None else 0xFFFF
        max_p = min(0xFFFE, int(lp["max_power_w"])) if lp.get("max_power_w") is not None else 0xFFFF
        np_p = min(0xFFFE, int(lp["normalized_power_w"])) if lp.get("normalized_power_w") is not None else 0xFFFF
        asc_v = min(0xFFFE, max(0, int(lp["total_ascent_m"]))) if lp.get("total_ascent_m") is not None else 0xFFFF
        dsc_v = min(0xFFFE, max(0, int(lp["total_descent_m"]))) if lp.get("total_descent_m") is not None else 0xFFFF
        avg_h = min(0xFE, max(0, int(lp["avg_heart_rate"] if "avg_heart_rate" in lp else (lp.get("avg_hr_bpm") or 0)))) if lp.get("avg_hr_bpm") is not None else 0xFF
        max_h = min(0xFE, max(0, int(lp["max_hr_bpm"]))) if lp.get("max_hr_bpm") is not None else 0xFF
        avg_c = min(0xFE, max(0, int(lp["avg_cadence"]))) if lp.get("avg_cadence") is not None else 0xFF
        max_c = min(0xFE, max(0, int(lp["max_cadence"]))) if lp.get("max_cadence") is not None else 0xFF
        trig_code = _LAP_TRIGGER_TO_FIT_ENUM.get(str(lp.get("lap_trigger") or "manual").strip().lower(), 0)

        payload.append(0x02)
        payload.extend(
            struct.pack(
                "<IIiiiiIIIIIHHHHHHHHBBBBBBBBB",
                l_ed,
                l_st,
                _deg_to_semicircles_or_inv(lp.get("start_lat")),
                _deg_to_semicircles_or_inv(lp.get("start_lon")),
                _deg_to_semicircles_or_inv(lp.get("end_lat")),
                _deg_to_semicircles_or_inv(lp.get("end_lon")),
                el_raw,
                tm_raw,
                dst_raw,
                avg_s_raw,
                max_s_raw,
                min(0xFFFE, avg_s_raw),
                min(0xFFFE, max_s_raw),
                avg_p,
                max_p,
                np_p,
                asc_v,
                dsc_v,
                idx_l,
                9,
                1,
                avg_h,
                max_h,
                avg_c,
                max_c,
                trig_code,
                2,
                7,
            )
        )

    # 4. Local Mesg 3 -> session (Global Mesg 18)
    _emit_def(
        3,
        18,
        [
            (253, 4, 0x86),  # timestamp (end_time_utc)
            (2, 4, 0x86),    # start_time
            (3, 4, 0x85),    # start_position_lat
            (4, 4, 0x85),    # start_position_long
            (38, 4, 0x85),   # end_position_lat
            (39, 4, 0x85),   # end_position_long
            (7, 4, 0x86),    # total_elapsed_time (scale 1000)
            (8, 4, 0x86),    # total_timer_time (scale 1000)
            (9, 4, 0x86),    # total_distance (scale 100)
            (124, 4, 0x86),  # enhanced_avg_speed (scale 1000)
            (125, 4, 0x86),  # enhanced_max_speed (scale 1000)
            (14, 2, 0x84),   # avg_speed (scale 1000)
            (15, 2, 0x84),   # max_speed (scale 1000)
            (20, 2, 0x84),   # avg_power
            (21, 2, 0x84),   # max_power
            (34, 2, 0x84),   # normalized_power
            (22, 2, 0x84),   # total_ascent
            (23, 2, 0x84),   # total_descent
            (25, 2, 0x84),   # first_lap_index
            (26, 2, 0x84),   # num_laps
            (254, 2, 0x84),  # message_index
            (0, 1, 0x00),    # event (8 = session)
            (1, 1, 0x00),    # event_type (1 = stop)
            (5, 1, 0x00),    # sport (2 = cycling)
            (6, 1, 0x00),    # sub_sport (7 = road)
            (16, 1, 0x02),   # avg_heart_rate
            (17, 1, 0x02),   # max_heart_rate
            (18, 1, 0x02),   # avg_cadence
            (19, 1, 0x02),   # max_cadence
        ],
    )
    sess_summary = _summarize_records_as_lap(
        records,
        start_utc=start_utc,
        end_utc=end_utc,
        overrides={
            "elapsed_time_s": bundle["total_elapsed_time_s"],
            "timer_time_s": bundle["total_timer_time_s"],
            "distance_m": bundle["total_distance_m"],
            "max_speed_mps": bundle["max_speed_mps"],
        },
    )
    s_avg_mps_raw = max(0, int(round(float(sess_summary["avg_speed_mps"]) * 1000.0)))
    s_max_mps_raw = max(0, int(round(float(bundle["max_speed_mps"]) * 1000.0)))
    tot_asc = sum(int(lp.get("total_ascent_m") or 0) for lp in laps) or int(sess_summary.get("total_ascent_m") or 0)
    tot_dsc = sum(int(lp.get("total_descent_m") or 0) for lp in laps) or int(sess_summary.get("total_descent_m") or 0)

    payload.append(0x03)
    payload.extend(
        struct.pack(
            "<IIiiiiIIIIIHHHHHHHHHHBBBBBBBB",
            _dt_to_fit_ts(end_utc),
            _dt_to_fit_ts(start_utc),
            _deg_to_semicircles_or_inv(sess_summary.get("start_lat")),
            _deg_to_semicircles_or_inv(sess_summary.get("start_lon")),
            _deg_to_semicircles_or_inv(sess_summary.get("end_lat")),
            _deg_to_semicircles_or_inv(sess_summary.get("end_lon")),
            max(0, int(round(float(bundle["total_elapsed_time_s"]) * 1000.0))),
            max(0, int(round(float(bundle["total_timer_time_s"]) * 1000.0))),
            max(0, int(round(float(bundle["total_distance_m"]) * 1000.0 / 10.0))),
            s_avg_mps_raw,
            s_max_mps_raw,
            min(0xFFFE, s_avg_mps_raw),
            min(0xFFFE, s_max_mps_raw),
            min(0xFFFE, int(sess_summary["avg_power_w"])) if sess_summary.get("avg_power_w") is not None else 0xFFFF,
            min(0xFFFE, int(sess_summary["max_power_w"])) if sess_summary.get("max_power_w") is not None else 0xFFFF,
            min(0xFFFE, int(sess_summary["normalized_power_w"])) if sess_summary.get("normalized_power_w") is not None else 0xFFFF,
            min(0xFFFE, max(0, tot_asc)),
            min(0xFFFE, max(0, tot_dsc)),
            0,
            len(laps),
            0,
            8,
            1,
            2,
            7,
            min(0xFE, int(sess_summary["avg_hr_bpm"])) if sess_summary.get("avg_hr_bpm") is not None else 0xFF,
            min(0xFE, int(sess_summary["max_hr_bpm"])) if sess_summary.get("max_hr_bpm") is not None else 0xFF,
            min(0xFE, int(sess_summary["avg_cadence"])) if sess_summary.get("avg_cadence") is not None else 0xFF,
            min(0xFE, int(sess_summary["max_cadence"])) if sess_summary.get("max_cadence") is not None else 0xFF,
        )
    )

    # 5. Local Mesg 4 -> activity (Global Mesg 34)
    _emit_def(
        4,
        34,
        [
            (253, 4, 0x86),  # timestamp
            (0, 4, 0x86),    # total_timer_time (scale 1000)
            (5, 4, 0x86),    # local_timestamp
            (1, 2, 0x84),    # num_sessions
            (2, 1, 0x00),    # type (0 = manual)
            (3, 1, 0x00),    # event (26 = activity)
            (4, 1, 0x00),    # event_type (1 = stop)
        ],
    )
    end_fit_ts = _dt_to_fit_ts(end_utc)
    payload.append(0x04)
    payload.extend(
        struct.pack(
            "<IIIHBBB",
            end_fit_ts,
            max(0, int(round(float(bundle["total_timer_time_s"]) * 1000.0))),
            end_fit_ts,
            1,
            0,
            26,
            1,
        )
    )

    data_bytes = bytes(payload)
    hdr_12 = struct.pack("<BBHI4s", 14, 0x20, 2132, len(data_bytes), b".FIT")
    hdr_14 = hdr_12 + struct.pack("<H", compute_crc(hdr_12))
    file_crc = struct.pack("<H", compute_crc(hdr_14 + data_bytes))

    out_p = Path(out_fit_path).expanduser().resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_p.with_suffix(".fit.tmp")
    tmp_p.write_bytes(hdr_14 + data_bytes + file_crc)
    tmp_p.replace(out_p)
    return out_p


def write_combined_gpx(
    bundle: dict[str, Any],
    out_gpx_path: Path,
    *,
    title: Optional[str] = None,
    privacy_trim: bool = True,
    geofences: Optional[list[tuple[float, float, float]]] = None,
) -> Path:
    """
    Writes a rich Garmin/Cluetrust GPX 1.1 file containing 1Hz `<power>`, `<speed>`,
    `<gpxtpx:TrackPointExtension>` (`atemp`, `hr`, `cad`, `speed`), and `<gpxdata:lap>` summaries.
    When `privacy_trim=True` (default), automatically clips `<trkpt>` endpoints & lap pins falling
    inside any configured home privacy geofence while preserving full true ride/lap distance & elevation summaries.
    """
    from agvs_core.telemetry_gpx import is_point_in_home_geofence, trim_gpx_privacy_endpoints

    raw_records: list[dict[str, Any]] = bundle["records"]
    records: list[dict[str, Any]] = (
        trim_gpx_privacy_endpoints(raw_records, geofences=geofences) if privacy_trim else list(raw_records)
    )
    laps: list[dict[str, Any]] = bundle["laps"]
    start_utc: dt.datetime = bundle["start_time_utc"]
    eff_title = title or bundle.get("title") or f"Combined Ride ({start_utc.strftime('%Y-%m-%d')})"

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            '<gpx creator="AGVS-RideCombiner (Garmin .FIT Ground Truth)" version="1.1"\n'
            '  xmlns="http://www.topografix.com/GPX/1/1"\n'
            '  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
            '  xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1"\n'
            '  xmlns:gpxx="http://www.garmin.com/xmlschemas/GpxExtensions/v3"\n'
            '  xmlns:gpxdata="http://www.cluetrust.com/XML/GPXDATA/1/0">'
        ),
        "  <metadata>",
        f"    <time>{start_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}</time>",
        "  </metadata>",
        "  <trk>",
        f"    <name>{xml_escape(eff_title)}</name>",
        "    <type>cycling</type>",
        "    <trkseg>",
    ]

    for r in records:
        if r.get("lat") is None or r.get("lon") is None:
            continue
        lines.append(f'      <trkpt lat="{float(r["lat"]):.7f}" lon="{float(r["lon"]):.7f}">')
        if r.get("ele_m") is not None:
            lines.append(f'        <ele>{float(r["ele_m"]):.1f}</ele>')
        lines.append(f'        <time>{_ensure_utc(r["utc"]).strftime("%Y-%m-%dT%H:%M:%SZ")}</time>')
        has_tpx = any(r.get(k) is not None for k in ("temp_c", "hr", "cad", "speed_mps"))
        if r.get("power") is not None or r.get("speed_mps") is not None or has_tpx:
            lines.append("        <extensions>")
            if r.get("power") is not None:
                lines.append(f'          <power>{int(round(float(r["power"])))}</power>')
            if r.get("speed_mps") is not None:
                lines.append(f'          <speed>{float(r["speed_mps"]):.3f}</speed>')
            if has_tpx:
                lines.append("          <gpxtpx:TrackPointExtension>")
                if r.get("temp_c") is not None:
                    lines.append(f'            <gpxtpx:atemp>{int(round(float(r["temp_c"])))}</gpxtpx:atemp>')
                if r.get("hr") is not None:
                    lines.append(f'            <gpxtpx:hr>{int(round(float(r["hr"])))}</gpxtpx:hr>')
                if r.get("cad") is not None:
                    lines.append(f'            <gpxtpx:cad>{int(round(float(r["cad"])))}</gpxtpx:cad>')
                if r.get("speed_mps") is not None:
                    lines.append(f'            <gpxtpx:speed>{float(r["speed_mps"]):.3f}</gpxtpx:speed>')
                lines.append("          </gpxtpx:TrackPointExtension>")
            lines.append("        </extensions>")
        lines.append("      </trkpt>")

    lines.extend(["    </trkseg>", "  </trk>"])

    if laps:
        lines.append("  <extensions>")
        for idx_l, lp in enumerate(laps, 1):
            lines.append("    <gpxdata:lap>")
            lines.append(f"      <gpxdata:index>{idx_l}</gpxdata:index>")
            if (
                lp.get("start_lat") is not None
                and lp.get("start_lon") is not None
                and not (privacy_trim and is_point_in_home_geofence(float(lp["start_lat"]), float(lp["start_lon"]), geofences=geofences))
            ):
                lines.append(f'      <gpxdata:startPoint lat="{float(lp["start_lat"]):.7f}" lon="{float(lp["start_lon"]):.7f}"/>')
            if (
                lp.get("end_lat") is not None
                and lp.get("end_lon") is not None
                and not (privacy_trim and is_point_in_home_geofence(float(lp["end_lat"]), float(lp["end_lon"]), geofences=geofences))
            ):
                lines.append(f'      <gpxdata:endPoint lat="{float(lp["end_lat"]):.7f}" lon="{float(lp["end_lon"]):.7f}"/>')
            lines.append(f'      <gpxdata:startTime>{_ensure_utc(lp["start_time_utc"]).strftime("%Y-%m-%dT%H:%M:%SZ")}</gpxdata:startTime>')
            lines.append(f'      <gpxdata:elapsedTime>{float(lp["timer_time_s"]):.2f}</gpxdata:elapsedTime>')
            lines.append(f'      <gpxdata:distance>{float(lp["distance_m"]):.2f}</gpxdata:distance>')
            if lp.get("avg_hr_bpm") is not None:
                lines.append(f'      <gpxdata:summary name="AverageHeartRateBpm" kind="avg">{int(lp["avg_hr_bpm"])}</gpxdata:summary>')
            if lp.get("max_hr_bpm") is not None:
                lines.append(f'      <gpxdata:summary name="MaximumHeartRateBpm" kind="max">{int(lp["max_hr_bpm"])}</gpxdata:summary>')
            if lp.get("avg_power_w") is not None:
                lines.append(f'      <gpxdata:summary name="AverageWatts" kind="avg">{int(lp["avg_power_w"])}</gpxdata:summary>')
            if lp.get("max_power_w") is not None:
                lines.append(f'      <gpxdata:summary name="MaximumWatts" kind="max">{int(lp["max_power_w"])}</gpxdata:summary>')
            lines.append(f'      <gpxdata:summary name="AverageSpeed" kind="avg">{float(lp["avg_speed_mps"]):.3f}</gpxdata:summary>')
            lines.append(f'      <gpxdata:summary name="MaximumSpeed" kind="max">{float(lp["max_speed_mps"]):.3f}</gpxdata:summary>')
            lines.append(f'      <gpxdata:trigger kind="{xml_escape(str(lp.get("lap_trigger") or "manual"))}"/>')
            lines.append("    </gpxdata:lap>")
        lines.append("  </extensions>")

    lines.extend(["</gpx>", ""])
    out_p = Path(out_gpx_path).expanduser().resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_p.with_suffix(".gpx.tmp")
    tmp_p.write_text("\n".join(lines), encoding="utf-8")
    tmp_p.replace(out_p)
    return out_p


def discover_split_ride_files(
    *,
    folder: Optional[Path] = None,
    date_iso: Optional[str] = None,
    fit_cache_dir: Optional[Path] = None,
    include_cache: bool = True,
    local_tz_name: str = "America/Los_Angeles",
    exclude_paths: Optional[set[Path]] = None,
) -> list[Path]:
    """
    Auto-discovers split `.fit`, `.tcx`, and `.gpx` activity files in `folder` and/or
    `~/Gdrive-gmail/Health_Fitness/.agents/cache/garmin_fit/` matching `date_iso` (`YYYY-MM-DD`).
    Excludes previously generated `*combined*` output files so re-runs stay idempotent.
    """
    excl = {p.resolve() for p in (exclude_paths or set())}
    target_date = dt.date.fromisoformat(date_iso[:10]) if date_iso else None
    tz_obj = ZoneInfo(local_tz_name)
    found: list[Path] = []
    seen: set[Path] = set()

    def _is_combined_artifact(p: Path) -> bool:
        low = p.stem.lower()
        return "combined" in low or low.startswith("merged_")

    if folder is not None:
        f_dir = Path(folder).expanduser().resolve()
        if f_dir.is_dir():
            for ext in ("*.fit", "*.FIT", "*.tcx", "*.TCX", "*.gpx", "*.GPX"):
                for cand in sorted(f_dir.glob(ext)):
                    rp = cand.resolve()
                    if rp in excl or rp in seen or _is_combined_artifact(rp):
                        continue
                    if target_date is not None:
                        part = parse_ride_part(rp, min_distance_m=0.0)
                        if part.start_time_utc is None:
                            continue
                        loc_d = part.start_time_utc.astimezone(tz_obj).date()
                        utc_d = part.start_time_utc.date()
                        if target_date not in (loc_d, utc_d):
                            continue
                    seen.add(rp)
                    found.append(rp)

    eff_cache = Path(fit_cache_dir).expanduser().resolve() if fit_cache_dir is not None else GARMIN_FIT_CACHE_DIR
    if include_cache and eff_cache.is_dir() and target_date is not None:
        day_start_local = dt.datetime(target_date.year, target_date.month, target_date.day, tzinfo=tz_obj)
        w_lo = day_start_local.astimezone(dt.timezone.utc) - dt.timedelta(hours=4)
        w_hi = (day_start_local + dt.timedelta(days=1)).astimezone(dt.timezone.utc) + dt.timedelta(hours=4)
        for cand in sorted({*eff_cache.glob("*.fit"), *eff_cache.glob("*.FIT")}):
            rp = cand.resolve()
            if rp in excl or rp in seen or _is_combined_artifact(rp):
                continue
            peek = _peek_fit_time_created(rp)
            if peek is not None and not (w_lo <= peek <= w_hi):
                continue
            part = parse_ride_part(rp, min_distance_m=0.0)
            if part.start_time_utc is None:
                continue
            loc_d = part.start_time_utc.astimezone(tz_obj).date()
            if loc_d == target_date:
                seen.add(rp)
                found.append(rp)

    return found


def combine_ride_files(
    input_files: list[Path | str],
    *,
    out_fit_path: Optional[Path | str] = None,
    out_gpx_path: Optional[Path | str] = None,
    title: Optional[str] = None,
    min_distance_m: float = 50.0,
) -> dict[str, Any]:
    """
    Combines `1..N` mixed `.fit` / `.tcx` / `.gpx` split-ride files into one seamless ride:
      - Auto-orders valid parts `1st, 2nd, ..., Nth` chronologically by UTC start timestamp
      - Skips empty / 0-trackpoint / `<min_distance_m` ConnectIQ dummy files with explicit audit report
      - Re-accumulates continuous monotonic `distance` (`m`) across all parts
      - Preserves 100% of native laps in chronological order (synthesizing a clean lap for un-lapped parts)
      - Optionally writes both binary `.fit` (`out_fit_path`) and rich 1Hz `.gpx` (`out_gpx_path`).
    """
    if not input_files:
        raise ValueError("No input files provided to combine_ride_files")

    parsed_all: list[ParsedRidePart] = []
    seen_inputs: set[Path] = set()
    for raw_p in input_files:
        rp = Path(raw_p).expanduser().resolve()
        if rp in seen_inputs:
            continue
        seen_inputs.add(rp)
        parsed_all.append(parse_ride_part(rp, min_distance_m=min_distance_m))

    skipped_report = [
        {
            "file": p.source_path.name,
            "path": str(p.source_path),
            "format": p.source_format,
            "start_time_utc": p.start_time_utc.isoformat() if p.start_time_utc else None,
            "distance_m": p.total_distance_m,
            "reason": p.skip_reason,
        }
        for p in parsed_all
        if p.skip_reason is not None
    ]
    valid_parts = [p for p in parsed_all if p.skip_reason is None and p.start_time_utc is not None]
    if not valid_parts:
        raise ValueError(f"All {len(parsed_all)} candidate file(s) were empty or dummy saves: {skipped_report}")

    # Chronological auto-ordering (1st, 2nd, ..., Nth) regardless of filename alphabetical order!
    valid_parts.sort(key=lambda p: (p.start_time_utc, p.source_path.name))

    ordered_report: list[dict[str, Any]] = []
    merged_records: list[dict[str, Any]] = []
    merged_laps: list[dict[str, Any]] = []
    cum_dist_offset_m = 0.0
    total_timer_s = 0.0
    last_utc: Optional[dt.datetime] = None
    first_serial: Optional[int] = next((p.serial_number for p in valid_parts if p.serial_number), None)
    inferred_title: Optional[str] = title or next((p.title for p in valid_parts if p.title), None)

    for idx_part, part in enumerate(valid_parts):
        is_last_part = idx_part == len(valid_parts) - 1
        kept_part_recs: list[dict[str, Any]] = []
        base_local_dist: Optional[float] = None
        last_local_dist = 0.0

        for r in part.records:
            if last_utc is not None and r["utc"] <= last_utc:
                continue
            nr = dict(r)
            rec_d = float(nr.get("dist_m") or 0.0)
            if base_local_dist is None:
                # If the very first record of a part already carries its 1st-second distance (e.g. 6.42m in FIT),
                # preserve 0.0 offset when unclipped; only subtract clipped overlap distance if records were dropped.
                base_local_dist = 0.0 if len(kept_part_recs) == 0 and (last_utc is None or r == part.records[0]) else rec_d
            rel_d = max(last_local_dist, max(0.0, rec_d - base_local_dist))
            last_local_dist = rel_d
            nr["dist_m"] = round(cum_dist_offset_m + rel_d, 2)
            kept_part_recs.append(nr)
            last_utc = nr["utc"]

        part_dist_advance = max(float(part.total_distance_m), last_local_dist)
        if base_local_dist and base_local_dist > 0.0:
            part_dist_advance = last_local_dist
        cum_dist_offset_m = round(cum_dist_offset_m + part_dist_advance, 2)
        merged_records.extend(kept_part_recs)

        if part.laps:
            part_laps_to_add = [dict(lp) for lp in part.laps]
            total_timer_s += sum(float(lp["timer_time_s"]) for lp in part_laps_to_add)
        elif kept_part_recs:
            synth_trig = "session_end" if is_last_part else "manual"
            synth_lap = _summarize_records_as_lap(
                kept_part_recs,
                start_utc=kept_part_recs[0]["utc"],
                end_utc=kept_part_recs[-1]["utc"],
                lap_trigger=synth_trig,
            )
            part_laps_to_add = [synth_lap]
            total_timer_s += float(synth_lap["timer_time_s"])
        else:
            part_laps_to_add = []

        merged_laps.extend(part_laps_to_add)
        ordered_report.append({
            "order": idx_part + 1,
            "file": part.source_path.name,
            "path": str(part.source_path),
            "format": part.source_format,
            "start_time_utc": part.start_time_utc.isoformat(),
            "end_time_utc": part.end_time_utc.isoformat() if part.end_time_utc else None,
            "records_kept": len(kept_part_recs),
            "laps_preserved": len(part_laps_to_add),
            "synthesized_split_lap": not bool(part.laps),
            "part_distance_km": round(part_dist_advance / 1000.0, 2),
            "cumulative_distance_km": round(cum_dist_offset_m / 1000.0, 2),
        })

    # Final spike-sanity pass across the unified stream
    if merged_records:
        clean_mps = sanitize_1hz_speed_mps(
            [float(r.get("speed_mps") or 0.0) for r in merged_records],
            [r["utc"] for r in merged_records],
        )
        for idx_r, r in enumerate(merged_records):
            r["speed_mps"] = round(clean_mps[idx_r], 3)
            r["speed_mph"] = round(clean_mps[idx_r] * MPS_TO_MPH, 2)
            r["speed_kmh"] = round(clean_mps[idx_r] * MPS_TO_KMH, 2)

    merged_laps.sort(key=lambda l: l["start_time_utc"])
    for idx_l, lp in enumerate(merged_laps, 1):
        lp["lap_number"] = idx_l

    ride_start_utc = min(
        [merged_records[0]["utc"]] + ([merged_laps[0]["start_time_utc"]] if merged_laps else [])
    )
    ride_end_utc = max(
        [merged_records[-1]["utc"]] + ([merged_laps[-1]["end_time_utc"]] if merged_laps else [])
    )
    wall_elapsed_s = max(total_timer_s, (ride_end_utc - ride_start_utc).total_seconds())
    max_speed_mps = max(
        [max((float(r.get("speed_mps") or 0.0) for r in merged_records), default=0.0)]
        + [float(lp.get("max_speed_mps") or 0.0) for lp in merged_laps]
    )

    bundle: dict[str, Any] = {
        "title": inferred_title or f"Combined Ride ({ride_start_utc.strftime('%Y-%m-%d')})",
        "serial_number": first_serial,
        "start_time_utc": ride_start_utc,
        "end_time_utc": ride_end_utc,
        "total_distance_m": round(cum_dist_offset_m, 2),
        "total_distance_km": round(cum_dist_offset_m / 1000.0, 2),
        "total_distance_mi": round(cum_dist_offset_m / 1609.344, 2),
        "total_timer_time_s": round(total_timer_s, 3),
        "total_elapsed_time_s": round(wall_elapsed_s, 3),
        "max_speed_mps": round(max_speed_mps, 3),
        "max_speed_mph": round(max_speed_mps * MPS_TO_MPH, 2),
        "max_speed_kmh": round(max_speed_mps * MPS_TO_KMH, 1),
        "records_count": len(merged_records),
        "laps_count": len(merged_laps),
        "ordered_parts": ordered_report,
        "skipped_files": skipped_report,
        "records": merged_records,
        "laps": merged_laps,
        "out_fit_path": None,
        "out_gpx_path": None,
    }

    if out_fit_path is not None:
        written_fit = write_combined_fit(bundle, Path(out_fit_path))
        bundle["out_fit_path"] = str(written_fit)
    if out_gpx_path is not None:
        written_gpx = write_combined_gpx(bundle, Path(out_gpx_path), title=bundle["title"])
        bundle["out_gpx_path"] = str(written_gpx)

    return bundle


def _json_safe_summary(bundle: dict[str, Any]) -> dict[str, Any]:
    laps_clean = []
    for lp in bundle["laps"]:
        laps_clean.append({
            "lap_number": lp["lap_number"],
            "start_time_utc": lp["start_time_utc"].isoformat(),
            "end_time_utc": lp["end_time_utc"].isoformat(),
            "timer_time_s": lp["timer_time_s"],
            "elapsed_time_s": lp["elapsed_time_s"],
            "distance_mi": round(float(lp["distance_mi"]), 2),
            "distance_km": round(float(lp["distance_km"]), 2),
            "avg_speed_mph": lp["avg_speed_mph"],
            "max_speed_mph": lp["max_speed_mph"],
            "avg_power_w": lp.get("avg_power_w"),
            "max_power_w": lp.get("max_power_w"),
            "avg_hr_bpm": lp.get("avg_hr_bpm"),
            "max_hr_bpm": lp.get("max_hr_bpm"),
            "lap_trigger": lp.get("lap_trigger"),
        })
    return {
        "title": bundle["title"],
        "start_time_utc": bundle["start_time_utc"].isoformat(),
        "end_time_utc": bundle["end_time_utc"].isoformat(),
        "total_distance_mi": bundle["total_distance_mi"],
        "total_distance_km": bundle["total_distance_km"],
        "total_timer_time_s": bundle["total_timer_time_s"],
        "total_elapsed_time_s": bundle["total_elapsed_time_s"],
        "max_speed_mph": bundle["max_speed_mph"],
        "max_speed_kmh": bundle["max_speed_kmh"],
        "records_count": bundle["records_count"],
        "laps_count": bundle["laps_count"],
        "ordered_parts": bundle["ordered_parts"],
        "skipped_files": bundle["skipped_files"],
        "laps": laps_clean,
        "out_fit_path": bundle["out_fit_path"],
        "out_gpx_path": bundle["out_gpx_path"],
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agvs-combine-rides",
        description=(
            "Offline multi-format split-ride combiner (.fit / .tcx / .gpx) — auto-orders parts chronologically, "
            "skips dummy ConnectIQ saves, preserves 100% of laps & 1Hz .FIT enhanced_speed, and outputs .fit + .gpx."
        ),
    )
    parser.add_argument("inputs", nargs="*", help="Explicit .fit / .tcx / .gpx files to combine (in any order)")
    parser.add_argument("--dir", dest="folder", help="Project or ride folder to scan for split .fit/.tcx/.gpx files")
    parser.add_argument("--date", dest="date_iso", help="Ride local date YYYY-MM-DD (also scans garmin_fit cache)")
    parser.add_argument("--no-garmin-cache", action="store_true", help="Do not scan ~/Gdrive-gmail/Health_Fitness/.agents/cache/garmin_fit/")
    parser.add_argument("--tz", default="America/Los_Angeles", help="Local timezone for --date matching (default: America/Los_Angeles)")
    parser.add_argument("--min-distance-m", type=float, default=50.0, help="Skip short stationary/ConnectIQ dummy saves below this distance (m)")
    parser.add_argument("--title", help="Optional track title for combined GPX")
    parser.add_argument("--out-fit", help="Output combined .fit path (defaults to <dir_or_cwd>/Full-ride-combined.fit)")
    parser.add_argument("--out-gpx", help="Output combined .gpx path (defaults to <dir_or_cwd>/Full-ride-combined.gpx)")
    parser.add_argument("--no-fit", action="store_true", help="Skip writing binary .fit output")
    parser.add_argument("--no-gpx", action="store_true", help="Skip writing .gpx output")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON summary")
    args = parser.parse_args(argv)

    base_out_dir = (
        Path(args.folder).expanduser().resolve()
        if args.folder
        else (Path(args.inputs[0]).expanduser().resolve().parent if args.inputs else Path.cwd())
    )
    eff_out_fit = None if args.no_fit else Path(args.out_fit or (base_out_dir / "Full-ride-combined.fit")).expanduser().resolve()
    eff_out_gpx = None if args.no_gpx else Path(args.out_gpx or (base_out_dir / "Full-ride-combined.gpx")).expanduser().resolve()

    excl = {p for p in (eff_out_fit, eff_out_gpx) if p is not None}
    candidate_files: list[Path] = [Path(x).expanduser().resolve() for x in args.inputs]
    if args.folder or args.date_iso:
        discovered = discover_split_ride_files(
            folder=Path(args.folder) if args.folder else None,
            date_iso=args.date_iso,
            include_cache=not args.no_garmin_cache,
            local_tz_name=args.tz,
            exclude_paths=excl,
        )
        for dp in discovered:
            if dp not in candidate_files:
                candidate_files.append(dp)

    if not candidate_files:
        parser.error("No input telemetry files provided or discovered (pass file paths, --dir <folder>, or --date YYYY-MM-DD).")

    bundle = combine_ride_files(
        candidate_files,
        out_fit_path=eff_out_fit,
        out_gpx_path=eff_out_gpx,
        title=args.title,
        min_distance_m=args.min_distance_m,
    )
    summary = _json_safe_summary(bundle)

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    print(f"=== Combined Ride: {summary['title']} ===")
    for p in summary["ordered_parts"]:
        synth_note = " (synthesized split lap)" if p["synthesized_split_lap"] else ""
        print(
            f"  #{p['order']} [{p['format'].upper()}] {p['file']} | {p['start_time_utc']} -> {p['end_time_utc']} | "
            f"{p['part_distance_km']:.2f} km (cum {p['cumulative_distance_km']:.2f} km) | "
            f"{p['laps_preserved']} lap(s){synth_note}"
        )
    for sk in summary["skipped_files"]:
        print(f"  [SKIPPED] {sk['file']} — {sk['reason']}")
    print(
        f"Total: {summary['total_distance_mi']:.2f} mi ({summary['total_distance_km']:.2f} km) | "
        f"{summary['laps_count']} laps | {summary['records_count']} 1Hz pts | "
        f"Max Speed: {summary['max_speed_mph']:.2f} mph ({summary['max_speed_kmh']:.1f} km/h)"
    )
    if summary["out_fit_path"]:
        print(f"[✓] Wrote FIT: {summary['out_fit_path']}")
    if summary["out_gpx_path"]:
        print(f"[✓] Wrote GPX: {summary['out_gpx_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
