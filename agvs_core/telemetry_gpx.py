"""
agvs_core/telemetry_gpx.py
Unified Garmin .FIT + GPX 1.1 ground-truth telemetry engine:
  - Garmin .FIT `enhanced_speed` & GPX `<gpxtpx:speed>` / `<speed>` Ground-Truth Speed Precedence
    (defeating Strava's 5-second `velocity_smooth` peak-shaving filter and 1-tick GPS lat/lon jumps!)
  - Automatic raw `.FIT` discovery across `<project_dir>/*.fit`, sibling raw/catalog folders, and
    `~/Gdrive-gmail/Health_Fitness/.agents/cache/garmin_fit/*.fit` (supporting multi-part & combined rides)
  - Native `.FIT` `lap` & GPX `<gpxdata:lap>` parsing (including `fitfiletools.com` `start_time + total_elapsed_time` fix)
  - >= 40m non-causal barometric grade smoothing, ride-date primary GPX selector, HUD visibility policy,
    and Mallorca RU/UA phonetic toponym engine.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

MPS_TO_MPH = 2.2369362920544
MPS_TO_KMH = 3.6
SEMICIRCLES_TO_DEG = 180.0 / 2147483648.0

MAX_PLAUSIBLE_BICYCLE_ACCEL_MPS2 = 4.5   # ~10.1 mph/s — preserves genuine monotonic sprints/descents
MAX_PLAUSIBLE_BICYCLE_DECEL_MPS2 = 7.5   # ~16.8 mph/s — preserves hard emergency braking
MAX_PLAUSIBLE_BICYCLE_SPEED_MPS = 26.8224  # 60.0 mph / 96.6 km/h

_DEFAULT_GARMIN_FIT_CACHE_DIR = Path.home() / "Gdrive-gmail" / "Health_Fitness" / ".agents" / "cache" / "garmin_fit"
GARMIN_FIT_CACHE_DIR = _DEFAULT_GARMIN_FIT_CACHE_DIR

ACTIVITY_SPEED_THRESHOLDS: dict[str, float] = {
    "cycling_ride": 2.0,
    "cycling": 2.0,
    "ride": 2.0,
    "run": 1.5,
    "running": 1.5,
    "hike_outdoor": 0.8,
    "hike": 0.8,
    "hiking": 0.8,
    "walk": 0.8,
    "walking": 0.8,
}

# Mallorca Yeísmo Phonetic Transliteration Rules (`ll` -> `й` between/before vowels; `l` before consonant)
_FORBIDDEN_TOPONYM_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"Мальор([кц][а-яіїєґ']*)", re.IGNORECASE), r"Майор\1", r"Майор\1"),
    (re.compile(r"Поль[еє]нс([а-яіїєґ']*)", re.IGNORECASE), r"Пойенс\1", r"Поєнс\1"),
    (re.compile(r"Соль[еє]р([а-яіїєґ']*)", re.IGNORECASE), r"Сойер\1", r"Соєр\1"),
    (re.compile(r"\bЛьюк([а-яіїєґ']*)", re.IGNORECASE), r"Йук\1", r"Йук\1"),
    (re.compile(r"Вальдемосс?([а-яіїєґ']*)", re.IGNORECASE), r"Валдемос\1", r"Валдемос\1"),
]


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _ensure_utc(val: dt.datetime) -> dt.datetime:
    return val.astimezone(dt.timezone.utc) if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)


def _to_degrees(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return None
    if abs(fv) > 180.0:
        fv = fv * SEMICIRCLES_TO_DEG
    if -180.0 <= fv <= 180.0:
        return round(fv, 7)
    return None


def sanitize_1hz_speed_mps(
    speeds_mps: list[float],
    times: Optional[list[dt.datetime]] = None,
    *,
    max_accel_mps2: float = MAX_PLAUSIBLE_BICYCLE_ACCEL_MPS2,
    max_decel_mps2: float = MAX_PLAUSIBLE_BICYCLE_DECEL_MPS2,
    max_speed_mps: float = MAX_PLAUSIBLE_BICYCLE_SPEED_MPS,
) -> list[float]:
    """
    Preserves genuine monotonic 1Hz speed peaks (e.g. `42.3 -> 44.1 -> 44.8 -> 45.4 -> 45.73 -> 45.73 mph`
    before braking to `44.0 -> 43.1 mph`, where `|accel| <= 4.5 m/s^2`) 1:1 with ZERO rolling-window shaving,
    while repairing:
      1. 1-tick duplicate-GPS-fix `0.0 -> 2x` catch-up jumps (`19.6 -> 0.0 -> 39.2 -> 19.2 m/s`),
      2. Impossible single/double-tick teleportation spikes (`dv/dt > max_accel_mps2` or `v > max_speed_mps`).
    """
    n = len(speeds_mps)
    if n == 0:
        return []
    out = [max(0.0, float(v or 0.0)) for v in speeds_mps]
    if n == 1:
        return [min(out[0], max_speed_mps)]

    def _dt_s(i_a: int, i_b: int) -> float:
        if times is not None and 0 <= i_a < len(times) and 0 <= i_b < len(times):
            return max(0.25, abs((times[i_b] - times[i_a]).total_seconds()))
        return max(1.0, float(abs(i_b - i_a)))

    # Anchor index 0 if index 0 itself is an isolated teleportation spike
    if out[0] > max_speed_mps:
        first_valid = next((v for v in out[1:5] if v <= max_speed_mps), max_speed_mps)
        out[0] = min(first_valid, max_speed_mps)
    elif n >= 2 and _dt_s(0, 1) <= 3.0 and (out[0] - out[1]) / _dt_s(0, 1) > max_decel_mps2:
        out[0] = out[1]

    i = 1
    while i < n:
        dt_prev = _dt_s(i - 1, i)
        prev_v = out[i - 1]
        cur_v = out[i]

        # 1. Duplicate-GPS-fix 1-tick zero-dropout followed by catch-up jump (e.g. 19.6 -> 0.0 -> 39.2 -> 19.4 m/s)
        if (
            cur_v < 0.5
            and prev_v > 4.0
            and dt_prev <= 2.5
            and (prev_v - cur_v) / dt_prev > max_decel_mps2
            and i + 1 < n
            and _dt_s(i, i + 1) <= 2.5
        ):
            anchor_idx: Optional[int] = None
            for cand_k in range(i + 1, min(n, i + 4)):
                cand_v = out[cand_k]
                span_dt = _dt_s(i - 1, cand_k)
                dv_rate = (cand_v - prev_v) / span_dt
                if cand_v <= max_speed_mps and -max_decel_mps2 <= dv_rate <= max_accel_mps2:
                    anchor_idx = cand_k
                    break
            if anchor_idx is not None:
                end_v = out[anchor_idx]
                span_t = _dt_s(i - 1, anchor_idx)
                for m_idx in range(i, anchor_idx):
                    frac = _dt_s(i - 1, m_idx) / span_t
                    out[m_idx] = prev_v + frac * (end_v - prev_v)
                i = anchor_idx + 1
                continue
            pair_avg = 0.5 * (cur_v + out[i + 1])
            if pair_avg <= max_speed_mps and abs(pair_avg - prev_v) / (dt_prev + _dt_s(i, i + 1)) <= max_accel_mps2:
                out[i] = pair_avg
                out[i + 1] = pair_avg
                i += 2
                continue

        # 2. Upward teleportation spike (exceeds max_speed_mps or impossible acceleration > max_accel_mps2)
        is_upward_spike = cur_v > max_speed_mps or (
            dt_prev <= 5.0 and (cur_v - prev_v) / dt_prev > max_accel_mps2
        )
        if is_upward_spike:
            anchor_idx = None
            for cand_k in range(i + 1, min(n, i + 4)):
                cand_v = out[cand_k]
                span_dt = _dt_s(i - 1, cand_k)
                dv_rate = (cand_v - prev_v) / span_dt
                if cand_v <= max_speed_mps and -max_decel_mps2 <= dv_rate <= max_accel_mps2:
                    anchor_idx = cand_k
                    break
            if anchor_idx is not None:
                end_v = out[anchor_idx]
                span_t = _dt_s(i - 1, anchor_idx)
                for m_idx in range(i, anchor_idx):
                    frac = _dt_s(i - 1, m_idx) / span_t
                    out[m_idx] = prev_v + frac * (end_v - prev_v)
                i = anchor_idx + 1
                continue
            out[i] = min(max_speed_mps, prev_v + max_accel_mps2 * min(dt_prev, 1.0))

        i += 1

    return out


def _peek_fit_time_created(fit_path: Path) -> Optional[dt.datetime]:
    """Fast `<0.2ms` header peek reading only the leading `file_id` / `session` frame of a `.FIT` file."""
    try:
        import fitdecode  # type: ignore
    except ImportError:
        return None
    try:
        with fitdecode.FitReader(str(fit_path)) as fr:
            for idx_frame, frame in enumerate(fr):
                if idx_frame > 30:
                    break
                if not isinstance(frame, fitdecode.FitDataMessage):
                    continue
                if frame.name == "file_id":
                    for f in frame.fields:
                        if f.name == "time_created" and isinstance(f.value, dt.datetime):
                            return _ensure_utc(f.value)
                elif frame.name in ("session", "lap", "record"):
                    for f in frame.fields:
                        if f.name in ("start_time", "timestamp") and isinstance(f.value, dt.datetime):
                            return _ensure_utc(f.value)
    except Exception:
        return None
    return None


def parse_garmin_fit_file(fit_path: Path) -> dict[str, Any]:
    """
    Parses a Garmin `.FIT` file (native Edge 1040 or multi-part `fitfiletools.com` / `agvs-combine-rides` output)
    into spike-checked 1Hz records, chronological laps (fixing `lap.timestamp <= lap.start_time` via
    `start_time + total_elapsed_time`), and ground-truth `max_speed_mph`.
    """
    import fitdecode  # type: ignore

    fp = Path(fit_path).expanduser().resolve()
    raw_records: list[dict[str, Any]] = []
    raw_laps: list[dict[str, Any]] = []
    sessions: list[dict[str, Any]] = []
    serial_number: Optional[int] = None
    time_created_utc: Optional[dt.datetime] = None

    with fitdecode.FitReader(str(fp)) as fr:
        for frame in fr:
            if not isinstance(frame, fitdecode.FitDataMessage):
                continue
            if frame.name == "file_id":
                for f in frame.fields:
                    if f.value is None:
                        continue
                    if f.name == "serial_number":
                        try:
                            serial_number = int(f.value)
                        except (TypeError, ValueError):
                            pass
                    elif f.name == "time_created" and isinstance(f.value, dt.datetime):
                        time_created_utc = _ensure_utc(f.value)
            elif frame.name == "record":
                row: dict[str, Any] = {}
                for f in frame.fields:
                    if f.value is None:
                        continue
                    nm = f.name
                    if nm == "timestamp" and isinstance(f.value, dt.datetime):
                        row["utc"] = _ensure_utc(f.value)
                    elif nm == "position_lat":
                        lat_d = _to_degrees(f.value)
                        if lat_d is not None:
                            row["lat"] = lat_d
                    elif nm == "position_long":
                        lon_d = _to_degrees(f.value)
                        if lon_d is not None:
                            row["lon"] = lon_d
                    elif nm == "enhanced_altitude":
                        row["ele_m"] = round(float(f.value), 2)
                    elif nm == "altitude" and "ele_m" not in row:
                        row["ele_m"] = round(float(f.value), 2)
                    elif nm == "distance":
                        row["dist_m"] = round(float(f.value), 2)
                    elif nm == "enhanced_speed":
                        row["speed_mps"] = float(f.value)
                    elif nm == "speed" and "speed_mps" not in row:
                        row["speed_mps"] = float(f.value)
                    elif nm == "power":
                        row["power"] = int(round(float(f.value)))
                    elif nm == "heart_rate":
                        row["hr"] = int(round(float(f.value)))
                    elif nm == "cadence":
                        row["cad"] = int(round(float(f.value)))
                    elif nm == "temperature":
                        try:
                            row["temp_c"] = int(round(float(f.value)))
                        except (TypeError, ValueError):
                            pass
                    elif nm in ("stamina", "unknown_138"):
                        try:
                            v = int(f.value)
                            if 0 <= v <= 100:
                                row["stamina"] = v
                        except (TypeError, ValueError):
                            pass
                    elif nm in ("stamina_potential", "unknown_137"):
                        try:
                            v = int(f.value)
                            if 0 <= v <= 100:
                                row["stamina_potential"] = v
                        except (TypeError, ValueError):
                            pass
                    elif nm in ("performance_condition", "unknown_90"):
                        try:
                            v = int(f.value)
                            if -25 <= v <= 25:
                                row["perf_cond"] = v
                        except (TypeError, ValueError):
                            pass
                if "utc" in row:
                    raw_records.append(row)
            elif frame.name == "lap":
                d = {f.name: f.value for f in frame.fields if f.value is not None}
                raw_laps.append(d)
            elif frame.name == "session":
                d = {f.name: f.value for f in frame.fields if f.value is not None}
                sessions.append(d)

    raw_records.sort(key=lambda r: r["utc"])
    # Deduplicate identical UTC timestamps while preserving latest/richest record
    dedup_records: list[dict[str, Any]] = []
    for rec in raw_records:
        if dedup_records and dedup_records[-1]["utc"] == rec["utc"]:
            dedup_records[-1].update(rec)
        else:
            dedup_records.append(rec)

    # Apply spike-sanity check across 1Hz `.FIT` speed stream (`|accel| <= 4.5 m/s^2`)
    if dedup_records:
        rec_times = [r["utc"] for r in dedup_records]
        has_any_spd = any(r.get("speed_mps") is not None for r in dedup_records)
        if has_any_spd:
            raw_spds: list[float] = []
            last_s = 0.0
            for idx_r, r in enumerate(dedup_records):
                if r.get("speed_mps") is not None:
                    last_s = float(r["speed_mps"])
                elif idx_r > 0 and r.get("lat") is not None and dedup_records[idx_r - 1].get("lat") is not None:
                    dt_r = max((r["utc"] - dedup_records[idx_r - 1]["utc"]).total_seconds(), 0.5)
                    d_r = haversine_m(dedup_records[idx_r - 1]["lat"], dedup_records[idx_r - 1]["lon"], r["lat"], r["lon"])
                    last_s = d_r / dt_r
                raw_spds.append(last_s)
            clean_spds = sanitize_1hz_speed_mps(raw_spds, rec_times)
            for idx_r, r in enumerate(dedup_records):
                r["speed_mps"] = round(clean_spds[idx_r], 3)
                r["speed_mph"] = round(clean_spds[idx_r] * MPS_TO_MPH, 2)
                r["speed_kmh"] = round(clean_spds[idx_r] * MPS_TO_KMH, 2)

    parsed_laps: list[dict[str, Any]] = []
    for d in raw_laps:
        st_raw = d.get("start_time") or d.get("timestamp")
        if not isinstance(st_raw, dt.datetime):
            continue
        st_utc = _ensure_utc(st_raw)
        ts_raw = d.get("timestamp")
        ts_utc = _ensure_utc(ts_raw) if isinstance(ts_raw, dt.datetime) else None

        elapsed_s = float(d.get("total_elapsed_time") or d.get("total_timer_time") or 0.0)
        timer_s = float(d.get("total_timer_time") or elapsed_s)
        # Fix native Garmin Edge (`timestamp == start_time`) AND `fitfiletools.com` (`timestamp == session.start_time <= start_time`):
        if ts_utc is None or ts_utc <= st_utc or (elapsed_s > 0.0 and abs((ts_utc - st_utc).total_seconds() - elapsed_s) > 5.0):
            end_utc = st_utc + dt.timedelta(seconds=max(elapsed_s, timer_s))
        else:
            end_utc = ts_utc
            if elapsed_s <= 0.0:
                elapsed_s = max(0.0, (end_utc - st_utc).total_seconds())
                if timer_s <= 0.0:
                    timer_s = elapsed_s

        lap_recs = [r for r in dedup_records if st_utc - dt.timedelta(seconds=0.5) <= r["utc"] <= end_utc + dt.timedelta(seconds=0.5)]
        rec_max_mps = max((float(r["speed_mps"]) for r in lap_recs if r.get("speed_mps") is not None), default=0.0)

        dist_m = float(d.get("total_distance") or 0.0)
        if dist_m <= 0.0 and len(lap_recs) >= 2 and lap_recs[0].get("dist_m") is not None and lap_recs[-1].get("dist_m") is not None:
            dist_m = max(0.0, float(lap_recs[-1]["dist_m"]) - float(lap_recs[0]["dist_m"]))

        raw_avg_mps = d.get("enhanced_avg_speed") if d.get("enhanced_avg_speed") is not None else d.get("avg_speed")
        avg_mps = float(raw_avg_mps) if raw_avg_mps is not None else ((dist_m / timer_s) if timer_s > 0 else 0.0)

        raw_max_mps = d.get("enhanced_max_speed") if d.get("enhanced_max_speed") is not None else d.get("max_speed")
        lap_header_max_mps = float(raw_max_mps) if raw_max_mps is not None else 0.0
        # Guard against un-sanitized header teleportation spikes while preserving true 1Hz peak
        if lap_header_max_mps > MAX_PLAUSIBLE_BICYCLE_SPEED_MPS and rec_max_mps > 0.0:
            max_mps = rec_max_mps
        elif rec_max_mps > 0.0 and lap_header_max_mps > rec_max_mps + MAX_PLAUSIBLE_BICYCLE_ACCEL_MPS2:
            max_mps = rec_max_mps
        else:
            max_mps = max(lap_header_max_mps, rec_max_mps)

        avg_pwr = d.get("avg_power")
        max_pwr = d.get("max_power")
        if avg_pwr is None and lap_recs:
            pwrs = [int(r["power"]) for r in lap_recs if r.get("power") is not None]
            if pwrs:
                avg_pwr = int(round(sum(pwrs) / len(pwrs)))
                max_pwr = max(pwrs)

        avg_hr = d.get("avg_heart_rate")
        max_hr = d.get("max_heart_rate")
        if avg_hr is None and lap_recs:
            hrs = [int(r["hr"]) for r in lap_recs if r.get("hr")]
            if hrs:
                avg_hr = int(round(sum(hrs) / len(hrs)))
                max_hr = max(hrs)

        s_lat = _to_degrees(d.get("start_position_lat")) or (lap_recs[0].get("lat") if lap_recs else None)
        s_lon = _to_degrees(d.get("start_position_long")) or (lap_recs[0].get("lon") if lap_recs else None)
        e_lat = _to_degrees(d.get("end_position_lat")) or (lap_recs[-1].get("lat") if lap_recs else None)
        e_lon = _to_degrees(d.get("end_position_long")) or (lap_recs[-1].get("lon") if lap_recs else None)

        parsed_laps.append({
            "start_time_utc": st_utc,
            "end_time_utc": end_utc,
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
            "avg_power_w": int(round(float(avg_pwr))) if avg_pwr is not None else None,
            "max_power_w": int(round(float(max_pwr))) if max_pwr is not None else None,
            "normalized_power_w": int(round(float(d["normalized_power"]))) if d.get("normalized_power") is not None else None,
            "avg_hr_bpm": int(round(float(avg_hr))) if avg_hr is not None else None,
            "max_hr_bpm": int(round(float(max_hr))) if max_hr is not None else None,
            "avg_cadence": int(round(float(d["avg_cadence"]))) if d.get("avg_cadence") is not None else None,
            "max_cadence": int(round(float(d["max_cadence"]))) if d.get("max_cadence") is not None else None,
            "total_ascent_m": int(round(float(d["total_ascent"]))) if d.get("total_ascent") is not None else None,
            "total_descent_m": int(round(float(d["total_descent"]))) if d.get("total_descent") is not None else None,
            "start_lat": s_lat,
            "start_lon": s_lon,
            "end_lat": e_lat,
            "end_lon": e_lon,
            "lap_trigger": str(d.get("lap_trigger") or "manual"),
        })

    parsed_laps.sort(key=lambda l: l["start_time_utc"])
    for idx_l, lap_item in enumerate(parsed_laps, 1):
        lap_item["lap_number"] = idx_l

    start_candidates: list[dt.datetime] = []
    end_candidates: list[dt.datetime] = []
    if dedup_records:
        start_candidates.append(dedup_records[0]["utc"])
        end_candidates.append(dedup_records[-1]["utc"])
    if parsed_laps:
        start_candidates.append(parsed_laps[0]["start_time_utc"])
        end_candidates.append(parsed_laps[-1]["end_time_utc"])
    for sess in sessions:
        s_st = sess.get("start_time")
        s_ts = sess.get("timestamp")
        s_el = float(sess.get("total_elapsed_time") or sess.get("total_timer_time") or 0.0)
        if isinstance(s_st, dt.datetime):
            s_st_u = _ensure_utc(s_st)
            start_candidates.append(s_st_u)
            if s_el > 0:
                end_candidates.append(s_st_u + dt.timedelta(seconds=s_el))
        if isinstance(s_ts, dt.datetime):
            end_candidates.append(_ensure_utc(s_ts))
    if time_created_utc and not start_candidates:
        start_candidates.append(time_created_utc)

    fit_start_utc = min(start_candidates) if start_candidates else None
    fit_end_utc = max(end_candidates) if end_candidates else fit_start_utc

    total_dist_m = max(
        [float(s.get("total_distance") or 0.0) for s in sessions]
        + [sum(float(l["distance_m"]) for l in parsed_laps)]
        + ([float(dedup_records[-1].get("dist_m") or 0.0)] if dedup_records else [0.0])
    )
    total_timer_s = max(
        [float(s.get("total_timer_time") or 0.0) for s in sessions]
        + [sum(float(l["timer_time_s"]) for l in parsed_laps)]
        + (
            [max(0.0, (dedup_records[-1]["utc"] - dedup_records[0]["utc"]).total_seconds())]
            if len(dedup_records) >= 2
            else [0.0]
        )
    )
    total_elapsed_s = max(
        [float(s.get("total_elapsed_time") or 0.0) for s in sessions]
        + [
            (fit_end_utc - fit_start_utc).total_seconds()
            if (fit_start_utc is not None and fit_end_utc is not None)
            else 0.0
        ]
        + [total_timer_s]
    )

    rec_peak_mps = max((float(r["speed_mps"]) for r in dedup_records if r.get("speed_mps") is not None), default=0.0)
    lap_peak_mps = max((float(l["max_speed_mps"]) for l in parsed_laps), default=0.0)
    sess_peak_mps = 0.0
    for sess in sessions:
        sm = sess.get("enhanced_max_speed") if sess.get("enhanced_max_speed") is not None else sess.get("max_speed")
        if sm is not None:
            sv = float(sm)
            if sv <= MAX_PLAUSIBLE_BICYCLE_SPEED_MPS and (rec_peak_mps <= 0.0 or sv <= rec_peak_mps + MAX_PLAUSIBLE_BICYCLE_ACCEL_MPS2):
                sess_peak_mps = max(sess_peak_mps, sv)

    best_mps = max(rec_peak_mps, lap_peak_mps, sess_peak_mps)
    has_sustained_indoor_power = bool(
        total_timer_s >= 120.0 and any((r.get("power") or 0) > 50 for r in dedup_records)
    )
    is_dummy_or_empty = bool(
        len(dedup_records) == 0 or (total_dist_m < 50.0 and not has_sustained_indoor_power)
    )

    return {
        "fit_path": fp,
        "serial_number": serial_number,
        "start_time_utc": fit_start_utc,
        "end_time_utc": fit_end_utc,
        "total_distance_m": round(total_dist_m, 2),
        "total_timer_time_s": round(total_timer_s, 3),
        "total_elapsed_time_s": round(total_elapsed_s, 3),
        "max_speed_mps": round(best_mps, 3),
        "max_speed_mph": round(best_mps * MPS_TO_MPH, 2),
        "max_speed_mph_1dp": round(best_mps * MPS_TO_MPH, 1),
        "max_speed_kmh": round(best_mps * MPS_TO_KMH, 1),
        "records": dedup_records,
        "laps": parsed_laps,
        "is_dummy_or_empty": is_dummy_or_empty,
    }


def _resolve_candidate_project_fit_dirs(project_dir: Optional[Path]) -> list[Path]:
    """Resolves `<project_dir>` plus its paired raw (`~/Movies/YEAR/<slug>`) or catalog (`04_Project_Catalog/YEAR/<slug>`) sibling."""
    if project_dir is None:
        return []
    p = Path(project_dir).expanduser().resolve()
    if p.is_file():
        p = p.parent
    dirs: list[Path] = []
    if p.is_dir():
        dirs.append(p)

    # Check manifest raw_media_folder / catalog_project_dir links
    man_p = p / "project_manifest.json"
    if man_p.exists():
        try:
            man = json.loads(man_p.read_text(encoding="utf-8"))
            raw_rel = str(man.get("raw_media_folder") or "").strip()
            if raw_rel:
                for base in (Path.home() / "Movies", Path("/Volumes/Crucial-4T/Movies")):
                    cand = (base / raw_rel).resolve()
                    if cand.is_dir() and cand not in dirs:
                        dirs.append(cand)
        except Exception:
            pass

    # Symmetric `04_Project_Catalog/YEAR/<slug>` <-> `~/Movies/YEAR/<slug>` check
    parts = p.parts
    if len(parts) >= 2 and re.fullmatch(r"20\d{2}|19\d{2}", parts[-2]):
        year_s, slug_s = parts[-2], parts[-1]
        for base in (
            Path.home() / "Movies" / year_s / slug_s,
            Path("/Volumes/Crucial-4T/Movies") / year_s / slug_s,
            Path(__file__).resolve().parents[1] / "04_Project_Catalog" / year_s / slug_s,
        ):
            if base.is_dir():
                rb = base.resolve()
                if rb not in dirs:
                    dirs.append(rb)
    return dirs


def load_matching_garmin_fit_bundle(
    window_start_utc: dt.datetime,
    window_end_utc: Optional[dt.datetime] = None,
    *,
    project_dir: Optional[Path] = None,
    fit_cache_dir: Optional[Path] = None,
    include_cache: bool = True,
) -> dict[str, Any]:
    """
    Auto-discovers and merges matching Garmin `.FIT` files across:
      1. `<project_dir>/*.fit` (`*.FIT`) and its paired raw/catalog folder (highest precedence),
      2. `~/Gdrive-gmail/Health_Fitness/.agents/cache/garmin_fit/*.fit` (multi-part split-ride aware!).
    Automatically skips empty or `<50m` ConnectIQ registration dummy saves (`is_dummy_or_empty`),
    deduplicates overlapping timestamps when a combined `.fit` is already present in `<project_dir>`,
    and returns merged 1Hz records, chronological laps, and ground-truth `max_speed_mph`.
    """
    empty_bundle: dict[str, Any] = {
        "fit_files": [],
        "records": [],
        "laps": [],
        "max_speed_mps": 0.0,
        "max_speed_mph": 0.0,
        "max_speed_kmh": 0.0,
        "start_time_utc": None,
        "end_time_utc": None,
    }
    try:
        import fitdecode as _fd  # noqa: F401
    except ImportError:
        return empty_bundle

    w_start = _ensure_utc(window_start_utc)
    w_end = _ensure_utc(window_end_utc) if window_end_utc is not None else (w_start + dt.timedelta(hours=5))
    if w_end < w_start:
        w_end = w_start + dt.timedelta(hours=5)

    search_lo = w_start - dt.timedelta(minutes=15)
    search_hi = w_end + dt.timedelta(minutes=15)

    def _overlaps(st: Optional[dt.datetime], ed: Optional[dt.datetime]) -> bool:
        if st is None:
            return False
        eff_ed = ed or st
        return bool(st <= search_hi and eff_ed >= search_lo)

    local_candidates: list[Path] = []
    seen_paths: set[Path] = set()
    for ldir in _resolve_candidate_project_fit_dirs(project_dir):
        for fp in sorted({*ldir.glob("*.fit"), *ldir.glob("*.FIT")}):
            rp = fp.resolve()
            if rp not in seen_paths:
                seen_paths.add(rp)
                local_candidates.append(rp)

    local_parsed: list[dict[str, Any]] = []
    for fp in local_candidates:
        try:
            parsed = parse_garmin_fit_file(fp)
            if not parsed["is_dummy_or_empty"] and _overlaps(parsed["start_time_utc"], parsed["end_time_utc"]):
                local_parsed.append(parsed)
        except Exception:
            continue

    # Prefer a combined local `.fit` if both a combined file and split parts sit in the same local dir
    if len(local_parsed) > 1:
        local_parsed.sort(key=lambda x: (-float(x["total_distance_m"]), x["start_time_utc"]))
        kept_local: list[dict[str, Any]] = []
        for cand in local_parsed:
            c0, c1 = cand["start_time_utc"], cand["end_time_utc"]
            c_dur = max(1.0, (c1 - c0).total_seconds())
            covered = any(
                (min(c1, k["end_time_utc"]) - max(c0, k["start_time_utc"])).total_seconds() / c_dur >= 0.80
                for k in kept_local
            )
            if not covered:
                kept_local.append(cand)
        local_parsed = kept_local

    cache_parsed: list[dict[str, Any]] = []
    eff_cache_dir = Path(fit_cache_dir).expanduser().resolve() if fit_cache_dir is not None else GARMIN_FIT_CACHE_DIR
    if include_cache and eff_cache_dir.is_dir():
        coarse_lo = w_start - dt.timedelta(hours=18)
        coarse_hi = w_end + dt.timedelta(hours=18)
        for fp in sorted({*eff_cache_dir.glob("*.fit"), *eff_cache_dir.glob("*.FIT")}):
            rp = fp.resolve()
            if rp in seen_paths:
                continue
            peek_ts = _peek_fit_time_created(rp)
            if peek_ts is not None and not (coarse_lo <= peek_ts <= coarse_hi):
                continue
            try:
                parsed = parse_garmin_fit_file(rp)
            except Exception:
                continue
            if parsed["is_dummy_or_empty"] or not _overlaps(parsed["start_time_utc"], parsed["end_time_utc"]):
                continue
            c0, c1 = parsed["start_time_utc"], parsed["end_time_utc"]
            c_dur = max(1.0, (c1 - c0).total_seconds())
            already_covered_by_local = any(
                (min(c1, loc["end_time_utc"]) - max(c0, loc["start_time_utc"])).total_seconds() / c_dur >= 0.70
                for loc in local_parsed
            )
            if not already_covered_by_local:
                cache_parsed.append(parsed)

    selected = sorted(
        local_parsed + cache_parsed,
        key=lambda x: (x["start_time_utc"] or dt.datetime.min.replace(tzinfo=dt.timezone.utc), str(x["fit_path"])),
    )
    if not selected:
        return empty_bundle

    # Merge records chronologically (local files take priority on identical second)
    rec_by_sec: dict[int, dict[str, Any]] = {}
    for part in cache_parsed + local_parsed:
        for r in part["records"]:
            sec_key = int(round(r["utc"].timestamp()))
            rec_by_sec[sec_key] = dict(r)
    merged_records = [rec_by_sec[k] for k in sorted(rec_by_sec)]
    if merged_records:
        clean_mps = sanitize_1hz_speed_mps(
            [float(r.get("speed_mps") or 0.0) for r in merged_records],
            [r["utc"] for r in merged_records],
        )
        for idx_r, r in enumerate(merged_records):
            r["speed_mps"] = round(clean_mps[idx_r], 3)
            r["speed_mph"] = round(clean_mps[idx_r] * MPS_TO_MPH, 2)
            r["speed_kmh"] = round(clean_mps[idx_r] * MPS_TO_KMH, 2)

    # Merge laps chronologically across parts
    merged_laps: list[dict[str, Any]] = []
    for part in selected:
        for lp in part["laps"]:
            dup = any(
                abs((lp["start_time_utc"] - ex["start_time_utc"]).total_seconds()) <= 2.0
                and abs(float(lp["elapsed_time_s"]) - float(ex["elapsed_time_s"])) <= 3.0
                for ex in merged_laps
            )
            if not dup:
                merged_laps.append(dict(lp))
    merged_laps.sort(key=lambda l: l["start_time_utc"])
    for idx_l, lp in enumerate(merged_laps, 1):
        lp["lap_number"] = idx_l

    best_mps = max(
        [float(p["max_speed_mps"]) for p in selected]
        + ([max(float(r["speed_mps"]) for r in merged_records)] if merged_records else [0.0])
    )
    return {
        "fit_files": [p["fit_path"] for p in selected],
        "records": merged_records,
        "laps": merged_laps,
        "max_speed_mps": round(best_mps, 3),
        "max_speed_mph": round(best_mps * MPS_TO_MPH, 2),
        "max_speed_kmh": round(best_mps * MPS_TO_KMH, 1),
        "start_time_utc": selected[0]["start_time_utc"],
        "end_time_utc": max(p["end_time_utc"] for p in selected if p["end_time_utc"] is not None),
    }


def discover_matching_garmin_fit_files(
    window_start_utc: dt.datetime,
    window_end_utc: Optional[dt.datetime] = None,
    *,
    project_dir: Optional[Path] = None,
    fit_cache_dir: Optional[Path] = None,
    include_cache: bool = True,
) -> list[Path]:
    """Returns chronologically ordered `.FIT` file paths matching `[window_start_utc, window_end_utc]`."""
    bundle = load_matching_garmin_fit_bundle(
        window_start_utc,
        window_end_utc,
        project_dir=project_dir,
        fit_cache_dir=fit_cache_dir,
        include_cache=include_cache,
    )
    return list(bundle["fit_files"])


def parse_gpx_laps(gpx_path: Path) -> list[dict[str, Any]]:
    """Parses Cluetrust `<gpxdata:lap>` summary blocks from a GPX 1.1 `<extensions>` footer if present."""
    try:
        root = ET.parse(gpx_path).getroot()
    except Exception:
        return []
    laps: list[dict[str, Any]] = []
    for elem in root.iter():
        if elem.tag.split("}")[-1] != "lap":
            continue
        st_utc: Optional[dt.datetime] = None
        elapsed_s = 0.0
        dist_m = 0.0
        avg_hr: Optional[int] = None
        max_hr: Optional[int] = None
        avg_w: Optional[int] = None
        max_w: Optional[int] = None
        avg_mps: Optional[float] = None
        max_mps: Optional[float] = None
        s_lat: Optional[float] = None
        s_lon: Optional[float] = None
        e_lat: Optional[float] = None
        e_lon: Optional[float] = None
        trigger = "manual"
        for ch in elem:
            ctag = ch.tag.split("}")[-1]
            txt = (ch.text or "").strip()
            if ctag == "startTime" and txt:
                try:
                    st_utc = _ensure_utc(dt.datetime.fromisoformat(txt.replace("Z", "+00:00")))
                except ValueError:
                    pass
            elif ctag == "elapsedTime" and txt:
                elapsed_s = float(txt)
            elif ctag == "distance" and txt:
                dist_m = float(txt)
            elif ctag == "startPoint":
                if "lat" in ch.attrib and "lon" in ch.attrib:
                    s_lat, s_lon = float(ch.attrib["lat"]), float(ch.attrib["lon"])
            elif ctag == "endPoint":
                if "lat" in ch.attrib and "lon" in ch.attrib:
                    e_lat, e_lon = float(ch.attrib["lat"]), float(ch.attrib["lon"])
            elif ctag == "trigger":
                trigger = ch.attrib.get("kind") or txt or "manual"
            elif ctag == "summary" and txt:
                sname = ch.attrib.get("name", "")
                if sname == "AverageHeartRateBpm":
                    avg_hr = int(round(float(txt)))
                elif sname == "MaximumHeartRateBpm":
                    max_hr = int(round(float(txt)))
                elif sname == "AverageWatts":
                    avg_w = int(round(float(txt)))
                elif sname == "MaximumWatts":
                    max_w = int(round(float(txt)))
                elif sname == "AverageSpeed":
                    avg_mps = float(txt)
                elif sname == "MaximumSpeed":
                    max_mps = float(txt)
        if st_utc is None:
            continue
        eff_avg_mps = avg_mps if avg_mps is not None else ((dist_m / elapsed_s) if elapsed_s > 0 else 0.0)
        eff_max_mps = max_mps if max_mps is not None else eff_avg_mps
        laps.append({
            "lap_number": len(laps) + 1,
            "start_time_utc": st_utc,
            "end_time_utc": st_utc + dt.timedelta(seconds=elapsed_s),
            "elapsed_time_s": round(elapsed_s, 3),
            "timer_time_s": round(elapsed_s, 3),
            "duration_s": round(elapsed_s, 3),
            "distance_m": round(dist_m, 2),
            "distance_km": round(dist_m / 1000.0, 3),
            "distance_mi": round(dist_m / 1609.344, 3),
            "avg_speed_mps": round(eff_avg_mps, 3),
            "avg_speed_mph": round(eff_avg_mps * MPS_TO_MPH, 2),
            "avg_speed_kmh": round(eff_avg_mps * MPS_TO_KMH, 2),
            "max_speed_mps": round(eff_max_mps, 3),
            "max_speed_mph": round(eff_max_mps * MPS_TO_MPH, 2),
            "max_speed_kmh": round(eff_max_mps * MPS_TO_KMH, 2),
            "avg_power_w": avg_w,
            "max_power_w": max_w,
            "normalized_power_w": None,
            "avg_hr_bpm": avg_hr,
            "max_hr_bpm": max_hr,
            "avg_cadence": None,
            "max_cadence": None,
            "total_ascent_m": None,
            "total_descent_m": None,
            "start_lat": s_lat,
            "start_lon": s_lon,
            "end_lat": e_lat,
            "end_lon": e_lon,
            "lap_trigger": trigger,
        })
    laps.sort(key=lambda l: l["start_time_utc"])
    for idx_l, lp in enumerate(laps, 1):
        lp["lap_number"] = idx_l
    return laps


def _should_use_global_fit_cache(gpx_path: Path, fit_cache_dir: Optional[Path]) -> bool:
    if fit_cache_dir is not None:
        return True
    if GARMIN_FIT_CACHE_DIR != _DEFAULT_GARMIN_FIT_CACHE_DIR:
        return True
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    resolved_str = str(Path(gpx_path).expanduser().resolve())
    real_prefixes = (
        str((Path.home() / "Movies").resolve()),
        str((Path.home() / "Gdrive-gmail").resolve()),
        "/Volumes/Crucial-4T",
    )
    return resolved_str.startswith(real_prefixes)


def parse_gpx_with_summary(
    gpx_path: Path,
    min_grade_window_m: float = 40.0,
    baro_lead_s: float = 4.5,
    *,
    prefer_fit: bool = True,
    fit_cache_dir: Optional[Path] = None,
) -> tuple[list[dict[str, Any]], float, float]:
    """
    Parses a Garmin/Strava GPX 1.1 file into a unified Imperial + Metric 1Hz stream,
    fusing Ground-Truth Speed from:
      1. Matching raw Garmin `.FIT` `enhanced_speed` (`<project_dir>/*.fit` & `garmin_fit/*.fit`),
      2. GPX `<gpxtpx:speed>` / `<speed>` (`m/s`),
      3. Spike-checked GPS `lat/lon` Haversine fallback (smoothed 3s ONLY when neither .FIT nor <speed> exists).
    Applies non-causal barometric phase-lead compensation (`baro_lead_s = 4.5s`) and a symmetric
    centered spatial chord (`± min_grade_window_m / 2`, default `±20 m` = `40 m`) for gradient.
    """
    gpx_path = Path(gpx_path).expanduser()
    root = ET.parse(gpx_path).getroot()
    pts: list[dict[str, Any]] = []
    tot_m = 0.0
    tot_elev_gain_m = 0.0

    for trkpt in root.iter():
        if not trkpt.tag.endswith("trkpt"):
            continue
        lat = float(trkpt.attrib["lat"])
        lon = float(trkpt.attrib["lon"])
        ele: float = 0.0
        ts: Optional[dt.datetime] = None
        hr: Optional[int] = None
        cad: Optional[int] = None
        pwr: Optional[int] = None
        ext_spd_mps: Optional[float] = None

        for child in trkpt.iter():
            tag = child.tag.split("}")[-1]
            if tag == "ele" and child.text:
                ele = float(child.text)
            elif tag == "time" and child.text:
                ts = _ensure_utc(dt.datetime.fromisoformat(child.text.strip().replace("Z", "+00:00")))
            elif tag == "hr" and child.text:
                hr = int(float(child.text))
            elif tag == "cad" and child.text:
                cad = int(float(child.text))
            elif tag in ("power", "watts") and child.text:
                pwr = int(float(child.text))
            elif tag == "speed" and child.text:
                try:
                    sv = float(child.text)
                    if sv >= 0.0:
                        ext_spd_mps = sv
                except ValueError:
                    pass

        if ts is None:
            continue

        hav_mps = 0.0
        dts = 1.0
        if pts:
            prev = pts[-1]
            d = haversine_m(prev["lat"], prev["lon"], lat, lon)
            dts = max((ts - prev["time"]).total_seconds(), 0.001)
            hav_mps = d / dts
            tot_m += d
            dele = ele - prev["_raw_ele"]
            if dele > 0.2:
                tot_elev_gain_m += dele

        pts.append({
            "time": ts,
            "lat": lat,
            "lon": lon,
            "_raw_ele": ele,
            "_tot_m": tot_m,
            "_gap_s": dts,
            "_hav_mps": hav_mps,
            "_ext_spd_mps": ext_spd_mps,
            "ele": round(ele, 1),
            "ele_m": int(round(ele)),
            "ele_ft": int(round(ele * 3.28084)),
            "dist_km": round(tot_m / 1000.0, 2),
            "dist_mi": round(tot_m / 1609.344, 2),
            "spd_mps": 0.0,
            "spd_mph_exact": 0.0,
            "speed_kmh": 0.0,
            "spd_kmh": 0.0,
            "spd_mph": 0.0,
            "speed_mph": 0.0,
            "speed_source": "latlon_haversine",
            "grad_pct": 0.0,
            "gradient_pct": 0.0,
            "hr": hr if hr is not None else 0,
            "cad": cad if cad is not None else 0,
            "pwr": pwr if pwr is not None else 0,
            "power": pwr,
        })

    # Fuse matching raw Garmin `.FIT` 1Hz records when available
    fit_rec_by_sec: dict[int, dict[str, Any]] = {}
    if prefer_fit and pts:
        use_cache = _should_use_global_fit_cache(gpx_path, fit_cache_dir)
        fit_bundle = load_matching_garmin_fit_bundle(
            pts[0]["time"],
            pts[-1]["time"],
            project_dir=gpx_path.parent,
            fit_cache_dir=fit_cache_dir,
            include_cache=use_cache,
        )
        for r in fit_bundle["records"]:
            fit_rec_by_sec[int(round(r["utc"].timestamp()))] = r

    if pts:
        raw_mps_series: list[float] = []
        pt_sources: list[str] = []
        for p in pts:
            sec_k = int(round(p["time"].timestamp()))
            fit_r = fit_rec_by_sec.get(sec_k) or fit_rec_by_sec.get(sec_k - 1) or fit_rec_by_sec.get(sec_k + 1)
            if fit_r is not None and abs((fit_r["utc"] - p["time"]).total_seconds()) <= 1.25 and fit_r.get("speed_mps") is not None:
                raw_mps_series.append(float(fit_r["speed_mps"]))
                pt_sources.append("garmin_fit")
                for extra_k in ("stamina", "stamina_potential", "perf_cond"):
                    if extra_k in fit_r:
                        p[extra_k] = fit_r[extra_k]
            elif p["_ext_spd_mps"] is not None:
                raw_mps_series.append(float(p["_ext_spd_mps"]))
                pt_sources.append("gpx_speed_ext")
            else:
                raw_mps_series.append(float(p["_hav_mps"]))
                pt_sources.append("latlon_haversine")

        clean_mps = sanitize_1hz_speed_mps(raw_mps_series, [p["time"] for p in pts])
        for i, p in enumerate(pts):
            src_kind = pt_sources[i]
            if src_kind == "latlon_haversine" and len(pts) > 3:
                # Smooth noisy GPS lat/lon finite differences ONLY where ground-truth sensor speed is absent
                i0, i1 = max(0, i - 1), min(len(pts), i + 2)
                hav_neighbors = [clean_mps[j] for j in range(i0, i1) if pt_sources[j] == "latlon_haversine"] or [clean_mps[i]]
                v_mps = min(sum(hav_neighbors) / len(hav_neighbors), MAX_PLAUSIBLE_BICYCLE_SPEED_MPS)
            else:
                # Ground-truth `.FIT` enhanced_speed / GPX `<gpxtpx:speed>` preserved 1:1 (zero peak shaving!)
                v_mps = min(clean_mps[i], MAX_PLAUSIBLE_BICYCLE_SPEED_MPS)

            v_mph_exact = round(v_mps * MPS_TO_MPH, 2)
            v_mph_1dp = round(v_mps * MPS_TO_MPH, 1)
            v_kmh_1dp = round(v_mps * MPS_TO_KMH, 1)
            p["spd_mps"] = round(v_mps, 3)
            p["spd_mph_exact"] = v_mph_exact
            p["spd_mph"] = v_mph_1dp
            p["speed_mph"] = v_mph_1dp
            p["speed_kmh"] = v_kmh_1dp
            p["spd_kmh"] = v_kmh_1dp
            p["speed_source"] = src_kind

    n_pts = len(pts)
    if n_pts >= 2:
        # 1. Non-causal barometric phase-lead compensation (stops cleanly at pause gaps > 5s)
        sync_ele: list[float] = []
        sync_tot_m: list[float] = []
        for i in range(n_pts):
            if baro_lead_s <= 0.0:
                sync_ele.append(pts[i]["_raw_ele"])
                sync_tot_m.append(pts[i]["_tot_m"])
                continue
            t0 = pts[i]["time"]
            k = i
            interp_val = pts[i]["_raw_ele"]
            interp_m = pts[i]["_tot_m"]
            while k + 1 < n_pts and pts[k + 1]["_gap_s"] <= 5.0:
                dt_next = (pts[k + 1]["time"] - t0).total_seconds()
                if dt_next >= baro_lead_s:
                    dt_prev = (pts[k]["time"] - t0).total_seconds()
                    span = max(dt_next - dt_prev, 1e-6)
                    frac = max(0.0, min(1.0, (baro_lead_s - dt_prev) / span))
                    interp_val = pts[k]["_raw_ele"] + frac * (pts[k + 1]["_raw_ele"] - pts[k]["_raw_ele"])
                    interp_m = pts[k]["_tot_m"] + frac * (pts[k + 1]["_tot_m"] - pts[k]["_tot_m"])
                    break
                k += 1
                interp_val = pts[k]["_raw_ele"]
                interp_m = pts[k]["_tot_m"]
            sync_ele.append(interp_val)
            sync_tot_m.append(interp_m)

        # 2. Symmetric centered spatial window (± half_win_m around current bike position)
        half_win_m = max(10.0, min_grade_window_m * 0.5)
        min_chord_m = max(14.0, min_grade_window_m * 0.4)
        for i in range(n_pts):
            i_back = i
            while i_back > 0 and pts[i_back]["_gap_s"] <= 10.0 and (pts[i]["_tot_m"] - pts[i_back]["_tot_m"]) < half_win_m:
                i_back -= 1
            i_fwd = i
            while i_fwd + 1 < n_pts and pts[i_fwd + 1]["_gap_s"] <= 10.0 and (pts[i_fwd]["_tot_m"] - pts[i]["_tot_m"]) < half_win_m:
                i_fwd += 1
            while i_back > 0 and pts[i_back]["_gap_s"] <= 10.0 and (sync_tot_m[i_fwd] - sync_tot_m[i_back]) < min_grade_window_m:
                i_back -= 1
            horiz_m = sync_tot_m[i_fwd] - sync_tot_m[i_back]
            grad_pct = ((sync_ele[i_fwd] - sync_ele[i_back]) / horiz_m * 100.0) if horiz_m >= min_chord_m else 0.0
            clamped_grad = round(max(-25.0, min(25.0, grad_pct)), 1)
            pts[i]["grad_pct"] = clamped_grad
            pts[i]["gradient_pct"] = clamped_grad

    # 3-second rolling average on barometric gradient ONLY (never shaving ground-truth 1Hz speed or power!)
    if len(pts) > 3:
        raw_grad = [p["grad_pct"] for p in pts]
        for i in range(len(pts)):
            i0, i1 = max(0, i - 1), min(len(pts), i + 2)
            avg_grad = round(sum(raw_grad[i0:i1]) / (i1 - i0), 1)
            pts[i]["grad_pct"] = avg_grad
            pts[i]["gradient_pct"] = avg_grad

    for p in pts:
        p.pop("_raw_ele", None)
        p.pop("_tot_m", None)
        p.pop("_gap_s", None)
        p.pop("_hav_mps", None)
        p.pop("_ext_spd_mps", None)

    return pts, round(tot_m / 1000.0, 2), round(tot_elev_gain_m, 1)


def load_gpx_track(gpx_path: Path, min_grade_window_m: float = 40.0) -> list[dict[str, Any]]:
    """Returns the `.FIT`-fused 1Hz GPX trackpoint stream (`baro_lead_s = 4.5s` + `±20m` centered `40m` grade window)."""
    pts, _, _ = parse_gpx_with_summary(gpx_path, min_grade_window_m=min_grade_window_m)
    return pts


def load_project_telemetry(
    folder_or_gpx: Path,
    *,
    project_name: Optional[str] = None,
    fit_cache_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """
    Loads complete project telemetry (`.FIT`-fused 1Hz points, native `.FIT` or `<gpxdata:lap>` laps,
    ground-truth `max_speed_mph`, `speed_source`, and matched `.FIT` file paths) from a folder or GPX path.
    """
    p = Path(folder_or_gpx).expanduser().resolve()
    if p.is_file() and p.suffix.lower() == ".gpx":
        primary_gpx: Optional[Path] = p
        base_dir = p.parent
    elif p.is_file() and p.suffix.lower() == ".fit":
        fit_data = parse_garmin_fit_file(p)
        return {
            "gpx_path": None,
            "fit_files": [p],
            "points": [],
            "laps": fit_data["laps"],
            "max_speed_mph": fit_data["max_speed_mph"],
            "max_speed_kmh": fit_data["max_speed_kmh"],
            "speed_source": "garmin_fit",
        }
    else:
        base_dir = p
        primary_gpx = None
        for cand_d in _resolve_candidate_project_fit_dirs(base_dir):
            primary_gpx, _ = select_primary_ride_gpx(cand_d, project_name=project_name or base_dir.name)
            if primary_gpx is not None:
                break

    pts: list[dict[str, Any]] = []
    fit_bundle: dict[str, Any] = {"fit_files": [], "laps": [], "max_speed_mph": 0.0, "max_speed_kmh": 0.0}
    gpx_laps: list[dict[str, Any]] = []

    if primary_gpx is not None and primary_gpx.exists():
        pts, _, _ = parse_gpx_with_summary(primary_gpx, fit_cache_dir=fit_cache_dir)
        gpx_laps = parse_gpx_laps(primary_gpx)
        if pts:
            use_cache = _should_use_global_fit_cache(primary_gpx, fit_cache_dir)
            fit_bundle = load_matching_garmin_fit_bundle(
                pts[0]["time"],
                pts[-1]["time"],
                project_dir=base_dir,
                fit_cache_dir=fit_cache_dir,
                include_cache=use_cache,
            )
    else:
        # Check for standalone `.fit` files in project dir when no `.gpx` exists yet
        for cand_d in _resolve_candidate_project_fit_dirs(base_dir):
            local_fits = sorted({*cand_d.glob("*.fit"), *cand_d.glob("*.FIT")})
            if local_fits:
                first_parsed = parse_garmin_fit_file(local_fits[0])
                if first_parsed["start_time_utc"] is not None:
                    fit_bundle = load_matching_garmin_fit_bundle(
                        first_parsed["start_time_utc"],
                        first_parsed["end_time_utc"],
                        project_dir=base_dir,
                        fit_cache_dir=fit_cache_dir,
                        include_cache=bool(fit_cache_dir is not None),
                    )
                    break

    laps = fit_bundle["laps"] if fit_bundle.get("laps") else gpx_laps
    pts_max_mph = max((float(pt.get("spd_mph_exact", pt.get("spd_mph", 0.0))) for pt in pts), default=0.0)
    laps_max_mph = max((float(lp.get("max_speed_mph", 0.0)) for lp in laps), default=0.0)
    max_mph = round(max(float(fit_bundle.get("max_speed_mph") or 0.0), pts_max_mph, laps_max_mph), 2)
    max_kmh = round(max_mph * 1.609344, 1)

    if fit_bundle.get("fit_files"):
        speed_source = "garmin_fit"
    elif any(pt.get("speed_source") == "gpx_speed_ext" for pt in pts):
        speed_source = "gpx_speed_ext"
    elif pts:
        speed_source = "latlon_haversine"
    else:
        speed_source = "none"

    return {
        "gpx_path": primary_gpx,
        "fit_files": list(fit_bundle.get("fit_files") or []),
        "points": pts,
        "laps": laps,
        "max_speed_mph": max_mph,
        "max_speed_kmh": max_kmh,
        "speed_source": speed_source,
    }


def _probe_gpx_date_and_count(gpx_path: Path) -> tuple[Optional[dt.date], int]:
    try:
        root = ET.parse(gpx_path).getroot()
    except Exception:
        return None, 0
    first_date: Optional[dt.date] = None
    count = 0
    for trkpt in root.iter():
        if not trkpt.tag.endswith("trkpt"):
            continue
        count += 1
        if first_date is None:
            for c in trkpt.iter():
                if c.tag.split("}")[-1] == "time" and c.text:
                    try:
                        ts = dt.datetime.fromisoformat(c.text.strip().replace("Z", "+00:00"))
                        first_date = ts.date()
                    except ValueError:
                        pass
                    break
    return first_date, count


def select_primary_ride_gpx(
    folder: Path,
    project_name: Optional[str] = None,
) -> tuple[Optional[Path], list[Path]]:
    """
    Selects the primary ride GPX in `folder` by matching `<trkpt><time>` date against `YYYY-MM-DD`
    in `project_name` (or `folder.name`) before falling back to largest trackpoint count.
    Returns `(primary_gpx, archival_gpx_list)`.
    """
    candidates = sorted({*folder.glob("*.gpx"), *folder.glob("*.GPX")})
    if not candidates:
        return None, []
    if len(candidates) == 1:
        return candidates[0], []

    ref_name = project_name or folder.name
    m_date = re.search(r"(\d{4}-\d{2}-\d{2})", ref_name)
    target_date = dt.date.fromisoformat(m_date.group(1)) if m_date else None

    scored: list[tuple[int, int, Path]] = []
    for gp in candidates:
        g_date, n_pts = _probe_gpx_date_and_count(gp)
        date_rank = 0
        if target_date is not None and g_date is not None:
            day_diff = abs((g_date - target_date).days)
            if day_diff == 0:
                date_rank = 2
            elif day_diff == 1:
                date_rank = 1
        scored.append((date_rank, n_pts, gp))

    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    primary = scored[0][2]
    archival = [gp for gp in candidates if gp != primary]
    return primary, archival


def should_show_telemetry_hud(
    clip_name: str,
    gpx_points: Optional[list[dict[str, Any]]] = None,
    clip_ts: Optional[dt.datetime] = None,
    rolling_speed_mph: Optional[float] = None,
    activity_type: str = "cycling_ride",
    mode: str = "auto",
    window_s: float = 3.0,
    speed_threshold_mph: Optional[float] = None,
    rolling_power_w: Optional[float] = None,
    grade_pct: Optional[float] = None,
    disable_hysteresis: bool = False,
) -> bool:
    """
    Evaluates whether the Telemetry HUD should be visible on a clip.
    In `"auto"` mode for cycling rides, ALWAYS applies low-speed walk-stop hysteresis unless
    `disable_hysteresis=True` is explicitly passed, so walking the bike at a stop (`2.4 mph`, `0W`)
    never flashes the HUD even when `speed_threshold_mph` is set: requires `rolling_speed_mph >= 4.0`
    OR `(rolling_speed_mph >= 2.2 and (rolling_power_w >= 75.0 or abs(grade_pct) >= 3.0))`.
    """
    if clip_name.lower().endswith((".jpg", ".jpeg", ".png", ".heic")):
        return False

    mode_clean = (mode or "auto").strip().lower()
    if mode_clean == "off":
        return False
    if mode_clean == "always":
        return True

    act_key = (activity_type or "cycling_ride").strip().lower()
    is_cycling_auto = (
        (not disable_hysteresis)
        and mode_clean == "auto"
        and act_key in ("cycling_ride", "cycling", "ride")
    )
    eff_threshold = (
        float(speed_threshold_mph)
        if speed_threshold_mph is not None
        else ACTIVITY_SPEED_THRESHOLDS.get(act_key, 2.0)
    )

    def _eval_cycling_hysteresis(spd: float, pwr: float, grad: float) -> bool:
        return bool(spd >= 4.0 or (spd >= 2.2 and (pwr >= 75.0 or abs(grad) >= 3.0)))

    if rolling_speed_mph is not None:
        spd_val = float(rolling_speed_mph)
        if is_cycling_auto:
            return _eval_cycling_hysteresis(
                spd_val,
                float(rolling_power_w or 0.0),
                float(grade_pct or 0.0),
            )
        return spd_val > eff_threshold

    if gpx_points and clip_ts is not None:
        pts_in_win = [p for p in gpx_points if abs((p["time"] - clip_ts).total_seconds()) <= window_s]
        if pts_in_win:
            n_pts = len(pts_in_win)
            avg_spd = sum(float(p.get("spd_mph", 0.0)) for p in pts_in_win) / n_pts
            if is_cycling_auto:
                avg_pwr = (
                    float(rolling_power_w)
                    if rolling_power_w is not None
                    else (sum(float(p.get("pwr") or 0.0) for p in pts_in_win) / n_pts)
                )
                avg_grad = (
                    float(grade_pct)
                    if grade_pct is not None
                    else (sum(float(p.get("grad_pct") or 0.0) for p in pts_in_win) / n_pts)
                )
                return _eval_cycling_hysteresis(avg_spd, avg_pwr, avg_grad)
            return avg_spd > eff_threshold

    return False


def validate_mallorca_toponyms(text: str) -> list[str]:
    """Returns a list of forbidden orthographical Mallorca toponym matches in Russian/Ukrainian text."""
    if not text:
        return []
    violations: list[str] = []
    for pat, _ru_rep, _ua_rep in _FORBIDDEN_TOPONYM_PATTERNS:
        for m in pat.finditer(text):
            violations.append(m.group(0))
    return violations


def normalize_mallorca_toponyms(text: str, lang: str = "ru") -> str:
    """Normalizes RU/UA Mallorca place names to phonetic yeísmo spelling (`Майорка`, `Пойенса`/`Поєнса`, `Сойер`/`Соєр`, `Йук`, `Валдемоса`)."""
    if not text:
        return text
    out = text
    is_ua = lang.strip().lower() in ("ua", "uk")
    for pat, ru_rep, ua_rep in _FORBIDDEN_TOPONYM_PATTERNS:
        rep = ua_rep if is_ua else ru_rep
        out = pat.sub(rep, out)
    return out


def _extract_pt_lat_lon(pt: Any) -> tuple[float, float] | None:
    if isinstance(pt, dict):
        la = pt.get("lat")
        lo = pt.get("lon", pt.get("lng"))
        if la is not None and lo is not None:
            return float(la), float(lo)
        return None
    if isinstance(pt, (list, tuple)) and len(pt) >= 2 and pt[0] is not None and pt[1] is not None:
        return float(pt[0]), float(pt[1])
    return None


def is_point_in_home_geofence(
    lat: float,
    lon: float,
    geofences: Optional[list[tuple[float, float, float]]] = None,
) -> bool:
    """Return True if `(lat, lon)` lies strictly inside any configured home privacy geofence circle."""
    from agvs_core.config import get_home_privacy_geofences

    fences = get_home_privacy_geofences() if geofences is None else list(geofences)
    if not fences:
        return False
    la_f, lo_f = float(lat), float(lon)
    return any(haversine_m(la_f, lo_f, float(h_lat), float(h_lon)) < float(h_rad) for h_lat, h_lon, h_rad in fences)


def was_home_start_masked(
    pts: list[Any],
    geofences: Optional[list[tuple[float, float, float]]] = None,
) -> bool:
    """Return True if `pts` begins inside a configured home privacy geofence circle."""
    if not pts:
        return False
    ll = _extract_pt_lat_lon(pts[0])
    if ll is None:
        return False
    return is_point_in_home_geofence(ll[0], ll[1], geofences=geofences)


def trim_gpx_privacy_endpoints(
    pts: list[Any],
    geofences: Optional[list[tuple[float, float, float]]] = None,
    *,
    scrub_interior: bool = True,
) -> list[Any]:
    """
    Clip start/end trackpoints (and optional mid-ride pass-through points) falling inside any configured
    home geofence circle (`~/.config/antigravity_studio/home_geofence.json` or `AGVS_HOME_GEOFENCE`).
    Supports both dict trackpoints (`{"lat": ..., "lon": ...}`) and `(lat, lon, ele)` tuples.
    """
    from agvs_core.config import get_home_privacy_geofences

    if not pts:
        return []
    fences = get_home_privacy_geofences() if geofences is None else list(geofences)
    if not fences:
        return list(pts)

    def _inside(pt_item: Any) -> bool:
        ll = _extract_pt_lat_lon(pt_item)
        if ll is None:
            return False
        return any(
            haversine_m(ll[0], ll[1], float(h_lat), float(h_lon)) < float(h_rad)
            for h_lat, h_lon, h_rad in fences
        )

    i_lo = 0
    n = len(pts)
    while i_lo < n and _inside(pts[i_lo]):
        i_lo += 1
    i_hi = n - 1
    while i_hi >= i_lo and _inside(pts[i_hi]):
        i_hi -= 1
    if i_lo > i_hi:
        return []
    sliced = pts[i_lo : i_hi + 1]
    if scrub_interior:
        return [p for p in sliced if not _inside(p)]
    return list(sliced)
