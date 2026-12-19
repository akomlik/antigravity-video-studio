"""Unified Garmin Edge-1040 Telemetry HUD, ClimbPro/DescentPro & Dynamic Course Map Renderer.

Syncs Alexander's 7-zone Thomas Chappel Power (%FTP) & Heart Rate (%LTHR) thresholds from
`Health_Fitness_Profile` (cached locally under `~/.config/antigravity_studio/athlete_zones.json`
for instant offline road-trip builds) and maps effort to Xert's daylight palette on a 100% opaque
signature AGVS Warm-Parchment (`#F4EFE6`) screen inside a brushed-silver-rimmed Edge-1040 bezel.

Supports two switchable industrial layouts:
  - `"landscape"` (Style A): Wide 4-cell 2-row big-block unit (`MPH | WATTS | ♥ BPM | FT` on flat;
    expands seamlessly with `% GRADE` + rolling ClimbPro/DescentPro profile on climbs/descents).
  - `"portrait"` (Style B): Authentic portrait Garmin Edge-1040 silhouette (`IMG_0288` / `IMG_0289`),
    showing stacked 2x2 big-block telemetry on flat and switching to Garmin's portrait ClimbPro
    layout (`DIST. TO GO | ASC. REMAIN`, `GRADE REMAIN`, rolling profile with start/finish markers,
    and bottom `◢ GRADE | ⚡ POWER`) on climbs and descents.
"""
from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter

PARCHMENT_SCREEN: tuple[int, int, int, int] = (244, 239, 230, 255)   # #F4EFE6 (matches Bookends & Map)
PARCHMENT_WELL: tuple[int, int, int] = (233, 224, 209)               # #E9E0D1 recessed plot well
ESPRESSO_INK: tuple[int, int, int, int] = (35, 31, 29, 255)          # #231F1D
UMBER_INK: tuple[int, int, int, int] = (86, 73, 60, 255)             # #56493C
WARM_DIVIDER: tuple[int, int, int, int] = (194, 181, 162, 255)       # crisp warm cell divider

# Xert effort color progression tuned for rich legibility on #F4EFE6 Warm Parchment
XERT_CHAPPEL_ZONE_COLORS: dict[str, tuple[int, int, int, int]] = {
    "Z1":  (102, 108, 116, 255),  # Grey   - Recovery (<58% FTP | <=107 bpm)
    "Z2":  (20, 104, 188, 255),   # Blue   - LTP / Endurance (58-80% | 108-119 bpm)
    "Z3":  (24, 134, 68, 255),    # Green  - Tempo (80-90% | 120-124 bpm)
    "Z4":  (184, 112, 0, 255),    # Gold   - Upper Threshold (90-100% | 125-133 bpm)
    "Z5a": (214, 80, 12, 255),    # Orange - 30 min TT (100-112% | 134-137 bpm)
    "Z5b": (196, 30, 42, 255),    # Red    - VO2 Max (112-130% | 138-142 bpm)
    "Z5c": (128, 28, 164, 255),   # Purple - Peak / Xert MPA (>130% | 143+ bpm)
}

DEFAULT_ATHLETE_ZONES: dict[str, Any] = {
    "source": "Health_Fitness_Profile",
    "ftp_w": 198.0,
    "ltp_w": 151.0,
    "lthr_bpm": 134.0,
    "max_hr_bpm": 157.0,
}

ATHLETE_ZONES_CACHE_PATH = Path.home() / ".config" / "antigravity_studio" / "athlete_zones.json"


def _scale_alpha(rgba: tuple[int, int, int, int], mult: float) -> tuple[int, int, int, int]:
    return (rgba[0], rgba[1], rgba[2], max(0, min(255, int(round(rgba[3] * mult)))))


def sync_athlete_zones_from_markdown(md_text: str, save_cache: bool = True) -> dict[str, Any]:
    """Parse live FTP, LTP, LTHR, and Max HR from exported `Health_Fitness_Profile` Markdown."""
    zones = dict(DEFAULT_ATHLETE_ZONES)
    m_ftp = re.search(r"Threshold Power \(TP / FTP\):\*\*\s*(\d+(?:\.\d+)?)\s*W", md_text)
    if m_ftp:
        zones["ftp_w"] = float(m_ftp.group(1))
    m_ltp = re.search(r"Lower Threshold Power \(LTP\):\*\*\s*(\d+(?:\.\d+)?)\s*W", md_text)
    if m_ltp:
        zones["ltp_w"] = float(m_ltp.group(1))
    m_lthr = re.search(r"LTHR:\s*\*\*(\d+(?:\.\d+)?)\s*bpm\*\*", md_text)
    if m_lthr:
        zones["lthr_bpm"] = float(m_lthr.group(1))
    m_max = re.search(r"Cycling Max HR:\s*\*\*(\d+(?:\.\d+)?)\s*bpm\*\*", md_text)
    if m_max:
        zones["max_hr_bpm"] = float(m_max.group(1))
    if save_cache:
        try:
            ATHLETE_ZONES_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            ATHLETE_ZONES_CACHE_PATH.write_text(json.dumps(zones, indent=2), encoding="utf-8")
            load_athlete_zones.cache_clear()
        except Exception:
            pass
    return zones


@lru_cache(maxsize=1)
def load_athlete_zones() -> dict[str, Any]:
    """Return cached `Health_Fitness_Profile` thresholds (instant offline-safe lookup)."""
    if ATHLETE_ZONES_CACHE_PATH.exists():
        try:
            data = json.loads(ATHLETE_ZONES_CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("ftp_w"):
                return {**DEFAULT_ATHLETE_ZONES, **data}
        except Exception:
            pass
    return dict(DEFAULT_ATHLETE_ZONES)


def power_zone_key(w: float, ftp_w: float | None = None) -> str:
    ftp = float(ftp_w or load_athlete_zones()["ftp_w"])
    sc = ftp / 198.0
    if w <= 114.4 * sc:
        return "Z1"
    if w <= 157.4 * sc:
        return "Z2"
    if w <= 177.4 * sc:
        return "Z3"
    if w <= 197.4 * sc:
        return "Z4"
    if w <= 221.4 * sc:
        return "Z5a"
    if w <= 256.4 * sc:
        return "Z5b"
    return "Z5c"


def hr_zone_key(bpm: float, lthr_bpm: float | None = None) -> str:
    lthr = float(lthr_bpm or load_athlete_zones()["lthr_bpm"])
    sc = lthr / 134.0
    if bpm <= 107.4 * sc:
        return "Z1"
    if bpm <= 119.4 * sc:
        return "Z2"
    if bpm <= 124.4 * sc:
        return "Z3"
    if bpm <= 133.4 * sc:
        return "Z4"
    if bpm <= 137.4 * sc:
        return "Z5a"
    if bpm <= 142.4 * sc:
        return "Z5b"
    return "Z5c"


def xert_zone_color(zone_key: str, vis: float = 1.0) -> tuple[int, int, int, int]:
    return _scale_alpha(XERT_CHAPPEL_ZONE_COLORS.get(zone_key, XERT_CHAPPEL_ZONE_COLORS["Z1"]), vis)


def slope_grade_color(
    g: float,
    blend: float = 1.0,
    bg_rgb: tuple[int, int, int] = PARCHMENT_WELL,
    vis: float = 1.0,
) -> tuple[int, int, int, int]:
    if g >= 0.0:
        if g < 3.0:
            base = (45, 152, 92)
        elif g < 6.0:
            base = (218, 144, 18)
        elif g < 9.0:
            base = (220, 82, 28)
        else:
            base = (192, 34, 52)
    else:
        m = abs(g)
        if m < 3.0:
            base = (68, 150, 214)
        elif m < 6.5:
            base = (34, 112, 204)
        else:
            base = (26, 78, 184)
    r = int(round(base[0] * blend + bg_rgb[0] * (1.0 - blend)))
    gr = int(round(base[1] * blend + bg_rgb[1] * (1.0 - blend)))
    b = int(round(base[2] * blend + bg_rgb[2] * (1.0 - blend)))
    return _scale_alpha((r, gr, b, 255), vis)


def draw_heart_icon(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill: tuple[int, int, int, int]) -> None:
    pts = []
    for deg in range(0, 360, 8):
        t = math.radians(deg)
        x = 16.0 * (math.sin(t) ** 3)
        y = -(13.0 * math.cos(t) - 5.0 * math.cos(2 * t) - 2.0 * math.cos(3 * t) - math.cos(4 * t))
        pts.append((cx + x * (r / 17.0), cy + y * (r / 17.0)))
    d.polygon(pts, fill=fill)


def draw_bolt_icon(d: ImageDraw.ImageDraw, cx: float, cy: float, h: float, fill: tuple[int, int, int, int]) -> None:
    w = h * 0.62
    pts = [
        (cx + w * 0.12, cy - h * 0.50),
        (cx - w * 0.48, cy + h * 0.06),
        (cx - w * 0.04, cy + h * 0.06),
        (cx - w * 0.18, cy + h * 0.50),
        (cx + w * 0.48, cy - h * 0.08),
        (cx + w * 0.04, cy - h * 0.08),
    ]
    d.polygon(pts, fill=fill)


def draw_slope_triangle(d: ImageDraw.ImageDraw, cx: float, cy: float, sz: float, fill: tuple[int, int, int, int], descent: bool = False) -> None:
    if descent:
        pts = [(cx - sz * 0.5, cy - sz * 0.42), (cx - sz * 0.5, cy + sz * 0.42), (cx + sz * 0.55, cy + sz * 0.42)]
    else:
        pts = [(cx - sz * 0.55, cy + sz * 0.42), (cx + sz * 0.5, cy + sz * 0.42), (cx + sz * 0.5, cy - sz * 0.42)]
    d.polygon(pts, fill=fill)


def _build_edge1040_parchment_chassis(
    w_px: int,
    h_px: int,
    *,
    ss: int = 2,
    portrait_chin: bool = False,
    vis: float = 1.0,
    font_loader: Any = None,
) -> tuple[Image.Image, ImageDraw.ImageDraw, tuple[int, int, int, int], int]:
    """2x-supersampled Edge-1040 chassis: brushed-silver aluminum outer shell + black glass bezel +
    100% opaque signature AGVS Warm-Parchment (#F4EFE6) display.
    """
    pad = 16 * ss
    W, H = w_px * ss + 2 * pad, h_px * ss + 2 * pad
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    x0, y0 = pad, pad
    x1, y1 = pad + w_px * ss - 1, pad + h_px * ss - 1
    S = lambda v: int(round(v * ss))  # noqa: E731

    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    rad_outer = S(30 if portrait_chin else 26)
    ImageDraw.Draw(sh).rounded_rectangle(
        [x0 + S(2), y0 + S(5), x1 + S(2), y1 + S(7)],
        radius=rad_outer,
        fill=_scale_alpha((0, 0, 0, 170), vis),
    )
    im.alpha_composite(sh.filter(ImageFilter.GaussianBlur(radius=max(1, S(7)))))

    d = ImageDraw.Draw(im)
    # 1. Brushed-silver aluminum outer casing (pops cleanly against pitch-black asphalt!)
    d.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=rad_outer,
        fill=_scale_alpha((198, 205, 214, 255), vis),
        outline=_scale_alpha((238, 243, 248, 255), vis),
        width=max(1, S(1.6)),
    )
    d.rounded_rectangle(
        [x0 + S(2), y0 + S(2), x1 - S(2), y1 - S(2)],
        radius=max(4, rad_outer - S(2)),
        outline=_scale_alpha((138, 146, 158, 255), vis),
        width=max(1, S(1.2)),
    )

    # 2. Glossy black Edge-1040 glass bezel inset inside silver casing
    bx0, by0 = x0 + S(4.5), y0 + S(4.5)
    bx1, by1 = x1 - S(4.5), y1 - S(7.5 if portrait_chin else 7.0)
    rad_bezel = max(4, rad_outer - S(5))
    d.rounded_rectangle(
        [bx0, by0, bx1, by1],
        radius=rad_bezel,
        fill=_scale_alpha((18, 20, 24, 255), vis),
        outline=_scale_alpha((52, 56, 64, 255), vis),
        width=max(1, S(1)),
    )

    # Flush bottom-edge buttons integrated into lower silver trim
    cx = (x0 + x1) // 2
    btn_span = S(52 if portrait_chin else 74)
    btn_w = S(28 if portrait_chin else 40)
    for btn_x in (cx - btn_span, cx + btn_span - btn_w):
        d.rounded_rectangle(
            [btn_x, y1 - S(5.5), btn_x + btn_w, y1 - S(1.8)],
            radius=max(1, S(2)),
            fill=_scale_alpha((122, 130, 140, 255), vis),
            outline=_scale_alpha((84, 90, 100, 255), vis),
            width=max(1, S(0.8)),
        )

    # 3. Opaque Warm-Parchment (#F4EFE6) display
    top_inset = S(12 if portrait_chin else 9.5)
    side_inset = S(10 if portrait_chin else 9.5)
    bot_inset = S(22 if portrait_chin else 9.5)
    sx0, sy0 = bx0 + side_inset, by0 + top_inset
    sx1, sy1 = bx1 - side_inset, by1 - bot_inset
    scr_rad = S(8 if portrait_chin else 11)
    d.rounded_rectangle(
        [sx0 - S(1), sy0 - S(1), sx1 + S(1), sy1 + S(1)],
        radius=scr_rad + S(1),
        outline=_scale_alpha((116, 98, 78, 235), vis),
        width=max(1, S(1.3)),
    )
    d.rounded_rectangle(
        [sx0, sy0, sx1, sy1],
        radius=scr_rad,
        fill=_scale_alpha(PARCHMENT_SCREEN, vis),
    )

    if portrait_chin and font_loader is not None:
        f_brand = font_loader("card_title", max(8, S(9.5)), text="GARMIN")
        bb = d.textbbox((0, 0), "GARMIN", font=f_brand)
        bw = bb[2] - bb[0]
        d.text(
            (cx - bw // 2, sy1 + S(5)),
            "GARMIN",
            font=f_brand,
            fill=_scale_alpha((132, 138, 148, 215), vis),
        )

    return im, d, (sx0, sy0, sx1, sy1), pad



@lru_cache(maxsize=24)
def _cached_chassis_template(w_px: int, h_px: int, ss: int, portrait_chin: bool, vis_q: int) -> tuple[Image.Image, tuple[int, int, int, int], int]:
    from agvs_core.vintage_cards import load_apple_font
    im, _, rect, pad = _build_edge1040_parchment_chassis(
        w_px, h_px, ss=ss, portrait_chin=portrait_chin, vis=vis_q / 100.0, font_loader=load_apple_font
    )
    return im, rect, pad


def draw_edge1040_parchment_chassis(
    w_px: int,
    h_px: int,
    *,
    ss: int = 2,
    portrait_chin: bool = False,
    vis: float = 1.0,
    font_loader: Any = None,
) -> tuple[Image.Image, ImageDraw.ImageDraw, tuple[int, int, int, int], int]:
    vis_q = max(1, min(100, int(round(vis * 100.0))))
    tmpl, rect, pad = _cached_chassis_template(int(w_px), int(h_px), int(ss), bool(portrait_chin), vis_q)
    im = tmpl.copy()
    return im, ImageDraw.Draw(im), rect, pad


def resolve_hud_xy(
    position: str,
    unit_w: int,
    unit_h: int,
    cw: int,
    ch: int,
    margin_x: int,
    margin_y: int,
) -> tuple[int, int]:
    pos = (position or "bottom_right").strip().lower()
    if pos == "bottom_right":
        return (cw - unit_w - margin_x, ch - unit_h - margin_y)
    if pos == "top_right":
        return (cw - unit_w - margin_x, margin_y)
    if pos == "bottom_left":
        return (margin_x, ch - unit_h - margin_y)
    return (margin_x, margin_y)


def composite_supersampled(
    canvas: Image.Image,
    unit_im: Image.Image,
    pad_ss: int,
    pos_xy: tuple[int, int],
    ss: int = 2,
) -> None:
    if ss > 1:
        down = unit_im.resize((unit_im.width // ss, unit_im.height // ss), Image.Resampling.LANCZOS)
        p = pad_ss // ss
    else:
        down = unit_im
        p = pad_ss
    canvas.alpha_composite(down, (pos_xy[0] - p, pos_xy[1] - p))


def render_edge1040_flat_hud_image(
    pt: dict[str, Any],
    *,
    canvas_size: tuple[int, int] = (3840, 2160),
    units: str = "imperial",
    lang: str = "en",
    position: str = "bottom_right",
    layout: str = "landscape",
    ftp_w: float | None = None,
    lthr_bpm: float | None = None,
    ss: int = 2,
) -> Image.Image:
    """Render 100% opaque Warm-Parchment + Silver-Rim Edge-1040 Flat HUD (`landscape` or `portrait`)."""
    from agvs_core.vintage_cards import load_apple_font

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    sc = cw / 1920.0
    S = lambda v: int(round(v * sc * ss))  # noqa: E731

    zones = load_athlete_zones()
    eff_ftp = float(ftp_w or zones["ftp_w"])
    eff_lthr = float(lthr_bpm or zones["lthr_bpm"])

    is_metric = (units == "metric") or (lang.lower() in ("ru", "ua", "uk"))
    pwr_val = float(pt.get("pwr_3s", pt.get("pwr", 0.0)) or 0.0)
    hr_val = float(pt.get("hr", 0.0) or 0.0)

    pz = power_zone_key(pwr_val, eff_ftp)
    hz = hr_zone_key(hr_val, eff_lthr)
    p_col = xert_zone_color(pz)
    h_col = xert_zone_color(hz)

    if is_metric:
        spd_val = float(pt.get("spd_kmh", float(pt.get("spd_mph", 0.0)) * 1.609344))
        ele_val = float(pt.get("ele_m", float(pt.get("ele_ft", 0.0)) * 0.3048))
        u_spd, u_pwr, u_hr, u_ele = "КМ/Ч", "ВАТТ", "УД/М", "М"
    else:
        spd_val = float(pt.get("spd_mph", 0.0) or 0.0)
        ele_val = float(pt.get("ele_ft", 0.0) or 0.0)
        u_spd, u_pwr, u_hr, u_ele = "MPH", "WATTS", "BPM", "FT"

    is_portrait = str(layout or "landscape").strip().lower() == "portrait"
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    mx, my = int(round(46 * sc)), int(round(40 * sc))

    if not is_portrait:
        unit_w, unit_h = int(round(564 * sc)), int(round(120 * sc))
        im, d, (sx0, sy0, sx1, sy1), pad_ss = draw_edge1040_parchment_chassis(
            unit_w, unit_h, ss=ss, portrait_chin=False, font_loader=load_apple_font
        )
        f_num = load_apple_font("card_title", S(48), text="0123456789.-+")
        f_unit = load_apple_font("card_title", S(14.5), text=f"{u_spd} {u_pwr} {u_hr} {u_ele}")

        cols = [
            (f"{spd_val:.1f}", u_spd, ESPRESSO_INK, None, False),
            (f"{pwr_val:.0f}", u_pwr, p_col, p_col, False),
            (f"{hr_val:.0f}", u_hr, h_col, h_col, True),
            (f"{ele_val:.0f}", u_ele, ESPRESSO_INK, None, False),
        ]
        sw = sx1 - sx0
        fracs = [0.0, 0.255, 0.50, 0.735, 1.0]
        num_y, unit_y = sy0 + S(9), sy0 + S(67)
        for i, (val, unit, colr, zbar, is_hr) in enumerate(cols):
            cx0 = sx0 + int(round(fracs[i] * sw))
            cx1 = sx0 + int(round(fracs[i + 1] * sw))
            ccx = (cx0 + cx1) // 2
            if i > 0:
                d.line([(cx0, sy0 + S(5)), (cx0, sy1 - S(5))], fill=WARM_DIVIDER, width=max(1, S(1.4)))
            if zbar is not None:
                d.rounded_rectangle([cx0 + S(6), sy0 + S(2), cx1 - S(6), sy0 + S(6)], radius=max(1, S(2)), fill=zbar)
            vb = d.textbbox((0, 0), val, font=f_num)
            d.text((ccx - (vb[2] - vb[0]) // 2, num_y), val, font=f_num, fill=colr)
            if is_hr:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                uw = ub[2] - ub[0]
                ux = ccx - (S(16) + uw) // 2
                draw_heart_icon(d, ux + S(6), unit_y + S(8), S(6), h_col)
                d.text((ux + S(16), unit_y), unit, font=f_unit, fill=h_col)
            else:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                d.text((ccx - (ub[2] - ub[0]) // 2, unit_y), unit, font=f_unit, fill=zbar if zbar else UMBER_INK)
    else:
        # Style B: Portrait Garmin Edge-1040 (2x2 clean big-block grid matching IMG_0288 portrait silhouette)
        unit_w, unit_h = int(round(256 * sc)), int(round(244 * sc))
        im, d, (sx0, sy0, sx1, sy1), pad_ss = draw_edge1040_parchment_chassis(
            unit_w, unit_h, ss=ss, portrait_chin=True, font_loader=load_apple_font
        )
        f_num = load_apple_font("card_title", S(42), text="0123456789.-+")
        f_unit = load_apple_font("card_title", S(13.5), text=f"{u_spd} {u_pwr} {u_hr} {u_ele}")
        mid_x = (sx0 + sx1) // 2
        mid_y = (sy0 + sy1) // 2
        d.line([(mid_x, sy0 + S(5)), (mid_x, sy1 - S(5))], fill=WARM_DIVIDER, width=max(1, S(1.4)))
        d.line([(sx0 + S(5), mid_y), (sx1 - S(5), mid_y)], fill=WARM_DIVIDER, width=max(1, S(1.4)))

        # Top-Left: POWER | Top-Right: ♥ HR | Bottom-Left: SPEED | Bottom-Right: ELEVATION
        cells = [
            ((sx0, sy0, mid_x, mid_y), f"{pwr_val:.0f}", u_pwr, p_col, p_col, "bolt"),
            ((mid_x, sy0, sx1, mid_y), f"{hr_val:.0f}", u_hr, h_col, h_col, "heart"),
            ((sx0, mid_y, mid_x, sy1), f"{spd_val:.1f}", u_spd, ESPRESSO_INK, None, ""),
            ((mid_x, mid_y, sx1, sy1), f"{ele_val:.0f}", u_ele, ESPRESSO_INK, None, ""),
        ]
        for (ax0, ay0, ax1, ay1), val, unit, colr, zbar, icon in cells:
            ccx = (ax0 + ax1) // 2
            if zbar is not None:
                d.rounded_rectangle([ax0 + S(6), ay0 + S(2), ax1 - S(6), ay0 + S(5.5)], radius=max(1, S(2)), fill=zbar)
            vb = d.textbbox((0, 0), val, font=f_num)
            d.text((ccx - (vb[2] - vb[0]) // 2, ay0 + S(10)), val, font=f_num, fill=colr)
            ub = d.textbbox((0, 0), unit, font=f_unit)
            uw = ub[2] - ub[0]
            uy = ay0 + S(62)
            if icon == "heart":
                ux = ccx - (S(15) + uw) // 2
                draw_heart_icon(d, ux + S(5.5), uy + S(7.5), S(5.5), h_col)
                d.text((ux + S(15), uy), unit, font=f_unit, fill=h_col)
            elif icon == "bolt":
                ux = ccx - (S(14) + uw) // 2
                draw_bolt_icon(d, ux + S(5), uy + S(7.5), S(12), p_col)
                d.text((ux + S(14), uy), unit, font=f_unit, fill=p_col)
            else:
                d.text((ccx - uw // 2, uy), unit, font=f_unit, fill=UMBER_INK)

    xy = resolve_hud_xy(position, unit_w, unit_h, cw, ch, mx, my)
    composite_supersampled(canvas, im, pad_ss, xy, ss=ss)
    return canvas


def render_edge1040_climb_hud_frame(
    *,
    canvas_size: tuple[int, int],
    layout: str,  # "landscape" | "portrait"
    title: str,
    is_metric: bool,
    cur_spd_mph: float,
    cur_pwr_w: float,
    cur_hr_bpm: float,
    cur_gr_pct: float,
    cur_ele_m: float,
    cur_d_m: float,
    climb_len_m: float,
    rem_ele_m: float,
    e_min: float,
    e_span: float,
    ele_at_dist_fn: Any,
    window_m: float = 750.0,
    cursor_frac: float = 0.28,
    profile_mode: str = "static_full",
    position: str = "bottom_right",
    ftp_w: float | None = None,
    lthr_bpm: float | None = None,
    vis: float = 1.0,
    ss: int = 1,
) -> Image.Image:
    """Render one frame of the Edge-1040 ClimbPro / DescentPro HUD (`landscape` Style A or `portrait` Style B)."""
    from agvs_core.vintage_cards import load_apple_font

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    if vis <= 0.01:
        return canvas

    sc = cw / 1920.0
    S = lambda v: max(1, int(round(v * sc * ss))) if v > 0 else 0  # noqa: E731

    zones = load_athlete_zones()
    eff_ftp = float(ftp_w or zones["ftp_w"])
    eff_lthr = float(lthr_bpm or zones["lthr_bpm"])

    pz = power_zone_key(cur_pwr_w, eff_ftp)
    hz = hr_zone_key(cur_hr_bpm, eff_lthr)
    p_col = xert_zone_color(pz, vis)
    h_col = xert_zone_color(hz, vis)
    g_col = slope_grade_color(cur_gr_pct, 1.0, vis=vis)
    esp = _scale_alpha(ESPRESSO_INK, vis)
    umb = _scale_alpha(UMBER_INK, vis)
    div_c = _scale_alpha(WARM_DIVIDER, vis)

    to_go_m = max(0.0, climb_len_m - cur_d_m)
    is_descent_seg = rem_ele_m < -3.0 or ("DESCENT" in title.upper() or "СПУСК" in title.upper())
    rem_grade_pct = (rem_ele_m / max(25.0, to_go_m)) * 100.0 if to_go_m > 15.0 else cur_gr_pct
    rem_grade_pct = max(-25.0, min(30.0, rem_grade_pct))

    if is_metric:
        spd_txt, u_spd = f"{cur_spd_mph * 1.609344:.1f}", "КМ/Ч"
        u_pwr, u_hr, u_gr = "ВАТТ", "УД/М", "% УКЛОН"
        ele_pill = f"{cur_ele_m:.0f} м"
        togo_val, togo_u = f"{to_go_m / 1000.0:.2f}", "КМ"
        rem_e_val, rem_e_u = f"{rem_ele_m:+.0f}", "М"
        togo_inline = f"{rem_ele_m:+.0f} м  ·  {to_go_m / 1000.0:.2f} км"
    else:
        spd_txt, u_spd = f"{cur_spd_mph:.1f}", "MPH"
        u_pwr, u_hr, u_gr = "WATTS", "BPM", "% GRADE"
        ele_pill = f"{cur_ele_m * 3.28084:.0f} ft"
        togo_val, togo_u = f"{to_go_m / 1609.344:.2f}", "MI"
        rem_e_val, rem_e_u = f"{rem_ele_m * 3.28084:+.0f}", "FT"
        togo_inline = f"{rem_ele_m * 3.28084:+.0f} ft  ·  {to_go_m / 1609.344:.2f} mi TO GO"

    is_portrait = str(layout or "landscape").strip().lower() == "portrait"
    mx, my = int(round(46 * sc)), int(round(40 * sc))

    def _draw_rolling_profile(d: ImageDraw.ImageDraw, gx0: int, gy0: int, gx1: int, gy1: int, show_flags: bool = False) -> None:
        gw, gh = gx1 - gx0, gy1 - gy0
        rad_well = S(8)
        d.rounded_rectangle(
            [gx0, gy0, gx1, gy1],
            radius=rad_well,
            fill=_scale_alpha((*PARCHMENT_WELL, 255), vis),
        )
        for frac in (0.28, 0.56, 0.82):
            gy_l = gy0 + int(round(frac * gh))
            d.line([(gx0 + S(5), gy_l), (gx1 - S(5), gy_l)], fill=_scale_alpha((212, 200, 182, 255), vis), width=S(1))

        use_static_full = str(profile_mode or "static_full").strip().lower() != "scrolling"
        pad_in = S(2)
        x_left = gx0 + pad_in
        x_right = gx1 - pad_in
        plot_w = max(1, x_right - x_left)
        plot_bot = gy1 - S(2)
        plot_top_span = gh - S(26)

        if use_static_full:
            prog = max(0.0, min(1.0, cur_d_m / max(1.0, climb_len_m)))
            cx = x_left + int(round(prog * plot_w))
            win_a, win_b = 0.0, max(1.0, climb_len_m)
        else:
            cx = gx0 + int(round(cursor_frac * gw))
            win_a = cur_d_m - cursor_frac * window_m
            win_b = win_a + window_m

        col_step = max(1, S(2))
        crest_behind: list[tuple[int, int]] = []
        crest_ahead: list[tuple[int, int]] = []

        for px in range(x_left, x_right, col_step):
            px_end = min(x_right, px + col_step)
            if use_static_full:
                u_mid = ((0.5 * (px + px_end)) - x_left) / float(plot_w)
                dm = max(0.0, min(climb_len_m, u_mid * climb_len_m))
            else:
                dm = win_a + (px - gx0) / max(1.0, gw) * window_m
                if dm < 0.0 or dm > climb_len_m:
                    continue
            e_norm = (ele_at_dist_fn(dm) - e_min) / e_span
            py = plot_bot - int(round((0.12 + 0.82 * e_norm) * plot_top_span))
            # Corner inset safety on very bottom pixels inside rounded well
            bot_y = plot_bot
            edge_dx = min(px - gx0, gx1 - px_end)
            if edge_dx < rad_well // 2:
                bot_y = min(plot_bot, gy1 - S(4))
            ga, gb = max(0.0, dm - 65.0), min(climb_len_m, dm + 65.0)
            gr = ((ele_at_dist_fn(gb) - ele_at_dist_fn(ga)) / max(1.0, gb - ga)) * 100.0
            behind = px <= cx
            if py < bot_y:
                d.rectangle(
                    [px, py, px_end, bot_y],
                    fill=slope_grade_color(gr, 1.0 if behind else 0.58, bg_rgb=PARCHMENT_WELL, vis=vis),
                )
            pt_x = x_left if px == x_left else (x_right if px_end == x_right else px)
            if behind or px <= cx + col_step:
                if px <= cx:
                    crest_behind.append((pt_x, py))
                elif crest_behind and crest_behind[-1][0] < cx:
                    crest_behind.append((cx, py))
            if px >= cx - col_step:
                crest_ahead.append((max(cx, pt_x), py))

        if len(crest_ahead) >= 2:
            d.line(crest_ahead, fill=_scale_alpha((88, 74, 60, 205), vis), width=max(1, S(1.8)), joint="curve")
        if len(crest_behind) >= 2:
            d.line(crest_behind, fill=esp, width=max(2, S(2.5)), joint="curve")

        # Re-stroke rounded well outline cleanly over profile edges
        d.rounded_rectangle(
            [gx0, gy0, gx1, gy1],
            radius=rad_well,
            outline=_scale_alpha((180, 166, 146, 255), vis),
            width=S(1.4),
        )

        if use_static_full:
            if show_flags:
                fx = x_right - S(4)
                cs = max(2, S(3.5))
                for r_i in range(2):
                    for c_i in range(2):
                        fc = esp if (r_i + c_i) % 2 == 0 else _scale_alpha((252, 249, 242, 255), vis)
                        d.rectangle(
                            [fx - 2 * cs + c_i * cs, plot_bot - S(10) + r_i * cs, fx - cs + c_i * cs, plot_bot - S(10) + (r_i + 1) * cs],
                            fill=fc,
                        )
        else:
            for idx_m, mark_d in enumerate((0.0, climb_len_m)):
                if win_a <= mark_d <= win_b:
                    mx_p = gx0 + int(round((mark_d - win_a) / window_m * gw))
                    if x_left <= mx_p <= x_right:
                        d.line([(mx_p, gy0 + S(6)), (mx_p, plot_bot)], fill=_scale_alpha((84, 70, 56, 220), vis), width=S(1.6))
                        if show_flags and idx_m == 1:
                            cs = max(2, S(3.5))
                            for r_i in range(2):
                                for c_i in range(2):
                                    fc = esp if (r_i + c_i) % 2 == 0 else _scale_alpha((252, 249, 242, 255), vis)
                                    d.rectangle([mx_p - cs + c_i * cs, plot_bot - S(10) + r_i * cs, mx_p + c_i * cs, plot_bot - S(10) + (r_i + 1) * cs], fill=fc)

        acc_dot = _scale_alpha((196, 30, 42, 255) if not is_descent_seg else (34, 112, 204, 255), vis)
        cur_e_norm = (ele_at_dist_fn(cur_d_m) - e_min) / e_span
        cur_py = plot_bot - int(round((0.12 + 0.82 * cur_e_norm) * plot_top_span))
        d.line([(cx, gy0 + S(23)), (cx, plot_bot)], fill=esp, width=max(2, S(2.3)))
        d.ellipse([cx - S(6.5), cur_py - S(6.5), cx + S(6.5), cur_py + S(6.5)], fill=_scale_alpha((252, 249, 242, 235), vis))
        d.ellipse([cx - S(4.2), cur_py - S(4.2), cx + S(4.2), cur_py + S(4.2)], fill=acc_dot, outline=esp, width=S(1.6))

        f_bub = load_apple_font("card_title", S(14.5), text=ele_pill)
        eb = d.textbbox((0, 0), ele_pill, font=f_bub)
        pw, ph = (eb[2] - eb[0]) + S(15), S(20)
        px0 = max(gx0 + S(4), min(gx1 - pw - S(4), cx - pw // 2))
        py0 = gy0 + S(3)
        d.rounded_rectangle([px0, py0, px0 + pw, py0 + ph], radius=ph // 2, fill=esp)
        d.text((px0 + S(7.5), py0 + S(2)), ele_pill, font=f_bub, fill=_scale_alpha((250, 246, 238, 255), vis))

    if not is_portrait:
        # ---------------- STYLE A: LANDSCAPE ALL-METRICS + CLIMBPRO ----------------
        unit_w, unit_h = int(round(564 * sc)), int(round(286 * sc))
        im, d, (sx0, sy0, sx1, sy1), pad_ss = draw_edge1040_parchment_chassis(
            unit_w, unit_h, ss=ss, portrait_chin=False, vis=vis, font_loader=load_apple_font
        )
        f_num = load_apple_font("card_title", S(48), text="0123456789.-+")
        f_unit = load_apple_font("card_title", S(14.5), text=f"{u_spd} {u_pwr} {u_hr} {u_gr}")
        f_seg = load_apple_font("card_title", S(14.5), text=title)
        f_meta = load_apple_font("card_subtitle", S(13.5), text=togo_inline)

        cols = [
            (spd_txt, u_spd, esp, None, False),
            (f"{cur_pwr_w:.0f}", u_pwr, p_col, p_col, False),
            (f"{cur_hr_bpm:.0f}", u_hr, h_col, h_col, True),
            (f"{cur_gr_pct:+.1f}", u_gr, g_col, None, False),
        ]
        sw = sx1 - sx0
        fracs = [0.0, 0.255, 0.50, 0.735, 1.0]
        row1_bot = sy0 + S(93)
        num_y, unit_y = sy0 + S(9), sy0 + S(67)
        for i, (val, unit, colr, zbar, is_hr) in enumerate(cols):
            cx0 = sx0 + int(round(fracs[i] * sw))
            cx1 = sx0 + int(round(fracs[i + 1] * sw))
            ccx = (cx0 + cx1) // 2
            if i > 0:
                d.line([(cx0, sy0 + S(5)), (cx0, row1_bot - S(5))], fill=div_c, width=S(1.4))
            if zbar is not None:
                d.rounded_rectangle([cx0 + S(6), sy0 + S(2), cx1 - S(6), sy0 + S(6)], radius=S(2), fill=zbar)
            vb = d.textbbox((0, 0), val, font=f_num)
            d.text((ccx - (vb[2] - vb[0]) // 2, num_y), val, font=f_num, fill=colr)
            if is_hr:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                uw = ub[2] - ub[0]
                ux = ccx - (S(16) + uw) // 2
                draw_heart_icon(d, ux + S(6), unit_y + S(8), S(6), h_col)
                d.text((ux + S(16), unit_y), unit, font=f_unit, fill=h_col)
            else:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                u_col = zbar if zbar else (g_col if i == 3 else umb)
                d.text((ccx - (ub[2] - ub[0]) // 2, unit_y), unit, font=f_unit, fill=u_col)

        d.line([(sx0 + S(4), row1_bot), (sx1 - S(4), row1_bot)], fill=div_c, width=S(1.5))
        in_pad = S(12)
        hy = row1_bot + S(6)
        acc_dot = _scale_alpha((196, 30, 42, 255) if not is_descent_seg else (34, 112, 204, 255), vis)
        d.ellipse([sx0 + in_pad, hy + S(4), sx0 + in_pad + S(8), hy + S(12)], fill=acc_dot)
        d.text((sx0 + in_pad + S(13), hy), title, font=f_seg, fill=esp)
        tb = d.textbbox((0, 0), togo_inline, font=f_meta)
        d.text((sx1 - in_pad - (tb[2] - tb[0]), hy + S(1)), togo_inline, font=f_meta, fill=umb)

        _draw_rolling_profile(d, sx0 + in_pad, hy + S(24), sx1 - in_pad, sy1 - S(10), show_flags=True)
    else:
        # ---------------- STYLE B: PORTRAIT GARMIN EDGE-1040 CLIMBPRO (IMG_0289.HEIC) ----------------
        unit_w, unit_h = int(round(272 * sc)), int(round(396 * sc))
        im, d, (sx0, sy0, sx1, sy1), pad_ss = draw_edge1040_parchment_chassis(
            unit_w, unit_h, ss=ss, portrait_chin=True, vis=vis, font_loader=load_apple_font
        )
        sw = sx1 - sx0
        mid_x = (sx0 + sx1) // 2

        # 1. Top dark ClimbPro banner (`▲ SEGMENT TITLE`)
        ban_h = S(26)
        ban_col = _scale_alpha((38, 44, 54, 255) if not is_descent_seg else (28, 62, 108, 255), vis)
        d.rounded_rectangle([sx0, sy0, sx1, sy0 + ban_h + S(6)], radius=S(8), fill=ban_col)
        d.rectangle([sx0, sy0 + ban_h, sx1, sy0 + ban_h + S(6)], fill=_scale_alpha(PARCHMENT_SCREEN, vis))
        f_ban = load_apple_font("card_title", S(12), text=title)
        short_t = title
        while len(short_t) > 10 and (d.textbbox((0, 0), short_t, font=f_ban)[2] - d.textbbox((0, 0), short_t, font=f_ban)[0]) > sw - S(22):
            short_t = " ".join(short_t.split()[:-1])
        bb = d.textbbox((0, 0), short_t, font=f_ban)
        d.text((mid_x - (bb[2] - bb[0]) // 2, sy0 + S(5)), short_t, font=f_ban, fill=_scale_alpha((248, 245, 238, 255), vis))

        # 2. Top ClimbPro summary row: `TO GO (mi)` | `REMAIN (±ft)` + `GRADE REMAIN`
        r1_y = sy0 + ban_h + S(4)
        f_top_num = load_apple_font("card_title", S(30), text="0123456789.+-")
        f_top_u = load_apple_font("card_title", S(11.5), text="MI FT КМ М TO GO REM")
        f_rem_gr = load_apple_font("card_subtitle", S(12), text="GRADE REMAIN УКЛОН 0123456789.+- %")

        for idx_c, (val_s, sub_s) in enumerate([
            (togo_val, f"{togo_u} TO GO" if not is_metric else f"{togo_u} ОСТ."),
            (rem_e_val, f"{rem_e_u} {'DESC' if is_descent_seg else 'ASC'}" if not is_metric else f"{rem_e_u} НАБОР"),
        ]):
            ax0 = sx0 if idx_c == 0 else mid_x
            ax1 = mid_x if idx_c == 0 else sx1
            ccx = (ax0 + ax1) // 2
            vb = d.textbbox((0, 0), val_s, font=f_top_num)
            d.text((ccx - (vb[2] - vb[0]) // 2, r1_y), val_s, font=f_top_num, fill=esp)
            ub = d.textbbox((0, 0), sub_s, font=f_top_u)
            d.text((ccx - (ub[2] - ub[0]) // 2, r1_y + S(34)), sub_s, font=f_top_u, fill=umb)

        d.line([(mid_x, r1_y + S(4)), (mid_x, r1_y + S(48))], fill=div_c, width=S(1.2))
        gr_rem_str = (f" УКЛОН ОСТ: {rem_grade_pct:+.1f}%" if is_metric else f"GRADE REMAIN:  {rem_grade_pct:+.1f}%").strip()
        gb = d.textbbox((0, 0), gr_rem_str, font=f_rem_gr)
        d.text((mid_x - (gb[2] - gb[0]) // 2, r1_y + S(53)), gr_rem_str, font=f_rem_gr, fill=umb)

        # 3. Middle ClimbPro Elevation Profile box (matching IMG_0289!)
        prof_y0 = r1_y + S(72)
        prof_y1 = sy1 - S(104)
        _draw_rolling_profile(d, sx0 + S(8), prof_y0, sx1 - S(8), prof_y1, show_flags=True)

        # 4. Bottom 2-cell primary ClimbPro row: `◢ GRADE` | `⚡ WATTS` (exact match to IMG_0289!)
        bot_div_y = prof_y1 + S(6)
        sec_strip_y = sy1 - S(24)
        d.line([(sx0 + S(4), bot_div_y), (sx1 - S(4), bot_div_y)], fill=div_c, width=S(1.4))
        d.line([(mid_x, bot_div_y + S(3)), (mid_x, sec_strip_y - S(3))], fill=div_c, width=S(1.4))

        f_bot_num = load_apple_font("card_title", S(36), text="0123456789.+-")
        f_bot_u = load_apple_font("card_title", S(12.5), text=f"{u_gr} {u_pwr}")

        # Left cell: Grade
        lcx = (sx0 + mid_x) // 2
        g_val = f"{cur_gr_pct:+.1f}"
        vb_g = d.textbbox((0, 0), g_val, font=f_bot_num)
        d.text((lcx - (vb_g[2] - vb_g[0]) // 2, bot_div_y + S(4)), g_val, font=f_bot_num, fill=g_col)
        ub_g = d.textbbox((0, 0), "%", font=f_bot_u)
        g_lbl = "УКЛОН %" if is_metric else "% GRADE"
        ub_gl = d.textbbox((0, 0), g_lbl, font=f_bot_u)
        gx_l = lcx - (S(14) + (ub_gl[2] - ub_gl[0])) // 2
        draw_slope_triangle(d, gx_l + S(5), bot_div_y + S(52), S(10), g_col, descent=cur_gr_pct < 0)
        d.text((gx_l + S(14), bot_div_y + S(45)), g_lbl, font=f_bot_u, fill=g_col)

        # Right cell: Power (with Xert zone top bar + lightning bolt!)
        rcx = (mid_x + sx1) // 2
        d.rounded_rectangle([mid_x + S(6), bot_div_y + S(2), sx1 - S(6), bot_div_y + S(5.5)], radius=S(2), fill=p_col)
        p_val = f"{cur_pwr_w:.0f}"
        vb_p = d.textbbox((0, 0), p_val, font=f_bot_num)
        d.text((rcx - (vb_p[2] - vb_p[0]) // 2, bot_div_y + S(4)), p_val, font=f_bot_num, fill=p_col)
        ub_p = d.textbbox((0, 0), u_pwr, font=f_bot_u)
        px_l = rcx - (S(13) + (ub_p[2] - ub_p[0])) // 2
        draw_bolt_icon(d, px_l + S(5), bot_div_y + S(52), S(11), p_col)
        d.text((px_l + S(13), bot_div_y + S(45)), u_pwr, font=f_bot_u, fill=p_col)

        # Compact bottom footer strip so HR (in Xert zone color) & Speed remain visible too!
        d.line([(sx0 + S(4), sec_strip_y), (sx1 - S(4), sec_strip_y)], fill=div_c, width=S(1.1))
        f_foot = load_apple_font("card_title", S(12.5), text=f"0123456789. {u_spd} {u_hr}")
        sp_foot = f"{spd_txt} {u_spd}"
        d.text((sx0 + S(12), sec_strip_y + S(4)), sp_foot, font=f_foot, fill=esp)
        hr_foot = f"{cur_hr_bpm:.0f} {u_hr}"
        hb = d.textbbox((0, 0), hr_foot, font=f_foot)
        hx = sx1 - S(12) - (hb[2] - hb[0])
        draw_heart_icon(d, hx - S(9), sec_strip_y + S(11), S(5), h_col)
        d.text((hx, sec_strip_y + S(4)), hr_foot, font=f_foot, fill=h_col)

    xy = resolve_hud_xy(position, unit_w, unit_h, cw, ch, mx, my)
    composite_supersampled(canvas, im, pad_ss, xy, ss=ss)
    return canvas


def prepare_course_map_basemap(
    gpx_points: list[dict[str, Any]],
    vw: int,
    vh: int,
    inset_px: int,
    allow_network_fetch: bool = False,
) -> tuple[Image.Image, list[tuple[float, float]]]:
    """Pre-stitch Esri shaded topo basemap + precompute projected `(x, y)` coordinates in `(0..vw, 0..vh)`."""
    import urllib.request
    from agvs_core.vintage_cards import (
        _mercator_px,
        _mercator_tile_xy,
        get_map_tile_cache_dir,
        render_shaded_topo_relief_fallback,
    )

    lats = [float(p["lat"]) for p in gpx_points]
    lons = [float(p["lon"]) for p in gpx_points]
    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)
    lat_span, lon_span = max(max_lat - min_lat, 0.008), max(max_lon - min_lon, 0.008)
    b_min_lat, b_max_lat = min_lat - 0.24 * lat_span, max_lat + 0.24 * lat_span
    b_min_lon, b_max_lon = min_lon - 0.24 * lon_span, max_lon + 0.24 * lon_span

    max_span = max(lat_span, lon_span)
    zoom = 14 if max_span <= 0.03 else (13 if max_span <= 0.10 else (12 if max_span <= 0.28 else (11 if max_span <= 0.55 else 10)))

    eff_cache = get_map_tile_cache_dir()
    tx0, ty0 = _mercator_tile_xy(b_max_lat, b_min_lon, zoom)
    tx1, ty1 = _mercator_tile_xy(b_min_lat, b_max_lon, zoom)
    tx0, ty0 = max(0, tx0 - 1), max(0, ty0 - 1)
    max_t = (1 << zoom) - 1
    tx1, ty1 = min(max_t, tx1 + 1), min(max_t, ty1 + 1)
    cols, rows = tx1 - tx0 + 1, ty1 - ty0 + 1
    stitched = Image.new("RGBA", (cols * 256, rows * 256), (239, 230, 213, 255))
    tile_count = 0
    if cols * rows <= 48:
        for ix, tx in enumerate(range(tx0, tx1 + 1)):
            for iy, ty in enumerate(range(ty0, ty1 + 1)):
                tf = eff_cache / f"esri_topo_{zoom}_{tx}_{ty}.jpg"
                if not tf.exists() and allow_network_fetch:
                    eff_cache.mkdir(parents=True, exist_ok=True)
                    url = f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{zoom}/{ty}/{tx}"
                    try:
                        req = urllib.request.Request(url, headers={"User-Agent": "AntigravityVideoStudio/3.3"})
                        with urllib.request.urlopen(req, timeout=3) as resp:
                            tf.write_bytes(resp.read())
                    except Exception:
                        pass
                if tf.exists():
                    try:
                        with Image.open(tf) as tim:
                            stitched.paste(tim.convert("RGBA"), (ix * 256, iy * 256))
                        tile_count += 1
                    except Exception:
                        pass

    def _to_stitch(la: float, lo: float) -> tuple[float, float]:
        px, py = _mercator_px(la, lo, zoom)
        return px - tx0 * 256.0, py - ty0 * 256.0

    cx0, cy0 = _to_stitch(b_max_lat, b_min_lon)
    cx1, cy1 = _to_stitch(b_min_lat, b_max_lon)
    cw_m, ch_m = max(1.0, cx1 - cx0), max(1.0, cy1 - cy0)
    t_asp = vw / max(1.0, float(vh))
    if (cw_m / ch_m) > t_asp:
        diff = cw_m / t_asp - ch_m
        cy0 -= diff / 2.0
        cy1 += diff / 2.0
    else:
        diff = ch_m * t_asp - cw_m
        cx0 -= diff / 2.0
        cx1 += diff / 2.0
    cw_m, ch_m = max(1.0, cx1 - cx0), max(1.0, cy1 - cy0)

    if tile_count >= max(1, (cols * rows) // 2) and cx0 >= 0 and cy0 >= 0 and cx1 <= stitched.width and cy1 <= stitched.height:
        basemap = stitched.crop((int(cx0), int(cy0), int(cx1), int(cy1))).resize((vw, vh), Image.Resampling.BICUBIC)
        tint = Image.new("RGB", (vw, vh), (244, 236, 222))
        basemap = ImageChops.multiply(basemap.convert("RGB"), tint).convert("RGBA")
    else:
        elev_samples = [(float(p["lat"]), float(p["lon"]), float(p.get("ele_m", float(p.get("ele", 0))))) for p in gpx_points]
        basemap = render_shaded_topo_relief_fallback(
            vw, vh, min_lat=b_min_lat, max_lat=b_max_lat, min_lon=b_min_lon, max_lon=b_max_lon, elev_samples=elev_samples
        )

    raw_xy = [((_to_stitch(float(p["lat"]), float(p["lon"]))[0] - cx0) / cw_m * vw,
               (_to_stitch(float(p["lat"]), float(p["lon"]))[1] - cy0) / ch_m * vh) for p in gpx_points]
    min_rx, max_rx = min(q[0] for q in raw_xy), max(q[0] for q in raw_xy)
    min_ry, max_ry = min(q[1] for q in raw_xy), max(q[1] for q in raw_xy)
    fit_k = min(1.0, max(20.0, vw - 2 * inset_px) / max(1e-3, max_rx - min_rx), max(20.0, vh - 2 * inset_px) / max(1e-3, max_ry - min_ry))
    mid_rx, mid_ry = 0.5 * (min_rx + max_rx), 0.5 * (min_ry + max_ry)
    vcx, vcy = vw / 2.0, vh / 2.0
    proj_xy = [((rx - mid_rx) * fit_k + vcx, (ry - mid_ry) * fit_k + vcy) for rx, ry in raw_xy]
    return basemap, proj_xy


def render_edge1040_course_map_frame(
    *,
    canvas_size: tuple[int, int],
    gpx_points: list[dict[str, Any]],
    cur_idx_float: float,
    scene_label: str,
    is_metric: bool = False,
    position: str = "top_right",
    basemap_bundle: tuple[Image.Image, list[tuple[float, float]]] | None = None,
    vis: float = 1.0,
    ss: int = 1,
    allow_network_fetch: bool = True,
) -> Image.Image:
    """Render one frame of the matching Silver-Rim Warm-Parchment Edge-1040 Dynamic Course Map Card."""
    from agvs_core.vintage_cards import load_apple_font, strip_unicode_emojis

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    if vis <= 0.01 or not gpx_points:
        return canvas

    sc = cw / 1920.0
    S = lambda v: max(1, int(round(v * sc * ss))) if v > 0 else 0  # noqa: E731

    unit_w, unit_h = int(round(384 * sc)), int(round(280 * sc))
    im, d, (sx0, sy0, sx1, sy1), pad_ss = draw_edge1040_parchment_chassis(
        unit_w, unit_h, ss=ss, portrait_chin=False, vis=vis, font_loader=load_apple_font
    )

    n_pts = len(gpx_points)
    f_idx = max(0.0, min(float(n_pts - 1), float(cur_idx_float)))
    i0 = int(math.floor(f_idx))
    i1 = min(n_pts - 1, i0 + 1)
    frac = f_idx - i0

    if is_metric:
        d0 = float(gpx_points[i0].get("dist_km", float(gpx_points[i0].get("dist_mi", 0.0)) * 1.609344))
        d1 = float(gpx_points[i1].get("dist_km", float(gpx_points[i1].get("dist_mi", 0.0)) * 1.609344))
        cur_d = d0 * (1.0 - frac) + d1 * frac
        tot_d = float(gpx_points[-1].get("dist_km", float(gpx_points[-1].get("dist_mi", 0.0)) * 1.609344))
        dist_txt = f"{cur_d:.1f} / {tot_d:.1f} КМ"
    else:
        d0 = float(gpx_points[i0].get("dist_mi", 0.0))
        d1 = float(gpx_points[i1].get("dist_mi", 0.0))
        cur_d = d0 * (1.0 - frac) + d1 * frac
        tot_d = float(gpx_points[-1].get("dist_mi", 0.0))
        dist_txt = f"{cur_d:.1f} / {tot_d:.1f} MI"

    clean_lbl = strip_unicode_emojis(scene_label).upper().strip()
    f_dist = load_apple_font("card_title", S(16.5), text=dist_txt)
    f_sub = load_apple_font("card_subtitle", S(12), text=clean_lbl)

    in_pad = S(12)
    hy = sy0 + S(8)
    db = d.textbbox((0, 0), dist_txt, font=f_dist)
    dist_w = db[2] - db[0]
    max_lbl_w = max(S(60), (sx1 - sx0 - 2 * in_pad) - dist_w - S(12))
    while len(clean_lbl) > 6 and (d.textbbox((0, 0), clean_lbl, font=f_sub)[2] - d.textbbox((0, 0), clean_lbl, font=f_sub)[0]) > max_lbl_w:
        clean_lbl = clean_lbl[:-2].rstrip() + "…"

    d.text((sx0 + in_pad, hy), clean_lbl, font=f_sub, fill=_scale_alpha(UMBER_INK, vis))
    d.text((sx1 - in_pad - dist_w, hy - S(2)), dist_txt, font=f_dist, fill=_scale_alpha((184, 58, 42, 255), vis))

    by = hy + S(20)
    bx0, bx1 = sx0 + in_pad, sx1 - in_pad
    d.rounded_rectangle([bx0, by, bx1, by + S(4.5)], radius=S(2), fill=_scale_alpha((216, 206, 190, 255), vis))
    prog = min(1.0, max(0.02, cur_d / max(0.1, tot_d)))
    d.rounded_rectangle([bx0, by, bx0 + int(round((bx1 - bx0) * prog)), by + S(4.5)], radius=S(2), fill=_scale_alpha((184, 58, 42, 255), vis))

    div_y = by + S(9)
    d.line([(sx0 + S(4), div_y), (sx1 - S(4), div_y)], fill=_scale_alpha(WARM_DIVIDER, vis), width=S(1.3))

    vx0, vy0 = sx0 + S(8), div_y + S(6)
    vx1, vy1 = sx1 - S(8), sy1 - S(8)
    vw, vh = vx1 - vx0, vy1 - vy0

    if basemap_bundle is None:
        basemap, proj_xy = prepare_course_map_basemap(gpx_points, vw, vh, S(22), allow_network_fetch=allow_network_fetch)
    else:
        basemap, proj_xy = basemap_bundle

    mask = Image.new("L", (vw, vh), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, vw - 1, vh - 1], radius=S(7), fill=int(round(255 * vis)))
    im.paste(basemap, (vx0, vy0), mask)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([vx0, vy0, vx1 - 1, vy1 - 1], radius=S(7), outline=_scale_alpha((184, 170, 150, 255), vis), width=S(1.2))

    stride = max(1, len(proj_xy) // 300)
    full_xy = [(vx0 + proj_xy[k][0], vy0 + proj_xy[k][1]) for k in range(0, len(proj_xy), stride)]
    if len(full_xy) >= 2:
        d.line(full_xy, fill=_scale_alpha((252, 249, 242, 235), vis), width=S(6), joint="curve")
        d.line(full_xy, fill=_scale_alpha((138, 124, 108, 210), vis), width=S(3.4), joint="curve")

    px = vx0 + (proj_xy[i0][0] * (1.0 - frac) + proj_xy[i1][0] * frac)
    py = vy0 + (proj_xy[i0][1] * (1.0 - frac) + proj_xy[i1][1] * frac)
    done_stride = max(1, (i0 + 1) // 220)
    done_xy = [(vx0 + proj_xy[k][0], vy0 + proj_xy[k][1]) for k in range(0, max(1, i0 + 1), done_stride)]
    done_xy.append((px, py))
    if len(done_xy) >= 2:
        d.line(done_xy, fill=_scale_alpha((252, 249, 242, 245), vis), width=S(7), joint="curve")
        d.line(done_xy, fill=_scale_alpha((184, 58, 42, 255), vis), width=S(4.5), joint="curve")

    st_x, st_y = vx0 + proj_xy[0][0], vy0 + proj_xy[0][1]
    d.ellipse([st_x - S(5.5), st_y - S(5.5), st_x + S(5.5), st_y + S(5.5)], fill=_scale_alpha((45, 106, 79, 255), vis), outline=_scale_alpha((252, 249, 242, 255), vis), width=S(2))

    d.ellipse([px - S(13), py - S(13), px + S(13), py + S(13)], fill=_scale_alpha((184, 58, 42, 85), vis))
    d.ellipse([px - S(7.5), py - S(7.5), px + S(7.5), py + S(7.5)], fill=_scale_alpha((184, 58, 42, 255), vis), outline=_scale_alpha((252, 249, 242, 255), vis), width=S(2.4))

    mx, my = int(round(46 * sc)), int(round(40 * sc))
    xy = resolve_hud_xy(position, unit_w, unit_h, cw, ch, mx, my)
    composite_supersampled(canvas, im, pad_ss, xy, ss=ss)
    return canvas
