"""
agvs_core/telemetry_gpx.py
Unified GPX 1.1 parser (>= 40m horizontal grade smoothing + 3s rolling speed/power),
ride-date primary GPX selector, HUD visibility policy, and Mallorca RU/UA phonetic toponym engine.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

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


def parse_gpx_with_summary(
    gpx_path: Path,
    min_grade_window_m: float = 40.0,
    baro_lead_s: float = 4.5,
) -> tuple[list[dict[str, Any]], float, float]:
    """
    Parses a Garmin/Strava GPX 1.1 file into a unified Imperial + Metric 1Hz stream.
    Applies non-causal barometric phase-lead compensation (`baro_lead_s = 4.5s`, canceling
    Garmin Edge's internal barometric Kalman filter lag relative to instant pedal power)
    and a symmetric centered spatial chord (`± min_grade_window_m / 2`, default `±20 m` = `40 m`)
    so HUD gradients match power surges and road crests in real time without backward-window lag.
    """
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

        for child in trkpt.iter():
            tag = child.tag.split("}")[-1]
            if tag == "ele" and child.text:
                ele = float(child.text)
            elif tag == "time" and child.text:
                ts = dt.datetime.fromisoformat(child.text.strip().replace("Z", "+00:00"))
            elif tag == "hr" and child.text:
                hr = int(float(child.text))
            elif tag == "cad" and child.text:
                cad = int(float(child.text))
            elif tag in ("power", "watts") and child.text:
                pwr = int(float(child.text))

        if ts is None:
            continue

        spd_kmh = 0.0
        dts = 1.0
        if pts:
            prev = pts[-1]
            d = haversine_m(prev["lat"], prev["lon"], lat, lon)
            dts = max((ts - prev["time"]).total_seconds(), 0.001)
            spd_kmh = (d / dts) * 3.6
            tot_m += d
            dele = ele - prev["_raw_ele"]
            if dele > 0.2:
                tot_elev_gain_m += dele

        clamped_spd_kmh = round(min(spd_kmh, 93.3), 1)
        clamped_spd_mph = round(min(spd_kmh * 0.621371, 58.0), 1)

        pts.append({
            "time": ts,
            "lat": lat,
            "lon": lon,
            "_raw_ele": ele,
            "_tot_m": tot_m,
            "_gap_s": dts,
            "ele": round(ele, 1),
            "ele_m": int(round(ele)),
            "ele_ft": int(round(ele * 3.28084)),
            "dist_km": round(tot_m / 1000.0, 2),
            "dist_mi": round(tot_m / 1609.344, 2),
            "speed_kmh": clamped_spd_kmh,
            "spd_kmh": clamped_spd_kmh,
            "spd_mph": clamped_spd_mph,
            "grad_pct": 0.0,
            "gradient_pct": 0.0,
            "hr": hr if hr is not None else 0,
            "cad": cad if cad is not None else 0,
            "pwr": pwr if pwr is not None else 0,
            "power": pwr,
        })

    n_pts = len(pts)
    if n_pts >= 2:
        # 1. Non-causal barometric phase-lead compensation (stops cleanly at pause gaps > 5s)
        #    Track both synced elevation AND its true corresponding cumulative distance (`sync_tot_m`)
        #    so clamping at track ends / pause boundaries never creates an artificial 0% plateau!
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

        # 2. Symmetric centered spatial window (± half_win_m around current bike position;
        #    if clamped at track end / pause, extend lookback to preserve full chord `min_grade_window_m`)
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

    # 3-second rolling average for GPS speed and barometric gradient to prevent 1Hz integer-step flicker,
    # while preserving true 1Hz crank/pedal power meter readings (so peak sprint watts like 840W are exact).
    if len(pts) > 3:
        raw_spd_mph = [p["spd_mph"] for p in pts]
        raw_spd_kmh = [p["speed_kmh"] for p in pts]
        raw_grad = [p["grad_pct"] for p in pts]
        for i in range(len(pts)):
            i0, i1 = max(0, i - 1), min(len(pts), i + 2)
            n_w = i1 - i0
            pts[i]["spd_mph"] = round(sum(raw_spd_mph[i0:i1]) / n_w, 1)
            avg_kmh = round(sum(raw_spd_kmh[i0:i1]) / n_w, 1)
            pts[i]["speed_kmh"] = avg_kmh
            pts[i]["spd_kmh"] = avg_kmh
            avg_grad = round(sum(raw_grad[i0:i1]) / n_w, 1)
            pts[i]["grad_pct"] = avg_grad
            pts[i]["gradient_pct"] = avg_grad

    for p in pts:
        p.pop("_raw_ele", None)
        p.pop("_tot_m", None)
        p.pop("_gap_s", None)

    return pts, round(tot_m / 1000.0, 2), round(tot_elev_gain_m, 1)


def load_gpx_track(gpx_path: Path, min_grade_window_m: float = 40.0) -> list[dict[str, Any]]:
    """Returns the smoothed 1Hz GPX trackpoint stream (`baro_lead_s = 4.5s` + `±20m` centered `40m` grade window)."""
    pts, _, _ = parse_gpx_with_summary(gpx_path, min_grade_window_m=min_grade_window_m)
    return pts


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
) -> bool:
    """
    Evaluates whether the Telemetry HUD should be visible on a clip.
    In `"auto"` mode for cycling rides, applies low-speed walk-stop hysteresis so walking the bike
    at a stop (`2.1 mph`, `0W`) never flashes the HUD: requires `rolling_speed_mph >= 4.0` OR
    `(rolling_speed_mph >= 2.2 and (rolling_power_w >= 75.0 or abs(grade_pct) >= 3.0))`.
    """
    if clip_name.lower().endswith((".jpg", ".jpeg", ".png", ".heic")):
        return False

    mode_clean = (mode or "auto").strip().lower()
    if mode_clean == "off":
        return False
    if mode_clean == "always":
        return True

    act_key = (activity_type or "cycling_ride").strip().lower()
    is_cycling_auto = speed_threshold_mph is None and act_key in ("cycling_ride", "cycling", "ride")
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
