"""Self-hosted zero-login AGVS Ride & Street View Map encoder (`#<slug>` & `#v1.<deflate_raw_base64url>`).

Eliminates third-party login walls (Strava) and outdated road-snapping routing graphs (Google Maps / Garmin
missing newly opened trails like CV Link) while enforcing a strict off-center start/finish & home privacy zone
BEFORE any coordinate ever leaves the local machine — plus two-way Video Timestamp <-> GPS Map synchronization,
clickable chapter pins, and docked YouTube split-view playback.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import math
import re
import zlib
from pathlib import Path
from typing import Any

from agvs_core.config import (
    get_home_privacy_geofences,
    get_studio_root,
    redact_private_residence_pii,
    resolve_project_raw_media_dir,
)
from agvs_core.telemetry_gpx import (
    haversine_m,
    load_gpx_track,
    select_primary_ride_gpx,
    trim_gpx_privacy_endpoints,
    was_home_start_masked,
)

DEFAULT_AGVS_RIDE_MAP_BASE_URL = "https://akomlik.github.io/antigravity-video-studio/ride-map/"
RIDE_MAP_ROUTES_DIR = Path(__file__).resolve().parent.parent / "docs" / "ride-map" / "routes"

_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})")
_RAW_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_DESC_CHAPTER_RE = re.compile(r"(?m)^\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*(?:[—–·•|-]\s*|\s+)(.+?)\s*$")


def _extract_yt_id(val: Any) -> str | None:
    s = str(val or "").strip()
    if not s or "YOUR_VIDEO" in s.upper():
        return None
    m = _YT_ID_RE.search(s)
    if m:
        return m.group(1)
    if _RAW_YT_ID_RE.match(s):
        return s
    return None


def _parse_iso_utc(val: Any) -> dt.datetime | None:
    if isinstance(val, dt.datetime):
        return val.astimezone(dt.timezone.utc) if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)
    s = str(val or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def _parse_mmss_to_sec(tc: str) -> float:
    parts = [int(p) for p in tc.strip().split(":")]
    if len(parts) == 3:
        return float(parts[0] * 3600 + parts[1] * 60 + parts[2])
    if len(parts) == 2:
        return float(parts[0] * 60 + parts[1])
    return 0.0


def _smart_truncate_chapter_label(lbl: str, max_chars: int = 68) -> str:
    """Clean and word-boundary-truncate chapter labels (never chopping mid-word like 'U-turn. A')."""
    s = re.sub(r"\s+", " ", lbl).strip()
    if len(s) <= max_chars:
        return s
    first_sent = re.split(r"(?<=[.!?])\s+", s, maxsplit=1)[0].strip()
    if 14 <= len(first_sent) <= max_chars:
        return first_sent.rstrip(".")
    cut = s[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-—–.")
    return f"{cut}…" if cut else s[:max_chars]


def _rdp_simplify_gpx(pts: list[dict[str, Any]], tolerance_m: float = 13.5) -> list[dict[str, Any]]:
    """Simplify a 1Hz GPX track via Ramer-Douglas-Peucker in local meters (`tolerance_m`), preserving exact trail geometry."""
    if len(pts) <= 2:
        return list(pts)

    keep = [False] * len(pts)
    keep[0] = True
    keep[-1] = True
    stack: list[tuple[int, int]] = [(0, len(pts) - 1)]

    while stack:
        i0, i1 = stack.pop()
        if i1 - i0 <= 1:
            continue
        lat0, lon0 = float(pts[i0]["lat"]), float(pts[i0]["lon"])
        lat1, lon1 = float(pts[i1]["lat"]), float(pts[i1]["lon"])
        ele0 = float(pts[i0].get("ele") if pts[i0].get("ele") is not None else (float(pts[i0].get("ele_ft", 0.0)) * 0.3048))
        ele1 = float(pts[i1].get("ele") if pts[i1].get("ele") is not None else (float(pts[i1].get("ele_ft", 0.0)) * 0.3048))
        cos_lat = math.cos(math.radians(0.5 * (lat0 + lat1)))
        dx = (lon1 - lon0) * cos_lat * 111_320.0
        dy = (lat1 - lat0) * 110_540.0
        seg_len2 = dx * dx + dy * dy

        max_d = -1.0
        split_idx = i0
        for k in range(i0 + 1, i1):
            px = (float(pts[k]["lon"]) - lon0) * cos_lat * 111_320.0
            py = (float(pts[k]["lat"]) - lat0) * 110_540.0
            ele_k = float(pts[k].get("ele") if pts[k].get("ele") is not None else (float(pts[k].get("ele_ft", 0.0)) * 0.3048))
            if seg_len2 < 1e-6:
                t = 0.0
                d_horiz = math.hypot(px, py)
            else:
                t = max(0.0, min(1.0, (px * dx + py * dy) / seg_len2))
                d_horiz = math.hypot(px - t * dx, py - t * dy)
            dz_weighted = abs(ele_k - (ele0 + t * (ele1 - ele0))) * 3.0
            d = math.hypot(d_horiz, dz_weighted)
            if d > max_d:
                max_d = d
                split_idx = k

        if max_d > tolerance_m and split_idx not in (i0, i1):
            keep[split_idx] = True
            stack.append((i0, split_idx))
            stack.append((split_idx, i1))

    return [pt for pt, flag in zip(pts, keep) if flag]


def _compute_true_track_distance_and_gain(pts: list[dict[str, Any]]) -> tuple[float, int]:
    """Compute true full-ride `(distance_mi, elevation_ft)` BEFORE spatial privacy endpoint clipping."""
    if len(pts) < 2:
        return 0.0, 0
    last_km = pts[-1].get("dist_km")
    last_mi = pts[-1].get("dist_mi")
    tot_m = 0.0
    gain_m = 0.0
    for idx, p in enumerate(pts):
        lat_f, lon_f = float(p["lat"]), float(p["lon"])
        ele_m = float(p.get("ele") if p.get("ele") is not None else (float(p.get("ele_ft", 0.0)) * 0.3048))
        if idx > 0:
            tot_m += haversine_m(float(pts[idx - 1]["lat"]), float(pts[idx - 1]["lon"]), lat_f, lon_f)
            prev_ele = float(
                pts[idx - 1].get("ele")
                if pts[idx - 1].get("ele") is not None
                else (float(pts[idx - 1].get("ele_ft", 0.0)) * 0.3048)
            )
            if ele_m > prev_ele + 0.8:
                gain_m += ele_m - prev_ele
    dist_mi = (
        float(last_mi)
        if last_mi is not None and float(last_mi) > 0.0
        else ((float(last_km) / 1.609344) if last_km is not None and float(last_km) > 0.0 else (tot_m / 1609.344))
    )
    return round(dist_mi, 2), int(round(gain_m * 3.28084))


def trim_gpx_for_public_privacy(
    pts: list[dict[str, Any]],
    *,
    start_end_radius_m: float = 420.0,
    geofences: list[tuple[float, float, float]] | None = None,
) -> list[dict[str, Any]]:
    """
    Clip start/end points inside any configured permanent home geofence (`get_home_privacy_geofences()`,
    default `400 m` radius, zero private coords in Git) AND strip off-center start/finish door circles on
    unmasked starts/finishes.
    """
    if len(pts) < 10:
        return []

    fences = get_home_privacy_geofences() if geofences is None else list(geofences)
    p_start_orig, p_end_orig = pts[0], pts[-1]
    max_span_m = max(
        haversine_m(float(p["lat"]), float(p["lon"]), float(p_start_orig["lat"]), float(p_start_orig["lon"]))
        for p in pts[:: max(1, len(pts) // 80)]
    )
    min_req_span = max(start_end_radius_m, max((f[2] for f in fences), default=0.0)) * 1.4
    if max_span_m < min_req_span:
        return []

    start_was_fenced = was_home_start_masked(pts, geofences=fences)
    end_was_fenced = was_home_start_masked([pts[-1]], geofences=fences)
    fenced_pts = trim_gpx_privacy_endpoints(pts, geofences=fences, scrub_interior=True)
    if len(fenced_pts) < 6:
        return []

    i_lo = 0
    if not start_was_fenced and start_end_radius_m > 0.0:
        p_start = fenced_pts[0]
        c_start_lat = float(p_start["lat"]) + 0.00085
        c_start_lon = float(p_start["lon"]) - 0.00075
        while i_lo < len(fenced_pts) and haversine_m(float(fenced_pts[i_lo]["lat"]), float(fenced_pts[i_lo]["lon"]), c_start_lat, c_start_lon) < start_end_radius_m:
            i_lo += 1

    i_hi = len(fenced_pts) - 1
    if not end_was_fenced and start_end_radius_m > 0.0:
        p_end = fenced_pts[-1]
        c_end_lat = float(p_end["lat"]) - 0.00075
        c_end_lon = float(p_end["lon"]) + 0.00085
        while i_hi > i_lo and haversine_m(float(fenced_pts[i_hi]["lat"]), float(fenced_pts[i_hi]["lon"]), c_end_lat, c_end_lon) < start_end_radius_m:
            i_hi -= 1

    trimmed = fenced_pts[i_lo : i_hi + 1]
    return trimmed if len(trimmed) >= 6 else []


def _interpolate_route_pos(keyframes: list[list[float]], sec: float, max_idx: int) -> float:
    """Piecewise-linearly interpolate fractional simplified-route index `[0 .. max_idx]` at video time `sec`."""
    if not keyframes or max_idx <= 0:
        return 0.0
    if sec <= keyframes[0][0]:
        return float(keyframes[0][1])
    if sec >= keyframes[-1][0]:
        return float(keyframes[-1][1])
    for i in range(len(keyframes) - 1):
        t0, idx0 = keyframes[i][0], keyframes[i][1]
        t1, idx1 = keyframes[i + 1][0], keyframes[i + 1][1]
        if t0 <= sec <= t1:
            span = t1 - t0
            frac = ((sec - t0) / span) if span > 1e-3 else 0.0
            return round(max(0.0, min(float(max_idx), idx0 + frac * (idx1 - idx0))), 2)
    return float(keyframes[-1][1])


def _compact_keyframes(raw_kf: list[tuple[float, float]]) -> list[list[float]]:
    """Deduplicate identical timestamps and drop strictly collinear intermediate `[sec, idx]` points."""
    if not raw_kf:
        return []
    dedup: list[tuple[float, float]] = []
    for t_s, idx_v in raw_kf:
        t_r = round(float(t_s), 1)
        i_r = round(float(idx_v), 2)
        if dedup and abs(dedup[-1][0] - t_r) < 0.05:
            dedup[-1] = (t_r, max(dedup[-1][1], i_r))
        else:
            dedup.append((t_r, i_r))
    if len(dedup) <= 2:
        return [[t, idx] for t, idx in dedup]

    out: list[tuple[float, float]] = [dedup[0]]
    for k in range(1, len(dedup) - 1):
        t_prev, i_prev = out[-1]
        t_curr, i_curr = dedup[k]
        t_next, i_next = dedup[k + 1]
        # Collapse flat plateau middle points and near-collinear ramps
        if i_prev == i_curr == i_next:
            continue
        dt_tot = t_next - t_prev
        if dt_tot > 0.1:
            pred = i_prev + ((t_curr - t_prev) / dt_tot) * (i_next - i_prev)
            if abs(pred - i_curr) < 0.35:
                continue
        out.append((t_curr, i_curr))
    out.append(dedup[-1])
    return [[t, idx if idx != int(idx) else int(idx)] for t, idx in out]


def extract_project_video_sync_metadata(
    proj_dir: Path,
    simp_pts: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Build privacy-safe two-way Video <-> GPS synchronization metadata `{yt, yt_ru, dur, k, c}`
    mapping timeline seconds directly onto the already privacy-trimmed `simp_pts[0 .. N-1]`.
    Never introduces new coordinates — only indexes into `simp_pts`!
    """
    out: dict[str, Any] = {}
    if not proj_dir or not proj_dir.exists() or len(simp_pts) < 2:
        return out

    max_idx = len(simp_pts) - 1
    yt_meta: dict[str, Any] = {}
    ym_path = proj_dir / "youtube_metadata.json"
    if ym_path.exists():
        try:
            yt_meta = json.loads(ym_path.read_text(encoding="utf-8"))
        except Exception:
            yt_meta = {}

    spec: dict[str, Any] = {}
    spec_path = proj_dir / "timeline_spec.json"
    if spec_path.exists():
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            spec = {}

    manifest: dict[str, Any] = {}
    man_path = proj_dir / "project_manifest.json"
    if man_path.exists():
        try:
            manifest = json.loads(man_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    yt_id = _extract_yt_id(
        yt_meta.get("published_video_id")
        or yt_meta.get("youtube_video_id")
        or yt_meta.get("published_youtube_url")
    )
    if yt_id:
        out["yt"] = yt_id
    ed_urls = yt_meta.get("edition_urls") if isinstance(yt_meta.get("edition_urls"), dict) else {}
    yt_ru = _extract_yt_id((ed_urls or {}).get("ru"))
    if yt_ru and yt_ru != yt_id:
        out["yt_ru"] = yt_ru

    # Prepare lookup structures over `simp_pts`
    pt_epochs: list[float | None] = []
    valid_epochs: list[tuple[float, int]] = []
    for idx, p in enumerate(simp_pts):
        t_dt = _parse_iso_utc(p.get("time"))
        ep = t_dt.timestamp() if t_dt is not None else None
        pt_epochs.append(ep)
        if ep is not None:
            valid_epochs.append((ep, idx))

    gpx_min_ep = valid_epochs[0][0] if valid_epochs else None
    gpx_max_ep = valid_epochs[-1][0] if valid_epochs else None

    def _idx_for_epoch(ep: float) -> float:
        if not valid_epochs:
            return 0.0
        if ep <= valid_epochs[0][0]:
            return float(valid_epochs[0][1])
        if ep >= valid_epochs[-1][0]:
            return float(valid_epochs[-1][1])
        for j in range(len(valid_epochs) - 1):
            e0, i0 = valid_epochs[j]
            e1, i1 = valid_epochs[j + 1]
            if e0 <= ep <= e1:
                span = e1 - e0
                frac = ((ep - e0) / span) if span > 1e-3 else 0.0
                return round(i0 + frac * (i1 - i0), 2)
        return float(valid_epochs[-1][1])

    def _idx_for_dist_km(dkm: float) -> float:
        best_i = 0
        best_d = float("inf")
        for idx, p in enumerate(simp_pts):
            p_km = p.get("dist_km")
            if p_km is not None:
                df = abs(float(p_km) - dkm)
                if df < best_d:
                    best_d = df
                    best_i = idx
        return float(best_i)

    def _idx_for_latlon(lat: float, lon: float) -> float | None:
        best_i = 0
        best_m = float("inf")
        for idx, p in enumerate(simp_pts):
            dm = haversine_m(lat, lon, float(p["lat"]), float(p["lon"]))
            if dm < best_m:
                best_m = dm
                best_i = idx
        return float(best_i) if best_m <= 650.0 else None

    inv_by_name: dict[str, dict[str, Any]] = {}
    for it in manifest.get("media_inventory") or []:
        if isinstance(it, dict) and it.get("filename"):
            inv_by_name[Path(str(it["filename"])).name] = it

    cuts = spec.get("cuts") if isinstance(spec.get("cuts"), list) else []
    raw_kf: list[tuple[float, float]] = []
    t_cursor = 0.0
    max_seen_idx = 0.0

    for c in cuts:
        if not isinstance(c, dict):
            continue
        dur = max(0.0, float(c.get("dur", 0.0) or 0.0))
        if dur <= 0.0:
            continue
        src = str(c.get("source") or "").strip()
        src_low = src.lower()
        desc_low = str(c.get("desc") or "").lower()
        is_exempt = (
            bool(c.get("is_flashback"))
            or "archival/" in src_low
            or src.startswith("../")
            or "flashback" in desc_low
            or src_low.startswith(("ai_", "bookend_", "dualcam_", "nb3_"))
            or str(c.get("archival_treatment") or "none").lower() != "none"
            or bool(c.get("conceptual_illustration"))
        )
        if not is_exempt and src:
            item = inv_by_name.get(Path(src).name)
            ed = (item or {}).get("editorial") if isinstance((item or {}).get("editorial"), dict) else {}
            allow_ooo = bool(c.get("allow_out_of_order"))
            mapped_pair: tuple[float, float] | None = None

            if item and item.get("media_type") == "video" and valid_epochs:
                base_dt = _parse_iso_utc(item.get("creation_time_utc"))
                if base_dt is not None:
                    src_in = max(0.0, float(c.get("src_in", 0.0) or 0.0))
                    ep0 = base_dt.timestamp() + src_in
                    ep1 = ep0 + dur
                    # Ignore pre-ride or post-ride indoor clips far outside the GPX recording window
                    if gpx_min_ep is not None and gpx_max_ep is not None:
                        if (gpx_min_ep - 600.0) <= ep0 <= (gpx_max_ep + 600.0):
                            mapped_pair = (_idx_for_epoch(ep0), _idx_for_epoch(ep1))
            if mapped_pair is None and ed and ed.get("in_gpx_ride_window") and ed.get("distance_km") is not None:
                i_d = _idx_for_dist_km(float(ed["distance_km"]))
                mapped_pair = (i_d, i_d)
            if mapped_pair is None and item and item.get("qt_lat") is not None and item.get("qt_lon") is not None:
                i_ll = _idx_for_latlon(float(item["qt_lat"]), float(item["qt_lon"]))
                if i_ll is not None:
                    mapped_pair = (i_ll, i_ll)

            if mapped_pair is not None:
                i0, i1 = mapped_pair
                if not allow_ooo:
                    i0 = max(max_seen_idx, i0)
                    i1 = max(i0, i1)
                    max_seen_idx = max(max_seen_idx, i1)
                raw_kf.append((t_cursor, i0))
                raw_kf.append((t_cursor + dur, i1))

        t_cursor += dur

    total_dur = round(t_cursor, 1)

    # Extract chapters (1: declarative timeline_spec.chapters, 2: youtube_metadata description MM:SS lines)
    raw_chapters: list[tuple[float, str]] = []
    if isinstance(spec.get("chapters"), list) and len(spec["chapters"]) >= 2:
        for ch in spec["chapters"]:
            if isinstance(ch, dict) and ch.get("label"):
                raw_chapters.append((max(0.0, float(ch.get("start_s", 0.0) or 0.0)), str(ch["label"]).strip()))
    if not raw_chapters:
        # Prefer English localization chapters when available, else primary description chapters
        en_desc = ((yt_meta.get("localizations") or {}).get("en") or {}).get("description") or ""
        pri_desc = str(yt_meta.get("description") or "")
        for cand_desc in (pri_desc, en_desc):
            matches = _DESC_CHAPTER_RE.findall(cand_desc)
            if len(matches) >= 2:
                for tc_s, lbl_s in matches:
                    sec_v = _parse_mmss_to_sec(tc_s)
                    raw_chapters.append((sec_v, lbl_s.strip()))
                break

    if total_dur <= 0.0 and raw_chapters:
        total_dur = round(max(ch[0] for ch in raw_chapters) + 30.0, 1)

    if total_dur > 0.0:
        out["dur"] = total_dur
        if raw_kf:
            first_i = raw_kf[0][1]
            last_i = max(raw_kf[-1][1], max_seen_idx)
            anchored = [(0.0, first_i), *raw_kf, (total_dur, last_i)]
            keyframes = _compact_keyframes(anchored)
        else:
            keyframes = [[0.0, 0], [total_dur, max_idx]]
        out["k"] = keyframes

        if raw_chapters:
            clean_chapters: list[list[Any]] = []
            seen_secs: set[int] = set()
            for ch_sec, ch_lbl in sorted(raw_chapters, key=lambda x: x[0]):
                if ch_sec > total_dur + 5.0:
                    continue
                sec_key = int(round(ch_sec))
                if sec_key in seen_secs:
                    continue
                seen_secs.add(sec_key)
                safe_lbl = redact_private_residence_pii(ch_lbl).strip()
                safe_lbl = _smart_truncate_chapter_label(safe_lbl, max_chars=68)
                if not safe_lbl:
                    continue
                c_pos = _interpolate_route_pos(keyframes, ch_sec, max_idx)
                clean_chapters.append([round(ch_sec, 1), c_pos, safe_lbl])
            if clean_chapters:
                out["c"] = clean_chapters

    return out


def build_ride_map_payload_dict(
    gpx_path: Path,
    *,
    title: str = "",
    distance_mi: float | None = None,
    elevation_ft: float | None = None,
    tolerance_m: float = 14.0,
    max_url_chars: int = 900,
    proj_dir: Path | None = None,
    include_video_sync: bool = False,
) -> dict[str, Any] | None:
    """Build privacy-trimmed delta-encoded payload dict `{t, mi, ft, d, [yt, yt_ru, dur, k, c]}`."""
    if not gpx_path.exists():
        return None
    pts = load_gpx_track(gpx_path)
    true_mi, true_ft = _compute_true_track_distance_and_gain(pts)
    safe_pts = trim_gpx_for_public_privacy(pts)
    if len(safe_pts) < 6:
        return None

    eff_dist_mi = distance_mi if distance_mi is not None else (true_mi if true_mi > 0.0 else None)
    eff_elev_ft = elevation_ft if elevation_ft is not None else (true_ft if true_ft > 0 else None)

    clean_title = redact_private_residence_pii(title or gpx_path.stem.replace("_", " ")).strip()[:72]
    eff_tol = float(tolerance_m)
    for _ in range(4):
        simp = _rdp_simplify_gpx(safe_pts, tolerance_m=eff_tol)
        deltas: list[list[int]] = []
        la_prev, lo_prev, el_prev = 0, 0, 0
        for p in simp:
            la = int(round(float(p["lat"]) * 100_000))
            lo = int(round(float(p["lon"]) * 100_000))
            ele_m = float(p.get("ele") if p.get("ele") is not None else (float(p.get("ele_ft", 0.0)) * 0.3048))
            el = int(round(ele_m * 10.0))
            deltas.append([la - la_prev, lo - lo_prev, el - el_prev])
            la_prev, lo_prev, el_prev = la, lo, el

        payload: dict[str, Any] = {"t": clean_title, "d": deltas}
        if eff_dist_mi is not None:
            payload["mi"] = round(float(eff_dist_mi), 2)
        if eff_elev_ft is not None:
            payload["ft"] = int(round(float(eff_elev_ft)))

        if include_video_sync and proj_dir is not None:
            sync_meta = extract_project_video_sync_metadata(proj_dir, simp)
            payload.update(sync_meta)

        token = encode_payload_to_hash_token(payload)
        if len(token) <= max_url_chars or eff_tol >= 36.0:
            return payload
        eff_tol *= 1.45
    return None


def encode_payload_to_hash_token(payload: dict[str, Any]) -> str:
    """Compress payload JSON with raw DEFLATE (`wbits=-15`) and base64url-encode as `v1.<token>`."""
    raw_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    comp = zlib.compressobj(level=9, wbits=-15)
    deflated = comp.compress(raw_bytes) + comp.flush()
    b64 = base64.urlsafe_b64encode(deflated).decode("ascii").rstrip("=")
    return f"v1.{b64}"


def _is_non_route_social_or_indoor_project(proj_dir: Path) -> bool:
    """Guard against emitting a cycling GPS route map on party/dinner/indoor folders that share a day's raw GPX."""
    name_low = proj_dir.name.lower()
    if any(tok in name_low for tok in ("_zumba", "_dinner", "_circus", "_x3_bar")) and "ride" not in name_low:
        return True
    man_p = proj_dir / "project_manifest.json"
    if man_p.exists():
        try:
            man = json.loads(man_p.read_text(encoding="utf-8"))
            genre = str(man.get("detected_genre") or "").strip().lower()
            if genre in ("party_event", "social_event", "indoor_workout", "archival_slideshow"):
                return True
        except Exception:
            pass
    return False


def _resolve_project_title_and_stats(
    proj_dir: Path,
    title: str = "",
    distance_mi: float | None = None,
    elevation_ft: float | None = None,
) -> tuple[str, float | None, float | None]:
    eff_title = title.strip()
    eff_mi = distance_mi
    eff_ft = elevation_ft
    if not eff_title and (proj_dir / "youtube_metadata.json").exists():
        try:
            ym = json.loads((proj_dir / "youtube_metadata.json").read_text(encoding="utf-8"))
            eff_title = str(ym.get("title") or "").strip()
        except Exception:
            pass
    if (eff_mi is None or eff_ft is None or not eff_title) and (proj_dir / "timeline_spec.json").exists():
        try:
            sp = json.loads((proj_dir / "timeline_spec.json").read_text(encoding="utf-8"))
            bk = sp.get("bookends") or {}
            if eff_mi is None and bk.get("distance_mi") is not None:
                eff_mi = float(bk["distance_mi"])
            if eff_ft is None and bk.get("elevation_ft") is not None:
                eff_ft = float(bk["elevation_ft"])
            if not eff_title and bk.get("short_title"):
                eff_title = str(bk["short_title"]).strip()
        except Exception:
            pass
    return eff_title, eff_mi, eff_ft


def export_project_ride_map_route_json(
    proj_dir: Path,
    *,
    title: str = "",
    distance_mi: float | None = None,
    elevation_ft: float | None = None,
    tolerance_m: float = 8.0,
    routes_dir: Path = RIDE_MAP_ROUTES_DIR,
) -> tuple[str, Path] | None:
    """
    Writes privacy-trimmed `{t, mi, ft, d, [yt, yt_ru, dur, k, c]}` JSON to `docs/ride-map/routes/<slug>.json`
    so the public URL stays ultra-short (`.../ride-map/#<slug>`, ~85 chars instead of 940 chars)
    while preserving 3D GPS fidelity, chapter pins, and real-time YouTube video sync.
    """
    if _is_non_route_social_or_indoor_project(proj_dir):
        return None
    raw_dir = resolve_project_raw_media_dir(proj_dir)
    gpx_pick = select_primary_ride_gpx(raw_dir) if (raw_dir and raw_dir.exists()) else None
    gpx_path = gpx_pick[0] if isinstance(gpx_pick, tuple) else gpx_pick
    if gpx_path is None or not Path(gpx_path).exists():
        cands = sorted(list(raw_dir.glob("*.gpx")) + list(raw_dir.glob("*.GPX"))) if (raw_dir and raw_dir.exists()) else []
        gpx_path = cands[0] if cands else None
    if gpx_path is None:
        return None

    eff_title, eff_mi, eff_ft = _resolve_project_title_and_stats(proj_dir, title, distance_mi, elevation_ft)
    payload = build_ride_map_payload_dict(
        Path(gpx_path),
        title=eff_title,
        distance_mi=eff_mi,
        elevation_ft=eff_ft,
        tolerance_m=tolerance_m,
        max_url_chars=250_000,
        proj_dir=proj_dir,
        include_video_sync=True,
    )
    if not payload:
        return None
    slug = proj_dir.name.replace(",", "_")
    routes_dir.mkdir(parents=True, exist_ok=True)
    out_json = routes_dir / f"{slug}.json"
    out_json.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    return slug, out_json


def build_project_ride_map_url(
    proj_dir: Path,
    *,
    title: str = "",
    distance_mi: float | None = None,
    elevation_ft: float | None = None,
    base_url: str = DEFAULT_AGVS_RIDE_MAP_BASE_URL,
    max_url_chars: int = 900,
    prefer_short_slug: bool = True,
) -> str | None:
    """Resolve a project's primary `.gpx` and return its zero-login self-hosted `#<slug>` (or `#v1.<token>`) URL."""
    if prefer_short_slug and base_url == DEFAULT_AGVS_RIDE_MAP_BASE_URL:
        exported = export_project_ride_map_route_json(
            proj_dir,
            title=title,
            distance_mi=distance_mi,
            elevation_ft=elevation_ft,
        )
        if exported is not None:
            slug, _ = exported
            return f"{base_url.rstrip('/')}/#{slug}"

    raw_dir = resolve_project_raw_media_dir(proj_dir)
    gpx_pick = select_primary_ride_gpx(raw_dir) if (raw_dir and raw_dir.exists()) else None
    gpx_path = gpx_pick[0] if isinstance(gpx_pick, tuple) else gpx_pick
    if gpx_path is None or not Path(gpx_path).exists():
        cands = sorted(list(raw_dir.glob("*.gpx")) + list(raw_dir.glob("*.GPX"))) if (raw_dir and raw_dir.exists()) else []
        gpx_path = cands[0] if cands else None
    if gpx_path is None:
        return None

    eff_title, eff_mi, eff_ft = _resolve_project_title_and_stats(proj_dir, title, distance_mi, elevation_ft)
    payload = build_ride_map_payload_dict(
        Path(gpx_path),
        title=eff_title,
        distance_mi=eff_mi,
        elevation_ft=eff_ft,
        max_url_chars=max_url_chars,
    )
    if not payload:
        return None
    token = encode_payload_to_hash_token(payload)
    return f"{base_url.rstrip('/')}/#{token}"


_RIDE_MAP_LINE_LABELS: dict[str, str] = {
    "en": "🗺️ Interactive Map, Street View & Synced Video:",
    "ru": "🗺️ Интерактивная карта, Street View и таймкоды:",
    "uk": "🗺️ Інтерактивна карта, Street View і таймкоди:",
    "ua": "🗺️ Інтерактивна карта, Street View і таймкоди:",
    "es": "🗺️ Mapa interactivo, Street View y vídeo:",
    "tr": "🗺️ Etkileşimli Harita, Street View ve Video:",
}

_RIDE_NOTES_HEADERS: dict[str, str] = {
    "en": "📊 RIDE & GEAR",
    "ru": "📊 МАРШРУТ И ВЕЛОСИПЕД",
    "uk": "📊 МАРШРУТ І ВЕЛОСИПЕД",
    "ua": "📊 МАРШРУТ І ВЕЛОСИПЕД",
    "es": "📊 RUTA Y BICICLETA",
    "tr": "📊 ROTA VE BİSİKLET",
}

_MONTHS_EN = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTHS_RU = ("", "янв.", "февр.", "марта", "апр.", "мая", "июня", "июля", "авг.", "сент.", "окт.", "нояб.", "дек.")
_MONTHS_UK = ("", "січ.", "лют.", "берез.", "квіт.", "трав.", "черв.", "лип.", "серп.", "верес.", "жовт.", "листоп.", "груд.")


def format_human_ride_date(iso_or_slug: str, lang: str = "en") -> str | None:
    """Format `2026-12-10...` as `Dec 10, 2026` (`10 дек. 2026` in RU, `10 груд. 2026` in UK/UA)."""
    m = re.search(r"(?:^|[^0-9])(20\d{2})-(\d{2})-(\d{2})(?:[^0-9]|$)", str(iso_or_slug or ""))
    if not m:
        return None
    yr, mo, dy = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= mo <= 12 and 1 <= dy <= 31):
        return None
    lg = (lang or "en").lower()[:2]
    if lg == "ru":
        return f"{dy} {_MONTHS_RU[mo]} {yr}"
    if lg in ("uk", "ua"):
        return f"{dy} {_MONTHS_UK[mo]} {yr}"
    return f"{_MONTHS_EN[mo]} {dy}, {yr}"


def _compact_separator_bars_if_near_yt_limit(text: str, max_utf8_bytes: int = 4840) -> str:
    """Replace 60-byte UTF-8 `━━━━━━━━━━━━━━━━━━━━` bars with `───` before YouTube's 5,000-byte ceiling is reached."""
    if len(text.encode("utf-8")) <= max_utf8_bytes:
        return text
    compacted = re.sub(r"[━─—]{5,}", "───", text)
    if len(compacted.encode("utf-8")) <= max_utf8_bytes:
        return compacted
    return re.sub(r"\n{3,}", "\n\n", compacted)


def inject_ride_map_into_description(desc: str, map_url: str, lang: str = "en") -> str:
    """
    Idempotently place the interactive `#<slug>` GPS Map + Synced Video URL on **Line 1** (visible above `...more`,
    with Line 2 immediately starting the story hook) AND streamline any legacy `📊 RIDE & TRIP NOTES` block:
      - Drops `📅 Project: 2026-...` internal folder slugs (folding a human date onto the `📏` stats line)
      - Drops ALL-CAPS bookend-echo `🗺️ Route:` lines and duplicate bottom `🌐 Interactive GPS Map` lines
      - Renames `📊 RIDE & TRIP NOTES (IMPERIAL & METRIC)` -> `📊 RIDE & GEAR` (localized)
    Preserves 100% of historical non-AGVS descriptions untouched below Line 1.
    """
    if not map_url:
        return desc
    lg = (lang or "en").lower()[:2]
    base_desc = (desc or "").replace("🇷🇺", "🌐")
    label = _RIDE_MAP_LINE_LABELS.get(lg, _RIDE_MAP_LINE_LABELS["en"])
    top_map_line = f"{label} {map_url}"

    raw_lines = base_desc.splitlines()
    has_corridors = any(ln.strip().startswith("🧭") for ln in raw_lines)
    extracted_human_date: str | None = None

    # Pass 1: strip any existing ride-map URL lines + harvest date from `📅 Project:` slug before dropping it
    filtered: list[str] = []
    for ln in raw_lines:
        st = ln.strip()
        if "akomlik.github.io/antigravity-video-studio/ride-map/" in st:
            continue
        if st.startswith(("🌐 Interactive GPS Map", "🗺️ Interactive Map", "🌐 Интерактивная GPS-карта", "🗺️ Интерактивная карта", "🌐 Інтерактивна GPS-карта", "🗺️ Інтерактивна карта")):
            continue
        if st.startswith("📅 Project:"):
            if extracted_human_date is None:
                extracted_human_date = format_human_ride_date(st, lang=lg)
            continue
        if st.startswith("📊 RIDE & TRIP NOTES"):
            filtered.append(_RIDE_NOTES_HEADERS.get(lg, _RIDE_NOTES_HEADERS["en"]))
            continue
        if st.startswith("🗺️ Route:"):
            route_val = st.split(":", 1)[1].strip() if ":" in st else ""
            alpha_chars = [ch for ch in route_val if ch.isalpha()]
            upper_ratio = (sum(1 for ch in alpha_chars if ch.isupper()) / len(alpha_chars)) if alpha_chars else 0.0
            # Drop ALL-CAPS bookend subtitles or redundant Route lines when `🧭 Corridors` already exists
            if has_corridors or upper_ratio >= 0.58 or "DIRECTOR'S CUT" in route_val.upper():
                continue
        if st.startswith("🧭 Street-by-Street Corridors"):
            val = st.split(":", 1)[1].strip() if ":" in st else st
            corr_lbl = "🧭 Маршрут:" if lg in ("ru", "uk", "ua") else "🧭 Corridors:"
            filtered.append(f"{corr_lbl} {val}")
            continue
        if st.startswith("🚲 Bike:"):
            val = st[len("🚲 Bike:"):].strip()
            val = re.sub(r"\s*[·•|-]\s*Cestbon Under-Garmin Mount\b", "", val, flags=re.IGNORECASE).strip()
            filtered.append(f"🚲 {val}")
            continue
        if st.startswith("🧡 Strava Ride & Telemetry:"):
            val = st.split(":", 1)[1].strip()
            filtered.append(f"🧡 Strava: {val}")
            continue
        filtered.append(ln)

    # Pass 2: clean `📏 Distance & Elevation:` line and tuck in `extracted_human_date` if not already present
    final_body: list[str] = []
    for ln in filtered:
        st = ln.strip()
        if st.startswith("📏"):
            val = re.sub(r"^📏\s*(?:Distance\s*&\s*Elevation:\s*)?", "", st, flags=re.IGNORECASE).strip()
            # Format bare elevation `· 1788 ft (` -> `· +1,788 ft (`
            val = re.sub(
                r"·\s*(\d{3,5})\s*ft\b",
                lambda m_ft: f"· +{int(m_ft.group(1)):,} ft",
                val,
            )
            if extracted_human_date and extracted_human_date not in val and not re.search(r"\b20\d{2}\b", val):
                val = f"{val} · {extracted_human_date}"
            final_body.append(f"📏 {val}")
        else:
            final_body.append(ln)

    # Strip leading blank lines so Line 2 immediately starts the story sentence above YouTube's `...more` fold!
    while final_body and not final_body[0].strip():
        final_body.pop(0)

    assembled = f"{top_map_line}\n" + "\n".join(final_body) if final_body else top_map_line
    return _compact_separator_bars_if_near_yt_limit(assembled.rstrip())


def build_ride_map_payload_from_points(
    pts: list[dict[str, Any]],
    *,
    title: str = "",
    distance_mi: float | None = None,
    elevation_ft: float | None = None,
    tolerance_m: float = 10.0,
    yt_id: str | None = None,
    yt_ru: str | None = None,
    duration_s: float | None = None,
    description_for_chapters: str = "",
) -> dict[str, Any] | None:
    """
    Build a privacy-trimmed `{t, mi, ft, d, [yt, yt_ru, dur, k, c]}` payload directly from an in-memory
    GPS trackpoint list (`[{lat, lon, ele, [time]}]` from `.GPX`, Garmin `.FIT`, or Strava GPS streams).
    """
    true_mi_raw, true_ft_raw = _compute_true_track_distance_and_gain(pts)
    safe_pts = trim_gpx_for_public_privacy(pts)
    if len(safe_pts) < 6:
        return None
    simp = _rdp_simplify_gpx(safe_pts, tolerance_m=tolerance_m)
    if len(simp) < 2:
        return None

    deltas: list[list[int]] = []
    la_prev, lo_prev, el_prev = 0, 0, 0
    for p in simp:
        lat_f, lon_f = float(p["lat"]), float(p["lon"])
        ele_m = float(p.get("ele") if p.get("ele") is not None else (float(p.get("ele_ft", 0.0)) * 0.3048))
        la = int(round(lat_f * 100_000))
        lo = int(round(lon_f * 100_000))
        el = int(round(ele_m * 10.0))
        deltas.append([la - la_prev, lo - lo_prev, el - el_prev])
        la_prev, lo_prev, el_prev = la, lo, el

    clean_title = redact_private_residence_pii(title or "Cycling Route").strip()[:72]
    payload: dict[str, Any] = {
        "t": clean_title,
        "mi": round(float(distance_mi) if distance_mi is not None else true_mi_raw, 2),
        "ft": int(round(float(elevation_ft) if elevation_ft is not None else true_ft_raw)),
        "d": deltas,
    }
    clean_yt = _extract_yt_id(yt_id)
    if clean_yt:
        payload["yt"] = clean_yt
    clean_yt_ru = _extract_yt_id(yt_ru)
    if clean_yt_ru and clean_yt_ru != clean_yt:
        payload["yt_ru"] = clean_yt_ru

    max_idx = len(simp) - 1
    raw_chs: list[tuple[float, str]] = []
    if description_for_chapters:
        matches = _DESC_CHAPTER_RE.findall(description_for_chapters)
        if len(matches) >= 2:
            for tc_s, lbl_s in matches:
                raw_chs.append((_parse_mmss_to_sec(tc_s), lbl_s.strip()))

    eff_dur = float(duration_s or 0.0)
    if eff_dur <= 0.0 and raw_chs:
        eff_dur = max(c[0] for c in raw_chs) + 30.0
    if eff_dur > 0.0:
        payload["dur"] = round(eff_dur, 1)
        kf = [[0.0, 0], [round(eff_dur, 1), max_idx]]
        payload["k"] = kf
        if raw_chs:
            clean_c: list[list[Any]] = []
            seen_s: set[int] = set()
            for c_sec, c_lbl in sorted(raw_chs, key=lambda x: x[0]):
                if c_sec > eff_dur + 5.0:
                    continue
                sk = int(round(c_sec))
                if sk in seen_s:
                    continue
                seen_s.add(sk)
                sl = _smart_truncate_chapter_label(redact_private_residence_pii(c_lbl).strip(), max_chars=68)
                if sl:
                    clean_c.append([round(c_sec, 1), _interpolate_route_pos(kf, c_sec, max_idx), sl])
            if clean_c:
                payload["c"] = clean_c
    return payload


def render_standalone_ride_map_html(
    proj_dir: Path,
    out_html: Path,
    *,
    title: str = "",
    distance_mi: float | None = None,
    elevation_ft: float | None = None,
) -> Path | None:
    """Render a self-contained local preview HTML of `docs/ride-map/index.html` pre-seeded with the ride's payload."""
    raw_dir = resolve_project_raw_media_dir(proj_dir)
    cands = sorted(list(raw_dir.glob("*.gpx")) + list(raw_dir.glob("*.GPX"))) if (raw_dir and raw_dir.exists()) else []
    if not cands:
        return None
    eff_title, eff_mi, eff_ft = _resolve_project_title_and_stats(proj_dir, title, distance_mi, elevation_ft)
    payload = build_ride_map_payload_dict(
        cands[0],
        title=eff_title,
        distance_mi=eff_mi,
        elevation_ft=eff_ft,
        max_url_chars=250_000,
        proj_dir=proj_dir,
        include_video_sync=True,
    )
    if not payload:
        return None
    template_path = Path(__file__).resolve().parent.parent / "docs" / "ride-map" / "index.html"
    html = template_path.read_text(encoding="utf-8")
    inline_js = f"window.__AGVS_INLINE_PAYLOAD__ = {json.dumps(payload, ensure_ascii=False)};"
    html = html.replace("window.__AGVS_INLINE_PAYLOAD__ = window.__AGVS_INLINE_PAYLOAD__ || null;", inline_js, 1)
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html, encoding="utf-8")
    return out_html


def backfill_existing_ride_map_routes(
    catalog_root: Path | None = None,
    routes_dir: Path = RIDE_MAP_ROUTES_DIR,
) -> list[str]:
    """Re-export all existing `docs/ride-map/routes/<slug>.json` files with `yt`, `k`, and `c` video-sync metadata."""
    cat_root = (catalog_root or (get_studio_root() / "04_Project_Catalog")).resolve()
    updated: list[str] = []
    if not routes_dir.exists():
        return updated
    slug_to_proj: dict[str, Path] = {}
    for year_d in sorted(cat_root.iterdir()):
        if not year_d.is_dir():
            continue
        for p_dir in sorted(year_d.iterdir()):
            if p_dir.is_dir():
                slug_to_proj[p_dir.name.replace(",", "_")] = p_dir

    for r_file in sorted(routes_dir.glob("*.json")):
        proj_p = slug_to_proj.get(r_file.stem)
        if proj_p is not None:
            res = export_project_ride_map_route_json(proj_p, routes_dir=routes_dir)
            if res is not None:
                updated.append(res[0])
    return updated
