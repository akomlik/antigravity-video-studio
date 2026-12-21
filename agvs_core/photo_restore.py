"""
agvs_core/photo_restore.py
Model-Agnostic Archival Photo Restoration, 4K 16:9 Outpainting,
2.5D Layer-Decomposed Living Parallax, Warm Vintage Conceptual Story Illustrations,
Multi-Photo Wardrobe Continuity, and Memory Dissolve Composite Engine.
Active model configured centrally via `studio.conf` (`models.image_restore`) / `AGVS_IMAGE_MODEL_ID`.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import math
import mimetypes
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Literal, Optional, Sequence

from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageOps
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agvs_core.config import (
    assert_no_private_residence_pii,
    find_binary,
    get_gemini_api_key,
    get_image_restore_cache_dir,
    get_image_restore_model_id,
    get_nb3_cache_dir,
    get_nb3_model_id,
)
from agvs_core.vintage_cards import COLOR_CRIMSON, COLOR_FOREST_GREEN, composite_vintage_corner_stamp

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]

ThinkingLevel = Literal["minimal", "medium", "high"]
RestoreMode = Literal["restore_and_colorize", "restore_only", "colorize_only"]
BatchRestoreMode = Literal["restore_and_colorize", "restore_only", "colorize_only", "outpaint_16x9"]
TargetResolution = Literal["match_source", "match_source_2k_cap", "1K", "2K", "4K"]
OutputFormat = Literal["jpg", "tif"]

NB3_MIN_TIMEOUT_MS = 300_000


def get_restore_software_tag(model_id: Optional[str] = None) -> str:
    """Returns dynamic model-aware EXIF Software / XMP CreatorTool string (never hardcoded to a past model)."""
    active_model = (model_id or "").strip() or get_image_restore_model_id()
    return f"AGVS Restore ({active_model})"


NB3_SOFTWARE_TAG = get_restore_software_tag()

SUPPORTED_ASPECT_RATIOS: tuple[tuple[str, float], ...] = (
    ("1:1", 1.0),
    ("5:4", 5.0 / 4.0),
    ("4:5", 4.0 / 5.0),
    ("4:3", 4.0 / 3.0),
    ("3:4", 3.0 / 4.0),
    ("3:2", 3.0 / 2.0),
    ("2:3", 2.0 / 3.0),
    ("16:9", 16.0 / 9.0),
    ("9:16", 9.0 / 16.0),
    ("21:9", 21.0 / 9.0),
)

# Exact rational output grids on gemini-nano-banana-3 (zero grid-quantization stretch)
EXACT_RESTORE_ASPECT_GRIDS: tuple[tuple[str, int, int], ...] = (
    ("1:1", 1, 1),
    ("4:3", 4, 3),
    ("3:4", 3, 4),
    ("3:2", 3, 2),
    ("2:3", 2, 3),
    ("16:9", 16, 9),
    ("9:16", 9, 16),
)

WARM_VINTAGE_ILLUSTRATION_STYLE_DIRECTIVE = (
    "Create an authentic AGVS Warm Vintage Editorial Illustration / Cutaway Infographic on textured "
    "Mediterranean archival paper. Anchor strictly to this exact studio color palette: "
    "#F2ECE1 Warm Mediterranean Parchment background, #231F1D Deep Espresso pen-and-ink linework and crosshatching, "
    "#B83A2A Postmark Crimson focal highlights, and #2D6A4F Cartographic Forest Green secondary accents. "
    "CRITICAL EDITORIAL HONESTY, LIKENESS & LOCALIZATION RULE: NEVER render a fake photorealistic photograph or fake camera B-roll "
    "of real people, NEVER invent a generic or unflattering cartoon stranger's face pretending to be the cyclist/narrator "
    "(unless a real subject reference portrait is attached, in which case match his real lean athletic build, facial structure, eyewear, kit, and bike faithfully), "
    "and DO NOT include long sentences, paragraphs, or English-only captions inside the artwork "
    "(use purely visual architectural/mechanical/gear cutaway storytelling, cockpit hands/props, clean arrows, or universal numeric gauges only)."
)


class NB3RequestConfig(BaseModel):
    """Strict Pydantic contract for Nano Banana 3 requests (`thinking_level="low"` is forbidden -> HTTP 400)."""

    model_config = ConfigDict(extra="forbid")

    thinking_level: ThinkingLevel = "medium"
    timeout_ms: int = Field(default=NB3_MIN_TIMEOUT_MS, ge=NB3_MIN_TIMEOUT_MS)
    num_candidates: int = Field(default=1, ge=1, le=3)
    target_resolution: TargetResolution = "4K"
    output_format: OutputFormat = "jpg"

    @field_validator("thinking_level", mode="before")
    @classmethod
    def _reject_low_thinking(cls, v: Any) -> Any:
        if isinstance(v, str) and v.strip().lower() == "low":
            raise ValueError(
                "Invalid thinking_level='low' for gemini-nano-banana-3 (returns HTTP 400). "
                "Use 'minimal', 'medium', or 'high'."
            )
        return v


def validate_thinking_level(thinking_level: str) -> ThinkingLevel:
    """Validates `thinking_level` via Pydantic (`'minimal' | 'medium' | 'high'`; rejects `'low'`)."""
    return NB3RequestConfig(thinking_level=thinking_level).thinking_level  # type: ignore[arg-type]


def normalize_nb3_prompt(prompt: str) -> str:
    """Normalizes whitespace for deterministic content-addressed SHA-256 caching."""
    return " ".join(str(prompt or "").strip().split())


def sha256_file(path: Path) -> str:
    """Computes SHA-256 hex digest of a file on disk."""
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_restore_cache_key(
    *,
    source_file_sha256: str,
    mode: str,
    prompt: str,
    aspect_ratio: str,
    resolution: str,
    model_id: Optional[str] = None,
) -> str:
    """
    Deterministic model-aware content-addressed cache key:
      `sha256(model_id + source_file_sha256 + mode + normalized_prompt + aspect_ratio + resolution)`
    Upgrading `models.image_restore` in `studio.conf` (e.g. to NB4) automatically namespaces cache hits cleanly.
    """
    eff_model = (model_id or "").strip() or get_image_restore_model_id()
    norm_prompt = normalize_nb3_prompt(prompt)
    payload = f"{eff_model}|{source_file_sha256}|{mode}|{norm_prompt}|{aspect_ratio}|{resolution}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


compute_nb3_cache_key = compute_restore_cache_key


def closest_aspect_ratio_label(width: int, height: int) -> str:
    """Selects the closest Nano Banana supported aspect ratio string for `(width, height)`."""
    if width <= 0 or height <= 0:
        return "4:3"
    ratio = float(width) / float(height)
    best_label = "4:3"
    best_diff = 999.0
    for label, target_r in SUPPORTED_ASPECT_RATIOS:
        diff = abs(ratio - target_r)
        if diff < best_diff:
            best_diff = diff
            best_label = label
    return best_label


def select_enclosing_aspect_grid(src_w: int, src_h: int) -> tuple[str, int, int, int, int]:
    """
    Finds the tightest exact Nano Banana aspect-ratio canvas `(aspect_label, pad_w, pad_h, pad_left, pad_top)`
    that strictly encloses `(src_w, src_h)` with ZERO cropping and ZERO aspect-ratio rounding error.
    """
    if src_w <= 0 or src_h <= 0:
        return ("4:3", 4, 3, 0, 0)

    best_choice: Optional[tuple[int, str, int, int, int, int]] = None
    for label, num, den in EXACT_RESTORE_ASPECT_GRIDS:
        k = max(math.ceil(src_w / float(num)), math.ceil(src_h / float(den)))
        pad_w = int(k * num)
        pad_h = int(k * den)
        area = pad_w * pad_h
        pad_left = (pad_w - src_w) // 2
        pad_top = (pad_h - src_h) // 2
        if best_choice is None or area < best_choice[0]:
            best_choice = (area, label, pad_w, pad_h, pad_left, pad_top)

    assert best_choice is not None
    _, label, pad_w, pad_h, pad_left, pad_top = best_choice
    return (label, pad_w, pad_h, pad_left, pad_top)


def pad_image_for_exact_aspect(
    im: Image.Image,
) -> tuple[Image.Image, str, tuple[int, int], tuple[float, float, float, float]]:
    """
    Pads `im` onto an exact Nano Banana rational aspect-ratio canvas using soft blurred ambient edge fill
    so input ratio == output ratio to infinite precision (0.00% horizontal/vertical face stretch).
    Returns `(padded_rgb, aspect_label, (pad_w, pad_h), (fx0, fy0, fx1, fy1))`.
    """
    rgb = im.convert("RGB")
    src_w, src_h = rgb.size
    aspect_label, pad_w, pad_h, pad_left, pad_top = select_enclosing_aspect_grid(src_w, src_h)
    if pad_w == src_w and pad_h == src_h:
        return (rgb, aspect_label, (pad_w, pad_h), (0.0, 0.0, 1.0, 1.0))

    backdrop = rgb.resize((pad_w, pad_h), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=18))
    backdrop = ImageEnhance.Brightness(backdrop).enhance(0.55)
    backdrop.paste(rgb, (pad_left, pad_top))
    fracs = (
        pad_left / float(pad_w),
        pad_top / float(pad_h),
        (pad_left + src_w) / float(pad_w),
        (pad_top + src_h) / float(pad_h),
    )
    return (backdrop, aspect_label, (pad_w, pad_h), fracs)


def unpad_restored_image(
    gen_im: Image.Image,
    pad_dims: tuple[int, int],
    crop_fracs: tuple[float, float, float, float],
    target_dims: tuple[int, int],
) -> Image.Image:
    """
    Extracts the exact inner photograph sub-rectangle from a padded Nano Banana 3 output and scales
    isotropically to `target_dims` with ZERO anamorphic stretch and ZERO edge cropping.
    """
    fx0, fy0, fx1, fy1 = crop_fracs
    gen_w, gen_h = gen_im.size
    pad_w, pad_h = pad_dims
    tgt_w, tgt_h = target_dims

    is_padded = (fx0 > 1e-6) or (fy0 > 1e-6) or (fx1 < 1.0 - 1e-6) or (fy1 < 1.0 - 1e-6)
    if is_padded and gen_w > 0 and gen_h > 0:
        gen_ratio = gen_w / float(gen_h)
        pad_ratio = pad_w / float(max(1, pad_h))
        tgt_ratio = tgt_w / float(max(1, tgt_h))
        # Crop fractional padding whenever the returned image matches the requested padded aspect ratio
        if abs(gen_ratio - pad_ratio) <= abs(gen_ratio - tgt_ratio) + 1e-4:
            x0 = max(0, min(gen_w - 1, int(round(fx0 * gen_w))))
            y0 = max(0, min(gen_h - 1, int(round(fy0 * gen_h))))
            x1 = max(x0 + 1, min(gen_w, int(round(fx1 * gen_w))))
            y1 = max(y0 + 1, min(gen_h, int(round(fy1 * gen_h))))
            cropped = gen_im.crop((x0, y0, x1, y1))
            return cropped.resize(target_dims, Image.Resampling.LANCZOS) if cropped.size != target_dims else cropped

    return gen_im.resize(target_dims, Image.Resampling.LANCZOS) if gen_im.size != target_dims else gen_im.copy()


def compute_target_dimensions(
    src_w: int,
    src_h: int,
    target_resolution: TargetResolution,
) -> tuple[int, int]:
    """Computes exact output pixel dimensions preserving the source scan's true aspect ratio."""
    if target_resolution in ("match_source", "match_source_2k_cap") or src_w <= 0 or src_h <= 0:
        return (max(1, src_w), max(1, src_h))
    if target_resolution == "1K":
        target_long_edge = 1024
    elif target_resolution == "4K":
        target_long_edge = 3840
    else:
        target_long_edge = 2048
    src_long = max(src_w, src_h)
    scale = target_long_edge / float(src_long)
    out_w = max(2, int(round(src_w * scale)))
    out_h = max(2, int(round(src_h * scale)))
    return (out_w, out_h)


def select_api_image_size(
    out_dims: tuple[int, int],
    target_resolution: TargetResolution,
) -> str:
    """
    Maps output pixel dimensions & resolution preset to the optimal Gemini API `image_size` billing tier (`1K`, `2K`, `4K`):
      - Explicit `"1K"` (`1,120` output tokens), `"2K"` (`1,680`), `"4K"` (`2,520`) -> exact requested tier.
      - `"match_source_2k_cap"` -> `"1K"` when long edge <= 1280px, else `"2K"` (never escalates to `"4K"` billing,
        ideal for high-DPI flatbed scans of soft historical paper prints).
      - `"match_source"` -> `"1K"` when long edge <= 1280px, `"2K"` when 1281..2560px (avoiding expensive `"4K"` jumps
        on 2050-2560px scans), and `"4K"` only above 2560px.
    """
    if target_resolution in ("1K", "2K", "4K"):
        return target_resolution
    long_edge = max(int(out_dims[0]), int(out_dims[1]))
    if long_edge <= 1280:
        return "1K"
    if target_resolution == "match_source_2k_cap" or long_edge <= 2560:
        return "2K"
    return "4K"


def create_nb3_client(
    api_key: Optional[str] = None,
    timeout_ms: int = NB3_MIN_TIMEOUT_MS,
) -> Any:
    """Creates a `google-genai` Client configured with `>= 300_000` ms timeout and macOS GUI key resolution."""
    eff_timeout_ms = max(NB3_MIN_TIMEOUT_MS, int(timeout_ms))
    resolved_key = (api_key or "").strip() or get_gemini_api_key()
    if not resolved_key:
        raise RuntimeError(
            "GEMINI_API_KEY not found in environment, .env, macOS Keychain ('AGVS_GEMINI_API_KEY'), or 1Password. "
            "Run `agvs-restore store-key` once in Terminal so Finder-launched Lightroom Classic can authenticate."
        )
    if genai is None:
        raise RuntimeError("google-genai SDK is not installed in the active Python environment.")
    return genai.Client(api_key=resolved_key, http_options={"timeout": eff_timeout_ms})


def _decode_pil_from_bytes_or_b64(raw_data: bytes | str) -> Image.Image:
    if isinstance(raw_data, str):
        img_bytes = base64.b64decode(raw_data)
    else:
        img_bytes = bytes(raw_data)
    with Image.open(io.BytesIO(img_bytes)) as im:
        im.load()
        return im.copy()


def _extract_image_from_interaction(interaction: Any) -> Optional[Image.Image]:
    out_img = getattr(interaction, "output_image", None)
    if out_img is not None and getattr(out_img, "data", None):
        return _decode_pil_from_bytes_or_b64(out_img.data)

    for step in getattr(interaction, "steps", None) or []:
        if getattr(step, "type", None) == "model_output":
            for block in getattr(step, "content", None) or []:
                if getattr(block, "type", None) == "image" and getattr(block, "data", None):
                    return _decode_pil_from_bytes_or_b64(block.data)
    return None


def _extract_image_from_generate_content(response: Any) -> Optional[Image.Image]:
    parts = getattr(response, "parts", None)
    if not parts:
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            content = getattr(candidates[0], "content", None)
            parts = getattr(content, "parts", None)
    for part in parts or []:
        inline = getattr(part, "inline_data", None)
        if inline is not None and getattr(inline, "data", None):
            return _decode_pil_from_bytes_or_b64(inline.data)
        if hasattr(part, "as_image"):
            try:
                pil_img = part.as_image()
                if isinstance(pil_img, Image.Image):
                    return pil_img.copy()
            except Exception:
                pass
    return None


_REF_CONTINUITY_HEADER_TEXT = (
    "REFERENCE COLOR CONTINUITY / GARMENT SWATCH PHOTO(S) "
    "(use ONLY to match recurring people's exact clothing/uniform colors or any specific uniform/garment swatch "
    "referenced in the historical context, plus scene lighting palette — DO NOT apply a reference uniform color "
    "to people wearing a different uniform/outfit type, and DO NOT copy pose, framing, crop, or background geometry):"
)
_TARGET_RESTORE_HEADER_TEXT = (
    "TARGET ARCHIVAL SCAN TO FULLY DE-SCRATCH, REMOVE ALL DUST/EMULSION LINES, AND COLORIZE IN-PLACE "
    "(your output image MUST be a strict 1:1 pixel-registered, scratch-free restoration of THIS target image ONLY, "
    "preserving 100% of its exact pose, framing, borders, and facial proportions):"
)


def _load_reference_image_rgb(ref_path: Path, max_side: int = 1024) -> tuple[Image.Image, bytes]:
    """Loads a color reference image upright and downscales to `<= max_side` for fast multimodal context."""
    with Image.open(ref_path) as raw_ref:
        im = ImageOps.exif_transpose(raw_ref).convert("RGB")
    if max(im.size) > max_side:
        im = ImageOps.contain(im, (max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92, subsampling=0)
    return im, buf.getvalue()


def _encode_image_bytes_and_mime(image_path: Path) -> tuple[bytes, str]:
    """Reads `image_path` into web-safe multimodal `(bytes, mime_type)` (re-encoding TIFF/BMP to high-quality JPEG)."""
    raw_bytes = image_path.read_bytes()
    guessed_mime, _ = mimetypes.guess_type(str(image_path))
    mime_type = guessed_mime or "image/jpeg"
    if mime_type not in ("image/jpeg", "image/png", "image/webp"):
        buf = io.BytesIO()
        with Image.open(image_path) as im:
            ImageOps.exif_transpose(im).convert("RGB").save(buf, format="JPEG", quality=96, subsampling=0)
        raw_bytes = buf.getvalue()
        mime_type = "image/jpeg"
    return raw_bytes, mime_type


def _invoke_nb3_image(
    *,
    client: Any,
    prompt: str,
    source_image_path: Optional[Path] = None,
    reference_image_paths: Optional[Sequence[Path]] = None,
    aspect_ratio: str = "16:9",
    api_image_size: str = "4K",
    thinking_level: ThinkingLevel = "medium",
    timeout_ms: int = NB3_MIN_TIMEOUT_MS,
    model_id: Optional[str] = None,
) -> Image.Image:
    """
    Invokes `gemini-nano-banana-3` using the `google-genai` Interactions API (`client.interactions.create`),
    falling back seamlessly to `client.models.generate_content` when a mock or preview surface uses `models`.
    Supports optional `reference_image_paths` (same-event colorized anchors) for wardrobe & palette continuity.
    """
    validated_level = validate_thinking_level(thinking_level)
    eff_model = model_id or get_nb3_model_id()
    eff_timeout_s = max(300.0, float(timeout_ms) / 1000.0)
    valid_refs = [Path(p) for p in (reference_image_paths or ()) if Path(p).is_file()][:3]

    has_interactions = hasattr(client, "interactions") and hasattr(client.interactions, "create")
    has_models = hasattr(client, "models") and hasattr(client.models, "generate_content")

    last_err: Optional[Exception] = None
    if has_interactions:
        try:
            if source_image_path is not None:
                raw_bytes, mime_type = _encode_image_bytes_and_mime(source_image_path)
                input_items: list[dict[str, Any]] = []
                if valid_refs:
                    input_items.append({"type": "text", "text": _REF_CONTINUITY_HEADER_TEXT})
                    for ref_p in valid_refs:
                        _, ref_bytes = _load_reference_image_rgb(ref_p)
                        input_items.append(
                            {
                                "type": "image",
                                "data": base64.b64encode(ref_bytes).decode("utf-8"),
                                "mime_type": "image/jpeg",
                            }
                        )
                    input_items.append({"type": "text", "text": _TARGET_RESTORE_HEADER_TEXT})
                input_items.append(
                    {
                        "type": "image",
                        "data": base64.b64encode(raw_bytes).decode("utf-8"),
                        "mime_type": mime_type,
                    }
                )
                input_items.append({"type": "text", "text": prompt})
                input_payload: Any = input_items
            else:
                input_payload = prompt

            interaction = client.interactions.create(
                model=eff_model,
                input=input_payload,
                generation_config={"thinking_level": validated_level},
                response_format={
                    "type": "image",
                    "aspect_ratio": aspect_ratio,
                    "image_size": api_image_size,
                },
                timeout=eff_timeout_s,
            )
            extracted = _extract_image_from_interaction(interaction)
            if extracted is not None:
                return extracted
        except Exception as exc:
            last_err = exc
            if not has_models:
                raise

    if has_models:
        contents: list[Any] = []
        if source_image_path is not None and valid_refs:
            contents.append(_REF_CONTINUITY_HEADER_TEXT)
            for ref_p in valid_refs:
                ref_im, _ = _load_reference_image_rgb(ref_p)
                contents.append(ref_im)
            contents.append(_TARGET_RESTORE_HEADER_TEXT)
        if source_image_path is not None:
            with Image.open(source_image_path) as im:
                contents.append(ImageOps.exif_transpose(im).convert("RGB"))
        contents.append(prompt)

        cfg: Any
        if types is not None:
            cfg = types.GenerateContentConfig(
                response_modalities=["IMAGE"],
                thinking_config=types.ThinkingConfig(thinking_level=validated_level),
                image_config=types.ImageConfig(aspect_ratio=aspect_ratio, image_size=api_image_size),
                http_options=types.HttpOptions(timeout=max(NB3_MIN_TIMEOUT_MS, int(timeout_ms))),
            )
        else:
            cfg = {
                "response_modalities": ["IMAGE"],
                "thinking_config": {"thinking_level": validated_level},
                "image_config": {"aspect_ratio": aspect_ratio, "image_size": api_image_size},
            }
        resp = client.models.generate_content(model=eff_model, contents=contents, config=cfg)
        extracted = _extract_image_from_generate_content(resp)
        if extracted is not None:
            return extracted

    if last_err is not None:
        raise last_err
    raise RuntimeError(f"No image returned by {eff_model}.")


def _generate_or_load_cached_image(
    *,
    cache_key: str,
    cache_dir: Optional[Path],
    client: Optional[Any],
    prompt: str,
    source_image_path: Optional[Path],
    reference_image_paths: Optional[Sequence[Path]] = None,
    aspect_ratio: str,
    api_image_size: str,
    thinking_level: ThinkingLevel,
    timeout_ms: int = NB3_MIN_TIMEOUT_MS,
) -> tuple[Image.Image, bool]:
    """Returns `(pil_image, was_cache_hit)` backed by lossless `.png` content-addressed disk cache."""
    validated_level = validate_thinking_level(thinking_level)
    eff_cache_dir = Path(cache_dir).expanduser().resolve() if cache_dir else get_nb3_cache_dir()
    eff_cache_dir.mkdir(parents=True, exist_ok=True)
    cached_png = eff_cache_dir / f"{cache_key}.png"

    if cached_png.exists() and cached_png.stat().st_size > 0:
        with Image.open(cached_png) as im:
            im.load()
            return im.copy(), True

    active_client = client if client is not None else create_nb3_client(timeout_ms=timeout_ms)
    gen_im = _invoke_nb3_image(
        client=active_client,
        prompt=prompt,
        source_image_path=source_image_path,
        reference_image_paths=reference_image_paths,
        aspect_ratio=aspect_ratio,
        api_image_size=api_image_size,
        thinking_level=validated_level,
        timeout_ms=timeout_ms,
    )
    tmp_png = eff_cache_dir / f".tmp_{cache_key}.png"
    gen_im.save(tmp_png, "PNG", compress_level=1)
    tmp_png.replace(cached_png)
    return gen_im, False


def _save_formatted_output(
    im: Image.Image,
    out_path: Path,
    *,
    target_dims: Optional[tuple[int, int]] = None,
    output_format: OutputFormat = "jpg",
    allow_center_crop: bool = True,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    work = im.copy()
    if target_dims and work.size != target_dims:
        if allow_center_crop:
            work = ImageOps.fit(work, target_dims, method=Image.Resampling.LANCZOS)
        else:
            work = work.resize(target_dims, Image.Resampling.LANCZOS)

    exif_obj = Image.Exif()
    exif_obj[0x0131] = get_restore_software_tag()  # EXIF Software tag fallback when exiftool is absent

    if output_format == "tif" or out_path.suffix.lower() in (".tif", ".tiff"):
        work.convert("RGB").save(out_path, "TIFF", compression="tiff_lzw", exif=exif_obj.tobytes())
    else:
        work.convert("RGB").save(out_path, "JPEG", quality=95, subsampling=0, exif=exif_obj.tobytes())
    return out_path


def resolve_root_original_source(meta_src: Path, dest_dir: Optional[Path] = None) -> tuple[str, str]:
    """
    Resolves `(original_filename, original_stem)` back to the root archival scan even when
    re-restoring an existing `<OrigStem>-NN.<ext>` derivative (e.g. `76xx-03-01.jpg` -> `("76xx-03.jpg", "76xx-03")`).
    """
    src_p = Path(meta_src)
    exiftool_bin = find_binary("exiftool", required=False)
    if exiftool_bin and src_p.exists():
        res = subprocess.run(
            [exiftool_bin, "-s3", "-XMP-xmpMM:PreservedFileName", str(src_p)],
            capture_output=True,
            text=True,
            check=False,
        )
        preserved = (res.stdout or "").strip()
        if res.returncode == 0 and preserved:
            preserved_name = Path(preserved).name
            return preserved_name, Path(preserved_name).stem

    check_dir = Path(dest_dir) if dest_dir is not None else src_p.parent
    m = re.match(r"^(.+)-(\d+)$", src_p.stem)
    if m and check_dir.exists() and check_dir.is_dir():
        candidate_stem = m.group(1)
        for ext in (src_p.suffix, ".jpg", ".JPG", ".jpeg", ".tif", ".tiff", ".png"):
            if ext and (check_dir / f"{candidate_stem}{ext}").is_file():
                root_file = check_dir / f"{candidate_stem}{ext}"
                return root_file.name, candidate_stem

    return src_p.name, src_p.stem


def copy_archival_exif_metadata(
    source_meta_path: Optional[Path],
    target_path: Path,
    *,
    software_tag: Optional[str] = None,
    restored_at: Optional[dt.datetime] = None,
) -> bool:
    """
    Copies archival capture date (`DateTimeOriginal`), caption/title, GPS, location, rating/pick, and keywords
    from `source_meta_path` onto `target_path` via `exiftool`, while following Adobe Photoshop's derivative convention:
      - `XMP-xmpMM:PreservedFileName` = root original source filename
      - `IFD0:ModifyDate` ("Date Time"), `XMP-xmp:ModifyDate`, `XMP-xmp:MetadataDate` = timestamp of restoration
      - `Software` & `XMP-xmp:CreatorTool` = dynamic `AGVS Restore (<active_model_id>)`
      - Strips raw Camera Raw crop/grayscale tags (`-XMP-crs:All=`) so Lightroom does not double-crop.
    """
    eff_software_tag = (software_tag or "").strip() or get_restore_software_tag()
    exiftool_bin = find_binary("exiftool", required=False)
    if not exiftool_bin or not target_path.exists():
        return False

    now_local = (restored_at or dt.datetime.now().astimezone())
    if now_local.tzinfo is None:
        now_local = now_local.astimezone()
    exif_now = now_local.strftime("%Y:%m:%d %H:%M:%S")
    raw_tz = now_local.strftime("%z") or "+0000"
    tz_colon = f"{raw_tz[:3]}:{raw_tz[3:]}" if len(raw_tz) == 5 else "+00:00"
    xmp_now = f"{exif_now}{tz_colon}"

    if source_meta_path is not None and Path(source_meta_path).exists():
        src_p = Path(source_meta_path)
        orig_filename, _ = resolve_root_original_source(src_p, target_path.parent)
        cmd = [
            exiftool_bin,
            "-charset",
            "iptc=UTF8",
            "-charset",
            "exif=UTF8",
            "-overwrite_original",
            "-TagsFromFile",
            str(src_p),
            "-CodedCharacterSet=UTF8",
            "-DateTimeOriginal",
            "-CreateDate",
            "-DateCreated",
            "-TimeCreated",
            "-XResolution",
            "-YResolution",
            "-ResolutionUnit",
            "-GPS*",
            "-ImageDescription",
            "-Description",
            "-Caption-Abstract",
            "-Title",
            "-ObjectName",
            "-Headline",
            "-Keywords",
            "-Subject",
            "-HierarchicalSubject",
            "-Creator",
            "-Artist",
            "-Copyright",
            "-Rights",
            "-UsageTerms",
            "-Location",
            "-Sub-location",
            "-City",
            "-State",
            "-Province-State",
            "-Country",
            "-Country-PrimaryLocationName",
            "-Country-PrimaryLocationCode",
            "-Rating",
            "-Pick",
            "-Good",
            "-XMP-crs:All=",
            "-Orientation=1",
            "-n",
            f"-XMP-xmpMM:PreservedFileName={orig_filename}",
            f"-IFD0:ModifyDate={exif_now}",
            f"-XMP-xmp:ModifyDate={xmp_now}",
            f"-XMP-xmp:MetadataDate={xmp_now}",
            f"-Software={eff_software_tag}",
            f"-XMP-xmp:CreatorTool={eff_software_tag}",
            str(target_path),
            "-execute",
            "-charset",
            "iptc=UTF8",
            "-overwrite_original",
            "-Keywords-=_AGVS_Stacked_Original",
            "-Subject-=_AGVS_Stacked_Original",
            "-HierarchicalSubject-=_AGVS_Stacked_Original",
            str(target_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode == 0:
            return True

    fallback_cmd = [
        exiftool_bin,
        "-overwrite_original",
        f"-IFD0:ModifyDate={exif_now}",
        f"-XMP-xmp:ModifyDate={xmp_now}",
        f"-XMP-xmp:MetadataDate={xmp_now}",
        f"-Software={eff_software_tag}",
        f"-XMP-xmp:CreatorTool={eff_software_tag}",
        str(target_path),
    ]
    res_fb = subprocess.run(fallback_cmd, capture_output=True, text=True, check=False)
    return res_fb.returncode == 0


def build_restoration_prompt(
    mode: RestoreMode,
    era_hint: Optional[str] = None,
    candidate_index: int = 0,
    has_aspect_padding: bool = False,
    has_reference_images: bool = False,
) -> str:
    """Constructs the period-authentic, 1:1 pixel-registered, face-locked Nano Banana 3 archival prompt."""
    era_clause = ""
    if era_hint and era_hint.strip():
        assert_no_private_residence_pii(era_hint, context_label="nb3_era_hint")
        era_clause = f" Historical & subject context: {era_hint.strip()}."

    pad_clause = (
        " The thin blurred outer margin pads the scan to an exact frame ratio — keep the inner photograph "
        "at its exact pixel coordinates without shifting, zooming, or reframing."
        if has_aspect_padding
        else ""
    )

    continuity_clause = (
        " MULTI-PHOTO EVENT & WARDROBE COLOR CONTINUITY: One or more color reference or garment-swatch photos "
        "precede the target scan. For every recurring person visible in both the reference photo(s) and the target "
        "scan (or for any specific uniform/garment type matching a provided swatch and historical context), match "
        "those exact fabric/garment hues consistently (jacket/tunic, pants/trousers/jeans, sweater/collar, headwear, "
        "scarf/tie, and shoes) without bleeding that color onto other people wearing distinct outfits, and NEVER "
        "copying pose, framing, aspect ratio, or background objects from the reference photo(s) onto the target scan."
        if (has_reference_images and mode in ("restore_and_colorize", "colorize_only"))
        else ""
    )

    geometry_and_face_lock = (
        "STRICT 1:1 PIXEL REGISTRATION & FACIAL IDENTITY LOCK: "
        "Do NOT crop, zoom, reframe, stretch, tilt, or shift any subject or border. "
        "Do NOT beautify, symmetrize, smooth, age, de-age, or redraw any person's face — preserve every millimeter "
        "of the original facial proportions, natural asymmetries, eyelid folds, eye spacing, gaze direction, "
        "nose contour, lip shape, jawline, ears, eyeglasses, and expression 100% identical to the input scan, "
        "healing ONLY physical white/black dust specks and scratch lines crossing the skin. "
        "STRICT NON-HALLUCINATION IN SHADOWS: NEVER invent or add new background objects, chalkboards, windows, "
        "furniture, or scenery inside dark or underexposed background shadows — keep dark backgrounds dark and "
        "faithful to the original shadow density, faint room patterns, and film grain."
    )

    variation_clause = (
        f" Subtle authentic film color-balance variation #{candidate_index + 1} (vary tonal warmth subtly while keeping facial geometry 100% locked)."
        if candidate_index > 0
        else ""
    )

    edge_to_edge_color_rule = (
        "COMPLETE EDGE-TO-EDGE COLORIZATION (NO SEPIA FALLOFF IN BACKGROUND BOKEH): "
        "Fully colorize the entire frame from foreground to background — including out-of-focus background bokeh "
        "trees, leaves, bushes, grass, lawns, and sky — with natural, lifelike daylight 35mm film foliage greens "
        "and sky blues, never leaving blurred background vegetation in sepia, brown, or desaturated monochrome. "
        "Keep neutral wool/cotton garments (caps, berets, collars, uniforms), tree bark, pavement, and brushed "
        "metal cameras/props true to their authentic material colors without artificial color casts, neon hues, "
        "HDR contrast, or oversaturated skin tones. "
        "SOVIET & UKRAINIAN MILITARY UNIFORM COLOR ACCURACY: If any subject wears a Soviet Navy (VMF USSR / ВМФ СССР) "
        "double-breasted 6-button naval officer tunic and trousers (identifiable by collar anchor/oak-leaf embroidery, "
        "naval shoulder boards, double-breasted gold buttons, naval visor cap, or ceremonial dirk), render the wool "
        "tunic, trousers, and necktie in PURE ACHROMATIC JET BLACK (neutral deep black wool with ZERO dark-blue, "
        "navy-blue, or indigo cast — Soviet VMF dress wool was pure black, unlike Western US/Royal Navy dark blue!) "
        "with warm metallic GOLD shoulder boards (погоны), GOLD collar anchor/oak-leaf embroidery, and GOLD brass "
        "buttons (never silver/grey). Conversely, late-USSR M69/M88 Army/OVK officer parade tunics and trousers — "
        "identifiable by a WHITE DRESS SHIRT + DARK NECKTIE + GOLD OFFICER SHOULDER BOARDS (whether or not a golden "
        "parade belt is worn or visible, including seated officers in middle/back rows whose waists are hidden!) — "
        "MUST ALL be rendered uniformly in the exact same sea-wave teal-green (цвет морской волны, never olive-green "
        "and never dark navy-blue!), whereas ONLY enlisted conscripts (рядовые without white dress shirts) or "
        "field-sweater/khaki-shirt everyday uniforms are olive-khaki. "
    )

    if mode == "restore_and_colorize":
        return (
            "In-place optical darkroom archival scan clean-up and natural, full-spectrum 35mm analog film colorization. "
            "Remove physical scanning defects ONLY (dust specks, hair, vertical/diagonal white and black scratches, "
            "Newton rings, silvering, paper creases, chemical spots, halftone dots, and JPEG block noise). "
            f"{edge_to_edge_color_rule}"
            f"{geometry_and_face_lock}{continuity_clause}{pad_clause}{era_clause}{variation_clause}"
        )
    if mode == "restore_only":
        return (
            "In-place optical darkroom archival scan physical blemish removal ONLY. "
            "Remove dust specks, hair, white and black scratches, Newton rings, silvering, paper creases, "
            "and JPEG block noise while STRICTLY preserving the original monochrome black-and-white silver-gelatin "
            "tonal palette (or original color palette if already a color scan). Do NOT colorize monochrome scans. "
            f"{geometry_and_face_lock}{pad_clause}{era_clause}{variation_clause}"
        )
    if mode == "colorize_only":
        return (
            "In-place period-accurate, full-spectrum 35mm analog film colorization of this black-and-white photograph. "
            f"{edge_to_edge_color_rule}"
            f"{geometry_and_face_lock}{continuity_clause}{pad_clause}{era_clause}{variation_clause}"
        )
    raise ValueError(f"Unsupported restoration mode: {mode!r}")


def allocate_derivative_output_paths(
    dest_dir: Path,
    orig_stem: str,
    ext: str = "jpg",
    count: int = 1,
    *,
    reuse_first_if_present: bool = False,
    reserved_paths: Optional[set[Path]] = None,
) -> list[Path]:
    """
    Allocates generic, model- and mode-agnostic Photoshop-style derivative filenames (`<OrigStem>-01.<ext>`,
    `<OrigStem>-02.<ext>`, or `<OrigStem>-49.<ext>` if `-48` already exists in `dest_dir`).
    Avoids hardcoding model names (`NB3`) or operation suffixes (`_Color`) and prevents Lightroom
    metadata conflict errors caused by overwriting already-imported catalog files in place.
    """
    clean_ext = ext.lstrip(".").lower() or "jpg"
    num = max(1, int(count))
    if reuse_first_if_present and num == 1:
        first_p = dest_dir / f"{orig_stem}-01.{clean_ext}"
        if reserved_paths is not None:
            reserved_paths.add(first_p.resolve())
        return [first_p]

    seq_re = re.compile(rf"^{re.escape(orig_stem)}-(\d+)$", re.IGNORECASE)
    existing_seqs: list[int] = []
    if dest_dir.exists() and dest_dir.is_dir():
        for entry in dest_dir.iterdir():
            if entry.is_file():
                m = seq_re.match(entry.stem)
                if m:
                    existing_seqs.append(int(m.group(1)))
    if reserved_paths:
        resolved_dest = dest_dir.resolve()
        for r_path in reserved_paths:
            if r_path.parent == resolved_dest:
                m = seq_re.match(r_path.stem)
                if m:
                    existing_seqs.append(int(m.group(1)))

    start_seq = (max(existing_seqs) + 1) if existing_seqs else 1
    allocated = [dest_dir / f"{orig_stem}-{start_seq + idx:02d}.{clean_ext}" for idx in range(num)]
    if reserved_paths is not None:
        for p in allocated:
            reserved_paths.add(p.resolve())
    return allocated


# ---------------------------------------------------------------------------
# Capability 1: Archival Photo Restoration & Colorization
# ---------------------------------------------------------------------------
def restore_archival_photo(
    source_path: Path | str,
    output_dir: Optional[Path | str] = None,
    *,
    mode: RestoreMode = "restore_and_colorize",
    era_hint: Optional[str] = None,
    num_candidates: int = 1,
    target_resolution: TargetResolution = "4K",
    output_format: OutputFormat = "jpg",
    thinking_level: ThinkingLevel = "medium",
    original_metadata_source: Optional[Path | str] = None,
    reference_image_paths: Optional[Sequence[Path | str]] = None,
    apply_archive_badge: bool = False,
    archive_badge_label: str = "ARCHIVE · COLORIZED",
    reuse_existing_slot: bool = False,
    client: Optional[Any] = None,
    cache_dir: Optional[Path] = None,
) -> list[Path]:
    """
    Restores and/or colorizes an archival scan using the configured image restoration model,
    optionally conditioned on 1-3 same-event `reference_image_paths` for wardrobe & palette continuity,
    caches deterministically by SHA-256 on disk, and preserves EXIF/IPTC metadata via `exiftool`.
    """
    cfg = NB3RequestConfig(
        thinking_level=thinking_level,
        num_candidates=num_candidates,
        target_resolution=target_resolution,
        output_format=output_format,
    )
    src = Path(source_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Source archival photo not found: {src}")

    meta_src = Path(original_metadata_source).expanduser().resolve() if original_metadata_source else src
    dest_dir = Path(output_dir).expanduser().resolve() if output_dir else meta_src.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    _, orig_stem = resolve_root_original_source(meta_src, dest_dir)

    resolved_refs: list[Path] = []
    if reference_image_paths and mode in ("restore_and_colorize", "colorize_only"):
        seen_refs: set[Path] = set()
        for rp in reference_image_paths:
            cand = Path(rp).expanduser().resolve()
            if cand.is_file() and cand != src and cand != meta_src and cand not in seen_refs:
                seen_refs.add(cand)
                resolved_refs.append(cand)
            if len(resolved_refs) >= 3:
                break

    with Image.open(src) as raw_im:
        upright = ImageOps.exif_transpose(raw_im).convert("RGB")
        src_w, src_h = upright.size

    padded_im, aspect_label, pad_dims, crop_fracs = pad_image_for_exact_aspect(upright)
    has_padding = pad_dims != (src_w, src_h)
    out_dims = compute_target_dimensions(src_w, src_h, cfg.target_resolution)
    api_size = select_api_image_size(out_dims, cfg.target_resolution)
    cache_res_mode = (
        "match_source"
        if (cfg.target_resolution == "match_source_2k_cap" and max(out_dims) <= 2560)
        else cfg.target_resolution
    )
    res_token = f"{cache_res_mode}:{out_dims[0]}x{out_dims[1]}:pad{pad_dims[0]}x{pad_dims[1]}"
    src_sha = sha256_file(src)
    if resolved_refs:
        ref_digest = ",".join(sha256_file(r)[:16] for r in resolved_refs)
        src_sha = f"{src_sha}|refs:{ref_digest}"
    ext = "tif" if cfg.output_format == "tif" else "jpg"
    allocated_paths = allocate_derivative_output_paths(
        dest_dir,
        orig_stem,
        ext=ext,
        count=cfg.num_candidates,
        reuse_first_if_present=reuse_existing_slot,
    )

    outputs: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="agvs_restore_pad_") as tmp_pad_dir:
        api_input_path = src
        if has_padding:
            api_input_path = Path(tmp_pad_dir) / f"{src.stem}_padded.png"
            padded_im.save(api_input_path, "PNG", compress_level=1)

        for idx in range(cfg.num_candidates):
            prompt = build_restoration_prompt(
                mode,
                era_hint=era_hint,
                candidate_index=idx,
                has_aspect_padding=has_padding,
                has_reference_images=bool(resolved_refs),
            )
            mode_token = f"{mode}_v2pad" if idx == 0 else f"{mode}_v2pad#v{idx + 1}"
            cache_key = compute_restore_cache_key(
                source_file_sha256=src_sha,
                mode=mode_token,
                prompt=prompt,
                aspect_ratio=aspect_label,
                resolution=res_token,
            )
            gen_im, _hit = _generate_or_load_cached_image(
                cache_key=cache_key,
                cache_dir=cache_dir,
                client=client,
                prompt=prompt,
                source_image_path=api_input_path,
                reference_image_paths=resolved_refs,
                aspect_ratio=aspect_label,
                api_image_size=api_size,
                thinking_level=cfg.thinking_level,
            )

            restored_exact = unpad_restored_image(gen_im, pad_dims, crop_fracs, out_dims)
            out_file = allocated_paths[idx]
            if apply_archive_badge and mode in ("restore_and_colorize", "colorize_only"):
                stamped = composite_vintage_corner_stamp(
                    restored_exact,
                    label=archive_badge_label,
                    position="top_right",
                    accent_color=COLOR_FOREST_GREEN,
                )
                assert isinstance(stamped, Image.Image)
                _save_formatted_output(
                    stamped,
                    out_file,
                    target_dims=out_dims,
                    output_format=cfg.output_format,
                    allow_center_crop=False,
                )
            else:
                _save_formatted_output(
                    restored_exact,
                    out_file,
                    target_dims=out_dims,
                    output_format=cfg.output_format,
                    allow_center_crop=False,
                )

            copy_archival_exif_metadata(meta_src, out_file)
            outputs.append(out_file)

    return outputs


# ---------------------------------------------------------------------------
# Capability 1b: 50%-Off Gemini Batch API Bulk Archival Restoration
# ---------------------------------------------------------------------------
class BatchRestoreItem(BaseModel):
    """Single photo specification inside a multi-photo Gemini Batch API job (`client.batches.create` — 50% off)."""

    model_config = ConfigDict(extra="forbid")

    item_id: str
    source_path: str
    original_metadata_source: Optional[str] = None
    output_dir: Optional[str] = None
    mode: BatchRestoreMode = "restore_and_colorize"
    era_hint: Optional[str] = None
    num_candidates: int = Field(default=1, ge=1, le=3)
    target_resolution: TargetResolution = "match_source"
    output_format: OutputFormat = "jpg"
    thinking_level: ThinkingLevel = "minimal"
    reference_image_paths: list[str] = Field(default_factory=list)
    apply_archive_badge: bool = False
    archive_badge_label: str = "ARCHIVE · COLORIZED"

    @field_validator("thinking_level", mode="before")
    @classmethod
    def _validate_level(cls, v: Any) -> Any:
        return validate_thinking_level(str(v))


def _build_batch_jsonl_line(
    *,
    req_key: str,
    prompt: str,
    source_image_path: Path,
    reference_image_paths: Sequence[Path],
    aspect_ratio: str,
    api_image_size: str,
    thinking_level: ThinkingLevel,
    ref_b64_cache: dict[Path, str],
) -> dict[str, Any]:
    """Builds a canonical ProtoJSON `batchGenerateContent` JSONL row for `client.files.upload(..., mime_type='jsonl')`."""
    parts: list[dict[str, Any]] = []
    valid_refs = [Path(p) for p in reference_image_paths if Path(p).is_file()][:3]
    if valid_refs:
        parts.append({"text": _REF_CONTINUITY_HEADER_TEXT})
        for ref_p in valid_refs:
            resolved_ref = ref_p.resolve()
            ref_b64 = ref_b64_cache.get(resolved_ref)
            if ref_b64 is None:
                _, ref_bytes = _load_reference_image_rgb(resolved_ref)
                ref_b64 = base64.b64encode(ref_bytes).decode("ascii")
                ref_b64_cache[resolved_ref] = ref_b64
            parts.append({"inlineData": {"mimeType": "image/jpeg", "data": ref_b64}})
        parts.append({"text": _TARGET_RESTORE_HEADER_TEXT})

    src_bytes, src_mime = _encode_image_bytes_and_mime(source_image_path)
    parts.append(
        {
            "inlineData": {
                "mimeType": src_mime,
                "data": base64.b64encode(src_bytes).decode("ascii"),
            }
        }
    )
    parts.append({"text": prompt})

    return {
        "key": req_key,
        "request": {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                "thinkingConfig": {"thinkingLevel": validate_thinking_level(thinking_level).upper()},
                "imageConfig": {
                    "aspectRatio": aspect_ratio,
                    "imageSize": api_image_size,
                },
            },
        },
    }


def _extract_image_or_error_from_batch_entry(entry: dict[str, Any]) -> tuple[Optional[Image.Image], Optional[str]]:
    """Extracts `(pil_image, error_str)` from a parsed `result.jsonl` row returned by Gemini Batch API."""
    if entry.get("error"):
        err_obj = entry["error"]
        if isinstance(err_obj, dict):
            code = err_obj.get("code", "")
            status = err_obj.get("status", "")
            msg = err_obj.get("message", str(err_obj))
            return None, f"Error {code} ({status}): {msg}".strip()
        return None, str(err_obj)

    resp = entry.get("response")
    if not isinstance(resp, dict):
        return None, "Empty batch response entry"

    prompt_fb = resp.get("promptFeedback") or resp.get("prompt_feedback") or {}
    if isinstance(prompt_fb, dict) and (prompt_fb.get("blockReason") or prompt_fb.get("block_reason")):
        reason = prompt_fb.get("blockReason") or prompt_fb.get("block_reason")
        return None, f"Input blocked by safety policy ({reason} / prohibited_content)"

    candidates = resp.get("candidates") or []
    if not candidates:
        return None, f"Batch response returned zero candidates ({json.dumps(resp)[:240]})"

    cand0 = candidates[0] if isinstance(candidates[0], dict) else {}
    content = cand0.get("content") or {}
    parts = content.get("parts") or []
    for part in parts:
        if isinstance(part, dict):
            inline = part.get("inlineData") or part.get("inline_data")
            if isinstance(inline, dict) and inline.get("data"):
                return _decode_pil_from_bytes_or_b64(inline["data"]), None

    finish_reason = cand0.get("finishReason") or cand0.get("finish_reason") or "NO_IMAGE_PART"
    finish_msg = cand0.get("finishMessage") or cand0.get("finish_message") or ""
    return None, f"No image generated (finishReason={finish_reason} {finish_msg})".strip()


def _write_batch_status_file(status_file: Optional[Path], payload: dict[str, Any]) -> None:
    if status_file is None:
        return
    try:
        status_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_status = status_file.with_suffix(".tmp")
        tmp_status.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_status.replace(status_file)
    except OSError:
        pass


def restore_archival_photos_batch(
    items: Sequence[BatchRestoreItem | dict[str, Any]],
    *,
    client: Optional[Any] = None,
    cache_dir: Optional[Path] = None,
    model_id: Optional[str] = None,
    poll_interval_s: float = 5.0,
    max_requests_per_job: int = 80,
    status_file: Optional[Path | str] = None,
    cancel_flag_file: Optional[Path | str] = None,
    progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """
    Executes multi-photo archival restoration / colorization / 16:9 outpainting via Google's
    Gemini Batch API (`client.batches.create` with JSONL Files API upload — **50% token cost discount**):
      1. Pre-checks content-addressed SHA-256 disk cache so cached items incur zero API requests.
      2. Uploads uncached multimodal requests in a `.jsonl` file via `client.files.upload(..., mime_type='jsonl')`
         (avoiding the 20MB inline HTTP request/response cap on high-res image batches).
      3. Polls `client.batches.get` while updating `status_file` / `progress_callback` and honoring
         instant cancellation via `cancel_flag_file` (`client.batches.cancel`).
      4. Writes generated images atomically into the SHA-256 disk cache, unpads/formats outputs,
         copies EXIF/IPTC metadata via `exiftool`, isolates per-photo safety/API errors without aborting
         healthy photos, and cleans up temporary cloud files.
    """
    parsed_items = [
        it if isinstance(it, BatchRestoreItem) else BatchRestoreItem.model_validate(it)
        for it in items
    ]
    eff_model = (model_id or "").strip() or get_image_restore_model_id()
    eff_cache_dir = Path(cache_dir).expanduser().resolve() if cache_dir else get_nb3_cache_dir()
    eff_cache_dir.mkdir(parents=True, exist_ok=True)
    status_path = Path(status_file).expanduser().resolve() if status_file else None
    cancel_path = Path(cancel_flag_file).expanduser().resolve() if cancel_flag_file else None

    if not parsed_items:
        return {
            "status": "ok",
            "batch_api": True,
            "model_id": eff_model,
            "canceled": False,
            "total_items": 0,
            "succeeded_items": 0,
            "failed_items": 0,
            "cache_hits": 0,
            "submitted_requests": 0,
            "outputs": [],
            "items": [],
        }

    reserved_paths: set[Path] = set()
    ref_b64_cache: dict[Path, str] = {}
    item_states: list[dict[str, Any]] = []
    pending_tasks: list[dict[str, Any]] = []
    cache_hits = 0

    with tempfile.TemporaryDirectory(prefix="agvs_batch_restore_") as tmp_work_str:
        tmp_work_dir = Path(tmp_work_str)

        def _emit_status(state: str, caption: str, **extra: Any) -> None:
            info = {"state": state, "caption": caption, **extra}
            _write_batch_status_file(status_path, info)
            if progress_callback is not None:
                progress_callback(info)

        _emit_status(
            "PREPARING",
            f"AGVS Batch API (50% off): Preparing {len(parsed_items)} photo(s)...",
            total_items=len(parsed_items),
        )

        # 1. Prepare geometry, SHA-256 cache keys, and output slot reservations for every item
        for item_idx, item in enumerate(parsed_items):
            src = Path(item.source_path).expanduser().resolve()
            if not src.exists():
                item_states.append(
                    {
                        "item_id": item.item_id,
                        "status": "error",
                        "error": f"Source archival photo not found: {src}",
                        "outputs": [],
                        "candidate_slots": [],
                    }
                )
                continue

            meta_src = Path(item.original_metadata_source).expanduser().resolve() if item.original_metadata_source else src
            dest_dir = Path(item.output_dir).expanduser().resolve() if item.output_dir else meta_src.parent
            dest_dir.mkdir(parents=True, exist_ok=True)
            _, orig_stem = resolve_root_original_source(meta_src, dest_dir)
            ext = "tif" if item.output_format == "tif" else "jpg"
            allocated_paths = allocate_derivative_output_paths(
                dest_dir,
                orig_stem,
                ext=ext,
                count=item.num_candidates,
                reserved_paths=reserved_paths,
            )

            if item.mode == "outpaint_16x9":
                era_clause = ""
                if item.era_hint and item.era_hint.strip():
                    assert_no_private_residence_pii(item.era_hint, context_label="era_hint")
                    era_clause = f" Period & environment context: {item.era_hint.strip()}."
                src_sha = sha256_file(src)
                cand_slots: list[dict[str, Any]] = []
                for c_idx in range(item.num_candidates):
                    var_clause = f" Subtle background extension variation #{c_idx + 1}." if c_idx > 0 else ""
                    prompt = (
                        "Adapt and outpaint this photograph to a full widescreen 16:9 composition by naturally extending "
                        "the surrounding environmental context on the sides (matching exact stone walls, sky, architecture, "
                        "café tables, foliage, lighting direction, lens depth-of-field, and film grain). "
                        "CRITICAL SUBJECT & FACE LOCK: Keep the entire central photograph, every human face, expression, "
                        "posture, clothing, and foreground geometry 100% untouched and uncropped."
                        f"{era_clause}{var_clause}"
                    )
                    mode_token = "outpaint_16x9" if c_idx == 0 else f"outpaint_16x9#v{c_idx + 1}"
                    cache_key = compute_restore_cache_key(
                        source_file_sha256=src_sha,
                        mode=mode_token,
                        prompt=prompt,
                        aspect_ratio="16:9",
                        resolution="3840x2160",
                        model_id=eff_model,
                    )
                    req_key = f"item_{item_idx}_cand_{c_idx}"
                    cached_png = eff_cache_dir / f"{cache_key}.png"
                    slot = {
                        "req_key": req_key,
                        "cache_key": cache_key,
                        "cached_png": cached_png,
                        "out_file": allocated_paths[c_idx],
                        "meta_src": meta_src,
                        "is_outpaint": True,
                        "out_dims": (3840, 2160),
                        "output_format": item.output_format,
                        "apply_archive_badge": False,
                        "archive_badge_label": item.archive_badge_label,
                        "mode": item.mode,
                        "gen_im": None,
                        "error": None,
                    }
                    if cached_png.exists() and cached_png.stat().st_size > 0:
                        with Image.open(cached_png) as cim:
                            cim.load()
                            slot["gen_im"] = cim.copy()
                        cache_hits += 1
                    else:
                        pending_tasks.append(
                            {
                                "slot": slot,
                                "jsonl_row": _build_batch_jsonl_line(
                                    req_key=req_key,
                                    prompt=prompt,
                                    source_image_path=src,
                                    reference_image_paths=[],
                                    aspect_ratio="16:9",
                                    api_image_size="4K",
                                    thinking_level=item.thinking_level,
                                    ref_b64_cache=ref_b64_cache,
                                ),
                            }
                        )
                    cand_slots.append(slot)
                item_states.append(
                    {
                        "item_id": item.item_id,
                        "status": "pending",
                        "error": None,
                        "outputs": [],
                        "candidate_slots": cand_slots,
                    }
                )
                continue

            # Standard archival restore / colorize modes
            resolved_refs: list[Path] = []
            if item.reference_image_paths and item.mode in ("restore_and_colorize", "colorize_only"):
                seen_refs: set[Path] = set()
                for rp in item.reference_image_paths:
                    cand = Path(rp).expanduser().resolve()
                    if cand.is_file() and cand != src and cand != meta_src and cand not in seen_refs:
                        seen_refs.add(cand)
                        resolved_refs.append(cand)
                    if len(resolved_refs) >= 3:
                        break

            with Image.open(src) as raw_im:
                upright = ImageOps.exif_transpose(raw_im).convert("RGB")
                src_w, src_h = upright.size

            padded_im, aspect_label, pad_dims, crop_fracs = pad_image_for_exact_aspect(upright)
            has_padding = pad_dims != (src_w, src_h)
            out_dims = compute_target_dimensions(src_w, src_h, item.target_resolution)
            api_size = select_api_image_size(out_dims, item.target_resolution)
            cache_res_mode = (
                "match_source"
                if (item.target_resolution == "match_source_2k_cap" and max(out_dims) <= 2560)
                else item.target_resolution
            )
            res_token = f"{cache_res_mode}:{out_dims[0]}x{out_dims[1]}:pad{pad_dims[0]}x{pad_dims[1]}"
            src_sha = sha256_file(src)
            if resolved_refs:
                ref_digest = ",".join(sha256_file(r)[:16] for r in resolved_refs)
                src_sha = f"{src_sha}|refs:{ref_digest}"

            api_input_path = src
            if has_padding:
                api_input_path = tmp_work_dir / f"pad_{item_idx}_{src.stem}.png"
                padded_im.save(api_input_path, "PNG", compress_level=1)

            cand_slots = []
            for c_idx in range(item.num_candidates):
                prompt = build_restoration_prompt(
                    item.mode,
                    era_hint=item.era_hint,
                    candidate_index=c_idx,
                    has_aspect_padding=has_padding,
                    has_reference_images=bool(resolved_refs),
                )
                mode_token = f"{item.mode}_v2pad" if c_idx == 0 else f"{item.mode}_v2pad#v{c_idx + 1}"
                cache_key = compute_restore_cache_key(
                    source_file_sha256=src_sha,
                    mode=mode_token,
                    prompt=prompt,
                    aspect_ratio=aspect_label,
                    resolution=res_token,
                    model_id=eff_model,
                )
                req_key = f"item_{item_idx}_cand_{c_idx}"
                cached_png = eff_cache_dir / f"{cache_key}.png"
                slot = {
                    "req_key": req_key,
                    "cache_key": cache_key,
                    "cached_png": cached_png,
                    "out_file": allocated_paths[c_idx],
                    "meta_src": meta_src,
                    "is_outpaint": False,
                    "pad_dims": pad_dims,
                    "crop_fracs": crop_fracs,
                    "out_dims": out_dims,
                    "output_format": item.output_format,
                    "apply_archive_badge": item.apply_archive_badge,
                    "archive_badge_label": item.archive_badge_label,
                    "mode": item.mode,
                    "gen_im": None,
                    "error": None,
                }
                if cached_png.exists() and cached_png.stat().st_size > 0:
                    with Image.open(cached_png) as cim:
                        cim.load()
                        slot["gen_im"] = cim.copy()
                    cache_hits += 1
                else:
                    pending_tasks.append(
                        {
                            "slot": slot,
                            "jsonl_row": _build_batch_jsonl_line(
                                req_key=req_key,
                                prompt=prompt,
                                source_image_path=api_input_path,
                                reference_image_paths=resolved_refs,
                                aspect_ratio=aspect_label,
                                api_image_size=api_size,
                                thinking_level=item.thinking_level,
                                ref_b64_cache=ref_b64_cache,
                            ),
                        }
                    )
                cand_slots.append(slot)

            item_states.append(
                {
                    "item_id": item.item_id,
                    "status": "pending",
                    "error": None,
                    "outputs": [],
                    "candidate_slots": cand_slots,
                }
            )

        # 2. Submit uncached requests via Gemini Batch API in chunks
        was_canceled = False
        if pending_tasks:
            active_client = client if client is not None else create_nb3_client()
            chunk_size = max(1, int(max_requests_per_job))
            chunks = [pending_tasks[i : i + chunk_size] for i in range(0, len(pending_tasks), chunk_size)]
            terminal_states = {
                "JOB_STATE_SUCCEEDED",
                "JOB_STATE_FAILED",
                "JOB_STATE_CANCELLED",
                "JOB_STATE_EXPIRED",
            }

            for chunk_idx, chunk in enumerate(chunks):
                if cancel_path is not None and cancel_path.exists():
                    was_canceled = True
                    break

                chunk_label = f" (chunk {chunk_idx + 1}/{len(chunks)})" if len(chunks) > 1 else ""
                jsonl_file = tmp_work_dir / f"batch_requests_{chunk_idx}.jsonl"
                with jsonl_file.open("w", encoding="utf-8") as jf:
                    for task in chunk:
                        jf.write(json.dumps(task["jsonl_row"], ensure_ascii=False) + "\n")

                slot_by_key = {task["slot"]["req_key"]: task["slot"] for task in chunk}
                uploaded_file: Any = None
                batch_job: Any = None
                t_start = time.monotonic()

                try:
                    _emit_status(
                        "UPLOADING",
                        f"AGVS Batch API (50% off): Uploading {len(chunk)} request(s){chunk_label}...",
                        submitted_requests=len(pending_tasks),
                        cache_hits=cache_hits,
                    )
                    upload_cfg = (
                        types.UploadFileConfig(display_name=f"agvs-restore-batch-{chunk_idx}", mime_type="jsonl")
                        if (types is not None and hasattr(types, "UploadFileConfig"))
                        else {"display_name": f"agvs-restore-batch-{chunk_idx}", "mime_type": "jsonl"}
                    )
                    uploaded_file = active_client.files.upload(file=str(jsonl_file), config=upload_cfg)
                    batch_job = active_client.batches.create(
                        model=eff_model,
                        src=uploaded_file.name,
                        config={"display_name": f"agvs-restore-batch-{chunk_idx}"},
                    )
                    job_name = batch_job.name
                    state_name = getattr(batch_job.state, "name", str(batch_job.state))

                    while state_name not in terminal_states:
                        if cancel_path is not None and cancel_path.exists():
                            was_canceled = True
                            try:
                                active_client.batches.cancel(name=job_name)
                            except Exception:
                                pass
                            break

                        elapsed_s = int(round(time.monotonic() - t_start))
                        mins, secs = divmod(elapsed_s, 60)
                        elapsed_str = f"{mins}m {secs:02d}s" if mins > 0 else f"{secs}s"
                        short_state = state_name.replace("JOB_STATE_", "")
                        _emit_status(
                            state_name,
                            f"AGVS Batch API (50% off): {len(chunk)} photo(s){chunk_label} — {short_state} ({elapsed_str} elapsed)...",
                            job_name=job_name,
                            elapsed_s=elapsed_s,
                            submitted_requests=len(pending_tasks),
                            cache_hits=cache_hits,
                        )
                        time.sleep(max(0.01, float(poll_interval_s)))
                        batch_job = active_client.batches.get(name=job_name)
                        state_name = getattr(batch_job.state, "name", str(batch_job.state))

                    if was_canceled:
                        for slot in slot_by_key.values():
                            slot["error"] = "Canceled by user"
                        break

                    if state_name == "JOB_STATE_SUCCEEDED":
                        dest = getattr(batch_job, "dest", None)
                        result_file_name = getattr(dest, "file_name", None) if dest is not None else None
                        inlined_resps = getattr(dest, "inlined_responses", None) if dest is not None else None

                        if result_file_name:
                            _emit_status(
                                "DOWNLOADING",
                                f"AGVS Batch API (50% off): Downloading {len(chunk)} restored image(s){chunk_label}...",
                            )
                            raw_bytes = active_client.files.download(file=result_file_name)
                            raw_text = raw_bytes.decode("utf-8") if isinstance(raw_bytes, (bytes, bytearray)) else str(raw_bytes)
                            for line in raw_text.splitlines():
                                stripped = line.strip()
                                if not stripped:
                                    continue
                                row = json.loads(stripped)
                                r_key = str(row.get("key") or "")
                                target_slot = slot_by_key.get(r_key)
                                if target_slot is None:
                                    continue
                                pil_im, err_msg = _extract_image_or_error_from_batch_entry(row)
                                if pil_im is not None:
                                    tmp_png = eff_cache_dir / f".tmp_{target_slot['cache_key']}.png"
                                    pil_im.save(tmp_png, "PNG", compress_level=1)
                                    tmp_png.replace(target_slot["cached_png"])
                                    target_slot["gen_im"] = pil_im
                                else:
                                    target_slot["error"] = err_msg or "Unknown batch item failure"
                        elif inlined_resps:
                            ordered_slots = [task["slot"] for task in chunk]
                            for idx_r, inline_r in enumerate(inlined_resps):
                                if idx_r >= len(ordered_slots):
                                    break
                                target_slot = ordered_slots[idx_r]
                                resp_obj = getattr(inline_r, "response", None)
                                err_obj = getattr(inline_r, "error", None)
                                if resp_obj is not None:
                                    pil_im = _extract_image_from_generate_content(resp_obj)
                                    if pil_im is not None:
                                        tmp_png = eff_cache_dir / f".tmp_{target_slot['cache_key']}.png"
                                        pil_im.save(tmp_png, "PNG", compress_level=1)
                                        tmp_png.replace(target_slot["cached_png"])
                                        target_slot["gen_im"] = pil_im
                                    else:
                                        target_slot["error"] = "No image part in inline batch response"
                                else:
                                    target_slot["error"] = str(err_obj or "Empty inline batch response")

                        for slot in slot_by_key.values():
                            if slot["gen_im"] is None and not slot["error"]:
                                slot["error"] = "Missing response entry in Batch API output file"
                    else:
                        job_err = getattr(batch_job, "error", None) or f"Batch job ended in state {state_name}"
                        for slot in slot_by_key.values():
                            slot["error"] = str(job_err)
                finally:
                    if uploaded_file is not None and getattr(uploaded_file, "name", None):
                        try:
                            active_client.files.delete(name=uploaded_file.name)
                        except Exception:
                            pass
                    if batch_job is not None and getattr(batch_job, "name", None) and not was_canceled:
                        try:
                            active_client.batches.delete(name=batch_job.name)
                        except Exception:
                            pass

        # 3. Post-process unpadding, stamps, JPEG/TIFF output formatting, and EXIF/IPTC lineage
        all_outputs: list[str] = []
        item_results: list[dict[str, Any]] = []
        succeeded_count = 0
        failed_count = 0

        _emit_status(
            "FINALIZING",
            f"AGVS Batch API: Saving & embedding EXIF/IPTC metadata for {len(parsed_items)} photo(s)...",
        )

        for st in item_states:
            if st["status"] == "error":
                failed_count += 1
                item_results.append(
                    {
                        "item_id": st["item_id"],
                        "status": "error",
                        "error": st["error"],
                        "outputs": [],
                    }
                )
                continue

            saved_paths: list[str] = []
            slot_errors: list[str] = []
            for slot in st["candidate_slots"]:
                gen_im = slot["gen_im"]
                if gen_im is None:
                    slot_errors.append(str(slot["error"] or "No output generated"))
                    continue

                out_file = Path(slot["out_file"])
                if slot["is_outpaint"]:
                    _save_formatted_output(
                        gen_im,
                        out_file,
                        target_dims=(3840, 2160),
                        output_format=slot["output_format"],
                    )
                else:
                    restored_exact = unpad_restored_image(
                        gen_im,
                        slot["pad_dims"],
                        slot["crop_fracs"],
                        slot["out_dims"],
                    )
                    if slot["apply_archive_badge"] and slot["mode"] in ("restore_and_colorize", "colorize_only"):
                        stamped = composite_vintage_corner_stamp(
                            restored_exact,
                            label=slot["archive_badge_label"],
                            position="top_right",
                            accent_color=COLOR_FOREST_GREEN,
                        )
                        assert isinstance(stamped, Image.Image)
                        _save_formatted_output(
                            stamped,
                            out_file,
                            target_dims=slot["out_dims"],
                            output_format=slot["output_format"],
                            allow_center_crop=False,
                        )
                    else:
                        _save_formatted_output(
                            restored_exact,
                            out_file,
                            target_dims=slot["out_dims"],
                            output_format=slot["output_format"],
                            allow_center_crop=False,
                        )
                copy_archival_exif_metadata(slot["meta_src"], out_file)
                saved_paths.append(str(out_file))
                all_outputs.append(str(out_file))

            if saved_paths:
                succeeded_count += 1
                item_results.append(
                    {
                        "item_id": st["item_id"],
                        "status": "ok",
                        "error": "; ".join(slot_errors) if slot_errors else None,
                        "outputs": saved_paths,
                    }
                )
            else:
                failed_count += 1
                item_results.append(
                    {
                        "item_id": st["item_id"],
                        "status": "canceled" if was_canceled else "error",
                        "error": "; ".join(slot_errors) if slot_errors else ("Canceled by user" if was_canceled else "Failed"),
                        "outputs": [],
                    }
                )

        overall_status = "canceled" if was_canceled else ("ok" if (succeeded_count > 0 or failed_count == 0) else "error")
        return {
            "status": overall_status,
            "batch_api": True,
            "model_id": eff_model,
            "canceled": was_canceled,
            "total_items": len(parsed_items),
            "succeeded_items": succeeded_count,
            "failed_items": failed_count,
            "cache_hits": cache_hits,
            "submitted_requests": len(pending_tasks),
            "outputs": all_outputs,
            "items": item_results,
            "error": item_results[0]["error"] if (overall_status == "error" and item_results) else None,
        }


# ---------------------------------------------------------------------------
# Capability 2: 4K 16:9 Hero Flashback Outpainting
# ---------------------------------------------------------------------------
def outpaint_still_to_16x9(
    source_path: Path | str,
    output_path: Optional[Path | str] = None,
    *,
    output_dir: Optional[Path | str] = None,
    era_hint: Optional[str] = None,
    num_candidates: int = 1,
    output_format: OutputFormat = "jpg",
    thinking_level: ThinkingLevel = "medium",
    original_metadata_source: Optional[Path | str] = None,
    client: Optional[Any] = None,
    cache_dir: Optional[Path] = None,
) -> Path | list[Path]:
    """
    Outpaints a `4:3`, `1:1`, or `9:16` archival/hero still to `16:9` 4K (`3840x2160`)
    using Nano Banana 3 aspect-ratio adaptation while keeping central subjects and faces 100% untouched.
    Returns `Path` when `num_candidates == 1` and `output_path` is provided (or single candidate),
    or `list[Path]` when `num_candidates > 1`.
    """
    cfg = NB3RequestConfig(
        thinking_level=thinking_level,
        num_candidates=num_candidates,
        target_resolution="4K",
        output_format=output_format,
    )
    src = Path(source_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Source still not found for 16:9 outpainting: {src}")

    meta_src = Path(original_metadata_source).expanduser().resolve() if original_metadata_source else src
    src_sha = sha256_file(src)
    ext = "tif" if cfg.output_format == "tif" else "jpg"
    dest_dir = Path(output_dir).expanduser().resolve() if output_dir else meta_src.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    _, orig_stem = resolve_root_original_source(meta_src, dest_dir)
    allocated_paths = (
        [Path(output_path).expanduser().resolve()]
        if (output_path is not None and cfg.num_candidates == 1)
        else allocate_derivative_output_paths(dest_dir, orig_stem, ext=ext, count=cfg.num_candidates)
    )

    era_clause = ""
    if era_hint and era_hint.strip():
        assert_no_private_residence_pii(era_hint, context_label="era_hint")
        era_clause = f" Period & environment context: {era_hint.strip()}."

    results: list[Path] = []
    for idx in range(cfg.num_candidates):
        var_clause = f" Subtle background extension variation #{idx + 1}." if idx > 0 else ""
        prompt = (
            "Adapt and outpaint this photograph to a full widescreen 16:9 composition by naturally extending "
            "the surrounding environmental context on the sides (matching exact stone walls, sky, architecture, "
            "café tables, foliage, lighting direction, lens depth-of-field, and film grain). "
            "CRITICAL SUBJECT & FACE LOCK: Keep the entire central photograph, every human face, expression, "
            "posture, clothing, and foreground geometry 100% untouched and uncropped."
            f"{era_clause}{var_clause}"
        )
        mode_token = "outpaint_16x9" if idx == 0 else f"outpaint_16x9#v{idx + 1}"
        cache_key = compute_restore_cache_key(
            source_file_sha256=src_sha,
            mode=mode_token,
            prompt=prompt,
            aspect_ratio="16:9",
            resolution="3840x2160",
        )
        gen_im, _hit = _generate_or_load_cached_image(
            cache_key=cache_key,
            cache_dir=cache_dir,
            client=client,
            prompt=prompt,
            source_image_path=src,
            aspect_ratio="16:9",
            api_image_size="4K",
            thinking_level=cfg.thinking_level,
        )

        out_file = allocated_paths[idx]
        _save_formatted_output(gen_im, out_file, target_dims=(3840, 2160), output_format=cfg.output_format)
        copy_archival_exif_metadata(meta_src, out_file)
        results.append(out_file)

    return results[0] if cfg.num_candidates == 1 else results


# ---------------------------------------------------------------------------
# Capability 3: 2.5D Layer-Decomposed "Living Memory" Parallax
# ---------------------------------------------------------------------------
def _prepare_16x9_canvas_for_video(
    src_path: Path,
    *,
    seq_w: int = 3840,
    seq_h: int = 2160,
    full_bleed: bool = False,
) -> Image.Image:
    """Prepares an upright 3840x2160 RGB canvas (either full-bleed cover fit or tasteful blurred backdrop)."""
    with Image.open(src_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im).convert("RGB")
    iw, ih = im.size
    aspect_diff = abs((iw / max(1, ih)) - (seq_w / max(1, seq_h)))
    if full_bleed or aspect_diff <= 0.12:
        return ImageOps.fit(im, (seq_w, seq_h), method=Image.Resampling.LANCZOS)

    bg_low = ImageOps.fit(im, (960, 540), method=Image.Resampling.BILINEAR)
    bg_low = bg_low.filter(ImageFilter.GaussianBlur(radius=22))
    bg_low = ImageEnhance.Brightness(bg_low).enhance(0.62)
    canvas = bg_low.resize((seq_w, seq_h), Image.Resampling.BICUBIC)
    fit_s = min((seq_w - 128) / max(1, iw), (seq_h - 64) / max(1, ih))
    fw, fh = max(2, int(round(iw * fit_s))), max(2, int(round(ih * fit_s)))
    fg = im.resize((fw, fh), Image.Resampling.LANCZOS)
    canvas.paste(fg, ((seq_w - fw) // 2, (seq_h - fh) // 2))
    return canvas


def _extract_soft_foreground_rgba(
    hero_rgb: Image.Image,
    matte_or_rgba: Image.Image,
) -> Image.Image:
    """
    Extracts exact face-locked pixels from `hero_rgb` using Nano Banana 3's semantic foreground matte
    (or native RGBA alpha channel), applying a gentle 3px Gaussian feather so 2.5D drift never warps faces.
    """
    w, h = hero_rgb.size
    resized_m = matte_or_rgba.resize((w, h), Image.Resampling.LANCZOS)
    if resized_m.mode == "RGBA":
        alpha = resized_m.getchannel("A")
        extrema = alpha.getextrema()
        if extrema and extrema[0] < 245 and extrema[1] > 10:
            soft_alpha = alpha.filter(ImageFilter.GaussianBlur(radius=2.5))
            rgba = hero_rgb.convert("RGBA")
            rgba.putalpha(soft_alpha)
            return rgba

    gray = resized_m.convert("L")
    lo, hi = gray.getextrema()
    if hi - lo < 12:
        # Safe centered subject vignette fallback if a mock returns a uniform test image
        mask = Image.new("L", (w, h), 0)
        from PIL import ImageDraw

        d = ImageDraw.Draw(mask)
        d.ellipse([int(w * 0.22), int(h * 0.12), int(w * 0.78), int(h * 0.94)], fill=255)
        soft_alpha = mask.filter(ImageFilter.GaussianBlur(radius=28))
    else:
        # Contrast-stretch matte around midpoint and feather 2.5px
        stretched = ImageOps.autocontrast(gray, cutoff=1)
        soft_alpha = stretched.filter(ImageFilter.GaussianBlur(radius=2.5))

    rgba = hero_rgb.convert("RGBA")
    rgba.putalpha(soft_alpha)
    return rgba


def render_living_parallax_clip(
    source_path: Path | str,
    output_mp4: Path | str,
    *,
    duration_s: float = 4.5,
    era_hint: Optional[str] = None,
    thinking_level: ThinkingLevel = "high",
    fg_drift_pct: float = 4.5,
    bg_drift_pct: float = 2.0,
    outpaint_16x9: bool = True,
    client: Optional[Any] = None,
    cache_dir: Optional[Path] = None,
) -> Path:
    """
    Uses Nano Banana 3 (`thinking_level="high"`) foreground/background layer decomposition plus FFmpeg
    to render a smooth `3840x2160` 30fps `.mp4` clip with differential camera drift
    (`foreground +4.5%` vs `background +2.0%`) while locking exact human face pixels without warping.
    """
    validated_level = validate_thinking_level(thinking_level)
    if duration_s <= 0.2:
        raise ValueError(f"duration_s must be > 0.2s, got {duration_s}")

    src = Path(source_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"Source still not found for living parallax: {src}")
    out_mp4 = Path(output_mp4).expanduser().resolve()
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    eff_cache_dir = Path(cache_dir).expanduser().resolve() if cache_dir else get_nb3_cache_dir()
    eff_cache_dir.mkdir(parents=True, exist_ok=True)

    src_sha = sha256_file(src)
    clip_cache_key = compute_nb3_cache_key(
        source_file_sha256=src_sha,
        mode=f"living_parallax_mp4:{validated_level}:fg{fg_drift_pct:.2f}:bg{bg_drift_pct:.2f}:op{int(outpaint_16x9)}",
        prompt=era_hint or "",
        aspect_ratio="16:9",
        resolution=f"3840x2160@{duration_s:.2f}s",
    )
    cached_mp4 = eff_cache_dir / f"{clip_cache_key}.mp4"
    if cached_mp4.exists() and cached_mp4.stat().st_size > 10_000:
        if cached_mp4.resolve() != out_mp4.resolve():
            shutil.copy2(cached_mp4, out_mp4)
        return out_mp4

    with Image.open(src) as raw_im:
        sw, sh = ImageOps.exif_transpose(raw_im).size
    needs_outpaint = outpaint_16x9 and abs((sw / max(1, sh)) - (16.0 / 9.0)) > 0.12

    work_dir = eff_cache_dir / f"layers_{src_sha[:16]}"
    work_dir.mkdir(parents=True, exist_ok=True)
    hero_jpg = work_dir / "hero_16x9.jpg"
    if needs_outpaint:
        outpaint_still_to_16x9(
            src,
            output_path=hero_jpg,
            era_hint=era_hint,
            thinking_level=validated_level,
            client=client,
            cache_dir=eff_cache_dir,
        )
    else:
        hero_canvas = _prepare_16x9_canvas_for_video(src, full_bleed=True)
        hero_canvas.save(hero_jpg, "JPEG", quality=96, subsampling=0)

    hero_sha = sha256_file(hero_jpg)
    bg_prompt = (
        "Layer decomposition — clean background plate ONLY: Remove the foreground human subjects and central "
        "foreground objects from this exact 16:9 frame, and seamlessly reconstruct the occluded background "
        "architecture, walls, furniture, foliage, and sky with matching film grain, lighting, and perspective. "
        "Keep all surrounding background geometry 100% aligned with the reference image."
    )
    bg_key = compute_nb3_cache_key(
        source_file_sha256=hero_sha,
        mode="living_parallax_bg_plate",
        prompt=bg_prompt,
        aspect_ratio="16:9",
        resolution="3840x2160",
    )
    bg_im, _ = _generate_or_load_cached_image(
        cache_key=bg_key,
        cache_dir=eff_cache_dir,
        client=client,
        prompt=bg_prompt,
        source_image_path=hero_jpg,
        aspect_ratio="16:9",
        api_image_size="4K",
        thinking_level=validated_level,
    )

    fg_mask_prompt = (
        "Layer decomposition — high-precision foreground subject alpha matte: Output a pure black-and-white "
        "segmentation silhouette mask aligned pixel-for-pixel with this exact 16:9 image, where all foreground "
        "people and immediate foreground subjects are pure white (#FFFFFF) and the distant background is pure "
        "black (#000000), preserving crisp hair, eyeglass, and shoulder contours."
    )
    fg_key = compute_nb3_cache_key(
        source_file_sha256=hero_sha,
        mode="living_parallax_fg_matte",
        prompt=fg_mask_prompt,
        aspect_ratio="16:9",
        resolution="3840x2160",
    )
    fg_matte_im, _ = _generate_or_load_cached_image(
        cache_key=fg_key,
        cache_dir=eff_cache_dir,
        client=client,
        prompt=fg_mask_prompt,
        source_image_path=hero_jpg,
        aspect_ratio="16:9",
        api_image_size="2K",
        thinking_level=validated_level,
    )

    with Image.open(hero_jpg) as h_im:
        hero_rgb = h_im.convert("RGB").resize((3840, 2160), Image.Resampling.LANCZOS)
    bg_rgb = ImageOps.fit(bg_im.convert("RGB"), (3840, 2160), method=Image.Resampling.LANCZOS)
    fg_rgba = _extract_soft_foreground_rgba(hero_rgb, fg_matte_im)

    bg_png = work_dir / "bg_plate_3840x2160.png"
    fg_png = work_dir / "fg_layer_3840x2160.png"
    bg_rgb.save(bg_png, "PNG", compress_level=1)
    fg_rgba.save(fg_png, "PNG", compress_level=1)

    total_frames = max(6, int(round(duration_s * 30)))
    bg_rate = (float(bg_drift_pct) / 100.0) / max(1, total_frames - 1)
    fg_rate = (float(fg_drift_pct) / 100.0) / max(1, total_frames - 1)

    ffmpeg_bin = find_binary("ffmpeg", required=True)
    assert ffmpeg_bin is not None
    vf = (
        f"[0:v]scale=5760:3240:flags=lanczos,"
        f"zoompan=z='1.0+{bg_rate:.8f}*on':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={total_frames}:s=3840x2160:fps=30,format=rgba[bg];"
        f"[1:v]scale=5760:3240:flags=lanczos,"
        f"zoompan=z='1.0+{fg_rate:.8f}*on':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={total_frames}:s=3840x2160:fps=30,format=rgba[fg];"
        f"[bg][fg]overlay=0:0:format=auto,format=yuv420p[vout]"
    )
    cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        str(bg_png),
        "-i",
        str(fg_png),
        "-f",
        "lavfi",
        "-t",
        f"{total_frames / 30.0:.4f}",
        "-i",
        "anullsrc=channel_layout=stereo:sample_rate=48000",
        "-filter_complex",
        vf,
        "-map",
        "[vout]",
        "-map",
        "2:a:0",
        "-frames:v",
        str(total_frames),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-colorspace",
        "bt709",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-shortest",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    shutil.copy2(out_mp4, cached_mp4)
    return out_mp4


# ---------------------------------------------------------------------------
# Capability 4: Warm Vintage Conceptual Story Illustrations
# ---------------------------------------------------------------------------
def generate_vintage_story_illustration(
    prompt: str,
    output_path: Path | str,
    *,
    subject_reference_path: Optional[Path | str] = None,
    era_or_style: Optional[str] = None,
    stamp_label: Optional[str] = "AGVS ILLUSTRATED RECONSTRUCTION",
    stamp_position: str = "top_right",
    thinking_level: ThinkingLevel = "medium",
    variation_index: int = 0,
    client: Optional[Any] = None,
    cache_dir: Optional[Path] = None,
) -> Path:
    """
    Synthesizes a 4K `16:9` (`3840x2160`) AGVS Warm Vintage Editorial Illustration / Cutaway Infographic
    for off-camera story beats, keeping pixels free of long language-specific paragraphs (preserving
    `0.2s` lossless `universal_4k_remux`) and compositing an honest `AGVS ILLUSTRATED RECONSTRUCTION` corner stamp.
    When `subject_reference_path` is provided, locks pen-and-ink rider likeness, athletic physique, and kit/bike
    to the real reference photo; when omitted, bans invented generic human faces in favor of object/gear/cockpit cutaways.
    """
    validated_level = validate_thinking_level(thinking_level)
    clean_story_prompt = (prompt or "").strip()
    if not clean_story_prompt:
        raise ValueError("generate_vintage_story_illustration requires a non-empty story prompt.")

    assert_no_private_residence_pii(clean_story_prompt, context_label="nb3_conceptual_illustration.prompt")
    if era_or_style:
        assert_no_private_residence_pii(era_or_style, context_label="nb3_conceptual_illustration.era_or_style")

    ref_path: Optional[Path] = None
    ref_sha = "text_only"
    if subject_reference_path:
        cand_ref = Path(subject_reference_path).expanduser().resolve()
        if not cand_ref.exists():
            raise FileNotFoundError(f"subject_reference_path does not exist: {cand_ref}")
        ref_path = cand_ref
        ref_sha = sha256_file(ref_path)
        likeness_clause = (
            " LIKENESS LOCK: Use the attached reference photograph strictly to match the real cyclist's "
            "lean athletic road-racer build, facial features, eyewear/helmet, jersey, and bike in pen-and-ink linework "
            "(never draw an out-of-shape or generic stranger caricature)."
        )
    else:
        likeness_clause = (
            " NO INVENTED FACES RULE: No human portrait reference is attached, so DO NOT draw a close-up human face "
            "or generic cartoon stranger pretending to be the narrator—illustrate via gear/nutrition/mechanical objects, "
            "cockpit handlebars/hands, route diagrams, or distant silhouette geometry only."
        )

    era_clause = f" Era / sub-style note: {era_or_style.strip()}." if (era_or_style and era_or_style.strip()) else ""
    var_clause = f" Compositional variation #{variation_index + 1}." if variation_index > 0 else ""
    full_prompt = (
        f"{WARM_VINTAGE_ILLUSTRATION_STYLE_DIRECTIVE}{likeness_clause} "
        f"Story beat to illustrate visually: {clean_story_prompt}.{era_clause}{var_clause}"
    )

    mode_token = "vintage_story_illustration" if variation_index == 0 else f"vintage_story_illustration#v{variation_index + 1}"
    cache_key = compute_nb3_cache_key(
        source_file_sha256=ref_sha,
        mode=mode_token,
        prompt=full_prompt,
        aspect_ratio="16:9",
        resolution="3840x2160",
    )
    gen_im, _hit = _generate_or_load_cached_image(
        cache_key=cache_key,
        cache_dir=cache_dir,
        client=client,
        prompt=full_prompt,
        source_image_path=ref_path,
        aspect_ratio="16:9",
        api_image_size="4K",
        thinking_level=validated_level,
    )

    fitted = ImageOps.fit(gen_im, (3840, 2160), method=Image.Resampling.LANCZOS)
    out_file = Path(output_path).expanduser().resolve()
    if stamp_label and stamp_label.strip():
        stamped = composite_vintage_corner_stamp(
            fitted,
            label=stamp_label.strip(),
            position=stamp_position,
            accent_color=COLOR_CRIMSON,
        )
        assert isinstance(stamped, Image.Image)
        return _save_formatted_output(stamped, out_file, target_dims=(3840, 2160), output_format="jpg")
    return _save_formatted_output(fitted, out_file, target_dims=(3840, 2160), output_format="jpg")


# ---------------------------------------------------------------------------
# Lightroom Sibling Auto-Discovery & "Memory Dissolve" Composite Clip Builder
# ---------------------------------------------------------------------------
def _matches_16x9_aspect(path: Path) -> bool:
    try:
        with Image.open(path) as im:
            w, h = im.size
            return h > 0 and abs((w / float(h)) - (16.0 / 9.0)) <= 0.10
    except Exception:
        return False


def find_lightroom_restored_sibling(
    source_path: Path | str,
    *,
    kind: Literal["color", "restored_bw", "16x9"] = "color",
    extra_search_dirs: Sequence[Path] = (),
) -> Optional[Path]:
    """
    Discovers an existing Lightroom/Photoshop/AGVS restored derivative for `source_path`
    (e.g. `76xx-05.jpg` -> `76xx-05-48.jpg` / `76xx-05-01.jpg`, `IMG_0042-Edit.jpg`, or legacy
    `IMG_0042_NB3_Color.jpg`), picking the highest `-NN` derivative so `/build-timeline` makes
    zero redundant API calls.
    """
    src = Path(source_path)
    stem = src.stem
    allowed_exts = {".jpg", ".jpeg", ".tif", ".tiff"}
    seq_re = re.compile(rf"^{re.escape(stem)}-(\d+)$", re.IGNORECASE)

    legacy_tag = {
        "color": ("_AGVS_Color", "_NB3_Color", "-Edit"),
        "restored_bw": ("_AGVS_Restored", "_NB3_Restored", "-Edit"),
        "16x9": ("_AGVS_16x9", "_NB3_16x9", "_16x9"),
    }[kind]
    legacy_stems = tuple(
        s.casefold()
        for t in legacy_tag
        for s in (f"{stem}{t}", f"{stem}{t}_v1")
    )

    search_dirs: list[Path] = []
    for d in (src.parent, src.parent / "archival", *extra_search_dirs):
        if d and d not in search_dirs:
            search_dirs.append(d)

    for folder in search_dirs:
        if not folder.exists() or not folder.is_dir():
            continue
        entries = [
            e
            for e in sorted(folder.iterdir())
            if e.is_file() and e.suffix.lower() in allowed_exts and e.resolve() != src.resolve()
        ]
        # 1. Prefer highest numbered `<OrigStem>-NN.<ext>` derivative (e.g. 76xx-05-48.jpg, IMG_0042-02.jpg)
        numbered_hits: list[tuple[int, Path]] = []
        for entry in entries:
            m = seq_re.match(entry.stem)
            if m:
                if kind == "16x9" and not _matches_16x9_aspect(entry):
                    continue
                numbered_hits.append((int(m.group(1)), entry))
        if numbered_hits:
            numbered_hits.sort(key=lambda pair: pair[0], reverse=True)
            return numbered_hits[0][1]

        # 2. Backward-compatible check for explicit suffix tags (`-Edit`, `_AGVS_*`, `_NB3_*`)
        for c_stem in legacy_stems:
            for entry in entries:
                if entry.stem.casefold() == c_stem:
                    return entry
    return None


find_lightroom_nb3_sibling = find_lightroom_restored_sibling


def build_memory_dissolve_plan(
    original_path: Path,
    color_path: Path,
    output_mp4: Path,
    duration_s: float,
    *,
    used_lightroom_sibling: bool = False,
    zoom_pct: float = 4.2,
) -> dict[str, Any]:
    """
    Computes deterministic timing & FFmpeg filtergraph parameters for an archival `"memory_dissolve"` cut:
      - Holds authentic original B&W scan for first ~30% (`1.0s–1.3s` on standard cuts)
      - Smoothly cross-dissolves (`xfade=transition=fade:duration=1.0`) into face-locked restored color
      - Applies a single unified Ken Burns drift across both layers with exact `duration_s` frame count
    """
    dur = float(duration_s)
    if dur <= 0.0:
        raise ValueError(f"Memory dissolve cut duration must be > 0, got {dur}")

    total_frames = max(6, int(round(dur * 30)))
    exact_dur_s = total_frames / 30.0

    if exact_dur_s >= 2.8:
        hold_bw_s = min(1.3, max(1.0, round(exact_dur_s * 0.30, 2)))
        xfade_dur_s = min(1.0, round(max(0.4, (exact_dur_s - hold_bw_s) * 0.55), 2))
    else:
        hold_bw_s = round(exact_dur_s * 0.30, 2)
        xfade_dur_s = round(max(0.2, exact_dur_s * 0.35), 2)

    if hold_bw_s + xfade_dur_s >= exact_dur_s - 0.10:
        xfade_dur_s = max(0.15, round((exact_dur_s - hold_bw_s) * 0.6, 2))

    stream0_dur_s = round(hold_bw_s + xfade_dur_s, 4)
    stream1_dur_s = round(max(xfade_dur_s + 0.05, exact_dur_s - hold_bw_s), 4)
    color_tail_s = round(max(0.0, exact_dur_s - hold_bw_s - xfade_dur_s), 4)
    zoom_rate = (float(zoom_pct) / 100.0) / max(1, total_frames - 1)

    filter_complex = (
        f"[0:v]fps=30,format=rgba,trim=duration={stream0_dur_s:.4f},setpts=PTS-STARTPTS[bw];"
        f"[1:v]fps=30,format=rgba,trim=duration={stream1_dur_s:.4f},setpts=PTS-STARTPTS[col];"
        f"[bw][col]xfade=transition=fade:duration={xfade_dur_s:.4f}:offset={hold_bw_s:.4f}[xf];"
        f"[xf]scale=5760:3240:flags=lanczos,"
        f"zoompan=z='1.0+{zoom_rate:.8f}*on':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d=1:s=3840x2160:fps=30,format=yuv420p[vout]"
    )

    return {
        "original_path": original_path,
        "color_path": color_path,
        "output_mp4": output_mp4,
        "used_lightroom_sibling": bool(used_lightroom_sibling),
        "hold_bw_s": hold_bw_s,
        "xfade_dur_s": xfade_dur_s,
        "color_tail_s": color_tail_s,
        "stream0_dur_s": stream0_dur_s,
        "stream1_dur_s": stream1_dur_s,
        "total_dur_s": round(exact_dur_s, 4),
        "total_frames": total_frames,
        "ffmpeg_filter_complex": filter_complex,
    }


def render_memory_dissolve_clip(
    original_path: Path | str,
    output_mp4: Path | str,
    duration_s: float,
    *,
    color_path: Optional[Path | str] = None,
    era_hint: Optional[str] = None,
    outpaint_16x9: bool = False,
    extra_search_dirs: Sequence[Path] = (),
    thinking_level: ThinkingLevel = "medium",
    skip_encode: bool = False,
    client: Optional[Any] = None,
    cache_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """
    Resolves or generates the restored color twin for `original_path` (preferring an existing Lightroom
    `<stem>_NB3_Color.jpg`/`.tif` sibling with zero API calls), then renders the 4K 30fps V1
    Memory Dissolve `.mp4` clip matching `duration_s`.
    """
    orig = Path(original_path).expanduser().resolve()
    if not orig.exists():
        raise FileNotFoundError(f"Original archival photo not found for memory_dissolve: {orig}")
    out_mp4 = Path(output_mp4).expanduser().resolve()
    gen_dir = out_mp4.parent
    gen_dir.mkdir(parents=True, exist_ok=True)

    used_sibling = False
    resolved_color: Path
    if color_path is not None and Path(color_path).exists():
        resolved_color = Path(color_path).expanduser().resolve()
        used_sibling = True
    else:
        sibling = find_lightroom_nb3_sibling(orig, kind="color", extra_search_dirs=(*extra_search_dirs, gen_dir))
        if sibling is not None:
            resolved_color = sibling.resolve()
            used_sibling = True
        else:
            generated = restore_archival_photo(
                orig,
                output_dir=gen_dir,
                mode="restore_and_colorize",
                era_hint=era_hint,
                num_candidates=1,
                target_resolution="4K",
                output_format="jpg",
                thinking_level=thinking_level,
                reuse_existing_slot=True,
                client=client,
                cache_dir=cache_dir,
            )
            resolved_color = generated[0]

    plan = build_memory_dissolve_plan(
        original_path=orig,
        color_path=resolved_color,
        output_mp4=out_mp4,
        duration_s=duration_s,
        used_lightroom_sibling=used_sibling,
    )
    if skip_encode:
        return plan

    orig_sha = sha256_file(orig)[:16]
    col_sha = sha256_file(resolved_color)[:16]
    sig = hashlib.sha256(
        f"{orig_sha}:{col_sha}:{plan['total_frames']}:{int(outpaint_16x9)}".encode("utf-8")
    ).hexdigest()[:16]
    sig_file = gen_dir / f".{out_mp4.stem}.sha256"
    if out_mp4.exists() and out_mp4.stat().st_size > 10_000 and sig_file.exists() and sig_file.read_text().strip() == sig:
        return plan

    bw_stage_path = gen_dir / f".stage_{orig.stem}_bw_3840x2160.jpg"
    col_stage_path = gen_dir / f".stage_{orig.stem}_col_3840x2160.jpg"

    if outpaint_16x9:
        existing_16x9 = find_lightroom_nb3_sibling(orig, kind="16x9", extra_search_dirs=(*extra_search_dirs, gen_dir))
        if existing_16x9 is not None:
            shutil.copy2(existing_16x9, col_stage_path)
        else:
            outpaint_still_to_16x9(
                resolved_color,
                output_path=col_stage_path,
                era_hint=era_hint,
                thinking_level=thinking_level,
                client=client,
                cache_dir=cache_dir,
            )
        # Derive geometrically locked monochrome plate from outpainted border + original central B&W scan
        with Image.open(col_stage_path) as col_16x9:
            mono_bg = ImageOps.grayscale(col_16x9).convert("RGB")
        mono_bg.save(bw_stage_path, "JPEG", quality=96, subsampling=0)
    else:
        bw_canvas = _prepare_16x9_canvas_for_video(orig, full_bleed=False)
        col_canvas = _prepare_16x9_canvas_for_video(resolved_color, full_bleed=False)
        bw_canvas.save(bw_stage_path, "JPEG", quality=96, subsampling=0)
        col_canvas.save(col_stage_path, "JPEG", quality=96, subsampling=0)

    ffmpeg_bin = find_binary("ffmpeg", required=True)
    assert ffmpeg_bin is not None
    cmd = [
        ffmpeg_bin,
        "-y",
        "-loop",
        "1",
        "-t",
        f"{plan['stream0_dur_s'] + 0.1:.4f}",
        "-i",
        str(bw_stage_path),
        "-loop",
        "1",
        "-t",
        f"{plan['stream1_dur_s'] + 0.1:.4f}",
        "-i",
        str(col_stage_path),
        "-f",
        "lavfi",
        "-t",
        f"{plan['total_dur_s']:.4f}",
        "-i",
        "anullsrc=channel_layout=stereo:sample_rate=48000",
        "-filter_complex",
        plan["ffmpeg_filter_complex"],
        "-map",
        "[vout]",
        "-map",
        "2:a:0",
        "-frames:v",
        str(plan["total_frames"]),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-colorspace",
        "bt709",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-shortest",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    sig_file.write_text(sig, encoding="utf-8")
    return plan
