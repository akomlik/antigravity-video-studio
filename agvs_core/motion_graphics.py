"""30fps Transparent ProRes 4444 (`yuva444p10le`) Motion-Graphic Overlay Engine (`agvs_core.motion_graphics`).

Renders GPU-ready straight-alpha `.mov` overlays for FilmCraft track `V2` with zero browser/Node bloat:
  1. `animated_climb_profile` — Progressive gradient-colored GPX elevation profile + live rider dot & counting metrics
  2. `animated_stat_gauge`    — Counting hero metric + animated Strava PR / power / comparison progress bars + pill badge
  3. `animated_lower_third`   — Kinetic broadcast lower-third (expanding accent bar -> horizontal wipe -> staggered text)
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from agvs_core.config import STUDIO_ROOT, find_binary
from agvs_core.style_extractor import load_style_preset
from agvs_core.vintage_cards import load_apple_font, strip_unicode_emojis


# ---------------------------------------------------------------------------
# Easing Curves (0.0 -> 1.0)
# ---------------------------------------------------------------------------
def ease_out_cubic(t: float) -> float:
    x = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - x) ** 3


def ease_in_cubic(t: float) -> float:
    x = max(0.0, min(1.0, t))
    return x * x * x


def ease_out_expo(t: float) -> float:
    x = max(0.0, min(1.0, t))
    return 1.0 if x >= 0.999 else 1.0 - math.pow(2.0, -10.0 * x)


def ease_out_back(t: float, overshoot: float = 1.15) -> float:
    x = max(0.0, min(1.0, t)) - 1.0
    return 1.0 + (overshoot + 1.0) * (x ** 3) + overshoot * (x ** 2)


def _scale_alpha(rgba: tuple[int, int, int, int], alpha_mult: float) -> tuple[int, int, int, int]:
    a = max(0, min(255, int(round(rgba[3] * max(0.0, min(1.0, alpha_mult))))))
    return (rgba[0], rgba[1], rgba[2], a)


def _grade_color(grad_pct: float, alpha_mult: float = 1.0) -> tuple[int, int, int, int]:
    g = abs(float(grad_pct)) if grad_pct > 0 else 0.0
    if g < 4.0:
        col = (45, 138, 92, 235)     # Emerald (<4%)
    elif g < 7.0:
        col = (217, 138, 43, 238)    # Warm Amber (4-7%)
    elif g < 10.0:
        col = (214, 73, 47, 242)     # Burnt Orange (7-10%)
    else:
        col = (184, 29, 58, 248)     # Steep Crimson (>=10%)
    return _scale_alpha(col, alpha_mult)


def _resolve_box_xy(
    position: str,
    box_w: int,
    box_h: int,
    canvas_w: int,
    canvas_h: int,
    margin_x: int = 76,
    margin_y: int = 72,
) -> tuple[int, int]:
    pos = (position or "bottom_left").strip().lower()
    if pos == "bottom_right":
        return (canvas_w - box_w - margin_x, canvas_h - box_h - margin_y)
    if pos == "top_right":
        return (canvas_w - box_w - margin_x, margin_y)
    if pos == "top_left":
        return (margin_x, margin_y)
    if pos == "center_bottom":
        return ((canvas_w - box_w) // 2, canvas_h - box_h - margin_y)
    return (margin_x, canvas_h - box_h - margin_y)


def _encode_frames_prores4444(
    out_mov: Path,
    canvas_size: tuple[int, int],
    fps: int,
    total_frames: int,
    render_frame_fn: Any,
) -> Path:
    """Pipe RGBA frames directly to `ffmpeg` `prores_ks -profile:v 4444 -pix_fmt yuva444p10le`."""
    out_mov.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    cw, ch = int(canvas_size[0]), int(canvas_size[1])

    cmd = [
        ffmpeg_bin,
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgba",
        "-s",
        f"{cw}x{ch}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-an",
        "-c:v",
        "prores_ks",
        "-profile:v",
        "4444",
        "-pix_fmt",
        "yuva444p10le",
        "-vendor",
        "apl0",
        str(out_mov),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for f_idx in range(total_frames):
            frame_img: Image.Image = render_frame_fn(f_idx)
            proc.stdin.write(frame_img.tobytes())
        proc.stdin.close()
        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        ret = proc.wait()
        if ret != 0:
            raise RuntimeError(f"ProRes 4444 overlay encode failed (exit {ret}): {stderr_bytes.decode(errors='replace')[-400:]}")
    finally:
        if proc.poll() is None:
            proc.kill()
    return out_mov


# ---------------------------------------------------------------------------
# 1. Animated GPX Climb / Elevation Profile Overlay (`animated_climb_profile`)
# ---------------------------------------------------------------------------
def _extract_climb_series(
    ov: dict[str, Any],
    gpx_points: list[dict[str, Any]] | None,
    n_samples: int = 56,
) -> dict[str, Any]:
    """Build resampled elevation + gradient profile from GPX slice or explicit `elevations_m`."""
    pts = gpx_points or []
    s_idx = int(ov.get("start_idx", 0))
    e_idx = int(ov.get("end_idx", len(pts) - 1 if pts else 0))

    if pts and e_idx > s_idx + 2:
        s_idx = max(0, min(len(pts) - 3, s_idx))
        e_idx = max(s_idx + 2, min(len(pts) - 1, e_idx))
        sub = pts[s_idx : e_idx + 1]
        eles_m = [float(p.get("ele_m", float(p.get("ele_ft", 0.0)) * 0.3048)) for p in sub]
        # Clamp raw 1Hz GPX derivative spikes (e.g. -141% on stopped/turnaround ticks) to physical road-cycling bounds
        grads = [max(-25.0, min(30.0, float(p.get("grad_pct", 0.0)))) for p in sub]
        d0_km = float(sub[0].get("dist_km", float(sub[0].get("dist_mi", 0.0)) * 1.60934))
        d1_km = float(sub[-1].get("dist_km", float(sub[-1].get("dist_mi", 0.0)) * 1.60934))
        dist_km = max(0.1, d1_km - d0_km)
    else:
        raw_ele = ov.get("elevations_m") or [120.0, 128.0, 142.0, 160.0, 182.0, 205.0, 224.0, 240.0]
        eles_m = [float(x) for x in raw_ele]
        dist_km = float(ov.get("distance_km", float(ov.get("distance_mi", 0.8)) * 1.60934))
        step_m = max(5.0, (dist_km * 1000.0) / max(1, len(eles_m) - 1))
        grads = [0.0]
        for i in range(1, len(eles_m)):
            grads.append(((eles_m[i] - eles_m[i - 1]) / step_m) * 100.0)

    # Resample cleanly to `n_samples`
    sampled_ele: list[float] = []
    sampled_grad: list[float] = []
    src_n = len(eles_m)
    for i in range(n_samples):
        u = (i / max(1, n_samples - 1)) * (src_n - 1)
        i0 = int(math.floor(u))
        i1 = min(src_n - 1, i0 + 1)
        frac = u - i0
        sampled_ele.append(eles_m[i0] * (1.0 - frac) + eles_m[i1] * frac)
        sampled_grad.append(grads[i0] * (1.0 - frac) + grads[i1] * frac)

    gain_m = max(1.0, float(ov.get("elevation_gain_m") or (max(sampled_ele) - sampled_ele[0])))
    avg_grad = float(ov.get("avg_grade_pct") or ((gain_m / max(50.0, dist_km * 1000.0)) * 100.0))
    max_grad = float(ov.get("max_grade_pct") or max(sampled_grad))
    return {
        "ele_m": sampled_ele,
        "grad": sampled_grad,
        "dist_km": dist_km,
        "dist_mi": dist_km / 1.60934,
        "gain_m": gain_m,
        "gain_ft": gain_m * 3.28084,
        "avg_grad": avg_grad,
        "max_grad": max_grad,
    }


def render_animated_climb_profile_mov(
    ov: dict[str, Any],
    out_mov: Path,
    gpx_points: list[dict[str, Any]] | None = None,
    lang: str = "en",
    canvas_size: tuple[int, int] = (1920, 1080),
    fps: int = 30,
    studio_root: Path | None = None,
) -> Path:
    """Render a 30fps ProRes 4444 animated climb-profile card (`V2` overlay)."""
    dur_s = max(1.8, float(ov.get("dur_s", 4.8)))
    total_frames = max(12, int(round(dur_s * fps)))
    style = load_style_preset(ov.get("style_preset"), studio_root=studio_root)
    is_metric = lang.lower() != "en"

    profile = _extract_climb_series(ov, gpx_points)
    ele = profile["ele_m"]
    grads = profile["grad"]
    min_e, max_e = min(ele), max(ele)
    span_e = max(5.0, max_e - min_e)

    title = strip_unicode_emojis(
        (ov.get("title_ru") if lang == "ru" else None)
        or ov.get("title")
        or ("ПОДЪЁМ · ПРОФИЛЬ ВЫСОТ" if lang == "ru" else "CLIMB PROFILE")
    )
    pill_txt = strip_unicode_emojis(
        (ov.get("pill_ru") if lang == "ru" else None)
        or ov.get("pill")
        or (f"СР. {profile['avg_grad']:.1f}% · МАКС {profile['max_grad']:.1f}%" if lang == "ru" else f"AVG {profile['avg_grad']:.1f}% · MAX {profile['max_grad']:.1f}%")
    )

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    sc = cw / 1920.0
    f_title = load_apple_font("card_title", int(round(25 * sc)), text=title)
    f_pill = load_apple_font("card_subtitle", int(round(17 * sc)), text=pill_txt)
    f_stat = load_apple_font("card_title", int(round(26 * sc)), text="0123456789., кмftmi%")
    f_lbl = load_apple_font("card_subtitle", int(round(15 * sc)), text="ДИСТАНЦИЯ НАБОР УКЛОН DIST GAIN GRADE")

    dummy_d = ImageDraw.Draw(Image.new("RGBA", (16, 16)))
    t_box = dummy_d.textbbox((0, 0), title, font=f_title)
    p_box = dummy_d.textbbox((0, 0), pill_txt, font=f_pill)
    needed_header_w = (t_box[2] - t_box[0]) + (p_box[2] - p_box[0]) + int(round(112 * sc))
    card_w = min(int(round(880 * sc)), max(int(round(680 * sc)), needed_header_w))
    if needed_header_w > card_w:
        f_title = load_apple_font("card_title", int(round(21 * sc)), text=title)
    card_h = int(round(256 * sc))
    base_x, base_y = _resolve_box_xy(
        ov.get("position", "bottom_left"), card_w, card_h, cw, ch,
        margin_x=int(round(72 * sc)), margin_y=int(round(68 * sc)),
    )

    in_s = 0.42
    out_s = 0.38
    sweep_start_s = 0.22
    sweep_end_s = max(sweep_start_s + 0.6, dur_s - 0.75)

    def _frame(f_idx: int) -> Image.Image:
        t_s = f_idx / float(fps)
        if t_s < in_s:
            vis = ease_out_cubic(t_s / in_s)
            slide_y = int(round((1.0 - vis) * 32 * sc))
        elif t_s > dur_s - out_s:
            vis = 1.0 - ease_in_cubic((t_s - (dur_s - out_s)) / out_s)
            slide_y = int(round((1.0 - vis) * 24 * sc))
        else:
            vis = 1.0
            slide_y = 0

        prog = ease_out_cubic((t_s - sweep_start_s) / max(0.2, sweep_end_s - sweep_start_s))
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        if vis <= 0.01:
            return canvas

        card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)
        rad = int(round(style["corner_radius_px"] * sc))
        bw = max(1, int(round(style["border_width_px"] * sc)))

        d.rounded_rectangle(
            [0, 0, card_w - 1, card_h - 1],
            radius=rad,
            fill=_scale_alpha(style["card_bg_rgba"], vis),
            outline=_scale_alpha(style["border_rgba"], vis),
            width=bw,
        )
        ab_w = int(round(style["accent_bar_width_px"] * sc))
        if ab_w > 0:
            d.rounded_rectangle(
                [bw, bw + int(8 * sc), bw + ab_w, card_h - bw - int(8 * sc)],
                radius=max(2, ab_w // 2),
                fill=_scale_alpha(style["accent_primary_rgba"], vis),
            )

        pad_l = bw + ab_w + int(round(20 * sc))
        pad_r = card_w - int(round(22 * sc))
        d.text((pad_l, int(round(16 * sc))), title, font=f_title, fill=_scale_alpha(style["text_primary_rgba"], vis))

        # Top-right accent pill
        pb = d.textbbox((0, 0), pill_txt, font=f_pill)
        pw = (pb[2] - pb[0]) + int(round(22 * sc))
        ph = int(round(28 * sc))
        px0 = pad_r - pw
        py0 = int(round(16 * sc))
        d.rounded_rectangle(
            [px0, py0, px0 + pw, py0 + ph],
            radius=ph // 2,
            fill=_scale_alpha(style["pill_bg_rgba"], vis),
        )
        d.text((px0 + int(round(11 * sc)), py0 + int(round(4 * sc))), pill_txt, font=f_pill, fill=_scale_alpha(style["pill_text_rgba"], vis))

        # Plot area
        gx0, gx1 = pad_l, pad_r
        gy0, gy1 = int(round(62 * sc)), int(round(176 * sc))
        gw = max(20, gx1 - gx0)
        gh = max(20, gy1 - gy0)

        # Baseline grid
        d.line([(gx0, gy1), (gx1, gy1)], fill=_scale_alpha(style["neatline_rgba"], vis), width=max(1, int(round(2 * sc))))
        d.line([(gx0, (gy0 + gy1) // 2), (gx1, (gy0 + gy1) // 2)], fill=_scale_alpha(style["neatline_rgba"], vis * 0.55), width=1)

        n_pts = len(ele)
        coords = []
        for i, e_val in enumerate(ele):
            px = gx0 + int(round((i / max(1, n_pts - 1)) * gw))
            norm_y = (e_val - min_e) / span_e
            py = gy1 - int(round((0.12 + 0.78 * norm_y) * gh))
            coords.append((px, py))

        # Faint full preview silhouette
        for i in range(n_pts - 1):
            d.line([coords[i], coords[i + 1]], fill=_scale_alpha(style["text_muted_rgba"], vis * 0.25), width=max(1, int(round(2 * sc))))

        # Progressive gradient-colored fill & spline up to `prog`
        active_float = prog * (n_pts - 1)
        active_idx = max(1, min(n_pts - 1, int(math.ceil(active_float))))
        for i in range(active_idx):
            x_a, y_a = coords[i]
            x_b, y_b = coords[i + 1]
            seg_col = _grade_color(grads[i + 1], alpha_mult=vis * 0.42)
            d.polygon([(x_a, gy1), (x_a, y_a), (x_b, y_b), (x_b, gy1)], fill=seg_col)
            line_col = _grade_color(grads[i + 1], alpha_mult=vis)
            d.line([(x_a, y_a), (x_b, y_b)], fill=line_col, width=max(2, int(round(4 * sc))))

        # Rider marker dot with soft halo
        r_idx_0 = min(n_pts - 1, int(math.floor(active_float)))
        r_idx_1 = min(n_pts - 1, r_idx_0 + 1)
        r_frac = active_float - r_idx_0
        rx = int(round(coords[r_idx_0][0] * (1.0 - r_frac) + coords[r_idx_1][0] * r_frac))
        ry = int(round(coords[r_idx_0][1] * (1.0 - r_frac) + coords[r_idx_1][1] * r_frac))
        cur_grad = grads[r_idx_0] * (1.0 - r_frac) + grads[r_idx_1] * r_frac

        halo_r = int(round(13 * sc))
        dot_r = int(round(6.5 * sc))
        d.ellipse([rx - halo_r, ry - halo_r, rx + halo_r, ry + halo_r], fill=_scale_alpha(style["accent_primary_rgba"], vis * 0.32))
        d.ellipse(
            [rx - dot_r, ry - dot_r, rx + dot_r, ry + dot_r],
            fill=_scale_alpha((255, 255, 255, 255), vis),
            outline=_scale_alpha(style["accent_primary_rgba"], vis),
            width=max(2, int(round(3 * sc))),
        )

        # Bottom live counting telemetry row
        if is_metric:
            cur_dist = f"{profile['dist_km'] * prog:.2f} км"
            cur_gain = f"+{int(round(profile['gain_m'] * prog))} м"
            lbls = ("ДИСТАНЦИЯ", "НАБОР", "УКЛОН")
        else:
            cur_dist = f"{profile['dist_mi'] * prog:.2f} mi"
            cur_gain = f"+{int(round(profile['gain_ft'] * prog))} ft"
            lbls = ("DISTANCE", "ASCENT", "GRADE")
        cur_gr_str = f"{cur_grad:+.1f}%"

        stat_y_lbl = int(round(188 * sc))
        stat_y_val = int(round(207 * sc))
        col_w = gw // 3
        for idx_c, (lb, vl) in enumerate(zip(lbls, (cur_dist, cur_gain, cur_gr_str))):
            cx = gx0 + idx_c * col_w
            d.text((cx, stat_y_lbl), lb, font=f_lbl, fill=_scale_alpha(style["text_muted_rgba"], vis))
            v_col = _grade_color(cur_grad, vis) if idx_c == 2 else _scale_alpha(style["text_primary_rgba"], vis)
            d.text((cx, stat_y_val), vl, font=f_stat, fill=v_col)

        canvas.alpha_composite(card, (base_x, base_y + slide_y))
        return canvas

    return _encode_frames_prores4444(out_mov, (cw, ch), fps, total_frames, _frame)


# ---------------------------------------------------------------------------
# 2. Animated Stat / Strava PR / Comparison Gauge (`animated_stat_gauge`)
# ---------------------------------------------------------------------------
def render_animated_stat_gauge_mov(
    ov: dict[str, Any],
    out_mov: Path,
    lang: str = "en",
    canvas_size: tuple[int, int] = (1920, 1080),
    fps: int = 30,
    studio_root: Path | None = None,
) -> Path:
    """Render a 30fps ProRes 4444 counting stat / Strava PR comparison gauge (`V2` overlay)."""
    dur_s = max(1.8, float(ov.get("dur_s", 4.6)))
    total_frames = max(12, int(round(dur_s * fps)))
    style = load_style_preset(ov.get("style_preset"), studio_root=studio_root)

    title = strip_unicode_emojis((ov.get("title_ru") if lang == "ru" else None) or ov.get("title", "STRAVA SEGMENT"))
    subtitle = strip_unicode_emojis((ov.get("subtitle_ru") if lang == "ru" else None) or ov.get("subtitle", ""))
    pill = strip_unicode_emojis((ov.get("pill_ru") if lang == "ru" else None) or ov.get("pill", "PR"))

    target_val = float(ov.get("value_ru" if (lang == "ru" and "value_ru" in ov) else "value", 431.0))
    start_val = float(ov.get("start_value", 0.0))
    decimals = int(ov.get("decimals", 0))
    unit = strip_unicode_emojis((ov.get("unit_ru") if lang == "ru" else None) or ov.get("unit", "W"))
    bar_fill = max(0.05, min(1.0, float(ov.get("bar_ratio", 0.86))))
    compare_ratio = ov.get("compare_ratio")
    compare_label = strip_unicode_emojis((ov.get("compare_label_ru") if lang == "ru" else None) or ov.get("compare_label", ""))

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    sc = cw / 1920.0
    has_compare = compare_ratio is not None
    f_title = load_apple_font("card_title", int(round(24 * sc)), text=title)
    f_pill = load_apple_font("card_subtitle", int(round(17 * sc)), text=pill)
    f_hero = load_apple_font("card_title", int(round(52 * sc)), text=f"0123456789.,+- {unit}")
    f_sub = load_apple_font("card_subtitle", int(round(19 * sc)), text=subtitle or compare_label or "abc")

    dummy_d = ImageDraw.Draw(Image.new("RGBA", (16, 16)))
    t_box = dummy_d.textbbox((0, 0), title, font=f_title)
    p_box = dummy_d.textbbox((0, 0), pill, font=f_pill) if pill else (0, 0, 0, 0)
    needed_header_w = (t_box[2] - t_box[0]) + (p_box[2] - p_box[0]) + int(round(112 * sc))
    card_w = min(int(round(860 * sc)), max(int(round(650 * sc)), needed_header_w))
    if needed_header_w > card_w:
        f_title = load_apple_font("card_title", int(round(20 * sc)), text=title)
    card_h = int(round((226 if has_compare else 192) * sc))
    base_x, base_y = _resolve_box_xy(
        ov.get("position", "bottom_left"), card_w, card_h, cw, ch,
        margin_x=int(round(72 * sc)), margin_y=int(round(68 * sc)),
    )

    in_s = 0.38
    out_s = 0.36
    count_dur_s = min(1.65, max(0.75, dur_s * 0.42))

    def _frame(f_idx: int) -> Image.Image:
        t_s = f_idx / float(fps)
        if t_s < in_s:
            u = t_s / in_s
            vis = ease_out_cubic(u)
            slide_x = -int(round((1.0 - ease_out_back(u, 0.9)) * 46 * sc))
        elif t_s > dur_s - out_s:
            vis = 1.0 - ease_in_cubic((t_s - (dur_s - out_s)) / out_s)
            slide_x = -int(round((1.0 - vis) * 28 * sc))
        else:
            vis = 1.0
            slide_x = 0

        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        if vis <= 0.01:
            return canvas

        prog = ease_out_expo((t_s - 0.16) / count_dur_s)
        cur_num = start_val + (target_val - start_val) * prog
        hero_str = f"{cur_num:.{decimals}f} {unit}".strip() if decimals > 0 else f"{int(round(cur_num))} {unit}".strip()

        card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)
        rad = int(round(style["corner_radius_px"] * sc))
        bw = max(1, int(round(style["border_width_px"] * sc)))

        d.rounded_rectangle(
            [0, 0, card_w - 1, card_h - 1],
            radius=rad,
            fill=_scale_alpha(style["card_bg_rgba"], vis),
            outline=_scale_alpha(style["border_rgba"], vis),
            width=bw,
        )
        ab_w = int(round(style["accent_bar_width_px"] * sc))
        if ab_w > 0:
            d.rounded_rectangle(
                [bw, bw + int(8 * sc), bw + ab_w, card_h - bw - int(8 * sc)],
                radius=max(2, ab_w // 2),
                fill=_scale_alpha(style["accent_primary_rgba"], vis),
            )

        pad_l = bw + ab_w + int(round(20 * sc))
        pad_r = card_w - int(round(22 * sc))
        d.text((pad_l, int(round(16 * sc))), title, font=f_title, fill=_scale_alpha(style["text_muted_rgba"], vis))

        if pill:
            pb = d.textbbox((0, 0), pill, font=f_pill)
            pw = (pb[2] - pb[0]) + int(round(22 * sc))
            ph = int(round(28 * sc))
            px0 = pad_r - pw
            py0 = int(round(15 * sc))
            d.rounded_rectangle([px0, py0, px0 + pw, py0 + ph], radius=ph // 2, fill=_scale_alpha(style["pill_bg_rgba"], vis))
            d.text((px0 + int(round(11 * sc)), py0 + int(round(4 * sc))), pill, font=f_pill, fill=_scale_alpha(style["pill_text_rgba"], vis))

        # Hero counting number + subtitle beside or below
        d.text((pad_l, int(round(48 * sc))), hero_str, font=f_hero, fill=_scale_alpha(style["text_primary_rgba"], vis))
        if subtitle:
            hb = d.textbbox((pad_l, int(round(48 * sc))), hero_str, font=f_hero)
            sub_x = min(pad_r - int(180 * sc), hb[2] + int(round(18 * sc)))
            d.text((sub_x, int(round(72 * sc))), subtitle, font=f_sub, fill=_scale_alpha(style["text_muted_rgba"], vis))

        # Primary animated bar
        bar_y = int(round(126 * sc))
        bar_h = int(round(18 * sc))
        bar_w = max(40, pad_r - pad_l)
        d.rounded_rectangle([pad_l, bar_y, pad_r, bar_y + bar_h], radius=bar_h // 2, fill=_scale_alpha(style["neatline_rgba"], vis * 0.7))
        act_w = max(bar_h, int(round(bar_w * bar_fill * prog)))
        d.rounded_rectangle([pad_l, bar_y, pad_l + act_w, bar_y + bar_h], radius=bar_h // 2, fill=_scale_alpha(style["accent_primary_rgba"], vis))

        # Optional comparison reference bar (e.g., Pre-Mallorca vs Today)
        if has_compare:
            c_rat = max(0.05, min(1.0, float(compare_ratio)))
            cy = int(round(158 * sc))
            ch_b = int(round(12 * sc))
            d.rounded_rectangle([pad_l, cy, pad_r, cy + ch_b], radius=ch_b // 2, fill=_scale_alpha(style["neatline_rgba"], vis * 0.5))
            cw_b = max(ch_b, int(round(bar_w * c_rat * ease_out_cubic((t_s - 0.1) / count_dur_s))))
            d.rounded_rectangle([pad_l, cy, pad_l + cw_b, cy + ch_b], radius=ch_b // 2, fill=_scale_alpha(style["accent_secondary_rgba"], vis * 0.85))
            if compare_label:
                d.text((pad_l, int(round(178 * sc))), compare_label, font=f_sub, fill=_scale_alpha(style["text_muted_rgba"], vis))

        canvas.alpha_composite(card, (base_x + slide_x, base_y))
        return canvas

    return _encode_frames_prores4444(out_mov, (cw, ch), fps, total_frames, _frame)


# ---------------------------------------------------------------------------
# 3. Kinetic Broadcast Lower-Third (`animated_lower_third`)
# ---------------------------------------------------------------------------
def render_animated_lower_third_mov(
    ov: dict[str, Any],
    out_mov: Path,
    lang: str = "en",
    canvas_size: tuple[int, int] = (1920, 1080),
    fps: int = 30,
    studio_root: Path | None = None,
) -> Path:
    """Render a 30fps ProRes 4444 kinetic wipe lower-third (`V2` overlay)."""
    dur_s = max(1.6, float(ov.get("dur_s", 4.5)))
    total_frames = max(12, int(round(dur_s * fps)))
    style = load_style_preset(ov.get("style_preset"), studio_root=studio_root)

    title = strip_unicode_emojis((ov.get("title_ru") if lang == "ru" else None) or ov.get("title", ""))
    subtitle = strip_unicode_emojis((ov.get("subtitle_ru") if lang == "ru" else None) or ov.get("subtitle", ""))

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    sc = cw / 1920.0
    f_title = load_apple_font("card_title", int(round(30 * sc)), text=title)
    f_sub = load_apple_font("card_subtitle", int(round(21 * sc)), text=subtitle)

    dummy = ImageDraw.Draw(Image.new("RGBA", (16, 16)))
    tb = dummy.textbbox((0, 0), title, font=f_title)
    sb = dummy.textbbox((0, 0), subtitle, font=f_sub) if subtitle else (0, 0, 0, 0)
    text_w = max(tb[2] - tb[0], sb[2] - sb[0])
    card_w = min(cw - int(round(160 * sc)), max(int(round(420 * sc)), text_w + int(round(78 * sc))))
    card_h = int(round((118 if subtitle else 82) * sc))
    base_x, base_y = _resolve_box_xy(
        ov.get("position", "bottom_left"), card_w, card_h, cw, ch,
        margin_x=int(round(72 * sc)), margin_y=int(round(68 * sc)),
    )

    def _frame(f_idx: int) -> Image.Image:
        t_s = f_idx / float(fps)
        out_start = dur_s - 0.42
        if t_s <= out_start:
            bar_p = ease_out_cubic(t_s / 0.24)
            wipe_p = ease_out_expo((t_s - 0.10) / 0.42)
            t1_p = ease_out_cubic((t_s - 0.20) / 0.32)
            t2_p = ease_out_cubic((t_s - 0.28) / 0.34)
        else:
            rem = max(0.0, (dur_s - t_s) / 0.42)
            bar_p = ease_out_cubic(rem)
            wipe_p = ease_out_cubic(rem)
            t1_p = ease_out_cubic(max(0.0, (rem - 0.15) / 0.85))
            t2_p = t1_p

        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        if bar_p <= 0.01:
            return canvas

        card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)
        rad = int(round(style["corner_radius_px"] * sc))
        bw = max(1, int(round(style["border_width_px"] * sc)))
        ab_w = max(6, int(round(style["accent_bar_width_px"] * sc)))

        cur_w = max(ab_w + bw * 2, int(round(card_w * wipe_p)))
        if wipe_p > 0.04:
            d.rounded_rectangle(
                [0, 0, cur_w - 1, card_h - 1],
                radius=rad,
                fill=_scale_alpha(style["card_bg_rgba"], min(1.0, wipe_p * 1.2)),
                outline=_scale_alpha(style["border_rgba"], min(1.0, wipe_p * 1.2)),
                width=bw,
            )

        # Clip text inside revealed wipe rectangle
        txt_layer = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        dt = ImageDraw.Draw(txt_layer)
        pad_l = bw + ab_w + int(round(20 * sc))
        if t1_p > 0.01:
            off1 = int(round((1.0 - t1_p) * 18 * sc))
            dt.text((pad_l + off1, int(round(18 * sc))), title, font=f_title, fill=_scale_alpha(style["text_primary_rgba"], t1_p))
        if subtitle and t2_p > 0.01:
            off2 = int(round((1.0 - t2_p) * 18 * sc))
            dt.text((pad_l + off2, int(round(62 * sc))), subtitle, font=f_sub, fill=_scale_alpha(style["text_muted_rgba"], t2_p))

        if cur_w < card_w:
            mask = Image.new("L", (card_w, card_h), 0)
            ImageDraw.Draw(mask).rectangle([0, 0, max(0, cur_w - int(6 * sc)), card_h], fill=255)
            card.paste(txt_layer, (0, 0), mask)
        else:
            card.alpha_composite(txt_layer)

        # Expanding vertical accent bar on left
        bar_h = max(4, int(round((card_h - int(16 * sc)) * bar_p)))
        by0 = (card_h - bar_h) // 2
        d.rounded_rectangle(
            [bw, by0, bw + ab_w, by0 + bar_h],
            radius=max(2, ab_w // 2),
            fill=_scale_alpha(style["accent_primary_rgba"], bar_p),
        )

        canvas.alpha_composite(card, (base_x, base_y))
        return canvas

    return _encode_frames_prores4444(out_mov, (cw, ch), fps, total_frames, _frame)


# ---------------------------------------------------------------------------
# 4. Live Effort Power-Trace Card (`animated_power_trace`)
# ---------------------------------------------------------------------------
def _pt_time_s(p: dict[str, Any]) -> float:
    t = p.get("time")
    if hasattr(t, "timestamp"):
        return float(t.timestamp())
    try:
        return float(t)
    except (TypeError, ValueError):
        return 0.0


def _power_zone_color(w: float, ftp: float, alpha_mult: float = 1.0) -> tuple[int, int, int, int]:
    pct = w / max(1.0, ftp)
    if pct < 0.55:
        col = (120, 140, 168, 235)   # Z1 slate
    elif pct < 0.76:
        col = (45, 160, 110, 240)    # Z2 emerald
    elif pct < 0.91:
        col = (86, 190, 190, 240)    # Z3 teal
    elif pct < 1.06:
        col = (245, 190, 40, 245)    # Z4 amber
    elif pct < 1.21:
        col = (240, 120, 40, 248)    # Z5a orange
    else:
        col = (226, 52, 70, 252)     # Z5b+ crimson
    return _scale_alpha(col, alpha_mult)


def render_animated_power_trace_mov(
    ov: dict[str, Any],
    out_mov: Path,
    gpx_points: list[dict[str, Any]] | None = None,
    lang: str = "en",
    canvas_size: tuple[int, int] = (1920, 1080),
    fps: int = 30,
    studio_root: Path | None = None,
) -> Path:
    """Render a live effort card (`V2` overlay): big live watts + %FTP, full-lap power trace with a moving cursor.

    The full lap shape is always visible (unseen parts dimmed) while the cursor follows the footage on screen via
    `windows`: `[{"t0": overlay_s, "t1": overlay_s, "lap0": lap_s, "lap1": lap_s}, ...]` — so a 12s clip of an
    8:48 climb still shows *where in the effort* the viewer is. Replaces (never stacks with) other focal overlays.
    """
    pts_all = gpx_points or []
    s_idx = max(0, int(ov.get("start_idx", 0)))
    e_idx = min(len(pts_all) - 1, int(ov.get("end_idx", len(pts_all) - 1)))
    if e_idx - s_idx < 5:
        raise ValueError("animated_power_trace needs a GPX slice (`start_idx`/`end_idx`) of at least 6 points")
    sub = pts_all[s_idx : e_idx + 1]
    t0_abs = _pt_time_s(sub[0])
    xs = [max(0.0, _pt_time_s(p) - t0_abs) for p in sub]
    lap_total = max(10.0, xs[-1])
    raw_p = [float(p.get("pwr") or p.get("power") or 0.0) for p in sub]
    sm_p: list[float] = []
    for i in range(len(raw_p)):  # 5-point centered smoothing
        w = raw_p[max(0, i - 2) : i + 3]
        sm_p.append(sum(w) / len(w))
    elev = [float(p.get("ele_m", 0.0)) for p in sub]
    ftp = float(ov.get("ftp_w", 198.0))
    _sorted_p = sorted(sm_p)
    p95 = _sorted_p[min(len(_sorted_p) - 1, int(len(_sorted_p) * 0.97))]
    p_max = max(ftp * 1.75, p95 * 1.08)  # clip rare spikes so the everyday effort shape stays readable
    e_min, e_max = min(elev), max(elev)
    e_span = max(5.0, e_max - e_min)

    def _interp(series: list[float], x_s: float) -> float:
        if x_s <= xs[0]:
            return series[0]
        if x_s >= xs[-1]:
            return series[-1]
        lo, hi = 0, len(xs) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if xs[mid] <= x_s:
                lo = mid
            else:
                hi = mid
        span = max(1e-6, xs[hi] - xs[lo])
        fr = (x_s - xs[lo]) / span
        return series[lo] * (1.0 - fr) + series[hi] * fr

    dur_s = max(3.0, float(ov.get("dur_s", 12.0)))
    windows = ov.get("windows") or [{"t0": 0.0, "t1": dur_s, "lap0": 0.0, "lap1": min(lap_total, dur_s)}]
    windows = sorted(windows, key=lambda w: float(w["t0"]))

    def _target_lap_s(t_s: float) -> float:
        for w in windows:
            if float(w["t0"]) <= t_s <= float(w["t1"]):
                span = max(1e-6, float(w["t1"]) - float(w["t0"]))
                return float(w["lap0"]) + (t_s - float(w["t0"])) / span * (float(w["lap1"]) - float(w["lap0"]))
        prev = [w for w in windows if float(w["t1"]) < t_s]
        if prev:
            return float(prev[-1]["lap1"])
        return float(windows[0]["lap0"])

    def _seen_ranges(t_s: float) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for w in windows:
            if float(w["t0"]) <= t_s:
                span = float(w["lap1"]) - float(w["lap0"])
                frac = min(1.0, (t_s - float(w["t0"])) / max(1e-6, float(w["t1"]) - float(w["t0"])))
                out.append((float(w["lap0"]), float(w["lap0"]) + span * frac))
        return out

    style = load_style_preset(ov.get("style_preset") or "tdf_broadcast_dark", studio_root=studio_root)
    is_metric = lang.lower() != "en"
    title = strip_unicode_emojis(
        (ov.get("title_ru") if lang == "ru" else None) or ov.get("title") or ("УСИЛИЕ" if lang == "ru" else "EFFORT")
    )
    pill_txt = strip_unicode_emojis((ov.get("pill_ru") if lang == "ru" else None) or ov.get("pill") or "")

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    sc = cw / 1920.0
    card_w, card_h = int(round(560 * sc)), int(round(300 * sc))
    base_x, base_y = _resolve_box_xy(
        ov.get("position", "bottom_right"), card_w, card_h, cw, ch,
        margin_x=int(round(64 * sc)), margin_y=int(round(60 * sc)),
    )
    f_title = load_apple_font("card_title", int(round(21 * sc)), text=title)
    f_pill = load_apple_font("card_subtitle", int(round(16 * sc)), text=pill_txt or "0123456789:% FTP")
    f_big = load_apple_font("card_title", int(round(62 * sc)), text="0123456789 WВт")
    f_mid = load_apple_font("card_title", int(round(26 * sc)), text="0123456789% FTP")
    f_lbl = load_apple_font("card_subtitle", int(round(15 * sc)), text="0123456789:/ FTP ВремяTIME")
    total_frames = max(12, int(round(dur_s * fps)))
    in_s, out_s = 0.40, 0.40
    state = {"disp": _target_lap_s(0.0)}

    def _mmss(sec: float) -> str:
        s = int(round(max(0.0, sec)))
        return f"{s // 60}:{s % 60:02d}"

    def _frame(f_idx: int) -> Image.Image:
        t_s = f_idx / float(fps)
        if t_s < in_s:
            vis = ease_out_cubic(t_s / in_s)
        elif t_s > dur_s - out_s:
            vis = 1.0 - ease_in_cubic((t_s - (dur_s - out_s)) / out_s)
        else:
            vis = 1.0
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        if vis <= 0.01:
            return canvas
        tgt = _target_lap_s(t_s)
        state["disp"] += (tgt - state["disp"]) * 0.30  # smooth glide between cuts
        cur = max(0.0, min(lap_total, state["disp"]))
        cur_w = _interp(sm_p, cur)

        card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)
        rad = int(round(style["corner_radius_px"] * sc))
        bw = max(1, int(round(style["border_width_px"] * sc)))
        d.rounded_rectangle([0, 0, card_w - 1, card_h - 1], radius=rad,
                            fill=_scale_alpha(style["card_bg_rgba"], vis),
                            outline=_scale_alpha(style["border_rgba"], vis), width=bw)
        pad = int(round(22 * sc))
        d.text((pad, int(round(14 * sc))), title, font=f_title, fill=_scale_alpha(style["text_primary_rgba"], vis))
        if pill_txt:
            pb = d.textbbox((0, 0), pill_txt, font=f_pill)
            pw, ph = (pb[2] - pb[0]) + int(round(20 * sc)), int(round(26 * sc))
            px0 = card_w - pad - pw
            d.rounded_rectangle([px0, int(round(14 * sc)), px0 + pw, int(round(14 * sc)) + ph], radius=ph // 2,
                                fill=_scale_alpha(style["pill_bg_rgba"], vis))
            d.text((px0 + int(round(10 * sc)), int(round(17 * sc))), pill_txt, font=f_pill,
                   fill=_scale_alpha(style["pill_text_rgba"], vis))

        # Live watts + % FTP
        zcol = _power_zone_color(cur_w, ftp, vis)
        d.text((pad, int(round(50 * sc))), f"{int(round(cur_w))}", font=f_big, fill=zcol)
        wb = d.textbbox((pad, int(round(50 * sc))), f"{int(round(cur_w))}", font=f_big)
        d.text((wb[2] + int(round(8 * sc)), int(round(78 * sc))), "W" if not is_metric else "Вт", font=f_mid,
               fill=_scale_alpha(style["text_muted_rgba"], vis))
        pct_txt = f"{int(round(cur_w / ftp * 100))}% FTP"
        pcb = d.textbbox((0, 0), pct_txt, font=f_mid)
        d.text((card_w - pad - (pcb[2] - pcb[0]), int(round(78 * sc))), pct_txt, font=f_mid, fill=zcol)

        # Plot
        gx0, gx1 = pad, card_w - pad
        gy0, gy1 = int(round(124 * sc)), int(round(248 * sc))
        gw, gh = gx1 - gx0, gy1 - gy0

        def X(sec: float) -> int:
            return gx0 + int(round(sec / lap_total * gw))

        def Yp(w: float) -> int:
            return gy1 - int(round(min(1.0, max(0.0, w) / p_max) * gh))

        # elevation silhouette
        sil = []
        n = 90
        for i in range(n + 1):
            sec = lap_total * i / n
            e = (_interp(elev, sec) - e_min) / e_span
            sil.append((X(sec), gy1 - int(round((0.10 + 0.55 * e) * gh))))
        d.polygon([(gx0, gy1)] + sil + [(gx1, gy1)], fill=_scale_alpha(style["neatline_rgba"], vis * 0.55))
        # FTP dashed line
        y_ftp = Yp(ftp)
        for x in range(gx0, gx1, int(round(14 * sc))):
            d.line([(x, y_ftp), (x + int(round(7 * sc)), y_ftp)], fill=_scale_alpha(style["text_muted_rgba"], vis * 0.8),
                   width=max(1, int(round(2 * sc))))
        d.text((gx0 + int(round(2 * sc)), y_ftp - int(round(19 * sc))), "FTP", font=f_lbl,
               fill=_scale_alpha(style["text_muted_rgba"], vis))
        d.line([(gx0, gy1), (gx1, gy1)], fill=_scale_alpha(style["neatline_rgba"], vis), width=max(1, int(round(2 * sc))))

        seen = _seen_ranges(t_s)
        steps = max(60, gw // max(1, int(round(3 * sc))))
        prev_xy = None
        for i in range(steps + 1):
            sec = lap_total * i / steps
            w_v = _interp(sm_p, sec)
            xy = (X(sec), Yp(w_v))
            if prev_xy is not None:
                is_seen = any(a - 0.5 <= sec <= b + 0.5 for a, b in seen)
                col = _power_zone_color(w_v, ftp, vis) if is_seen else _scale_alpha((176, 186, 198, 120), vis)
                if is_seen:
                    d.polygon([(prev_xy[0], gy1), prev_xy, xy, (xy[0], gy1)], fill=_power_zone_color(w_v, ftp, vis * 0.22))
                d.line([prev_xy, xy], fill=col, width=max(2, int(round((5 if is_seen else 3) * sc))))
            prev_xy = xy

        # cursor + dot
        cx = X(cur)
        d.line([(cx, gy0 - int(round(6 * sc))), (cx, gy1)], fill=_scale_alpha((255, 255, 255, 255), vis * 0.85),
               width=max(1, int(round(2 * sc))))
        cy = Yp(cur_w)
        r_o, r_i = int(round(11 * sc)), int(round(6 * sc))
        d.ellipse([cx - r_o, cy - r_o, cx + r_o, cy + r_o], fill=_scale_alpha(zcol, vis * 0.35))
        d.ellipse([cx - r_i, cy - r_i, cx + r_i, cy + r_i], fill=_scale_alpha((255, 255, 255, 255), vis),
                  outline=zcol, width=max(2, int(round(3 * sc))))

        d.text((pad, int(round(258 * sc))), ("ВРЕМЯ " if is_metric else "TIME ") + f"{_mmss(cur)} / {_mmss(lap_total)}",
               font=f_lbl, fill=_scale_alpha(style["text_muted_rgba"], vis))
        canvas.alpha_composite(card, (base_x, base_y))
        return canvas

    return _encode_frames_prores4444(out_mov, (cw, ch), fps, total_frames, _frame)


# ---------------------------------------------------------------------------
# 5. Scrolling Climb Card (`animated_climb_scroll`) — head-unit style, fixed cursor + scrolling profile
# ---------------------------------------------------------------------------
def render_animated_climb_scroll_mov(
    ov: dict[str, Any],
    out_mov: Path,
    gpx_points: list[dict[str, Any]] | None = None,
    lang: str = "en",
    canvas_size: tuple[int, int] = (1920, 1080),
    fps: int = 30,
    studio_root: Path | None = None,
) -> Path:
    """Compact bike-computer card: ELEVATION / WATTS / DISTANCE-TO-GO + a grade-colored profile that scrolls under a fixed cursor.

    `windows` maps overlay time -> lap/climb seconds (see `animated_power_trace`) so the card tracks the cut footage.
    Optional `window_m` (default 900) is the visible profile length; `cursor_frac` (default 0.28) is the fixed cursor x.
    """
    pts_all = gpx_points or []
    s_idx = max(0, int(ov.get("start_idx", 0)))
    e_idx = min(len(pts_all) - 1, int(ov.get("end_idx", len(pts_all) - 1)))
    if e_idx - s_idx < 20:
        raise ValueError("animated_climb_scroll needs a GPX slice (`start_idx`/`end_idx`) of at least 20 points")
    sub = pts_all[s_idx : e_idx + 1]
    t0_abs = _pt_time_s(sub[0])
    xs = [max(0.0, _pt_time_s(p) - t0_abs) for p in sub]
    lap_total = max(10.0, xs[-1])
    dist = [float(p.get("_tot_m", float(p.get("dist_km", 0.0)) * 1000.0)) for p in sub]
    d_base = dist[0]
    dist = [x - d_base for x in dist]
    climb_len = max(50.0, dist[-1])
    ele_m = [float(p.get("ele", p.get("ele_m", 0.0))) for p in sub]
    # light smoothing of barometric elevation
    ele_sm = []
    for i in range(len(ele_m)):
        w = ele_m[max(0, i - 9) : i + 10]
        ele_sm.append(sum(w) / len(w))
    raw_p = [float(p.get("pwr") or p.get("power") or 0.0) for p in sub]
    pwr = []
    for i in range(len(raw_p)):
        w = raw_p[max(0, i - 1) : i + 2]
        pwr.append(sum(w) / len(w))
    ftp = float(ov.get("ftp_w", 198.0))
    window_m = float(ov.get("window_m", 900.0))
    cursor_frac = float(ov.get("cursor_frac", 0.28))

    def _interp(series: list[float], x_s: float) -> float:
        if x_s <= xs[0]:
            return series[0]
        if x_s >= xs[-1]:
            return series[-1]
        lo, hi = 0, len(xs) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if xs[mid] <= x_s:
                lo = mid
            else:
                hi = mid
        fr = (x_s - xs[lo]) / max(1e-6, xs[hi] - xs[lo])
        return series[lo] * (1.0 - fr) + series[hi] * fr

    def _ele_at_dist(dm: float) -> float:
        dm = max(0.0, min(climb_len, dm))
        lo, hi = 0, len(dist) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if dist[mid] <= dm:
                lo = mid
            else:
                hi = mid
        fr = (dm - dist[lo]) / max(1e-6, dist[hi] - dist[lo])
        return ele_sm[lo] * (1.0 - fr) + ele_sm[hi] * fr

    e_min, e_max = min(ele_sm), max(ele_sm)
    e_span = max(8.0, e_max - e_min)

    dur_s = max(3.0, float(ov.get("dur_s", 12.0)))
    windows = ov.get("windows") or [{"t0": 0.0, "t1": dur_s, "lap0": 0.0, "lap1": min(lap_total, dur_s)}]
    windows = sorted(windows, key=lambda w: float(w["t0"]))

    def _target_lap_s(t_s: float) -> float:
        for w in windows:
            if float(w["t0"]) <= t_s <= float(w["t1"]):
                span = max(1e-6, float(w["t1"]) - float(w["t0"]))
                return float(w["lap0"]) + (t_s - float(w["t0"])) / span * (float(w["lap1"]) - float(w["lap0"]))
        prev = [w for w in windows if float(w["t1"]) < t_s]
        return float(prev[-1]["lap1"]) if prev else float(windows[0]["lap0"])

    style = load_style_preset(ov.get("style_preset") or "tdf_broadcast_dark", studio_root=studio_root)
    is_metric = lang.lower() != "en"
    title = strip_unicode_emojis(
        (ov.get("title_ru") if lang == "ru" else None) or ov.get("title") or ("ПОДЪЁМ" if lang == "ru" else "CLIMB")
    )
    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    sc = cw / 1920.0
    # Head-unit shaped card (landscape bike computer: slim graphite bezel, buttons on the BOTTOM edge only,
    # so the whole screen face is data). Same numbers as the standard telemetry HUD + a rolling profile.
    card_w, card_h = int(round(520 * sc)), int(round(300 * sc))
    base_x, base_y = _resolve_box_xy(
        ov.get("position", "top_left"), card_w, card_h, cw, ch,
        margin_x=int(round(float(ov.get("margin_x", 56)) * sc)), margin_y=int(round(float(ov.get("margin_y", 44)) * sc)),
    )
    spd_all = [float(p.get("spd_mph") or 0.0) for p in sub]
    hr_all = [float(p.get("hr") or 0.0) for p in sub]
    spd_sm = [sum(spd_all[max(0, i - 1): i + 2]) / len(spd_all[max(0, i - 1): i + 2]) for i in range(len(spd_all))]
    f_title = load_apple_font("card_title", int(round(15 * sc)), text=title)
    f_lbl = load_apple_font("card_subtitle", int(round(13 * sc)), text="SPEED POWER HR GRADE ELEV TO GO СКОРОСТЬ МОЩНОСТЬ ПУЛЬС УКЛОН ВЫСОТА ОСТАЛОСЬ")
    f_num = load_apple_font("card_title", int(round(46 * sc)), text="0123456789.-+%")
    f_unit = load_apple_font("card_subtitle", int(round(13 * sc)), text="mphkm/hWbpmftмвтуд%")
    f_bub = load_apple_font("card_title", int(round(17 * sc)), text="0123456789.-+%ftм ")
    f_go = load_apple_font("card_subtitle", int(round(14 * sc)), text="0123456789. migkmкм TOGOОСТАЛОСЬ")

    def _slope_col(g: float, a: float) -> tuple[int, int, int, int]:
        if g >= 0:
            return _grade_color(g, a)
        m = abs(g)
        base = (84, 152, 208, 240) if m < 4 else ((58, 120, 200, 245) if m < 8 else (46, 92, 184, 250))
        return _scale_alpha(base, a)

    total_frames = max(12, int(round(dur_s * fps)))
    in_s, out_s = 0.40, 0.40
    state = {"disp": _target_lap_s(0.0)}

    def _frame(f_idx: int) -> Image.Image:
        t_s = f_idx / float(fps)
        if t_s < in_s:
            vis = ease_out_cubic(t_s / in_s)
        elif t_s > dur_s - out_s:
            vis = 1.0 - ease_in_cubic((t_s - (dur_s - out_s)) / out_s)
        else:
            vis = 1.0
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        if vis <= 0.01:
            return canvas
        state["disp"] += (_target_lap_s(t_s) - state["disp"]) * 0.30
        cur_s = max(0.0, min(lap_total, state["disp"]))
        cur_d = _interp(dist, cur_s)
        cur_ele = _interp(ele_sm, cur_s)
        cur_w = _interp(pwr, cur_s)
        cur_v = _interp(spd_sm, cur_s)
        cur_hr = _interp(hr_all, cur_s)
        a_d, b_d = max(0.0, cur_d - 90.0), min(climb_len, cur_d + 90.0)
        cur_gr = ((_ele_at_dist(b_d) - _ele_at_dist(a_d)) / max(1.0, b_d - a_d)) * 100.0
        cur_gr = max(-25.0, min(30.0, cur_gr))
        to_go_m = max(0.0, climb_len - cur_d)

        card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)
        S = lambda v: int(round(v * sc))  # noqa: E731
        # --- device body (graphite bezel, hairline rim light) ---
        d.rounded_rectangle([0, 0, card_w - 1, card_h - 1], radius=S(34), fill=_scale_alpha((30, 32, 37, 252), vis),
                            outline=_scale_alpha((104, 110, 120, 230), vis), width=max(1, S(2)))
        d.rounded_rectangle([S(3), S(3), card_w - 1 - S(3), card_h - 1 - S(3)], radius=S(31), outline=_scale_alpha((12, 13, 16, 255), vis), width=max(1, S(2)))
        # buttons live on the bottom edge only (as on the real unit) - three tiny nubs in the lower bezel
        for bx in (card_w // 2 - S(92), card_w // 2 - S(18), card_w // 2 + S(56)):
            d.rounded_rectangle([bx, card_h - S(17), bx + S(36), card_h - S(10)], radius=S(3), fill=_scale_alpha((74, 79, 88, 255), vis))
        # --- screen ---
        sx0, sy0, sx1, sy1 = S(13), S(13), card_w - S(13), card_h - S(26)
        d.rounded_rectangle([sx0, sy0, sx1, sy1], radius=S(20), fill=_scale_alpha((9, 11, 15, 255), vis))
        pad = S(18)
        d.text((sx0 + pad, sy0 + S(8)), title, font=f_title, fill=_scale_alpha((176, 186, 200, 255), vis))
        # --- four data fields (identical to the standard HUD) ---
        zcol = _power_zone_color(cur_w, ftp, vis)
        white = _scale_alpha((246, 247, 250, 255), vis)
        muted = _scale_alpha((140, 150, 165, 255), vis)
        if is_metric:
            v_txt, v_unit, labels = f"{cur_v * 1.609344:.1f}", "км/ч", ("СКОРОСТЬ", "МОЩНОСТЬ", "ПУЛЬС", "УКЛОН")
            ele_txt, ele_unit = f"{cur_ele:.0f} м", "м"
            go_txt = f"{to_go_m / 1000.0:.2f} км"
            go_lbl = "ОСТАЛОСЬ"
        else:
            v_txt, v_unit, labels = f"{cur_v:.1f}", "mph", ("SPEED", "POWER", "HEART RATE", "GRADE")
            ele_txt, ele_unit = f"{cur_ele * 3.28084:.0f} ft", "ft"
            go_txt = f"{to_go_m / 1609.344:.2f} mi"
            go_lbl = "TO GO"
        fields = [
            (labels[0], v_txt, v_unit, white),
            (labels[1], f"{cur_w:.0f}", "W" if not is_metric else "Вт", zcol),
            (labels[2], f"{cur_hr:.0f}", "bpm" if not is_metric else "уд/м", _scale_alpha((255, 120, 120, 255), vis)),
            (labels[3], f"{cur_gr:+.1f}", "%", _slope_col(cur_gr, vis) if abs(cur_gr) >= 0.0 else white),
        ]
        fx0 = sx0 + pad
        col_w = (sx1 - sx0 - 2 * pad) // 4
        for i, (lab, val, unit, colr) in enumerate(fields):
            x = fx0 + i * col_w
            d.text((x, sy0 + S(34)), lab, font=f_lbl, fill=muted)
            d.text((x, sy0 + S(50)), val, font=f_num, fill=white if i == 0 else colr)
            vb = d.textbbox((x, sy0 + S(50)), val, font=f_num)
            d.text((x, vb[3] + S(2)), unit, font=f_unit, fill=muted)
        # --- rolling profile, fixed cursor ---
        gx0, gx1 = sx0 + pad, sx1 - pad
        gy0, gy1 = sy0 + S(146), sy1 - S(14)
        gw, gh = gx1 - gx0, gy1 - gy0
        cx = gx0 + int(round(cursor_frac * gw))
        win_a = cur_d - cursor_frac * window_m
        step = max(2, S(4))
        for px in range(gx0, gx1, step):
            dm = win_a + (px - gx0) / gw * window_m
            if dm < 0.0 or dm > climb_len:
                continue
            e = (_ele_at_dist(dm) - e_min) / e_span
            top = gy1 - int(round((0.16 + 0.70 * e) * gh))
            g_a, g_b = max(0.0, dm - 100.0), min(climb_len, dm + 100.0)
            gr = ((_ele_at_dist(g_b) - _ele_at_dist(g_a)) / max(1.0, g_b - g_a)) * 100.0
            behind = px <= cx
            d.rectangle([px, top, px + step, gy1], fill=_slope_col(gr, vis * (0.95 if behind else 0.50)))
        win_b = win_a + window_m
        for mark_d in (0.0, climb_len):
            if win_a <= mark_d <= win_b:
                mx = gx0 + int(round((mark_d - win_a) / window_m * gw))
                d.line([(mx, gy0), (mx, gy1)], fill=_scale_alpha((255, 255, 255, 200), vis * 0.7), width=max(1, S(2)))
        d.line([(cx, gy0 - S(2)), (cx, gy1)], fill=_scale_alpha((255, 255, 255, 255), vis), width=max(2, S(3)))
        # elevation bubble rides the cursor; distance-to-go sits at the strip's right edge
        bb = d.textbbox((0, 0), ele_txt, font=f_bub)
        bw_, bh_ = (bb[2] - bb[0]) + S(16), S(26)
        bx0 = max(gx0, min(gx1 - bw_, cx - bw_ // 2))
        d.rounded_rectangle([bx0, gy0 - bh_ + S(2), bx0 + bw_, gy0 + S(2)], radius=bh_ // 2, fill=_scale_alpha((245, 247, 250, 255), vis))
        d.text((bx0 + S(8), gy0 - bh_ + S(4)), ele_txt, font=f_bub, fill=_scale_alpha((18, 20, 26, 255), vis))
        gb = d.textbbox((0, 0), go_txt, font=f_go)
        d.text((gx1 - (gb[2] - gb[0]), gy0 - S(24)), go_txt, font=f_go, fill=white)
        lb = d.textbbox((0, 0), go_lbl, font=f_lbl)
        d.text((gx1 - (gb[2] - gb[0]) - (lb[2] - lb[0]) - S(8), gy0 - S(22)), go_lbl, font=f_lbl, fill=muted)
        canvas.alpha_composite(card, (base_x, base_y))
        return canvas

    return _encode_frames_prores4444(out_mov, (cw, ch), fps, total_frames, _frame)
