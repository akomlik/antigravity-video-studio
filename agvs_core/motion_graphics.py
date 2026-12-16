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
