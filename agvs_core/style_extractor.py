"""Graphic style preset registry and Gemini Vision style-cloning extractor (`/clone-graphic-style`).

Extracts broadcast/editorial graphic design tokens (colors, opacity, corner radius, accent stripes,
elevation-fill palette, typography weight, and animation feel) from any screenshot or YouTube URL
timestamp into reusable JSON presets stored under `03_Style_Presets/<name>.json`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from agvs_core.config import STUDIO_ROOT, find_binary

STYLE_PRESETS_DIR_REL = "03_Style_Presets"

BUILTIN_STYLE_PRESETS: dict[str, dict[str, Any]] = {
    "vintage_parchment": {
        "name": "vintage_parchment",
        "description": "Signature AGVS Warm Mediterranean Parchment & Postage Ink",
        "card_bg_rgba": [244, 239, 230, 240],
        "border_rgba": [92, 80, 67, 255],
        "neatline_rgba": [216, 207, 192, 255],
        "accent_primary_rgba": [184, 58, 42, 255],
        "accent_secondary_rgba": [45, 106, 79, 255],
        "text_primary_rgba": [35, 31, 29, 255],
        "text_muted_rgba": [74, 63, 53, 255],
        "pill_bg_rgba": [184, 58, 42, 255],
        "pill_text_rgba": [250, 247, 242, 255],
        "corner_radius_px": 14,
        "border_width_px": 3,
        "accent_bar_width_px": 10,
        "elevation_fill_rgba": [45, 106, 79, 88],
        "elevation_line_rgba": [184, 58, 42, 255],
        "animation_feel": "warm_documentary",
    },
    "tdf_broadcast_dark": {
        "name": "tdf_broadcast_dark",
        "description": "Tour-de-France / Pro Cycling Dark Glassmorphic Yellow Broadcast",
        "card_bg_rgba": [18, 22, 28, 226],
        "border_rgba": [255, 210, 0, 235],
        "neatline_rgba": [58, 66, 78, 180],
        "accent_primary_rgba": [255, 210, 0, 255],
        "accent_secondary_rgba": [0, 194, 168, 255],
        "text_primary_rgba": [248, 250, 252, 255],
        "text_muted_rgba": [176, 186, 198, 255],
        "pill_bg_rgba": [255, 210, 0, 255],
        "pill_text_rgba": [18, 22, 28, 255],
        "corner_radius_px": 10,
        "border_width_px": 2,
        "accent_bar_width_px": 8,
        "elevation_fill_rgba": [255, 210, 0, 76],
        "elevation_line_rgba": [255, 210, 0, 255],
        "animation_feel": "crisp_broadcast",
    },
    "gcn_clean_crimson": {
        "name": "gcn_clean_crimson",
        "description": "High-Contrast Clean White & Crimson Pro Peloton Telemetry",
        "card_bg_rgba": [252, 252, 254, 238],
        "border_rgba": [200, 16, 46, 255],
        "neatline_rgba": [226, 230, 236, 255],
        "accent_primary_rgba": [200, 16, 46, 255],
        "accent_secondary_rgba": [24, 28, 36, 255],
        "text_primary_rgba": [20, 24, 30, 255],
        "text_muted_rgba": [92, 100, 112, 255],
        "pill_bg_rgba": [200, 16, 46, 255],
        "pill_text_rgba": [255, 255, 255, 255],
        "corner_radius_px": 8,
        "border_width_px": 2,
        "accent_bar_width_px": 10,
        "elevation_fill_rgba": [200, 16, 46, 72],
        "elevation_line_rgba": [200, 16, 46, 255],
        "animation_feel": "punchy_sport",
    },
}


def get_style_presets_dir(studio_root: Path | None = None) -> Path:
    root = studio_root or STUDIO_ROOT
    d = root / STYLE_PRESETS_DIR_REL
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clamp_rgba(val: Any, fallback: list[int]) -> tuple[int, int, int, int]:
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        r = max(0, min(255, int(val[0])))
        g = max(0, min(255, int(val[1])))
        b = max(0, min(255, int(val[2])))
        a = max(0, min(255, int(val[3]))) if len(val) >= 4 else 255
        return (r, g, b, a)
    if isinstance(val, str) and val.startswith("#"):
        h = val.lstrip("#")
        if len(h) == 6:
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
        if len(h) == 8:
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16))
    return (fallback[0], fallback[1], fallback[2], fallback[3])


def load_style_preset(name: str | None = None, studio_root: Path | None = None) -> dict[str, Any]:
    """Resolve a named style preset from `03_Style_Presets/<name>.json` or built-in defaults."""
    key = (name or "vintage_parchment").strip().lower()
    base = dict(BUILTIN_STYLE_PRESETS["vintage_parchment"])
    if key in BUILTIN_STYLE_PRESETS:
        base.update(BUILTIN_STYLE_PRESETS[key])
    else:
        preset_file = get_style_presets_dir(studio_root) / f"{key}.json"
        if preset_file.exists():
            loaded = json.loads(preset_file.read_text(encoding="utf-8"))
            base.update(loaded)

    # Normalize RGBA tuples for direct PIL rendering
    normalized = dict(base)
    for k in (
        "card_bg_rgba",
        "border_rgba",
        "neatline_rgba",
        "accent_primary_rgba",
        "accent_secondary_rgba",
        "text_primary_rgba",
        "text_muted_rgba",
        "pill_bg_rgba",
        "pill_text_rgba",
        "elevation_fill_rgba",
        "elevation_line_rgba",
    ):
        fb = BUILTIN_STYLE_PRESETS["vintage_parchment"][k]
        normalized[k] = _clamp_rgba(base.get(k), fb)
    normalized["corner_radius_px"] = max(0, min(48, int(base.get("corner_radius_px", 14))))
    normalized["border_width_px"] = max(0, min(12, int(base.get("border_width_px", 3))))
    normalized["accent_bar_width_px"] = max(0, min(28, int(base.get("accent_bar_width_px", 10))))
    return normalized


def _parse_timestamp_sec(ts: str | float | None) -> float:
    if ts is None:
        return 15.0
    if isinstance(ts, (int, float)):
        return max(0.0, float(ts))
    s = str(ts).strip()
    if ":" in s:
        parts = [float(p) for p in s.split(":")]
        if len(parts) == 2:
            return parts[0] * 60.0 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600.0 + parts[1] * 60.0 + parts[2]
    return max(0.0, float(s))


def _capture_youtube_frame(url: str, timestamp_s: float, out_jpg: Path) -> Path:
    yt_dlp = find_binary("yt-dlp") or "yt-dlp"
    ffmpeg = find_binary("ffmpeg") or "ffmpeg"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_vid = Path(tmp) / "ref.mp4"
        start = max(0.0, timestamp_s - 1.0)
        end = start + 3.0
        subprocess.run(
            [
                yt_dlp,
                "-f",
                "bestvideo[height<=1080][ext=mp4]/best[height<=1080]",
                "--download-sections",
                f"*{start:.1f}-{end:.1f}",
                "-o",
                str(tmp_vid),
                url,
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [ffmpeg, "-y", "-ss", "0.8", "-i", str(tmp_vid), "-frames:v", "1", "-q:v", "2", str(out_jpg)],
            check=True,
            capture_output=True,
        )
    return out_jpg


def extract_graphic_style_preset(
    source: str,
    style_name: str,
    timestamp: str | float | None = None,
    notes: str = "",
    model: str = "gemini-4-hydrogen",
    studio_root: Path | None = None,
) -> Path:
    """Extract a reusable AGVS graphic style preset JSON from an image path or YouTube URL via Gemini Vision."""
    from google import genai
    from google.genai import types

    clean_name = re.sub(r"[^a-z0-9_-]+", "_", style_name.strip().lower()).strip("_")
    if not clean_name:
        raise ValueError("style_name must contain alphanumeric characters")

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set in environment")

    is_url = source.startswith(("http://", "https://"))
    with tempfile.TemporaryDirectory() as tmp:
        if is_url:
            ts_sec = _parse_timestamp_sec(timestamp)
            img_path = _capture_youtube_frame(source, ts_sec, Path(tmp) / "frame.jpg")
        else:
            img_path = Path(source).expanduser()
            if not img_path.exists():
                raise FileNotFoundError(f"Reference image not found: {img_path}")
            if img_path.suffix.lower() in (".mp4", ".mov", ".mkv"):
                ffmpeg = find_binary("ffmpeg") or "ffmpeg"
                ts_sec = _parse_timestamp_sec(timestamp)
                frame_jpg = Path(tmp) / "frame.jpg"
                subprocess.run(
                    [ffmpeg, "-y", "-ss", f"{ts_sec:.2f}", "-i", str(img_path), "-frames:v", "1", "-q:v", "2", str(frame_jpg)],
                    check=True,
                    capture_output=True,
                )
                img_path = frame_jpg

        mime = "image/png" if img_path.suffix.lower() == ".png" else "image/jpeg"
        img_bytes = img_path.read_bytes()

    prompt = (
        "Analyze the broadcast/video overlay graphic style in this reference image (cards, lower-thirds, telemetry HUD, "
        "charts, typography, borders, and color palette). Extract an exact reusable design token JSON object matching this schema:\n"
        "{\n"
        '  "description": "1-line summary of visual style",\n'
        '  "card_bg_rgba": [R, G, B, A],          // 0-255, use ~220-245 alpha for sleek broadcast cards\n'
        '  "border_rgba": [R, G, B, A],\n'
        '  "neatline_rgba": [R, G, B, A],\n'
        '  "accent_primary_rgba": [R, G, B, 255], // main highlight stripe / hero bar color\n'
        '  "accent_secondary_rgba": [R, G, B, 255],\n'
        '  "text_primary_rgba": [R, G, B, 255],   // high contrast against card_bg_rgba!\n'
        '  "text_muted_rgba": [R, G, B, 255],\n'
        '  "pill_bg_rgba": [R, G, B, 255],\n'
        '  "pill_text_rgba": [R, G, B, 255],\n'
        '  "corner_radius_px": 12,\n'
        '  "border_width_px": 2,\n'
        '  "accent_bar_width_px": 8,\n'
        '  "elevation_fill_rgba": [R, G, B, 80],\n'
        '  "elevation_line_rgba": [R, G, B, 255],\n'
        '  "animation_feel": "crisp_broadcast"    // one of: crisp_broadcast, warm_documentary, punchy_sport\n'
        "}\n"
        + (f"\nUser direction notes: {notes}\n" if notes else "")
        + "Return ONLY valid JSON without markdown fences."
    )

    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(
        model=model,
        contents=[types.Part.from_bytes(data=img_bytes, mime_type=mime), prompt],
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    raw_json = resp.text.strip()
    raw_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_json, flags=re.DOTALL)
    parsed = json.loads(raw_json)
    parsed["name"] = clean_name
    parsed["reference_source"] = source if is_url else Path(source).name

    out_path = get_style_presets_dir(studio_root) / f"{clean_name}.json"
    out_path.write_text(json.dumps(parsed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    # Validate round-trip normalization
    load_style_preset(clean_name, studio_root=studio_root)
    return out_path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Clone broadcast graphic style tokens from screenshot or YouTube URL")
    p.add_argument("--source", help="Path to reference screenshot/video OR YouTube URL")
    p.add_argument("--name", help="Preset slug to save under 03_Style_Presets/<name>.json")
    p.add_argument("--timestamp", default=None, help="Timestamp MM:SS or seconds when --source is video/YouTube")
    p.add_argument("--notes", default="", help="Optional direction notes (e.g. 'make background darker, yellow accent')")
    p.add_argument("--list", action="store_true", help="List built-in and saved style presets")
    args = p.parse_args(argv)

    if args.list:
        print("Built-in presets:", ", ".join(sorted(BUILTIN_STYLE_PRESETS.keys())))
        saved = sorted(p.stem for p in get_style_presets_dir().glob("*.json"))
        print("Saved custom presets:", ", ".join(saved) if saved else "(none)")
        return 0

    if not args.source or not args.name:
        p.error("--source and --name are required unless --list is passed")

    out = extract_graphic_style_preset(
        source=args.source,
        style_name=args.name,
        timestamp=args.timestamp,
        notes=args.notes,
    )
    print(f"Saved style preset -> {out.relative_to(STUDIO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
