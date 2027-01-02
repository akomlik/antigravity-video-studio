"""Native FilmCraft v0.21.1+ GPU Vector Graphics (`ItemKind::Graphic`) & `.fcgt` Templates for AGVS.

Replaces pre-baked raster `overlays/badge_*.png` and `overlays/sub_*.png` files on `V2`/`V3`
with resolution-independent GPU vector `Graphic` clips (`graphic_shape` + `graphic_text` layers)
rendered directly by FilmCraft's `crates/render/src/graphic_clip.rs` in linear light.

Also exports reusable AGVS Warm Mediterranean Parchment `.fcgt` Motion Graphics Templates
(`"format": "filmcraft.graphicsTemplate", "version": 1`) for FilmCraft's Essential Graphics panel,
and builds batch `graphics.set {"clips": [...]}` commands introduced in FilmCraft v0.21.1.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from agvs_core.config import get_studio_root

TICKS_PER_SEC = 254016000000

# Warm Mediterranean Parchment & Postmark Palette (sRGB floats 0.0..1.0)
RGBA_PARCHMENT = [244 / 255.0, 239 / 255.0, 230 / 255.0, 1.0]      # #F4EFE6
RGBA_NEATLINE = [210 / 255.0, 199 / 255.0, 180 / 255.0, 1.0]       # #D2C7B4
RGBA_ESPRESSO_INK = [38 / 255.0, 31 / 255.0, 26 / 255.0, 1.0]      # #261F1A
RGBA_UMBER_INK = [88 / 255.0, 75 / 255.0, 63 / 255.0, 1.0]         # #584B3F
RGBA_CREAM_PILL_TEXT = [252 / 255.0, 249 / 255.0, 242 / 255.0, 1.0]  # #FCF9F2

ACCENT_COLORS_SRGB: dict[str, list[float]] = {
    "crimson": [184 / 255.0, 58 / 255.0, 42 / 255.0, 1.0],         # #B83A2A
    "amber": [200 / 255.0, 125 / 255.0, 32 / 255.0, 1.0],          # #C87D20
    "gold": [200 / 255.0, 125 / 255.0, 32 / 255.0, 1.0],
    "green": [46 / 255.0, 111 / 255.0, 78 / 255.0, 1.0],           # #2E6F4E
    "forest": [46 / 255.0, 111 / 255.0, 78 / 255.0, 1.0],
    "blue": [43 / 255.0, 91 / 255.0, 132 / 255.0, 1.0],            # #2B5B84
    "cerulean": [43 / 255.0, 91 / 255.0, 132 / 255.0, 1.0],
    "navy": [30 / 255.0, 58 / 255.0, 95 / 255.0, 1.0],             # #1E3A5F
}

VECTOR_ELIGIBLE_BADGE_KINDS = frozenset({
    "character_badge",
    "landmark_badge",
    "context_card",
    "stat_callout",
    "flashback_badge",
    "coaching_card",
})

_EMOJI_STRIP_RE = re.compile(
    "["
    "\U0001F1E0-\U0001F1FF"
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE00-\U0000FE0F"
    "\U0000200D"
    "]+",
    flags=re.UNICODE,
)


def _clean_text(val: str | None) -> str:
    if not val:
        return ""
    cleaned = _EMOJI_STRIP_RE.sub("", str(val))
    cleaned = cleaned.replace("➔", "—").replace("→", "—")
    return re.sub(r"[ \t]+", " ", cleaned).strip()


def resolve_accent_srgb(accent: str | list[float] | tuple[int, ...] | None) -> list[float]:
    if isinstance(accent, (list, tuple)) and len(accent) >= 3:
        vals = [float(v) for v in accent[:4]]
        if any(v > 1.01 for v in vals[:3]):
            vals = [v / 255.0 for v in vals[:3]] + ([vals[3] / 255.0] if len(vals) > 3 and vals[3] > 1.01 else [1.0])
        if len(vals) == 3:
            vals.append(1.0)
        return [round(max(0.0, min(1.0, c)), 6) for c in vals]
    key = str(accent or "crimson").strip().lower()
    for name, col in ACCENT_COLORS_SRGB.items():
        if name in key:
            return list(col)
    return list(ACCENT_COLORS_SRGB["crimson"])


def is_vector_graphic_overlay(ov: dict[str, Any]) -> bool:
    """Return True when an expanded overlay item carries structured vector graphic metadata."""
    vg = ov.get("vector_graphic")
    return isinstance(vg, dict) and vg.get("kind") in ("badge", "translation_subtitle")


def make_graphic_project_item(
    item_id: int,
    width: int = 3840,
    height: int = 2160,
    fps_num: int = 30,
    fps_den: int = 1,
    name: str = "Graphic",
) -> dict[str, Any]:
    """Build an `ItemKind::Graphic` project item entry for `project['items'][str(item_id)]`."""
    return {
        "id": int(item_id),
        "name": name,
        "label": "Rose",
        "kind": {
            "Graphic": {
                "width": int(width),
                "height": int(height),
                "rate": {"num": int(fps_num), "den": int(fps_den)},
            }
        },
        "metadata": {},
        "created": int(item_id),
    }


def _make_clip_base_effects(
    seq_w: int,
    seq_h: int,
    dur_s: float,
    fade_in_s: float = 0.25,
    fade_out_s: float = 0.30,
) -> list[dict[str, Any]]:
    cx, cy = seq_w / 2.0, seq_h / 2.0
    motion_eff = {
        "effect": "motion",
        "enabled": True,
        "params": {
            "anchor": {"value": {"Vec2": {"x": cx, "y": cy}}},
            "anti_flicker": {"value": {"Float": 0.0}},
            "position": {"value": {"Vec2": {"x": cx, "y": cy}}},
            "rotation": {"value": {"Float": 0.0}},
            "scale": {"value": {"Float": 100.0}},
            "scale_width": {"value": {"Float": 100.0}},
            "uniform_scale": {"value": {"Bool": True}},
        },
    }
    ticks_per_frame = TICKS_PER_SEC // 30
    dur_ticks = max(ticks_per_frame, int(round(dur_s * 30)) * ticks_per_frame)
    fi_ticks = max(0, int(round(fade_in_s * 30)) * ticks_per_frame)
    fo_ticks = max(0, int(round(fade_out_s * 30)) * ticks_per_frame)
    if fi_ticks + fo_ticks > dur_ticks:
        half = dur_ticks // 2
        fi_ticks = min(fi_ticks, half)
        fo_ticks = min(fo_ticks, half)

    opacity_param: dict[str, Any] = {"value": {"Float": 100.0}}
    if fi_ticks > 0 or fo_ticks > 0:
        kfs: list[dict[str, Any]] = []
        if fi_ticks > 0:
            kfs.append({"time": 0, "value": {"Float": 0.0}, "interp": "Linear", "out_influence": 0.3333333333333333, "in_influence": 0.3333333333333333})
            kfs.append({"time": fi_ticks, "value": {"Float": 100.0}, "interp": "Linear", "out_influence": 0.3333333333333333, "in_influence": 0.3333333333333333})
        else:
            kfs.append({"time": 0, "value": {"Float": 100.0}, "interp": "Linear", "out_influence": 0.3333333333333333, "in_influence": 0.3333333333333333})
        if fo_ticks > 0:
            hold_end = max(fi_ticks, dur_ticks - fo_ticks)
            if hold_end > kfs[-1]["time"]:
                kfs.append({"time": hold_end, "value": {"Float": 100.0}, "interp": "Linear", "out_influence": 0.3333333333333333, "in_influence": 0.3333333333333333})
            kfs.append({"time": dur_ticks, "value": {"Float": 0.0}, "interp": "Linear", "out_influence": 0.3333333333333333, "in_influence": 0.3333333333333333})
        opacity_param["keyframes"] = kfs

    opacity_eff = {
        "effect": "opacity",
        "enabled": True,
        "params": {
            "blend": {"value": {"Choice": 0}},
            "opacity": opacity_param,
        },
    }
    time_remap_eff = {
        "effect": "time_remap",
        "enabled": True,
        "params": {"speed": {"value": {"Float": 100.0}}},
    }
    return [motion_eff, opacity_eff, time_remap_eff]


def make_graphic_rect_layer(
    uid: int,
    name: str,
    center_x: float,
    center_y: float,
    width: float,
    height: float,
    fill_color: list[float],
    corner_radius: float = 18.0,
    opacity: float = 94.0,
    stroke: bool = True,
    stroke_color: list[float] | None = None,
    stroke_width: float = 2.0,
    shadow: bool = True,
    shadow_opacity: float = 35.0,
    shadow_blur: float = 22.0,
    shadow_distance: float = 8.0,
) -> dict[str, Any]:
    """Construct a `graphic_shape` rectangle layer matching FilmCraft v0.21.1's exact schema."""
    return {
        "effect": "graphic_shape",
        "enabled": True,
        "layer": {"uid": int(uid)},
        "params": {
            "anchor": {"value": {"Vec2": {"x": 0.0, "y": 0.0}}},
            "background": {"value": {"Bool": False}},
            "background_color": {"value": {"Color": [0.0, 0.0, 0.0, 1.0]}},
            "background_opacity": {"value": {"Float": 75.0}},
            "background_radius": {"value": {"Float": 0.0}},
            "background_size": {"value": {"Float": 12.0}},
            "corner_radius": {"value": {"Float": float(corner_radius)}},
            "fill": {"value": {"Bool": True}},
            "fill_color": {"value": {"Color": list(fill_color)}},
            "fill_kind": {"value": {"Choice": 0}},
            "gradient_angle": {"value": {"Float": 0.0}},
            "gradient_end": {"value": {"Color": [0.15, 0.15, 0.15, 1.0]}},
            "gradient_start": {"value": {"Color": [1.0, 1.0, 1.0, 1.0]}},
            "name": {"value": {"Text": name}},
            "opacity": {"value": {"Float": float(opacity)}},
            "points": {"value": {"Curve": []}},
            "position": {"value": {"Vec2": {"x": float(center_x), "y": float(center_y)}}},
            "rotation": {"value": {"Float": 0.0}},
            "scale": {"value": {"Float": 100.0}},
            "scale_width": {"value": {"Float": 100.0}},
            "shadow": {"value": {"Bool": bool(shadow)}},
            "shadow_angle": {"value": {"Float": 135.0}},
            "shadow_blur": {"value": {"Float": float(shadow_blur)}},
            "shadow_color": {"value": {"Color": [0.0, 0.0, 0.0, 1.0]}},
            "shadow_distance": {"value": {"Float": float(shadow_distance)}},
            "shadow_opacity": {"value": {"Float": float(shadow_opacity)}},
            "shadow_size": {"value": {"Float": 0.0}},
            "shape": {"value": {"Choice": 0}},
            "sides": {"value": {"Float": 6.0}},
            "size": {"value": {"Vec2": {"x": float(width), "y": float(height)}}},
            "stroke": {"value": {"Bool": bool(stroke)}},
            "stroke2": {"value": {"Bool": False}},
            "stroke2_color": {"value": {"Color": [1.0, 0.85, 0.2, 1.0]}},
            "stroke2_type": {"value": {"Choice": 0}},
            "stroke2_width": {"value": {"Float": 10.0}},
            "stroke_color": {"value": {"Color": list(stroke_color or RGBA_NEATLINE)}},
            "stroke_type": {"value": {"Choice": 0}},
            "stroke_width": {"value": {"Float": float(stroke_width)}},
            "uniform_scale": {"value": {"Bool": True}},
        },
    }


def make_graphic_text_layer(
    uid: int,
    name: str,
    text: str,
    pos_x: float,
    pos_y: float,
    font_size: float,
    fill_color: list[float],
    font: str = "Inter",
    font_style: str = "Bold",
    align: int = 0,
    box_width: float = 0.0,
    box_height: float = 0.0,
    leading: float = 0.0,
    tracking: float = 0.0,
    background: bool = False,
    background_color: list[float] | None = None,
    background_opacity: float = 100.0,
    background_radius: float = 10.0,
    background_size: float = 14.0,
) -> dict[str, Any]:
    """Construct a `graphic_text` layer matching FilmCraft v0.21.1's exact schema."""
    return {
        "effect": "graphic_text",
        "enabled": True,
        "layer": {"uid": int(uid)},
        "params": {
            "align": {"value": {"Choice": int(align)}},
            "anchor": {"value": {"Vec2": {"x": 0.0, "y": 0.0}}},
            "background": {"value": {"Bool": bool(background)}},
            "background_color": {"value": {"Color": list(background_color or [0.0, 0.0, 0.0, 1.0])}},
            "background_opacity": {"value": {"Float": float(background_opacity)}},
            "background_radius": {"value": {"Float": float(background_radius)}},
            "background_size": {"value": {"Float": float(background_size)}},
            "baseline_shift": {"value": {"Float": 0.0}},
            "box_height": {"value": {"Float": float(box_height)}},
            "box_width": {"value": {"Float": float(box_width)}},
            "caps": {"value": {"Choice": 0}},
            "faux_bold": {"value": {"Bool": False}},
            "faux_italic": {"value": {"Bool": False}},
            "fill": {"value": {"Bool": True}},
            "fill_color": {"value": {"Color": list(fill_color)}},
            "fill_kind": {"value": {"Choice": 0}},
            "font": {"value": {"Text": font}},
            "font_style": {"value": {"Text": font_style}},
            "gradient_angle": {"value": {"Float": 0.0}},
            "gradient_end": {"value": {"Color": [0.15, 0.15, 0.15, 1.0]}},
            "gradient_start": {"value": {"Color": [1.0, 1.0, 1.0, 1.0]}},
            "kerning": {"value": {"Bool": True}},
            "leading": {"value": {"Float": float(leading)}},
            "ligatures": {"value": {"Bool": True}},
            "name": {"value": {"Text": name}},
            "opacity": {"value": {"Float": 100.0}},
            "position": {"value": {"Vec2": {"x": float(pos_x), "y": float(pos_y)}}},
            "rotation": {"value": {"Float": 0.0}},
            "scale": {"value": {"Float": 100.0}},
            "scale_width": {"value": {"Float": 100.0}},
            "shadow": {"value": {"Bool": False}},
            "shadow_angle": {"value": {"Float": 135.0}},
            "shadow_blur": {"value": {"Float": 40.0}},
            "shadow_color": {"value": {"Color": [0.0, 0.0, 0.0, 1.0]}},
            "shadow_distance": {"value": {"Float": 10.0}},
            "shadow_opacity": {"value": {"Float": 75.0}},
            "shadow_size": {"value": {"Float": 0.0}},
            "size": {"value": {"Float": float(font_size)}},
            "strikethrough": {"value": {"Bool": False}},
            "stroke": {"value": {"Bool": False}},
            "stroke2": {"value": {"Bool": False}},
            "stroke2_color": {"value": {"Color": [1.0, 0.85, 0.2, 1.0]}},
            "stroke2_type": {"value": {"Choice": 0}},
            "stroke2_width": {"value": {"Float": 10.0}},
            "stroke_color": {"value": {"Color": [0.0, 0.0, 0.0, 1.0]}},
            "stroke_type": {"value": {"Choice": 0}},
            "stroke_width": {"value": {"Float": 4.0}},
            "text": {"value": {"Text": text}},
            "tracking": {"value": {"Float": float(tracking)}},
            "underline": {"value": {"Bool": False}},
            "uniform_scale": {"value": {"Bool": True}},
            "vertical": {"value": {"Bool": False}},
        },
    }


def _estimate_inter_text_width_px(text: str, font_px: float, bold: bool = True) -> float:
    """Upper-bound pixel advance estimate for `Inter` Bold/Medium across ALL-CAPS Latin, Cyrillic, arrows & punctuation.

    Prevents under-sizing `card_w` / `box_w` on uppercase titles (where average glyph advance is ~0.72-0.78em,
    not 0.54em) so FilmCraft's `graphic_text` layout never wraps a title's final word onto the subtitle row.
    """
    if not text:
        return 0.0
    wide_chars = set("WMЖШЩЮЫФД@#%&→—")
    narrow_chars = set("Iil1.,:;'!|·()[]- ")
    units = 0.0
    for ch in text:
        if ch in wide_chars:
            units += 0.96
        elif ch in narrow_chars:
            units += 0.38
        elif ch.isupper() or ("\u0410" <= ch <= "\u042f") or ch == "Ё":
            units += 0.75 if bold else 0.70
        elif "\u0430" <= ch <= "\u044f" or ch == "ё":
            units += 0.62 if bold else 0.58
        elif ch.isdigit():
            units += 0.64
        else:
            units += 0.58 if bold else 0.54
    safety = 1.16 if bold else 1.10
    return units * float(font_px) * safety


def build_vector_badge_layers(
    title: str,
    subtitle: str = "",
    pill_text: str = "",
    position: str = "bottom_left",
    accent: str | list[float] | tuple[int, ...] | None = "crimson",
    seq_w: int = 3840,
    seq_h: int = 2160,
    bg_opacity: float = 94.0,
) -> list[dict[str, Any]]:
    """Build Warm Vintage Parchment multi-layer vector graphic effects for `V2` badges."""
    sx = seq_w / 3840.0
    sy = seq_h / 2160.0
    sf = min(sx, sy)

    clean_title = _clean_text(title)
    clean_sub = _clean_text(subtitle)
    clean_pill = _clean_text(pill_text)
    accent_rgba = resolve_accent_srgb(accent)

    pos_norm_early = (position or "bottom_left").strip().lower()
    max_raw_card_w = 2180.0 if pos_norm_early == "bottom_left" else 3240.0
    pad_horiz = 176.0 if pos_norm_early == "bottom_left" else 216.0
    max_single_line_w = max_raw_card_w - pad_horiz

    title_px = 70.0
    while title_px > 38.0 and _estimate_inter_text_width_px(clean_title, title_px, bold=True) > max_single_line_w:
        title_px -= 2.0

    sub_px = 48.0 if len(clean_sub) <= 58 else 43.0
    while sub_px > 34.0 and _estimate_inter_text_width_px(clean_sub, sub_px, bold=False) > max_single_line_w:
        sub_px -= 1.5
    full_sub_w = _estimate_inter_text_width_px(clean_sub, sub_px, bold=False)

    est_title_w = _estimate_inter_text_width_px(clean_title, title_px, bold=True)
    est_sub_target_w = min(full_sub_w, max_single_line_w)
    est_pill_w = (_estimate_inter_text_width_px(clean_pill.upper(), 34.0, bold=True) + 120.0) if clean_pill else 0.0

    raw_card_w = max(1120.0, min(max_raw_card_w, max(est_title_w, est_sub_target_w, est_pill_w) + pad_horiz + 48.0))
    card_w = round(raw_card_w * sx, 1)
    raw_inner_box_w = max(420.0, raw_card_w - 108.0)

    n_title_lines = 1 if est_title_w <= raw_inner_box_w else max(2, int(math.ceil(est_title_w / max(240.0, raw_inner_box_w * 0.90))))
    n_sub_lines = (
        0
        if not clean_sub
        else (1 if full_sub_w <= raw_inner_box_w else max(2, int(math.ceil(full_sub_w / max(240.0, raw_inner_box_w * 0.90)))))
    )

    extra_title_h = (n_title_lines - 1) * (title_px * 1.28)
    extra_sub_h = max(0, n_sub_lines - 1) * (sub_px * 1.30)

    if clean_pill:
        raw_card_h = 318.0 + extra_title_h + extra_sub_h
    elif clean_sub:
        raw_card_h = 242.0 + extra_title_h + extra_sub_h
    else:
        raw_card_h = 166.0 + extra_title_h
    card_h = round(raw_card_h * sy, 1)

    pos_norm = (position or "bottom_left").strip().lower()
    margin_x = 96.0 * sx
    margin_top = 96.0 * sy
    bottom_y0 = (1636.0 if raw_card_h > 260.0 else 1710.0) * sy

    if pos_norm == "top_right":
        x0, y0 = seq_w - card_w - margin_x, margin_top
    elif pos_norm == "top_left":
        x0, y0 = margin_x, margin_top
    elif pos_norm == "bottom_right":
        x0, y0 = seq_w - card_w - margin_x, bottom_y0
    elif pos_norm == "top_center":
        x0, y0 = (seq_w - card_w) / 2.0, margin_top
    else:
        x0, y0 = margin_x, bottom_y0

    layers: list[dict[str, Any]] = []
    uid = 1
    layers.append(
        make_graphic_rect_layer(
            uid=uid,
            name="Parchment Card",
            center_x=x0 + card_w / 2.0,
            center_y=y0 + card_h / 2.0,
            width=card_w,
            height=card_h,
            fill_color=RGBA_PARCHMENT,
            corner_radius=20.0 * sf,
            opacity=bg_opacity,
            stroke=True,
            stroke_color=RGBA_NEATLINE,
            stroke_width=max(1.0, 2.0 * sf),
            shadow=True,
            shadow_opacity=34.0,
            shadow_blur=22.0 * sf,
            shadow_distance=8.0 * sf,
        )
    )
    uid += 1

    strip_w = max(8.0, 20.0 * sx)
    layers.append(
        make_graphic_rect_layer(
            uid=uid,
            name="Left Accent Bar",
            center_x=x0 + strip_w / 2.0,
            center_y=y0 + card_h / 2.0,
            width=strip_w,
            height=max(20.0, card_h - 4.0 * sy),
            fill_color=accent_rgba,
            corner_radius=10.0 * sf,
            opacity=100.0,
            stroke=False,
            shadow=False,
        )
    )
    uid += 1

    text_x = x0 + 64.0 * sx
    box_w = max(320.0, card_w - 108.0 * sx)

    if clean_pill:
        layers.append(
            make_graphic_text_layer(
                uid=uid,
                name="Era Pill",
                text=clean_pill.upper(),
                pos_x=text_x + 14.0 * sx,
                pos_y=y0 + 62.0 * sy,
                font_size=33.0 * sf,
                fill_color=RGBA_CREAM_PILL_TEXT,
                font="Inter",
                font_style="Bold",
                align=0,
                box_width=0.0,
                tracking=35.0,
                background=True,
                background_color=accent_rgba,
                background_opacity=100.0,
                background_radius=10.0 * sf,
                background_size=14.0 * sf,
            )
        )
        uid += 1
        title_y = y0 + 106.0 * sy
        sub_y = y0 + (198.0 + extra_title_h) * sy
    else:
        title_y = y0 + 34.0 * sy
        sub_y = y0 + (128.0 + extra_title_h) * sy

    # IMPORTANT (`crates/render/src/graphic_clip.rs`): In FilmCraft, `box_width > 0` selects Area Text
    # (`pos_y` = TOP-LEFT corner, glyphs draw downward), whereas `box_width == 0` selects Point Text
    # (`pos_y` = BASELINE, glyphs draw upward above `pos_y`!). Always pass `box_width = box_w` (> 0)
    # here so `title_y` is anchored cleanly at its top-left corner inside the card!
    layers.append(
        make_graphic_text_layer(
            uid=uid,
            name="Title",
            text=clean_title,
            pos_x=text_x,
            pos_y=title_y,
            font_size=title_px * sf,
            fill_color=RGBA_ESPRESSO_INK,
            font="Inter",
            font_style="Bold",
            align=0,
            box_width=box_w,
            box_height=0.0,
            leading=8.0 * sf,
        )
    )
    uid += 1

    if clean_sub:
        layers.append(
            make_graphic_text_layer(
                uid=uid,
                name="Subtitle",
                text=clean_sub,
                pos_x=text_x,
                pos_y=sub_y,
                font_size=sub_px * sf,
                fill_color=RGBA_UMBER_INK,
                font="Inter",
                font_style="Medium",
                align=0,
                box_width=box_w,
                box_height=0.0,
                leading=6.0 * sf,
            )
        )
    return layers


def build_vector_subtitle_layers(
    translation_text: str,
    spoken_text: str = "",
    accent: str | list[float] | tuple[int, ...] | None = "crimson",
    seq_w: int = 3840,
    seq_h: int = 2160,
) -> list[dict[str, Any]]:
    """Build Warm Vintage Parchment + Postmark Crimson top-rule `V3` subtitle card layers."""
    sx = seq_w / 3840.0
    sy = seq_h / 2160.0
    sf = min(sx, sy)

    clean_trans = _clean_text(translation_text)
    clean_spoken = _clean_text(spoken_text)
    accent_rgba = resolve_accent_srgb(accent)

    font_px = 56.0 if len(clean_trans) <= 72 else 50.0
    full_trans_w = _estimate_inter_text_width_px(clean_trans, font_px, bold=True)
    raw_card_w = max(1260.0, min(2200.0, min(full_trans_w, 2040.0) + 160.0))
    card_w = round(raw_card_w * sx, 1)

    raw_sub_box_w = max(420.0, raw_card_w - 116.0)
    n_lines = 1 if full_trans_w <= raw_sub_box_w else max(2, int(math.ceil(full_trans_w / max(320.0, raw_sub_box_w * 0.90))))
    raw_card_h = (152.0 + (n_lines - 1) * 70.0) + (60.0 if clean_spoken else 0.0)
    card_h = round(raw_card_h * sy, 1)

    x0 = 96.0 * sx
    cx = x0 + card_w / 2.0
    bottom_margin = 92.0 * sy
    y1 = seq_h - bottom_margin
    y0 = y1 - card_h

    layers: list[dict[str, Any]] = []
    uid = 1
    layers.append(
        make_graphic_rect_layer(
            uid=uid,
            name="Subtitle Parchment Card",
            center_x=cx,
            center_y=y0 + card_h / 2.0,
            width=card_w,
            height=card_h,
            fill_color=RGBA_PARCHMENT,
            corner_radius=18.0 * sf,
            opacity=94.0,
            stroke=True,
            stroke_color=RGBA_NEATLINE,
            stroke_width=max(1.0, 2.0 * sf),
            shadow=True,
            shadow_opacity=36.0,
            shadow_blur=20.0 * sf,
            shadow_distance=6.0 * sf,
        )
    )
    uid += 1

    rule_h = max(4.0, 10.0 * sy)
    layers.append(
        make_graphic_rect_layer(
            uid=uid,
            name="Top Crimson Rule",
            center_x=cx,
            center_y=y0 + rule_h / 2.0,
            width=max(120.0, card_w - 24.0 * sx),
            height=rule_h,
            fill_color=accent_rgba,
            corner_radius=5.0 * sf,
            opacity=100.0,
            stroke=False,
            shadow=False,
        )
    )
    uid += 1

    box_w = max(320.0, card_w - 104.0 * sx)
    layers.append(
        make_graphic_text_layer(
            uid=uid,
            name="Translation Text",
            text=clean_trans,
            pos_x=x0 + 52.0 * sx,
            pos_y=y0 + 30.0 * sy,
            font_size=font_px * sf,
            fill_color=RGBA_ESPRESSO_INK,
            font="Inter",
            font_style="Bold",
            align=1,  # Center
            box_width=box_w,
            box_height=0.0,
            leading=8.0 * sf,
        )
    )
    uid += 1

    if clean_spoken:
        spoken_y = y0 + (108.0 + (n_lines - 1) * 70.0) * sy
        layers.append(
            make_graphic_text_layer(
                uid=uid,
                name="Original Spoken Text",
                text=clean_spoken,
                pos_x=x0 + 52.0 * sx,
                pos_y=spoken_y,
                font_size=38.0 * sf,
                fill_color=RGBA_UMBER_INK,
                font="Inter",
                font_style="Medium",
                align=1,
                box_width=box_w,
                box_height=0.0,
            )
        )
    return layers


def assert_vector_graphic_layout_integrity(layers: list[dict[str, Any]], clip_name: str = "") -> None:
    """Build-time geometric bounding-box audit for FilmCraft vector cards (`V2` badges & `V3` subtitles).

    Verifies that every text layer stays strictly inside its Parchment Card bounds and never collides with
    an Era Pill or Subtitle row (accounting for FilmCraft's Area-Text `box_width > 0` top-left origin vs
    Point-Text `box_width == 0` baseline origin).
    """
    card_rect: tuple[float, float, float, float] | None = None
    text_boxes: list[tuple[str, float, float]] = []

    for lyr in layers:
        eff = lyr.get("effect")
        p = lyr.get("params") or {}
        lname = str((p.get("name") or {}).get("value", {}).get("Text", ""))
        if eff == "graphic_shape" and "Card" in lname:
            pos = (p.get("position") or {}).get("value", {}).get("Vec2", {})
            sz = (p.get("size") or {}).get("value", {}).get("Vec2", {})
            cx, cy = float(pos.get("x", 0.0)), float(pos.get("y", 0.0))
            cw, ch = float(sz.get("x", 0.0)), float(sz.get("y", 0.0))
            card_rect = (cx - cw / 2.0, cy - ch / 2.0, cx + cw / 2.0, cy + ch / 2.0)
        elif eff == "graphic_text":
            pos = (p.get("position") or {}).get("value", {}).get("Vec2", {})
            px, py = float(pos.get("x", 0.0)), float(pos.get("y", 0.0))
            fsz = float((p.get("size") or {}).get("value", {}).get("Float", 48.0))
            bw = float((p.get("box_width") or {}).get("value", {}).get("Float", 0.0))
            txt = str((p.get("text") or {}).get("value", {}).get("Text", ""))
            is_bold = "Bold" in str((p.get("font_style") or {}).get("value", {}).get("Text", ""))
            if bw <= 0.01:
                # Point Text: `py` is baseline (glyphs ascend ~0.78*fsz above `py`)
                y_top = py - fsz * 0.80
                y_bot = py + fsz * 0.22
                if lname != "Era Pill":
                    raise ValueError(
                        f"[VECTOR-CARD-GUARD] '{clip_name}' layer '{lname}' uses box_width=0.0 (Point-Text baseline mode), "
                        f"which shifts text upward outside the card! Always use box_width > 0 (Area-Text top-left origin)."
                    )
            else:
                # Area Text: `py` is top-left corner (glyphs descend downward, wrapping if est_w > bw)
                est_w = _estimate_inter_text_width_px(txt, fsz, bold=is_bold)
                n_lines = 1 if est_w <= bw else max(2, int(math.ceil(est_w / max(180.0, bw * 0.90))))
                y_top = py
                y_bot = py + n_lines * fsz * 1.16
                if card_rect is not None and px + min(est_w, bw) > card_rect[2] - 8.0:
                    raise ValueError(
                        f"[VECTOR-CARD-GUARD] '{clip_name}' layer '{lname}' horizontal box ({px + min(est_w, bw):.1f}) "
                        f"exceeds card right edge ({card_rect[2]:.1f})."
                    )
            if card_rect is not None:
                if y_top < card_rect[1] + 6.0 or y_bot > card_rect[3] - 6.0:
                    raise ValueError(
                        f"[VECTOR-CARD-GUARD] '{clip_name}' layer '{lname}' vertical span [{y_top:.1f}..{y_bot:.1f}] "
                        f"protrudes outside card vertical bounds [{card_rect[1]:.1f}..{card_rect[3]:.1f}]."
                    )
            text_boxes.append((lname, y_top, y_bot))

    text_boxes.sort(key=lambda t: t[1])
    for i in range(len(text_boxes) - 1):
        n1, _t1, b1 = text_boxes[i]
        n2, t2, _b2 = text_boxes[i + 1]
        if b1 > t2 + 2.0:
            raise ValueError(
                f"[VECTOR-CARD-GUARD] '{clip_name}' vertical text collision: '{n1}' bottom ({b1:.1f}) "
                f"overlaps '{n2}' top ({t2:.1f})!"
            )


def build_vector_graphic_track_clip(
    clip_id: int,
    graphic_item_id: int,
    ov: dict[str, Any],
    seq_w: int = 3840,
    seq_h: int = 2160,
) -> dict[str, Any]:
    """Construct a complete `TrackItem` dict for `V2` or `V3` using native FilmCraft vector layers."""
    vg = ov["vector_graphic"]
    st_s = float(ov["start_s"])
    dur_s = float(ov["dur_s"])
    fade_in_s = float(ov.get("fade_in_s", 0.25))
    fade_out_s = float(ov.get("fade_out_s", 0.30))
    target_track = ov.get("track", "V3" if vg.get("kind") == "translation_subtitle" else "V2")
    ticks_per_frame = TICKS_PER_SEC // 30

    base_effects = _make_clip_base_effects(
        seq_w=seq_w,
        seq_h=seq_h,
        dur_s=dur_s,
        fade_in_s=fade_in_s,
        fade_out_s=fade_out_s,
    )
    if vg.get("kind") == "translation_subtitle":
        layers = build_vector_subtitle_layers(
            translation_text=vg.get("translation_text", ""),
            spoken_text=vg.get("spoken_text", ""),
            accent=vg.get("accent", "crimson"),
            seq_w=seq_w,
            seq_h=seq_h,
        )
        clip_name = f"Sub: {_clean_text(vg.get('translation_text', ''))[:28]}"
        label = "Mango"
    else:
        layers = build_vector_badge_layers(
            title=vg.get("title", ""),
            subtitle=vg.get("subtitle", ""),
            pill_text=vg.get("pill_text", ""),
            position=vg.get("position", "bottom_left"),
            accent=vg.get("accent", "crimson"),
            seq_w=seq_w,
            seq_h=seq_h,
            bg_opacity=float(vg.get("bg_opacity", 94.0)),
        )
        clip_name = f"Badge: {_clean_text(vg.get('title', ''))[:28]}"
        label = "Rose" if target_track == "V2" else "Cerulean"

    assert_vector_graphic_layout_integrity(layers, clip_name=clip_name)

    return {
        "id": int(clip_id),
        "item": int(graphic_item_id),
        "name": clip_name,
        "label": label,
        "start": int(round(st_s * 30)) * ticks_per_frame,
        "duration": max(ticks_per_frame, int(round(dur_s * 30)) * ticks_per_frame),
        "source_in": 0,
        "speed": 1.0,
        "reverse": False,
        "enabled": True,
        "link": None,
        "group": None,
        "effects": base_effects + layers,
        "markers": [],
        "gain_db": 0.0,
        "frame_hold": None,
        "scale_to_frame": False,
    }


def build_batch_graphics_set_command(
    clip_ids: list[int],
    layer: int | str,
    props: dict[str, Any],
) -> dict[str, Any]:
    """Build FilmCraft v0.21.1's atomic multi-clip `graphics.set {"clips": [...]}` command."""
    return {
        "id": "graphics.set",
        "params": {
            "clips": [int(c) for c in clip_ids],
            "layer": layer,
            "props": dict(props),
        },
    }


def get_filmcraft_user_graphics_templates_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "FilmCraft" / "Graphics Templates"


def export_agvs_fcgt_templates(
    studio_root: Path | None = None,
    install_to_user_library: bool = True,
) -> list[Path]:
    """Export AGVS Warm Vintage `.fcgt` templates to `03_Style_Presets/graphics_templates/` (and FilmCraft)."""
    root = studio_root or get_studio_root()
    out_dir = root / "03_Style_Presets" / "graphics_templates"
    out_dir.mkdir(parents=True, exist_ok=True)
    user_dir = get_filmcraft_user_graphics_templates_dir()
    if install_to_user_library:
        user_dir.mkdir(parents=True, exist_ok=True)

    default_dur = 5 * TICKS_PER_SEC
    templates: list[tuple[str, dict[str, Any]]] = [
        (
            "AGVS_Warm_Vintage_Badge.fcgt",
            {
                "format": "filmcraft.graphicsTemplate",
                "version": 1,
                "id": "user:agvs-warm-vintage-badge",
                "name": "AGVS Warm Vintage Badge",
                "category": "Lower Thirds",
                "description": "Warm Mediterranean Parchment lower-third character & landmark badge (#F4EFE6 + Postmark Crimson).",
                "author": "Antigravity Video Studio (@akomlik)",
                "license": "CC-BY-4.0",
                "tags": ["agvs", "vintage", "parchment", "lower-third", "badge"],
                "canvas": [3840, 2160],
                "duration": default_dur,
                "layers": build_vector_badge_layers(
                    title="Palm Springs · CV Link",
                    subtitle="Warm December Afternoon Ride with Nina",
                    position="bottom_left",
                    accent="crimson",
                ),
                "graphic": {"intro_frames": 8, "outro_frames": 9},
                "controls": [
                    {"id": "title", "name": "Title", "kind": "text", "layer": 3, "param": "text"},
                    {"id": "subtitle", "name": "Subtitle", "kind": "text", "layer": 4, "param": "text"},
                    {"id": "accent_color", "name": "Accent Bar Color", "kind": "color", "layer": 2, "param": "fill_color"},
                ],
            },
        ),
        (
            "AGVS_Flashback_Memory_Badge.fcgt",
            {
                "format": "filmcraft.graphicsTemplate",
                "version": 1,
                "id": "user:agvs-flashback-memory-badge",
                "name": "AGVS Flashback Memory Badge",
                "category": "Callouts",
                "description": "Warm Vintage archival flashback card with date/era pill header.",
                "author": "Antigravity Video Studio (@akomlik)",
                "license": "CC-BY-4.0",
                "tags": ["agvs", "flashback", "archival", "parchment"],
                "canvas": [3840, 2160],
                "duration": default_dur,
                "layers": build_vector_badge_layers(
                    title="Cabo San Lucas · 40th Anniversary",
                    subtitle="True Raw-Fish Mexican Ceviche Benchmark",
                    pill_text="FLASHBACK · 2024",
                    position="top_left",
                    accent="amber",
                ),
                "graphic": {"intro_frames": 8, "outro_frames": 9},
                "controls": [
                    {"id": "era_pill", "name": "Era / Date Pill", "kind": "text", "layer": 3, "param": "text"},
                    {"id": "title", "name": "Title", "kind": "text", "layer": 4, "param": "text"},
                    {"id": "subtitle", "name": "Detail", "kind": "text", "layer": 5, "param": "text"},
                ],
            },
        ),
        (
            "AGVS_Translation_Subtitle_Card.fcgt",
            {
                "format": "filmcraft.graphicsTemplate",
                "version": 1,
                "id": "user:agvs-translation-subtitle-card",
                "name": "AGVS Translation Subtitle Card",
                "category": "Titles",
                "description": "Warm Vintage Parchment bottom-center translation subtitle card with top Postmark Crimson rule.",
                "author": "Antigravity Video Studio (@akomlik)",
                "license": "CC-BY-4.0",
                "tags": ["agvs", "subtitle", "translation", "v3"],
                "canvas": [3840, 2160],
                "duration": 4 * TICKS_PER_SEC,
                "layers": build_vector_subtitle_layers(
                    translation_text="We rode out into 67 °F December sunshine!",
                    accent="crimson",
                ),
                "graphic": {"intro_frames": 6, "outro_frames": 8},
                "controls": [
                    {"id": "translation", "name": "Translation Text", "kind": "text", "layer": 3, "param": "text"},
                    {"id": "rule_color", "name": "Top Rule Color", "kind": "color", "layer": 2, "param": "fill_color"},
                ],
            },
        ),
    ]

    written: list[Path] = []
    for fname, payload in templates:
        txt = json.dumps(payload, indent=2, ensure_ascii=False)
        studio_p = out_dir / fname
        studio_p.write_text(txt, encoding="utf-8")
        written.append(studio_p)
        if install_to_user_library:
            (user_dir / fname).write_text(txt, encoding="utf-8")
    return written
