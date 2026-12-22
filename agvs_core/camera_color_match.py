"""3-Camera `.cube` Color-Match LUTs & Native FilmCraft v0.21.1+ Effect Presets for AGVS.

Harmonizes Alexander's 3-camera cycling & documentary rig to a unified 10-bit BT.709 hero look:
1. `DJI Osmo Action 5 Pro` (`DJI_*.MP4` — 10-bit BT.709 reference hero camera: gentle micro-contrast S-curve)
2. `BleeqUP Rover` (`VIDEO_*.MP4` / `IMG_17*.jpg` — AI glasses camera: warms cool shadows, tames clipped sky highlights, restores midtone punch to match DJI Action 5 Pro)
3. `iPhone 15 Pro` (`IMG_*.MOV` / `A001_*.MOV` — off-bike/portrait/night camera: softens Apple Smart-HDR highlight edge & aligns skin/warmth with DJI Action 5 Pro)
4. `Warm Vintage Flashback` (historical archival flashbacks: subtle warm parchment nostalgia grade)

Embeds `.cube` LUT text directly into `project['luts']` inside `.fcproj` (`schema_version: 19`) so
projects remain 100% portable across drives and machines with zero missing-LUT errors, and installs
a native FilmCraft Effect Preset pack (`"format": "filmcraft.effect-presets", "version": 1`) into both
`03_Style_Presets/` and `~/Library/Application Support/FilmCraft/Effect Presets/`.
"""

from __future__ import annotations

import json
import math
import re
import statistics
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image

from agvs_core.config import find_binary, get_studio_root

TICKS_PER_SEC = 254016000000

CAMERA_PROFILES: dict[str, dict[str, Any]] = {
    "dji_action5_10bit": {
        "lut_id": "lut_agvs_dji_hero",
        "lut_filename": "AGVS_DJI_Action5Pro_10bit_Hero.cube",
        "preset_name": "AGVS 1 · DJI Action 5 Pro (10-bit Hero Reference)",
        "description": "100% Metal-GPU filmic micro-contrast S-curve & true desert/Mediterranean sky fidelity for DJI Osmo Action 5 Pro 10-bit BT.709.",
        "exposure": 0.0,
        "temperature": 1.5,
        "tint": 0.0,
        "contrast": 9.0,
        "highlights": -6.0,
        "whites": -1.0,
        "shadows": 3.0,
        "blacks": -1.0,
        "vibrance": 5.0,
        "saturation": 101.0,
        "look_intensity": 65.0,
        "cube_params": {
            "r_gain": 1.006,
            "g_gain": 1.000,
            "b_gain": 0.994,
            "contrast": 1.035,
            "shoulder": 0.025,
            "sat": 1.015,
        },
    },
    "bleequp_rover": {
        "lut_id": "lut_agvs_rover_match",
        "lut_filename": "AGVS_BleeqUP_Rover_to_DJI.cube",
        "preset_name": "AGVS 2 · BleeqUP Rover -> DJI Action 5 (-0.3EV Match)",
        "description": "100% Metal-GPU equalization of 0.0EV BleeqUP Rover glasses clips & stills (VIDEO_*.MP4 / IMG_17*.JPG) to -0.3EV DJI Action 5 Pro 10-bit BT.709.",
        "exposure": -0.22,
        "temperature": 3.5,
        "tint": -1.0,
        "contrast": 18.0,
        "highlights": -34.0,
        "whites": -12.0,
        "shadows": -2.0,
        "blacks": -10.0,
        "vibrance": 13.0,
        "saturation": 106.5,
        "look_intensity": 78.0,
        "cube_params": {
            "r_gain": 1.004,
            "g_gain": 0.992,
            "b_gain": 0.978,
            "black_toe": 0.016,
            "contrast": 1.065,
            "shoulder": 0.095,
            "sat": 1.055,
        },
    },
    "iphone_15_pro": {
        "lut_id": "lut_agvs_iphone_match",
        "lut_filename": "AGVS_iPhone15Pro_to_DJI.cube",
        "preset_name": "AGVS 3 · iPhone 15 Pro Video -> DJI Action 5 Match",
        "description": "100% Metal-GPU harmonization of -0.3EV iPhone 15 Pro video (IMG_*.MOV / A001_*.MOV) Smart-HDR highlights & warmth with DJI Action 5 Pro.",
        "exposure": -0.07,
        "temperature": -2.5,
        "tint": 1.0,
        "contrast": 8.0,
        "highlights": -14.0,
        "whites": -6.0,
        "shadows": 1.0,
        "blacks": -3.0,
        "vibrance": 3.0,
        "saturation": 98.0,
        "look_intensity": 70.0,
        "cube_params": {
            "r_gain": 0.990,
            "g_gain": 0.996,
            "b_gain": 1.004,
            "contrast": 1.028,
            "shoulder": 0.045,
            "sat": 0.990,
        },
    },
    "iphone_15_pro_still": {
        "lut_id": "lut_agvs_iphone_still_match",
        "lut_filename": "AGVS_iPhone15Pro_Still_to_DJI.cube",
        "preset_name": "AGVS 4 · iPhone 15 Pro Still -> -0.3EV Video Match",
        "description": "100% Metal-GPU equalization of un-preset Smart-HDR iPhone stills (IMG_*.HEIC -> .jpg) to the -0.3EV video baseline while keeping helmet-shaded faces open.",
        "exposure": -0.20,
        "temperature": -1.5,
        "tint": 0.5,
        "contrast": 8.0,
        "highlights": -35.0,
        "whites": -14.0,
        "shadows": 9.0,
        "blacks": -5.0,
        "vibrance": -1.0,
        "saturation": 96.0,
        "look_intensity": 75.0,
        "cube_params": {
            "r_gain": 0.982,
            "g_gain": 0.986,
            "b_gain": 0.992,
            "black_toe": 0.006,
            "contrast": 1.032,
            "shoulder": 0.080,
            "sat": 0.975,
        },
    },
    "vintage_flashback": {
        "lut_id": "lut_agvs_vintage_flashback",
        "lut_filename": "AGVS_Warm_Vintage_Flashback.cube",
        "preset_name": "AGVS 5 · Warm Vintage Archival Flashback",
        "description": "100% Metal-GPU warm Mediterranean nostalgic grade with lifted parchment blacks & soft vignette for historical flashbacks.",
        "exposure": -0.05,
        "temperature": 16.0,
        "tint": 2.0,
        "contrast": 11.0,
        "highlights": -14.0,
        "whites": -5.0,
        "shadows": 6.0,
        "faded_film": 12.0,
        "vibrance": -5.0,
        "saturation": 89.0,
        "vignette_on": True,
        "vignette_amount": -1.1,
        "look_intensity": 85.0,
        "cube_params": {
            "r_gain": 1.045,
            "g_gain": 1.010,
            "b_gain": 0.940,
            "contrast": 1.040,
            "shoulder": 0.060,
            "sat": 0.930,
            "black_lift": 0.018,
        },
    },
}

_SKIP_PREFIXES = (
    "bookend_",
    "badge_",
    "sub_",
    "hud_",
    "map_",
    "strava_",
    "card_",
    "fb_",
    "yt_",
)


def detect_camera_color_profile(
    source_name: str,
    cut: dict[str, Any] | None = None,
    is_still: bool = False,
) -> str | None:
    """Detect which AGVS camera profile applies to a V1 clip (`None` skips grading)."""
    if cut and cut.get("color_profile") is False:
        return None
    if cut and isinstance(cut.get("color_profile"), str):
        explicit = cut["color_profile"].strip().lower()
        if explicit in ("off", "none", "skip"):
            return None
        if explicit in CAMERA_PROFILES:
            return explicit

    base = Path(str(source_name or "")).name
    low = base.lower()
    if not base or low.startswith(_SKIP_PREFIXES):
        return None

    if cut and (
        str(cut.get("flashback_grade", "")).strip().lower() == "vintage"
        or (cut.get("is_flashback") is True and (is_still or cut.get("is_archival") is True))
    ):
        return "vintage_flashback"

    raw_str = str(source_name or "").replace("\\", "/").lower()
    if is_still:
        # Leave human-graded Lightroom Classic exports (`lr_curated/`, legacy `LR_Published_4K`),
        # archival pulls (`Archival_Pulls`, `archival/`), and UI/telemetry screenshots untouched
        # unless explicitly requested via `color_profile` / `is_flashback` (never double-grade LR edits!).
        if (
            "lr_curated/" in raw_str
            or raw_str.startswith("lr_curated")
            or "lr_published_4k" in raw_str
            or "archival_pulls" in raw_str
            or "/archival/" in raw_str
            or (cut and cut.get("is_archival"))
        ):
            return None
        if re.match(r"^(?:img|video)_1\d{11,13}\.(?:jpg|jpeg|png)$", low):
            return "bleequp_rover"
        if re.match(r"^img_e?\d{4,5}\.(?:jpg|jpeg|heic)$", low):
            return "iphone_15_pro_still"
        return None

    if re.match(r"^dji_\d+", low):
        return "dji_action5_10bit"
    if re.match(r"^video_\d+", low) or "rover" in low or "bleequp" in low:
        return "bleequp_rover"
    if re.match(r"^(img_\d+|a\d{3}_\d+)", low) and low.endswith((".mov", ".mp4", ".m4v")):
        return "iphone_15_pro"
    if low.startswith("dual_cam_"):
        return "dji_action5_10bit"
    return None


def _eval_filmic_channel(
    x: float,
    gain: float,
    contrast: float,
    shoulder: float,
    black_lift: float = 0.0,
    black_toe: float = 0.0,
) -> float:
    v = max(0.0, min(1.0, x))
    if black_toe > 0.0:
        v = max(0.0, (v - black_toe) / max(1e-6, 1.0 - black_toe))
    v = max(0.0, min(1.0, v * gain))
    # Gentle S-curve pivoted at 0.50 mid-grey
    if v <= 0.0:
        c = 0.0
    elif v >= 1.0:
        c = 1.0
    else:
        centered = v - 0.5
        c = 0.5 + centered * contrast / (1.0 + abs(centered) * (contrast - 1.0) * 1.6)
    # Highlight shoulder roll-off above 0.68
    if c > 0.68 and shoulder > 0.0:
        t = (c - 0.68) / 0.32
        c = c - shoulder * (t * t) * 0.42
    if black_lift > 0.0:
        c = black_lift + c * (1.0 - black_lift)
    return max(0.0, min(1.0, c))


def generate_cube_lut_text(title: str, cube_params: dict[str, Any], size: int = 17) -> str:
    """Generate a deterministic standard `LUT_3D_SIZE 17` `.cube` file string (R fastest, then G, then B)."""
    rg = float(cube_params.get("r_gain", 1.0))
    gg = float(cube_params.get("g_gain", 1.0))
    bg = float(cube_params.get("b_gain", 1.0))
    con = float(cube_params.get("contrast", 1.0))
    sh = float(cube_params.get("shoulder", 0.0))
    sat = float(cube_params.get("sat", 1.0))
    bl = float(cube_params.get("black_lift", 0.0))
    bt = float(cube_params.get("black_toe", 0.0))

    lines = [
        f'TITLE "{title}"',
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        f"LUT_3D_SIZE {size}",
    ]
    denom = float(max(1, size - 1))
    for bi in range(size):
        b_in = bi / denom
        for gi in range(size):
            g_in = gi / denom
            for ri in range(size):
                r_in = ri / denom
                in_luma = 0.2126 * r_in + 0.7152 * g_in + 0.0722 * b_in
                # Smoothly taper per-channel WB gains to neutral 1.0 above luma 0.78 so clipped 8-bit skies never tint cyan/yellow
                hi_t = max(0.0, min(1.0, (in_luma - 0.78) / 0.20))
                eff_rg = rg * (1.0 - hi_t) + 1.0 * hi_t
                eff_gg = gg * (1.0 - hi_t) + 1.0 * hi_t
                eff_bg = bg * (1.0 - hi_t) + 1.0 * hi_t
                r_c = _eval_filmic_channel(r_in, eff_rg, con, sh, bl, bt)
                g_c = _eval_filmic_channel(g_in, eff_gg, con, sh, bl, bt)
                b_c = _eval_filmic_channel(b_in, eff_bg, con, sh, bl, bt)
                # Rec.709 luma-preserving saturation adjustment
                luma = 0.2126 * r_c + 0.7152 * g_c + 0.0722 * b_c
                r_out = max(0.0, min(1.0, luma + (r_c - luma) * sat))
                g_out = max(0.0, min(1.0, luma + (g_c - luma) * sat))
                b_out = max(0.0, min(1.0, luma + (b_c - luma) * sat))
                lines.append(f"{r_out:.6f} {g_out:.6f} {b_out:.6f}")
    return "\n".join(lines) + "\n"


def ensure_agvs_camera_luts(studio_root: Path | None = None) -> dict[str, Path]:
    """Ensure all 4 calibrated `.cube` 3D LUTs exist under `03_Style_Presets/camera_luts/`."""
    root = studio_root or get_studio_root()
    lut_dir = root / "03_Style_Presets" / "camera_luts"
    lut_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for prof_key, cfg in CAMERA_PROFILES.items():
        p = lut_dir / cfg["lut_filename"]
        cube_txt = generate_cube_lut_text(cfg["preset_name"], cfg["cube_params"], size=17)
        if not p.exists() or p.read_text(encoding="utf-8") != cube_txt:
            p.write_text(cube_txt, encoding="utf-8")
        paths[prof_key] = p
    return paths


def build_project_lut_entry(profile_key: str, studio_root: Path | None = None) -> dict[str, Any]:
    """Build a portable `project['luts']` entry with relative `source_path` and inline `.cube` text."""
    if profile_key not in CAMERA_PROFILES:
        raise KeyError(f"Unknown camera color profile: {profile_key!r}")
    root = studio_root or get_studio_root()
    cfg = CAMERA_PROFILES[profile_key]
    lut_paths = ensure_agvs_camera_luts(studio_root=root)
    lut_p = lut_paths[profile_key]
    rel_src = f"03_Style_Presets/camera_luts/{cfg['lut_filename']}"
    return {
        "id": cfg["lut_id"],
        "name": Path(cfg["lut_filename"]).stem,
        "source_path": rel_src,
        "format": "cube",
        "text": lut_p.read_text(encoding="utf-8"),
    }


def _measure_rgb24_luma_sat(rgb_bytes: bytes, w: int, h: int, flip_180: bool = False) -> tuple[float, float]:
    """Compute glare-resistant foreground-weighted Rec.709 luma (0..1) and midtone chroma saturation (0..1)."""
    if len(rgb_bytes) < w * h * 3:
        return 0.43, 0.30
    fg_lumas: list[float] = []
    all_lumas: list[float] = []
    mid_sats: list[float] = []
    fg_y_start = int(h * 0.32)
    idx = 0
    for row in range(h):
        eff_row = (h - 1 - row) if flip_180 else row
        for _col in range(w):
            r = rgb_bytes[idx] / 255.0
            g = rgb_bytes[idx + 1] / 255.0
            b = rgb_bytes[idx + 2] / 255.0
            idx += 3
            y = 0.2126 * r + 0.7152 * g + 0.0722 * b
            if 0.025 <= y <= 0.93:
                all_lumas.append(y)
                if eff_row >= fg_y_start:
                    fg_lumas.append(y)
            if 0.10 <= y <= 0.86:
                cmax = max(r, g, b)
                cmin = min(r, g, b)
                if cmax > 0.05:
                    mid_sats.append((cmax - cmin) / cmax)
    mean_all = (sum(all_lumas) / len(all_lumas)) if all_lumas else 0.43
    mean_fg = (sum(fg_lumas) / len(fg_lumas)) if fg_lumas else mean_all
    scene_luma = 0.65 * mean_fg + 0.35 * mean_all
    scene_sat = (sum(mid_sats) / len(mid_sats)) if mid_sats else 0.30
    return round(scene_luma, 4), round(scene_sat, 4)


def compute_per_cut_scene_equalization(
    cuts_spec: list[dict[str, Any]],
    cuts_resolved_paths: dict[int, Path],
    cuts_src_in_override: dict[int, float] | None = None,
    cache_file: Path | None = None,
    enabled: bool = True,
) -> dict[int, dict[str, float]]:
    """Measure per-cut foreground/midtone luminance & saturation and return Metal-GPU `lumetri` equalization trims.

    Equalizes backlit, shaded, or overcast cuts (e.g. riding toward low afternoon sun where camera auto-exposure
    underexposes the road/subject) to the sequence's median exposure and color richness, while preserving highlight
    headroom and executing 100% inside FilmCraft's single-pass WGSL `lumetri` shader.
    """
    if not enabled or not cuts_spec:
        return {}

    cache: dict[str, dict[str, float]] = {}
    if cache_file and cache_file.exists():
        try:
            loaded = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache = loaded
        except Exception:
            cache = {}

    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    sw, sh = 160, 90
    cut_stats: dict[int, tuple[str, float, float]] = {}
    cache_dirty = False

    for cut in cuts_spec:
        cnum = int(cut["cut_num"])
        p = cuts_resolved_paths.get(cnum)
        is_still = bool(cut.get("is_still", False))
        src_name = p.name if p else str(cut.get("source", ""))
        prof = detect_camera_color_profile(src_name, cut=cut, is_still=is_still)
        if not prof or not p or not p.exists():
            continue

        src_in = (cuts_src_in_override or {}).get(cnum, float(cut.get("src_in", 0.0) or 0.0))
        dur = float(cut.get("dur", 4.0) or 4.0)
        rot_deg = float(cut.get("rotation_deg", 0.0) or 0.0) % 360.0
        flip_180 = abs(rot_deg - 180.0) < 15.0
        sample_t = 0.0 if is_still else round(max(0.0, src_in + min(dur * 0.45, max(0.2, dur - 0.2))), 2)
        try:
            mtime_ns = p.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        ckey = f"{p.name}:{mtime_ns}:{sample_t:.2f}:{int(flip_180)}"

        if ckey in cache and "luma" in cache[ckey] and "sat" in cache[ckey]:
            luma_val = float(cache[ckey]["luma"])
            sat_val = float(cache[ckey]["sat"])
        else:
            luma_val, sat_val = 0.43, 0.30
            try:
                if is_still:
                    with Image.open(p) as im:
                        rgb_im = im.convert("RGB").resize((sw, sh), Image.Resampling.BILINEAR)
                        luma_val, sat_val = _measure_rgb24_luma_sat(rgb_im.tobytes(), sw, sh, flip_180=flip_180)
                else:
                    proc = subprocess.run(
                        [
                            ffmpeg_bin,
                            "-v",
                            "error",
                            "-ss",
                            f"{sample_t:.2f}",
                            "-i",
                            str(p),
                            "-frames:v",
                            "1",
                            "-vf",
                            f"scale={sw}:{sh}",
                            "-f",
                            "rawvideo",
                            "-pix_fmt",
                            "rgb24",
                            "-",
                        ],
                        capture_output=True,
                        timeout=8,
                    )
                    if proc.returncode == 0 and len(proc.stdout) >= sw * sh * 3:
                        luma_val, sat_val = _measure_rgb24_luma_sat(proc.stdout[: sw * sh * 3], sw, sh, flip_180=flip_180)
            except Exception:
                pass
            cache[ckey] = {"luma": luma_val, "sat": sat_val}
            cache_dirty = True

        cut_stats[cnum] = (prof, luma_val, sat_val)

    if cache_dirty and cache_file:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
        except Exception:
            pass

    if not cut_stats:
        return {}

    post_base_lumas: list[float] = []
    all_sats: list[float] = []
    for _cnum, (prof, luma_v, sat_v) in cut_stats.items():
        base_exp = float(CAMERA_PROFILES[prof].get("exposure", 0.0))
        post_base_lumas.append(luma_v * (2.0 ** (base_exp * 0.42)))
        all_sats.append(sat_v)

    target_luma = max(0.38, min(0.50, float(statistics.median(post_base_lumas))))
    target_sat = max(0.22, min(0.44, float(statistics.median(all_sats))))

    trims_by_cut: dict[int, dict[str, float]] = {}
    cuts_by_num = {int(c["cut_num"]): c for c in cuts_spec}
    for cnum, (prof, luma_v, sat_v) in cut_stats.items():
        cut = cuts_by_num.get(cnum, {})
        base_exp = float(CAMERA_PROFILES[prof].get("exposure", 0.0))
        eff_y = max(0.08, luma_v * (2.0 ** (base_exp * 0.42)))
        raw_ev_delta = math.log2(target_luma / eff_y) * 0.95
        if abs(raw_ev_delta) < 0.045:
            ev_delta = 0.0
        else:
            ev_delta = max(-0.38, min(0.70, raw_ev_delta))

        sh_delta = max(-8.0, min(22.0, ev_delta * 28.0)) if abs(ev_delta) >= 0.045 else 0.0
        hi_delta = -10.0 if ev_delta > 0.22 else (4.0 if ev_delta < -0.22 else 0.0)

        sat_gap = target_sat - sat_v
        vib_delta = max(-4.0, min(14.0, sat_gap * 75.0)) if abs(sat_gap) >= 0.025 else 0.0
        sat_delta = max(-3.0, min(8.0, sat_gap * 42.0)) if abs(sat_gap) >= 0.025 else 0.0

        # Optional manual per-cut fine-tuning offsets in timeline_spec.json
        ev_delta += float(cut.get("exposure_offset_ev", 0.0) or 0.0)
        sh_delta += float(cut.get("shadows_offset", 0.0) or 0.0)
        sat_delta += float(cut.get("saturation_offset", 0.0) or 0.0)

        trims_by_cut[cnum] = {
            "exposure_delta": round(ev_delta, 3),
            "shadows_delta": round(sh_delta, 2),
            "highlights_delta": round(hi_delta, 2),
            "vibrance_delta": round(vib_delta, 2),
            "saturation_delta": round(sat_delta, 2),
        }
    return trims_by_cut


def build_camera_lumetri_effect(
    profile_key: str,
    use_project_lut_ref: bool = False,
    intensity_scale: float = 1.0,
    scene_trim: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Construct a 100% Metal-GPU-accelerated FilmCraft v0.21.1 `lumetri` effect instance for `profile_key`.

    NOTE (`crates/render/src/gpufx.rs:616`): Setting `look_lut`, `input_lut`, `curves_on`, `wheels_on`,
    or `hsl_on` sets `gpu_capable = false` in FilmCraft's compositor and forces full-4K CPU Rayon fallback
    (`~700-830% CPU` during playback). Leaving `use_project_lut_ref=False` keeps every V1 clip on the
    single-pass WGSL Metal shader (`fx.wgsl:lumetri_op`) at near-zero CPU!
    """
    if profile_key not in CAMERA_PROFILES:
        raise KeyError(f"Unknown camera color profile: {profile_key!r}")
    cfg = CAMERA_PROFILES[profile_key]
    sc = max(0.0, min(2.0, float(intensity_scale)))
    look_lut_val = f"lib:{cfg['lut_id']}" if use_project_lut_ref else ""
    look_int = round(min(100.0, float(cfg.get("look_intensity", 75.0)) * sc), 2)
    vignette_on = bool(cfg.get("vignette_on", False))
    vignette_amt = round(float(cfg.get("vignette_amount", 0.0)) * sc, 3)

    trim = scene_trim or {}
    exp_val = round(float(cfg.get("exposure", 0.0)) * sc + float(trim.get("exposure_delta", 0.0)), 3)
    sh_val = round(max(-100.0, min(100.0, float(cfg.get("shadows", 0.0)) * sc + float(trim.get("shadows_delta", 0.0)))), 2)
    hi_val = round(max(-100.0, min(100.0, float(cfg.get("highlights", 0.0)) * sc + float(trim.get("highlights_delta", 0.0)))), 2)
    vib_val = round(max(-100.0, min(100.0, float(cfg.get("vibrance", 0.0)) * sc + float(trim.get("vibrance_delta", 0.0)))), 2)
    sat_val = round(
        max(0.0, min(200.0, 100.0 + (float(cfg.get("saturation", 100.0)) - 100.0) * sc + float(trim.get("saturation_delta", 0.0)))),
        2,
    )

    return {
        "effect": "lumetri",
        "enabled": True,
        "params": {
            "basic_on": {"value": {"Bool": True}},
            "blacks": {"value": {"Float": round(float(cfg.get("blacks", 0.0)) * sc, 2)}},
            "contrast": {"value": {"Float": round(float(cfg.get("contrast", 0.0)) * sc, 2)}},
            "creative_on": {"value": {"Bool": True}},
            "creative_sat": {"value": {"Float": 100.0}},
            "curve_blue": {"value": {"Curve": [[0.0, 0.0], [1.0, 1.0]]}},
            "curve_green": {"value": {"Curve": [[0.0, 0.0], [1.0, 1.0]]}},
            "curve_luma": {"value": {"Curve": [[0.0, 0.0], [1.0, 1.0]]}},
            "curve_red": {"value": {"Curve": [[0.0, 0.0], [1.0, 1.0]]}},
            "curves_hdr_range": {"value": {"Float": 1000.0}},
            "curves_on": {"value": {"Bool": False}},
            "exposure": {"value": {"Float": exp_val}},
            "faded_film": {"value": {"Float": round(float(cfg.get("faded_film", 0.0)) * sc, 2)}},
            "hdr_specular": {"value": {"Float": 0.0}},
            "hdr_white": {"value": {"Float": 1000.0}},
            "highlight_tint": {"value": {"Color": [0.5, 0.5, 0.5, 1.0]}},
            "highlights": {"value": {"Float": hi_val}},
            "hsl_blur": {"value": {"Float": 0.0}},
            "hsl_denoise": {"value": {"Float": 0.0}},
            "hsl_hue": {"value": {"Float": 0.0}},
            "hsl_hue_range": {"value": {"Float": 30.0}},
            "hsl_hue_shift": {"value": {"Float": 0.0}},
            "hsl_luma_max": {"value": {"Float": 95.0}},
            "hsl_luma_min": {"value": {"Float": 5.0}},
            "hsl_on": {"value": {"Bool": False}},
            "hsl_sat": {"value": {"Float": 100.0}},
            "hsl_sat_min": {"value": {"Float": 10.0}},
            "hsl_show_mask": {"value": {"Choice": 0}},
            "hsl_soft": {"value": {"Float": 20.0}},
            "hsl_temp": {"value": {"Float": 0.0}},
            "hsl_tint": {"value": {"Float": 0.0}},
            "hue_vs_hue": {"value": {"Curve": []}},
            "hue_vs_luma": {"value": {"Curve": []}},
            "hue_vs_sat": {"value": {"Curve": []}},
            "input_lut": {"value": {"Text": ""}},
            "look": {"value": {"Choice": 0}},
            "look_intensity": {"value": {"Float": look_int}},
            "look_lut": {"value": {"Text": look_lut_val}},
            "luma_vs_sat": {"value": {"Curve": []}},
            "sat_vs_sat": {"value": {"Curve": []}},
            "saturation": {"value": {"Float": sat_val}},
            "shadow_tint": {"value": {"Color": [0.5, 0.5, 0.5, 1.0]}},
            "shadows": {"value": {"Float": sh_val}},
            "sharpen": {"value": {"Float": 0.0}},
            "temperature": {"value": {"Float": round(float(cfg.get("temperature", 0.0)) * sc, 2)}},
            "tint": {"value": {"Float": round(float(cfg.get("tint", 0.0)) * sc, 2)}},
            "vibrance": {"value": {"Float": vib_val}},
            "vignette_amount": {"value": {"Float": vignette_amt}},
            "vignette_feather": {"value": {"Float": 55.0}},
            "vignette_midpoint": {"value": {"Float": 50.0}},
            "vignette_on": {"value": {"Bool": vignette_on}},
            "vignette_roundness": {"value": {"Float": 0.0}},
            "wheel_highlights": {"value": {"Vec2": {"x": 0.0, "y": 0.0}}},
            "wheel_highlights_l": {"value": {"Float": 0.0}},
            "wheel_midtones": {"value": {"Vec2": {"x": 0.0, "y": 0.0}}},
            "wheel_midtones_l": {"value": {"Float": 0.0}},
            "wheel_shadows": {"value": {"Vec2": {"x": 0.0, "y": 0.0}}},
            "wheel_shadows_l": {"value": {"Float": 0.0}},
            "wheels_on": {"value": {"Bool": False}},
            "whites": {"value": {"Float": round(float(cfg.get("whites", 0.0)) * sc, 2)}},
        },
    }


def get_filmcraft_user_effect_presets_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "FilmCraft" / "Effect Presets"


def export_agvs_filmcraft_effect_presets(
    studio_root: Path | None = None,
    install_to_user_library: bool = True,
) -> Path:
    """Export the 4-preset AGVS 3-Camera Color-Match Pack for FilmCraft v0.21.1 (`presets.scan`)."""
    root = studio_root or get_studio_root()
    ensure_agvs_camera_luts(studio_root=root)

    presets_list: list[dict[str, Any]] = []
    for prof_key, cfg in CAMERA_PROFILES.items():
        # Keep `curves_on: False` and `look_lut: ""` so drag-and-drop presets in FilmCraft UI ALSO stay 100% on Metal GPU!
        eff = build_camera_lumetri_effect(prof_key, use_project_lut_ref=False)
        presets_list.append({
            "name": cfg["preset_name"],
            "description": cfg["description"],
            "keyframes": "Scale",
            "source_duration": 5 * TICKS_PER_SEC,
            "source_size": [3840, 2160],
            "effects": [eff],
        })

    pack = {
        "format": "filmcraft.effect-presets",
        "version": 1,
        "presets": presets_list,
    }
    txt = json.dumps(pack, indent=2, ensure_ascii=False)
    studio_out = root / "03_Style_Presets" / "AGVS_3Camera_Color_Match.filmcraft_presets.json"
    studio_out.parent.mkdir(parents=True, exist_ok=True)
    studio_out.write_text(txt, encoding="utf-8")

    if install_to_user_library:
        user_dir = get_filmcraft_user_effect_presets_dir()
        user_dir.mkdir(parents=True, exist_ok=True)
        (user_dir / "AGVS_3Camera_Color_Match.json").write_text(txt, encoding="utf-8")
    return studio_out
