"""Warm Vintage Parchment cards, Cyrillic bold parity, emoji stripping, speech pagination, and HUD/map widgets."""

from __future__ import annotations

import datetime as dt
import math
import re
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from agvs_core.config import find_binary
from agvs_core.telemetry_gpx import (
    ACTIVITY_SPEED_THRESHOLDS,
    haversine_m,
    load_gpx_track as load_gpx_stream,
    select_primary_ride_gpx,
    should_show_telemetry_hud,
)

# ---------------------------------------------------------------------------
# Color Palette: Warm Mediterranean Parchment & Postage Ink
# ---------------------------------------------------------------------------
COLOR_PARCHMENT_FILL = (244, 239, 230, 242)   # rgba(244, 239, 230, 0.95) (#F4EFE6)
COLOR_ESPRESSO_INK = (35, 31, 29, 255)        # #231F1D (Primary titles, names, metrics)
COLOR_UMBER_INK = (74, 63, 53, 255)           # #4A3F35 (Roles, subtitles, labels)
COLOR_BORDER_UMBER = (92, 80, 67, 255)        # #5C5043 (Outer 3px border)
COLOR_NEATLINE = (216, 207, 192, 255)         # #D8CFC0 (Inner 1px neatline)
COLOR_CRIMSON = (184, 58, 42, 255)            # #B83A2A (Accent stripe, highlights)
COLOR_FOREST_GREEN = (45, 106, 79, 255)       # #2D6A4F (Start pin, normal metrics)
DEFAULT_HUD_OPACITY = 0.50                    # ~50% translucent glassmorphic HUD default

# Comprehensive Unicode emoji / pictograph / variation-selector / ZWJ stripper
# Preserves heavy right-wards arrow \u2794 ('➔') used in route subtitle specs.
_EMOJI_RE = re.compile(
    r"(?!\u2794)[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE00-\uFE0F\u200D\u2300-\u23FF\u2B50\u2B55]+"
)


def strip_unicode_emojis(text: str) -> str:
    """Strip all Unicode emojis, variation selectors, and ZWJ sequences for clean Pillow rendering."""
    if not text:
        return ""
    cleaned = _EMOJI_RE.sub("", str(text))
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


# ---------------------------------------------------------------------------
# Strict macOS Apple Font Loader (Zero Monospace, Zero Emojis, Cyrillic Bold Parity)
# ---------------------------------------------------------------------------
def load_apple_font(role: str, size: int, text: str = "") -> ImageFont.FreeTypeFont:
    """
    Load native macOS .ttc/.ttf fonts with explicit face indices for Pillow rendering.
    Automatically enforces Cyrillic stroke-weight parity (Helvetica Neue Bold / Arial Bold)
    whenever Cyrillic characters are present.
    """
    if text and re.search(r"[\u0400-\u04FF]", text):
        cyrillic_candidates: list[tuple[str, int | None]] = [
            ("/System/Library/Fonts/HelveticaNeue.ttc", 1),            # Bold
            ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", None),
            ("/System/Library/Fonts/Helvetica.ttc", 1),
        ]
        for path, idx in cyrillic_candidates:
            p = Path(path)
            if p.exists():
                try:
                    if idx is not None and path.endswith(".ttc"):
                        return ImageFont.truetype(str(p), size=size, index=idx)
                    return ImageFont.truetype(str(p), size=size)
                except Exception:
                    continue

    candidates: dict[str, list[tuple[str, int | None]]] = {
        "card_title": [
            ("/System/Library/Fonts/Avenir Next.ttc", 8),             # Heavy
            ("/System/Library/Fonts/Avenir Next.ttc", 0),             # Bold
            ("/System/Library/Fonts/Supplemental/Futura.ttc", 4),     # Condensed ExtraBold
        ],
        "card_subtitle": [
            ("/System/Library/Fonts/Avenir Next.ttc", 2),             # Demi Bold
            ("/System/Library/Fonts/HelveticaNeue.ttc", 6),           # Medium
        ],
        "stamp_mono": [
            ("/System/Library/Fonts/Supplemental/AmericanTypewriter.ttc", 2),  # Bold
            ("/System/Library/Fonts/Supplemental/Courier New Bold.ttf", None),
            ("/System/Library/Fonts/SFNSMono.ttf", None),
        ],
        "stamp_typewriter": [
            ("/System/Library/Fonts/Supplemental/AmericanTypewriter.ttc", 2),  # Bold
            ("/System/Library/Fonts/SFNSMono.ttf", None),
        ],
        "postcard_script": [
            ("/System/Library/Fonts/Supplemental/Georgia Italic.ttf", None),
            ("/System/Library/Fonts/Supplemental/SnellRoundhand.ttc", 1),      # Bold
            ("/System/Library/Fonts/Supplemental/Bradley Hand.ttf", None),
        ],
        "hero_title": [
            ("/System/Library/Fonts/Avenir Next.ttc", 8),             # Heavy
            ("/System/Library/Fonts/Supplemental/Futura.ttc", 4),
            ("/System/Library/Fonts/HelveticaNeue.ttc", 8),           # Condensed Black
        ],
        "section_header": [
            ("/System/Library/Fonts/Avenir Next.ttc", 0),             # Bold
            ("/System/Library/Fonts/Supplemental/Futura.ttc", 2),     # Bold
            ("/System/Library/Fonts/HelveticaNeue.ttc", 1),           # Bold
        ],
        "body_bold": [
            ("/System/Library/Fonts/Avenir Next.ttc", 2),             # Demi Bold
            ("/System/Library/Fonts/HelveticaNeue.ttc", 6),           # Medium
        ],
        "body_regular": [
            ("/System/Library/Fonts/HelveticaNeue.ttc", 0),           # Regular
            ("/System/Library/Fonts/Avenir Next.ttc", 7),             # Regular
        ],
    }

    for path, idx in candidates.get(role, candidates["card_subtitle"]):
        p = Path(path)
        if p.exists():
            try:
                if idx is not None and path.endswith(".ttc"):
                    return ImageFont.truetype(str(p), size=size, index=idx)
                return ImageFont.truetype(str(p), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _load_font(size: int, bold: bool = False, text: str = "") -> ImageFont.FreeTypeFont:
    role = "card_title" if bold else "card_subtitle"
    return load_apple_font(role, size, text=text)


# ---------------------------------------------------------------------------
# Continuous-Take Multi-Sentence Speech Pagination
# ---------------------------------------------------------------------------
def _split_chunk_to_max_chars(chunk: str, max_chars: int) -> list[str]:
    if len(chunk) <= max_chars:
        return [chunk]
    # Try clause boundaries first (, ; : — –)
    clauses = [c.strip() for c in re.split(r"(?<=[,;:\u2014\u2013])\s+", chunk) if c.strip()]
    if len(clauses) > 1 and all(len(c) <= max_chars for c in clauses):
        return clauses

    # Word-level balanced split fallback
    words = chunk.split()
    out: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if len(cand) <= max_chars or not cur:
            cur = cand
        else:
            out.append(cur)
            cur = w
    if cur:
        out.append(cur)
    return out


def _normalize_timed_phrases_for_window(
    timed_phrases: list[dict[str, Any]] | None,
    win_start_s: float,
    total_dur_s: float,
) -> list[dict[str, Any]]:
    """
    Normalize `whisper-cli` segment/word dicts (`start_s`/`start`/`offsets.from`) into timeline-global
    `[{"start_s": float, "end_s": float, "text": str}, ...]` sorted monotonically within `[win_start_s, win_end_s]`.
    Automatically detects `0.0`-relative clip/subclip timestamps vs timeline-global timestamps.
    """
    if not timed_phrases:
        return []
    parsed: list[dict[str, Any]] = []
    for raw in timed_phrases:
        if not isinstance(raw, dict):
            continue
        st_val = raw.get("start_s", raw.get("start", raw.get("from_s", raw.get("t0"))))
        ed_val = raw.get("end_s", raw.get("end", raw.get("to_s", raw.get("t1"))))
        if st_val is None and isinstance(raw.get("offsets"), dict):
            off = raw["offsets"]
            if off.get("from") is not None:
                st_val = float(off["from"]) / 1000.0
            if off.get("to") is not None:
                ed_val = float(off["to"]) / 1000.0
        if st_val is None:
            continue
        try:
            st_f = float(st_val)
            ed_f = float(ed_val) if ed_val is not None else st_f
        except (TypeError, ValueError):
            continue
        parsed.append({
            "start_s": st_f,
            "end_s": max(st_f, ed_f),
            "text": strip_unicode_emojis(str(raw.get("text") or "")),
        })

    if len(parsed) < 2:
        return []

    parsed.sort(key=lambda x: x["start_s"])
    min_st = parsed[0]["start_s"]
    max_st = parsed[-1]["start_s"]
    if win_start_s > 0.5 and min_st < (win_start_s - 0.35) and max_st <= (total_dur_s + 0.5):
        for item in parsed:
            item["start_s"] = win_start_s + item["start_s"]
            item["end_s"] = win_start_s + item["end_s"]

    win_end_s = win_start_s + total_dur_s
    in_bounds = [
        p for p in parsed
        if (win_start_s - 0.6) <= p["start_s"] <= (win_end_s + 0.2)
    ]
    return in_bounds if len(in_bounds) >= 2 else []


def paginate_speech_segments(
    text: str,
    start_s: float,
    total_dur_s: float,
    max_chars_per_page: int = 95,
    timed_phrases: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """
    Split continuous multi-sentence on-camera speech (> max_chars_per_page) into
    sequential card pages summing to `total_dur_s`.
    When `timed_phrases` (from `whisper-cli` segment/word timestamps) are provided, snaps
    Card k -> Card k+1 transitions (`start_s`, `dur_s`) to the actual acoustic onset of the
    next phrase—holding the active card steady across natural breathing pauses with zero blank
    visual gap—falling back to word-count proportional timing strictly when timestamps are unavailable.
    """
    clean = strip_unicode_emojis(text)
    win_start = round(float(start_s), 2)
    win_dur = round(float(total_dur_s), 2)
    if not clean or len(clean) <= max_chars_per_page:
        return [{"text": clean, "start_s": win_start, "dur_s": win_dur}]

    raw_sentences = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", clean) if s.strip()]
    atomic_chunks: list[str] = []
    for sent in raw_sentences:
        atomic_chunks.extend(_split_chunk_to_max_chars(sent, max_chars_per_page))

    pages_text: list[str] = []
    cur = ""
    for ch in atomic_chunks:
        cand = f"{cur} {ch}".strip() if cur else ch
        if len(cand) <= max_chars_per_page:
            cur = cand
        else:
            if cur:
                pages_text.append(cur)
            cur = ch
    if cur:
        pages_text.append(cur)

    if len(pages_text) <= 1:
        pages_text = _split_chunk_to_max_chars(clean, max_chars_per_page)

    n_pages = len(pages_text)
    word_counts = [max(1, len(p.split())) for p in pages_text]
    total_words = sum(word_counts)

    norm_phrases = _normalize_timed_phrases_for_window(timed_phrases, float(start_s), float(total_dur_s))
    if n_pages >= 2 and len(norm_phrases) >= n_pages:
        m_phr = len(norm_phrases)
        phr_wcs = [max(1, len(p["text"].split())) if p["text"] else 1 for p in norm_phrases]
        tot_phr_words = sum(phr_wcs)
        phr_cum_frac = [sum(phr_wcs[:j]) / tot_phr_words for j in range(m_phr + 1)]
        phr_first_tok = [
            (re.findall(r"[\w]+", p["text"].lower()) or [""])[0]
            for p in norm_phrases
        ]

        chosen_indices: list[int] = [0]
        prev_j = 0
        for k in range(1, n_pages):
            target_frac = sum(word_counts[:k]) / total_words
            min_j = prev_j + 1
            max_j = m_phr - (n_pages - k)
            if min_j > max_j:
                chosen_indices = []
                break
            if m_phr == n_pages:
                best_j = k
            else:
                page_open_tok = (re.findall(r"[\w]+", pages_text[k].lower()) or [""])[0]
                tok_candidates = [
                    j for j in range(min_j, max_j + 1)
                    if page_open_tok and len(page_open_tok) >= 3 and phr_first_tok[j] == page_open_tok
                ]
                pool = tok_candidates if tok_candidates else list(range(min_j, max_j + 1))
                best_j = min(pool, key=lambda j: abs(phr_cum_frac[j] - target_frac))
            chosen_indices.append(best_j)
            prev_j = best_j

        if len(chosen_indices) == n_pages:
            win_end = round(float(start_s) + float(total_dur_s), 2)
            boundaries: list[float] = [win_start]
            valid_snap = True
            for k in range(1, n_pages):
                onset_s = round(float(norm_phrases[chosen_indices[k]]["start_s"]), 2)
                min_allowed = round(boundaries[-1] + 0.30, 2)
                max_allowed = round(win_end - 0.30 * (n_pages - k), 2)
                if min_allowed > max_allowed:
                    valid_snap = False
                    break
                snapped = min(max_allowed, max(min_allowed, onset_s))
                boundaries.append(snapped)
            boundaries.append(win_end)
            if valid_snap:
                snapped_pages: list[dict[str, Any]] = []
                for idx in range(n_pages):
                    p_st = boundaries[idx]
                    p_dur = round(boundaries[idx + 1] - p_st, 2)
                    snapped_pages.append({
                        "text": pages_text[idx],
                        "start_s": p_st,
                        "dur_s": p_dur,
                    })
                return snapped_pages

    pages: list[dict[str, Any]] = []
    cur_start = win_start
    allocated = 0.0
    for idx, (ptxt, wc) in enumerate(zip(pages_text, word_counts)):
        if idx == n_pages - 1:
            dur = max(0.2, round(float(total_dur_s) - allocated, 2))
        else:
            dur = max(0.4, round(float(total_dur_s) * (wc / total_words), 2))
            allocated = round(allocated + dur, 2)
        pages.append({
            "text": ptxt,
            "start_s": cur_start,
            "dur_s": dur,
        })
        cur_start = round(cur_start + dur, 2)

    return pages


# ---------------------------------------------------------------------------
# Reusable AGVS Vintage Field Card Helper
# ---------------------------------------------------------------------------
def draw_vintage_card(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    accent_side: str = "left",
    radius: int = 18,
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    accent_width: int | None = None,
    bg_alpha: int | None = None,
) -> None:
    """Render the unified Warm Vintage Parchment card with soft drop shadow, neatline, and accent bar."""
    x0, y0, x1, y1 = box
    cw = max(10, x1 - x0)
    ch = max(10, y1 - y0)

    eff_bg_alpha = COLOR_PARCHMENT_FILL[3] if bg_alpha is None else max(40, min(255, int(bg_alpha)))
    is_translucent = eff_bg_alpha < 210
    shadow_alpha = 97 if not is_translucent else max(18, int(round(97 * (eff_bg_alpha / 242.0) * 0.65)))
    fill_col = (COLOR_PARCHMENT_FILL[0], COLOR_PARCHMENT_FILL[1], COLOR_PARCHMENT_FILL[2], eff_bg_alpha)
    border_col = (
        COLOR_BORDER_UMBER
        if not is_translucent
        else (COLOR_BORDER_UMBER[0], COLOR_BORDER_UMBER[1], COLOR_BORDER_UMBER[2], min(255, max(80, int(round(eff_bg_alpha * 1.15)))))
    )
    neatline_col = (
        COLOR_NEATLINE
        if not is_translucent
        else (COLOR_NEATLINE[0], COLOR_NEATLINE[1], COLOR_NEATLINE[2], min(255, max(64, int(round(eff_bg_alpha * 0.90)))))
    )
    eff_accent = (
        accent_color
        if not is_translucent
        else (accent_color[0], accent_color[1], accent_color[2], min(255, max(155, int(round(eff_bg_alpha * 1.55)))))
    )

    pad = 48
    s_img = Image.new("RGBA", (cw + pad * 2, ch + pad * 2), (0, 0, 0, 0))
    s_draw = ImageDraw.Draw(s_img)
    s_draw.rounded_rectangle([pad, pad, pad + cw, pad + ch], radius=radius, fill=(25, 20, 16, shadow_alpha))
    s_blur = s_img.filter(ImageFilter.GaussianBlur(14))
    canvas.alpha_composite(s_blur, (x0 - pad + 6, y0 - pad + 10))

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=fill_col, outline=border_col, width=3)
    draw.rounded_rectangle([x0 + 8, y0 + 8, x1 - 8, y1 - 8], radius=max(4, radius - 6), outline=neatline_col, width=1)

    if accent_side == "left":
        aw = accent_width if accent_width is not None else 20
        draw.rounded_rectangle([x0 + 18, y0 + 16, x0 + 18 + aw, y1 - 16], radius=5, fill=accent_color)
    elif accent_side == "top":
        aw = accent_width if accent_width is not None else 16
        draw.rounded_rectangle([x0 + 24, y0 + 12, x1 - 24, y0 + 12 + aw], radius=5, fill=accent_color)


# ---------------------------------------------------------------------------
# Corner Map Widget (Imperial EN & Metric RU/UA)
# ---------------------------------------------------------------------------
def render_corner_map_widget(
    gpx_points: list[dict],
    target_idx: int,
    scene_label: str,
    out_png: Path,
    canvas_size: tuple[int, int] = (3840, 2160),
    lang: str = "en",
    return_header_text: bool = False,
) -> Path | str:
    """Render a 4K transparent overlay PNG with a Warm Vintage Parchment GPX Route Map card."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    card_w, card_h = 760, 560
    x0 = w - card_w - 96
    y0 = 96
    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="left", radius=22, accent_color=COLOR_CRIMSON)
    draw = ImageDraw.Draw(img)

    pt = gpx_points[min(max(target_idx, 0), len(gpx_points) - 1)]
    clean_scene = strip_unicode_emojis(scene_label)[:38]

    lang_norm = (lang or "en").lower()
    if lang_norm in ("ru", "ua", "uk"):
        dist_km = float(pt.get("dist_km", float(pt.get("dist_mi", 0.0)) * 1.609344))
        last_pt = gpx_points[-1] if gpx_points else {}
        tot_km = float(last_pt.get("dist_km", float(last_pt.get("dist_mi", 0.0)) * 1.609344))
        ele_m = int(pt.get("ele_m", round(float(pt.get("ele", float(pt.get("ele_ft", 0)) * 0.3048)))))
        hdr_text = f"КМ {dist_km:.1f} / {tot_km:.1f} КМ  ·  {ele_m} М"
    else:
        tot_mi = float(gpx_points[-1]["dist_mi"]) if gpx_points else 0.0
        hdr_text = f"MILE {pt['dist_mi']:.1f} / {tot_mi:.1f} MI  ·  {pt['ele_ft']} FT"

    font_hdr = load_apple_font("card_title", 32, text=hdr_text)
    font_sub = load_apple_font("card_subtitle", 26, text=clean_scene)

    draw.text((x0 + 48, y0 + 22), hdr_text, font=font_hdr, fill=COLOR_CRIMSON)
    draw.text((x0 + 48, y0 + 64), clean_scene, font=font_sub, fill=COLOR_UMBER_INK)
    draw.line([(x0 + 42, y0 + 106), (x1 - 32, y0 + 106)], fill=COLOR_NEATLINE, width=2)

    lats = [p["lat"] for p in gpx_points]
    lons = [p["lon"] for p in gpx_points]
    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)
    cos_lat = math.cos(math.radians((min_lat + max_lat) / 2.0))

    dx = max((max_lon - min_lon) * cos_lat, 1e-5)
    dy = max(max_lat - min_lat, 1e-5)

    pad_x, pad_y = 52, 40
    map_x0, map_y0 = x0 + pad_x, y0 + 120 + pad_y
    map_w = card_w - 2 * pad_x
    map_h = (card_h - 120) - 2 * pad_y

    scale = min(map_w / dx, map_h / dy)
    ox = map_x0 + (map_w - dx * scale) / 2.0
    oy = map_y0 + (map_h - dy * scale) / 2.0

    def to_xy(lat: float, lon: float) -> tuple[float, float]:
        px = ox + (lon - min_lon) * cos_lat * scale
        py = oy + (max_lat - lat) * scale
        return (px, py)

    full_xy = [to_xy(p["lat"], p["lon"]) for p in gpx_points[::3]]
    if len(full_xy) >= 2:
        draw.line(full_xy, fill=(180, 168, 150, 160), width=6, joint="curve")

    done_xy = [to_xy(p["lat"], p["lon"]) for p in gpx_points[: max(target_idx + 1, 2) : 2]]
    if len(done_xy) >= 2:
        draw.line(done_xy, fill=COLOR_CRIMSON, width=8, joint="curve")

    sx, sy = to_xy(gpx_points[0]["lat"], gpx_points[0]["lon"])
    draw.ellipse([sx - 9, sy - 9, sx + 9, sy + 9], fill=COLOR_FOREST_GREEN, outline=(252, 249, 242, 255), width=2)

    cx, cy = to_xy(pt["lat"], pt["lon"])
    draw.ellipse([cx - 24, cy - 24, cx + 24, cy + 24], fill=(184, 58, 42, 75))
    draw.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], fill=COLOR_CRIMSON, outline=(252, 249, 242, 255), width=3)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    if return_header_text:
        return hdr_text
    return out_png


# ---------------------------------------------------------------------------
# Telemetry HUD Widget
# ---------------------------------------------------------------------------
_HUD_POS_SUFFIXES: dict[str, str] = {
    "top_left": "",
    "bottom_right": "_br",
    "bottom_left": "_bl",
    "top_right": "_tr",
}


def _hud_box_for_position(
    position: str,
    hud_w: int,
    hud_h: int,
    canvas_size: tuple[int, int] = (3840, 2160),
    margin: int = 88,
) -> tuple[int, int, int, int]:
    w, h = canvas_size
    pos_norm = (position or "top_left").strip().lower()
    if pos_norm == "bottom_right":
        x0, y0 = w - hud_w - margin, h - hud_h - margin
    elif pos_norm == "bottom_left":
        x0, y0 = margin, h - hud_h - margin
    elif pos_norm == "top_right":
        x0, y0 = w - hud_w - margin, margin
    else:
        x0, y0 = margin, margin
    return (x0, y0, x0 + hud_w, y0 + hud_h)


def render_telemetry_hud_widget(
    pt: dict,
    out_png: Path,
    highlight_reason: str = "",
    canvas_size: tuple[int, int] = (3840, 2160),
    units: str = "imperial",
    lang: str = "en",
    position: str = "top_left",
    opacity: float = DEFAULT_HUD_OPACITY,
) -> Path:
    """Render a 4K transparent overlay PNG with a half-transparent Warm Vintage Parchment Telemetry HUD."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    hud_w, hud_h = 1320, 224
    x0, y0, x1, y1 = _hud_box_for_position(position, hud_w, hud_h, canvas_size=canvas_size, margin=88)
    bg_alpha = max(60, min(255, int(round(float(opacity) * 255.0))))

    draw_vintage_card(
        img,
        (x0, y0, x1, y1),
        accent_side="left",
        radius=22,
        accent_color=COLOR_CRIMSON,
        bg_alpha=bg_alpha,
    )
    draw = ImageDraw.Draw(img)

    font_val = load_apple_font("hero_title", 68)

    if units == "metric":
        spd_kmh = pt.get("spd_kmh", pt.get("spd_mph", 0.0) * 1.609344)
        ele_m = pt.get("ele_m", int(round(pt.get("ele_ft", 0) * 0.3048)))
        font_unit = load_apple_font("section_header", 30, text="КМ/Ч ВАТТ УД/МИН М КМ/ГОД УД/ХВ")
        font_lbl = load_apple_font("card_subtitle", 25, text="СКОРОСТЬ МОЩНОСТЬ ПУЛЬС УКЛОН ШВИДКІСТЬ ПОТУЖНІСТЬ УХИЛ")
        if lang in ("ua", "uk"):
            metrics = [
                ("ШВИДКІСТЬ", f"{spd_kmh:.1f}", "КМ/ГОД", COLOR_CRIMSON),
                ("ПОТУЖНІСТЬ", str(pt.get("pwr", 0)), "ВАТТ", COLOR_CRIMSON),
                ("ПУЛЬС", str(pt.get("hr", 0)), "УД/ХВ", COLOR_CRIMSON),
                ("УХИЛ", f"{pt.get('grad_pct', 0.0):+.1f}%", f"{ele_m} М", COLOR_FOREST_GREEN),
            ]
        elif lang == "ru":
            metrics = [
                ("СКОРОСТЬ", f"{spd_kmh:.1f}", "КМ/Ч", COLOR_CRIMSON),
                ("МОЩНОСТЬ", str(pt.get("pwr", 0)), "ВАТТ", COLOR_CRIMSON),
                ("ПУЛЬС", str(pt.get("hr", 0)), "УД/МИН", COLOR_CRIMSON),
                ("УКЛОН", f"{pt.get('grad_pct', 0.0):+.1f}%", f"{ele_m} М", COLOR_FOREST_GREEN),
            ]
        else:
            metrics = [
                ("SPEED", f"{spd_kmh:.1f}", "KM/H", COLOR_CRIMSON),
                ("POWER", str(pt.get("pwr", 0)), "WATTS", COLOR_CRIMSON),
                ("HEART RATE", str(pt.get("hr", 0)), "BPM", COLOR_CRIMSON),
                ("GRADE", f"{pt.get('grad_pct', 0.0):+.1f}%", f"{ele_m} M", COLOR_FOREST_GREEN),
            ]
    else:
        font_unit = load_apple_font("section_header", 30)
        font_lbl = load_apple_font("card_subtitle", 25)
        metrics = [
            ("SPEED", f"{pt.get('spd_mph', 0.0):.1f}", "MPH", COLOR_CRIMSON),
            ("POWER", str(pt.get("pwr", 0)), "WATTS", COLOR_CRIMSON),
            ("HEART RATE", str(pt.get("hr", 0)), "BPM", COLOR_CRIMSON),
            ("GRADE", f"{pt.get('grad_pct', 0.0):+.1f}%", f"{pt.get('ele_ft', 0)} FT", COLOR_FOREST_GREEN),
        ]

    div_col = (COLOR_NEATLINE[0], COLOR_NEATLINE[1], COLOR_NEATLINE[2], min(255, bg_alpha))
    use_halo = bg_alpha < 210
    halo_w = 2 if use_halo else 0
    halo_fill = (250, 246, 238, 175) if use_halo else None

    col_w = (hud_w - 44) // 4
    for idx, (label, val, unit, accent_col) in enumerate(metrics):
        cx = x0 + 44 + idx * col_w + 22
        if idx > 0:
            draw.line([(x0 + 44 + idx * col_w, y0 + 24), (x0 + 44 + idx * col_w, y1 - 24)], fill=div_col, width=2)
        draw.text((cx, y0 + 22), label, font=font_lbl, fill=COLOR_UMBER_INK, stroke_width=halo_w, stroke_fill=halo_fill)
        draw.text((cx, y0 + 60), val, font=font_val, fill=COLOR_ESPRESSO_INK, stroke_width=halo_w, stroke_fill=halo_fill)
        draw.text((cx, y0 + 152), unit, font=font_unit, fill=accent_col, stroke_width=halo_w, stroke_fill=halo_fill)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png


def render_social_post_flashback_card(
    source_image: Path,
    date_event_line: str,
    title_line: str,
    detail_line: str,
    out_png: Path,
    photo_crop: list[int] | tuple[int, int, int, int] | None = None,
    post_crop: list[int] | tuple[int, int, int, int] | None = None,
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """Render a 4K Warm-Parchment Picture-in-Picture archival social-post flashback card (clears V3 y>=1680)."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    clean_date = strip_unicode_emojis(date_event_line).replace("➔", "—").replace("→", "—")
    clean_title = strip_unicode_emojis(title_line).replace("➔", "—").replace("→", "—")
    clean_detail = strip_unicode_emojis(detail_line).replace("➔", "—").replace("→", "—")

    card_w, card_h = 3020, 1536
    x0 = (w - card_w) // 2
    y0 = 72
    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="top", radius=24, accent_color=accent_color, accent_width=18)
    draw = ImageDraw.Draw(img)

    max_hdr_w = card_w - 140
    f_pill = load_apple_font("section_header", 34, text=clean_date)
    pb = draw.textbbox((0, 0), clean_date, font=f_pill)
    pill_w = pb[2] - pb[0] + 44
    px0, py0 = x0 + 68, y0 + 38
    draw.rounded_rectangle([px0, py0, px0 + pill_w, py0 + 48], radius=10, fill=accent_color)
    draw.text((px0 + 22, py0 + 6), clean_date, font=f_pill, fill=(252, 249, 242, 255))

    t_sz = 64
    f_title = load_apple_font("card_title", t_sz, text=clean_title)
    while (draw.textbbox((0, 0), clean_title, font=f_title)[2] - draw.textbbox((0, 0), clean_title, font=f_title)[0]) > max_hdr_w and t_sz > 40:
        t_sz -= 2
        f_title = load_apple_font("card_title", t_sz, text=clean_title)
    draw.text((x0 + 68, y0 + 102), clean_title, font=f_title, fill=COLOR_ESPRESSO_INK)

    d_sz = 42
    f_sub = load_apple_font("card_subtitle", d_sz, text=clean_detail)
    while (draw.textbbox((0, 0), clean_detail, font=f_sub)[2] - draw.textbbox((0, 0), clean_detail, font=f_sub)[0]) > max_hdr_w and d_sz > 28:
        d_sz -= 2
        f_sub = load_apple_font("card_subtitle", d_sz, text=clean_detail)
    draw.text((x0 + 68, y0 + 186), clean_detail, font=f_sub, fill=COLOR_UMBER_INK)

    div_y = y0 + 254
    draw.line([(x0 + 64, div_y), (x1 - 64, div_y)], fill=COLOR_NEATLINE, width=2)

    src_im = Image.open(source_image).convert("RGB")
    sw, sh = src_im.size
    inner_y = div_y + 28
    inner_h = y1 - inner_y - 44

    if photo_crop and post_crop:
        ph_im = src_im.crop(tuple(int(v) for v in photo_crop))
        po_im = src_im.crop(tuple(int(v) for v in post_crop))

        left_x, left_w = x0 + 68, 2000
        right_x, right_w = left_x + left_w + 36, card_w - 68 - 2000 - 36 - 68

        # Left Polaroid frame
        draw.rounded_rectangle([left_x, inner_y, left_x + left_w, inner_y + inner_h], radius=14, fill=(255, 255, 255, 255), outline=COLOR_NEATLINE, width=2)
        pad = 16
        avail_lw, avail_lh = left_w - 2 * pad, inner_h - 2 * pad
        sc_l = min(avail_lw / max(1, ph_im.width), avail_lh / max(1, ph_im.height))
        nw_l, nh_l = int(round(ph_im.width * sc_l)), int(round(ph_im.height * sc_l))
        ph_res = ph_im.resize((nw_l, nh_l), Image.Resampling.LANCZOS).convert("RGBA")
        img.paste(ph_res, (left_x + (left_w - nw_l) // 2, inner_y + (inner_h - nh_l) // 2))

        # Right clean white social-post panel
        draw.rounded_rectangle([right_x, inner_y, right_x + right_w, inner_y + inner_h], radius=14, fill=(255, 255, 255, 255), outline=COLOR_NEATLINE, width=2)
        avail_rw, avail_rh = right_w - 28, inner_h - 28
        sc_r = min(avail_rw / max(1, po_im.width), avail_rh / max(1, po_im.height))
        nw_r, nh_r = int(round(po_im.width * sc_r)), int(round(po_im.height * sc_r))
        po_res = po_im.resize((nw_r, nh_r), Image.Resampling.LANCZOS).convert("RGBA")
        img.paste(po_res, (right_x + (right_w - nw_r) // 2, inner_y + (inner_h - nh_r) // 2))
    else:
        ph_im = src_im.crop(tuple(int(v) for v in photo_crop)) if photo_crop else src_im
        box_x, box_w = x0 + 68, card_w - 136
        draw.rounded_rectangle([box_x, inner_y, box_x + box_w, inner_y + inner_h], radius=14, fill=(255, 255, 255, 255), outline=COLOR_NEATLINE, width=2)
        sc = min((box_w - 32) / max(1, ph_im.width), (inner_h - 32) / max(1, ph_im.height))
        nw, nh = int(round(ph_im.width * sc)), int(round(ph_im.height * sc))
        img.paste(ph_im.resize((nw, nh), Image.Resampling.LANCZOS).convert("RGBA"), (box_x + (box_w - nw) // 2, inner_y + (inner_h - nh) // 2))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png



def render_live_telemetry_hud_series(
    gpx_points: list[dict],
    start_idx: int,
    timeline_start_s: float,
    dur_s: float,
    out_dir: Path,
    step_s: float = 1.0,
    canvas_size: tuple[int, int] = (3840, 2160),
) -> list[tuple[str, float, float]]:
    """Render a 1 Hz series of 4K transparent Telemetry HUD PNGs."""
    out_dir.mkdir(parents=True, exist_ok=True)
    entries: list[tuple[str, float, float]] = []
    t = 0.0
    sec_step = 0
    while t < dur_s - 1e-4:
        cur_dur = min(step_s, round(dur_s - t, 2))
        tl_s = round(timeline_start_s + t, 2)
        idx = min(max(start_idx + sec_step, 0), len(gpx_points) - 1)
        pt = gpx_points[idx]
        fname = f"hud_{int(round(tl_s * 10)):04d}.png"
        out_png = out_dir / fname
        render_telemetry_hud_widget(pt, out_png, canvas_size=canvas_size)
        entries.append((f"{out_dir.name}/{fname}", tl_s, cur_dur))
        t = round(t + cur_dur, 2)
        sec_step += max(1, int(round(step_s)))
    return entries


# ---------------------------------------------------------------------------
# Character Callout & Flashback Badges
# ---------------------------------------------------------------------------
def render_character_callout_badge(
    name_line: str,
    role_line: str,
    out_png: Path,
    position: str = "bottom_left",
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """Render a 4K transparent overlay PNG with a Warm Vintage Parchment Character Card."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    clean_name = strip_unicode_emojis(name_line)
    clean_role = strip_unicode_emojis(role_line)

    font_name = load_apple_font("card_title", 84, text=clean_name)
    font_role = load_apple_font("card_subtitle", 60, text=clean_role)

    dummy = Image.new("RGBA", (100, 100))
    d_measure = ImageDraw.Draw(dummy)

    nb = d_measure.textbbox((0, 0), clean_name, font=font_name)
    rb = d_measure.textbbox((0, 0), clean_role, font=font_role)
    name_w = nb[2] - nb[0]
    role_w = rb[2] - rb[0]

    role_lines = [clean_role]
    card_w = max(2200, min(2900, max(name_w, role_w) + 160))
    max_text_w = card_w - 160

    if role_w > max_text_w:
        words = clean_role.split()
        wrapped = []
        cur = ""
        for word in words:
            cand = f"{cur} {word}".strip() if cur else word
            cb = d_measure.textbbox((0, 0), cand, font=font_role)
            if cb[2] - cb[0] <= max_text_w:
                cur = cand
            else:
                if cur:
                    wrapped.append(cur)
                cur = word
        if cur:
            wrapped.append(cur)
        role_lines = wrapped

    is_wrapped = len(role_lines) > 1
    card_h = 320 if is_wrapped else 250

    if position == "bottom_right":
        x0 = w - card_w - 96
        y0 = 1640 if is_wrapped else 1710
    elif position == "top_left":
        x0 = 96
        y0 = 96
    else:
        x0 = 96
        y0 = 1640 if is_wrapped else 1710

    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="left", radius=20, accent_color=accent_color, accent_width=20)
    draw = ImageDraw.Draw(img)

    text_x = x0 + 64
    line1_y = y0 + 36
    if "@akomlik" in clean_name:
        parts = clean_name.split("@akomlik")
        cur_x = text_x
        if parts[0]:
            draw.text((cur_x, line1_y), parts[0], font=font_name, fill=COLOR_ESPRESSO_INK)
            cur_x += d_measure.textbbox((0, 0), parts[0], font=font_name)[2]
        draw.text((cur_x, line1_y), "@akomlik", font=font_name, fill=COLOR_CRIMSON)
        cur_x += d_measure.textbbox((0, 0), "@akomlik", font=font_name)[2]
        if len(parts) > 1 and parts[1]:
            draw.text((cur_x, line1_y), parts[1], font=font_name, fill=COLOR_ESPRESSO_INK)
    else:
        draw.text((text_x, line1_y), clean_name, font=font_name, fill=COLOR_ESPRESSO_INK)

    line2_y = line1_y + 94
    for rl in role_lines:
        draw.text((text_x, line2_y), rl, font=font_role, fill=COLOR_UMBER_INK)
        line2_y += 66

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png




def render_flashback_memory_badge(
    date_event_line: str,
    title_line: str,
    detail_line: str,
    out_png: Path,
    position: str = "top_left",
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """Render a retro/archival memory card on Warm Vintage Parchment."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    clean_date = strip_unicode_emojis(date_event_line)
    clean_title = strip_unicode_emojis(title_line)
    clean_detail = strip_unicode_emojis(detail_line)

    f_pill = load_apple_font("section_header", 36, text=clean_date)
    f_title = load_apple_font("card_title", 84, text=clean_title)
    f_sub = load_apple_font("card_subtitle", 60, text=clean_detail)

    dummy = Image.new("RGBA", (100, 100))
    d_measure = ImageDraw.Draw(dummy)

    pb = d_measure.textbbox((0, 0), clean_date, font=f_pill)
    tb = d_measure.textbbox((0, 0), clean_title, font=f_title)
    db = d_measure.textbbox((0, 0), clean_detail, font=f_sub)

    pill_w = pb[2] - pb[0] + 44
    content_w = max(pill_w, tb[2] - tb[0], db[2] - db[0])
    card_w = max(2200, min(2900, content_w + 160))
    card_h = 310

    if position == "bottom_left":
        x0 = 96
        y0 = 1640
    elif position == "top_right":
        x0 = w - card_w - 96
        y0 = 96
    else:
        x0 = 96
        y0 = 96

    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="left", radius=22, accent_color=accent_color, accent_width=20)
    draw = ImageDraw.Draw(img)

    px0 = x0 + 64
    py0 = y0 + 26
    draw.rounded_rectangle([px0, py0, px0 + pill_w, py0 + 48], radius=10, fill=accent_color)
    draw.text((px0 + 22, py0 + 6), clean_date, font=f_pill, fill=(252, 249, 242, 255))

    draw.text((x0 + 64, y0 + 94), clean_title, font=f_title, fill=COLOR_ESPRESSO_INK)
    draw.text((x0 + 64, y0 + 198), clean_detail, font=f_sub, fill=COLOR_UMBER_INK)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png


def composite_vintage_corner_stamp(
    image_or_path: Image.Image | Path,
    label: str = "AGVS ILLUSTRATED RECONSTRUCTION",
    out_path: Path | None = None,
    position: str = "top_right",
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
) -> Image.Image | Path:
    """
    Composite a subtle, honest Warm Mediterranean Parchment archival/editorial corner stamp
    (e.g. `AGVS ILLUSTRATED RECONSTRUCTION` or `ARCHIVE · COLORIZED`) directly onto an image
    without burning long language-specific paragraphs, preserving `universal_4k_remux`.
    """
    if isinstance(image_or_path, Image.Image):
        base_im = image_or_path.convert("RGBA")
    else:
        with Image.open(image_or_path) as opened:
            base_im = opened.convert("RGBA")

    w, h = base_im.size
    clean_label = strip_unicode_emojis(label).upper().strip() or "AGVS ILLUSTRATED RECONSTRUCTION"
    scale = max(0.45, min(1.35, w / 3840.0))
    font_sz = max(16, int(round(28 * scale)))
    font_stamp = load_apple_font("stamp_typewriter", font_sz, text=clean_label)

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    tb = draw.textbbox((0, 0), clean_label, font=font_stamp)
    tw = tb[2] - tb[0]
    th = tb[3] - tb[1]

    pad_x = max(18, int(round(34 * scale)))
    pad_y = max(10, int(round(18 * scale)))
    dot_r = max(4, int(round(7 * scale)))
    dot_gap = max(10, int(round(18 * scale)))
    pill_w = pad_x * 2 + dot_r * 2 + dot_gap + tw
    pill_h = pad_y * 2 + th
    margin_x = max(24, int(round(76 * scale)))
    margin_y = max(24, int(round(72 * scale)))

    pos_norm = (position or "top_right").strip().lower()
    if pos_norm == "bottom_right":
        x0 = max(12, w - pill_w - margin_x)
        y0 = max(12, h - pill_h - margin_y)
    elif pos_norm == "bottom_left":
        x0 = margin_x
        y0 = max(12, h - pill_h - margin_y)
    elif pos_norm == "top_left":
        x0 = margin_x
        y0 = margin_y
    else:
        x0 = max(12, w - pill_w - margin_x)
        y0 = margin_y
    x1, y1 = x0 + pill_w, y0 + pill_h
    radius = max(8, int(round(14 * scale)))

    fill_col = (242, 236, 225, 226)  # #F2ECE1 Warm Mediterranean Parchment
    border_col = (accent_color[0], accent_color[1], accent_color[2], 215)
    neat_col = (216, 207, 192, 195)
    draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=fill_col, outline=border_col, width=max(2, int(round(3 * scale))))
    inset = max(3, int(round(5 * scale)))
    draw.rounded_rectangle([x0 + inset, y0 + inset, x1 - inset, y1 - inset], radius=max(4, radius - 4), outline=neat_col, width=1)

    cy = (y0 + y1) // 2
    dot_cx = x0 + pad_x + dot_r
    draw.ellipse([dot_cx - dot_r, cy - dot_r, dot_cx + dot_r, cy + dot_r], fill=accent_color)
    tx = dot_cx + dot_r + dot_gap
    ty = y0 + (pill_h - th) // 2 - tb[1]
    draw.text((tx, ty), clean_label, font=font_stamp, fill=COLOR_ESPRESSO_INK)

    composited = Image.alpha_composite(base_im, overlay)
    if out_path is not None:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.suffix.lower() in (".jpg", ".jpeg"):
            composited.convert("RGB").save(out_path, "JPEG", quality=95, subsampling=0)
        elif out_path.suffix.lower() in (".tif", ".tiff"):
            composited.convert("RGB").save(out_path, "TIFF", compression="tiff_lzw")
        else:
            composited.save(out_path, "PNG", compress_level=1)
        return out_path
    return composited


# ---------------------------------------------------------------------------
# Speech Translation Card ("Translation Is Always Primary")
# ---------------------------------------------------------------------------
def render_translation_subtitle_card(
    spoken_text: str = "",
    english_translation: str | None = None,
    out_png: Path | None = None,
    canvas_size: tuple[int, int] = (3840, 2160),
    translation_text: str | None = None,
    card_width: int | None = None,
    card_height: int | None = None,
    single_language: bool = True,
    target_lang: str = "ru",
    return_layout_meta: bool = False,
) -> Path | dict[str, Any]:
    """
    Render on-camera speech translation as a centered Warm Vintage Parchment Card.
    - single_language=True: renders only the target-language translation in 76pt Bold Espresso.
    - single_language=False: enforces 'Translation Is Always Primary' — renders primary translation
      (76pt Bold Espresso) ABOVE the smaller dimmer spoken original (56pt Umber/Crimson).
    """
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    raw_trans = translation_text if translation_text is not None else (english_translation or spoken_text or "")
    clean_trans = strip_unicode_emojis(raw_trans)

    if clean_trans.startswith(("«", '"', "“", "'")) and clean_trans.endswith(("»", '"', "”", "'")):
        clean_trans = clean_trans[1:-1].strip()

    is_cyrillic = bool(re.search(r"[\u0400-\u04FF]", clean_trans))
    has_speaker_quotes = bool(
        re.match(r"^[A-ZА-ЯЁІЇЄ][A-Za-zА-Яа-яЁёІіЇїЄє'&\s\-]{1,32}:\s*[\"«'“]", clean_trans)
    )
    if not has_speaker_quotes:
        if target_lang in ("ru", "ua", "uk") or is_cyrillic:
            clean_trans = f"«{clean_trans}»"
        else:
            clean_trans = f'"{clean_trans}"'

    dummy = Image.new("RGBA", (100, 100))
    d_measure = ImageDraw.Draw(dummy)

    max_card_w = 3000
    min_card_w = 2400
    max_text_w = max_card_w - 200

    translation_font_pt = 76
    spoken_font_pt = 0
    translation_y = 0
    spoken_y: int | None = None

    if single_language:
        f_trans = load_apple_font("card_title", translation_font_pt, text=clean_trans)
        words = clean_trans.split()
        trans_lines = []
        cur = ""
        for word in words:
            cand = f"{cur} {word}".strip() if cur else word
            cb = d_measure.textbbox((0, 0), cand, font=f_trans)
            if cb[2] - cb[0] <= max_text_w:
                cur = cand
            else:
                if cur:
                    trans_lines.append(cur)
                cur = word
        if cur:
            trans_lines.append(cur)

        longest_trans_w = max(
            (d_measure.textbbox((0, 0), line, font=f_trans)[2] - d_measure.textbbox((0, 0), line, font=f_trans)[0])
            for line in trans_lines
        ) if trans_lines else 0

        calc_w = max(min_card_w, min(max_card_w, longest_trans_w + 220))
        card_w = max(calc_w, card_width) if card_width else calc_w

        is_wrapped = len(trans_lines) > 1
        calc_h = 280 if is_wrapped else 200
        card_h = max(calc_h, card_height) if card_height else calc_h

        x0 = (w - card_w) // 2
        y0 = 1680 if is_wrapped else 1750
        x1, y1 = x0 + card_w, y0 + card_h

        draw_vintage_card(img, (x0, y0, x1, y1), accent_side="top", radius=20, accent_color=COLOR_CRIMSON, accent_width=16)
        draw = ImageDraw.Draw(img)

        line_h = 88
        if is_wrapped:
            start_y = y0 + 44
        else:
            first_bbox = d_measure.textbbox((0, 0), trans_lines[0], font=f_trans) if trans_lines else (0, 0, 0, 50)
            text_h = first_bbox[3] - first_bbox[1]
            start_y = y0 + (card_h - text_h) // 2 - 4

        translation_y = start_y
        for idx, line in enumerate(trans_lines):
            lb = d_measure.textbbox((0, 0), line, font=f_trans)
            lw = lb[2] - lb[0]
            lx = x0 + (card_w - lw) // 2
            ly = start_y + idx * line_h
            draw.text((lx, ly), line, font=f_trans, fill=COLOR_ESPRESSO_INK)
    else:
        # Bilingual stacked format: Primary Translation ABOVE dimmer Spoken Original
        spoken_font_pt = 56
        clean_spoken = strip_unicode_emojis(spoken_text)
        spoken_is_cyrillic = bool(re.search(r"[\u0400-\u04FF]", clean_spoken))
        if spoken_is_cyrillic:
            if not (clean_spoken.startswith("«") and clean_spoken.endswith("»")):
                clean_spoken = clean_spoken.strip('\'"')
                clean_spoken = f"«{clean_spoken}»"
        else:
            if not (clean_spoken.startswith('"') and clean_spoken.endswith('"')):
                clean_spoken = clean_spoken.strip('\'"«»')
                clean_spoken = f'"{clean_spoken}"'

        f_trans = load_apple_font("card_title", translation_font_pt, text=clean_trans)
        f_spoken = load_apple_font("card_subtitle", spoken_font_pt, text=clean_spoken)

        b1 = d_measure.textbbox((0, 0), clean_spoken, font=f_spoken)
        w1 = b1[2] - b1[0]

        words = clean_trans.split()
        trans_lines = []
        cur = ""
        for word in words:
            cand = f"{cur} {word}".strip() if cur else word
            cb = d_measure.textbbox((0, 0), cand, font=f_trans)
            if cb[2] - cb[0] <= max_text_w:
                cur = cand
            else:
                if cur:
                    trans_lines.append(cur)
                cur = word
        if cur:
            trans_lines.append(cur)

        longest_trans_w = max(
            (d_measure.textbbox((0, 0), line, font=f_trans)[2] - d_measure.textbbox((0, 0), line, font=f_trans)[0])
            for line in trans_lines
        ) if trans_lines else 0
        content_w = max(w1, longest_trans_w)
        calc_w = max(min_card_w, min(max_card_w, content_w + 180))
        card_w = max(calc_w, card_width) if card_width else calc_w

        is_wrapped = len(trans_lines) > 1
        calc_h = 350 if is_wrapped else 260
        card_h = max(calc_h, card_height) if card_height else calc_h

        x0 = (w - card_w) // 2
        y0 = 1640 if is_wrapped else 1710
        x1, y1 = x0 + card_w, y0 + card_h

        draw_vintage_card(img, (x0, y0, x1, y1), accent_side="top", radius=20, accent_color=COLOR_CRIMSON, accent_width=16)
        draw = ImageDraw.Draw(img)

        translation_y = y0 + 38
        cur_trans_y = translation_y
        for line in trans_lines:
            lb = d_measure.textbbox((0, 0), line, font=f_trans)
            lw = lb[2] - lb[0]
            lx = x0 + (card_w - lw) // 2
            draw.text((lx, cur_trans_y), line, font=f_trans, fill=COLOR_ESPRESSO_INK)
            cur_trans_y += 86

        spoken_y = cur_trans_y + 10
        t1_x = x0 + (card_w - w1) // 2
        draw.text((t1_x, spoken_y), clean_spoken, font=f_spoken, fill=COLOR_UMBER_INK)

    if out_png:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_png, "PNG", compress_level=1)

    if return_layout_meta:
        return {
            "out_png": out_png,
            "card_box": (x0, y0, x1, y1),
            "translation_y": translation_y,
            "spoken_y": spoken_y,
            "translation_font_pt": translation_font_pt,
            "spoken_font_pt": spoken_font_pt,
            "single_language": single_language,
        }
    return out_png


def render_strava_comparison_vintage_card(
    out_png: Path,
    header_text: str = "STRAVA LONGITUDINAL COMPARISON · COLL DE FEMENIA",
    subheader_text: str = "Same 195W Climbing Effort · Accelerated Aging Tax on Zero Testosterone (ADT)",
    badge1_text: str = "2024 NORMAL-T:  195 W  @  118 BPM",
    badge2_text: str = "2026 ZERO-T:  191 W  @  141 BPM (+23 BPM TAX)",
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """Render a Strava Longitudinal Comparison Card on Warm Vintage Parchment."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    header_text = strip_unicode_emojis(header_text)
    subheader_text = strip_unicode_emojis(subheader_text)
    badge1_text = strip_unicode_emojis(badge1_text)
    badge2_text = strip_unicode_emojis(badge2_text)

    f_hdr = load_apple_font("hero_title", 64, text=header_text)
    f_sub = load_apple_font("card_subtitle", 46, text=subheader_text)
    f_badge = load_apple_font("section_header", 54, text=badge1_text + badge2_text)

    dummy = Image.new("RGBA", (100, 100))
    d_m = ImageDraw.Draw(dummy)

    hb = d_m.textbbox((0, 0), header_text, font=f_hdr)
    hw = hb[2] - hb[0]
    sb = d_m.textbbox((0, 0), subheader_text, font=f_sub)
    sw = sb[2] - sb[0]

    b_1 = d_m.textbbox((0, 0), badge1_text, font=f_badge)
    bw1 = b_1[2] - b_1[0] + 54
    b_2 = d_m.textbbox((0, 0), badge2_text, font=f_badge)
    bw2 = b_2[2] - b_2[0] + 54

    content_w = max(hw, sw, 64 + bw1 + 36 + bw2) + 140
    cw = max(2800, min(3400, content_w))
    ch = 370
    x0, y0 = 96, 96
    x1, y1 = x0 + cw, y0 + ch

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="left", radius=22, accent_color=COLOR_CRIMSON, accent_width=20)
    draw = ImageDraw.Draw(img)

    draw.text((x0 + 64, y0 + 32), header_text, font=f_hdr, fill=COLOR_ESPRESSO_INK)
    draw.text((x0 + 66, y0 + 112), subheader_text, font=f_sub, fill=COLOR_UMBER_INK)

    by = y0 + 196
    draw.rounded_rectangle([x0 + 64, by, x0 + 64 + bw1, by + 88], radius=14, fill=COLOR_FOREST_GREEN)
    draw.text((x0 + 91, by + 16), badge1_text, font=f_badge, fill=(252, 249, 242, 255))

    bx2 = x0 + 64 + bw1 + 36
    draw.rounded_rectangle([bx2, by, bx2 + bw2, by + 88], radius=14, fill=COLOR_CRIMSON)
    draw.text((bx2 + 27, by + 16), badge2_text, font=f_badge, fill=(252, 249, 242, 255))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png




def render_upper_third_coaching_card(
    pill_text: str,
    title_line: str,
    detail_line: str,
    out_png: Path,
    position: str = "upper_third",
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    canvas_size: tuple[int, int] = (1080, 1920),
    bg_alpha: int = 232,
) -> Path:
    """
    Render a compact, zero-collision Coaching / Band-Correlation Card for vertical (1080x1920)
    or horizontal sequences. Sits cleanly in the upper-third canopy (y=112..330 on 1080x1920)
    or lower band (y=1545..1800 below centered still cards) with zero emoji tofu boxes.
    """
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    clean_pill = strip_unicode_emojis(pill_text).replace("➔", "->").replace("→", "->")
    clean_title = strip_unicode_emojis(title_line).replace("➔", "->").replace("→", "->")
    clean_detail = strip_unicode_emojis(detail_line).replace("➔", "->").replace("→", "->")

    scale = min(1.0, w / 1080.0) if w <= 1440 else (w / 2160.0)
    pill_sz = max(19, int(round(22 * scale)))
    title_sz = max(24, int(round(31 * scale)))
    detail_sz = max(21, int(round(25 * scale)))

    f_pill = load_apple_font("section_header", pill_sz, text=clean_pill)
    f_title = load_apple_font("card_title", title_sz, text=clean_title)
    f_detail = load_apple_font("card_subtitle", detail_sz, text=clean_detail)

    dummy = Image.new("RGBA", (100, 100))
    d_m = ImageDraw.Draw(dummy)

    side_margin = max(28, int(round(w * 0.032)))
    card_w = w - 2 * side_margin
    inner_pad_x = max(34, int(round(40 * scale)))
    max_text_w = card_w - inner_pad_x - 42

    def _wrap_text(txt: str, font_obj: Any, max_w: int) -> list[str]:
        if not txt:
            return []
        words = txt.split()
        lines: list[str] = []
        cur = ""
        for wd in words:
            cand = f"{cur} {wd}".strip() if cur else wd
            bb = d_m.textbbox((0, 0), cand, font=font_obj)
            if (bb[2] - bb[0]) <= max_w:
                cur = cand
            else:
                if cur:
                    lines.append(cur)
                cur = wd
        if cur:
            lines.append(cur)
        return lines[:3]

    tb = d_m.textbbox((0, 0), clean_title, font=f_title)
    while (tb[2] - tb[0]) > max_text_w and title_sz > 19:
        title_sz -= 1
        f_title = load_apple_font("card_title", title_sz, text=clean_title)
        tb = d_m.textbbox((0, 0), clean_title, font=f_title)

    title_lines = _wrap_text(clean_title, f_title, max_text_w)
    detail_lines = _wrap_text(clean_detail, f_detail, max_text_w)

    pb = d_m.textbbox((0, 0), clean_pill, font=f_pill) if clean_pill else (0, 0, 0, 0)
    pill_h = (pb[3] - pb[1] + 16) if clean_pill else 0
    title_lh = title_sz + 8
    detail_lh = detail_sz + 7

    content_h = (
        20
        + (pill_h + 10 if clean_pill else 0)
        + len(title_lines) * title_lh
        + (6 + len(detail_lines) * detail_lh if detail_lines else 0)
        + 20
    )
    card_h = max(148, content_h)

    pos_norm = (position or "upper_third").strip().lower()
    x0 = side_margin
    if pos_norm == "lower_band":
        y0 = max(int(h * 0.78), h - card_h - 90)
    elif pos_norm == "top_banner":
        y0 = 64
    else:
        y0 = 112 if h >= w else 84
    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(
        img,
        (x0, y0, x1, y1),
        accent_side="left",
        radius=18,
        accent_color=accent_color,
        accent_width=12,
        bg_alpha=bg_alpha,
    )
    draw = ImageDraw.Draw(img)

    tx = x0 + inner_pad_x
    cy = y0 + 18
    if clean_pill:
        pill_w = min(max_text_w, (pb[2] - pb[0]) + 28)
        draw.rounded_rectangle([tx, cy, tx + pill_w, cy + pill_h], radius=8, fill=accent_color)
        draw.text((tx + 14, cy + 5), clean_pill, font=f_pill, fill=(252, 249, 242, 255))
        cy += pill_h + 10

    for tl in title_lines:
        draw.text((tx, cy), tl, font=f_title, fill=COLOR_ESPRESSO_INK)
        cy += title_lh

    if detail_lines:
        cy += 4
        for dl in detail_lines:
            draw.text((tx, cy), dl, font=f_detail, fill=COLOR_UMBER_INK)
            cy += detail_lh

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png




def render_x3_split_dashboard_overlay(
    ov: dict[str, Any],
    out_png: Path,
    lang: str = "en",
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """
    Render a 16:9 4K (3840x2160) X3 Split-Screen Telemetry Lab overlay:
    - Opaque dark obsidian-slate architectural mat covering 3840x2160
    - Punched alpha=0 rounded viewport at [110, 56, 1262, 2104] (1152x2048 exact 9:16) with X3-amber bezel
    - Right-hand 4K dashboard [1336..3730] with Header Card, Live 4-Row Workout Progress Table,
      and Bottom Warm-Parchment AI Biomechanics Coach Scorecard (localized EN Imperial / RU Metric).
    """
    w, h = canvas_size
    is_ru = lang.lower().startswith("ru")

    def _clean(val: Any) -> str:
        return strip_unicode_emojis(str(val or "")).replace("➔", "->").replace("→", "->").replace("✓", "+")

    def _pick(key: str, default: str = "") -> str:
        if is_ru and f"{key}_ru" in ov:
            return _clean(ov.get(f"{key}_ru"))
        return _clean(ov.get(key, default))

    img = Image.new("RGBA", (w, h), (14, 19, 27, 255))
    draw = ImageDraw.Draw(img)

    # Subtle vertical architectural slate gradient
    for band_y in range(0, h, 8):
        t = band_y / max(1.0, float(h))
        r_c = int(round(13 + 7 * (1.0 - abs(2.0 * t - 1.0))))
        g_c = int(round(18 + 10 * (1.0 - abs(2.0 * t - 1.0))))
        b_c = int(round(26 + 14 * (1.0 - abs(2.0 * t - 1.0))))
        draw.rectangle([0, band_y, w, min(h, band_y + 8)], fill=(r_c, g_c, b_c, 255))

    # Punch transparent 9:16 left viewport [110, 56, 1262, 2104] (1152 x 2048)
    vp_box = ov.get("viewport_box") or [110, 56, 1262, 2104]
    vx0, vy0, vx1, vy1 = [int(v) for v in vp_box]
    draw.rounded_rectangle([vx0 - 4, vy0 - 4, vx1 + 4, vy1 + 4], radius=38, fill=(240, 114, 34, 235))
    draw.rounded_rectangle([vx0, vy0, vx1, vy1], radius=34, fill=(0, 0, 0, 0))

    rx0, rx1 = 1336, w - 96

    # --- CARD A: TOP STUDIO HEADER (y=56..312) ---
    hy0, hy1 = 56, 312
    draw.rounded_rectangle([rx0, hy0, rx1, hy1], radius=24, fill=(25, 34, 48, 255), outline=(52, 68, 92, 255), width=2)
    draw.rounded_rectangle([rx0, hy0, rx0 + 14, hy1], radius=7, fill=(240, 114, 34, 255))

    eyebrow = _pick("eyebrow", "X3 FORCE 4K TELEMETRY LAB · BONAIRE, MALLORCA")
    step_badge = _pick("step_badge", "EXERCISE 1 / 4")
    headline = _pick("headline", "96-Hour Closed-Loop AI Form Check")
    summary_strip = _pick("summary_strip", "TOTAL FORCE: 46,597 LBS  ·  98 REPS  ·  7m 02s TUT  ·  NOV 20, 2026")

    f_eye = load_apple_font("section_header", 26, text=eyebrow + step_badge)
    f_hdr = load_apple_font("hero_title", 50, text=headline)
    f_sum = load_apple_font("card_subtitle", 31, text=summary_strip)

    eb = draw.textbbox((0, 0), eyebrow, font=f_eye)
    ew = (eb[2] - eb[0]) + 32
    draw.rounded_rectangle([rx0 + 44, hy0 + 24, rx0 + 44 + ew, hy0 + 68], radius=10, fill=(240, 114, 34, 255))
    draw.text((rx0 + 60, hy0 + 31), eyebrow, font=f_eye, fill=(255, 252, 246, 255))

    if step_badge:
        sb = draw.textbbox((0, 0), step_badge, font=f_eye)
        sw = (sb[2] - sb[0]) + 36
        sx0 = rx1 - 36 - sw
        draw.rounded_rectangle([sx0, hy0 + 24, sx0 + sw, hy0 + 68], radius=10, fill=(39, 136, 92, 255))
        draw.text((sx0 + 18, hy0 + 31), step_badge, font=f_eye, fill=(250, 252, 250, 255))

    draw.text((rx0 + 44, hy0 + 88), headline, font=f_hdr, fill=(248, 250, 252, 255))
    draw.text((rx0 + 46, hy0 + 166), summary_strip, font=f_sum, fill=(212, 178, 128, 255))

    # --- CARD B: LIVE 4-EXERCISE PROGRESS TABLE (y=342..1384) ---
    ty0, ty1 = 342, 1384
    draw.rounded_rectangle([rx0, ty0, rx1, ty1], radius=24, fill=(21, 29, 41, 255), outline=(46, 61, 82, 255), width=2)

    col_hdrs = (
        ["УПРАЖНЕНИЕ И ЛЕНТА", "ПОВТ. · ТЕМП", "СРЕД / МАКС ПИК", "СУММА", "К ПОНЕДЕЛЬНИКУ 16.11"]
        if is_ru
        else ["EXERCISE & ACTUAL BAND", "REPS · TEMPO", "AVG / MAX PEAK", "TOTAL FORCE", "VS. MONDAY NOV 16"]
    )
    col_x = [rx0 + 40, rx0 + 610, rx0 + 915, rx0 + 1310, rx0 + 1655]
    f_col = load_apple_font("section_header", 24, text=" ".join(col_hdrs))
    for cx_i, ch_txt in zip(col_x, col_hdrs):
        draw.text((cx_i, ty0 + 24), ch_txt, font=f_col, fill=(148, 163, 184, 255))
    draw.line([(rx0 + 32, ty0 + 68), (rx1 - 32, ty0 + 68)], fill=(48, 63, 84, 255), width=2)

    active_row = int(ov.get("active_row", 0))
    rows = ov.get("rows_ru" if (is_ru and "rows_ru" in ov) else "rows", [])
    row_h = 216
    row_gap = 14
    ry_start = ty0 + 86

    for idx, rdata in enumerate(rows[:4]):
        ry0 = ry_start + idx * (row_h + row_gap)
        ry1 = ry0 + row_h
        ex_name = _clean(rdata.get("name", ""))
        band_txt = _clean(rdata.get("band", ""))
        reps_txt = _clean(rdata.get("reps", ""))
        tempo_txt = _clean(rdata.get("tempo", ""))
        peak_txt = _clean(rdata.get("peak", ""))
        peak_sub = _clean(rdata.get("peak_sub", ""))
        tot_txt = _clean(rdata.get("total", ""))
        delta_txt = _clean(rdata.get("delta", ""))
        delta_tone = str(rdata.get("delta_tone", "green")).lower()

        is_active = active_row == idx
        is_done = (active_row == -1) or (active_row > idx)

        if is_active:
            r_bg = (52, 38, 25, 255)
            r_bd = (240, 114, 34, 255)
            r_bw = 3
        elif is_done:
            r_bg = (23, 39, 34, 255)
            r_bd = (48, 98, 76, 255)
            r_bw = 2
        else:
            r_bg = (18, 25, 36, 255)
            r_bd = (38, 50, 68, 255)
            r_bw = 1

        draw.rounded_rectangle([rx0 + 24, ry0, rx1 - 24, ry1], radius=18, fill=r_bg, outline=r_bd, width=r_bw)
        if is_active:
            draw.rounded_rectangle([rx0 + 24, ry0, rx0 + 38, ry1], radius=7, fill=(240, 114, 34, 255))
        elif is_done:
            draw.rounded_rectangle([rx0 + 24, ry0, rx0 + 34, ry1], radius=5, fill=(46, 158, 102, 255))

        txt_alpha = 255 if (is_active or is_done) else 185
        f_rname = load_apple_font("card_title", 40, text=ex_name)
        f_rsub = load_apple_font("card_subtitle", 26, text=band_txt + tempo_txt + peak_sub)
        f_rval = load_apple_font("hero_title", 39, text=reps_txt + peak_txt + tot_txt)
        f_rdelta = load_apple_font("section_header", 26, text=delta_txt)

        draw.text((col_x[0] + 12, ry0 + 34), ex_name, font=f_rname, fill=(250, 252, 255, txt_alpha))
        draw.text((col_x[0] + 12, ry0 + 96), band_txt, font=f_rsub, fill=(186, 200, 218, txt_alpha))

        draw.text((col_x[1], ry0 + 36), reps_txt, font=f_rval, fill=(245, 247, 250, txt_alpha))
        if tempo_txt:
            draw.text((col_x[1], ry0 + 96), tempo_txt, font=f_rsub, fill=(168, 184, 204, txt_alpha))

        peak_col = (255, 174, 76, txt_alpha) if is_active else (238, 202, 146, txt_alpha)
        draw.text((col_x[2], ry0 + 36), peak_txt, font=f_rval, fill=peak_col)
        if peak_sub:
            draw.text((col_x[2], ry0 + 96), peak_sub, font=f_rsub, fill=(168, 184, 204, txt_alpha))

        draw.text((col_x[3], ry0 + 36), tot_txt, font=f_rval, fill=(248, 250, 252, txt_alpha))

        if delta_txt:
            pill_fill = (35, 128, 84, 255) if delta_tone == "green" else ((196, 98, 28, 255) if delta_tone == "amber" else (52, 82, 126, 255))
            # Wrap delta_txt into at most 2 lines inside max width 650px
            max_dw = (rx1 - 44) - col_x[4]
            d_words = delta_txt.split()
            d_lines: list[str] = []
            cur_d = ""
            for dw in d_words:
                cand = f"{cur_d} {dw}".strip() if cur_d else dw
                bb = draw.textbbox((0, 0), cand, font=f_rdelta)
                if (bb[2] - bb[0]) <= max_dw - 32:
                    cur_d = cand
                else:
                    if cur_d:
                        d_lines.append(cur_d)
                    cur_d = dw
            if cur_d:
                d_lines.append(cur_d)
            d_lines = d_lines[:2]
            ph = 24 + len(d_lines) * 34
            py0 = ry0 + (row_h - ph) // 2
            draw.rounded_rectangle([col_x[4], py0, rx1 - 44, py0 + ph], radius=12, fill=pill_fill)
            for l_i, dl_str in enumerate(d_lines):
                draw.text((col_x[4] + 16, py0 + 11 + l_i * 34), dl_str, font=f_rdelta, fill=(252, 252, 250, 255))

    # --- CARD C: BOTTOM WARM-PARCHMENT AI BIOMECHANICS COACH SCORECARD (y=1414..2104) ---
    cy0, cy1 = 1414, 2104
    coach_accent = COLOR_FOREST_GREEN if active_row == -1 else COLOR_CRIMSON
    draw_vintage_card(
        img,
        (rx0, cy0, rx1, cy1),
        accent_side="left",
        radius=24,
        accent_color=coach_accent,
        accent_width=18,
        bg_alpha=255,
    )
    draw = ImageDraw.Draw(img)

    coach_pill = _pick("coach_pill", "GEMINI AI BIOMECHANICS COACH · LIVE KINEMATIC AUDIT")
    fix_label = _pick("fix_label", "FIXED SINCE MONDAY NOV 16")
    fix_title = _pick("fix_title", "0° Neutral Gaze & Stacked Lockout")
    fix_detail = _pick("fix_detail", "AirPods audio cues eliminated 45° neck peeks and +7.6° lumbar lean-back.")
    cue_label = _pick("cue_label", "NEXT MICRO-CUE TO BANK")
    cue_title = _pick("cue_title", "Retract Lats ('Proud Chest') at Lockout")
    cue_detail = _pick("cue_detail", "Trims ~12° upper-thoracic rounding on heavy 309-333 lb pulls.")

    f_cpill = load_apple_font("section_header", 25, text=coach_pill + fix_label + cue_label)
    f_ctitle = load_apple_font("card_title", 38, text=fix_title + cue_title)
    f_cdet = load_apple_font("card_subtitle", 31, text=fix_detail + cue_detail)

    def _wrap_coach(txt: str, fnt: Any, max_w: int) -> list[str]:
        out_l: list[str] = []
        cur = ""
        for wd in txt.split():
            cand = f"{cur} {wd}".strip() if cur else wd
            bb = draw.textbbox((0, 0), cand, font=fnt)
            if (bb[2] - bb[0]) <= max_w:
                cur = cand
            else:
                if cur:
                    out_l.append(cur)
                cur = wd
        if cur:
            out_l.append(cur)
        return out_l[:2]

    tx = rx0 + 52
    max_cw = (rx1 - 48) - tx

    cpb = draw.textbbox((0, 0), coach_pill, font=f_cpill)
    cpw = (cpb[2] - cpb[0]) + 32
    draw.rounded_rectangle([tx, cy0 + 26, tx + cpw, cy0 + 68], radius=9, fill=COLOR_ESPRESSO_INK)
    draw.text((tx + 16, cy0 + 32), coach_pill, font=f_cpill, fill=(252, 249, 242, 255))

    # Section 1: Fixed Since Monday
    b1_y = cy0 + 92
    flb = draw.textbbox((0, 0), fix_label, font=f_cpill)
    flw = (flb[2] - flb[0]) + 28
    draw.rounded_rectangle([tx, b1_y, tx + flw, b1_y + 40], radius=8, fill=COLOR_FOREST_GREEN)
    draw.text((tx + 14, b1_y + 6), fix_label, font=f_cpill, fill=(252, 252, 250, 255))
    draw.text((tx, b1_y + 50), fix_title, font=f_ctitle, fill=COLOR_ESPRESSO_INK)
    for li, dline in enumerate(_wrap_coach(fix_detail, f_cdet, max_cw)):
        draw.text((tx, b1_y + 102 + li * 40), dline, font=f_cdet, fill=COLOR_UMBER_INK)

    # Divider
    div_y = cy0 + 378
    draw.line([(tx, div_y), (rx1 - 48, div_y)], fill=(205, 194, 176, 255), width=2)

    # Section 2: Next Micro-Cue
    b2_y = div_y + 22
    clb = draw.textbbox((0, 0), cue_label, font=f_cpill)
    clw = (clb[2] - clb[0]) + 28
    draw.rounded_rectangle([tx, b2_y, tx + clw, b2_y + 40], radius=8, fill=COLOR_CRIMSON)
    draw.text((tx + 14, b2_y + 6), cue_label, font=f_cpill, fill=(252, 252, 250, 255))
    draw.text((tx, b2_y + 50), cue_title, font=f_ctitle, fill=COLOR_ESPRESSO_INK)
    for li, dline in enumerate(_wrap_coach(cue_detail, f_cdet, max_cw)):
        draw.text((tx, b2_y + 102 + li * 40), dline, font=f_cdet, fill=COLOR_UMBER_INK)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png


def render_biomechanical_vector_overlay(
    ov: dict[str, Any],
    out_png: Path,
    lang: str = "en",
    canvas_size: tuple[int, int] = (1080, 1920),
) -> Path:
    """
    Render an anti-aliased 2x-supersampled biomechanical posture vector overlay with:
    - Dashed green ideal/target alignment polyline (`target_pts`)
    - Solid amber/crimson actual posture polyline (`actual_pts`)
    - Optional degree arc (`arc`: {"center": [x, y], "radius": r, "start_deg": a0, "end_deg": a1})
    - Compact floating Warm Vintage Parchment callout pill (`label_pos`: [x, y])
    """
    w, h = canvas_size
    ss = 2
    hi = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi)

    green_col = (42, 168, 96, 235)
    amber_col = (224, 78, 46, 240)
    halo_col = (18, 16, 14, 150)

    def _draw_dashed_polyline(pts: list[list[float]], color: tuple[int, int, int, int], width_px: int = 8, dash_px: int = 24, gap_px: int = 16) -> None:
        for i in range(len(pts) - 1):
            x0, y0 = float(pts[i][0]) * ss, float(pts[i][1]) * ss
            x1, y1 = float(pts[i + 1][0]) * ss, float(pts[i + 1][1]) * ss
            seg_len = math.hypot(x1 - x0, y1 - y0)
            if seg_len < 1.0:
                continue
            ux, uy = (x1 - x0) / seg_len, (y1 - y0) / seg_len
            d = 0.0
            while d < seg_len:
                d_end = min(seg_len, d + dash_px)
                p0 = (x0 + ux * d, y0 + uy * d)
                p1 = (x0 + ux * d_end, y0 + uy * d_end)
                hd.line([p0, p1], fill=halo_col, width=width_px + 6)
                hd.line([p0, p1], fill=color, width=width_px)
                d += dash_px + gap_px

    def _draw_solid_polyline(pts: list[list[float]], color: tuple[int, int, int, int], width_px: int = 9) -> None:
        for i in range(len(pts) - 1):
            p0 = (float(pts[i][0]) * ss, float(pts[i][1]) * ss)
            p1 = (float(pts[i + 1][0]) * ss, float(pts[i + 1][1]) * ss)
            hd.line([p0, p1], fill=halo_col, width=width_px + 6)
            hd.line([p0, p1], fill=color, width=width_px)

    target_pts = ov.get("target_pts") or []
    actual_pts = ov.get("actual_pts") or []
    arc_cfg = ov.get("arc")

    if arc_cfg and isinstance(arc_cfg, dict):
        cx, cy = float(arc_cfg["center"][0]) * ss, float(arc_cfg["center"][1]) * ss
        r = float(arc_cfg.get("radius", 140)) * ss
        a0, a1 = float(arc_cfg["start_deg"]), float(arc_cfg["end_deg"])
        hd.arc([cx - r, cy - r, cx + r, cy + r], start=a0, end=a1, fill=halo_col, width=12)
        hd.arc([cx - r, cy - r, cx + r, cy + r], start=a0, end=a1, fill=(255, 204, 64, 240), width=7)

    if len(target_pts) >= 2:
        _draw_dashed_polyline(target_pts, green_col, width_px=8)
    if len(actual_pts) >= 2:
        _draw_solid_polyline(actual_pts, amber_col, width_px=9)

    joint_pts = ov.get("joint_pts") or (actual_pts[:1] if actual_pts else target_pts[:1])
    for jp in joint_pts:
        jx, jy = float(jp[0]) * ss, float(jp[1]) * ss
        jr = 13
        hd.ellipse([jx - jr - 4, jy - jr - 4, jx + jr + 4, jy + jr + 4], fill=halo_col)
        hd.ellipse([jx - jr, jy - jr, jx + jr, jy + jr], fill=(252, 249, 242, 255), outline=amber_col, width=5)

    img = hi.resize((w, h), Image.Resampling.LANCZOS)

    is_ru = (lang or "en").lower() in ("ru", "ua", "uk")
    lbl_top = strip_unicode_emojis((ov.get("label_ru") if is_ru else None) or ov.get("label", "")).replace("➔", "->").replace("→", "->")
    lbl_sub = strip_unicode_emojis((ov.get("sublabel_ru") if is_ru else None) or ov.get("sublabel", "")).replace("➔", "->").replace("→", "->")
    if lbl_top:
        f_top = load_apple_font("section_header", 24, text=lbl_top)
        f_sub = load_apple_font("card_subtitle", 21, text=lbl_sub)
        dm = ImageDraw.Draw(img)
        b1 = dm.textbbox((0, 0), lbl_top, font=f_top)
        b2 = dm.textbbox((0, 0), lbl_sub, font=f_sub) if lbl_sub else (0, 0, 0, 0)
        bw = max(b1[2] - b1[0], b2[2] - b2[0]) + 48
        bh = (86 if lbl_sub else 52)
        lx, ly = ov.get("label_pos", [48, 520])
        bx0 = max(24, min(w - bw - 24, int(lx)))
        by0 = max(340, min(h - bh - 420, int(ly)))
        draw_vintage_card(
            img,
            (bx0, by0, bx0 + bw, by0 + bh),
            accent_side="left",
            radius=14,
            accent_color=COLOR_FOREST_GREEN if not actual_pts else COLOR_CRIMSON,
            accent_width=9,
            bg_alpha=224,
        )
        dm = ImageDraw.Draw(img)
        dm.text((bx0 + 30, by0 + 11), lbl_top, font=f_top, fill=COLOR_ESPRESSO_INK)
        if lbl_sub:
            dm.text((bx0 + 30, by0 + 45), lbl_sub, font=f_sub, fill=COLOR_UMBER_INK)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png




def _expand_auto_paginated_sub_items(ov: dict) -> list[dict]:
    """Expand single-item translation_subtitle overlays exceeding max_chars_per_page into sequential pages."""
    if "pages" in ov:
        return list(ov["pages"])

    max_chars = int(ov.get("max_chars_per_page", 95))
    spoken = ov.get("spoken", "")
    spoken_is_cyr = bool(re.search(r"[\u0400-\u04FF]", spoken))
    spoken_lang = ov.get("spoken_lang", "ru" if spoken_is_cyr else "en")

    primary_text = (
        (ov.get("russian") or ov.get("translation", ""))
        if spoken_lang == "en"
        else (ov.get("english") or ov.get("translation", ""))
    )
    if len(strip_unicode_emojis(primary_text)) <= max_chars:
        return [ov]

    start_s = float(ov["start_s"])
    total_dur_s = float(ov["dur_s"])
    timed_phrases = ov.get("timed_phrases")
    base_stem = Path(ov.get("file", "sub.png")).stem
    pages = paginate_speech_segments(
        primary_text,
        start_s=start_s,
        total_dur_s=total_dur_s,
        max_chars_per_page=max_chars,
        timed_phrases=timed_phrases,
    )
    if len(pages) <= 1:
        return [ov]

    # If secondary language also exists (e.g. spoken_lang == "es"), paginate or slice proportionally
    secondary_ru = ov.get("russian") or ov.get("translation_ru") or ""
    ru_pages = (
        paginate_speech_segments(
            secondary_ru,
            start_s=start_s,
            total_dur_s=total_dur_s,
            max_chars_per_page=max_chars,
            timed_phrases=timed_phrases,
        )
        if secondary_ru and spoken_lang not in ("en", "ru")
        else []
    )

    expanded: list[dict] = []
    for idx, pg in enumerate(pages):
        item = dict(ov)
        item["file"] = f"{base_stem}_p{idx + 1:02d}.png"
        item["start_s"] = pg["start_s"]
        item["dur_s"] = pg["dur_s"]
        if spoken_lang == "en":
            item["russian"] = pg["text"]
            item["translation"] = pg["text"]
        elif spoken_lang == "ru":
            item["english"] = pg["text"]
            item["translation"] = pg["text"]
        else:
            item["english"] = pg["text"]
            item["translation"] = pg["text"]
            if ru_pages:
                item["russian"] = ru_pages[min(idx, len(ru_pages) - 1)]["text"]
        expanded.append(item)
    return expanded


def render_declarative_overlays(
    overlays_spec: list[dict],
    overlays_dir: Path,
    raw_dir: Path | None = None,
    skip_render: bool = False,
    edition: str | None = None,
    cuts_spec: list[dict] | None = None,
    hud_mode: str = "auto",
    hud_position: str = "top_left",
    hud_opacity: float = DEFAULT_HUD_OPACITY,
    canvas_size: tuple[int, int] = (3840, 2160),
    overlay_render_mode: str = "vector_graphics",
) -> dict[str, list[dict]] | list[dict]:
    """Render declarative overlays (FilmCraft v0.21.1+ vector graphics on V2/V3 by default, or RGBA PNGs) and expand edition-specific timeline item lists."""
    overlays_dir.mkdir(parents=True, exist_ok=True)
    live_hud_dir = overlays_dir / "live_hud"
    live_hud_dir.mkdir(parents=True, exist_ok=True)
    live_hud_ru_dir = overlays_dir / "live_hud_ru"
    live_hud_ru_dir.mkdir(parents=True, exist_ok=True)

    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    gpx_cache: dict[str, list[dict]] = {}

    def get_gpx(gpx_name: str) -> list[dict]:
        if not raw_dir or not gpx_name:
            return []
        if gpx_name not in gpx_cache:
            gp = raw_dir / gpx_name
            gpx_cache[gpx_name] = load_gpx_stream(gp) if gp.exists() else []
        return gpx_cache[gpx_name]

    auto_gpx_pts: list[dict] = []
    any_cut_hud_override = any(c.get("hud") is True for c in (cuts_spec or []))
    if raw_dir and raw_dir.exists() and cuts_spec and ((hud_mode or "auto").lower() != "off" or any_cut_hud_override):
        primary_gpx, _ = select_primary_ride_gpx(raw_dir)
        if primary_gpx:
            auto_gpx_pts = get_gpx(primary_gpx.name)

    expanded_items_en: list[dict] = []
    expanded_items_ru: list[dict] = []
    expanded_items_es: list[dict] = []

    occupied_by_corner: dict[str, list[tuple[float, float]]] = {
        "top_left": [],
        "bottom_right": [],
        "bottom_left": [],
        "top_right": [],
    }
    subtitle_windows = [
        (float(ov["start_s"]), float(ov["start_s"]) + float(ov["dur_s"]))
        for ov in (overlays_spec or [])
        if ov.get("kind") == "translation_subtitle"
    ]
    for ov in (overlays_spec or []):
        ov_kind = ov.get("kind", "character_badge")
        if ov_kind in ("live_telemetry_hud", "telemetry_hud", "translation_subtitle"):
            continue
        t0, t1 = float(ov["start_s"]), float(ov["start_s"]) + float(ov["dur_s"])
        ov_pos = (ov.get("position") or ("top_right" if ov_kind == "corner_map" else "bottom_left")).strip().lower()
        if ov_pos in ("bottom_left", "bottom_right") and any(t0 < s_end and t1 > s_start for s_start, s_end in subtitle_windows):
            ov_pos = "top_left"
        if ov_pos in occupied_by_corner:
            occupied_by_corner[ov_pos].append((t0, t1))

    explicit_hud_windows = [
        (float(ov["start_s"]), float(ov["start_s"]) + float(ov["dur_s"]))
        for ov in (overlays_spec or [])
        if ov.get("kind") in ("live_telemetry_hud", "telemetry_hud")
    ]

    def _resolve_free_hud_corner(pref_pos: str, t0: float, t1: float) -> str | None:
        norm_pref = (pref_pos or "top_left").strip().lower()
        candidates = [norm_pref] + [c for c in ("bottom_right", "top_left", "bottom_left", "top_right") if c != norm_pref]
        for cand in candidates:
            if not any(t0 < w_end and t1 > w_start for w_start, w_end in occupied_by_corner.get(cand, ())):
                return cand
        return None

    if auto_gpx_pts and cuts_spec:
        tl_cursor = 0.0
        for cut in cuts_spec:
            dur_s = float(cut["dur"])
            cut_start_s = round(tl_cursor, 2)
            tl_cursor = round(tl_cursor + dur_s, 2)

            raw_src = str(cut.get("source", ""))
            src = str(cut.get("gpx_ref_source") or raw_src)
            eff_hud_mode = "auto" if cut.get("hud") is True else hud_mode
            if (
                cut.get("is_still")
                or cut.get("hud") is False
                or raw_src.startswith(("bookend_", "ai_", "pollentia_spotlight", "foguero_palace_spotlight"))
                or not should_show_telemetry_hud(src, rolling_speed_mph=99.0, mode=eff_hud_mode)
            ):
                continue

            cp = raw_dir / src if raw_dir else None
            if not cp or not cp.exists():
                continue

            ct = None
            try:
                cmd = [
                    ffprobe_bin, "-v", "error",
                    "-show_entries", "format_tags=creation_time",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(cp),
                ]
                out_ct = subprocess.check_output(cmd).decode().strip()
                if out_ct:
                    ct = dt.datetime.fromisoformat(out_ct.replace("Z", "+00:00"))
            except Exception:
                pass
            if ct is None:
                continue

            cut_hud_pos = str(cut.get("hud_position") or hud_position or "top_left")
            cut_hud_op = float(cut.get("hud_opacity", hud_opacity))
            src_in = float(cut.get("gpx_ref_src_in", cut.get("src_in", 0.0)))
            t = 0.0
            step_s = 1.0
            while t < dur_s - 1e-4:
                cur_dur = min(step_s, round(dur_s - t, 2))
                step_tl_s = round(cut_start_s + t, 2)
                sec_ts = ct + dt.timedelta(seconds=src_in + t)
                t = round(t + cur_dur, 2)

                if any(
                    step_tl_s < w_end and (step_tl_s + cur_dur) > w_start
                    for w_start, w_end in explicit_hud_windows
                ):
                    continue

                eff_pos = _resolve_free_hud_corner(cut_hud_pos, step_tl_s, step_tl_s + cur_dur)
                if eff_pos is None:
                    continue

                best_pt = None
                best_diff = 999999.0
                for p in auto_gpx_pts:
                    diff = abs((p["time"] - sec_ts).total_seconds())
                    if diff < best_diff:
                        best_diff = diff
                        best_pt = p

                if best_pt is None or best_diff > 3.0:
                    continue
                if not should_show_telemetry_hud(
                    src,
                    rolling_speed_mph=best_pt["spd_mph"],
                    rolling_power_w=best_pt.get("pwr", 0.0),
                    grade_pct=best_pt.get("grad_pct", 0.0),
                    mode=eff_hud_mode,
                ):
                    continue

                pt = dict(best_pt)
                pos_sfx = _HUD_POS_SUFFIXES.get(eff_pos, "")
                rel_fname_en = f"live_hud/hud_{int(round(step_tl_s * 10)):04d}{pos_sfx}.png"
                out_png_en = overlays_dir / rel_fname_en
                if not skip_render:
                    render_telemetry_hud_widget(
                        pt, out_png_en, canvas_size=canvas_size, units="imperial", lang="en", position=eff_pos, opacity=cut_hud_op
                    )
                expanded_items_en.append({
                    "file": rel_fname_en,
                    "start_s": step_tl_s,
                    "dur_s": cur_dur,
                    "track": "V4",
                    "hud_position": eff_pos,
                    "fade_in_s": 0.0,
                    "fade_out_s": 0.0,
                    "desc": f"Live Telemetry HUD @ {step_tl_s:.1f}s ({src}, {eff_pos})",
                })

                rel_fname_ru = f"live_hud_ru/hud_{int(round(step_tl_s * 10)):04d}{pos_sfx}.png"
                out_png_ru = overlays_dir / rel_fname_ru
                if not skip_render:
                    render_telemetry_hud_widget(
                        pt, out_png_ru, canvas_size=canvas_size, units="metric", lang="ru", position=eff_pos, opacity=cut_hud_op
                    )
                expanded_items_ru.append({
                    "file": rel_fname_ru,
                    "start_s": step_tl_s,
                    "dur_s": cur_dur,
                    "track": "V4",
                    "hud_position": eff_pos,
                    "fade_in_s": 0.0,
                    "fade_out_s": 0.0,
                    "desc": f"Live Telemetry HUD @ {step_tl_s:.1f}s (Metric, {src}, {eff_pos})",
                })

    for ov in overlays_spec:
        kind = ov.get("kind", "character_badge")
        accent_name = (ov.get("accent") or "crimson").lower()
        accent_col = COLOR_FOREST_GREEN if "green" in accent_name else COLOR_CRIMSON
        pos = ov.get("position", "bottom_left")
        if kind in ("character_badge", "context_card", "stat_callout", "animated_climb_profile", "animated_stat_gauge", "animated_lower_third") and pos in ("bottom_left", "bottom_right"):
            ov_t0, ov_t1 = float(ov["start_s"]), float(ov["start_s"]) + float(ov["dur_s"])
            if any(ov_t0 < s_end and ov_t1 > s_start for s_start, s_end in subtitle_windows):
                pos = "top_left"

        if kind == "static_png" and Path(ov.get("file", "")).name.lower().startswith("hud_"):
            continue

        if kind in ("live_telemetry_hud", "telemetry_hud"):
            start_s = float(ov["start_s"])
            dur_s = float(ov["dur_s"])
            step_s = float(ov.get("step_s", 1.0))
            pts = get_gpx(ov.get("gpx_file", ""))
            gpx_start_idx = ov.get("gpx_start_idx")
            if gpx_start_idx is None:
                clip_file = ov.get("clip_file") or ov.get("clip")
                if clip_file and raw_dir and pts:
                    cp = raw_dir / clip_file
                    if cp.exists():
                        try:
                            cmd = [
                                ffprobe_bin, "-v", "error",
                                "-show_entries", "format_tags=creation_time",
                                "-of", "default=noprint_wrappers=1:nokey=1",
                                str(cp),
                            ]
                            out_ct = subprocess.check_output(cmd).decode().strip()
                            if out_ct:
                                ct = dt.datetime.fromisoformat(out_ct.replace("Z", "+00:00"))
                                clip_start_time = ct + dt.timedelta(seconds=float(ov.get("src_in", 0.0)))
                                best_idx = 0
                                best_diff = 999999.0
                                for i, p in enumerate(pts):
                                    diff = abs((p["time"] - clip_start_time).total_seconds())
                                    if diff < best_diff:
                                        best_diff = diff
                                        best_idx = i
                                gpx_start_idx = best_idx
                        except Exception:
                            pass
            if gpx_start_idx is None:
                gpx_start_idx = len(pts) // 4 if pts else 0
            else:
                gpx_start_idx = int(gpx_start_idx)
            prof = ov.get("metrics_profile") or {}

            steps = []
            t = 0.0
            sec_idx = 0
            while t < dur_s - 1e-4:
                cur_dur = min(step_s, round(dur_s - t, 2))
                tl_s = round(start_s + t, 2)
                steps.append((sec_idx, tl_s, cur_dur))
                t = round(t + cur_dur, 2)
                sec_idx += 1

            n_steps = len(steps)
            for s_idx, tl_s, cur_dur in steps:
                if pts:
                    pt = dict(pts[min(max(gpx_start_idx + s_idx, 0), len(pts) - 1)])
                else:
                    pt = {
                        "spd_mph": float(ov.get("spd_mph", 15.5)),
                        "pwr": int(ov.get("pwr", 185)),
                        "hr": int(ov.get("hr", 138)),
                        "grad_pct": float(ov.get("grad_pct", 5.2)),
                        "ele_ft": int(ov.get("ele_ft", 850)),
                    }
                    if not prof:
                        jitter_w = (-4, 3, 7, -2, 5, -6, 2, 4)[s_idx % 8]
                        jitter_spd = (-0.2, 0.1, 0.3, 0.0, -0.1, 0.2, -0.2, 0.1)[s_idx % 8]
                        jitter_hr = (0, 0, 1, 1, 0, -1, 0, 1)[s_idx % 8]
                        pt["pwr"] = max(0, int(pt["pwr"] + jitter_w))
                        pt["spd_mph"] = max(0.0, round(pt["spd_mph"] + jitter_spd, 1))
                        pt["hr"] = max(60, int(pt["hr"] + jitter_hr))

                for key in ("spd_mph", "pwr", "hr", "grad_pct", "ele_ft"):
                    if key in prof and isinstance(prof[key], list) and prof[key]:
                        val = prof[key][min(s_idx, len(prof[key]) - 1)]
                        pt[key] = int(val) if key in ("pwr", "hr", "ele_ft") else float(val)

                ov_hud_pos = str(ov.get("position") or hud_position or "top_left").strip().lower()
                ov_hud_op = float(ov.get("opacity", hud_opacity))
                pos_sfx = _HUD_POS_SUFFIXES.get(ov_hud_pos, "")
                rel_fname_en = f"live_hud/hud_{int(round(tl_s * 10)):04d}{pos_sfx}.png"
                out_png_en = overlays_dir / rel_fname_en
                if not skip_render:
                    render_telemetry_hud_widget(
                        pt, out_png_en, canvas_size=canvas_size, units="imperial", lang="en", position=ov_hud_pos, opacity=ov_hud_op
                    )

                expanded_items_en.append({
                    "file": rel_fname_en,
                    "start_s": tl_s,
                    "dur_s": cur_dur,
                    "track": ov.get("track", "V4"),
                    "hud_position": ov_hud_pos,
                    "fade_in_s": 0.25 if s_idx == 0 else 0.0,
                    "fade_out_s": 0.30 if s_idx == n_steps - 1 else 0.0,
                    "desc": ov.get("desc", f"Live Telemetry HUD @ {tl_s:.1f}s ({ov_hud_pos})"),
                })

                rel_fname_ru = f"live_hud_ru/hud_{int(round(tl_s * 10)):04d}{pos_sfx}.png"
                out_png_ru = overlays_dir / rel_fname_ru
                if not skip_render:
                    render_telemetry_hud_widget(
                        pt, out_png_ru, canvas_size=canvas_size, units="metric", lang="ru", position=ov_hud_pos, opacity=ov_hud_op
                    )

                expanded_items_ru.append({
                    "file": rel_fname_ru,
                    "start_s": tl_s,
                    "dur_s": cur_dur,
                    "track": ov.get("track", "V4"),
                    "hud_position": ov_hud_pos,
                    "fade_in_s": 0.25 if s_idx == 0 else 0.0,
                    "fade_out_s": 0.30 if s_idx == n_steps - 1 else 0.0,
                    "desc": ov.get("desc", f"Live Telemetry HUD @ {tl_s:.1f}s (Metric, {ov_hud_pos})"),
                })
            continue

        eff_ov_mode = str(ov.get("render_mode") or overlay_render_mode or "vector_graphics").strip().lower()
        use_vector_gfx = eff_ov_mode != "png"

        if kind == "translation_subtitle":
            sub_items = _expand_auto_paginated_sub_items(ov)
            n_sub = len(sub_items)
            for p_idx, s_item in enumerate(sub_items):
                base_name = Path(s_item.get("file", ov.get("file", f"sub_{p_idx+1:02d}.png"))).stem
                start_s = float(s_item["start_s"])
                dur_s = float(s_item["dur_s"])
                spoken = s_item.get("spoken", "")
                spoken_is_cyr = bool(re.search(r"[\u0400-\u04FF]", spoken))
                spoken_lang = s_item.get("spoken_lang", "ru" if spoken_is_cyr else "en")
                fade_in = float(s_item.get("fade_in_s", 0.25 if p_idx == 0 else 0.0))
                fade_out = float(s_item.get("fade_out_s", 0.30 if p_idx == n_sub - 1 else 0.0))

                if spoken_lang == "en":
                    trans_ru = s_item.get("russian") or s_item.get("translation", "")
                    fname_ru = f"{base_name}_ru.png" if not base_name.endswith("_ru") else f"{base_name}.png"
                    if not skip_render and not use_vector_gfx:
                        render_translation_subtitle_card(
                            translation_text=trans_ru,
                            out_png=overlays_dir / fname_ru,
                            single_language=True,
                            target_lang="ru",
                        )
                    sub_ru_entry = {
                        "file": fname_ru,
                        "start_s": start_s,
                        "dur_s": dur_s,
                        "track": s_item.get("track", ov.get("track", "V3")),
                        "fade_in_s": fade_in,
                        "fade_out_s": fade_out,
                        "desc": s_item.get("desc", f"RU Translation Subtitle: {trans_ru[:30]}"),
                    }
                    if use_vector_gfx:
                        sub_ru_entry["vector_graphic"] = {
                            "kind": "translation_subtitle",
                            "translation_text": trans_ru,
                            "target_lang": "ru",
                            "accent": accent_name,
                        }
                    expanded_items_ru.append(sub_ru_entry)
                elif spoken_lang == "ru":
                    trans_en = s_item.get("english") or s_item.get("translation", "")
                    fname_en = f"{base_name}_en.png" if not base_name.endswith("_en") else f"{base_name}.png"
                    if not skip_render and not use_vector_gfx:
                        render_translation_subtitle_card(
                            translation_text=trans_en,
                            out_png=overlays_dir / fname_en,
                            single_language=True,
                            target_lang="en",
                        )
                    sub_en_entry = {
                        "file": fname_en,
                        "start_s": start_s,
                        "dur_s": dur_s,
                        "track": s_item.get("track", ov.get("track", "V3")),
                        "fade_in_s": fade_in,
                        "fade_out_s": fade_out,
                        "desc": s_item.get("desc", f"EN Translation Subtitle: {trans_en[:30]}"),
                    }
                    if use_vector_gfx:
                        sub_en_entry["vector_graphic"] = {
                            "kind": "translation_subtitle",
                            "translation_text": trans_en,
                            "target_lang": "en",
                            "accent": accent_name,
                        }
                    expanded_items_en.append(sub_en_entry)
                else:
                    trans_en = s_item.get("english") or s_item.get("translation", "")
                    trans_ru = s_item.get("russian") or s_item.get("translation_ru") or trans_en
                    if trans_en:
                        fname_en = f"{base_name}_en.png" if not base_name.endswith("_en") else f"{base_name}.png"
                        if not skip_render and not use_vector_gfx:
                            render_translation_subtitle_card(
                                translation_text=trans_en,
                                out_png=overlays_dir / fname_en,
                                single_language=True,
                                target_lang="en",
                            )
                        sub_en_entry = {
                            "file": fname_en,
                            "start_s": start_s,
                            "dur_s": dur_s,
                            "track": s_item.get("track", ov.get("track", "V3")),
                            "fade_in_s": fade_in,
                            "fade_out_s": fade_out,
                            "desc": s_item.get("desc", f"EN Translation Subtitle: {trans_en[:30]}"),
                        }
                        if use_vector_gfx:
                            sub_en_entry["vector_graphic"] = {
                                "kind": "translation_subtitle",
                                "translation_text": trans_en,
                                "target_lang": "en",
                                "accent": accent_name,
                            }
                        expanded_items_en.append(sub_en_entry)
                    if trans_ru:
                        fname_ru = f"{base_name}_ru.png" if not base_name.endswith("_ru") else f"{base_name}.png"
                        if not skip_render and not use_vector_gfx:
                            render_translation_subtitle_card(
                                translation_text=trans_ru,
                                out_png=overlays_dir / fname_ru,
                                single_language=True,
                                target_lang="ru",
                            )
                        sub_ru_entry = {
                            "file": fname_ru,
                            "start_s": start_s,
                            "dur_s": dur_s,
                            "track": s_item.get("track", ov.get("track", "V3")),
                            "fade_in_s": fade_in,
                            "fade_out_s": fade_out,
                            "desc": s_item.get("desc", f"RU Translation Subtitle: {trans_ru[:30]}"),
                        }
                        if use_vector_gfx:
                            sub_ru_entry["vector_graphic"] = {
                                "kind": "translation_subtitle",
                                "translation_text": trans_ru,
                                "target_lang": "ru",
                                "accent": accent_name,
                            }
                        expanded_items_ru.append(sub_ru_entry)

                if spoken_lang != "es":
                    trans_es = s_item.get("spanish") or ov.get("spanish") or ""
                    if trans_es and p_idx == 0:
                        es_pages = paginate_speech_segments(
                            trans_es,
                            start_s=float(ov["start_s"]),
                            total_dur_s=float(ov["dur_s"]),
                            timed_phrases=ov.get("timed_phrases"),
                        )
                        ov_base = Path(ov.get("file", base_name)).stem
                        for es_idx, es_pg in enumerate(es_pages):
                            fname_es = f"{ov_base}_es_p{es_idx + 1:02d}.png" if len(es_pages) > 1 else f"{ov_base}_es.png"
                            if not skip_render and not use_vector_gfx:
                                render_translation_subtitle_card(
                                    translation_text=es_pg["text"],
                                    out_png=overlays_dir / fname_es,
                                    single_language=True,
                                    target_lang="es",
                                )
                            sub_es_entry = {
                                "file": fname_es,
                                "start_s": float(es_pg["start_s"]),
                                "dur_s": float(es_pg["dur_s"]),
                                "track": ov.get("track", "V3"),
                                "fade_in_s": 0.25 if es_idx == 0 else 0.0,
                                "fade_out_s": 0.30 if es_idx == len(es_pages) - 1 else 0.0,
                                "desc": f"ES Translation Subtitle: {es_pg['text'][:30]}",
                            }
                            if use_vector_gfx:
                                sub_es_entry["vector_graphic"] = {
                                    "kind": "translation_subtitle",
                                    "translation_text": es_pg["text"],
                                    "target_lang": "es",
                                    "accent": accent_name,
                                }
                            expanded_items_es.append(sub_es_entry)
            continue

        is_animated_mov = kind in ("animated_climb_profile", "animated_stat_gauge", "animated_lower_third")
        file_en = ov["file"]
        stem = Path(file_en).stem
        ext = ".mov" if is_animated_mov else (Path(file_en).suffix or ".png")
        if is_animated_mov and not file_en.lower().endswith(".mov"):
            file_en = f"{stem}.mov"
        file_ru = f"{stem}_ru{ext}"
        file_es = f"{stem}_es{ext}"
        out_png_en = overlays_dir / file_en
        out_png_ru = overlays_dir / file_ru
        out_png_es = overlays_dir / file_es

        has_ru_text = any(k.endswith("_ru") for k in ov.keys()) or kind == "corner_map" or is_animated_mov
        has_es_text = any(k.endswith("_es") for k in ov.keys())

        is_vector_badge = use_vector_gfx and kind in (
            "character_badge",
            "context_card",
            "stat_callout",
            "flashback_badge",
            "coaching_card",
        )

        if not skip_render and not is_vector_badge:
            if kind == "coaching_card":
                bg_alpha = int(ov.get("bg_alpha", 232))
                render_upper_third_coaching_card(
                    ov.get("pill", ""),
                    ov["title"],
                    ov.get("subtitle", ""),
                    out_png_en,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                    bg_alpha=bg_alpha,
                )
                pill_ru = ov.get("pill_ru") if "pill_ru" in ov else ov.get("pill", "")
                title_ru = ov.get("title_ru") or ov["title"]
                sub_ru = ov.get("subtitle_ru") if "subtitle_ru" in ov else ov.get("subtitle", "")
                render_upper_third_coaching_card(
                    pill_ru,
                    title_ru,
                    sub_ru,
                    out_png_ru,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                    bg_alpha=bg_alpha,
                )
            elif kind == "biomechanical_vector":
                render_biomechanical_vector_overlay(ov, out_png_en, lang="en", canvas_size=canvas_size)
                render_biomechanical_vector_overlay(ov, out_png_ru, lang="ru", canvas_size=canvas_size)
            elif kind == "x3_split_dashboard":
                render_x3_split_dashboard_overlay(ov, out_png_en, lang="en", canvas_size=canvas_size)
                render_x3_split_dashboard_overlay(ov, out_png_ru, lang="ru", canvas_size=canvas_size)
            elif kind in ("character_badge", "context_card", "stat_callout"):
                render_character_callout_badge(
                    ov["title"],
                    ov["subtitle"],
                    out_png_en,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                )
                title_ru = ov.get("title_ru") or ov["title"]
                sub_ru = ov.get("subtitle_ru") or ov["subtitle"]
                render_character_callout_badge(
                    title_ru,
                    sub_ru,
                    out_png_ru,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                )
                if has_es_text:
                    render_character_callout_badge(
                        ov.get("title_es") or ov["title"],
                        ov.get("subtitle_es") or ov["subtitle"],
                        out_png_es,
                        position=pos,
                        accent_color=accent_col,
                        canvas_size=canvas_size,
                    )
            elif kind == "flashback_badge":
                render_flashback_memory_badge(
                    ov["date_event"],
                    ov["title"],
                    ov["detail"],
                    out_png_en,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                )
                date_ru = ov.get("date_event_ru") or ov["date_event"]
                title_ru = ov.get("title_ru") or ov["title"]
                detail_ru = ov.get("detail_ru") or ov["detail"]
                render_flashback_memory_badge(
                    date_ru,
                    title_ru,
                    detail_ru,
                    out_png_ru,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                )
                if has_es_text:
                    render_flashback_memory_badge(
                        ov.get("date_event_es") or ov["date_event"],
                        ov.get("title_es") or ov["title"],
                        ov.get("detail_es") or ov["detail"],
                        out_png_es,
                        position=pos,
                        accent_color=accent_col,
                        canvas_size=canvas_size,
                    )
            elif kind == "social_post_flashback":
                src_rel = str(ov["source_image"])
                src_img_p = (raw_dir / src_rel) if (raw_dir and (raw_dir / src_rel).exists()) else (overlays_dir.parent / src_rel)
                if src_img_p.exists():
                    render_social_post_flashback_card(
                        source_image=src_img_p,
                        date_event_line=ov["date_event"],
                        title_line=ov["title"],
                        detail_line=ov["detail"],
                        out_png=out_png_en,
                        photo_crop=ov.get("photo_crop"),
                        post_crop=ov.get("post_crop"),
                        accent_color=accent_col,
                        canvas_size=canvas_size,
                    )
                    render_social_post_flashback_card(
                        source_image=src_img_p,
                        date_event_line=ov.get("date_event_ru") or ov["date_event"],
                        title_line=ov.get("title_ru") or ov["title"],
                        detail_line=ov.get("detail_ru") or ov["detail"],
                        out_png=out_png_ru,
                        photo_crop=ov.get("photo_crop"),
                        post_crop=ov.get("post_crop"),
                        accent_color=accent_col,
                        canvas_size=canvas_size,
                    )
            elif kind == "strava_comparison":
                hdr_en = ov.get("header", "STRAVA LONGITUDINAL COMPARISON · COLL DE FEMENIA")
                sub_en = ov.get("subheader", "Same 195W Climbing Effort · Accelerated Aging Tax on Zero Testosterone (ADT)")
                b1_en = ov.get("badge1", "2024 NORMAL-T:  195 W  @  118 BPM")
                b2_en = ov.get("badge2", "2026 ZERO-T:  191 W  @  141 BPM (+23 BPM TAX)")
                render_strava_comparison_vintage_card(
                    out_png_en,
                    header_text=hdr_en,
                    subheader_text=sub_en,
                    badge1_text=b1_en,
                    badge2_text=b2_en,
                )
                hdr_ru = ov.get("header_ru") or hdr_en
                sub_ru = ov.get("subheader_ru") or sub_en
                b1_ru = ov.get("badge1_ru") or b1_en
                b2_ru = ov.get("badge2_ru") or b2_en
                render_strava_comparison_vintage_card(
                    out_png_ru,
                    header_text=hdr_ru,
                    subheader_text=sub_ru,
                    badge1_text=b1_ru,
                    badge2_text=b2_ru,
                )
            elif kind == "corner_map":
                pts = get_gpx(ov.get("gpx_file", ""))
                if pts:
                    t_idx = int(ov.get("target_idx", len(pts) // 3))
                    render_corner_map_widget(pts, t_idx, ov.get("scene_label", "Route Progress"), out_png_en, lang="en")
                    render_corner_map_widget(pts, t_idx, ov.get("scene_label_ru", "Маршрут"), out_png_ru, lang="ru")
            elif kind in ("animated_climb_profile", "animated_stat_gauge", "animated_lower_third"):
                from agvs_core.motion_graphics import (
                    render_animated_climb_profile_mov,
                    render_animated_lower_third_mov,
                    render_animated_stat_gauge_mov,
                )

                ov_eff = {**ov, "position": pos}
                mov_canvas = tuple(ov.get("render_size") or (1920, 1080))
                mov_fps = int(ov.get("fps", 30))
                if kind == "animated_climb_profile":
                    pts = get_gpx(ov.get("gpx_file", "")) or auto_gpx_pts
                    render_animated_climb_profile_mov(ov_eff, out_png_en, gpx_points=pts, lang="en", canvas_size=mov_canvas, fps=mov_fps)
                    render_animated_climb_profile_mov(ov_eff, out_png_ru, gpx_points=pts, lang="ru", canvas_size=mov_canvas, fps=mov_fps)
                elif kind == "animated_stat_gauge":
                    render_animated_stat_gauge_mov(ov_eff, out_png_en, lang="en", canvas_size=mov_canvas, fps=mov_fps)
                    render_animated_stat_gauge_mov(ov_eff, out_png_ru, lang="ru", canvas_size=mov_canvas, fps=mov_fps)
                else:
                    render_animated_lower_third_mov(ov_eff, out_png_en, lang="en", canvas_size=mov_canvas, fps=mov_fps)
                    render_animated_lower_third_mov(ov_eff, out_png_ru, lang="ru", canvas_size=mov_canvas, fps=mov_fps)

        default_fi = 0.0 if is_animated_mov else 0.25
        default_fo = 0.0 if is_animated_mov else 0.30
        item_en = {
            "file": file_en,
            "start_s": float(ov["start_s"]),
            "dur_s": float(ov["dur_s"]),
            "track": ov.get("track", "V2"),
            "fade_in_s": float(ov.get("fade_in_s", default_fi)),
            "fade_out_s": float(ov.get("fade_out_s", default_fo)),
            "desc": ov.get("desc", file_en),
        }
        item_ru = {
            "file": file_ru if (has_ru_text or is_vector_badge or (overlays_dir / file_ru).exists()) else file_en,
            "start_s": float(ov["start_s"]),
            "dur_s": float(ov["dur_s"]),
            "track": ov.get("track", "V2"),
            "fade_in_s": float(ov.get("fade_in_s", default_fi)),
            "fade_out_s": float(ov.get("fade_out_s", default_fo)),
            "desc": ov.get("desc_ru") or ov.get("desc", file_ru),
        }
        item_es = {
            "file": file_es if (has_es_text or is_vector_badge or (overlays_dir / file_es).exists()) else file_en,
            "start_s": float(ov["start_s"]),
            "dur_s": float(ov["dur_s"]),
            "track": ov.get("track", "V2"),
            "fade_in_s": float(ov.get("fade_in_s", default_fi)),
            "fade_out_s": float(ov.get("fade_out_s", default_fo)),
            "desc": ov.get("desc_es") or ov.get("desc", file_es),
        }
        if is_vector_badge:
            bg_op = round(int(ov.get("bg_alpha", 240)) / 255.0 * 100.0, 1)
            pill_en = ov.get("date_event", "") if kind == "flashback_badge" else ov.get("pill", "")
            sub_en = ov.get("detail", "") if kind == "flashback_badge" else ov.get("subtitle", "")
            pill_ru = (
                (ov.get("date_event_ru") or pill_en)
                if kind == "flashback_badge"
                else (ov.get("pill_ru") if "pill_ru" in ov else pill_en)
            )
            sub_ru = (
                (ov.get("detail_ru") or sub_en)
                if kind == "flashback_badge"
                else (ov.get("subtitle_ru") if "subtitle_ru" in ov else sub_en)
            )
            pill_es = (
                (ov.get("date_event_es") or pill_en)
                if kind == "flashback_badge"
                else (ov.get("pill_es") if "pill_es" in ov else pill_en)
            )
            sub_es = (
                (ov.get("detail_es") or sub_en)
                if kind == "flashback_badge"
                else (ov.get("subtitle_es") if "subtitle_es" in ov else sub_en)
            )
            item_en["vector_graphic"] = {
                "kind": "badge",
                "badge_kind": kind,
                "title": ov.get("title", ""),
                "subtitle": sub_en,
                "pill_text": pill_en,
                "position": pos,
                "accent": accent_name,
                "bg_opacity": bg_op,
            }
            item_ru["vector_graphic"] = {
                "kind": "badge",
                "badge_kind": kind,
                "title": ov.get("title_ru") or ov.get("title", ""),
                "subtitle": sub_ru,
                "pill_text": pill_ru,
                "position": pos,
                "accent": accent_name,
                "bg_opacity": bg_op,
            }
            item_es["vector_graphic"] = {
                "kind": "badge",
                "badge_kind": kind,
                "title": ov.get("title_es") or ov.get("title", ""),
                "subtitle": sub_es,
                "pill_text": pill_es,
                "position": pos,
                "accent": accent_name,
                "bg_opacity": bg_op,
            }
        expanded_items_en.append(item_en)
        expanded_items_ru.append(item_ru)
        expanded_items_es.append(item_es)

    for item_list in (expanded_items_en, expanded_items_ru, expanded_items_es):
        v3_subs = [it for it in item_list if it.get("track") == "V3"]
        v3_subs.sort(key=lambda x: x["start_s"])
        for idx in range(len(v3_subs) - 1):
            c1, c2 = v3_subs[idx], v3_subs[idx + 1]
            c1_end = c1["start_s"] + c1["dur_s"]
            if c1_end > c2["start_s"]:
                c1["dur_s"] = round(c2["start_s"] - c1["start_s"], 2)
                c1_end = c1["start_s"] + c1["dur_s"]
            if abs(c1_end - c2["start_s"]) <= 0.08:
                c1["fade_out_s"] = 0.0
                c2["fade_in_s"] = 0.0

        v4_huds = [it for it in item_list if it.get("track") == "V4"]
        v4_huds.sort(key=lambda x: x["start_s"])
        for idx, h_item in enumerate(v4_huds):
            if idx == 0:
                h_item["fade_in_s"] = 0.25
            if idx == len(v4_huds) - 1:
                h_item["fade_out_s"] = 0.30
        for idx in range(len(v4_huds) - 1):
            c1, c2 = v4_huds[idx], v4_huds[idx + 1]
            c1_end = c1["start_s"] + c1["dur_s"]
            if c1_end > c2["start_s"]:
                c1["dur_s"] = round(c2["start_s"] - c1["start_s"], 2)
                c1_end = c1["start_s"] + c1["dur_s"]
            if abs(c1_end - c2["start_s"]) <= 0.15:
                if c1.get("hud_position", "top_left") == c2.get("hud_position", "top_left"):
                    c1["fade_out_s"] = 0.0
                    c2["fade_in_s"] = 0.0
                else:
                    c1["fade_out_s"] = 0.18
                    c2["fade_in_s"] = 0.18
            else:
                c1["fade_out_s"] = 0.30
                c2["fade_in_s"] = 0.25

        item_list.sort(key=lambda x: float(x.get("start_s", 0.0)))

    if edition == "en":
        return expanded_items_en
    elif edition == "ru":
        return expanded_items_ru
    elif edition == "es":
        return expanded_items_es
    return {"en": expanded_items_en, "ru": expanded_items_ru, "es": expanded_items_es}
