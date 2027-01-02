"""AGVS Signature Opening & Closing 4K Bookends Generator (Warm Vintage Travel Postcard & Credits)."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import subprocess
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

from agvs_core.config import find_binary, get_hot_media_dir, get_map_tile_cache_dir, get_studio_root
from agvs_core.telemetry_gpx import select_primary_ride_gpx
from agvs_core.vintage_cards import (
    load_apple_font,
    render_shaded_topo_relief_fallback,
    strip_unicode_emojis,
)

# ---------------------------------------------------------------------------
# Color Palette: "Warm Mediterranean Parchment & Postage Ink"
# ---------------------------------------------------------------------------
COLOR_PARCHMENT_CENTER = (242, 236, 225)       # #F2ECE1
COLOR_PARCHMENT_EDGE = (223, 211, 190)         # #DFD3BE
COLOR_ESPRESSO_INK = (35, 31, 29, 255)         # #231F1D (Headlines, names, borders)
COLOR_UMBER_INK = (92, 80, 67, 255)            # #5C5043 (Subtitles, roles, dividers)
COLOR_POSTMARK_CRIMSON = (184, 58, 42, 255)    # #B83A2A (Stamps, route line, accents)
COLOR_FOREST_GREEN = (45, 106, 79, 255)        # #2D6A4F (Start pin)
COLOR_POLAROID_PAPER = (252, 249, 242, 255)    # #FCF9F2
COLOR_POLAROID_BORDER = (216, 207, 192, 255)   # #D8CFC0
COLOR_TICKET_BG = (230, 219, 200, 255)         # #E6DBC8
COLOR_MAP_LAND = (239, 230, 213, 255)          # #EFE6D5
COLOR_MAP_WATER = (202, 216, 216, 255)         # #CAD8D8

OUTRO_CREDITS_SUBLINE_EN = "0% GRAVITY GUARANTEED ON DESCENTS ONLY   •   CRAFTED IN 4K · ZERO SCRIPTS HARMED"
OUTRO_CREDITS_SUBLINE_RU = "0% ГРАВИТАЦИИ ТОЛЬКО НА СПУСКАХ   •   СНЯТО И СОБРАНО В 4K · БЕЗ РУЧНЫХ СКРИПТОВ"

BOOKENDS_CACHE_VERSION = "v3.2.5_human_5unit_speed_rounding"
DEFAULT_INTRO_DURATION_S = 3.5
DEFAULT_OUTRO_DURATION_S = 5.5  # >= 4.5s 100% readable credit hold even before 0.8s dip_to_black
MAX_OUTRO_CREDIT_BULLETS = 6
OUTRO_CREDIT_FONT_MIN_PT = 44
OUTRO_CREDIT_FONT_MAX_PT = 50


def compute_bookends_cache_hash(bookends_cfg: dict[str, Any] | None) -> str:
    """Compute deterministic cache hash for bookend MP4s (auto-invalidating pre-v3.2 cached bookends)."""
    payload = f"{BOOKENDS_CACHE_VERSION}:" + json.dumps(bookends_cfg or {}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


_PARCHMENT_CANVAS_CACHE: dict[tuple[int, int], Image.Image] = {}


def create_warm_parchment_canvas(w: int = 3840, h: int = 2160) -> Image.Image:
    """Generate a 4K Mediterranean parchment canvas with radial vignette and subtle paper grain."""
    cached = _PARCHMENT_CANVAS_CACHE.get((w, h))
    if cached is not None:
        return cached.copy()

    sw, sh = 480, 270
    low_img = Image.new("RGBA", (sw, sh), (*COLOR_PARCHMENT_CENTER, 255))
    d = ImageDraw.Draw(low_img)
    cx, cy = sw / 2.0, sh / 2.0
    max_r = math.hypot(cx, cy)

    for step in range(24, 0, -1):
        r_frac = step / 24.0
        rad = max_r * r_frac
        v = r_frac * r_frac * (3 - 2 * r_frac)
        c_r = int(COLOR_PARCHMENT_CENTER[0] * (1 - v) + COLOR_PARCHMENT_EDGE[0] * v)
        c_g = int(COLOR_PARCHMENT_CENTER[1] * (1 - v) + COLOR_PARCHMENT_EDGE[1] * v)
        c_b = int(COLOR_PARCHMENT_CENTER[2] * (1 - v) + COLOR_PARCHMENT_EDGE[2] * v)
        d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(c_r, c_g, c_b, 255))

    low_img = low_img.filter(ImageFilter.GaussianBlur(20))
    parchment = low_img.resize((w, h), resample=Image.Resampling.BICUBIC)

    nw, nh = 960, 540
    noise_img = Image.new("RGBA", (nw, nh), (128, 128, 128, 0))
    noise_draw = ImageDraw.Draw(noise_img)
    rng = random.Random(42)
    for _ in range(12000):
        nx = rng.randint(0, nw - 1)
        ny = rng.randint(0, nh - 1)
        val = rng.randint(0, 1)
        clr = (92, 80, 67, 18) if val == 0 else (255, 255, 255, 22)
        noise_draw.point((nx, ny), fill=clr)

    noise_full = noise_img.resize((w, h), resample=Image.Resampling.BILINEAR)
    composed = Image.alpha_composite(parchment, noise_full)
    if len(_PARCHMENT_CANVAS_CACHE) < 4:
        _PARCHMENT_CANVAS_CACHE[(w, h)] = composed
    return composed.copy()


def parse_gpx_points(gpx_path: Path) -> list[tuple[float, float, float]]:
    """Extract (lat, lon, ele) coordinates from GPX trackpoints."""
    if not gpx_path or not gpx_path.exists():
        return []
    try:
        tree = ET.parse(gpx_path)
        root = tree.getroot()
        ns = {"gpx": "http://www.topografix.com/GPX/1/1"}
        pts = []
        for trkpt in root.findall(".//gpx:trkpt", ns):
            lat = float(trkpt.attrib["lat"])
            lon = float(trkpt.attrib["lon"])
            ele_el = trkpt.find("gpx:ele", ns)
            ele = float(ele_el.text) if ele_el is not None else 0.0
            pts.append((lat, lon, ele))
        if not pts:
            for trkpt in root.findall(".//trkpt"):
                lat = float(trkpt.attrib["lat"])
                lon = float(trkpt.attrib["lon"])
                ele_el = trkpt.find("ele")
                ele = float(ele_el.text) if ele_el is not None else 0.0
                pts.append((lat, lon, ele))
        return pts
    except Exception:
        return []


def latlon_to_tile(lat: float, lon: float, z: int) -> tuple[int, int]:
    lat_rad = math.radians(lat)
    n = 2.0 ** z
    xtile = int((lon + 180.0) / 360.0 * n)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return xtile, ytile


def to_mercator_pixels(lat: float, lon: float, z: int) -> tuple[float, float]:
    lat_rad = math.radians(lat)
    n = 2.0 ** z
    x = (lon + 180.0) / 360.0 * n * 256.0
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n * 256.0
    return x, y


def fetch_and_render_vintage_basemap(
    pts: list[tuple[float, float, float]],
    map_w: int = 1420,
    map_h: int = 1390,
    margin: float = 0.30,
    cache_dir: Path | None = None,
    target_latlon: tuple[float, float] | None = None,
    use_farthest: bool = False,
    start_latlon: tuple[float, float] | None = None,
    *,
    allow_network_fetch: bool = True,
    min_pin_inset_px: int | None = None,
) -> tuple[Image.Image, list[tuple[float, float]], tuple[float, float], tuple[float, float]]:
    """
    Fetch and stitch basemap tiles cached in local working cache (never inside Google Drive),
    falling back to shaded topographic relief + contour isolines when offline/uncached, and
    enforcing generous inset pin padding so start/turnaround pins & route polylines never clip!
    """
    if cache_dir is None:
        cache_dir = get_map_tile_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)

    if pts:
        lats = [float(p[0]) for p in pts]
        lons = [float(p[1]) for p in pts]
        if target_latlon is not None:
            summit_pt = (float(target_latlon[0]), float(target_latlon[1]), 0.0)
            lats.append(summit_pt[0])
            lons.append(summit_pt[1])
        elif use_farthest:
            p0 = pts[0]
            summit_pt = max(pts, key=lambda p: (p[0] - p0[0]) ** 2 + ((p[1] - p0[1]) * 0.77) ** 2)
        else:
            summit_pt = max(pts, key=lambda p: p[2])
        if start_latlon is not None:
            lats.append(float(start_latlon[0]))
            lons.append(float(start_latlon[1]))
        min_lat, max_lat = min(lats), max(lats)
        min_lon, max_lon = min(lons), max(lons)
    else:
        s_pt = (float(start_latlon[0]), float(start_latlon[1]), 0.0) if start_latlon else None
        summit_pt = (float(target_latlon[0]), float(target_latlon[1]), 0.0) if target_latlon else (39.852, 3.122, 20.0)
        if s_pt and target_latlon:
            min_lat = min(s_pt[0], summit_pt[0])
            max_lat = max(s_pt[0], summit_pt[0])
            min_lon = min(s_pt[1], summit_pt[1])
            max_lon = max(s_pt[1], summit_pt[1])
        else:
            min_lat, max_lat = min(39.75, summit_pt[0]), max(39.95, summit_pt[0])
            min_lon, max_lon = min(2.80, summit_pt[1]), max(3.15, summit_pt[1])

    eff_inset = (
        int(min_pin_inset_px)
        if min_pin_inset_px is not None
        else max(96, int(round(min(map_w, map_h) * 0.115)))
    )
    min_margin_x = max(float(margin), (eff_inset + 24) / max(80.0, map_w - 2.0 * eff_inset))
    min_margin_y = max(float(margin), (eff_inset + 24) / max(80.0, map_h - 2.0 * eff_inset))

    lat_span = max(max_lat - min_lat, 0.04)
    lon_span = max(max_lon - min_lon, 0.04)
    b_min_lat = min_lat - min_margin_y * lat_span
    b_max_lat = max_lat + min_margin_y * lat_span
    b_min_lon = min_lon - min_margin_x * lon_span
    b_max_lon = max_lon + min_margin_x * lon_span

    if max(lat_span, lon_span) <= 0.05:
        zoom = 14
    elif max(lat_span, lon_span) <= 0.12:
        zoom = 13
    elif max(lat_span, lon_span) < 0.35:
        zoom = 12
    elif max(lat_span, lon_span) < 0.45:
        zoom = 11
    elif max(lat_span, lon_span) < 0.80:
        zoom = 10
    else:
        zoom = 2
        for cand_z in range(9, 1, -1):
            cx0, cy0 = latlon_to_tile(min(84.0, b_max_lat), max(-179.9, b_min_lon), cand_z)
            cx1, cy1 = latlon_to_tile(max(-84.0, b_min_lat), min(179.9, b_max_lon), cand_z)
            if (abs(cx1 - cx0) + 3) * (abs(cy1 - cy0) + 3) <= 42:
                zoom = cand_z
                break

    tx0, ty0 = latlon_to_tile(b_max_lat, b_min_lon, zoom)
    tx1, ty1 = latlon_to_tile(b_min_lat, b_max_lon, zoom)
    max_t = max(0, (1 << zoom) - 1)
    tx0 = max(0, tx0 - 1)
    tx1 = min(max_t, tx1 + 1)
    ty0 = max(0, ty0 - 1)
    ty1 = min(max_t, ty1 + 1)

    cols = tx1 - tx0 + 1
    rows = ty1 - ty0 + 1

    stitched = Image.new("RGBA", (cols * 256, rows * 256), (*COLOR_MAP_LAND[:3], 255))
    tiles_loaded = 0
    total_tiles = max(1, cols * rows)

    for ix, x in enumerate(range(tx0, tx1 + 1)):
        for iy, y in enumerate(range(ty0, ty1 + 1)):
            tile_file = cache_dir / f"esri_topo_{zoom}_{x}_{y}.jpg"
            if not tile_file.exists() and allow_network_fetch:
                url = f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{zoom}/{y}/{x}"
                req = urllib.request.Request(url, headers={"User-Agent": "AntigravityVideoStudio/3.2"})
                try:
                    with urllib.request.urlopen(req, timeout=4) as resp:
                        tile_file.write_bytes(resp.read())
                except Exception:
                    pass
            if tile_file.exists():
                try:
                    with Image.open(tile_file) as t_img:
                        stitched.paste(t_img.convert("RGBA"), (ix * 256, iy * 256))
                    tiles_loaded += 1
                except Exception:
                    pass

    def to_stitch_px(lat: float, lon: float) -> tuple[float, float]:
        px, py = to_mercator_pixels(lat, lon, zoom)
        return px - tx0 * 256.0, py - ty0 * 256.0

    crop_x0, crop_y0 = to_stitch_px(b_max_lat, b_min_lon)
    crop_x1, crop_y1 = to_stitch_px(b_min_lat, b_max_lon)
    cw = max(1.0, crop_x1 - crop_x0)
    ch = max(1.0, crop_y1 - crop_y0)

    target_aspect = map_w / max(1.0, float(map_h))
    cur_aspect = cw / ch
    if cur_aspect > target_aspect:
        new_ch = cw / target_aspect
        diff = new_ch - ch
        crop_y0 -= diff / 2.0
        crop_y1 += diff / 2.0
    else:
        new_cw = ch * target_aspect
        diff = new_cw - cw
        crop_x0 -= diff / 2.0
        crop_x1 += diff / 2.0

    cw = max(1.0, crop_x1 - crop_x0)
    ch = max(1.0, crop_y1 - crop_y0)

    # Guarantee that all GPX track vertices + start + summit pins respect `eff_inset` inside `(map_w, map_h)`
    anchor_latlons: list[tuple[float, float]] = [(float(p[0]), float(p[1])) for p in pts]
    if start_latlon is not None:
        anchor_latlons.append((float(start_latlon[0]), float(start_latlon[1])))
    anchor_latlons.append((float(summit_pt[0]), float(summit_pt[1])))

    if anchor_latlons:
        raw_st = [to_stitch_px(la, lo) for la, lo in anchor_latlons]
        min_ax = min(p[0] for p in raw_st)
        max_ax = max(p[0] for p in raw_st)
        min_ay = min(p[1] for p in raw_st)
        max_ay = max(p[1] for p in raw_st)
        safe_frac_x = max(0.25, (map_w - 2.0 * eff_inset) / max(1.0, float(map_w)))
        safe_frac_y = max(0.25, (map_h - 2.0 * eff_inset) / max(1.0, float(map_h)))
        req_cw = (max_ax - min_ax) / safe_frac_x
        req_ch = (max_ay - min_ay) / safe_frac_y
        if req_cw > cw or req_ch > ch:
            mid_cx = 0.5 * (min_ax + max_ax)
            mid_cy = 0.5 * (min_ay + max_ay)
            eff_cw = max(cw, req_cw, req_ch * target_aspect)
            eff_ch = eff_cw / target_aspect
            crop_x0, crop_x1 = mid_cx - eff_cw / 2.0, mid_cx + eff_cw / 2.0
            crop_y0, crop_y1 = mid_cy - eff_ch / 2.0, mid_cy + eff_ch / 2.0
            cw, ch = eff_cw, eff_ch

    # Only use stitched tiles when enough tiles were loaded AND crop falls within stitched bounds
    tile_ok = (
        tiles_loaded >= max(1, total_tiles // 2)
        and crop_x0 >= 0.0
        and crop_y0 >= 0.0
        and crop_x1 <= float(stitched.width)
        and crop_y1 <= float(stitched.height)
    )
    if tile_ok:
        crop_box = (
            int(max(0, round(crop_x0))),
            int(max(0, round(crop_y0))),
            int(min(stitched.width, round(crop_x1))),
            int(min(stitched.height, round(crop_y1))),
        )
        cropped_map = stitched.crop(crop_box).resize((map_w, map_h), resample=Image.Resampling.BICUBIC)
        parchment_tint = Image.new("RGB", (map_w, map_h), (244, 236, 222))
        map_rgb = ImageChops.multiply(cropped_map.convert("RGB"), parchment_tint)
        map_img = map_rgb.convert("RGBA")
    else:
        map_img = render_shaded_topo_relief_fallback(
            map_w,
            map_h,
            min_lat=b_min_lat,
            max_lat=b_max_lat,
            min_lon=b_min_lon,
            max_lon=b_max_lon,
            elev_samples=pts if pts else None,
        )

    def _proj_xy(lat: float, lon: float) -> tuple[float, float]:
        px, py = to_stitch_px(lat, lon)
        mx = (px - crop_x0) / cw * map_w
        my = (py - crop_y0) / ch * map_h
        # Final clamp safety net keeping pin centers >= eff_inset inside [0..map_w, 0..map_h]
        return (
            max(float(eff_inset), min(float(map_w - eff_inset), mx)),
            max(float(eff_inset), min(float(map_h - eff_inset), my)),
        )

    projected = [_proj_xy(p[0], p[1]) for p in pts]

    if projected:
        start_px = projected[0]
    elif start_latlon is not None:
        start_px = _proj_xy(float(start_latlon[0]), float(start_latlon[1]))
    else:
        start_px = (
            max(float(eff_inset), min(float(map_w - eff_inset), map_w * 0.72)),
            max(float(eff_inset), min(float(map_h - eff_inset), map_h * 0.78)),
        )
    summit_px = _proj_xy(summit_pt[0], summit_pt[1])

    d_map = ImageDraw.Draw(map_img)
    font_grat = load_apple_font("body_regular", 18)

    def _pick_grid_step(span_deg: float) -> float:
        for cand in (0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 20.0, 30.0, 45.0):
            if span_deg / cand <= 6.5:
                return cand
        return 45.0

    lat_step = _pick_grid_step(b_max_lat - b_min_lat)
    start_lat_grid = math.floor(b_min_lat / lat_step) * lat_step
    while start_lat_grid <= b_max_lat:
        _, gy = to_stitch_px(start_lat_grid, b_min_lon)
        g_my = (gy - crop_y0) / ch * map_h
        if 24 <= g_my <= map_h - 24:
            d_map.line([(18, g_my), (map_w - 18, g_my)], fill=(180, 168, 150, 75), width=1)
            hemi_ns = "N" if start_lat_grid >= 0 else "S"
            lat_fmt = f"{abs(start_lat_grid):.0f}° {hemi_ns}" if lat_step >= 1.0 else f"{abs(start_lat_grid):.2f}° {hemi_ns}"
            d_map.text((24, g_my - 20), lat_fmt, font=font_grat, fill=(130, 118, 102, 170))
        start_lat_grid += lat_step

    lon_step = _pick_grid_step(b_max_lon - b_min_lon)
    start_lon_grid = math.floor(b_min_lon / lon_step) * lon_step
    while start_lon_grid <= b_max_lon:
        gx, _ = to_stitch_px(b_max_lat, start_lon_grid)
        g_mx = (gx - crop_x0) / cw * map_w
        if 24 <= g_mx <= map_w - 24:
            d_map.line([(g_mx, 18), (g_mx, map_h - 18)], fill=(180, 168, 150, 75), width=1)
            hemi_ew = "E" if start_lon_grid >= 0 else "W"
            lon_fmt = f"{abs(start_lon_grid):.0f}° {hemi_ew}" if lon_step >= 1.0 else f"{abs(start_lon_grid):.2f}° {hemi_ew}"
            d_map.text((g_mx + 6, map_h - 38), lon_fmt, font=font_grat, fill=(130, 118, 102, 170))
        start_lon_grid += lon_step

    return map_img, projected, start_px, summit_px


def draw_cartographic_neatline(draw: ImageDraw.ImageDraw, w: int, h: int) -> None:
    bw = 8
    tick_len = 24
    for x in range(0, w, tick_len):
        idx = (x // tick_len) % 2
        c = (35, 31, 29, 255) if idx == 0 else (252, 249, 242, 255)
        draw.rectangle([x, 0, min(x + tick_len, w), bw], fill=c)
        draw.rectangle([x, h - bw, min(x + tick_len, w), h], fill=c)
    for y in range(0, h, tick_len):
        idx = (y // tick_len) % 2
        c = (35, 31, 29, 255) if idx == 0 else (252, 249, 242, 255)
        draw.rectangle([0, y, bw, min(y + tick_len, h)], fill=c)
        draw.rectangle([w - bw, y, w, min(y + tick_len, h)], fill=c)

    draw.rectangle([0, 0, w - 1, h - 1], outline=(35, 31, 29, 255), width=2)
    draw.rectangle([14, 14, w - 15, h - 15], outline=(92, 80, 67, 255), width=2)


def draw_compass_rose(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int = 42) -> None:
    draw.polygon([(cx, cy - r), (cx + 9, cy - 8), (cx, cy)], fill=(184, 58, 42, 255))
    draw.polygon([(cx, cy - r), (cx - 9, cy - 8), (cx, cy)], fill=(92, 80, 67, 255))
    draw.polygon([(cx, cy + r), (cx + 9, cy + 8), (cx, cy)], fill=(184, 58, 42, 255))
    draw.polygon([(cx, cy + r), (cx - 9, cy + 8), (cx, cy)], fill=(92, 80, 67, 255))
    draw.polygon([(cx + r, cy), (cx + 8, cy + 9), (cx, cy)], fill=(184, 58, 42, 255))
    draw.polygon([(cx + r, cy), (cx + 8, cy - 9), (cx, cy)], fill=(92, 80, 67, 255))
    draw.polygon([(cx - r, cy), (cx - 8, cy - 9), (cx, cy)], fill=(184, 58, 42, 255))
    draw.polygon([(cx - r, cy), (cx - 8, cy + 9), (cx, cy)], fill=(92, 80, 67, 255))
    draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=(35, 31, 29, 255))
    f_n = load_apple_font("body_bold", 22)
    bbox = draw.textbbox((0, 0), "N", font=f_n)
    nw = bbox[2] - bbox[0]
    draw.text((cx - nw // 2, cy - r - 26), "N", font=f_n, fill=(184, 58, 42, 255))


def infer_postmark_stamp(spec: dict[str, Any]) -> tuple[str, str]:
    """Infer locality + year stamp dynamically instead of hardcoding Mallorca."""
    date_s = str(spec.get("date_str") or "2026-01-01")
    yr_short = date_s[2:4] if len(date_s) >= 4 and date_s[:4].isdigit() else "26"
    default_line2 = str(spec.get("postmark_line2") or f"AGVS '{yr_short}").upper()[:12]

    if spec.get("postmark_line1"):
        return str(spec["postmark_line1"]).upper()[:14], default_line2

    pts = parse_gpx_points(spec.get("gpx_file")) if spec.get("gpx_file") else []
    if pts:
        lat, lon = pts[0][0], pts[0][1]
        if 33.6 <= lat <= 34.05 and -116.8 <= lon <= -116.1:
            return "PALM SPRINGS", default_line2
        if 36.8 <= lat <= 38.2 and -122.6 <= lon <= -121.5:
            return "BAY AREA CA", default_line2
        if 32.5 <= lat <= 42.1 and -124.5 <= lon <= -114.1:
            return "CALIFORNIA", default_line2
        if 39.1 <= lat <= 40.1 and 2.2 <= lon <= 3.6:
            return "MALLORCA", default_line2

    joined = f"{spec.get('place_name', '')} {spec.get('route_subtitle', '')} {spec.get('short_title', '')}".upper()
    if "PALM SPRINGS" in joined or "LAS PALMAS" in joined or "TUSCANY" in joined:
        return "PALM SPRINGS", default_line2
    if "CALIFORNIA" in joined or "SAN JOSE" in joined or "SANTA CRUZ" in joined:
        return "CALIFORNIA", default_line2
    if "MALLORCA" in joined or "POLLEN" in joined or "BONAIRE" in joined:
        return "MALLORCA", default_line2
    return "AGVS STUDIO", default_line2


def draw_postmark_watermark(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    line1: str = "AGVS STUDIO",
    line2: str = "AGVS '26",
    ink_rgba: tuple[int, int, int, int] = (184, 58, 42, 95),
) -> None:
    draw.ellipse([cx - 56, cy - 48, cx + 56, cy + 48], outline=ink_rgba, width=3)
    draw.ellipse([cx - 48, cy - 40, cx + 48, cy + 40], outline=ink_rgba, width=1)
    f_s1 = 11 if len(line1) <= 10 else 9
    f_stamp1 = load_apple_font("stamp_typewriter", f_s1)
    f_stamp2 = load_apple_font("stamp_typewriter", 11)
    b1 = draw.textbbox((0, 0), line1, font=f_stamp1)
    b2 = draw.textbbox((0, 0), line2, font=f_stamp2)
    draw.text((cx - (b1[2] - b1[0]) // 2, cy - 14), line1, font=f_stamp1, fill=ink_rgba)
    draw.text((cx - (b2[2] - b2[0]) // 2, cy + 3), line2, font=f_stamp2, fill=ink_rgba)
    for offset_y in [-18, 0, 18]:
        pts = []
        for x in range(cx - 210, cx - 56):
            y = cy + offset_y + int(4.5 * math.sin(x * 0.14))
            pts.append((x, y))
        draw.line(pts, fill=ink_rgba, width=2)


def _resolve_project_raw_dir(project_dir: Path) -> Path:
    hot_media = get_hot_media_dir()
    manifest_p = project_dir / "project_manifest.json"
    if manifest_p.exists():
        try:
            m = json.loads(manifest_p.read_text(encoding="utf-8"))
            raw_folder = m.get("raw_media_folder", "")
            if raw_folder:
                cand = hot_media / raw_folder
                if cand.exists():
                    return cand
        except Exception:
            pass
    year_match = re.match(r"^(\d{4})-", project_dir.name)
    year_sub = year_match.group(1) if year_match else "2026"
    cand = hot_media / year_sub / project_dir.name
    if cand.exists():
        return cand
    return project_dir


_MALLORCA_DEFAULT_FUEL_EN = "Mallorca Espresso & Mediterranean Sunshine"
_MALLORCA_DEFAULT_FUEL_RU = "Майоркинский эспрессо и средиземноморское солнце"


def _is_mallorca_locality(spec: dict[str, Any], project_name: str = "") -> bool:
    """
    Return True ONLY when the project's coordinates or configured locality explicitly belong to Mallorca.
    Enforces the Constitutional Locality Law (`GEMINI.md`: never stamp `"Mallorca"` onto non-Mallorca films!).
    """
    pts = parse_gpx_points(spec.get("gpx_file")) if spec.get("gpx_file") else []
    if pts:
        lat, lon = float(pts[0][0]), float(pts[0][1])
        return 39.0 <= lat <= 40.2 and 2.0 <= lon <= 3.8

    for lat_k, lon_k in (("turnaround_lat", "turnaround_lon"), ("start_lat", "start_lon")):
        la, lo = spec.get(lat_k), spec.get(lon_k)
        if la is not None and lo is not None:
            try:
                lat_f, lon_f = float(la), float(lo)
                return 39.0 <= lat_f <= 40.2 and 2.0 <= lon_f <= 3.8
            except (TypeError, ValueError):
                pass

    wps = spec.get("waypoints")
    if isinstance(wps, list) and wps and isinstance(wps[0], (list, tuple)) and len(wps[0]) >= 2:
        try:
            lat_f, lon_f = float(wps[0][0]), float(wps[0][1])
            return 39.0 <= lat_f <= 40.2 and 2.0 <= lon_f <= 3.8
        except (TypeError, ValueError):
            pass

    loc_blob = " ".join(
        str(spec.get(k) or "")
        for k in ("place_name", "place_name_ru", "location_badge", "route_subtitle", "route_subtitle_ru", "short_title")
    )
    loc_upper = f"{loc_blob} {project_name}".upper()
    non_mallorca_markers = (
        "PALM SPRINGS",
        "ПАЛМ-СПРИНГС",
        "COACHELLA",
        "КОАЧЕЛЛ",
        "CV LINK",
        "WHITEWATER",
        "УАЙТУОТЕР",
        "LAS PALMAS",
        "LITTLE TUSCANY",
        "INDIAN CANYONS",
        "HWY 74",
        "SAN JOSE",
        "САН-ХОСЕ",
        "CALIFORNIA",
        "КАЛИФОРНИ",
        "SANTA CRUZ",
        "BAY AREA",
    )
    if any(m in loc_upper for m in non_mallorca_markers):
        return False

    mallorca_markers = (
        "MALLORCA",
        "МАЙОРК",
        "POLLEN",
        "ПОЙЕНС",
        "BONAIRE",
        "БОНАЙРЕ",
        "ALCÚDIA",
        "ALCUDIA",
        "АЛЬКУД",
        "FORMENTOR",
        "CALOBRA",
        "TRAMUNTANA",
    )
    return any(m in loc_upper for m in mallorca_markers)


def extract_project_bookends_spec(project_dir: Path) -> dict[str, Any]:
    """Extract bookend metadata and tuning knobs from Storyboard.md and timeline_spec.json."""
    spec: dict[str, Any] = {
        "enabled": True,
        "intro_duration_s": DEFAULT_INTRO_DURATION_S,
        "outro_duration_s": DEFAULT_OUTRO_DURATION_S,
        "studio_motto": "Outsmarting Cancer Therapy · Powered by AI & Joy",
        "studio_motto_ru": "Перехитрить онкотерапию · На энергии ИИ и радости жизни",
        "location_badge": "",
        "place_name": "MALLORCA",
        "place_name_ru": "МАЙОРКА",
        "route_subtitle": "BONAIRE  ➔  BAY OF POLLENÇA & ALCÚDIA",
        "route_subtitle_ru": "БОНАЙРЕ  ➔  ЗАЛИВ ПОЙЕНСА И АЛЬКУДИЯ",
        "start_label": "START: BONAIRE",
        "start_label_ru": "СТАРТ: БОНАЙРЕ",
        "turnaround_label": "TURNAROUND",
        "turnaround_label_ru": "РАЗВОРОТ",
        "turnaround_lat": None,
        "turnaround_lon": None,
        "cast_credits": [
            "Nina Komlik — Co-Producer & Adventure Partner",
            "Mallorca Peloton & Friends — Island Crew",
        ],
        "cast_credits_ru": [
            "Нина Комлик — Главный вдохновитель и спутница",
            "Друзья на Майорке — Островная команда",
        ],
        "steed_credit": "Trek Madone 7 (Personal build on 2016 Craigslist frame · Stationed on island since June 2022)",
        "steed_credit_ru": "Trek Madone 7 (Сборка на раме с Craigslist 2016 · На острове с июня 2022)",
        "main_hero": "Antigravity Video Studio (AGVS v3.2)",
        "github_repo": "github.com/akomlik/antigravity-video-studio",
        "fuel_sponsors": _MALLORCA_DEFAULT_FUEL_EN,
        "fuel_sponsors_ru": _MALLORCA_DEFAULT_FUEL_RU,
        "date_str": "2026-11-10",
        "short_title": "MALLORCA RIDE & MEMORIES",
        "short_title_ru": "МАЙОРКА: ЗАЕЗД И ВОСПОМИНАНИЯ",
        "distance_mi": 32.6,
        "elevation_ft": 640,
        "gpx_file": None,
        "first_clip": None,
        "last_clip": None,
    }
    explicit_keys: set[str] = set()

    raw_dir = _resolve_project_raw_dir(project_dir)
    storyboard_path = project_dir / "Storyboard.md"
    manifest_path = project_dir / "project_manifest.json"

    if manifest_path.exists():
        try:
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            if m.get("gpx_file"):
                for cand in (project_dir / m["gpx_file"], raw_dir / m["gpx_file"]):
                    if cand.exists():
                        spec["gpx_file"] = cand
                        break
        except Exception:
            pass

    if not spec["gpx_file"]:
        primary_gpx, _ = select_primary_ride_gpx(raw_dir, project_name=project_dir.name)
        if primary_gpx is None and raw_dir != project_dir:
            primary_gpx, _ = select_primary_ride_gpx(project_dir, project_name=project_dir.name)
        if primary_gpx:
            spec["gpx_file"] = primary_gpx

    if storyboard_path.exists():
        text = storyboard_path.read_text(encoding="utf-8")
        m_date = re.search(r"(\d{4}-\d{2}-\d{2})", project_dir.name)
        if m_date:
            spec["date_str"] = m_date.group(1)

        m_title = re.search(r"\*\s*\*\*Primary.*?\*\*:?\s*`?([^`\n]+)`?", text)
        if m_title:
            raw_t = m_title.group(1).strip()
            cleaned_t = re.sub(r"^\d{4}-\d{2}-\d{2}\s*[·•-]\s*", "", raw_t)
            if " · " in cleaned_t:
                cleaned_t = cleaned_t.split(" · ")[-1].strip()
            spec["short_title"] = strip_unicode_emojis(cleaned_t).upper()
            explicit_keys.add("short_title")

        m_dist = re.search(r"([\d.]+)\s*mi\b", text, re.IGNORECASE)
        if m_dist:
            spec["distance_mi"] = float(m_dist.group(1))
        m_ele = re.search(r"([\d,]+)\s*ft\s*ascent", text, re.IGNORECASE)
        if m_ele:
            spec["elevation_ft"] = int(m_ele.group(1).replace(",", ""))

        if "agvs_bookends:" in text:
            try:
                m_block = re.search(r"agvs_bookends:\s*\n((?:\s+.*\n)+)", text)
                if m_block:
                    for bl in m_block.group(1).splitlines():
                        bl = bl.strip()
                        if bl.startswith("enabled:"):
                            spec["enabled"] = "true" in bl.lower()
                        elif bl.startswith("intro_duration_s:"):
                            spec["intro_duration_s"] = float(bl.split(":", 1)[1].strip())
                        elif bl.startswith("outro_duration_s:"):
                            spec["outro_duration_s"] = float(bl.split(":", 1)[1].strip())
                        elif bl.startswith("studio_motto:"):
                            spec["studio_motto"] = bl.split(":", 1)[1].strip().strip("\"'")
                        elif bl.startswith("location_badge:"):
                            spec["location_badge"] = bl.split(":", 1)[1].strip().strip("\"'")
                            explicit_keys.add("location_badge")
                        elif bl.startswith("place_name:"):
                            spec["place_name"] = bl.split(":", 1)[1].strip().strip("\"'")
                            explicit_keys.add("place_name")
                        elif bl.startswith("route_subtitle:"):
                            spec["route_subtitle"] = bl.split(":", 1)[1].strip().strip("\"'")
                            explicit_keys.add("route_subtitle")
                        elif bl.startswith("steed_credit:"):
                            val = bl.split(":", 1)[1].strip()
                            if (val.startswith("'") and val.endswith("'")) or (val.startswith('"') and val.endswith('"')):
                                val = val[1:-1]
                            spec["steed_credit"] = val.replace('\\"', '"')
                            explicit_keys.add("steed_credit")
                        elif bl.startswith("cast_credits:"):
                            val = bl.split(":", 1)[1].strip().strip("\"'")
                            if val:
                                spec["cast_credits"] = [p.strip() for p in val.split(" · ")] if " · " in val else [val]
                                explicit_keys.add("cast_credits")
                        elif bl.startswith("cast_credits_ru:"):
                            val = bl.split(":", 1)[1].strip().strip("\"'")
                            if val:
                                spec["cast_credits_ru"] = [p.strip() for p in val.split(" · ")] if " · " in val else [val]
                                explicit_keys.add("cast_credits_ru")
                        elif bl.startswith("main_hero:"):
                            spec["main_hero"] = bl.split(":", 1)[1].strip().strip("\"'")
                        elif bl.startswith("github_repo:"):
                            spec["github_repo"] = bl.split(":", 1)[1].strip().strip("\"'")
                        elif bl.startswith("fuel_sponsors:"):
                            spec["fuel_sponsors"] = bl.split(":", 1)[1].strip().strip("\"'")
                            explicit_keys.add("fuel_sponsors")
            except Exception:
                pass

    if "location_badge" in spec and " ➔ " in spec["location_badge"]:
        parts = spec["location_badge"].split(" ➔ ")
        if "//" in parts[0]:
            subparts = parts[0].split("//")
            spec["place_name"] = subparts[0].strip()
            spec["route_subtitle"] = f"{subparts[1].strip()}  ➔  {parts[1].strip()}"
            explicit_keys.update({"place_name", "route_subtitle"})

    tspec_path = project_dir / "timeline_spec.json"
    if tspec_path.exists():
        try:
            tspec = json.loads(tspec_path.read_text(encoding="utf-8"))
            if tspec.get("primary_language") and "lang" not in spec:
                spec["lang"] = str(tspec["primary_language"]).lower()
            bcfg = tspec.get("bookends", {})
            for k, v in bcfg.items():
                if v is not None:
                    spec[k] = v
                    explicit_keys.add(k)
        except Exception:
            pass

    # Constitutional Locality Law (`GEMINI.md`): NEVER stamp Mallorca defaults onto non-Mallorca projects!
    if not _is_mallorca_locality(spec, project_name=project_dir.name):
        if "fuel_sponsors" not in explicit_keys:
            spec["fuel_sponsors"] = ""
        if "fuel_sponsors_ru" not in explicit_keys:
            spec["fuel_sponsors_ru"] = ""
        if "place_name" not in explicit_keys:
            pm_loc, _ = infer_postmark_stamp({**spec, "place_name": "", "route_subtitle": "", "short_title": project_dir.name})
            spec["place_name"] = pm_loc
        if "place_name_ru" not in explicit_keys:
            spec["place_name_ru"] = spec["place_name"]
        if "route_subtitle" not in explicit_keys:
            spec["route_subtitle"] = ""
        if "route_subtitle_ru" not in explicit_keys:
            spec["route_subtitle_ru"] = spec.get("route_subtitle", "")
        if "start_label" not in explicit_keys:
            spec["start_label"] = "START"
        if "start_label_ru" not in explicit_keys:
            spec["start_label_ru"] = "СТАРТ"

    if spec.get("gpx_file"):
        try:
            from agvs_core.telemetry_gpx import was_home_start_masked

            raw_bk_pts = parse_gpx_points(Path(spec["gpx_file"]))
            if raw_bk_pts and was_home_start_masked(raw_bk_pts):
                spec["start_label"] = "START: WEST SAN JOSE"
                spec["start_label_ru"] = "СТАРТ: ЗАПАДНЫЙ САН-ХОСЕ"
        except Exception:
            pass
        if "short_title" not in explicit_keys:
            spec["short_title"] = strip_unicode_emojis(project_dir.name).upper()
        if "short_title_ru" not in explicit_keys:
            spec["short_title_ru"] = spec.get("short_title", "AGVS 4K")
        if "cast_credits" not in explicit_keys:
            spec["cast_credits"] = ["Nina Komlik — Co-Producer & Adventure Partner"]
        if "cast_credits_ru" not in explicit_keys:
            spec["cast_credits_ru"] = ["Нина Комлик — Главный вдохновитель и спутница"]
        if "steed_credit" not in explicit_keys:
            spec["steed_credit"] = "2021 Trek Émonda SLR 9 Di2"
        if "steed_credit_ru" not in explicit_keys:
            spec["steed_credit_ru"] = spec["steed_credit"]

    # Sanitize bookend display labels & credits (ban `.X MPH` / `,X КМ/Ч` decimals & redundant peak-watt dumps)
    for disp_key in (
        "short_title",
        "short_title_ru",
        "short_title_es",
        "turnaround_label",
        "turnaround_label_ru",
        "turnaround_label_es",
        "studio_motto",
        "studio_motto_ru",
        "studio_motto_es",
    ):
        if spec.get(disp_key):
            spec[disp_key] = sanitize_bookend_display_text(str(spec[disp_key]))
    for steed_k in ("steed_credit", "steed_credit_ru", "steed_credit_es"):
        if spec.get(steed_k):
            spec[steed_k] = sanitize_credit_text(str(spec[steed_k]))
    for list_k in ("cast_credits", "cast_credits_ru", "cast_credits_es", "tech_credits", "tech_credits_ru", "tech_credits_es"):
        if isinstance(spec.get(list_k), list):
            spec[list_k] = [c for c in (sanitize_credit_text(str(x)) for x in spec[list_k]) if c]

    # QA #10/#11: Enforce >= 5.5s outro duration so closing credits stay 100% legible for >= 4.5s
    # even when a <= 0.8s closing dip_to_black is applied at timeline EOF!
    spec["outro_duration_s"] = max(
        DEFAULT_OUTRO_DURATION_S,
        float(spec.get("outro_duration_s") or spec.get("outro_dur_s") or DEFAULT_OUTRO_DURATION_S),
    )
    return spec


# ---------------------------------------------------------------------------
# QA #10 / #11: Mobile Credit Sanitizer & <= 6 Single-Line Bullet Cap (44–50pt)
# ---------------------------------------------------------------------------
_VERBOSE_WEATHER_AERO_RE = re.compile(
    r"(?i)(?:mywindsock|\bcda\b|c_da|w/cda|drag\s+area|aero\s+(?:drag|model|data|report|dump)|"
    r"air\s+density|\brho\s*=|headwind\s+yaw|yaw\s+angle|verified\s+.*?(?:weather|wind)|"
    r"погода\s+mywindsock|weather\s+report|metar|thermistor)"
)


_DANGLING_CREDIT_TAIL_WORDS: frozenset[str] = frozenset(
    {
        "at",
        "in",
        "on",
        "of",
        "with",
        "and",
        "or",
        "the",
        "a",
        "an",
        "for",
        "to",
        "from",
        "by",
        "into",
        "onto",
        "over",
        "under",
        "across",
        "along",
        "against",
        "through",
        "near",
        "as",
        "via",
        "на",
        "в",
        "во",
        "с",
        "со",
        "и",
        "да",
        "по",
        "из",
        "от",
        "до",
        "за",
        "к",
        "ко",
        "у",
        "о",
        "об",
        "при",
        "для",
        "без",
        "под",
        "над",
        "через",
        "или",
        "та",
        "із",
        "з",
        "en",
        "con",
        "de",
        "del",
        "por",
        "para",
        "y",
        "el",
        "la",
    }
)


def _strip_dangling_credit_tail(text: str, *, preserve_ellipsis: bool = False) -> str:
    """
    Strip dangling trailing prepositions/conjunctions/articles (`at`, `in`, `on`, `of`, `with`,
    `and`, `the`, `for`, `to`, `на`, `в`, `с`, `и`, `по`, etc.) before `...`/`…` or line end.
    Also drops a dangling `-ing` participle modifier left orphaned when its prepositional complement was removed
    (e.g. `6 Pacesetters Banking at...` -> `6 Pacesetters`).
    """
    s = text.strip()
    if not s:
        return ""
    had_ellipsis = bool(re.search(r"(?:\.{2,}|…)\s*$", s))
    s_core = re.sub(r"(?:\.{2,}|…)\s*$", "", s).rstrip(" ·•-,:;—–&")
    words = s_core.split()
    stripped_prep = False
    while len(words) > 2:
        tail_norm = words[-1].strip("·•-,:;—–&….\"'«»()").lower()
        if tail_norm in _DANGLING_CREDIT_TAIL_WORDS:
            words.pop()
            stripped_prep = True
        else:
            break
    # If we stripped a trailing preposition (like `at` from `6 Pacesetters Banking at`), also drop an
    # orphaned trailing `-ing` participle modifier when preceded by a complete noun phrase (`>= 4` words remain)
    if stripped_prep and len(words) >= 4:
        last_clean = words[-1].strip("·•-,:;—–&….\"'«»()")
        if len(last_clean) >= 5 and last_clean.lower().endswith("ing"):
            words.pop()
    res = " ".join(words).rstrip(" ·•-,:;—–&")
    if (preserve_ellipsis or (had_ellipsis and not stripped_prep)) and res:
        return res + "…"
    return res


_DANGLING_WEATHER_STUB_CLAUSE_RE = re.compile(
    r"(?i)^(?:погода|weather|verified|проверено|wind|ветер|forecast|прогноз)$"
)


def _strip_unmatched_parens(text: str) -> str:
    """Remove unmatched `(` or `)` characters (e.g. `Garmin Edge 1040)` -> `Garmin Edge 1040`) while keeping balanced pairs intact."""
    if "(" not in text and ")" not in text:
        return text
    open_indices: list[int] = []
    drop_indices: set[int] = set()
    for idx, ch in enumerate(text):
        if ch == "(":
            open_indices.append(idx)
        elif ch == ")":
            if open_indices:
                open_indices.pop()
            else:
                drop_indices.add(idx)
    drop_indices.update(open_indices)
    if not drop_indices:
        return text
    return "".join(ch for idx, ch in enumerate(text) if idx not in drop_indices)


_PAREN_SPEED_WATT_TAG_RE = re.compile(
    r"(?i)\s*\(\s*\d+(?:[.,]\d+)?\s*(?:mph|km/h|kph|км/ч|w\b|вт\b|watts?\b)(?:\s*[/·•,|—–\-]\s*[^()]*?)?\s*\)"
)
_INLINE_DECIMAL_SPEED_RE = re.compile(
    r"(?i)\b(\d+)(?:[.,](\d+))?\s*(mph|km/h|kph|км/ч|км/год)(?=\b|\s|$|[.,!?;:)\]])"
)
_REDUNDANT_CREDIT_TELEMETRY_CLAUSE_RE = re.compile(
    r"(?i)(?:"
    r"^\s*(?:пик|peak(?:\s+power)?|avg(?:\s+power)?|max(?:\s+power)?|surge)?\s*\d+(?:[.,]\d+)?\s*(?:w|вт|watts?)\b.*$"
    r"|^\s*\d+(?:[.,]\d+)?\s*(?:mph|km/h|kph|км/ч)\b.*$"
    r"|\b\d+(?:[.,]\d+)?\s*(?:w|вт|watts?)\s+(?:peak(?:\s+power)?|avg|surge|max|пик|рывок|ср\.?)\b"
    r"|\b(?:пик|peak(?:\s+power)?)\s+\d+(?:[.,]\d+)?\s*(?:w|вт|watts?)\b"
    r")"
)
_TRAILING_CREDIT_SPEED_WATT_TAIL_RE = re.compile(
    r"(?i)(?:"
    r"\s+(?:banking\s+|cruising\s+|sprinting\s+|riding\s+|flying\s+|racing\s+)?(?:at|@)\s+\d+(?:[.,]\d+)?(?:\s*(?:mph|km/h|kph)\b|\s*(?:\.{2,}|…))?\s*$"
    r"|\s+на\s+скорости\s+\d+(?:[.,]\d+)?(?:\s*(?:км/ч|km/h|mph)|(?:\s*(?:\.{2,}|…)))?\s*$"
    r")"
)


def round_inline_decimal_speeds(text: str) -> str:
    """Round prose speeds to natural conversational 5-unit milestones (`29.2 MPH` / `29 MPH` -> `30 MPH`, `47,0 КМ/Ч` -> `45 КМ/Ч`)."""
    if not text:
        return ""

    def _repl(m: re.Match[str]) -> str:
        val = float(f"{m.group(1)}.{m.group(2)}") if m.group(2) is not None else float(m.group(1))
        rounded = int(5 * round(val / 5.0)) if val >= 10.0 else int(round(val))
        return f"{rounded} {m.group(3)}"

    return _INLINE_DECIMAL_SPEED_RE.sub(_repl, text)


def sanitize_bookend_display_text(raw_text: str) -> str:
    """
    Sanitize bookend display labels (`turnaround_label`, `short_title`, `studio_motto`):
    - Strips parenthetical speed/watt telemetry tags like `(29.2 MPH)`, `(47 КМ/Ч)`, `(47,0 КМ/Ч)`,
    - Strips trailing `· 29.2 MPH` / `· 450 W` telemetry tags,
    - Rounds any remaining inline prose decimal speeds (`29.2 MPH` -> `29 MPH`, `47,0 КМ/Ч` -> `47 КМ/Ч`).
    """
    if not raw_text:
        return ""
    s = strip_unicode_emojis(str(raw_text)).strip()
    if not s:
        return ""
    s = _PAREN_SPEED_WATT_TAG_RE.sub("", s)
    s = re.sub(
        r"(?i)\s*[·•|]\s*\d+(?:[.,]\d+)?\s*(?:mph|km/h|kph|км/ч|w\b|вт\b|watts?\b).*$",
        "",
        s,
    )
    s = round_inline_decimal_speeds(s)
    s = re.sub(r"\s{2,}", " ", s).strip(" ·•|,:;")
    return s


def sanitize_credit_text(raw_text: str) -> str:
    """
    Strip verbose `myWindsock` / `CdA` / weather / aero dumps, redundant peak-watt / fractional-speed
    telemetry suffixes (`· 743 W Peak Power`, `· пик 743 Вт`, `Banking at 29.2 MPH`, `на скорости 47 км/ч`),
    unmatched parentheses, TTS combining accents, Unicode emojis, and dangling trailing prepositions.
    """
    if not raw_text:
        return ""
    cleaned = strip_unicode_emojis(str(raw_text)).replace("\u0301", "").strip()
    cleaned = re.sub(r"^[•·\-\*]+\s*", "", cleaned).strip()
    if not cleaned:
        return ""
    cleaned = re.sub(r"\s+[–—]\s+", " — ", cleaned)
    cleaned = _PAREN_SPEED_WATT_TAG_RE.sub("", cleaned)

    # Scrub parenthetical blocks: drop weather/aero blocks or filter out inner peak-watt/speed sub-clauses
    def _scrub_paren(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        if not inner or _VERBOSE_WEATHER_AERO_RE.search(inner):
            return ""
        sub_clauses = [sc.strip(" ·•-—–,:;") for sc in re.split(r"\s*(?:[·•|;])\s*", inner) if sc.strip(" ·•-—–,:;")]
        kept_sub = [
            sc
            for sc in sub_clauses
            if not _VERBOSE_WEATHER_AERO_RE.search(sc)
            and not _REDUNDANT_CREDIT_TELEMETRY_CLAUSE_RE.search(sc)
            and not _DANGLING_WEATHER_STUB_CLAUSE_RE.match(sc)
        ]
        if not kept_sub:
            return ""
        return f"({' · '.join(kept_sub)})"

    cleaned = re.sub(r"\(([^()]*)\)", _scrub_paren, cleaned)
    cleaned = _strip_unmatched_parens(cleaned)

    # Split on middle-dot / bullet / pipe / semicolon clauses and drop verbose aero/weather/telemetry or orphaned stub clauses
    clauses = [c.strip(" ·•-—–,:;") for c in re.split(r"\s*(?:[·•|;])\s*", cleaned) if c.strip(" ·•-—–,:;")]
    kept = [
        c
        for c in clauses
        if not _VERBOSE_WEATHER_AERO_RE.search(c)
        and not _REDUNDANT_CREDIT_TELEMETRY_CLAUSE_RE.search(c)
        and not _DANGLING_WEATHER_STUB_CLAUSE_RE.match(c)
    ]
    out = " · ".join(kept).strip(" ·•-—–,:;")
    out = _TRAILING_CREDIT_SPEED_WATT_TAIL_RE.sub("", out)
    out = round_inline_decimal_speeds(out)
    out = re.sub(r"\s{2,}", " ", _strip_unmatched_parens(out))
    return _strip_dangling_credit_tail(out, preserve_ellipsis=False)


def _fit_single_line_credit_bullet(text: str, font_obj: Any, max_w: int) -> str:
    """Compress a sanitized credit string so `• <text>` fits strictly on ONE single line (`<= max_w`)."""
    cand = _strip_dangling_credit_tail(text.strip(), preserve_ellipsis=False)
    if not cand:
        return ""

    def _w(s: str) -> int:
        bb = font_obj.getbbox(f"• {s}")
        return int(bb[2] - bb[0])

    if _w(cand) <= max_w:
        return cand

    # 1. Strip secondary parenthetical technical dumps first (e.g. `(180° Post-Rotated 4K30 + Mic Mini)`, `(95 Mbps)`)
    no_parens = re.sub(r"\s*\([^()]*\)", "", cand).strip(" ·•,:;")
    no_parens = re.sub(r"\s{2,}", " ", no_parens)
    no_parens = _strip_dangling_credit_tail(no_parens, preserve_ellipsis=False)
    if no_parens and _w(no_parens) <= max_w:
        return no_parens
    if no_parens:
        cand = no_parens

    # 2. Trim trailing ` · ` sub-clauses while keeping core subject
    while " · " in cand and _w(cand) > max_w:
        head = _strip_dangling_credit_tail(cand.rsplit(" · ", 1)[0].strip(), preserve_ellipsis=False)
        if len(head) >= 12:
            cand = head
        else:
            break
    if _w(cand) <= max_w:
        return cand

    # 3. Trim trailing comma / ampersand / prepositional modifiers after an em-dash (`Name — Core Role [at/in/on ...]`)
    if " — " in cand:
        lhs, rhs = cand.split(" — ", 1)
        for sep in (", ", " & ", " и "):
            if sep in rhs:
                short_rhs = _strip_dangling_credit_tail(rhs.split(sep, 1)[0].strip(), preserve_ellipsis=False)
                trial = f"{lhs.strip()} — {short_rhs}"
                if len(short_rhs) >= 4 and _w(trial) <= max_w:
                    return trial
        # Clean phrase-boundary trim before a trailing prepositional/participle tail (`6 Pacesetters Banking at 29.2 MPH` -> `6 Pacesetters`)
        m_prep = re.search(
            r"\s+(?:[A-Za-z]+ing\s+)?(?:at|in|on|with|for|to|from|across|along|against|на|в|во|с|по|под|над)\s+.+$",
            rhs,
            flags=re.IGNORECASE,
        )
        if m_prep:
            short_rhs = _strip_dangling_credit_tail(rhs[: m_prep.start()].strip(), preserve_ellipsis=False)
            trial = f"{lhs.strip()} — {short_rhs}"
            if len(short_rhs) >= 4 and _w(trial) <= max_w:
                return trial

    # 4. Deterministic word-boundary ellipsis guard (stripping ALL dangling prepositions/conjunctions/articles before `…`!)
    words = cand.split()
    while len(words) > 2:
        words.pop()
        cleaned_head = _strip_dangling_credit_tail(" ".join(words), preserve_ellipsis=False)
        if not cleaned_head:
            break
        words = cleaned_head.split()
        trial = cleaned_head + "…"
        if _w(trial) <= max_w:
            return trial
    return _strip_dangling_credit_tail(cand, preserve_ellipsis=False)


def sanitize_and_cap_outro_credits(
    spec: dict[str, Any],
    *,
    is_ru: bool = False,
    is_es: bool = False,
    max_bullets: int = MAX_OUTRO_CREDIT_BULLETS,
    max_width_px: int = 1410,
    preferred_font_pt: int = 46,
) -> dict[str, Any]:
    """
    Sanitize, compress, and cap closing receipt credits to `<= 6` concise single-line bullets
    at `44–50pt` mobile-legible typography (stripping all `myWindsock` / `CdA` / aero / weather dumps).
    """
    eff_max = max(1, min(MAX_OUTRO_CREDIT_BULLETS, int(max_bullets)))
    font_pt = max(OUTRO_CREDIT_FONT_MIN_PT, min(OUTRO_CREDIT_FONT_MAX_PT, int(preferred_font_pt)))

    raw_cast = spec.get(
        "cast_credits_ru" if (is_ru and spec.get("cast_credits_ru")) else ("cast_credits_es" if (is_es and spec.get("cast_credits_es")) else "cast_credits"),
        [],
    )
    if isinstance(raw_cast, str):
        raw_cast = [raw_cast]
    cast_clean = [s for s in (sanitize_credit_text(c) for c in (raw_cast or [])) if s]

    steed_key = "steed_credit_ru" if (is_ru and spec.get("steed_credit_ru")) else ("steed_credit_es" if (is_es and spec.get("steed_credit_es")) else "steed_credit")
    steed_s = sanitize_credit_text(str(spec.get(steed_key) or spec.get("steed_credit") or ""))

    raw_tech = spec.get(
        "tech_credits_ru" if (is_ru and spec.get("tech_credits_ru")) else ("tech_credits_es" if (is_es and spec.get("tech_credits_es")) else "tech_credits")
    )
    tech_clean: list[str] = []
    if steed_s:
        tech_clean.append(steed_s)
    if isinstance(raw_tech, list) and raw_tech:
        for tc in raw_tech:
            sc = sanitize_credit_text(str(tc))
            if sc:
                tech_clean.append(sc)
    elif isinstance(raw_tech, str) and raw_tech.strip():
        sc = sanitize_credit_text(raw_tech)
        if sc:
            tech_clean.append(sc)
    elif not raw_tech:
        garmin_unit = sanitize_credit_text(str(spec.get("garmin_model", "Garmin Edge 1040")))
        default_tech = (
            f"Очки BleeqUP Rover AI · iPhone 15 Pro · {garmin_unit}"
            if is_ru
            else f"BleeqUP Rover AI Glasses · iPhone 15 Pro · {garmin_unit}"
        )
        tech_clean.append(default_tech)

    is_mallorca = _is_mallorca_locality(spec)
    if is_ru:
        raw_fuel = spec.get("fuel_sponsors_ru") if "fuel_sponsors_ru" in spec else spec.get("fuel_sponsors")
    elif is_es:
        raw_fuel = spec.get("fuel_sponsors_es") if "fuel_sponsors_es" in spec else spec.get("fuel_sponsors")
    else:
        raw_fuel = spec.get("fuel_sponsors")
    if isinstance(raw_fuel, list):
        fuel_clean = [s for s in (sanitize_credit_text(str(f)) for f in raw_fuel) if s]
    elif raw_fuel:
        fs = sanitize_credit_text(str(raw_fuel))
        fuel_clean = [fs] if fs else []
    else:
        fuel_clean = []

    if not is_mallorca:
        fuel_clean = [
            f
            for f in fuel_clean
            if "mallorca espresso" not in f.lower() and "майоркинский эспрессо" not in f.lower()
        ]

    # Merge ultra-short standalone device items (e.g. "Garmin Edge 1040" left over after stripping myWindsock)
    if len(tech_clean) >= 3:
        merged_tech: list[str] = []
        for item in tech_clean:
            if merged_tech and len(item) <= 22 and len(merged_tech[-1]) <= 56:
                merged_tech[-1] = f"{merged_tech[-1]} · {item}"
            else:
                merged_tech.append(item)
        tech_clean = merged_tech

    # Allocate <= eff_max (6) slots cleanly across cast, tech, and fuel
    fuel_keep = min(len(fuel_clean), 1 if eff_max >= 3 else 0)
    rem = max(0, eff_max - fuel_keep)
    if len(cast_clean) + len(tech_clean) <= rem:
        cast_sel = cast_clean
        tech_sel = tech_clean
    else:
        tech_min = min(len(tech_clean), max(1, rem // 2) if len(cast_clean) <= 2 else 2)
        cast_keep = min(len(cast_clean), max(1, rem - tech_min))
        tech_keep = min(len(tech_clean), max(0, rem - cast_keep))
        cast_sel = cast_clean[:cast_keep]
        tech_sel = tech_clean[:tech_keep]
    fuel_sel = fuel_clean[:fuel_keep]

    sample_probe = " ".join(cast_sel + tech_sel + fuel_sel) + (" АБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ" if is_ru else "")
    # Pick largest font in [44..font_pt] where most bullets fit without heavy truncation, clamped strictly to 44..50pt
    chosen_pt = font_pt
    for cand_pt in range(font_pt, OUTRO_CREDIT_FONT_MIN_PT - 1, -2):
        f_try = load_apple_font("body_bold", cand_pt, text=sample_probe)
        chosen_pt = cand_pt
        if all((f_try.getbbox(f"• {b}")[2] - f_try.getbbox(f"• {b}")[0]) <= max_width_px for b in (cast_sel + tech_sel + fuel_sel)):
            break

    f_final = load_apple_font("body_bold", chosen_pt, text=sample_probe)
    cast_out = [_fit_single_line_credit_bullet(b, f_final, max_width_px) for b in cast_sel if b]
    tech_out = [_fit_single_line_credit_bullet(b, f_final, max_width_px) for b in tech_sel if b]
    fuel_out = [_fit_single_line_credit_bullet(b, f_final, max_width_px) for b in fuel_sel if b]
    all_bullets = (cast_out + tech_out + fuel_out)[:eff_max]

    return {
        "cast": cast_out,
        "tech": tech_out,
        "fuel": fuel_out,
        "all_bullets": all_bullets,
        "total_bullets": len(all_bullets),
        "font_pt": chosen_pt,
        "font": f_final,
    }


def create_cinema_slate_canvas(w: int = 3840, h: int = 2160) -> Image.Image:
    """Generate a 4K deep cinema-slate canvas with subtle radial glow and film grain."""
    center_rgb = (26, 35, 46)
    edge_rgb = (13, 18, 24)
    sw, sh = 480, 270
    low_img = Image.new("RGBA", (sw, sh), (*center_rgb, 255))
    d = ImageDraw.Draw(low_img)
    cx, cy = sw / 2.0, sh / 2.0
    max_r = math.hypot(cx, cy)

    for step in range(24, 0, -1):
        r_frac = step / 24.0
        rad = max_r * r_frac
        v = r_frac * r_frac * (3 - 2 * r_frac)
        c_r = int(center_rgb[0] * (1 - v) + edge_rgb[0] * v)
        c_g = int(center_rgb[1] * (1 - v) + edge_rgb[1] * v)
        c_b = int(center_rgb[2] * (1 - v) + edge_rgb[2] * v)
        d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(c_r, c_g, c_b, 255))

    low_img = low_img.filter(ImageFilter.GaussianBlur(20))
    slate = low_img.resize((w, h), resample=Image.Resampling.BICUBIC)

    nw, nh = 960, 540
    noise_img = Image.new("RGBA", (nw, nh), (128, 128, 128, 0))
    noise_draw = ImageDraw.Draw(noise_img)
    rng = random.Random(42)
    for _ in range(9000):
        nx = rng.randint(0, nw - 1)
        ny = rng.randint(0, nh - 1)
        clr = (255, 255, 255, 14) if rng.randint(0, 1) else (0, 0, 0, 20)
        noise_draw.point((nx, ny), fill=clr)
    return Image.alpha_composite(slate, noise_img.resize((w, h), resample=Image.Resampling.BILINEAR))


def _resolve_cover_asset(spec: dict[str, Any], project_dir: Path | None = None) -> Path | None:
    rel = spec.get("cover_image")
    if not rel:
        default_cand = get_studio_root() / "03_Style_Presets" / "assets" / "simon_horrocks_9day_course_cover.jpg"
        return default_cand if default_cand.exists() else None
    p = Path(str(rel))
    if p.is_absolute() and p.exists():
        return p
    for base in filter(None, [get_studio_root(), project_dir]):
        cand = base / p
        if cand.exists():
            return cand
    return None


def render_course_intro_canvas_4k(spec: dict[str, Any], out_png: Path, project_dir: Path | None = None) -> Path:
    """Render a 4K Cinema-Slate Course Bookend featuring the topic/book cover (zero GPX maps or workout numbers)."""
    w, h = 3840, 2160
    canvas = create_cinema_slate_canvas(w, h)
    cinema_yellow = (242, 207, 51, 255)
    vcp_sky = (110, 200, 227, 255)
    crisp_white = (248, 250, 252, 255)
    slate_panel = (28, 38, 50, 245)

    # Drop shadow behind right-side moving Polaroid/cinema preview
    pw, ph = 1864, 1184
    shadow_card = Image.new("RGBA", (pw, ph), (0, 0, 0, 175))
    shadow_card_rot = shadow_card.rotate(-2.0, resample=Image.Resampling.BICUBIC, expand=True)
    sw, sh = shadow_card_rot.size
    shadow_mask = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow_mask.paste(shadow_card_rot, (int(2670 - sw / 2 + 20), int(1025 - sh / 2 + 28)), shadow_card_rot)
    shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(40))
    canvas = Image.alpha_composite(canvas, shadow_mask)

    draw = ImageDraw.Draw(canvas)
    is_ru = spec.get("lang") == "ru"

    badge_top = spec.get("course_header_ru" if is_ru and spec.get("course_header_ru") else "course_header") or (
        "КУРС САЙМОНА ХОРРОКСА  //  VIDEO CREATOR PRO" if is_ru else "SIMON HORROCKS  //  VIDEO CREATOR PRO"
    )
    motto_text = strip_unicode_emojis(spec.get("studio_motto", "SMARTPHONE FILMMAKING · 9-DAY ONLINE COURSE")).upper()

    f_stamp = load_apple_font("stamp_typewriter", 34, text=badge_top)
    f_motto_size = 34
    f_motto = load_apple_font("card_subtitle", f_motto_size, text=motto_text)
    while (draw.textbbox((0, 0), motto_text, font=f_motto)[2] - draw.textbbox((0, 0), motto_text, font=f_motto)[0]) > 1340 and f_motto_size > 22:
        f_motto_size -= 2
        f_motto = load_apple_font("card_subtitle", f_motto_size, text=motto_text)

    stamp_w, stamp_h = 1420, 140
    draw.rounded_rectangle([130, 96, 130 + stamp_w, 96 + stamp_h], radius=14, fill=slate_panel, outline=cinema_yellow, width=3)
    draw.text((162, 116), badge_top, font=f_stamp, fill=cinema_yellow)
    draw.text((162, 172), motto_text, font=f_motto, fill=crisp_white)

    hero_title = strip_unicode_emojis(spec.get("place_name", "DAY 1 OF 9: THREE SHOTS")).upper()
    f_hero_size = 86
    f_hero = load_apple_font("hero_title", f_hero_size, text=hero_title)
    while (draw.textbbox((0, 0), hero_title, font=f_hero)[2] - draw.textbbox((0, 0), hero_title, font=f_hero)[0]) > 1440 and f_hero_size > 54:
        f_hero_size -= 4
        f_hero = load_apple_font("hero_title", f_hero_size, text=hero_title)
    draw.text((130, 262 + (86 - f_hero_size) // 2), hero_title, font=f_hero, fill=crisp_white)

    sub_line = strip_unicode_emojis(spec.get("route_subtitle", "TILT   •   PUSH-IN   •   PARALLAX")).upper()
    f_sub_size = 38
    f_sub = load_apple_font("section_header", f_sub_size, text=sub_line)
    while (draw.textbbox((0, 0), sub_line, font=f_sub)[2] - draw.textbbox((0, 0), sub_line, font=f_sub)[0]) > 1440 and f_sub_size > 24:
        f_sub_size -= 2
        f_sub = load_apple_font("section_header", f_sub_size, text=sub_line)
    draw.text((134, 376), sub_line, font=f_sub, fill=vcp_sky)

    # Left showcase card: 3D Course Cover on its native #6EC8E3 backdrop
    box_x, box_y, box_w, box_h = 130, 456, 1420, 1374
    card_shadow = Image.new("RGBA", (box_w + 48, box_h + 48), (0, 0, 0, 0))
    ImageDraw.Draw(card_shadow).rounded_rectangle([24, 24, box_w + 24, box_h + 24], radius=28, fill=(0, 0, 0, 150))
    card_shadow = card_shadow.filter(ImageFilter.GaussianBlur(20))
    canvas.paste(card_shadow, (box_x - 16, box_y - 12), card_shadow)

    cover_card = Image.new("RGBA", (box_w, box_h), vcp_sky)
    cover_path = _resolve_cover_asset(spec, project_dir)
    if cover_path and cover_path.exists():
        cov = Image.open(cover_path).convert("RGBA")
        # Sample top-right background color and trim excess uniform margin so the 3D book fills ~86% of the showcase card
        bg_px = cov.getpixel((cov.width - 20, 20))
        if cov.width > 900 and cov.height > 750:
            cov = cov.crop((int(cov.width * 0.13), int(cov.height * 0.02), int(cov.width * 0.87), int(cov.height * 0.98)))
        cover_card = Image.new("RGBA", (box_w, box_h), (bg_px[0], bg_px[1], bg_px[2], 255))
        scale = min((box_w - 64) / cov.width, (box_h - 64) / cov.height)
        nw_c, nh_c = int(cov.width * scale), int(cov.height * scale)
        cov_resized = cov.resize((nw_c, nh_c), resample=Image.Resampling.LANCZOS)
        cover_card.paste(cov_resized, ((box_w - nw_c) // 2, (box_h - nh_c) // 2), cov_resized)

    mask = Image.new("L", (box_w, box_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, box_w - 1, box_h - 1], radius=26, fill=255)
    canvas.paste(cover_card, (box_x, box_y), mask)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([box_x, box_y, box_x + box_w - 1, box_y + box_h - 1], radius=26, outline=(255, 255, 255, 220), width=4)
    draw.rounded_rectangle([box_x + 12, box_y + 12, box_x + box_w - 13, box_y + box_h - 13], radius=18, outline=(20, 28, 38, 95), width=2)

    # Bottom cinema slate strip (zero workout miles or elevation!)
    tx0, ty0, tx1, ty1 = 130, 1920, 3690, 2060
    draw.rounded_rectangle([tx0, ty0, tx1, ty1], radius=10, fill=slate_panel)
    draw.line([(tx0 + 8, ty0), (tx1 - 8, ty0)], fill=cinema_yellow, width=3)
    draw.line([(tx0 + 8, ty1), (tx1 - 8, ty1)], fill=cinema_yellow, width=3)

    ticket_str = spec.get("ticket_line_ru" if is_ru and spec.get("ticket_line_ru") else "ticket_line")
    if not ticket_str:
        ticket_str = (
            f"{spec.get('date_str', '2026-12-04')}     •     {strip_unicode_emojis(spec.get('short_title', hero_title))}"
        )
    ticket_str = strip_unicode_emojis(ticket_str).upper()
    f_t_size = 42
    f_ticket = load_apple_font("stamp_typewriter", f_t_size, text=ticket_str)
    while (draw.textbbox((0, 0), ticket_str, font=f_ticket)[2] - draw.textbbox((0, 0), ticket_str, font=f_ticket)[0]) > (tx1 - tx0 - 80) and f_t_size > 26:
        f_t_size -= 2
        f_ticket = load_apple_font("stamp_typewriter", f_t_size, text=ticket_str)
    tb = draw.textbbox((0, 0), ticket_str, font=f_ticket)
    draw.text(
        (tx0 + (tx1 - tx0 - (tb[2] - tb[0])) // 2, ty0 + (ty1 - ty0 - (tb[3] - tb[1])) // 2 - 2),
        ticket_str,
        font=f_ticket,
        fill=crisp_white,
    )

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png)
    return out_png


def render_course_outro_canvas_4k(spec: dict[str, Any], out_png: Path, project_dir: Path | None = None) -> Path:
    """Render a 4K Cinema-Slate Closing Bookend with course cover thumbnail & filmmaking credits."""
    w, h = 3840, 2160
    canvas = create_cinema_slate_canvas(w, h)
    cinema_yellow = (242, 207, 51, 255)
    vcp_sky = (110, 200, 227, 255)
    crisp_white = (248, 250, 252, 255)
    muted_silver = (203, 213, 225, 255)
    slate_panel = (28, 38, 50, 245)

    pw, ph = 1664, 1072
    shadow_card = Image.new("RGBA", (pw, ph), (0, 0, 0, 175))
    shadow_card_rot = shadow_card.rotate(1.5, resample=Image.Resampling.BICUBIC, expand=True)
    sw, sh = shadow_card_rot.size
    shadow_mask = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow_mask.paste(shadow_card_rot, (int(1075 - sw / 2 + 20), int(920 - sh / 2 + 26)), shadow_card_rot)
    shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(40))
    canvas = Image.alpha_composite(canvas, shadow_mask)

    is_ru = spec.get("lang") == "ru"

    # Below left preview: sleek horizontal course callout card with 3D cover badge
    cover_path = _resolve_cover_asset(spec, project_dir)
    if cover_path and cover_path.exists():
        bx0, by0, bw_c, bh_c = 240, 1520, 1670, 310
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle([bx0, by0, bx0 + bw_c, by0 + bh_c], radius=20, fill=slate_panel, outline=vcp_sky, width=3)
        cov = Image.open(cover_path).convert("RGBA")
        bg_px = cov.getpixel((cov.width - 20, 20))
        mini_w, mini_h = 300, 258
        mini_card = Image.new("RGBA", (mini_w, mini_h), (bg_px[0], bg_px[1], bg_px[2], 255))
        sc = min((mini_w - 16) / cov.width, (mini_h - 16) / cov.height)
        cw_r, ch_r = int(cov.width * sc), int(cov.height * sc)
        cov_s = cov.resize((cw_r, ch_r), resample=Image.Resampling.LANCZOS)
        mini_card.paste(cov_s, ((mini_w - cw_r) // 2, (mini_h - ch_r) // 2), cov_s)
        mmask = Image.new("L", (mini_w, mini_h), 0)
        ImageDraw.Draw(mmask).rounded_rectangle([0, 0, mini_w - 1, mini_h - 1], radius=14, fill=255)
        canvas.paste(mini_card, (bx0 + 26, by0 + 26), mmask)
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle([bx0 + 26, by0 + 26, bx0 + 26 + mini_w, by0 + 26 + mini_h], radius=14, outline=(255, 255, 255, 200), width=2)

        f_cb_h = load_apple_font("section_header", 40, text="SMARTPHONE FILMMAKING")
        f_cb_b = load_apple_font("body_bold", 36, text="patreon.com/SilentEye")
        is_ua = spec.get("lang") == "ua"
        if is_ua:
            c_title = "КУРС: SMARTPHONE FILMMAKING (9 ДНІВ)"
            c_line1 = "Автор курсу: Саймон Хоррокс (Video Creator Pro)"
            c_line2 = "Курс: patreon.com/SilentEye"
        elif is_ru:
            c_title = "КУРС: SMARTPHONE FILMMAKING (9 ДНЕЙ)"
            c_line1 = "Автор курса: Саймон Хоррокс (Video Creator Pro)"
            c_line2 = "Курс: patreon.com/SilentEye"
        else:
            c_title = "SMARTPHONE FILMMAKING — 9-DAY COURSE"
            c_line1 = "Instructor: Simon Horrocks (Video Creator Pro)"
            c_line2 = "Course Reference: patreon.com/SilentEye"
        draw.text((bx0 + 356, by0 + 48), c_title, font=f_cb_h, fill=cinema_yellow)
        draw.text((bx0 + 356, by0 + 118), c_line1, font=f_cb_b, fill=crisp_white)
        draw.text((bx0 + 356, by0 + 178), c_line2, font=f_cb_b, fill=vcp_sky)

    draw = ImageDraw.Draw(canvas)
    rx0, ry0, rw, rh = 2070, 150, 1620, 1680
    rx1, ry1 = rx0 + rw, ry0 + rh
    draw.rounded_rectangle([rx0, ry0, rx1, ry1], radius=20, fill=slate_panel, outline=(110, 200, 227, 160), width=3)

    is_ua = spec.get("lang") == "ua"
    if is_ua:
        h1_text = "ЗЙОМКА ТА МОНТАЖ: ОЛЕКСАНДР КОМЛІК"
        raw_sub = spec.get("course_subheader_ua") or spec.get("course_subheader_ru") or spec.get("course_subheader") or "ЕТЮД КІНОКАМЕРИ · ПАЛМ-СПРІНГС, КАЛІФОРНІЯ"
    elif is_ru:
        h1_text = "СЪЁМКА И МОНТАЖ: АЛЕКСАНДР КОМЛИК"
        raw_sub = spec.get("course_subheader_ru") or spec.get("course_subheader") or "ЭТЮД КИНОКАМЕРЫ · ПАЛМ-СПРИНГС, КАЛИФОРНИЯ"
    else:
        h1_text = "FILMED & EDITED BY ALEXANDER KOMLIK"
        raw_sub = spec.get("course_subheader") or "CINEMATOGRAPHY STUDY · PALM SPRINGS, CALIFORNIA"
    h2_text = str(raw_sub).upper()
    max_inner_w = rw - 116
    f_h1_sz = 54
    f_h1 = load_apple_font("hero_title", f_h1_sz, text=h1_text)
    while (draw.textbbox((0, 0), h1_text, font=f_h1)[2] - draw.textbbox((0, 0), h1_text, font=f_h1)[0]) > max_inner_w and f_h1_sz > 32:
        f_h1_sz -= 2
        f_h1 = load_apple_font("hero_title", f_h1_sz, text=h1_text)

    f_h2_sz = 34
    f_h2 = load_apple_font("section_header", f_h2_sz, text=h2_text)
    while (draw.textbbox((0, 0), h2_text, font=f_h2)[2] - draw.textbbox((0, 0), h2_text, font=f_h2)[0]) > max_inner_w and f_h2_sz > 20:
        f_h2_sz -= 1
        f_h2 = load_apple_font("section_header", f_h2_sz, text=h2_text)

    draw.text((rx0 + 56, ry0 + 44 + (54 - f_h1_sz) // 2), h1_text, font=f_h1, fill=crisp_white)
    draw.text((rx0 + 58, ry0 + 118 + (34 - f_h2_sz) // 2), h2_text, font=f_h2, fill=cinema_yellow)

    contact_str = str(spec.get("contact_pill") or "patreon.com/SilentEye   •   @akomlik")
    f_contact = load_apple_font("stamp_mono", 36, text=contact_str)
    cb = draw.textbbox((0, 0), contact_str, font=f_contact)
    px0, py0, px1, py1 = rx0 + 56, ry0 + 178, rx1 - 56, ry0 + 242
    draw.rounded_rectangle([px0, py0, px1, py1], radius=12, fill=(18, 25, 34, 255), outline=vcp_sky, width=2)
    draw.text((px0 + (px1 - px0 - (cb[2] - cb[0])) // 2, py0 + 12), contact_str, font=f_contact, fill=vcp_sky)

    div_y = py1 + 28
    draw.line([(rx0 + 52, div_y), (rx1 - 52, div_y)], fill=(110, 200, 227, 110), width=2)

    cat1 = spec.get("credits_cat_1_ru" if is_ru else "credits_cat_1") or ("КУРС И УПРАЖНЕНИЕ" if is_ru else "COURSE & LESSON")
    cat2 = spec.get("credits_cat_2_ru" if is_ru else "credits_cat_2") or ("КАМЕРА И МУЗЫКА" if is_ru else "CAMERA & MUSIC")
    cat3 = spec.get("credits_cat_3_ru" if is_ru else "credits_cat_3") or ("ЛОКАЦИИ ПАЛМ-СПРИНГС" if is_ru else "FEATURED LANDMARKS")

    f_cat = load_apple_font("section_header", 46, text=cat1 + cat2 + cat3)
    cred = sanitize_and_cap_outro_credits(
        spec,
        is_ru=is_ru,
        max_bullets=MAX_OUTRO_CREDIT_BULLETS,
        max_width_px=rw - 148,
        preferred_font_pt=46,
    )
    f_item = cred["font"]

    cur_y = div_y + 34
    for sec_title, bullets in ((cat1, cred["cast"]), (cat2, cred["tech"]), (cat3, cred["fuel"])):
        if not bullets:
            continue
        draw.text((rx0 + 56, cur_y), sec_title, font=f_cat, fill=cinema_yellow)
        cur_y += 60
        for b_txt in bullets:
            draw.text((rx0 + 72, cur_y), f"• {b_txt}", font=f_item, fill=muted_silver)
            cur_y += 66
        cur_y += 34

    tx0, ty0, tx1, ty1 = 130, 1920, 3690, 2060
    draw.rounded_rectangle([tx0, ty0, tx1, ty1], radius=10, fill=slate_panel)
    draw.line([(tx0 + 8, ty0), (tx1 - 8, ty0)], fill=cinema_yellow, width=3)
    draw.line([(tx0 + 8, ty1), (tx1 - 8, ty1)], fill=cinema_yellow, width=3)

    foot1 = strip_unicode_emojis(
        spec.get("footer_subline_ru" if (is_ru and spec.get("footer_subline_ru")) else "footer_subline")
        or ("ДЕНЬ 1 ИЗ 9: TILT · PUSH-IN · PARALLAX   •   PATREON.COM/SILENTEYE" if is_ru else "DAY 1 OF 9: TILT · PUSH-IN · PARALLAX   •   PATREON.COM/SILENTEYE")
    ).upper()
    foot2 = strip_unicode_emojis(
        str(
            spec.get("footer_line2_ru" if (is_ru and spec.get("footer_line2_ru")) else "footer_line2")
            or ("ПАЛМ-СПРИНГС, КАЛИФОРНИЯ   •   AGVS STUDIO" if is_ru else "PALM SPRINGS, CALIFORNIA   •   AGVS STUDIO")
        )
    ).upper()
    f_strip = load_apple_font("stamp_mono", 36, text=foot1 + foot2)
    fb1 = draw.textbbox((0, 0), foot1, font=f_strip)
    fb2 = draw.textbbox((0, 0), foot2, font=f_strip)
    draw.text((tx0 + (tx1 - tx0 - (fb1[2] - fb1[0])) // 2, ty0 + 24), foot1, font=f_strip, fill=crisp_white)
    draw.text((tx0 + (tx1 - tx0 - (fb2[2] - fb2[0])) // 2, ty0 + 78), foot2, font=f_strip, fill=vcp_sky)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png)
    return out_png


def render_intro_canvas_4k(
    spec: dict[str, Any],
    out_png: Path | None,
    *,
    return_layout_meta: bool = False,
) -> Path | Image.Image | dict[str, Any]:
    """Render the split-stage 4K Opening Postcard Canvas."""
    w, h = 3840, 2160
    canvas = create_warm_parchment_canvas(w, h)

    pw, ph = 1864, 1184
    shadow_card = Image.new("RGBA", (pw, ph), (35, 31, 29, 130))
    shadow_card_rot = shadow_card.rotate(-2.0, resample=Image.Resampling.BICUBIC, expand=True)
    sw, sh = shadow_card_rot.size
    sx = int(2670 - sw / 2 + 18)
    sy = int(1025 - sh / 2 + 24)

    spad = 96
    shadow_patch = Image.new("RGBA", (sw + spad * 2, sh + spad * 2), (0, 0, 0, 0))
    shadow_patch.paste(shadow_card_rot, (spad, spad), shadow_card_rot)
    shadow_patch = shadow_patch.filter(ImageFilter.GaussianBlur(36))
    canvas.alpha_composite(shadow_patch, (max(0, sx - spad), max(0, sy - spad)))

    draw = ImageDraw.Draw(canvas)

    motto_text = sanitize_bookend_display_text(spec.get("studio_motto", "")).upper()
    f_stamp = load_apple_font("stamp_typewriter", 38)

    f_motto_size = 36
    f_motto = load_apple_font("card_subtitle", f_motto_size, text=motto_text)
    dummy_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    bbox = dummy_draw.textbbox((0, 0), motto_text, font=f_motto)
    text_w = bbox[2] - bbox[0]

    max_stamp_w = 1420
    stamp_w = min(max_stamp_w, max(1120, text_w + 80))
    while text_w > (stamp_w - 68) and f_motto_size > 22:
        f_motto_size -= 2
        f_motto = load_apple_font("card_subtitle", f_motto_size, text=motto_text)
        bbox = dummy_draw.textbbox((0, 0), motto_text, font=f_motto)
        text_w = bbox[2] - bbox[0]

    stamp_h = 144
    stamp_img = Image.new("RGBA", (stamp_w, stamp_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(stamp_img)
    sd.rounded_rectangle([2, 2, stamp_w - 3, stamp_h - 3], radius=6, outline=COLOR_POSTMARK_CRIMSON, width=4)
    sd.rounded_rectangle([8, 8, stamp_w - 9, stamp_h - 9], radius=4, outline=COLOR_POSTMARK_CRIMSON, width=2)
    sd.text((28, 18), "AGVS // ANTIGRAVITY VIDEO STUDIO", font=f_stamp, fill=COLOR_POSTMARK_CRIMSON)
    sd.text((30, 78), motto_text, font=f_motto, fill=COLOR_ESPRESSO_INK)

    stamp_rot = stamp_img.rotate(-1.5, resample=Image.Resampling.BICUBIC, expand=True)
    canvas.paste(stamp_rot, (130, 95), stamp_rot)

    place_name = strip_unicode_emojis(spec.get("place_name", "MALLORCA")).upper().replace("➔", "—").replace("→", "—")
    route_sub = strip_unicode_emojis(spec.get("route_subtitle", "BONAIRE -> BAY OF POLLENÇA & ALCÚDIA")).upper()
    f_hero_size = 96
    f_hero = load_apple_font("hero_title", f_hero_size, text=place_name)
    while (draw.textbbox((0, 0), place_name, font=f_hero)[2] - draw.textbbox((0, 0), place_name, font=f_hero)[0]) > 1480 and f_hero_size > 62:
        f_hero_size -= 4
        f_hero = load_apple_font("hero_title", f_hero_size, text=place_name)
    f_sub = load_apple_font("section_header", 34, text=route_sub.replace("➔", "-").replace("→", "-"))

    draw.text((130, 240 + (96 - f_hero_size) // 2), place_name, font=f_hero, fill=COLOR_ESPRESSO_INK)

    norm_sub = route_sub.replace(" ➔ ", " -> ").replace(" → ", " -> ")
    if " -> " in norm_sub:
        legs = [seg.strip() for seg in norm_sub.split(" -> ") if seg.strip()]
        cur_x = 134
        for idx_leg, seg in enumerate(legs):
            b_seg = draw.textbbox((cur_x, 362), seg, font=f_sub)
            draw.text((cur_x, 362), seg, font=f_sub, fill=COLOR_POSTMARK_CRIMSON)
            cur_x = b_seg[2] + 14
            if idx_leg < len(legs) - 1:
                ay = 362 + (b_seg[3] - b_seg[1]) // 2
                draw.line([(cur_x, ay), (cur_x + 22, ay)], fill=COLOR_POSTMARK_CRIMSON, width=4)
                draw.polygon([(cur_x + 18, ay - 6), (cur_x + 28, ay), (cur_x + 18, ay + 6)], fill=COLOR_POSTMARK_CRIMSON)
                cur_x += 42
    else:
        clean_sub = route_sub.replace("➔", "—").replace("→", "—")
        draw.text((134, 362), clean_sub, font=f_sub, fill=COLOR_POSTMARK_CRIMSON)

    map_box_x = 130
    map_box_y = 440
    map_w = 1420
    map_h = 1390

    from agvs_core.telemetry_gpx import (
        is_point_in_home_geofence,
        trim_gpx_privacy_endpoints,
        was_home_start_masked,
    )

    gpx_path = spec.get("gpx_file")
    pts = parse_gpx_points(gpx_path) if gpx_path else []
    if not pts and isinstance(spec.get("waypoints"), list):
        pts = [
            (float(wp[0]), float(wp[1]), float(wp[2]) if len(wp) > 2 else 0.0)
            for wp in spec["waypoints"]
            if isinstance(wp, (list, tuple)) and len(wp) >= 2
        ]
    s_lat = spec.get("start_lat")
    s_lon = spec.get("start_lon")
    s_latlon = (float(s_lat), float(s_lon)) if (s_lat is not None and s_lon is not None) else None
    t_lat = spec.get("turnaround_lat")
    t_lon = spec.get("turnaround_lon")
    t_latlon = (float(t_lat), float(t_lon)) if (t_lat is not None and t_lon is not None) else None

    home_start_masked = was_home_start_masked(pts) or (
        s_latlon is not None and is_point_in_home_geofence(s_latlon[0], s_latlon[1])
    )
    if pts:
        trimmed_pts = trim_gpx_privacy_endpoints(pts, scrub_interior=True)
        if len(trimmed_pts) >= 2:
            pts = trimmed_pts
    if s_latlon is not None and is_point_in_home_geofence(s_latlon[0], s_latlon[1]):
        s_latlon = (float(pts[0][0]), float(pts[0][1])) if pts else None
    if t_latlon is not None and is_point_in_home_geofence(t_latlon[0], t_latlon[1]):
        t_latlon = None
    if not pts and s_latlon is None and t_latlon is None:
        loc_hint = f"{spec.get('place_name', '')} {spec.get('route_subtitle', '')} {spec.get('short_title', '')}".upper()
        if any(k in loc_hint for k in ("PALM SPRINGS", "ПАЛМ-СПРИНГС", "COACHELLA", "CV LINK", "LAS PALMAS")):
            s_latlon = (33.8294, -116.5468)
            t_latlon = (33.8211, -116.5492)
        elif any(k in loc_hint for k in ("SAN JOSE", "САН-ХОСЕ", "BAY AREA", "SANTA CRUZ")):
            s_latlon = (37.3382, -121.8863)
            t_latlon = (37.2358, -121.9624)
        elif any(k in loc_hint for k in ("CALIFORNIA", "КАЛИФОРНИЯ")):
            s_latlon = (36.7783, -119.4179)
            t_latlon = (34.0522, -118.2437)
    use_farthest = bool(spec.get("elevation_ft", 1000) < 1000)
    custom_cache_dir = Path(spec["map_cache_dir"]) if spec.get("map_cache_dir") else None
    allow_net = bool(spec.get("allow_network_fetch", True))
    basemap_img, projected_pts, start_px, summit_px = fetch_and_render_vintage_basemap(
        pts,
        map_w,
        map_h,
        target_latlon=t_latlon,
        use_farthest=use_farthest,
        start_latlon=s_latlon,
        cache_dir=custom_cache_dir,
        allow_network_fetch=allow_net,
    )

    b_draw = ImageDraw.Draw(basemap_img)
    if len(projected_pts) >= 2:
        b_draw.line(projected_pts, fill=(252, 249, 242, 240), width=12, joint="curve")
        b_draw.line(projected_pts, fill=COLOR_POSTMARK_CRIMSON, width=6, joint="curve")

    pill_inset = 44  # Generous inset inside 15px double cartographic neatline
    spx, spy = int(start_px[0]), int(start_px[1])
    b_draw.ellipse([spx - 20, spy - 20, spx + 20, spy + 20], fill=COLOR_FOREST_GREEN, outline=(252, 249, 242, 255), width=4)
    b_draw.ellipse([spx - 7, spy - 7, spx + 7, spy + 7], fill=(252, 249, 242, 255))
    if home_start_masked:
        st_label = "СТАРТ: ЗАПАДНЫЙ САН-ХОСЕ" if spec.get("lang") == "ru" else "START: WEST SAN JOSE"
    else:
        st_label = spec.get("start_label_ru", "СТАРТ: БОНАЙРЕ") if spec.get("lang") == "ru" else spec.get("start_label", "START: BONAIRE")
    st_label = strip_unicode_emojis(st_label)
    pill_fs = 46
    f_pill = load_apple_font("section_header", pill_fs, text=st_label)
    s_bbox = b_draw.textbbox((0, 0), st_label, font=f_pill)
    while (s_bbox[2] - s_bbox[0] + 36) > (map_w - pill_inset * 2) and pill_fs > 26:
        pill_fs -= 2
        f_pill = load_apple_font("section_header", pill_fs, text=st_label)
        s_bbox = b_draw.textbbox((0, 0), st_label, font=f_pill)
    sw_p = s_bbox[2] - s_bbox[0] + 36
    sh_p = s_bbox[3] - s_bbox[1] + 24
    slx = max(pill_inset, min(map_w - sw_p - pill_inset, spx - sw_p // 2))
    pref_sly_above = spy - 34 - sh_p
    sly = pref_sly_above if pref_sly_above >= pill_inset else min(map_h - sh_p - pill_inset, spy + 34)
    if slx + sw_p > (map_w - 140) and sly < 148:
        slx = max(pill_inset, min(slx, map_w - 146 - sw_p))
    b_draw.rounded_rectangle([slx, sly, slx + sw_p, sly + sh_p], radius=12, fill=COLOR_POLAROID_PAPER, outline=COLOR_POSTMARK_CRIMSON, width=3)
    b_draw.text((slx + 18 - s_bbox[0], sly + 12 - s_bbox[1]), st_label, font=f_pill, fill=COLOR_ESPRESSO_INK)

    sum_px = int(summit_px[0]), int(summit_px[1])
    b_draw.ellipse([sum_px[0] - 20, sum_px[1] - 20, sum_px[0] + 20, sum_px[1] + 20], fill=COLOR_POSTMARK_CRIMSON, outline=(252, 249, 242, 255), width=4)
    b_draw.ellipse([sum_px[0] - 7, sum_px[1] - 7, sum_px[0] + 7, sum_px[1] + 7], fill=(252, 249, 242, 255))
    sum_label = spec.get("turnaround_label_ru", "РАЗВОРОТ") if spec.get("lang") == "ru" else spec.get("turnaround_label", "TURNAROUND")
    sum_label = sanitize_bookend_display_text(sum_label) or ("РАЗВОРОТ" if spec.get("lang") == "ru" else "TURNAROUND")
    sum_fs = 46
    f_pill_sum = load_apple_font("section_header", sum_fs, text=sum_label)
    sm_bbox = b_draw.textbbox((0, 0), sum_label, font=f_pill_sum)
    while (sm_bbox[2] - sm_bbox[0] + 36) > (map_w - pill_inset * 2) and sum_fs > 26:
        sum_fs -= 2
        f_pill_sum = load_apple_font("section_header", sum_fs, text=sum_label)
        sm_bbox = b_draw.textbbox((0, 0), sum_label, font=f_pill_sum)
    smw = sm_bbox[2] - sm_bbox[0] + 36
    smh = sm_bbox[3] - sm_bbox[1] + 24
    smlx = max(pill_inset, min(map_w - smw - pill_inset, sum_px[0] - smw // 2))
    place_above = (sum_px[1] + 34 + smh > map_h - pill_inset) or (sum_px[1] > int(map_h * 0.68))
    smly = (sum_px[1] - 34 - smh) if place_above else (sum_px[1] + 34)
    smly = max(pill_inset, min(map_h - smh - pill_inset, smly))
    # Avoid colliding with START pill when start & turnaround pins sit nearby
    if not (smlx + smw + 8 < slx or slx + sw_p + 8 < smlx or smly + smh + 8 < sly or sly + sh_p + 8 < smly):
        alt_smly = (sum_px[1] + 34) if place_above else (sum_px[1] - 34 - smh)
        if pill_inset <= alt_smly <= (map_h - smh - pill_inset):
            smly = alt_smly
    if smlx + smw > (map_w - 140) and smly < 148:
        smlx = max(pill_inset, min(smlx, map_w - 146 - smw))
    b_draw.rounded_rectangle([smlx, smly, smlx + smw, smly + smh], radius=12, fill=COLOR_POLAROID_PAPER, outline=COLOR_POSTMARK_CRIMSON, width=3)
    b_draw.text((smlx + 18 - sm_bbox[0], smly + 12 - sm_bbox[1]), sum_label, font=f_pill_sum, fill=COLOR_ESPRESSO_INK)

    draw_compass_rose(b_draw, cx=map_w - 75, cy=85, r=42)
    draw_cartographic_neatline(b_draw, map_w, map_h)

    map_shadow = Image.new("RGBA", (map_w + 32, map_h + 32), (0, 0, 0, 0))
    ms_draw = ImageDraw.Draw(map_shadow)
    ms_draw.rectangle([16, 16, map_w + 16, map_h + 16], fill=(35, 31, 29, 90))
    map_shadow = map_shadow.filter(ImageFilter.GaussianBlur(16))
    canvas.paste(map_shadow, (map_box_x - 8, map_box_y - 8), map_shadow)
    canvas.paste(basemap_img, (map_box_x, map_box_y))

    tx0, ty0 = 130, 1920
    tx1, ty1 = 3690, 2060
    draw.rectangle([tx0, ty0, tx1, ty1], fill=COLOR_TICKET_BG)
    draw.line([(tx0, ty0), (tx1, ty0)], fill=COLOR_UMBER_INK, width=3)
    draw.line([(tx0, ty1), (tx1, ty1)], fill=COLOR_UMBER_INK, width=3)

    show_stats = bool(spec.get("show_workout_stats", True))
    custom_ticket = spec.get("ticket_line_ru" if spec.get("lang") == "ru" else ("ticket_line_es" if spec.get("lang") == "es" else "ticket_line"))
    if custom_ticket:
        ticket_str = round_inline_decimal_speeds(strip_unicode_emojis(str(custom_ticket))).upper()
    elif spec.get("lang") == "ru":
        dist_km = round(float(spec.get("distance_mi", 32.6)) * 1.60934, 1)
        ele_m = int(round(float(spec.get("elevation_ft", 640)) * 0.3048))
        base_ru = f"ДАТА: {spec.get('date_str', '2026-11-10')}     •     {sanitize_bookend_display_text(spec.get('short_title', 'МАЙОРКА: ЗАЕЗД И ВОСПОМИНАНИЯ'))}"
        ticket_str = f"{base_ru}     •     {dist_km} КМ  |  {ele_m} М ПОДЪЕМ" if show_stats else base_ru
    elif spec.get("lang") == "es":
        dist_km = round(float(spec.get("distance_mi", 32.6)) * 1.60934, 1)
        ele_m = int(round(float(spec.get("elevation_ft", 640)) * 0.3048))
        base_es = f"FECHA: {spec.get('date_str', '2026-11-10')}     •     {sanitize_bookend_display_text(spec.get('short_title', 'MALLORCA: RUTA Y RECUERDOS'))}"
        ticket_str = f"{base_es}     •     {dist_km} KM  |  {ele_m} M DESNIVEL" if show_stats else base_es
    else:
        dist_val = f"{float(spec.get('distance_mi', 32.6)):.1f}"
        ele_val = f"{int(spec.get('elevation_ft', 640)):,}"
        base_en = f"DATE: {spec.get('date_str', '2026-11-10')}     •     {sanitize_bookend_display_text(spec.get('short_title', 'MALLORCA RIDE & MEMORIES'))}"
        ticket_str = f"{base_en}     •     {dist_val} MI  |  {ele_val} FT CLIMBING" if show_stats else base_en

    f_ticket = load_apple_font("stamp_typewriter", 46, text=ticket_str)
    t_bbox = draw.textbbox((0, 0), ticket_str, font=f_ticket)
    tw = t_bbox[2] - t_bbox[0]
    tx_pos = tx0 + (tx1 - tx0 - tw) // 2
    ty_pos = ty0 + (ty1 - ty0 - (t_bbox[3] - t_bbox[1])) // 2 - 2
    draw.text((tx_pos, ty_pos), ticket_str, font=f_ticket, fill=COLOR_ESPRESSO_INK)

    if out_png is not None:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_png, "PNG", compress_level=1)
    if return_layout_meta:
        return {
            "out_png": out_png,
            "canvas": canvas if out_png is None else None,
            "map_box": (map_box_x, map_box_y, map_box_x + map_w, map_box_y + map_h),
            "map_w": map_w,
            "map_h": map_h,
            "pill_inset_px": pill_inset,
            "start_px": (spx, spy),
            "summit_px": sum_px,
            "start_pill_box": (slx, sly, slx + sw_p, sly + sh_p),
            "summit_pill_box": (smlx, smly, smlx + smw, smly + smh),
            "start_label_rendered": st_label,
            "ticket_line_rendered": ticket_str,
            "home_start_masked": home_start_masked,
            "plotted_points_count": len(pts),
        }
    return out_png if out_png is not None else canvas


def render_outro_canvas_4k(
    spec: dict[str, Any],
    out_png: Path | None,
    *,
    return_layout_meta: bool = False,
) -> Path | Image.Image | dict[str, Any]:
    """Render the 4K Closing Bookend Canvas with Warm Mediterranean Parchment and `<= 6` single-line `44–50pt` mobile credits."""
    w, h = 3840, 2160
    canvas = create_warm_parchment_canvas(w, h)

    pw, ph = 1664, 1072
    shadow_card = Image.new("RGBA", (pw, ph), (35, 31, 29, 130))
    shadow_card_rot = shadow_card.rotate(1.5, resample=Image.Resampling.BICUBIC, expand=True)
    sw, sh = shadow_card_rot.size
    sx = int(1075 - sw / 2 + 18)
    sy = int(1030 - sh / 2 + 24)

    spad = 96
    shadow_patch = Image.new("RGBA", (sw + spad * 2, sh + spad * 2), (0, 0, 0, 0))
    shadow_patch.paste(shadow_card_rot, (spad, spad), shadow_card_rot)
    shadow_patch = shadow_patch.filter(ImageFilter.GaussianBlur(36))
    canvas.alpha_composite(shadow_patch, (max(0, sx - spad), max(0, sy - spad)))

    draw = ImageDraw.Draw(canvas)

    rx0, ry0 = 2120, 180
    rw, rh = 1570, 1660
    rx1, ry1 = rx0 + rw, ry0 + rh

    draw.rounded_rectangle([rx0, ry0, rx1, ry1], radius=14, fill=COLOR_POLAROID_PAPER, outline=COLOR_POLAROID_BORDER, width=2)

    is_ru = spec.get("lang") == "ru"
    is_es = spec.get("lang") == "es"
    custom_h1 = spec.get(
        "created_by_ru"
        if (is_ru and spec.get("created_by_ru"))
        else ("created_by_es" if (is_es and spec.get("created_by_es")) else "created_by")
    )
    h1_text = (
        strip_unicode_emojis(str(custom_h1)).upper()
        if custom_h1
        else (
            "СОЗДАТЕЛЬ: АЛЕКСАНДР КОМЛИК"
            if is_ru
            else ("CREADO POR ALEXANDER KOMLIK" if is_es else "CREATED BY ALEXANDER KOMLIK")
        )
    )
    h2_text = (
        "ПРОИЗВОДСТВО ANTIGRAVITY VIDEO STUDIO"
        if is_ru
        else ("UNA PRODUCCIÓN DE ANTIGRAVITY VIDEO STUDIO" if is_es else "AN ANTIGRAVITY VIDEO STUDIO PRODUCTION")
    )
    f_h1_sz = 62
    f_h1 = load_apple_font("hero_title", f_h1_sz, text=h1_text)
    max_h1_w = rw - 116
    while (draw.textbbox((0, 0), h1_text, font=f_h1)[2] - draw.textbbox((0, 0), h1_text, font=f_h1)[0]) > max_h1_w and f_h1_sz > 34:
        f_h1_sz -= 2
        f_h1 = load_apple_font("hero_title", f_h1_sz, text=h1_text)
    f_h2 = load_apple_font("section_header", 36, text=h2_text)
    draw.text((rx0 + 56, ry0 + 44 + (62 - f_h1_sz) // 2), h1_text, font=f_h1, fill=COLOR_ESPRESSO_INK)
    draw.text((rx0 + 58, ry0 + 124), h2_text, font=f_h2, fill=COLOR_POSTMARK_CRIMSON)

    f_contact = load_apple_font("stamp_mono", 38)
    contact_str = "@akomlik   •   github.com/akomlik/antigravity-video-studio"
    cb = draw.textbbox((0, 0), contact_str, font=f_contact)
    cw = cb[2] - cb[0]
    px0 = rx0 + 56
    py0 = ry0 + 184
    px1 = rx1 - 56
    py1 = py0 + 64
    draw.rounded_rectangle([px0, py0, px1, py1], radius=12, fill=COLOR_TICKET_BG, outline=COLOR_UMBER_INK, width=2)
    draw.text((px0 + (px1 - px0 - cw) // 2, py0 + 12), contact_str, font=f_contact, fill=COLOR_ESPRESSO_INK)

    div_y = py1 + 28
    draw.line([(rx0 + 48, div_y), (rx1 - 48, div_y)], fill=COLOR_UMBER_INK, width=3)
    dcx = (rx0 + rx1) // 2
    draw.polygon([(dcx, div_y - 8), (dcx + 8, div_y), (dcx, div_y + 8), (dcx - 8, div_y)], fill=COLOR_POSTMARK_CRIMSON)

    custom_cat1 = spec.get("credits_cat_1_ru" if (is_ru and spec.get("credits_cat_1_ru")) else ("credits_cat_1_es" if (is_es and spec.get("credits_cat_1_es")) else "credits_cat_1"))
    custom_cat2 = spec.get("credits_cat_2_ru" if (is_ru and spec.get("credits_cat_2_ru")) else ("credits_cat_2_es" if (is_es and spec.get("credits_cat_2_es")) else "credits_cat_2"))
    custom_cat3 = spec.get("credits_cat_3_ru" if (is_ru and spec.get("credits_cat_3_ru")) else ("credits_cat_3_es" if (is_es and spec.get("credits_cat_3_es")) else "credits_cat_3"))
    cast_title = strip_unicode_emojis(str(custom_cat1)).upper() if custom_cat1 else ("АКТЕРЫ И ВДОХНОВЕНИЕ" if is_ru else ("PROTAGONISTAS Y FAMILIA" if is_es else "THE PELOTON & CAST"))
    steed_title = strip_unicode_emojis(str(custom_cat2)).upper() if custom_cat2 else ("ТЕХНИКА И ТЕЛЕМЕТРИЯ" if is_ru else ("EQUIPO Y MEMORIAS" if is_es else "MACHINERY & TELEMETRY"))
    fuel_title = strip_unicode_emojis(str(custom_cat3)).upper() if custom_cat3 else ("ПИТАНИЕ И ЭНЕРГИЯ" if is_ru else ("MESA Y GASTRONOMÍA" if is_es else "FUEL & CATERING"))

    f_cat = load_apple_font("section_header", 50, text=cast_title + steed_title + fuel_title)
    cred = sanitize_and_cap_outro_credits(
        spec,
        is_ru=is_ru,
        is_es=is_es,
        max_bullets=MAX_OUTRO_CREDIT_BULLETS,
        max_width_px=rw - 152,
        preferred_font_pt=48,
    )
    f_item = cred["font"]

    bullet_boxes: list[tuple[int, int, int, int]] = []
    cur_y = div_y + 38
    for sec_title, sec_bullets in (
        (cast_title, cred["cast"]),
        (steed_title, cred["tech"]),
        (fuel_title, cred["fuel"]),
    ):
        if not sec_bullets:
            continue
        draw.text((rx0 + 56, cur_y), sec_title, font=f_cat, fill=COLOR_POSTMARK_CRIMSON)
        cur_y += 64
        for b_txt in sec_bullets:
            line_str = f"• {b_txt}"
            bb = draw.textbbox((rx0 + 76, cur_y), line_str, font=f_item)
            draw.text((rx0 + 76, cur_y), line_str, font=f_item, fill=COLOR_ESPRESSO_INK)
            bullet_boxes.append((int(bb[0]), int(bb[1]), int(bb[2]), int(bb[3])))
            cur_y += 68
        cur_y += 40

    tx0, ty0 = 130, 1920
    tx1, ty1 = 3690, 2060
    draw.rectangle([tx0, ty0, tx1, ty1], fill=COLOR_TICKET_BG)
    draw.line([(tx0, ty0), (tx1, ty0)], fill=COLOR_UMBER_INK, width=3)
    draw.line([(tx0, ty1), (tx1, ty1)], fill=COLOR_UMBER_INK, width=3)

    custom_foot = spec.get(
        "footer_subline_ru" if (is_ru and spec.get("footer_subline_ru")) else ("footer_subline_es" if (is_es and spec.get("footer_subline_es")) else "footer_subline")
    )
    foot_line1 = (
        strip_unicode_emojis(custom_foot).replace("➔", "—").replace("→", "—").upper()
        if custom_foot
        else (OUTRO_CREDITS_SUBLINE_RU if is_ru else OUTRO_CREDITS_SUBLINE_EN)
    )
    repo_url = spec.get("github_repo", "github.com/akomlik/antigravity-video-studio")
    foot_line2 = (
        f"СТУДИЙНЫЙ ДВИЖОК AGVS   •   {repo_url.upper()}"
        if is_ru
        else (f"MOTOR DE ESTUDIO AGVS   •   {repo_url.upper()}" if is_es else f"AGVS STUDIO ENGINE   •   {repo_url.upper()}")
    )

    f_strip = load_apple_font("stamp_mono", 40, text=foot_line1 + foot_line2)
    fb1 = draw.textbbox((0, 0), foot_line1, font=f_strip)
    tw1 = fb1[2] - fb1[0]
    draw.text((tx0 + (tx1 - tx0 - tw1) // 2, ty0 + 26), foot_line1, font=f_strip, fill=COLOR_ESPRESSO_INK)

    fb2 = draw.textbbox((0, 0), foot_line2, font=f_strip)
    tw2 = fb2[2] - fb2[0]
    draw.text((tx0 + (tx1 - tx0 - tw2) // 2, ty0 + 78), foot_line2, font=f_strip, fill=COLOR_POSTMARK_CRIMSON)

    if out_png is not None:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_png, "PNG", compress_level=1)
    if return_layout_meta:
        return {
            "out_png": out_png,
            "bullets": cred["all_bullets"],
            "total_bullets": cred["total_bullets"],
            "font_pt": cred["font_pt"],
            "cast": cred["cast"],
            "tech": cred["tech"],
            "fuel": cred["fuel"],
            "bullet_boxes": bullet_boxes,
            "receipt_box": (rx0, ry0, rx1, ry1),
        }
    return out_png if out_png is not None else canvas


def render_polaroid_border_png(
    width: int,
    height: int,
    video_w: int,
    video_h: int,
    margin_top: int = 32,
    margin_side: int = 32,
    margin_bottom: int = 140,
    script_text: str | None = None,
    out_png: Path | None = None,
    postmark_line1: str = "AGVS STUDIO",
    postmark_line2: str = "AGVS '26",
) -> Path | None:
    """Create a warm Polaroid paper frame with transparent center for video."""
    img = Image.new("RGBA", (width, height), COLOR_POLAROID_PAPER)
    d = ImageDraw.Draw(img)
    scale = min(1.0, width / 1664.0)
    border_w = max(1, int(round(2 * scale)))
    d.rectangle([0, 0, width - 1, height - 1], outline=COLOR_POLAROID_BORDER, width=border_w)
    d.rectangle([margin_side, margin_top, margin_side + video_w, margin_top + video_h], fill=(0, 0, 0, 0))

    if script_text:
        clean_script = strip_unicode_emojis(script_text)
        script_pt = max(12, int(round(52 * scale)))
        f_script = load_apple_font("postcard_script", script_pt, text=clean_script)
        bbox = d.textbbox((0, 0), clean_script, font=f_script)
        th = bbox[3] - bbox[1]
        tx = margin_side + max(8, int(round(40 * scale)))
        ty = height - margin_bottom + (margin_bottom - th) // 2 - max(1, int(round(6 * scale)))
        d.text((tx, ty), clean_script, font=f_script, fill=COLOR_ESPRESSO_INK)

    if scale >= 0.65:
        cx = width - margin_side - 84
        cy = height - margin_bottom // 2
        draw_postmark_watermark(d, cx, cy, line1=postmark_line1, line2=postmark_line2)

    if out_png:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_png, "PNG", compress_level=1)
    return out_png


def _probe_video_duration_s(clip_path: Path) -> float:
    """Probe real video stream duration in seconds (returns 0.0 on failure)."""
    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    try:
        res = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=duration:format=duration",
                "-of",
                "json",
                str(clip_path),
            ],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if res.returncode != 0:
            return 0.0
        payload = json.loads(res.stdout or "{}")
        for stream in payload.get("streams") or []:
            d = stream.get("duration")
            if d not in (None, "", "N/A"):
                val = float(d)
                if val > 0:
                    return val
        fmt_d = (payload.get("format") or {}).get("duration")
        if fmt_d not in (None, "", "N/A"):
            val = float(fmt_d)
            if val > 0:
                return val
    except Exception:
        return 0.0
    return 0.0


def measure_bookend_polaroid_motion(
    mp4_path: Path,
    *,
    kind: str = "intro",
    sample_times_s: tuple[float, float] | None = None,
) -> float:
    """
    Measure frame-to-frame RGB pixel difference (`mean |frame_b - frame_a|`) inside the bookend's
    Polaroid video window across two timestamps, verifying live moving video (NEVER a frozen still!).
    """
    mp4_path = Path(mp4_path)
    if not mp4_path.exists():
        raise FileNotFoundError(f"Bookend MP4 not found: {mp4_path}")

    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    dur = _probe_video_duration_s(mp4_path)
    if sample_times_s is None:
        t0 = min(0.20, max(0.03, dur * 0.12)) if dur > 0 else 0.15
        t1 = min(max(t0 + 0.18, dur * 0.72), max(t0 + 0.18, dur - 0.12)) if dur > 0 else 1.25
    else:
        t0, t1 = float(sample_times_s[0]), float(sample_times_s[1])

    # 4K interior Polaroid window coordinates (inset well inside tilted white Polaroid frame)
    if str(kind).lower() == "outro":
        ref_box = (360, 630, 1790, 1400)
    else:
        ref_box = (1860, 570, 3470, 1450)

    with tempfile.TemporaryDirectory(prefix="agvs_bookend_motion_") as td:
        td_path = Path(td)
        dt = max(0.05, t1 - t0)
        pattern = str(td_path / "f_%02d.bmp")
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-ss",
                f"{max(0.0, t0):.3f}",
                "-t",
                f"{dt + 0.08:.3f}",
                "-i",
                str(mp4_path),
                "-vf",
                f"select='eq(n\\,0)+gte(t\\,{dt - 0.015:.3f})'",
                "-fps_mode",
                "vfr",
                "-frames:v",
                "2",
                pattern,
                "-loglevel",
                "error",
            ],
            check=True,
        )
        frames = sorted(td_path.glob("f_*.bmp"))
        if len(frames) < 2:
            f0 = td_path / "f_01.bmp"
            f1 = td_path / "f_02.bmp"
            for ts, dst in ((t0, f0), (t1, f1)):
                subprocess.run(
                    [ffmpeg_bin, "-y", "-ss", f"{max(0.0, ts):.3f}", "-i", str(mp4_path), "-frames:v", "1", str(dst), "-loglevel", "error"],
                    check=True,
                )
            frames = [f0, f1]
        with Image.open(frames[0]) as im0, Image.open(frames[-1]) as im1:
            rgb0 = im0.convert("RGB")
            rgb1 = im1.convert("RGB")
            fw, fh = rgb0.size
            sx, sy = fw / 3840.0, fh / 2160.0
            crop_box = (
                max(0, int(round(ref_box[0] * sx))),
                max(0, int(round(ref_box[1] * sy))),
                min(fw, max(1, int(round(ref_box[2] * sx)))),
                min(fh, max(1, int(round(ref_box[3] * sy)))),
            )
            diff = ImageChops.difference(rgb0.crop(crop_box), rgb1.crop(crop_box))
            means = ImageStat.Stat(diff).mean
            return round(float(sum(means) / max(1, len(means))), 4)


def _composite_bookend_mp4(
    canvas_png: Path,
    clip_path: Path,
    out_mp4: Path,
    *,
    duration_s: float,
    clip_start_s: float,
    vw: int,
    vh: int,
    center_xy: tuple[int, int],
    tilt_deg: float,
    border_stem: str,
    script_en: str,
    script_ru: str,
    postmark_line1: str = "AGVS STUDIO",
    postmark_line2: str = "AGVS '26",
    clip_rotation_deg: float = 0.0,
) -> Path:
    static_exts = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".bmp", ".tif", ".tiff"}
    if Path(clip_path).suffix.lower() in static_exts:
        raise ValueError(
            f"Bookend Polaroid window requires a live moving video clip, got static image: {clip_path}"
        )

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"

    with Image.open(canvas_png) as c_im:
        canvas_w, canvas_h = c_im.size
    sx = canvas_w / 3840.0
    sy = canvas_h / 2160.0
    if canvas_w == 3840 and canvas_h == 2160:
        eff_vw, eff_vh = vw, vh
        margin_top, margin_side, margin_bottom = 32, 32, 140
        eff_cx, eff_cy = center_xy
    else:
        eff_vw = max(32, int(round(vw * sx)) & ~1)
        eff_vh = max(24, int(round(vh * sy)) & ~1)
        margin_top = max(4, int(round(32 * sy)))
        margin_side = max(4, int(round(32 * sx)))
        margin_bottom = max(16, int(round(140 * sy)))
        eff_cx = int(round(center_xy[0] * sx))
        eff_cy = int(round(center_xy[1] * sy))

    pw = eff_vw + margin_side * 2
    ph = eff_vh + margin_top + margin_bottom

    is_ru = "_RU" in out_mp4.name or "_ru" in out_mp4.name
    border_png = out_mp4.parent / (f"{border_stem}_ru.png" if is_ru else f"{border_stem}.png")
    script_txt = script_ru if is_ru else script_en
    render_polaroid_border_png(
        width=pw,
        height=ph,
        video_w=eff_vw,
        video_h=eff_vh,
        margin_top=margin_top,
        margin_side=margin_side,
        margin_bottom=margin_bottom,
        script_text=script_txt,
        out_png=border_png,
        postmark_line1=postmark_line1,
        postmark_line2=postmark_line2,
    )

    pos_x = int(eff_cx - pw / 2)
    pos_y = int(eff_cy - ph / 2)

    # Ensure Polaroid video never hits clip EOF early (which caused FFmpeg overlay eof_action=repeat freezes!)
    eff_dur = max(0.2, float(duration_s))
    clip_dur = _probe_video_duration_s(clip_path)
    eff_start = max(0.0, float(clip_start_s or 0.0))
    loop_clip = False
    if clip_dur > 0.0:
        if clip_dur >= eff_dur + 0.08:
            if eff_start + eff_dur > clip_dur - 0.05:
                eff_start = max(0.0, clip_dur - eff_dur - 0.05)
        else:
            eff_start = 0.0
            loop_clip = True

    pre_ss = 0.0 if loop_clip else max(0.0, eff_start - 2.0)
    post_ss = 0.0 if loop_clip else max(0.0, eff_start - pre_ss)

    rot_norm = float(clip_rotation_deg or 0.0) % 360.0
    rot_filter = "hflip,vflip," if abs(rot_norm - 180.0) < 1.0 else (
        f"rotate={rot_norm}*PI/180:fillcolor=black," if abs(rot_norm) > 0.05 and abs(rot_norm - 360.0) > 0.05 else ""
    )
    filtergraph = (
        f"[1:v]trim=start={post_ss:.3f}:duration={eff_dur:.3f},setpts=PTS-STARTPTS,fps=30,"
        f"{rot_filter}scale={eff_vw}:{eff_vh}:force_original_aspect_ratio=increase,crop={eff_vw}:{eff_vh},"
        f"pad={pw}:{ph}:{margin_side}:{margin_top}:color=0x00000000[v_padded];"
        f"[v_padded][2:v]overlay=0:0:shortest=1:format=auto[card];"
        f"[card]rotate={tilt_deg}*PI/180:c=none:ow=rotw({tilt_deg}*PI/180):oh=roth({tilt_deg}*PI/180):bilinear=1[card_rot];"
        f"[0:v][card_rot]overlay={pos_x}:{pos_y}:shortest=1:format=auto[v_out];"
        f"anullsrc=r=48000:cl=stereo:d={eff_dur:.3f}[a_out]"
    )

    clip_in_args = (
        ["-fflags", "+genpts", "-stream_loop", "-1", "-t", f"{eff_dur + 0.25:.3f}", "-i", str(clip_path)]
        if loop_clip
        else ["-ss", f"{pre_ss:.3f}", "-t", f"{post_ss + eff_dur + 0.35:.3f}", "-i", str(clip_path)]
    )
    base_inputs = [
        ffmpeg_bin,
        "-y",
        "-framerate",
        "30",
        "-loop",
        "1",
        "-t",
        f"{eff_dur:.3f}",
        "-i",
        str(canvas_png),
        *clip_in_args,
        "-framerate",
        "30",
        "-loop",
        "1",
        "-t",
        f"{eff_dur:.3f}",
        "-i",
        str(border_png),
        "-filter_complex",
        filtergraph,
        "-map",
        "[v_out]",
        "-map",
        "[a_out]",
        "-r",
        "30",
    ]
    use_vt = canvas_w >= 1280
    if use_vt:
        cmd = [*base_inputs, "-c:v", "h264_videotoolbox", "-b:v", "38M", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(out_mp4)]
        res = subprocess.run(cmd, capture_output=True, text=True)
    else:
        res = subprocess.CompletedProcess(args=[], returncode=1)
    if res.returncode != 0:
        cmd_fallback = [*base_inputs, "-c:v", "libx264", "-preset", "ultrafast" if not use_vt else "fast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(out_mp4)]
        res = subprocess.run(cmd_fallback, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg bookend compositing failed: {res.stderr[-400:]}")
    return out_mp4


def composite_intro_bookend_mp4(
    canvas_png: Path,
    first_clip_path: Path,
    out_mp4: Path,
    duration_s: float = 3.5,
    clip_start_s: float = 0.0,
    spec: dict[str, Any] | None = None,
) -> Path:
    s = spec or {}
    pm1, pm2 = infer_postmark_stamp(s)
    is_course = str(s.get("style", "")).lower() == "course"
    default_en = "Old Las Palmas · Palm Springs, CA" if is_course else '"Wish you were here! — AGVS"'
    default_ru = "Old Las Palmas · Палм-Спрингс" if is_course else "«Жаль, что вас здесь нет! — AGVS»"
    s_is_ru = str(s.get("lang", "")).lower() == "ru"
    eff_intro_en = str(s.get("intro_caption_ru") or s.get("intro_caption") or default_ru) if s_is_ru else str(s.get("intro_caption") or default_en)
    return _composite_bookend_mp4(
        canvas_png=canvas_png,
        clip_path=first_clip_path,
        out_mp4=out_mp4,
        duration_s=duration_s,
        clip_start_s=float(s.get("intro_clip_start_s", clip_start_s)),
        vw=1800,
        vh=1012,
        center_xy=(2670, 1025),
        tilt_deg=-2.0,
        border_stem="polaroid_intro_border",
        script_en=eff_intro_en,
        script_ru=str(s.get("intro_caption_ru") or default_ru),
        postmark_line1=pm1,
        postmark_line2=pm2,
        clip_rotation_deg=float(s.get("intro_clip_rotation_deg", 0.0) or 0.0),
    )


def composite_outro_bookend_mp4(
    canvas_png: Path,
    last_clip_path: Path,
    out_mp4: Path,
    duration_s: float = DEFAULT_OUTRO_DURATION_S,
    clip_start_s: float = 0.0,
    spec: dict[str, Any] | None = None,
) -> Path:
    s = spec or {}
    pm1, pm2 = infer_postmark_stamp(s)
    is_course = str(s.get("style", "")).lower() == "course"
    default_en = "Day 1 of 9 — Tilt · Push-In · Parallax" if is_course else '"Another day in paradise — AGVS"'
    default_ru = "День 1 из 9 — Tilt · Push-In · Parallax" if is_course else "«Еще один день в раю — AGVS»"
    s_is_ru = str(s.get("lang", "")).lower() == "ru"
    eff_outro_en = str(s.get("outro_caption_ru") or s.get("outro_caption") or default_ru) if s_is_ru else str(s.get("outro_caption") or default_en)
    return _composite_bookend_mp4(
        canvas_png=canvas_png,
        clip_path=last_clip_path,
        out_mp4=out_mp4,
        duration_s=duration_s,
        clip_start_s=float(s.get("outro_clip_start_s", clip_start_s)),
        vw=1600,
        vh=900,
        center_xy=(1075, 920) if is_course else (1075, 1030),
        tilt_deg=1.5,
        border_stem="polaroid_outro_border",
        script_en=eff_outro_en,
        script_ru=str(s.get("outro_caption_ru") or default_ru),
        postmark_line1=pm1,
        postmark_line2=pm2,
        clip_rotation_deg=float(s.get("outro_clip_rotation_deg", 0.0) or 0.0),
    )


def _select_bookend_video_clips(
    project_dir: Path,
    raw_dir: Path,
    spec: dict[str, Any],
    first_clip: Path | None = None,
    last_clip: Path | None = None,
) -> tuple[Path, Path]:
    video_exts = (".mov", ".mp4", ".m4v")

    def resolve_cand(name_or_path: str | Path | None) -> Path | None:
        if not name_or_path:
            return None
        p = Path(name_or_path)
        if p.is_absolute() and p.exists() and p.suffix.lower() in video_exts:
            return p
        for base in (raw_dir, project_dir):
            cand = base / p.name
            if cand.exists() and cand.suffix.lower() in video_exts:
                return cand
        return None

    intro_clip = resolve_cand(first_clip) or resolve_cand(spec.get("first_clip"))
    outro_clip = resolve_cand(last_clip) or resolve_cand(spec.get("last_clip"))

    # Load offline transcripts so silent Polaroid bookends avoid auto-picking talking-selfie clips (No Silent Lip-Flap Law)
    spoken_clips: set[str] = set()
    tr_path = raw_dir / ".proxies" / "offline_transcripts.json"
    if tr_path.exists():
        try:
            tr_data = json.loads(tr_path.read_text(encoding="utf-8"))
            for fname, entry in (tr_data or {}).items():
                words = [w for w in str((entry or {}).get("full_text") or "").split() if not w.startswith("*")]
                if len(words) >= 4:
                    spoken_clips.add(fname.lower())
        except Exception:
            pass

    # Inspect timeline_spec.json cuts dynamically (zero project-hardcoded filenames)
    tspec_p = project_dir / "timeline_spec.json"
    if (intro_clip is None or outro_clip is None) and tspec_p.exists():
        try:
            tspec = json.loads(tspec_p.read_text(encoding="utf-8"))
            video_cuts = [
                c["source"]
                for c in tspec.get("cuts", [])
                if not c.get("is_still")
                and not str(c.get("source", "")).startswith(("bookend_", "ai_"))
                and Path(str(c.get("source", ""))).suffix.lower() in video_exts
            ]
            non_spoken_cuts = [s for s in video_cuts if str(s).lower() not in spoken_clips]
            if intro_clip is None:
                for src in (non_spoken_cuts or video_cuts):
                    cand = resolve_cand(src)
                    if cand:
                        intro_clip = cand
                        break
            if outro_clip is None:
                for src in reversed(non_spoken_cuts or video_cuts):
                    cand = resolve_cand(src)
                    if cand:
                        outro_clip = cand
                        break
        except Exception:
            pass

    if intro_clip is None or outro_clip is None:
        vids = sorted(
            p for p in raw_dir.iterdir()
            if p.is_file() and p.suffix.lower() in video_exts and not p.name.startswith(("bookend_", "ai_", "."))
        ) if raw_dir.exists() else []
        if intro_clip is None and vids:
            intro_clip = vids[0]
        if outro_clip is None and vids:
            outro_clip = vids[-1]

    if intro_clip is None:
        raise FileNotFoundError(f"No video files found in {raw_dir}")
    if outro_clip is None:
        outro_clip = intro_clip
    return intro_clip, outro_clip


def generate_project_bookends(
    project_dir: Path,
    out_dir: Path | None = None,
    first_clip: Path | None = None,
    last_clip: Path | None = None,
) -> tuple[Path, Path]:
    """Generate both EN and RU 4K bookend video clips for a project."""
    project_dir = Path(project_dir).expanduser().resolve()
    if out_dir is None:
        out_dir = project_dir / "overlays"
    out_dir.mkdir(parents=True, exist_ok=True)

    spec = extract_project_bookends_spec(project_dir)
    is_course = str(spec.get("style", "")).lower() == "course"

    # Always force `lang="en"` on the base English bookend canvas/composite so `primary_language="ru"`
    # in `timeline_spec.json` never produces a half-English / half-Russian `bookend_intro_4K.mp4`.
    spec_en = {**spec, "lang": "en"}
    intro_canvas = out_dir / "bookend_intro_canvas_4K.png"
    outro_canvas = out_dir / "bookend_outro_canvas_4K.png"
    if is_course:
        render_course_intro_canvas_4k(spec_en, intro_canvas, project_dir=project_dir)
        render_course_outro_canvas_4k(spec_en, outro_canvas, project_dir=project_dir)
    else:
        render_intro_canvas_4k(spec_en, intro_canvas)
        render_outro_canvas_4k(spec_en, outro_canvas)

    is_mallorca_proj = _is_mallorca_locality(spec, project_name=project_dir.name)
    spec_ru = dict(spec)
    spec_ru["lang"] = "ru"
    spec_ru["place_name"] = spec.get("place_name_ru") or ("МАЙОРКА" if is_mallorca_proj else spec.get("place_name", ""))
    spec_ru["route_subtitle"] = spec.get("route_subtitle_ru") or (
        "БОНАЙРЕ  ➔  ЗАЛИВ ПОЙЕНСА И АЛЬКУДИЯ" if is_mallorca_proj else spec.get("route_subtitle", "")
    )
    spec_ru["studio_motto"] = spec.get(
        "studio_motto_ru",
        "Перехитрить онкотерапию · На энергии ИИ и радости жизни",
    )
    spec_ru["short_title"] = spec.get("short_title_ru") or (
        "МАЙОРКА: ЗАЕЗД И ВОСПОМИНАНИЯ" if is_mallorca_proj else spec.get("short_title", "AGVS 4K")
    )
    spec_ru["cast_credits"] = spec.get("cast_credits_ru") or (
        [
            "Нина Комлик — Главный вдохновитель и спутница",
            "Друзья на Майорке — Островная команда",
        ]
        if is_mallorca_proj
        else spec.get("cast_credits", ["Нина Комлик — Главный вдохновитель и спутница"])
    )
    spec_ru["steed_credit"] = spec.get("steed_credit_ru") or (
        "Trek Madone 7 (Сборка на раме с Craigslist 2016 · На острове с июня 2022)"
        if is_mallorca_proj
        else spec.get("steed_credit", "2021 Trek Émonda SLR 9 Di2")
    )
    default_fuel_ru = _MALLORCA_DEFAULT_FUEL_RU if is_mallorca_proj else ""
    spec_ru["fuel_sponsors"] = spec.get("fuel_sponsors_ru") if spec.get("fuel_sponsors_ru") is not None else default_fuel_ru
    spec_ru["fuel_sponsors_ru"] = spec_ru["fuel_sponsors"]

    intro_canvas_ru = out_dir / "bookend_intro_canvas_4K_RU.png"
    outro_canvas_ru = out_dir / "bookend_outro_canvas_4K_RU.png"
    if is_course:
        render_course_intro_canvas_4k(spec_ru, intro_canvas_ru, project_dir=project_dir)
        render_course_outro_canvas_4k(spec_ru, outro_canvas_ru, project_dir=project_dir)
    else:
        render_intro_canvas_4k(spec_ru, intro_canvas_ru)
        render_outro_canvas_4k(spec_ru, outro_canvas_ru)

    raw_dir = _resolve_project_raw_dir(project_dir)
    intro_clip, outro_clip = _select_bookend_video_clips(project_dir, raw_dir, spec, first_clip=first_clip, last_clip=last_clip)

    intro_dur_s = float(spec.get("intro_duration_s", DEFAULT_INTRO_DURATION_S))
    outro_dur_s = max(DEFAULT_OUTRO_DURATION_S, float(spec.get("outro_duration_s", DEFAULT_OUTRO_DURATION_S)))

    intro_mp4 = out_dir / "bookend_intro_4K.mp4"
    outro_mp4 = out_dir / "bookend_outro_4K.mp4"
    composite_intro_bookend_mp4(intro_canvas, intro_clip, intro_mp4, duration_s=intro_dur_s, clip_start_s=0.0, spec=spec_en)
    composite_outro_bookend_mp4(outro_canvas, outro_clip, outro_mp4, duration_s=outro_dur_s, clip_start_s=2.0, spec=spec_en)

    intro_mp4_ru = out_dir / "bookend_intro_4K_RU.mp4"
    outro_mp4_ru = out_dir / "bookend_outro_4K_RU.mp4"
    composite_intro_bookend_mp4(intro_canvas_ru, intro_clip, intro_mp4_ru, duration_s=intro_dur_s, clip_start_s=0.0, spec=spec_ru)
    composite_outro_bookend_mp4(outro_canvas_ru, outro_clip, outro_mp4_ru, duration_s=outro_dur_s, clip_start_s=2.0, spec=spec_ru)

    if any(k.endswith("_es") for k in spec.keys()):
        spec_es = dict(spec)
        spec_es["lang"] = "es"
        spec_es["place_name"] = spec.get("place_name_es", spec.get("place_name", "MALLORCA"))
        spec_es["route_subtitle"] = spec.get("route_subtitle_es", spec.get("route_subtitle", ""))
        spec_es["studio_motto"] = spec.get("studio_motto_es", spec.get("studio_motto", ""))
        spec_es["short_title"] = spec.get("short_title_es", spec.get("short_title", ""))
        spec_es["start_label"] = spec.get("start_label_es", spec.get("start_label", ""))
        spec_es["turnaround_label"] = spec.get("turnaround_label_es", spec.get("turnaround_label", ""))
        spec_es["cast_credits"] = spec.get("cast_credits_es", spec.get("cast_credits", []))
        spec_es["steed_credit"] = spec.get("steed_credit_es", spec.get("steed_credit", ""))
        spec_es["fuel_sponsors"] = spec.get("fuel_sponsors_es", spec.get("fuel_sponsors", ""))
        intro_canvas_es = out_dir / "bookend_intro_canvas_4K_ES.png"
        outro_canvas_es = out_dir / "bookend_outro_canvas_4K_ES.png"
        if is_course:
            render_course_intro_canvas_4k(spec_es, intro_canvas_es, project_dir=project_dir)
            render_course_outro_canvas_4k(spec_es, outro_canvas_es, project_dir=project_dir)
        else:
            render_intro_canvas_4k(spec_es, intro_canvas_es)
            render_outro_canvas_4k(spec_es, outro_canvas_es)
        composite_intro_bookend_mp4(intro_canvas_es, intro_clip, out_dir / "bookend_intro_4K_ES.mp4", duration_s=intro_dur_s, clip_start_s=0.0, spec=spec_es)
        composite_outro_bookend_mp4(outro_canvas_es, outro_clip, out_dir / "bookend_outro_4K_ES.mp4", duration_s=outro_dur_s, clip_start_s=2.0, spec=spec_es)

    (out_dir / ".bookends_hash").write_text(compute_bookends_cache_hash(spec), encoding="utf-8")
    return intro_mp4, outro_mp4


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate signature AGVS bookends (Warm Vintage Travel)")
    parser.add_argument("project_dir", type=str, nargs="?", default=None, help="Path to project directory")
    parser.add_argument("--project-dir", dest="project_dir_opt", type=str, default=None, help="Path to project directory")
    parser.add_argument("--out-dir", type=str, default=None, help="Output overlays directory")
    parser.add_argument("--first-clip", type=str, default=None, help="First video clip for opening")
    parser.add_argument("--last-clip", type=str, default=None, help="Last video clip for outro")
    args = parser.parse_args(argv)

    pdir_str = args.project_dir_opt or args.project_dir
    if not pdir_str:
        parser.error("project_dir is required")

    pdir = Path(pdir_str).expanduser().resolve()
    outd = Path(args.out_dir).expanduser().resolve() if args.out_dir else None
    first_c = Path(args.first_clip).expanduser().resolve() if args.first_clip else None
    last_c = Path(args.last_clip).expanduser().resolve() if args.last_clip else None

    intro_mp4, outro_mp4 = generate_project_bookends(pdir, outd, first_clip=first_c, last_clip=last_c)
    print(f"AGVS Bookends generated:\n  Intro: {intro_mp4}\n  Outro: {outro_mp4}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
