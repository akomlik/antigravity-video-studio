"""Self-hosted zero-login AGVS Ride & Street View Map encoder (`#v1.<deflate_raw_base64url>`).

Eliminates third-party login walls (Strava) and outdated road-snapping routing graphs (Google Maps / Garmin
missing newly opened trails like CV Link) while enforcing a strict off-center start/finish & home privacy zone
BEFORE any coordinate ever leaves the local machine.
"""

from __future__ import annotations

import base64
import json
import math
import zlib
from pathlib import Path
from typing import Any

from agvs_core.config import redact_private_residence_pii, resolve_project_raw_media_dir
from agvs_core.telemetry_gpx import haversine_m, load_gpx_track, select_primary_ride_gpx

DEFAULT_AGVS_RIDE_MAP_BASE_URL = "https://akomlik.github.io/antigravity-video-studio/ride-map/"
RIDE_MAP_ROUTES_DIR = Path(__file__).resolve().parent.parent / "docs" / "ride-map" / "routes"

# Permanent West San Jose home privacy exclusion center (deliberately offset ~160 m from residence so home is
# never at the geometric center of a clipped circle) with a 620 m exclusion radius.
_PERMANENT_HOME_PRIVACY_CENTERS: tuple[tuple[float, float, float], ...] = (
    (37.3072, -121.9938, 620.0),
)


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


def trim_gpx_for_public_privacy(
    pts: list[dict[str, Any]],
    *,
    start_end_radius_m: float = 420.0,
) -> list[dict[str, Any]]:
    """
    Strip start/finish privacy circles (using a deterministic off-center shift so the exact start/finish door is
    never at the center of the clipped circle) AND scrub any points inside permanent home exclusion zones.
    """
    if len(pts) < 10:
        return []

    p_start, p_end = pts[0], pts[-1]
    # Off-center shifts (~115 m NE/SW) prevent reverse-triangulating exact doorway from circle boundary
    c_start_lat = float(p_start["lat"]) + 0.00085
    c_start_lon = float(p_start["lon"]) - 0.00075
    c_end_lat = float(p_end["lat"]) - 0.00075
    c_end_lon = float(p_end["lon"]) + 0.00085

    # Ensure total loop span exceeds privacy radius before trimming; if whole test loop is tiny (< 1 km), skip public map
    max_span_m = max(
        haversine_m(float(p["lat"]), float(p["lon"]), float(p_start["lat"]), float(p_start["lon"]))
        for p in pts[:: max(1, len(pts) // 80)]
    )
    if max_span_m < start_end_radius_m * 1.6:
        return []

    i_lo = 0
    while i_lo < len(pts) and haversine_m(float(pts[i_lo]["lat"]), float(pts[i_lo]["lon"]), c_start_lat, c_start_lon) < start_end_radius_m:
        i_lo += 1

    i_hi = len(pts) - 1
    while i_hi > i_lo and haversine_m(float(pts[i_hi]["lat"]), float(pts[i_hi]["lon"]), c_end_lat, c_end_lon) < start_end_radius_m:
        i_hi -= 1

    trimmed = [
        p
        for p in pts[i_lo : i_hi + 1]
        if not any(
            haversine_m(float(p["lat"]), float(p["lon"]), h_lat, h_lon) < h_rad
            for h_lat, h_lon, h_rad in _PERMANENT_HOME_PRIVACY_CENTERS
        )
    ]
    return trimmed if len(trimmed) >= 6 else []


def build_ride_map_payload_dict(
    gpx_path: Path,
    *,
    title: str = "",
    distance_mi: float | None = None,
    elevation_ft: float | None = None,
    tolerance_m: float = 14.0,
    max_url_chars: int = 900,
) -> dict[str, Any] | None:
    """Build privacy-trimmed delta-encoded payload dict `{t, mi, ft, d}` ready for JSON + deflate-raw."""
    if not gpx_path.exists():
        return None
    pts = load_gpx_track(gpx_path)
    safe_pts = trim_gpx_for_public_privacy(pts)
    if len(safe_pts) < 6:
        return None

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
        if distance_mi is not None:
            payload["mi"] = round(float(distance_mi), 2)
        if elevation_ft is not None:
            payload["ft"] = int(round(float(elevation_ft)))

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
    import re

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
    Writes privacy-trimmed `{t, mi, ft, d}` JSON to `docs/ride-map/routes/<slug>.json`
    so the public URL stays ultra-short (`.../ride-map/#<slug>`, ~85 chars instead of 940 chars)
    while preserving higher 3D GPS & elevation fidelity.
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

    payload = build_ride_map_payload_dict(
        Path(gpx_path),
        title=title,
        distance_mi=distance_mi,
        elevation_ft=elevation_ft,
        tolerance_m=tolerance_m,
        max_url_chars=8000,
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

    payload = build_ride_map_payload_dict(
        Path(gpx_path),
        title=title,
        distance_mi=distance_mi,
        elevation_ft=elevation_ft,
        max_url_chars=max_url_chars,
    )
    if not payload:
        return None
    token = encode_payload_to_hash_token(payload)
    return f"{base_url.rstrip('/')}/#{token}"


_RIDE_MAP_LINE_LABELS: dict[str, str] = {
    "en": "🌐 Interactive GPS Map & Street View (No Login):",
    "ru": "🌐 Интерактивная GPS-карта и Street View (без входа):",
    "uk": "🌐 Інтерактивна GPS-карта та Street View (без входу):",
    "ua": "🌐 Інтерактивна GPS-карта та Street View (без входу):",
    "es": "🌐 Mapa GPS interactivo y Street View (sin registro):",
}


def _compact_separator_bars_if_near_yt_limit(text: str, max_utf8_bytes: int = 4840) -> str:
    """Replace 60-byte UTF-8 `━━━━━━━━━━━━━━━━━━━━` bars with `───` before YouTube's 5,000-byte ceiling is reached."""
    import re

    if len(text.encode("utf-8")) <= max_utf8_bytes:
        return text
    compacted = re.sub(r"[━─—]{5,}", "───", text)
    if len(compacted.encode("utf-8")) <= max_utf8_bytes:
        return compacted
    return re.sub(r"\n{3,}", "\n\n", compacted)


def inject_ride_map_into_description(desc: str, map_url: str, lang: str = "en") -> str:
    """Idempotently inserts or refreshes the self-hosted `#<slug>` GPS & Street View Map line inside a YouTube description."""
    import re

    if not map_url:
        return desc
    # Also replace any legacy Russian state flag emoji with neutral globe per studio policy
    base_desc = (desc or "").replace("🇷🇺", "🌐")
    url_pat = re.compile(r"https://akomlik\.github\.io/antigravity-video-studio/ride-map/#[A-Za-z0-9_,.-]+")
    if url_pat.search(base_desc):
        return _compact_separator_bars_if_near_yt_limit(url_pat.sub(map_url, base_desc))

    label = _RIDE_MAP_LINE_LABELS.get((lang or "en").lower()[:2], _RIDE_MAP_LINE_LABELS["en"])
    new_line = f"{label} {map_url}"
    lines = base_desc.splitlines()

    # 1. Preferred slot: immediately above `🧡 Strava`
    for idx, ln in enumerate(lines):
        if "strava.com/activities/" in ln or ln.strip().startswith("🧡"):
            lines.insert(idx, new_line)
            return _compact_separator_bars_if_near_yt_limit("\n".join(lines))

    # 2. Next best: inside `📊` Ride & Trip Notes block (before blank separator / chapters)
    for idx, ln in enumerate(lines):
        if ln.strip().startswith("📊"):
            ins = idx + 1
            while ins < len(lines) and lines[ins].strip() and not lines[ins].strip().startswith("━"):
                ins += 1
            lines.insert(ins, new_line)
            return _compact_separator_bars_if_near_yt_limit("\n".join(lines))

    # 3. Fallback: before `⏱️` chapters or trailing `#` hashtags
    for idx, ln in enumerate(lines):
        if ln.strip().startswith(("⏱️", "━")) and idx > 0:
            lines.insert(idx, f"{new_line}\n")
            return _compact_separator_bars_if_near_yt_limit("\n".join(lines))

    out = f"{base_desc.rstrip()}\n\n{new_line}" if base_desc.strip() else new_line
    return _compact_separator_bars_if_near_yt_limit(out)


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
    cands = sorted(raw_dir.glob("*.gpx")) if raw_dir.exists() else []
    if not cands:
        return None
    payload = build_ride_map_payload_dict(
        cands[0],
        title=title,
        distance_mi=distance_mi,
        elevation_ft=elevation_ft,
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
