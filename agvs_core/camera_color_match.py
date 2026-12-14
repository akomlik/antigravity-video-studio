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
from pathlib import Path
from typing import Any

from agvs_core.config import get_studio_root

TICKS_PER_SEC = 254016000000

CAMERA_PROFILES: dict[str, dict[str, Any]] = {
    "dji_action5_10bit": {
        "lut_id": "lut_agvs_dji_hero",
        "lut_filename": "AGVS_DJI_Action5Pro_10bit_Hero.cube",
        "preset_name": "AGVS 1 · DJI Action 5 Pro (10-bit Hero Reference)",
        "description": "Subtle filmic micro-contrast S-curve & true desert/Mediterranean sky fidelity for DJI Osmo Action 5 Pro 10-bit BT.709.",
        "temperature": 1.5,
        "tint": 0.0,
        "contrast": 6.0,
        "highlights": -4.0,
        "shadows": 3.0,
        "vibrance": 4.0,
        "saturation": 100.0,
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
        "description": "Equalizes 0.0EV BleeqUP Rover glasses clips & stills (VIDEO_*.MP4 / IMG_17*.JPG) to -0.3EV DJI Action 5 Pro 10-bit BT.709: trims +0.22EV midtone lift, anchors milky HDR blacks without crushing shade, rolls off bright sky highlights achromatically, and restores chroma.",
        "exposure": -0.16,
        "temperature": 3.5,
        "tint": -1.0,
        "contrast": 12.0,
        "highlights": -26.0,
        "whites": -8.0,
        "shadows": -2.0,
        "blacks": -7.0,
        "vibrance": 11.0,
        "saturation": 103.5,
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
        "description": "Harmonizes -0.3EV iPhone 15 Pro video (IMG_*.MOV / A001_*.MOV) Smart-HDR highlights & warmth seamlessly with DJI Action 5 Pro.",
        "exposure": -0.05,
        "temperature": -2.5,
        "tint": 1.0,
        "contrast": 5.0,
        "highlights": -10.0,
        "whites": -4.0,
        "shadows": 1.0,
        "blacks": -2.0,
        "vibrance": 3.0,
        "saturation": 98.5,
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
        "description": "Equalizes un-preset Smart-HDR iPhone stills (IMG_*.HEIC -> .jpg) down to the -0.3EV DJI Action 5 Pro & iPhone video baseline while keeping faces open under helmet/hat shade.",
        "exposure": -0.15,
        "temperature": -1.5,
        "tint": 0.5,
        "contrast": 5.0,
        "highlights": -28.0,
        "whites": -10.0,
        "shadows": 8.0,
        "blacks": -3.0,
        "vibrance": -1.0,
        "saturation": 97.5,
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
        "description": "Warm Mediterranean nostalgic grade with lifted parchment blacks & soft vignette for historical flashbacks.",
        "temperature": 14.0,
        "tint": 2.0,
        "contrast": 8.0,
        "highlights": -8.0,
        "shadows": 5.0,
        "faded_film": 10.0,
        "vibrance": -4.0,
        "saturation": 92.0,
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

    if cut and cut.get("is_flashback") is True:
        return "vintage_flashback"

    raw_str = str(source_name or "").replace("\\", "/").lower()
    if is_still:
        # Leave pre-edited Lightroom 4K archival masters (`LR_Published_4K` / `Archival_Pulls`, `P11*`, `APC_*`)
        # and UI/telemetry screenshots untouched unless explicitly requested via `color_profile` / `is_flashback`.
        if "lr_published_4k" in raw_str or "archival_pulls" in raw_str or cut and cut.get("is_archival"):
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


def build_camera_lumetri_effect(
    profile_key: str,
    use_project_lut_ref: bool = True,
    intensity_scale: float = 1.0,
) -> dict[str, Any]:
    """Construct a FilmCraft v0.21.1 `lumetri` effect instance for `profile_key`."""
    if profile_key not in CAMERA_PROFILES:
        raise KeyError(f"Unknown camera color profile: {profile_key!r}")
    cfg = CAMERA_PROFILES[profile_key]
    sc = max(0.0, min(2.0, float(intensity_scale)))
    look_lut_val = f"lib:{cfg['lut_id']}" if use_project_lut_ref else ""
    look_int = round(min(100.0, float(cfg.get("look_intensity", 75.0)) * sc), 2)
    vignette_on = bool(cfg.get("vignette_on", False))
    vignette_amt = round(float(cfg.get("vignette_amount", 0.0)) * sc, 3)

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
            "exposure": {"value": {"Float": round(float(cfg.get("exposure", 0.0)) * sc, 3)}},
            "faded_film": {"value": {"Float": round(float(cfg.get("faded_film", 0.0)) * sc, 2)}},
            "hdr_specular": {"value": {"Float": 0.0}},
            "hdr_white": {"value": {"Float": 1000.0}},
            "highlight_tint": {"value": {"Color": [0.5, 0.5, 0.5, 1.0]}},
            "highlights": {"value": {"Float": round(float(cfg.get("highlights", 0.0)) * sc, 2)}},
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
            "saturation": {"value": {"Float": round(100.0 + (float(cfg.get("saturation", 100.0)) - 100.0) * sc, 2)}},
            "shadow_tint": {"value": {"Color": [0.5, 0.5, 0.5, 1.0]}},
            "shadows": {"value": {"Float": round(float(cfg.get("shadows", 0.0)) * sc, 2)}},
            "sharpen": {"value": {"Float": 0.0}},
            "temperature": {"value": {"Float": round(float(cfg.get("temperature", 0.0)) * sc, 2)}},
            "tint": {"value": {"Float": round(float(cfg.get("tint", 0.0)) * sc, 2)}},
            "vibrance": {"value": {"Float": round(float(cfg.get("vibrance", 0.0)) * sc, 2)}},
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
        # Standalone Effect Presets applied via drag-and-drop in FilmCraft UI work on any project
        # even before a `project.luts` entry is registered, so use self-contained Lumetri curves + primaries.
        eff = build_camera_lumetri_effect(prof_key, use_project_lut_ref=False)
        eff["params"]["curves_on"] = {"value": {"Bool": True}}
        eff["params"]["curve_luma"] = {
            "value": {
                "Curve": [
                    [0.0, float(cfg["cube_params"].get("black_lift", 0.0))],
                    [0.25, 0.238],
                    [0.50, 0.505],
                    [0.78, 0.792],
                    [1.0, round(1.0 - float(cfg["cube_params"].get("shoulder", 0.0)) * 0.25, 4)],
                ]
            }
        }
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
