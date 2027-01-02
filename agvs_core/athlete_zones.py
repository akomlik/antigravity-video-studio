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

# Official Xert "MPA & Power" Connect IQ 7-step daylight palette tuned for #F4EFE6 Warm Parchment:
#   - grey   : Recovery (< 70% LTP)
#   - blue   : Endurance / Below LTP (70% LTP .. LTP)
#   - green  : Tempo / Sweet Spot (Between LTP and TP)
#   - yellow : Threshold / Above TP (W > TP, TTE > 180s)
#   - orange : High Intensity (TTE <= 180s / ~3 min to exhaustion at live MPA)
#   - red    : Severe Intensity (TTE <= 30s to exhaustion approaching live MPA)
#   - purple : Breakthrough! (Power >= live MPA ceiling)
XERT_MPA_STEP_COLORS: dict[str, tuple[int, int, int, int]] = {
    "grey":   (108, 114, 122, 255),  # Recovery / Coasting
    "blue":   (0, 114, 206, 255),    # Below LTP (Xert Connect IQ Blue)
    "green":  (18, 154, 66, 255),    # LTP -> TP (Xert Connect IQ Green)
    "yellow": (224, 166, 0, 255),    # Just above TP (Xert Connect IQ Yellow-Gold)
    "orange": (234, 102, 0, 255),    # <= 180s TTE (Xert Connect IQ Orange)
    "red":    (216, 24, 34, 255),    # <= 30s TTE (Xert Connect IQ Red)
    "purple": (148, 24, 192, 255),   # >= MPA Breakthrough (Xert Connect IQ Purple)
}

# Legacy alias mapping Z1..Z5c -> Xert 7-step palette for backward compatibility
XERT_CHAPPEL_ZONE_COLORS: dict[str, tuple[int, int, int, int]] = {
    "Z1":  XERT_MPA_STEP_COLORS["grey"],
    "Z2":  XERT_MPA_STEP_COLORS["blue"],
    "Z3":  XERT_MPA_STEP_COLORS["green"],
    "Z4":  XERT_MPA_STEP_COLORS["yellow"],
    "Z5a": XERT_MPA_STEP_COLORS["orange"],
    "Z5b": XERT_MPA_STEP_COLORS["red"],
    "Z5c": XERT_MPA_STEP_COLORS["purple"],
    **XERT_MPA_STEP_COLORS,
}

DEFAULT_ATHLETE_ZONES: dict[str, Any] = {
    "source": "Health_Fitness_Profile",
    "ftp_w": 198.0,
    "ltp_w": 151.0,
    "hie_j": 19000.0,
    "pp_w": 821.0,
    "lthr_bpm": 134.0,
    "max_hr_bpm": 157.0,
}

ATHLETE_ZONES_CACHE_PATH = Path.home() / ".config" / "antigravity_studio" / "athlete_zones.json"


def _scale_alpha(rgba: tuple[int, int, int, int], mult: float) -> tuple[int, int, int, int]:
    return (rgba[0], rgba[1], rgba[2], max(0, min(255, int(round(rgba[3] * mult)))))


def sync_athlete_zones_from_markdown(md_text: str, save_cache: bool = True) -> dict[str, Any]:
    """Parse live Xert Fitness Signature (TP, LTP, HIE, PP) + LTHR & Max HR from `Health_Fitness_Profile`."""
    zones = dict(DEFAULT_ATHLETE_ZONES)
    m_ftp = re.search(r"Threshold Power \(TP / FTP\):\*\*\s*(\d+(?:\.\d+)?)\s*W", md_text)
    if m_ftp:
        zones["ftp_w"] = float(m_ftp.group(1))
    m_ltp = re.search(r"Lower Threshold Power \(LTP\):\*\*\s*(\d+(?:\.\d+)?)\s*W", md_text)
    if m_ltp:
        zones["ltp_w"] = float(m_ltp.group(1))
    m_hie = re.search(r"High Intensity Energy \(HIE\):\*\*\s*(\d+(?:\.\d+)?)\s*kJ", md_text)
    if m_hie:
        zones["hie_j"] = float(m_hie.group(1)) * 1000.0
    m_pp = re.search(r"Peak Power \(PP\):\*\*\s*(\d+(?:\.\d+)?)\s*W", md_text)
    if m_pp:
        zones["pp_w"] = float(m_pp.group(1))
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
    """Return cached `Health_Fitness_Profile` Xert signature & HR thresholds."""
    if ATHLETE_ZONES_CACHE_PATH.exists():
        try:
            data = json.loads(ATHLETE_ZONES_CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("ftp_w"):
                return {**DEFAULT_ATHLETE_ZONES, **data}
        except Exception:
            pass
    return dict(DEFAULT_ATHLETE_ZONES)


def annotate_gpx_with_xert_mpa(
    gpx_points: list[dict[str, Any]],
    *,
    tp_w: float | None = None,
    hie_j: float | None = None,
    pp_w: float | None = None,
) -> None:
    """Integrate 1 Hz Xert reserve & Maximal Power Available (`xert_mpa_w`) in-place across a ride GPX."""
    if not gpx_points:
        return
    zones = load_athlete_zones()
    tp = float(tp_w or zones.get("ftp_w", 198.0))
    hie = max(5000.0, float(hie_j or zones.get("hie_j", 19000.0)))
    pp = max(tp + 150.0, float(pp_w or zones.get("pp_w", 821.0)))

    h_rem = hie
    prev_t: float | None = None
    recent_pwr: list[tuple[float, float]] = []  # (timestamp_s, watts) within trailing 3s Garmin window
    for idx_p, pt in enumerate(gpx_points):
        p_inst = float(pt.get("pwr") or pt.get("power") or 0.0)
        t_obj = pt.get("time")
        t_s = t_obj.timestamp() if hasattr(t_obj, "timestamp") else float(pt.get("t_s", idx_p))
        raw_dt = 1.0 if prev_t is None else max(0.2, t_s - prev_t)
        prev_t = t_s

        # Reset 3s rolling buffer across auto-pause stops (> 3.0s) and keep trailing 3 samples ([t-2s .. t])
        if raw_dt > 3.0:
            recent_pwr.clear()
        recent_pwr.append((t_s, p_inst))
        recent_pwr = [(ts_w, pw_v) for ts_w, pw_v in recent_pwr if (t_s - ts_w) <= 2.5][-3:]
        pt["pwr_3s"] = round(sum(pw_v for _, pw_v in recent_pwr) / max(1, len(recent_pwr)), 1)

        # Account for Garmin Auto-Pause rest stops (raw_dt > 3.0s at 0 W) so HIE/MPA recovers realistically!
        if raw_dt > 3.0:
            rest_s = min(3600.0, raw_dt - 1.0)
            tau_rest = 55.0
            h_rem = hie - (hie - h_rem) * math.exp(-rest_s / tau_rest)
            dt_s = 1.0
        else:
            dt_s = raw_dt

        # Baron Biosystems Xert concave MPA-reserve curve: MPA stays near PP at light depletion
        # and curves downward steeply as HIE approaches exhaustion (matching real Xert Activity Zoom!).
        dep_frac = max(0.0, min(1.0, (hie - h_rem) / hie))
        mpa = pp - (pp - tp) * (dep_frac ** 1.85)
        pt["xert_mpa_w"] = round(mpa, 1)
        pt["xert_h_rem_j"] = round(h_rem, 1)

        if p_inst > tp:
            h_rem = max(0.0, h_rem - (p_inst - tp) * dt_s)
        else:
            # Xert below-TP replenishment: proportional to (TP - P) so 1-2 min of Z1/Z2 restores brief accelerations
            tau = max(42.0, hie / (2.2 * max(18.0, tp - p_inst)))
            h_rem = min(hie, h_rem + (hie - h_rem) * (1.0 - math.exp(-dt_s / tau)))


def xert_power_step_key(
    w: float,
    *,
    tp_w: float | None = None,
    ltp_w: float | None = None,
    hie_j: float | None = None,
    pp_w: float | None = None,
    mpa_w: float | None = None,
) -> str:
    """Official Xert `MPA & Power` Connect IQ 7-step power color classifier:
      - `grey`   : Recovery (< 70% LTP)
      - `blue`   : Below LTP (70% LTP .. LTP)
      - `green`  : Between LTP and TP (LTP < W <= TP)
      - `yellow` : Above TP with > 180s Time-To-Exhaustion
      - `orange` : High intensity — <= 180s (~3 min) until exhaustion at current MPA
      - `red`    : Severe intensity — <= 30s until exhaustion approaching MPA
      - `purple` : Breakthrough — Power >= current MPA ceiling!
    """
    zones = load_athlete_zones()
    tp = float(tp_w or zones.get("ftp_w", 198.0))
    ltp = float(ltp_w or zones.get("ltp_w", round(0.7626 * tp, 1)))
    if ltp_w is None and tp_w is not None and abs(tp - float(zones.get("ftp_w", 198.0))) > 1.0:
        ltp = float(zones.get("ltp_w", 151.0)) * (tp / float(zones.get("ftp_w", 198.0)))
    hie = max(5000.0, float(hie_j or zones.get("hie_j", 19000.0)))
    pp = max(tp + 150.0, float(pp_w or zones.get("pp_w", 821.0)))
    eff_mpa = float(mpa_w) if (mpa_w is not None and float(mpa_w) > tp) else pp

    if w < 0.70 * ltp:
        return "grey"
    if w <= ltp:
        return "blue"
    if w <= tp:
        return "green"
    if w >= eff_mpa - 0.5:
        return "purple"

    # Exact Xert reserve-limited Time-To-Exhaustion (seconds until MPA drops to W)
    tte_s = (hie / max(1.0, w - tp)) * ((eff_mpa - w) / max(1.0, pp - tp))
    if tte_s <= 30.0:
        return "red"
    if tte_s <= 180.0:
        return "orange"
    return "yellow"


def xert_hr_step_key(
    bpm: float,
    *,
    lthr_bpm: float | None = None,
    max_hr_bpm: float | None = None,
) -> str:
    """Matching 7-step Xert color progression for Heart Rate (`LTHR` <-> `TP`, `Max HR` <-> `MPA`)."""
    zones = load_athlete_zones()
    lthr = float(lthr_bpm or zones.get("lthr_bpm", 134.0))
    max_hr = max(lthr + 12.0, float(max_hr_bpm or zones.get("max_hr_bpm", 157.0)))
    sc = lthr / 134.0
    if bpm < 103.0 * sc:
        return "grey"
    if bpm <= 119.4 * sc:
        return "blue"
    if bpm < lthr - 0.5:
        return "green"
    if bpm >= max_hr - 0.5:
        return "purple"
    above_span = max(8.0, max_hr - lthr)
    frac = (bpm - lthr) / above_span
    if frac >= 0.68:
        return "red"
    if frac >= 0.34:
        return "orange"
    return "yellow"


def power_zone_key(w: float, ftp_w: float | None = None, mpa_w: float | None = None) -> str:
    return xert_power_step_key(w, tp_w=ftp_w, mpa_w=mpa_w)


def hr_zone_key(bpm: float, lthr_bpm: float | None = None, max_hr_bpm: float | None = None) -> str:
    return xert_hr_step_key(bpm, lthr_bpm=lthr_bpm, max_hr_bpm=max_hr_bpm)


def xert_zone_color(zone_key: str, vis: float = 1.0) -> tuple[int, int, int, int]:
    return _scale_alpha(XERT_CHAPPEL_ZONE_COLORS.get(zone_key, XERT_MPA_STEP_COLORS["grey"]), vis)


def _draw_xert_metric_text(
    d: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    *,
    font: Any,
    fill: tuple[int, int, int, int],
    step_key: str | None = None,
    stroke_px: int = 0,
    vis: float = 1.0,
) -> None:
    """Draw metric numerals with a crisp subtle warm-amber edge on `yellow` so Xert Yellow pops on light parchment."""
    if step_key == "yellow" and stroke_px > 0:
        d.text(
            xy,
            text,
            font=font,
            fill=fill,
            stroke_width=max(1, stroke_px),
            stroke_fill=_scale_alpha((124, 86, 0, 220), vis),
        )
    else:
        d.text(xy, text, font=font, fill=fill)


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
    mpa_val = float(pt["xert_mpa_w"]) if pt.get("xert_mpa_w") is not None else None

    pz = power_zone_key(pwr_val, eff_ftp, mpa_w=mpa_val)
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
            (f"{spd_val:.1f}", u_spd, ESPRESSO_INK, None, False, None),
            (f"{pwr_val:.0f}", u_pwr, p_col, p_col, False, pz),
            (f"{hr_val:.0f}", u_hr, h_col, h_col, True, hz),
            (f"{ele_val:.0f}", u_ele, ESPRESSO_INK, None, False, None),
        ]
        sw = sx1 - sx0
        fracs = [0.0, 0.255, 0.50, 0.735, 1.0]
        num_y, unit_y = sy0 + S(9), sy0 + S(67)
        for i, (val, unit, colr, zbar, is_hr, skey) in enumerate(cols):
            cx0 = sx0 + int(round(fracs[i] * sw))
            cx1 = sx0 + int(round(fracs[i + 1] * sw))
            ccx = (cx0 + cx1) // 2
            if i > 0:
                d.line([(cx0, sy0 + S(5)), (cx0, sy1 - S(5))], fill=WARM_DIVIDER, width=max(1, S(1.4)))
            if zbar is not None:
                d.rounded_rectangle([cx0 + S(6), sy0 + S(2), cx1 - S(6), sy0 + S(6)], radius=max(1, S(2)), fill=zbar)
            vb = d.textbbox((0, 0), val, font=f_num)
            _draw_xert_metric_text(d, (ccx - (vb[2] - vb[0]) // 2, num_y), val, font=f_num, fill=colr, step_key=skey, stroke_px=S(0.9))
            if is_hr:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                uw = ub[2] - ub[0]
                ux = ccx - (S(16) + uw) // 2
                draw_heart_icon(d, ux + S(6), unit_y + S(8), S(6), h_col)
                _draw_xert_metric_text(d, (ux + S(16), unit_y), unit, font=f_unit, fill=h_col, step_key=skey, stroke_px=S(0.6))
            else:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                _draw_xert_metric_text(d, (ccx - (ub[2] - ub[0]) // 2, unit_y), unit, font=f_unit, fill=zbar if zbar else UMBER_INK, step_key=skey, stroke_px=S(0.6))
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
    cur_avg_pwr_w: float | None = None,
    cur_hr_bpm: float = 0.0,
    cur_gr_pct: float = 0.0,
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
    cur_mpa_w: float | None = None,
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

    eff_avg_pwr = float(cur_avg_pwr_w) if cur_avg_pwr_w is not None else float(cur_pwr_w)
    pz = power_zone_key(cur_pwr_w, eff_ftp, mpa_w=cur_mpa_w)
    apz = power_zone_key(eff_avg_pwr, eff_ftp, mpa_w=cur_mpa_w)
    hz = hr_zone_key(cur_hr_bpm, eff_lthr)
    p_col = xert_zone_color(pz, vis)
    ap_col = xert_zone_color(apz, vis)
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
        u_pwr, u_avg_pwr, u_hr, u_gr = "ВАТТ", "СР. ВТ", "УД/М", "% УКЛОН"
        ele_pill = f"{cur_ele_m:.0f} м"
        togo_val, togo_u = f"{to_go_m / 1000.0:.2f}", "КМ"
        rem_e_val, rem_e_u = f"{rem_ele_m:+.0f}", "М"
        togo_inline = f"{rem_ele_m:+.0f} м  ·  {to_go_m / 1000.0:.2f} км"
    else:
        spd_txt, u_spd = f"{cur_spd_mph:.1f}", "MPH"
        u_pwr, u_avg_pwr, u_hr, u_gr = "WATTS", "AVG W", "BPM", "% GRADE"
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
        # ---------------- STYLE A: LANDSCAPE ALL-METRICS (WITH LIVE LAP AVG W!) + CLIMBPRO ----------------
        unit_w, unit_h = int(round(656 * sc)), int(round(286 * sc))
        im, d, (sx0, sy0, sx1, sy1), pad_ss = draw_edge1040_parchment_chassis(
            unit_w, unit_h, ss=ss, portrait_chin=False, vis=vis, font_loader=load_apple_font
        )
        f_num = load_apple_font("card_title", S(45), text="0123456789.-+")
        f_unit = load_apple_font("card_title", S(14.0), text=f"{u_spd} {u_pwr} {u_avg_pwr} {u_hr} {u_gr}")
        f_seg = load_apple_font("card_title", S(14.5), text=title)
        f_meta = load_apple_font("card_subtitle", S(13.5), text=togo_inline)

        cols = [
            (spd_txt, u_spd, esp, None, False, None),
            (f"{cur_pwr_w:.0f}", u_pwr, p_col, p_col, False, pz),
            (f"{eff_avg_pwr:.0f}", u_avg_pwr, ap_col, ap_col, False, apz),
            (f"{cur_hr_bpm:.0f}", u_hr, h_col, h_col, True, hz),
            (f"{cur_gr_pct:+.1f}", u_gr, g_col, None, False, None),
        ]
        sw = sx1 - sx0
        fracs = [0.0, 0.205, 0.398, 0.590, 0.785, 1.0]
        row1_bot = sy0 + S(93)
        num_y, unit_y = sy0 + S(10), sy0 + S(67)
        for i, (val, unit, colr, zbar, is_hr, skey) in enumerate(cols):
            cx0 = sx0 + int(round(fracs[i] * sw))
            cx1 = sx0 + int(round(fracs[i + 1] * sw))
            ccx = (cx0 + cx1) // 2
            if i > 0:
                d.line([(cx0, sy0 + S(5)), (cx0, row1_bot - S(5))], fill=div_c, width=S(1.4))
            if zbar is not None:
                d.rounded_rectangle([cx0 + S(6), sy0 + S(2), cx1 - S(6), sy0 + S(6)], radius=S(2), fill=zbar)
            vb = d.textbbox((0, 0), val, font=f_num)
            _draw_xert_metric_text(d, (ccx - (vb[2] - vb[0]) // 2, num_y), val, font=f_num, fill=colr, step_key=skey, stroke_px=S(0.9), vis=vis)
            if is_hr:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                uw = ub[2] - ub[0]
                ux = ccx - (S(15) + uw) // 2
                draw_heart_icon(d, ux + S(5.5), unit_y + S(7.5), S(5.5), h_col)
                _draw_xert_metric_text(d, (ux + S(15), unit_y), unit, font=f_unit, fill=h_col, step_key=skey, stroke_px=S(0.6), vis=vis)
            else:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                u_col = zbar if zbar else (g_col if i == 4 else umb)
                _draw_xert_metric_text(d, (ccx - (ub[2] - ub[0]) // 2, unit_y), unit, font=f_unit, fill=u_col, step_key=skey, stroke_px=S(0.6), vis=vis)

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


def xert_power_smooth_fill_color(
    w: float,
    *,
    tp_w: float,
    ltp_w: float,
    hie_j: float,
    pp_w: float,
    mpa_w: float,
    blend: float = 1.0,
    bg_rgb: tuple[int, int, int] = PARCHMENT_WELL,
    vis: float = 1.0,
) -> tuple[int, int, int, int]:
    """Continuous Xert `MPA & Power` area-fill color (matching Xert Activity Zoom 1s power chart)."""
    c_grey = (138, 145, 154)
    c_blue = (38, 136, 232)
    c_green = (34, 188, 74)
    c_yellow = (242, 198, 22)
    c_orange = (244, 114, 12)
    c_red = (228, 32, 26)
    c_purple = (152, 24, 198)

    def _lerp_rgb(a: tuple[int, int, int], b: tuple[int, int, int], u: float) -> tuple[int, int, int]:
        u_c = max(0.0, min(1.0, u))
        return (
            int(round(a[0] + (b[0] - a[0]) * u_c)),
            int(round(a[1] + (b[1] - a[1]) * u_c)),
            int(round(a[2] + (b[2] - a[2]) * u_c)),
        )

    eff_mpa = max(tp_w + 40.0, mpa_w if mpa_w > tp_w else pp_w)
    if w <= 0.65 * ltp_w:
        base = c_grey
    elif w <= 0.94 * ltp_w:
        base = _lerp_rgb(c_grey, c_blue, (w - 0.65 * ltp_w) / max(1.0, 0.29 * ltp_w))
    elif w <= 0.52 * (ltp_w + tp_w):
        lo_w = 0.94 * ltp_w
        hi_w = max(lo_w + 1.0, 0.52 * (ltp_w + tp_w))
        base = _lerp_rgb(c_blue, c_green, (w - lo_w) / (hi_w - lo_w))
    elif w <= tp_w:
        base = c_green
    elif w >= eff_mpa - 0.5:
        base = c_purple
    else:
        tte_s = (hie_j / max(1.0, w - tp_w)) * ((eff_mpa - w) / max(1.0, pp_w - tp_w))
        if tte_s >= 300.0:
            base = _lerp_rgb(c_green, c_yellow, min(1.0, (w - tp_w) / max(8.0, 0.14 * tp_w)))
        elif tte_s >= 150.0:
            base = _lerp_rgb(c_yellow, c_orange, (300.0 - tte_s) / 150.0)
        elif tte_s >= 28.0:
            base = _lerp_rgb(c_orange, c_red, (150.0 - tte_s) / 122.0)
        else:
            gap_to_mpa = eff_mpa - w
            if gap_to_mpa < 22.0:
                base = _lerp_rgb(c_red, c_purple, (22.0 - gap_to_mpa) / 22.0)
            else:
                base = c_red

    b_k = max(0.0, min(1.0, blend))
    rgb = (
        int(round(bg_rgb[0] + (base[0] - bg_rgb[0]) * b_k)),
        int(round(bg_rgb[1] + (base[1] - bg_rgb[1]) * b_k)),
        int(round(bg_rgb[2] + (base[2] - bg_rgb[2]) * b_k)),
    )
    return _scale_alpha((*rgb, 255), vis)


def _format_interval_span_label(sec: float, is_metric: bool = False) -> str:
    s = max(1, int(round(sec)))
    u_s = "с" if is_metric else "s"
    if s <= 90:
        return f"{s}{u_s}"
    m, rem = divmod(s, 60)
    if rem == 0:
        return f"{m}{'м' if is_metric else 'm'}"
    return f"{m}:{rem:02d}"


def render_edge1040_sprint_hud_frame(
    *,
    canvas_size: tuple[int, int],
    layout: str = "landscape",  # "landscape" | "portrait"
    title: str,
    is_metric: bool,
    cur_spd_mph: float,
    cur_pwr_w: float,
    cur_lap_avg_w: float | None,
    cur_peak_w: float,
    cur_peak_mpa_w: float | None = None,
    cur_hr_bpm: float,
    cur_mpa_w: float,
    cur_s: float,
    cur_q_s: float,
    total_s: float,
    lap_in_s: float,
    lap_out_s: float,
    pwr_at_s_fn: Any,
    mpa_at_s_fn: Any,
    y_max_w: float,
    position: str = "bottom_right",
    ftp_w: float | None = None,
    lthr_bpm: float | None = None,
    vis: float = 1.0,
    ss: int = 1,
) -> Image.Image:
    """Render one frame of the generic Edge-1040 Xert Sprint / Timed-Interval Power-Over-Time HUD.

    Displays `[0 .. total_s]` (e.g. `5s pre + 10s sprint + 5s post = 20s`, or `5s + 60s + 5s = 70s`)
    with 1s Xert-colored power fill, purple `MPA(t)` ceiling curve, dashed red `TP` line, two vertical
    lap-marker lines at `lap_in_s` and `lap_out_s` (with hatched pre/post margins), and a live 30 fps playhead.
    """
    from agvs_core.vintage_cards import load_apple_font

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    if vis <= 0.01:
        return canvas

    sc = cw / 1920.0
    S = lambda v: max(1, int(round(v * sc * ss))) if v > 0 else 0  # noqa: E731

    zones = load_athlete_zones()
    eff_ftp = float(ftp_w or zones["ftp_w"])
    eff_ltp = float(zones.get("ltp_w", round(0.7626 * eff_ftp, 1))) * (eff_ftp / float(zones["ftp_w"]))
    eff_hie = float(zones.get("hie_j", 19000.0))
    eff_pp = float(zones.get("pp_w", 821.0))
    eff_lthr = float(lthr_bpm or zones["lthr_bpm"])

    pz = power_zone_key(cur_pwr_w, eff_ftp, mpa_w=cur_mpa_w)
    pkz = power_zone_key(cur_peak_w, eff_ftp, mpa_w=(cur_peak_mpa_w if cur_peak_mpa_w is not None else cur_mpa_w))
    hz = hr_zone_key(cur_hr_bpm, eff_lthr)
    p_col = xert_zone_color(pz, vis)
    pk_col = xert_zone_color(pkz, vis)
    h_col = xert_zone_color(hz, vis)
    esp = _scale_alpha(ESPRESSO_INK, vis)
    umb = _scale_alpha(UMBER_INK, vis)
    div_c = _scale_alpha(WARM_DIVIDER, vis)

    if cur_lap_avg_w is not None:
        lapz = power_zone_key(cur_lap_avg_w, eff_ftp, mpa_w=cur_mpa_w)
        lap_col = xert_zone_color(lapz, vis)
        lap_zbar: tuple[int, int, int, int] | None = lap_col
        lap_val_txt = f"{cur_lap_avg_w:.0f}"
    else:
        lapz = None
        lap_col = umb
        lap_zbar = None
        lap_val_txt = "--"

    if is_metric:
        spd_txt, u_spd = f"{cur_spd_mph * 1.609344:.1f}", "КМ/Ч"
        u_pwr, u_lap, u_pk, u_hr = "ВАТТ 1С", "СР. КРУГ", "ПИК ВТ", "УД/М"
    else:
        spd_txt, u_spd = f"{cur_spd_mph:.1f}", "MPH"
        u_pwr, u_lap, u_pk, u_hr = "1S WATTS", "LAP AVG", "PEAK W", "BPM"

    has_lap_markers = (lap_in_s > 0.25) or (lap_out_s < total_s - 0.25)
    interval_d = max(1.0, lap_out_s - lap_in_s)
    end_tag_txt = _format_interval_span_label(interval_d, is_metric=is_metric)
    start_tag_txt = "0с" if is_metric else "0s"

    if has_lap_markers and cur_q_s < lap_in_s - 0.05:
        rem_pre = max(1, int(math.ceil(lap_in_s - cur_q_s)))
        phase_txt = f"РАЗГОН -{rem_pre}с" if is_metric else f"LEAD-IN -{rem_pre}s"
    elif has_lap_markers and cur_q_s > lap_out_s + 0.05:
        post_e = max(1, int(round(cur_q_s - lap_out_s)))
        phase_txt = f"ВЫКАТ +{post_e}с" if is_metric else f"RECOVERY +{post_e}s"
    else:
        elap = max(0.0, min(interval_d, cur_q_s - lap_in_s))
        elap_i = int(round(elap))
        tot_i = max(1, int(round(interval_d)))
        if tot_i <= 90:
            u_s = "с" if is_metric else "s"
            t_pair = f"{elap_i:02d}{u_s} / {tot_i}{u_s}"
        else:
            t_pair = f"{elap_i // 60}:{elap_i % 60:02d} / {tot_i // 60}:{tot_i % 60:02d}"
        phase_txt = f"ИНТЕРВАЛ {t_pair}" if is_metric else f"LAP {t_pair}"

    is_portrait = str(layout or "landscape").strip().lower() == "portrait"
    mx, my = int(round(46 * sc)), int(round(40 * sc))
    eff_ymax = max(eff_ftp * 1.8, y_max_w)

    def _draw_power_time_plot(d: ImageDraw.ImageDraw, gx0: int, gy0: int, gx1: int, gy1: int) -> None:
        gw, gh = gx1 - gx0, gy1 - gy0
        rad_well = S(8)
        d.rounded_rectangle(
            [gx0, gy0, gx1, gy1],
            radius=rad_well,
            fill=_scale_alpha((*PARCHMENT_WELL, 255), vis),
        )

        pad_in = S(2)
        x_left = gx0 + pad_in
        x_right = gx1 - pad_in
        plot_w = max(1, x_right - x_left)
        plot_bot = gy1 - S(2)
        plot_top = gy0 + S(5)
        plot_h = max(10, plot_bot - plot_top)

        def _x_at(sec: float) -> int:
            u = max(0.0, min(1.0, sec / max(1.0, total_s)))
            return x_left + int(round(u * plot_w))

        def _y_at_w(watts: float) -> int:
            u = max(0.0, min(1.0, watts / eff_ymax))
            return plot_bot - int(round(u * plot_h))

        x_in = _x_at(lap_in_s)
        x_out = _x_at(lap_out_s)
        cx = _x_at(cur_s)

        # 1. Xert-style diagonal hatching in the pre-lap (`0..lap_in_s`) and post-lap (`lap_out_s..total_s`) padding margins
        if has_lap_markers:
            margin_tint = _scale_alpha((220, 211, 196, 185), vis)
            hatch_col = _scale_alpha((176, 165, 148, 138), vis)
            step_h = max(4, S(7))
            for band_x0, band_x1 in ((x_left, x_in), (x_out, x_right)):
                if band_x1 - band_x0 > S(3):
                    band_layer = Image.new("RGBA", (band_x1 - band_x0, gy1 - gy0), (0, 0, 0, 0))
                    bd = ImageDraw.Draw(band_layer)
                    bd.rectangle([0, 0, band_x1 - band_x0, gy1 - gy0], fill=margin_tint)
                    bw_loc, bh_loc = band_x1 - band_x0, gy1 - gy0
                    for offset in range(-bh_loc, bw_loc + bh_loc, step_h):
                        bd.line([(offset, bh_loc), (offset + bh_loc, 0)], fill=hatch_col, width=max(1, S(1.1)))
                    im.alpha_composite(band_layer, (band_x0, gy0))

        for frac in (0.28, 0.56, 0.82):
            gy_l = gy0 + int(round(frac * gh))
            d.line([(gx0 + S(5), gy_l), (gx1 - S(5), gy_l)], fill=_scale_alpha((208, 196, 178, 185), vis), width=S(1))

        # 2. Continuous Xert 1s power area fill + crisp top power polyline
        col_step = max(1, S(2))
        trace_behind: list[tuple[int, int]] = []
        trace_ahead: list[tuple[int, int]] = []
        mpa_pts: list[tuple[int, int]] = []

        for px in range(x_left, x_right, col_step):
            px_end = min(x_right, px + col_step)
            u_mid = ((0.5 * (px + px_end)) - x_left) / float(plot_w)
            t_sec = max(0.0, min(total_s, u_mid * total_s))
            pw_v = max(0.0, float(pwr_at_s_fn(t_sec)))
            mpa_v = max(eff_ftp + 40.0, float(mpa_at_s_fn(t_sec)))
            py = _y_at_w(pw_v)
            py_mpa = _y_at_w(mpa_v)
            pt_x = x_left if px == x_left else (x_right if px_end == x_right else px)
            mpa_pts.append((pt_x, py_mpa))

            bot_y = plot_bot
            edge_dx = min(px - gx0, gx1 - px_end)
            if edge_dx < rad_well // 2:
                bot_y = min(plot_bot, gy1 - S(4))

            behind = px <= cx
            if py < bot_y and pw_v > 2.0:
                fill_c = xert_power_smooth_fill_color(
                    pw_v,
                    tp_w=eff_ftp,
                    ltp_w=eff_ltp,
                    hie_j=eff_hie,
                    pp_w=eff_pp,
                    mpa_w=mpa_v,
                    blend=0.96 if behind else 0.50,
                    bg_rgb=PARCHMENT_WELL,
                    vis=vis,
                )
                d.rectangle([px, py, px_end, bot_y], fill=fill_c)

            if behind or px <= cx + col_step:
                if px <= cx:
                    trace_behind.append((pt_x, py))
                elif trace_behind and trace_behind[-1][0] < cx:
                    trace_behind.append((cx, py))
            if px >= cx - col_step:
                trace_ahead.append((max(cx, pt_x), py))

        mpa_pts.append((x_right, _y_at_w(max(eff_ftp + 40.0, float(mpa_at_s_fn(total_s))))))

        if len(trace_ahead) >= 2:
            d.line(trace_ahead, fill=_scale_alpha((88, 74, 60, 190), vis), width=max(1, S(1.6)), joint="curve")
        if len(trace_behind) >= 2:
            d.line(trace_behind, fill=esp, width=max(2, S(2.3)), joint="curve")

        # 3. Dashed Red Threshold Power (`TP`) horizontal line + purple `MPA` ceiling curve
        y_tp = _y_at_w(eff_ftp)
        tp_col = _scale_alpha((196, 30, 42, 195), vis)
        dash_w, gap_w = max(3, S(6)), max(2, S(4))
        for dx_p in range(x_left + S(24), x_right - S(4), dash_w + gap_w):
            d.line([(dx_p, y_tp), (min(x_right - S(4), dx_p + dash_w), y_tp)], fill=tp_col, width=max(1, S(1.3)))
        f_ref = load_apple_font("card_title", S(10.5), text="MPA TP ПМ")
        d.text((x_left + S(5), max(gy0 + S(16), y_tp - S(12))), "TP", font=f_ref, fill=tp_col)

        mpa_col = _scale_alpha((148, 24, 192, 242), vis)
        if len(mpa_pts) >= 2:
            d.line(mpa_pts, fill=mpa_col, width=max(2, S(2.2)), joint="curve")
            mpa_lbl_x = x_left + S(5)
            if has_lap_markers and (x_in - x_left) < S(44):
                mpa_lbl_x = x_in + S(18)
            mpa_idx_lbl = min(len(mpa_pts) - 1, max(0, int(round((mpa_lbl_x - x_left) / max(1, col_step)))))
            y_mpa_lbl = mpa_pts[mpa_idx_lbl][1]
            d.text((mpa_lbl_x, min(y_tp - S(14), y_mpa_lbl + S(3))), "MPA", font=f_ref, fill=mpa_col)

        d.rounded_rectangle(
            [gx0, gy0, gx1, gy1],
            radius=rad_well,
            outline=_scale_alpha((180, 166, 146, 255), vis),
            width=S(1.4),
        )

        # 4. Two prominent vertical Lap-Marker lines (`lap_in_s` and `lap_out_s`) + top interval boundary pills
        if has_lap_markers:
            halo_c = _scale_alpha((250, 246, 238, 215), vis)
            mark_c = _scale_alpha((34, 26, 20, 248), vis)
            f_tag = load_apple_font("card_title", S(11.0), text=f"{start_tag_txt} {end_tag_txt}")
            for xm, lbl in ((x_in, start_tag_txt), (x_out, end_tag_txt)):
                if x_left + S(2) <= xm <= x_right - S(2):
                    d.line([(xm, gy0 + S(2)), (xm, plot_bot)], fill=halo_c, width=max(3, S(3.8)))
                    d.line([(xm, gy0 + S(2)), (xm, plot_bot)], fill=mark_c, width=max(2, S(2.0)))
                    tb = d.textbbox((0, 0), lbl, font=f_tag)
                    tw, th = (tb[2] - tb[0]) + S(10), S(15)
                    ty0 = gy0 + S(3)
                    tx0 = max(x_left + S(3), min(x_right - tw - S(3), xm - tw // 2))
                    d.rounded_rectangle([tx0, ty0, tx0 + tw, ty0 + th], radius=S(4), fill=mark_c)
                    d.text((tx0 + S(5), ty0 + S(1.0)), lbl, font=f_tag, fill=_scale_alpha((250, 246, 238, 255), vis))

        # 5. Live 30 fps moving playhead cursor + Xert-colored dot on the 1s power curve
        cur_w_inst = max(0.0, float(pwr_at_s_fn(cur_s)))
        cur_mpa_inst = max(eff_ftp + 40.0, float(mpa_at_s_fn(cur_s)))
        cur_py = _y_at_w(cur_w_inst)
        cur_dot_col = xert_zone_color(power_zone_key(cur_w_inst, eff_ftp, mpa_w=cur_mpa_inst), vis)
        d.line([(cx, gy0 + S(3)), (cx, plot_bot)], fill=esp, width=max(2, S(2.1)))
        d.ellipse([cx - S(6.2), cur_py - S(6.2), cx + S(6.2), cur_py + S(6.2)], fill=_scale_alpha((252, 249, 242, 238), vis))
        d.ellipse([cx - S(4.2), cur_py - S(4.2), cx + S(4.2), cur_py + S(4.2)], fill=cur_dot_col, outline=esp, width=S(1.5))

    if not is_portrait:
        # ---------------- STYLE A: LANDSCAPE EDGE-1040 XERT SPRINT / INTERVAL HUD ----------------
        unit_w, unit_h = int(round(656 * sc)), int(round(286 * sc))
        im, d, (sx0, sy0, sx1, sy1), pad_ss = draw_edge1040_parchment_chassis(
            unit_w, unit_h, ss=ss, portrait_chin=False, vis=vis, font_loader=load_apple_font
        )
        f_num = load_apple_font("card_title", S(44), text="0123456789.-")
        f_unit = load_apple_font("card_title", S(13.5), text=f"{u_spd} {u_pwr} {u_lap} {u_pk} {u_hr}")
        f_seg = load_apple_font("card_title", S(14.5), text=title)
        f_meta = load_apple_font("card_title", S(13.0), text=phase_txt)

        cols = [
            (spd_txt, u_spd, esp, None, False, None),
            (f"{cur_pwr_w:.0f}", u_pwr, p_col, p_col, False, pz),
            (lap_val_txt, u_lap, lap_col, lap_zbar, False, lapz),
            (f"{cur_peak_w:.0f}", u_pk, pk_col, pk_col, False, pkz),
            (f"{cur_hr_bpm:.0f}", u_hr, h_col, h_col, True, hz),
        ]
        sw = sx1 - sx0
        fracs = [0.0, 0.200, 0.402, 0.604, 0.806, 1.0]
        row1_bot = sy0 + S(93)
        num_y, unit_y = sy0 + S(10), sy0 + S(67)
        for i, (val, unit, colr, zbar, is_hr, skey) in enumerate(cols):
            cx0 = sx0 + int(round(fracs[i] * sw))
            cx1 = sx0 + int(round(fracs[i + 1] * sw))
            ccx = (cx0 + cx1) // 2
            if i > 0:
                d.line([(cx0, sy0 + S(5)), (cx0, row1_bot - S(5))], fill=div_c, width=S(1.4))
            if zbar is not None:
                d.rounded_rectangle([cx0 + S(6), sy0 + S(2), cx1 - S(6), sy0 + S(6)], radius=S(2), fill=zbar)
            vb = d.textbbox((0, 0), val, font=f_num)
            _draw_xert_metric_text(d, (ccx - (vb[2] - vb[0]) // 2, num_y), val, font=f_num, fill=colr, step_key=skey, stroke_px=S(0.9), vis=vis)
            if is_hr:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                uw = ub[2] - ub[0]
                ux = ccx - (S(15) + uw) // 2
                draw_heart_icon(d, ux + S(5.5), unit_y + S(7.5), S(5.5), h_col)
                _draw_xert_metric_text(d, (ux + S(15), unit_y), unit, font=f_unit, fill=h_col, step_key=skey, stroke_px=S(0.6), vis=vis)
            else:
                ub = d.textbbox((0, 0), unit, font=f_unit)
                u_col = zbar if zbar else umb
                _draw_xert_metric_text(d, (ccx - (ub[2] - ub[0]) // 2, unit_y), unit, font=f_unit, fill=u_col, step_key=skey, stroke_px=S(0.6), vis=vis)

        d.line([(sx0 + S(4), row1_bot), (sx1 - S(4), row1_bot)], fill=div_c, width=S(1.5))
        in_pad = S(12)
        hy = row1_bot + S(6)
        acc_dot = pk_col if pkz == "purple" else _scale_alpha((216, 24, 34, 255), vis)
        d.ellipse([sx0 + in_pad, hy + S(4), sx0 + in_pad + S(8), hy + S(12)], fill=acc_dot)
        d.text((sx0 + in_pad + S(13), hy), title, font=f_seg, fill=esp)
        tb = d.textbbox((0, 0), phase_txt, font=f_meta)
        d.text((sx1 - in_pad - (tb[2] - tb[0]), hy + S(1)), phase_txt, font=f_meta, fill=umb)

        _draw_power_time_plot(d, sx0 + in_pad, hy + S(24), sx1 - in_pad, sy1 - S(10))
    else:
        # ---------------- STYLE B: PORTRAIT EDGE-1040 XERT SPRINT / INTERVAL HUD ----------------
        unit_w, unit_h = int(round(272 * sc)), int(round(396 * sc))
        im, d, (sx0, sy0, sx1, sy1), pad_ss = draw_edge1040_parchment_chassis(
            unit_w, unit_h, ss=ss, portrait_chin=True, vis=vis, font_loader=load_apple_font
        )
        sw = sx1 - sx0
        mid_x = (sx0 + sx1) // 2

        ban_h = S(26)
        ban_col = _scale_alpha((124, 22, 162, 255) if pkz == "purple" else (38, 44, 54, 255), vis)
        d.rounded_rectangle([sx0, sy0, sx1, sy0 + ban_h + S(6)], radius=S(8), fill=ban_col)
        d.rectangle([sx0, sy0 + ban_h, sx1, sy0 + ban_h + S(6)], fill=_scale_alpha(PARCHMENT_SCREEN, vis))
        f_ban = load_apple_font("card_title", S(12), text=title)
        short_t = title
        while len(short_t) > 10 and (d.textbbox((0, 0), short_t, font=f_ban)[2] - d.textbbox((0, 0), short_t, font=f_ban)[0]) > sw - S(22):
            short_t = " ".join(short_t.split()[:-1])
        bb = d.textbbox((0, 0), short_t, font=f_ban)
        d.text((mid_x - (bb[2] - bb[0]) // 2, sy0 + S(5)), short_t, font=f_ban, fill=_scale_alpha((248, 245, 238, 255), vis))

        r1_y = sy0 + ban_h + S(4)
        f_top_num = load_apple_font("card_title", S(30), text="0123456789.-")
        f_top_u = load_apple_font("card_title", S(11.5), text=f"{u_lap} {u_pk}")
        f_phase = load_apple_font("card_title", S(12), text=phase_txt)

        for idx_c, (val_s, sub_s, c_s, sk_s) in enumerate([
            (lap_val_txt, u_lap, lap_col, lapz),
            (f"{cur_peak_w:.0f}", u_pk, pk_col, pkz),
        ]):
            ax0 = sx0 if idx_c == 0 else mid_x
            ax1 = mid_x if idx_c == 0 else sx1
            ccx = (ax0 + ax1) // 2
            vb = d.textbbox((0, 0), val_s, font=f_top_num)
            _draw_xert_metric_text(d, (ccx - (vb[2] - vb[0]) // 2, r1_y), val_s, font=f_top_num, fill=c_s, step_key=sk_s, stroke_px=S(0.8), vis=vis)
            ub = d.textbbox((0, 0), sub_s, font=f_top_u)
            _draw_xert_metric_text(d, (ccx - (ub[2] - ub[0]) // 2, r1_y + S(34)), sub_s, font=f_top_u, fill=c_s, step_key=sk_s, stroke_px=S(0.5), vis=vis)

        d.line([(mid_x, r1_y + S(4)), (mid_x, r1_y + S(48))], fill=div_c, width=S(1.2))
        pb = d.textbbox((0, 0), phase_txt, font=f_phase)
        d.text((mid_x - (pb[2] - pb[0]) // 2, r1_y + S(53)), phase_txt, font=f_phase, fill=umb)

        prof_y0 = r1_y + S(72)
        prof_y1 = sy1 - S(104)
        _draw_power_time_plot(d, sx0 + S(8), prof_y0, sx1 - S(8), prof_y1)

        bot_div_y = prof_y1 + S(6)
        sec_strip_y = sy1 - S(24)
        d.line([(sx0 + S(4), bot_div_y), (sx1 - S(4), bot_div_y)], fill=div_c, width=S(1.4))
        d.line([(mid_x, bot_div_y + S(3)), (mid_x, sec_strip_y - S(3))], fill=div_c, width=S(1.4))

        f_bot_num = load_apple_font("card_title", S(36), text="0123456789.-")
        f_bot_u = load_apple_font("card_title", S(12.5), text=f"{u_pwr} {u_spd}")

        lcx = (sx0 + mid_x) // 2
        vb_s = d.textbbox((0, 0), spd_txt, font=f_bot_num)
        d.text((lcx - (vb_s[2] - vb_s[0]) // 2, bot_div_y + S(4)), spd_txt, font=f_bot_num, fill=esp)
        ub_s = d.textbbox((0, 0), u_spd, font=f_bot_u)
        d.text((lcx - (ub_s[2] - ub_s[0]) // 2, bot_div_y + S(45)), u_spd, font=f_bot_u, fill=umb)

        rcx = (mid_x + sx1) // 2
        d.rounded_rectangle([mid_x + S(6), bot_div_y + S(2), sx1 - S(6), bot_div_y + S(5.5)], radius=S(2), fill=p_col)
        p_val = f"{cur_pwr_w:.0f}"
        vb_p = d.textbbox((0, 0), p_val, font=f_bot_num)
        _draw_xert_metric_text(d, (rcx - (vb_p[2] - vb_p[0]) // 2, bot_div_y + S(4)), p_val, font=f_bot_num, fill=p_col, step_key=pz, stroke_px=S(0.9), vis=vis)
        ub_p = d.textbbox((0, 0), u_pwr, font=f_bot_u)
        px_l = rcx - (S(13) + (ub_p[2] - ub_p[0])) // 2
        draw_bolt_icon(d, px_l + S(5), bot_div_y + S(52), S(11), p_col)
        _draw_xert_metric_text(d, (px_l + S(13), bot_div_y + S(45)), u_pwr, font=f_bot_u, fill=p_col, step_key=pz, stroke_px=S(0.6), vis=vis)

        d.line([(sx0 + S(4), sec_strip_y), (sx1 - S(4), sec_strip_y)], fill=div_c, width=S(1.1))
        f_foot = load_apple_font("card_title", S(12.5), text=f"0123456789. MPA {u_hr}")
        mpa_foot = f"MPA {cur_mpa_w:.0f} {'Вт' if is_metric else 'W'}"
        d.text((sx0 + S(12), sec_strip_y + S(4)), mpa_foot, font=f_foot, fill=_scale_alpha((148, 24, 192, 245), vis))
        hr_foot = f"{cur_hr_bpm:.0f} {u_hr}"
        hb = d.textbbox((0, 0), hr_foot, font=f_foot)
        hx = sx1 - S(12) - (hb[2] - hb[0])
        draw_heart_icon(d, hx - S(9), sec_strip_y + S(11), S(5), h_col)
        _draw_xert_metric_text(d, (hx, sec_strip_y + S(4)), hr_foot, font=f_foot, fill=h_col, step_key=hz, stroke_px=S(0.5), vis=vis)

    xy = resolve_hud_xy(position, unit_w, unit_h, cw, ch, mx, my)
    composite_supersampled(canvas, im, pad_ss, xy, ss=ss)
    return canvas


def _map_original_idx_to_privacy_trimmed(
    gpx_points: list[dict[str, Any]],
    *,
    geofences: list[tuple[float, float, float]] | None = None,
) -> tuple[list[dict[str, Any]], list[int]]:
    """
    Trim `gpx_points` against configured home privacy geofences while returning an index mapping
    `orig_to_trimmed[orig_idx] -> trimmed_idx` so `cur_idx_float` tracks smoothly and true total
    distance (`gpx_points[-1]`) stays untouched.
    """
    from agvs_core.telemetry_gpx import trim_gpx_privacy_endpoints

    trimmed = trim_gpx_privacy_endpoints(gpx_points, geofences=geofences, scrub_interior=True)
    if len(trimmed) < 2:
        # Fallback if synthetic 2-point test track is wholly inside a mock fence
        return list(gpx_points), list(range(len(gpx_points)))

    id_to_t_idx: dict[int, int] = {id(pt): t_idx for t_idx, pt in enumerate(trimmed)}
    orig_to_trimmed: list[int] = []
    last_seen = 0
    for pt in gpx_points:
        if id(pt) in id_to_t_idx:
            last_seen = id_to_t_idx[id(pt)]
        orig_to_trimmed.append(last_seen)
    return trimmed, orig_to_trimmed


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

    safe_pts, _ = _map_original_idx_to_privacy_trimmed(gpx_points)
    lats = [float(p["lat"]) for p in safe_pts]
    lons = [float(p["lon"]) for p in safe_pts]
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
        elev_samples = [(float(p["lat"]), float(p["lon"]), float(p.get("ele_m", float(p.get("ele", 0))))) for p in safe_pts]
        basemap = render_shaded_topo_relief_fallback(
            vw, vh, min_lat=b_min_lat, max_lat=b_max_lat, min_lon=b_min_lon, max_lon=b_max_lon, elev_samples=elev_samples
        )

    raw_xy = [((_to_stitch(float(p["lat"]), float(p["lon"]))[0] - cx0) / cw_m * vw,
               (_to_stitch(float(p["lat"]), float(p["lon"]))[1] - cy0) / ch_m * vh) for p in safe_pts]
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

    safe_pts, orig_to_trimmed = _map_original_idx_to_privacy_trimmed(gpx_points)
    if basemap_bundle is None or len(basemap_bundle[1]) != len(safe_pts):
        basemap, proj_xy = prepare_course_map_basemap(safe_pts, vw, vh, S(22), allow_network_fetch=allow_network_fetch)
    else:
        basemap, proj_xy = basemap_bundle

    t_i0 = min(len(proj_xy) - 1, orig_to_trimmed[i0])
    t_i1 = min(len(proj_xy) - 1, orig_to_trimmed[i1])
    t_frac = frac if t_i1 != t_i0 else 0.0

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

    px = vx0 + (proj_xy[t_i0][0] * (1.0 - t_frac) + proj_xy[t_i1][0] * t_frac)
    py = vy0 + (proj_xy[t_i0][1] * (1.0 - t_frac) + proj_xy[t_i1][1] * t_frac)
    done_stride = max(1, (t_i0 + 1) // 220)
    done_xy = [(vx0 + proj_xy[k][0], vy0 + proj_xy[k][1]) for k in range(0, max(1, t_i0 + 1), done_stride)]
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


def compute_segment_summary_stats(
    gpx_points: list[dict[str, Any]],
    start_idx: int,
    end_idx: int,
    *,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute TrainingPeaks-compatible Lap / Segment summary metrics from a GPX slice `[start_idx..end_idx]`."""
    s_i = max(0, min(len(gpx_points) - 2, int(start_idx)))
    e_i = max(s_i + 1, min(len(gpx_points) - 1, int(end_idx)))
    sub = gpx_points[s_i : e_i + 1]

    t0_obj, t1_obj = sub[0].get("time"), sub[-1].get("time")
    if hasattr(t0_obj, "timestamp") and hasattr(t1_obj, "timestamp"):
        dur_s = max(1.0, float((t1_obj - t0_obj).total_seconds()))
    else:
        dur_s = max(1.0, float(len(sub) - 1))

    d0_mi = float(sub[0].get("dist_mi", float(sub[0].get("dist_km", 0.0)) / 1.609344))
    d1_mi = float(sub[-1].get("dist_mi", float(sub[-1].get("dist_km", 0.0)) / 1.609344))
    dist_mi = max(0.01, d1_mi - d0_mi)

    pwrs = [float(p.get("pwr") or p.get("power") or 0.0) for p in sub]
    hrs = [float(p.get("hr") or 0.0) for p in sub if float(p.get("hr") or 0.0) > 0]
    spds_mph = [
        float(
            p.get("spd_mph_exact")
            if p.get("spd_mph_exact") is not None
            else (p.get("spd_mph") or (float(p.get("spd_kmh") or 0.0) / 1.609344))
        )
        for p in sub
    ]
    eles_m = [float(p.get("ele_m", float(p.get("ele_ft", 0.0)) * 0.3048)) for p in sub]

    avg_pwr = sum(pwrs) / max(1, len(pwrs))
    max_pwr = max(pwrs) if pwrs else 0.0
    win = min(30, max(5, len(pwrs)))
    rolling = [sum(pwrs[i - win + 1 : i + 1]) / float(win) for i in range(win - 1, len(pwrs))]
    np_w = (sum(x**4 for x in rolling) / max(1, len(rolling))) ** 0.25 if rolling else avg_pwr

    avg_hr = (sum(hrs) / len(hrs)) if hrs else 0.0
    max_hr = max(hrs) if hrs else 0.0
    avg_spd_mph = (dist_mi / (dur_s / 3600.0)) if dur_s > 0 else 0.0
    max_spd_mph = max(spds_mph) if spds_mph else avg_spd_mph

    # Hysteresis-filtered cumulative gain/loss (1.2 m barometric step filter) + TrainingPeaks net VAM (m/h)
    sm_e = [
        sum(eles_m[max(0, i - 3) : min(len(eles_m), i + 4)]) / len(eles_m[max(0, i - 3) : min(len(eles_m), i + 4)])
        for i in range(len(eles_m))
    ]
    anchor = sm_e[0]
    gain_m, loss_m = 0.0, 0.0
    for ev in sm_e[1:]:
        diff = ev - anchor
        if diff >= 1.2:
            gain_m += diff
            anchor = ev
        elif diff <= -1.2:
            loss_m += -diff
            anchor = ev
    net_m = sm_e[-1] - sm_e[0]
    if net_m > 0 and gain_m < net_m:
        gain_m = net_m
    if net_m < 0 and loss_m < -net_m:
        loss_m = -net_m
    vam_mh = net_m / max(1e-6, dur_s / 3600.0)
    avg_grade_pct = (net_m / max(20.0, dist_mi * 1609.344)) * 100.0

    # End-of-segment live MPA if annotated
    end_mpa = min((float(p.get("xert_mpa_w", 821.0)) for p in sub), default=821.0)

    stats: dict[str, Any] = {
        "duration_s": dur_s,
        "dist_mi": dist_mi,
        "avg_spd_mph": avg_spd_mph,
        "max_spd_mph": max_spd_mph,
        "avg_pwr_w": avg_pwr,
        "np_w": np_w,
        "max_pwr_w": max_pwr,
        "avg_hr_bpm": avg_hr,
        "max_hr_bpm": max_hr,
        "gain_ft": gain_m * 3.28084,
        "loss_ft": loss_m * 3.28084,
        "start_ele_ft": sm_e[0] * 3.28084,
        "end_ele_ft": sm_e[-1] * 3.28084,
        "vam_mh": vam_mh,
        "avg_grade_pct": avg_grade_pct,
        "min_mpa_w": end_mpa,
        "ele_series_m": sm_e,
        "dist_series_m": [
            max(0.0, (float(p.get("dist_mi", float(p.get("dist_km", 0.0)) / 1.609344)) - d0_mi) * 1609.344)
            for p in sub
        ],
    }
    if overrides:
        stats.update({k: v for k, v in overrides.items() if v is not None})
    return stats


def render_lap_summary_card_image(
    *,
    title: str,
    subtitle: str = "",
    lap_badge: str = "LAP SUMMARY",
    stats: dict[str, Any],
    backdrop_image: Image.Image | None = None,
    canvas_size: tuple[int, int] = (3840, 2160),
    is_metric: bool = False,
    ftp_w: float | None = None,
    lthr_bpm: float | None = None,
) -> Image.Image:
    """Render a full-screen TrainingPeaks-inspired Lap / Segment Summary Card (~3s hold at end of climb/descent).

    Displays only the core rider-selected metrics cleanly without clutter:
      - Duration (Time), Distance, Speed (Avg + Max)
      - Average Power + NP (+ Max), Heart Rate (Avg + Max)
      - Elevation Gain / Loss, VAM (m/h)
      - Completed grade-colored elevation profile ribbon across the bottom.
    """
    from agvs_core.vintage_cards import load_apple_font, strip_unicode_emojis

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    sc = cw / 1920.0
    S = lambda v: max(1, int(round(v * sc))) if v > 0 else 0  # noqa: E731

    # 1. Softly darkened & blurred full-screen backdrop (or translucent cinema veil over live V1 video!)
    if backdrop_image is not None:
        bg = backdrop_image.convert("RGB").resize((cw, ch), Image.Resampling.LANCZOS)
        bg = bg.filter(ImageFilter.GaussianBlur(radius=max(6, S(18))))
        veil = Image.new("RGBA", (cw, ch), (20, 18, 17, 162))
        canvas = bg.convert("RGBA")
        canvas.alpha_composite(veil)
    else:
        canvas = Image.new("RGBA", (cw, ch), (18, 16, 15, 204))

    # 2. Large centered Edge-1040 Brushed-Silver + Warm-Parchment (#F4EFE6) Full-Screen Summary Sheet
    card_w, card_h = int(round(1540 * sc)), int(round(880 * sc))
    cx0, cy0 = (cw - card_w) // 2, (ch - card_h) // 2
    unit_im, d, (sx0, sy0, sx1, sy1), pad_ss = draw_edge1040_parchment_chassis(
        card_w, card_h, ss=1, portrait_chin=False, font_loader=load_apple_font
    )
    sw, sh_in = sx1 - sx0, sy1 - sy0

    dur_s = float(stats.get("duration_s", 0.0))
    mins = int(dur_s // 60)
    secs = dur_s - mins * 60
    time_str = f"{mins:02d}:{secs:04.1f}" if dur_s < 3600 else f"{mins // 60}:{mins % 60:02d}:{int(secs):02d}"

    avg_pwr = float(stats.get("avg_pwr_w", 0.0))
    np_w = float(stats.get("np_w", avg_pwr))
    max_pwr = float(stats.get("max_pwr_w", avg_pwr))
    avg_hr = float(stats.get("avg_hr_bpm", 0.0))
    max_hr = float(stats.get("max_hr_bpm", avg_hr))
    vam_mh = float(stats.get("vam_mh", 0.0))
    avg_gr = float(stats.get("avg_grade_pct", 0.0))
    is_descent = vam_mh < -40.0 or avg_gr < -1.0 or "DESCENT" in title.upper() or "СПУСК" in title.upper()

    zones = load_athlete_zones()
    eff_ftp = float(ftp_w or zones["ftp_w"])
    eff_lthr = float(lthr_bpm or zones["lthr_bpm"])
    pz = power_zone_key(avg_pwr, eff_ftp, mpa_w=float(stats.get("min_mpa_w", zones.get("pp_w", 821.0))))
    hz = hr_zone_key(avg_hr, eff_lthr)
    p_col = xert_zone_color(pz)
    h_col = xert_zone_color(hz)
    acc_col = (34, 112, 204, 255) if is_descent else (196, 30, 42, 255)

    if is_metric:
        dist_val, dist_u = f"{float(stats.get('dist_mi', 0.0)) * 1.609344:.2f}", "км"
        spd_val, spd_u = f"{float(stats.get('avg_spd_mph', 0.0)) * 1.609344:.1f}", "км/ч"
        max_spd_txt = f"Макс {float(stats.get('max_spd_mph', 0.0)) * 1.609344:.1f} км/ч"
        gain_m = float(stats.get("gain_ft", 0.0)) * 0.3048
        loss_m = float(stats.get("loss_ft", 0.0)) * 0.3048
        el_main = f"-{loss_m:.0f}" if is_descent else f"+{gain_m:.0f}"
        el_u = "м"
        gain_note_m = f"+{gain_m:.0f} м набор" if gain_m >= 0.5 else "Набор --"
        loss_note_m = f"-{loss_m:.0f} м сброс" if loss_m >= 0.5 else "Сброс --"
        el_sub = f"{gain_note_m}  ·  {avg_gr:+.1f}% уклон" if is_descent else f"{loss_note_m}  ·  {avg_gr:+.1f}% уклон"
        e0_lbl = f"{float(stats.get('start_ele_ft', 0.0)) * 0.3048:.0f} м"
        e1_lbl = f"{float(stats.get('end_ele_ft', 0.0)) * 0.3048:.0f} м"
        lbl_time, lbl_dist, lbl_spd = "ВРЕМЯ", "ДИСТАНЦИЯ", "СР. СКОРОСТЬ"
        lbl_pwr, lbl_hr, lbl_el, lbl_vam = "СР. МОЩНОСТЬ", "ПУЛЬС", "СБРОС / НАБОР ВЫСОТЫ" if is_descent else "НАБОР / СБРОС ВЫСОТЫ", "VAM (ВЕРТ. СКОРОСТЬ)"
        pwr_sub = f"NP {np_w:.0f} Вт  ·  Макс {max_pwr:.0f} Вт"
        hr_sub = f"Макс {max_hr:.0f} уд/м"
        vam_val, vam_u = f"{abs(vam_mh):.0f}" if not is_descent else f"{vam_mh:.0f}", "м/ч"
    else:
        dist_val, dist_u = f"{float(stats.get('dist_mi', 0.0)):.2f}", "mi"
        spd_val, spd_u = f"{float(stats.get('avg_spd_mph', 0.0)):.1f}", "mph"
        max_spd_txt = f"Max {float(stats.get('max_spd_mph', 0.0)):.1f} mph"
        gain_ft = float(stats.get("gain_ft", 0.0))
        loss_ft = float(stats.get("loss_ft", 0.0))
        el_main = f"-{loss_ft:.0f}" if is_descent else f"+{gain_ft:.0f}"
        el_u = "ft"
        gain_note = f"+{gain_ft:.0f} ft gain" if gain_ft >= 0.5 else "El. Loss --"
        loss_note = f"-{loss_ft:.0f} ft loss" if loss_ft >= 0.5 else "El. Loss --"
        el_sub = f"{('+%.0f ft gain' % gain_ft) if gain_ft >= 0.5 else 'El. Gain --'}  ·  {avg_gr:+.1f}% avg grade" if is_descent else f"{loss_note}  ·  {avg_gr:+.1f}% avg grade"
        e0_lbl = f"{float(stats.get('start_ele_ft', 0.0)):.0f} ft"
        e1_lbl = f"{float(stats.get('end_ele_ft', 0.0)):.0f} ft"
        lbl_time, lbl_dist, lbl_spd = "TIME", "DISTANCE", "AVG SPEED"
        lbl_pwr, lbl_hr, lbl_el, lbl_vam = "AVG POWER", "HEART RATE", "EL. LOSS / GAIN" if is_descent else "EL. GAIN / LOSS", "VAM"
        pwr_sub = f"NP {np_w:.0f} W  ·  Max {max_pwr:.0f} W"
        hr_sub = f"Max {max_hr:.0f} bpm"
        vam_val, vam_u = f"{vam_mh:.0f}" if is_descent else f"{abs(vam_mh):.0f}", "m/h"

    clean_title = strip_unicode_emojis(title).replace("→", "–").replace("➔", "–").upper().strip()
    clean_sub = strip_unicode_emojis(subtitle).replace("→", " to ").replace("➔", " to ").strip()
    clean_badge = strip_unicode_emojis(lap_badge).replace("→", "·").upper().strip()

    f_pill = load_apple_font("card_title", S(17), text=clean_badge)
    f_title = load_apple_font("card_title", S(40), text=clean_title)
    f_sub = load_apple_font("card_subtitle", S(22), text=clean_sub or " ")
    f_lbl = load_apple_font("card_title", S(18), text=f"{lbl_time} {lbl_dist} {lbl_spd} {lbl_pwr} {lbl_hr} {lbl_el} {lbl_vam}")
    f_hero = load_apple_font("card_title", S(74), text="0123456789:.-+")
    f_hero_u = load_apple_font("card_title", S(30), text=f"{dist_u} {spd_u} W Вт bpm уд/м ft м м/ч m/h")
    f_grid_num = load_apple_font("card_title", S(60), text="0123456789:.-+")
    f_note = load_apple_font("card_subtitle", S(21), text=f"{pwr_sub} {hr_sub} {el_sub} {max_spd_txt}")

    in_x0, in_x1 = sx0 + S(48), sx1 - S(48)

    # Header bar
    hy = sy0 + S(26)
    pb = d.textbbox((0, 0), clean_badge, font=f_pill)
    pw_b, ph_b = (pb[2] - pb[0]) + S(28), S(34)
    d.rounded_rectangle([in_x0, hy + S(5), in_x0 + pw_b, hy + S(5) + ph_b], radius=ph_b // 2, fill=acc_col)
    d.text((in_x0 + S(14), hy + S(11)), clean_badge, font=f_pill, fill=(252, 249, 242, 255))

    tx = in_x0 + pw_b + S(22)
    d.text((tx, hy), clean_title, font=f_title, fill=ESPRESSO_INK)
    if clean_sub:
        sb = d.textbbox((0, 0), clean_sub, font=f_sub)
        d.text((in_x1 - (sb[2] - sb[0]), hy + S(12)), clean_sub, font=f_sub, fill=UMBER_INK)

    div1_y = hy + S(60)
    d.line([(in_x0, div1_y), (in_x1, div1_y)], fill=WARM_DIVIDER, width=S(2))

    # Row 1: TrainingPeaks 3-Column Hero Summary (TIME | DISTANCE | AVG SPEED)
    r1_top = div1_y + S(18)
    r1_bot = r1_top + S(162)
    col3_w = (in_x1 - in_x0) / 3.0
    hero_items = [
        (lbl_time, time_str, "", ""),
        (lbl_dist, dist_val, dist_u, ""),
        (lbl_spd, spd_val, spd_u, max_spd_txt),
    ]
    for idx_h, (lbl_h, val_h, unit_h, sub_h) in enumerate(hero_items):
        ax0 = int(round(in_x0 + idx_h * col3_w))
        ax1 = int(round(in_x0 + (idx_h + 1) * col3_w))
        acx = (ax0 + ax1) // 2
        if idx_h > 0:
            d.line([(ax0, r1_top + S(10)), (ax0, r1_bot - S(10))], fill=WARM_DIVIDER, width=S(1.6))
        lb = d.textbbox((0, 0), lbl_h, font=f_lbl)
        d.text((acx - (lb[2] - lb[0]) // 2, r1_top + S(4)), lbl_h, font=f_lbl, fill=UMBER_INK)

        vb = d.textbbox((0, 0), val_h, font=f_hero)
        vw_h = vb[2] - vb[0]
        if unit_h:
            ub = d.textbbox((0, 0), unit_h, font=f_hero_u)
            uw_h = ub[2] - ub[0]
            tot_w = vw_h + S(10) + uw_h
            vx = acx - tot_w // 2
            d.text((vx, r1_top + S(32)), val_h, font=f_hero, fill=ESPRESSO_INK)
            d.text((vx + vw_h + S(10), r1_top + S(68)), unit_h, font=f_hero_u, fill=UMBER_INK)
        else:
            d.text((acx - vw_h // 2, r1_top + S(32)), val_h, font=f_hero, fill=ESPRESSO_INK)

        if sub_h:
            nb = d.textbbox((0, 0), sub_h, font=f_note)
            d.text((acx - (nb[2] - nb[0]) // 2, r1_top + S(124)), sub_h, font=f_note, fill=UMBER_INK)

    div2_y = r1_bot + S(10)
    d.line([(in_x0, div2_y), (in_x1, div2_y)], fill=WARM_DIVIDER, width=S(2))

    # Row 2: Clean 2x2 Main Metrics Grid (AVG POWER [NP] | HEART RATE  //  EL. GAIN/LOSS | VAM)
    g_top = div2_y + S(16)
    g_row_h = S(168)
    g_mid_x = (in_x0 + in_x1) // 2
    g_mid_y = g_top + g_row_h
    g_bot = g_mid_y + g_row_h
    d.line([(g_mid_x, g_top + S(8)), (g_mid_x, g_bot - S(8))], fill=WARM_DIVIDER, width=S(1.6))
    d.line([(in_x0 + S(12), g_mid_y), (in_x1 - S(12), g_mid_y)], fill=WARM_DIVIDER, width=S(1.6))

    vam_sub = (
        ("Ср. скорость спуска" if is_descent else "Вертикальная скорость набора")
        if is_metric
        else ("Vertical descent rate" if is_descent else "Vertical ascent meters / hour")
    )
    grid_cells = [
        ((in_x0, g_top, g_mid_x, g_mid_y), lbl_pwr, f"{avg_pwr:.0f}", "Вт" if is_metric else "W", pwr_sub, p_col, pz, p_col, False),
        ((g_mid_x, g_top, in_x1, g_mid_y), lbl_hr, f"{avg_hr:.0f}", "уд/м" if is_metric else "bpm", hr_sub, h_col, hz, h_col, True),
        ((in_x0, g_mid_y, g_mid_x, g_bot), lbl_el, el_main, el_u, el_sub, acc_col, None, None, False),
        ((g_mid_x, g_mid_y, in_x1, g_bot), lbl_vam, vam_val, vam_u, vam_sub, ESPRESSO_INK, None, None, False),
    ]
    for (ax0, ay0, ax1, ay1), c_lbl, c_val, c_unit, c_sub, c_col, c_skey, c_zbar, c_heart in grid_cells:
        acx = (ax0 + ax1) // 2
        if c_zbar is not None:
            d.rounded_rectangle([ax0 + S(44), ay0 + S(4), ax1 - S(44), ay0 + S(10)], radius=S(3), fill=c_zbar)
        lb = d.textbbox((0, 0), c_lbl, font=f_lbl)
        d.text((acx - (lb[2] - lb[0]) // 2, ay0 + S(18)), c_lbl, font=f_lbl, fill=UMBER_INK)

        vb = d.textbbox((0, 0), c_val, font=f_grid_num)
        vw_c = vb[2] - vb[0]
        uw_c = 0
        if c_unit:
            ub = d.textbbox((0, 0), c_unit, font=f_hero_u)
            uw_c = ub[2] - ub[0] + S(10)
        hw_c = S(34) if c_heart else 0
        vx = acx - (hw_c + vw_c + uw_c) // 2
        if c_heart:
            draw_heart_icon(d, vx + S(12), ay0 + S(80), S(12), c_col)
            vx += hw_c
        _draw_xert_metric_text(d, (vx, ay0 + S(46)), c_val, font=f_grid_num, fill=c_col, step_key=c_skey, stroke_px=S(1.1))
        if c_unit:
            _draw_xert_metric_text(d, (vx + vw_c + S(10), ay0 + S(72)), c_unit, font=f_hero_u, fill=c_col if c_zbar else UMBER_INK, step_key=c_skey, stroke_px=S(0.7))

        nb = d.textbbox((0, 0), c_sub, font=f_note)
        d.text((acx - (nb[2] - nb[0]) // 2, ay0 + S(126)), c_sub, font=f_note, fill=UMBER_INK)

    # Row 3: Full-Width Completed Elevation Profile Ribbon across bottom
    px0, py0 = in_x0, g_bot + S(16)
    px1, py1 = in_x1, sy1 - S(24)
    pw_box, ph_box = px1 - px0, py1 - py0
    if ph_box >= S(70):
        rad_w = S(10)
        d.rounded_rectangle([px0, py0, px1, py1], radius=rad_w, fill=(*PARCHMENT_WELL, 255))
        for fr in (0.32, 0.66):
            gy_l = py0 + int(round(fr * ph_box))
            d.line([(px0 + S(8), gy_l), (px1 - S(8), gy_l)], fill=(212, 200, 182, 255), width=S(1))

        eles = list(stats.get("ele_series_m") or [0.0, 10.0])
        dists = list(stats.get("dist_series_m") or [0.0, 100.0])
        tot_m = max(10.0, dists[-1])
        emin, emax = min(eles), max(eles)
        espan = max(5.0, emax - emin)

        def _e_at(dm: float) -> float:
            dm = max(0.0, min(tot_m, dm))
            lo, hi = 0, len(dists) - 1
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if dists[mid] <= dm:
                    lo = mid
                else:
                    hi = mid
            fr_d = (dm - dists[lo]) / max(1e-6, dists[hi] - dists[lo])
            return eles[lo] * (1.0 - fr_d) + eles[hi] * fr_d

        xl, xr = px0 + S(3), px1 - S(3)
        p_bot = py1 - S(3)
        p_span = ph_box - S(28)
        step_x = max(1, S(3))
        crest_pts: list[tuple[int, int]] = []
        for x in range(xl, xr, step_x):
            xe = min(xr, x + step_x)
            dm = ((0.5 * (x + xe) - xl) / max(1.0, float(xr - xl))) * tot_m
            en = (_e_at(dm) - emin) / espan
            yy = p_bot - int(round((0.14 + 0.78 * en) * p_span))
            ga, gb = max(0.0, dm - 55.0), min(tot_m, dm + 55.0)
            gr = ((_e_at(gb) - _e_at(ga)) / max(1.0, gb - ga)) * 100.0
            by_safe = min(p_bot, py1 - S(5)) if min(x - px0, px1 - xe) < rad_w // 2 else p_bot
            if yy < by_safe:
                d.rectangle([x, yy, xe, by_safe], fill=slope_grade_color(gr, 1.0, bg_rgb=PARCHMENT_WELL))
            crest_pts.append((xl if x == xl else (xr if xe == xr else x), yy))
        if len(crest_pts) >= 2:
            d.line(crest_pts, fill=ESPRESSO_INK, width=S(2.6), joint="curve")
        d.rounded_rectangle([px0, py0, px1, py1], radius=rad_w, outline=(180, 166, 146, 255), width=S(1.6))

        f_ep = load_apple_font("card_title", S(16), text=f"{e0_lbl} {e1_lbl}")
        for is_end, lbl_e in ((False, e0_lbl), (True, e1_lbl)):
            eb = d.textbbox((0, 0), lbl_e, font=f_ep)
            ew, eh = (eb[2] - eb[0]) + S(18), S(24)
            bx = (px1 - ew - S(10)) if is_end else (px0 + S(10))
            by = py0 + S(7)
            d.rounded_rectangle([bx, by, bx + ew, by + eh], radius=eh // 2, fill=ESPRESSO_INK)
            d.text((bx + S(9), by + S(3)), lbl_e, font=f_ep, fill=(250, 246, 238, 255))

    composite_supersampled(canvas, unit_im, pad_ss, (cx0, cy0), ss=1)
    return canvas
