"""Declarative 4K `.fcproj` v17 timeline assembly, zero-gap V1 continuity, Ken Burns motion, and 4K edition exports."""

from __future__ import annotations

import argparse
import array
import datetime as dt
import hashlib
import inspect
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

import agvs_core.audio_dsp as _audio_dsp_mod
import agvs_core.bookends as _bookends_mod
import agvs_core.vintage_cards as _vintage_cards_mod
from agvs_core.audio_dsp import (
    BGM_DUCK_RAMP_S,
    DEFAULT_BGM_DUCK_DB,
    DEFAULT_BGM_RIDING_DB,
    MAX_BGM_DUCKED_LUFS,
    MAX_BGM_RIDING_LUFS,
    build_broadcast_audio_mixes,
    calculate_bgm_gains,
    compute_bgm_dynamic_lift_curve,
    detect_stem_speech_subwindows,
    get_audio_duration,
    merge_speech_windows,
    prepare_boosted_dialog_stems,
    prepare_paced_voiceovers,
    resolve_sfx_start_s,
)
from agvs_core.bookends import generate_project_bookends
from agvs_core.camera_color_match import (
    build_camera_lumetri_effect,
    build_project_lut_entry,
    compute_per_cut_scene_equalization,
    detect_camera_color_profile,
)
from agvs_core.config import (
    assert_no_private_residence_pii,
    find_binary,
    get_cache_dir,
    get_exports_dir,
    get_hot_media_dir,
    get_studio_root,
)
from agvs_core.epidemic_sound import (
    ContentIdGlobalBlockError,
    assert_no_content_id_global_block,
)
from agvs_core.filmcraft_env import verify_filmcraft_environment
from agvs_core.filmcraft_graphics import (
    build_vector_graphic_track_clip,
    is_vector_graphic_overlay,
    make_graphic_project_item,
)
from agvs_core.schemas import (
    CalibrationMediaInTimelineError,
    PlainHumanStorytellingViolationError,
    RouteContinuityError,
    assert_plain_human_storytelling,
)
from agvs_core.still_choreography import (
    STILL_PREROLL_S,
    build_ken_burns_keyframes,
    choose_ken_burns_style,
    detect_still_subjects_batch,
    ensure_polished_movie_still,
    extract_story_anchors,
    is_static_chart_or_card,
    plan_v1_transitions,
)
from agvs_core.vintage_cards import render_declarative_overlays, strip_unicode_emojis

TICKS_PER_SEC = 254016000000
PRESET_4K_MATCH_SOURCE = "Match Source – Adaptive High Bitrate"
PRESET_FLICKR_1080P_LANDSCAPE = "YouTube 1080p Full HD"
PRESET_FLICKR_1080P_PORTRAIT = "YouTube Shorts 1080×1920"

A1_BOUNDARY_FADE_S: float = float(getattr(_audio_dsp_mod, "A1_BOUNDARY_FADE_S", 0.35))
BGM_SPEECH_MERGE_GAP_S: float = float(getattr(_audio_dsp_mod, "BGM_SPEECH_MERGE_GAP_S", 2.5))
MAX_OUTRO_DIP_TO_BLACK_S: float = 0.8
MIN_OUTRO_READABLE_HOLD_S: float = 4.5
VO_PEAK_MAX_DRIFT_S: float = 3.0


class MidGopStreamCopyError(ValueError):
    """Raised when an FFmpeg subclip/overlay command attempts mid-GOP stream copy (`-c copy` / `-c:v copy`)."""


class AudioTrackDurationOverflowError(ValueError):
    """Raised when an audio track exceeds `total_v1_ticks` or fails `total_v1_ticks == max_audio_track_ticks`."""


class VOTelemetryPeakSyncError(ValueError):
    """Raised when a speed/wattage-citing VO cue lags or leads the actual telemetry peak by > `VO_PEAK_MAX_DRIFT_S`."""


class MidWordCutChopError(ValueError):
    """Raised when a closing/live-speech A1 cut terminates mid-utterance instead of a >= 0.50s silence valley."""


def sanitize_caption_text(text: str) -> str:
    """Strip emoji glyphs that fail to render in Inter font, preserving standard punctuation and accents."""
    return strip_unicode_emojis(text)


def fmt_srt_tc(sec: float) -> str:
    sec = max(0.0, float(sec))
    whole = int(sec)
    ms = int(round((sec - whole) * 1000))
    if ms >= 1000:
        whole += 1
        ms -= 1000
    hh = whole // 3600
    mm = (whole % 3600) // 60
    ss = whole % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def probe_media_dimensions(p: Path, is_still: bool) -> tuple[int, int]:
    """Probe width & height of an image or video file and enforce upright JPEG pixel orientation."""
    if is_still:
        try:
            if p.suffix.lower() in (".jpg", ".jpeg") and not p.is_symlink():
                with Image.open(p) as im:
                    ori = im.getexif().get(274, 1)
                    if ori != 1:
                        st = p.stat()
                        upright = ImageOps.exif_transpose(im)
                        exif_bytes = upright.info.get("exif")
                        save_kw: dict[str, Any] = {"quality": 95, "subsampling": 0}
                        if exif_bytes:
                            save_kw["exif"] = exif_bytes
                        upright.save(p, "JPEG", **save_kw)
                        exiftool_bin = find_binary("exiftool")
                        if exiftool_bin:
                            subprocess.run(
                                [exiftool_bin, "-overwrite_original", "-Orientation=1", "-n", str(p)],
                                check=False,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                        os.utime(p, (st.st_atime, st.st_mtime))
                        return upright.size
                    return im.size
            with Image.open(p) as im:
                return im.size
        except Exception:
            return (3840, 2160)
    try:
        ffprobe_bin = find_binary("ffprobe") or "ffprobe"
        cmd = [
            ffprobe_bin, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "json", str(p),
        ]
        info = json.loads(subprocess.check_output(cmd).decode())
        streams = info.get("streams", [])
        if streams:
            return int(streams[0].get("width", 3840)), int(streams[0].get("height", 2160))
    except Exception:
        pass
    return (3840, 2160)


def should_pillarbox_still_cut(
    cut: dict[str, Any],
    name: str,
    src_w: int,
    src_h: int,
    seq_w: int = 3840,
    seq_h: int = 2160,
) -> bool:
    """
    Article IV.2 Full-Bleed Stills Law:
    Photographic stills (4:3, 3:2, 16:10, 16:9, and 3:4 portraits) on V1 MUST render
    full-bleed edge-to-edge in 16:9 4K via `agvs_core.still_choreography`.
    Restrict `ensure_blur_pillarbox_still()` exclusively to static charts/cards
    (`is_static_chart_or_card`) or explicit `cut.get("framing") == "blur_pillarbox_strict"`.
    """
    if not bool(cut.get("is_still", False)) or bool(cut.get("outpaint_16x9", False)):
        return False
    framing = str(cut.get("framing") or "").strip().lower()
    if framing in ("full_bleed_16x9", "x3_left_viewport"):
        return False
    if framing == "blur_pillarbox_strict":
        return True
    if is_static_chart_or_card(name, src_w, src_h, seq_w=seq_w, seq_h=seq_h):
        seq_ar = seq_w / max(1, seq_h)
        src_ar = src_w / max(1, src_h)
        return framing == "blur_pillarbox" or abs(src_ar - seq_ar) > 0.05
    return False


def ensure_blur_pillarbox_still(src_path: Path, overlays_dir: Path, seq_w: int = 3840, seq_h: int = 2160) -> Path:
    """Render non-destructive composite in overlays/ with ambient blurred backdrop and uncropped photo."""
    overlays_dir.mkdir(parents=True, exist_ok=True)
    dim_sfx = "" if (seq_w, seq_h) == (3840, 2160) else f"_{seq_w}x{seq_h}"
    out_p = overlays_dir / f"pillarbox_{src_path.stem}{dim_sfx}.jpg"
    if out_p.exists() and out_p.stat().st_size > 50_000:
        return out_p

    with Image.open(src_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im).convert("RGB")

    iw, ih = im.size
    low_w, low_h = (540, 960) if seq_h > seq_w else (960, 540)
    cover_scale = max(low_w / max(1, iw), low_h / max(1, ih))
    cw, ch = max(low_w, int(round(iw * cover_scale))), max(low_h, int(round(ih * cover_scale)))
    bg_low = im.resize((cw, ch), Image.Resampling.BILINEAR)
    left = (cw - low_w) // 2
    top = (ch - low_h) // 2
    bg_low = bg_low.crop((left, top, left + low_w, top + low_h))
    bg_low = bg_low.filter(ImageFilter.GaussianBlur(radius=22))
    bg_low = ImageEnhance.Brightness(bg_low).enhance(0.62)
    canvas = bg_low.resize((seq_w, seq_h), Image.Resampling.BICUBIC).convert("RGBA")

    margin_y = 32
    margin_x = 40 if seq_h > seq_w else 64
    fit_scale = min((seq_w - 2 * margin_x) / max(1, iw), (seq_h - 2 * margin_y) / max(1, ih))
    fw = int(round(iw * fit_scale))
    fh = int(round(ih * fit_scale))
    fx = (seq_w - fw) // 2
    fy = (seq_h - fh) // 2
    fg = im.resize((fw, fh), Image.Resampling.LANCZOS)

    pad = 44
    sh = Image.new("RGBA", (fw + 2 * pad, fh + 2 * pad), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    sd.rectangle([pad - 4, pad - 4, pad + fw + 4, pad + fh + 4], fill=(15, 12, 10, 125))
    sh = sh.filter(ImageFilter.GaussianBlur(radius=18))
    canvas.alpha_composite(sh, (fx - pad + 4, fy - pad + 8))

    framed = Image.new("RGBA", (fw + 8, fh + 8), (250, 246, 238, 255))
    framed.paste(fg.convert("RGBA"), (4, 4))
    canvas.alpha_composite(framed, (fx - 4, fy - 4))

    canvas.convert("RGB").save(out_p, "JPEG", quality=95, subsampling=0)
    return out_p


def ensure_x3_left_viewport_still(src_path: Path, overlays_dir: Path) -> Path:
    """Pad a still report card (e.g. X3 Force JPEG) onto a clean 1080x1920 studio card for the left 9:16 viewport."""
    overlays_dir.mkdir(parents=True, exist_ok=True)
    out_p = overlays_dir / f"{src_path.stem}_x3vp_1080x1920.jpg"
    if out_p.exists() and out_p.stat().st_mtime >= src_path.stat().st_mtime:
        return out_p
    from PIL import Image, ImageOps

    im = ImageOps.exif_transpose(Image.open(src_path)).convert("RGB")
    iw, ih = im.size
    canvas = Image.new("RGB", (1080, 1920), (246, 246, 248))
    fit_s = min(1024.0 / max(1, iw), 1820.0 / max(1, ih))
    fw, fh = int(round(iw * fit_s)), int(round(ih * fit_s))
    fg = im.resize((fw, fh), Image.Resampling.LANCZOS)
    canvas.paste(fg, ((1080 - fw) // 2, (1920 - fh) // 2))
    canvas.save(out_p, "JPEG", quality=95, subsampling=0)
    return out_p


def build_idr_safe_seek_args(
    src_in: float,
    dur: float,
    pre_roll_s: float = 2.0,
    tail_pad_s: float = 0.5,
) -> tuple[list[str], float]:
    """
    Build two-stage IDR-keyframe-safe FFmpeg input arguments (`pre_input_args, post_decode_offset_s`).
    Pre-seeks `>= pre_roll_s` (default 2.0s) BEFORE `src_in` so 10-bit HEVC / H.264 decoders ingest
    at least 1-2 clean IDR keyframes prior to `post_decode_offset_s`, eliminating mid-GOP macroblock datamosh.
    """
    target_in = max(0.0, float(src_in))
    coarse_seek = round(max(0.0, target_in - max(0.5, float(pre_roll_s))), 3)
    accurate_offset = round(max(0.0, target_in - coarse_seek), 3)
    read_span = round(accurate_offset + max(0.05, float(dur)) + max(0.0, float(tail_pad_s)), 3)
    pre_args: list[str] = []
    if coarse_seek > 0.01:
        pre_args.extend(["-ss", f"{coarse_seek:.3f}"])
    pre_args.extend(["-t", f"{read_span:.3f}"])
    return pre_args, accurate_offset


def assert_no_mid_gop_stream_copy(cmd: list[str]) -> None:
    """
    Guardrail (QA #02): Forbid `-c copy` / `-c:v copy` / `-vcodec copy` whenever an FFmpeg command
    slices or seeks a video subclip (`-ss > 0`, `-t`, `-to`, or `trim=`). Full-stream 0.0s remuxing
    when swapping audio/subtitle tracks is allowed.
    """
    tokens = [str(tok) for tok in cmd]
    uses_video_stream_copy = False
    for i, tok in enumerate(tokens[:-1]):
        if tok in ("-c", "-codec", "-c:v", "-codec:v", "-vcodec") and tokens[i + 1].strip().lower() == "copy":
            uses_video_stream_copy = True
            break
    if not uses_video_stream_copy:
        return

    has_seek_or_trim = False
    for i, tok in enumerate(tokens[:-1]):
        if tok == "-ss":
            try:
                if float(tokens[i + 1]) > 0.001:
                    has_seek_or_trim = True
                    break
            except ValueError:
                has_seek_or_trim = True
                break
        if tok in ("-t", "-to"):
            has_seek_or_trim = True
            break
        if tok in ("-vf", "-filter:v", "-filter_complex") and "trim=" in tokens[i + 1]:
            has_seek_or_trim = True
            break
    if has_seek_or_trim:
        raise MidGopStreamCopyError(
            f"Mid-GOP `-c:v copy` subclip slicing is banned (causes HEVC/H.264 missing-I-frame datamosh): {tokens}"
        )


def extract_idr_safe_video_subclip(
    src_path: Path,
    out_path: Path,
    src_in: float,
    dur: float,
    *,
    codec: str = "hevc_videotoolbox",
    bitrate: str = "45M",
    fps: int = 30,
    rotation_deg: float = 0.0,
    pre_roll_s: float = 2.0,
    dry_run: bool = False,
) -> list[str]:
    """
    Extract a frame-accurate, closed-GOP H.264/HEVC subclip using IDR-safe pre-roll seeking
    and `trim`/`setpts=PTS-STARTPTS` (NEVER `-c copy`).
    """
    ffmpeg_bin = find_binary("ffmpeg", required=not dry_run) or "ffmpeg"
    pre_args, rel_in = build_idr_safe_seek_args(src_in, dur, pre_roll_s=pre_roll_s, tail_pad_s=0.5)
    rot = float(rotation_deg or 0.0) % 360.0
    rot_f = (
        "hflip,vflip,"
        if abs(rot - 180.0) < 1.0
        else (f"rotate={rot}*PI/180:fillcolor=black," if abs(rot) > 0.05 and abs(rot - 360.0) > 0.05 else "")
    )
    vf = f"trim=start={rel_in:.3f}:duration={dur:.3f},setpts=PTS-STARTPTS,{rot_f}fps={int(fps)},format=yuv420p"
    af = f"atrim=start={rel_in:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS"
    v_tag_args = ["-tag:v", "hvc1"] if "hevc" in codec else []
    cmd = [
        ffmpeg_bin,
        "-y",
        *pre_args,
        "-i",
        str(src_path),
        "-vf",
        vf,
        "-af",
        af,
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-c:v",
        codec,
        "-b:v",
        bitrate,
        "-g",
        str(int(fps)),
        *v_tag_args,
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-colorspace",
        "bt709",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        str(out_path),
    ]
    assert_no_mid_gop_stream_copy(cmd)
    if not dry_run:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(cmd, check=True, capture_output=True)
    return cmd


def ensure_blur_pillarbox_video(
    src_path: Path,
    src_in: float,
    dur: float,
    overlays_dir: Path,
    seq_w: int = 3840,
    seq_h: int = 2160,
) -> Path:
    """Render non-destructive 4K pillarboxed video slice in overlays/ preserving full 9:16/4:3 frame (e.g. X3 Force HUD)."""
    overlays_dir.mkdir(parents=True, exist_ok=True)
    dim_sfx = "" if (seq_w, seq_h) == (3840, 2160) else f"_{seq_w}x{seq_h}"
    tag = f"{int(round(src_in * 10)):04d}_{int(round(dur * 10)):04d}"
    out_p = overlays_dir / f"pillarbox_{src_path.stem}_{tag}{dim_sfx}.mp4"
    if out_p.exists() and out_p.stat().st_size > 100_000:
        return out_p

    ffmpeg_bin = find_binary("ffmpeg", required=True)
    pre_args, rel_in = build_idr_safe_seek_args(src_in, dur + 0.5, pre_roll_s=2.0, tail_pad_s=0.5)
    fg_h = max(2, ((seq_h - 64) // 2) * 2)
    fg_w_max = max(2, ((seq_w - 128) // 2) * 2)
    vf = (
        f"[0:v]trim=start={rel_in:.3f}:duration={dur + 0.5:.3f},setpts=PTS-STARTPTS,fps=30,split=2[bg][fg];"
        f"[bg]scale=960:540:force_original_aspect_ratio=increase,crop=960:540,"
        f"gblur=sigma=22,eq=brightness=-0.16,scale={seq_w}:{seq_h}[bgout];"
        f"[fg]scale={fg_w_max}:{fg_h}:force_original_aspect_ratio=decrease,"
        f"scale=trunc(iw/2)*2:trunc(ih/2)*2,"
        f"pad=iw+8:ih+8:4:4:color=0xFAF6EE[fgout];"
        f"[bgout][fgout]overlay=(W-w)/2:(H-h)/2:format=auto,format=yuv420p[vout]"
    )
    af = f"atrim=start={rel_in:.3f}:duration={dur + 0.5:.3f},asetpts=PTS-STARTPTS"
    cmd = [
        ffmpeg_bin, "-y",
        *pre_args,
        "-i", str(src_path),
        "-filter_complex", vf,
        "-map", "[vout]",
        "-map", "0:a?",
        "-af", af,
        "-c:v", "h264_videotoolbox",
        "-b:v", "35M",
        "-g", "30",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "192k",
        str(out_p),
    ]
    assert_no_mid_gop_stream_copy(cmd)
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return out_p


def verify_and_repair_v1_continuity(seq: dict[str, Any]) -> int:
    """
    Ensure V1 timeline items are strictly contiguous with zero black gaps or overlaps.
    Must run AFTER all clips and bookends are placed.
    """
    video_tracks = seq.get("video_tracks", [])
    if not video_tracks or not video_tracks[0].get("items"):
        return 0
    v1_items = video_tracks[0]["items"]
    v1_items.sort(key=lambda x: x.get("start", 0))

    current_ticks = 0
    repaired_gaps = 0
    for item in v1_items:
        start = item.get("start", 0)
        dur = item.get("duration", 0)
        if start != current_ticks:
            item["start"] = current_ticks
            repaired_gaps += 1
        current_ticks += dur
    return repaired_gaps


def _resolve_default_outro_duration_s() -> float:
    return float(getattr(_bookends_mod, "DEFAULT_OUTRO_DURATION_S", 5.5))


def _compute_bookends_cache_hash(bookends_cfg: dict[str, Any]) -> str:
    fn = getattr(_bookends_mod, "compute_bookends_cache_hash", None)
    if callable(fn):
        return str(fn(bookends_cfg))
    ver = str(getattr(_bookends_mod, "BOOKENDS_CACHE_VERSION", "v3.2_mobile_credits_55s"))
    return hashlib.sha256((f"{ver}:" + json.dumps(bookends_cfg, sort_keys=True)).encode("utf-8")).hexdigest()[:16]


def compute_closing_dip_to_black_ticks(
    last_clip: dict[str, Any],
    ticks_per_frame: int = TICKS_PER_SEC // 30,
) -> int:
    """
    Compute closing `dip_to_black` duration in ticks:
    - When `last_clip` is `bookend_outro*`, cap `dip_to_black` strictly to `<= MAX_OUTRO_DIP_TO_BLACK_S` (0.8s,
      targeting ~0.55s on 5.3-5.5s outros) and preserve `>= 4.5s` of 100% readable full-opacity credits
      whenever `outro_dur >= 4.7s` (without producing >0.1s trailing pitch-black frames).
    - For regular closing clips, use standard 1.5s cinema `dip_to_black`.
    """
    clip_dur_ticks = int(last_clip.get("duration", 0))
    clip_name = str(last_clip.get("name", "")).lower()
    if clip_name.startswith("bookend_outro"):
        dur_s = clip_dur_ticks / float(TICKS_PER_SEC)
        spare_after_hold_s = max(0.20, dur_s - MIN_OUTRO_READABLE_HOLD_S)
        target_cap_s = 0.55 if dur_s >= 5.05 else MAX_OUTRO_DIP_TO_BLACK_S
        fade_s = min(MAX_OUTRO_DIP_TO_BLACK_S, target_cap_s, spare_after_hold_s, max(0.20, dur_s * 0.5))
        fade_frames = max(6, min(int(round(MAX_OUTRO_DIP_TO_BLACK_S * 30)), int(round(fade_s * 30))))
        return min(clip_dur_ticks, fade_frames * ticks_per_frame)
    return min(int(1.5 * TICKS_PER_SEC), max(ticks_per_frame * 6, clip_dur_ticks // 2))


def sanitize_v1_transitions_for_clean_decode(
    v1_transitions: list[dict[str, Any]],
    v1_items: list[dict[str, Any]],
    cuts_spec: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """
    1. Upgrade auto-generated `luma_fade` transitions to smooth `cross_dissolve` (unless explicitly
       requested in `cuts_spec`), preventing luminance-threshold posterized cutout artifacts on HEVC entries.
    2. Enforce `compute_closing_dip_to_black_ticks` on the closing `dip_to_black` transition so `bookend_outro`
       credits hold at 100% legibility for `>= 4.5s`.
    """
    explicit_luma_to_ids: set[int] = set()
    if cuts_spec and len(cuts_spec) == len(v1_items):
        for idx, cut in enumerate(cuts_spec):
            tr_in = cut.get("transition_in")
            tr_name = (
                tr_in.get("effect", "")
                if isinstance(tr_in, dict)
                else (str(tr_in) if isinstance(tr_in, str) else "")
            ).strip().lower()
            if tr_name == "luma_fade":
                explicit_luma_to_ids.add(int(v1_items[idx]["id"]))

    ticks_per_frame = TICKS_PER_SEC // 30
    last_clip = v1_items[-1] if v1_items else None
    out: list[dict[str, Any]] = []
    for tr in v1_transitions:
        tr_copy = dict(tr)
        eff = dict(tr_copy.get("effect") or {})
        if eff.get("effect") == "luma_fade" and tr_copy.get("to") not in explicit_luma_to_ids:
            eff = {"effect": "cross_dissolve", "enabled": True, "params": {}}
            tr_copy["effect"] = eff
        if last_clip is not None and tr_copy.get("to") is None and eff.get("effect") == "dip_to_black":
            fade_ticks = compute_closing_dip_to_black_ticks(last_clip, ticks_per_frame=ticks_per_frame)
            last_end_ticks = int(last_clip["start"]) + int(last_clip["duration"])
            tr_copy["duration"] = fade_ticks
            tr_copy["start"] = max(int(last_clip["start"]), last_end_ticks - fade_ticks)
        out.append(tr_copy)
    return out


DEFAULT_POLAROID_SHUTTER_SFX = "10_Ticks_Clicks/tick_click_01.wav"


def ensure_polaroid_popin_shutter_sfx(
    overlays_spec: list[dict[str, Any]] | None,
    sfx_cues: list[dict[str, Any]] | None,
    *,
    vo_cues: list[dict[str, Any]] | None = None,
    boosted_dialogs: list[dict[str, Any]] | None = None,
    cuts_spec: list[dict[str, Any]] | None = None,
    studio_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Auto-inject a subtle peak-aligned shutter click on `A3` for `polaroid_popin` overlays (skipping active speech)."""
    out_sfx = [dict(s) for s in (sfx_cues or []) if isinstance(s, dict)]
    if not overlays_spec:
        return out_sfx

    root = studio_root or get_studio_root()
    shutter_file = DEFAULT_POLAROID_SHUTTER_SFX
    if not (root / "03_Audio_Library" / "02_SFX" / shutter_file).exists():
        return out_sfx

    # Build speech intervals (`vo_cues` + `boosted_dialogs`) so shutter SFX never fires over human speech (Article VI.2)
    speech_spans: list[tuple[float, float]] = []
    for vc in vo_cues or []:
        if isinstance(vc, dict) and vc.get("start_s") is not None:
            vst = float(vc["start_s"])
            speech_spans.append((vst - 0.15, vst + float(vc.get("max_dur_s", 5.0)) + 0.15))

    if cuts_spec and boosted_dialogs:
        bd_nums = {int(b["cut_num"]) for b in boosted_dialogs if isinstance(b, dict) and b.get("cut_num") is not None}
        cur_s = 0.0
        for c in cuts_spec:
            cdur = float(c.get("dur", 0.0))
            if int(c.get("cut_num", -1)) in bd_nums:
                speech_spans.append((cur_s - 0.1, cur_s + cdur + 0.1))
            cur_s += cdur

    for ov in overlays_spec:
        if not isinstance(ov, dict) or ov.get("kind") != "polaroid_popin":
            continue
        if ov.get("shutter_sfx") is False:
            continue
        st_s = round(float(ov.get("start_s", 0.0)), 2)
        if any(abs(float(s.get("start_s", -99.0)) - st_s) <= 0.40 for s in out_sfx):
            continue
        if any(sp0 <= st_s <= sp1 for sp0, sp1 in speech_spans):
            continue
        out_sfx.append({
            "file": str(ov.get("shutter_sfx_file") or shutter_file),
            "start_s": st_s,
            "gain_db": float(ov.get("shutter_gain_db", -12.0)),
            "align_peak": True,
        })
    out_sfx.sort(key=lambda s: float(s.get("start_s", 0.0)))
    return out_sfx


def clamp_bgm_tracks_to_duration(
    bgm_tracks_spec: list[dict[str, Any]] | None,
    total_v1_s: float,
) -> list[dict[str, Any]] | None:
    """Clamp declarative `bgm_tracks` windows strictly to `[0.0, total_v1_s]` so BGM never outlasts V1 video."""
    if not bgm_tracks_spec:
        return bgm_tracks_spec
    cap_s = round(max(0.1, float(total_v1_s)), 4)
    clamped: list[dict[str, Any]] = []
    for item in bgm_tracks_spec:
        if not isinstance(item, dict):
            continue
        st = max(0.0, float(item.get("start_s", 0.0)))
        if st >= cap_s - 0.03:
            continue
        ed_raw = float(item.get("end_s", cap_s))
        ed = min(ed_raw, cap_s)
        if ed - st < 0.05:
            continue
        upd = dict(item)
        upd["start_s"] = round(st, 4)
        upd["end_s"] = round(ed, 4)
        clamped.append(upd)
    if clamped and clamped[-1]["end_s"] < cap_s:
        clamped[-1]["end_s"] = cap_s
    return clamped


def clamp_and_assert_audio_tracks_to_v1(seq: dict[str, Any]) -> tuple[int, int]:
    """
    Strictly clamp all audio track items & transitions (`A1..A5`) and overlay tracks (`V2..V4`)
    to `total_v1_ticks`, align `A2` music tail exactly to `total_v1_ticks` when present, and
    assert `total_v1_ticks == max_audio_track_ticks` (or `max_audio_track_ticks <= total_v1_ticks` when un-scored).
    """
    video_tracks = seq.get("video_tracks", [])
    if not video_tracks or not video_tracks[0].get("items"):
        return (0, 0)
    verify_and_repair_v1_continuity(seq)
    v1_items = video_tracks[0]["items"]
    total_v1_ticks = int(v1_items[-1]["start"]) + int(v1_items[-1]["duration"])
    ticks_per_frame = TICKS_PER_SEC // 30

    for ov_track in video_tracks[1:]:
        kept_ov: list[dict[str, Any]] = []
        for it in ov_track.get("items", []):
            st = int(it.get("start", 0))
            if st >= total_v1_ticks:
                continue
            dur = min(int(it.get("duration", 0)), total_v1_ticks - st)
            if dur >= ticks_per_frame:
                it["duration"] = dur
                kept_ov.append(it)
        ov_track["items"] = kept_ov

    audio_tracks = seq.get("audio_tracks", [])
    has_a2_items = False
    for a_idx, atrack in enumerate(audio_tracks):
        kept_a: list[dict[str, Any]] = []
        for it in atrack.get("items", []):
            st = int(it.get("start", 0))
            if st >= total_v1_ticks:
                continue
            dur = min(int(it.get("duration", 0)), total_v1_ticks - st)
            if dur > 0:
                it["duration"] = dur
                kept_a.append(it)
        kept_a.sort(key=lambda x: int(x.get("start", 0)))
        if a_idx == 1 and kept_a:
            has_a2_items = True
            last_a2 = kept_a[-1]
            a2_end = int(last_a2["start"]) + int(last_a2["duration"])
            # Eliminate 1-3 frame rounding shortfall on A2 so total_v1_ticks == max_audio_track_ticks
            if 0 < (total_v1_ticks - a2_end) <= ticks_per_frame * 4:
                last_a2["duration"] = total_v1_ticks - int(last_a2["start"])
        atrack["items"] = kept_a

        valid_ids = {int(it["id"]) for it in kept_a if "id" in it}
        kept_tr: list[dict[str, Any]] = []
        for tr in atrack.get("transitions", []):
            frm = tr.get("from")
            to = tr.get("to")
            if frm is not None and int(frm) not in valid_ids:
                continue
            if to is not None and int(to) not in valid_ids:
                continue
            tr_st = int(tr.get("start", 0))
            if tr_st >= total_v1_ticks:
                continue
            tr_dur = min(int(tr.get("duration", 0)), total_v1_ticks - tr_st)
            if to is None and kept_a and frm == kept_a[-1].get("id"):
                last_it = kept_a[-1]
                end_t = int(last_it["start"]) + int(last_it["duration"])
                want_dur = min(int(tr.get("duration", 0)), int(last_it["duration"]))
                tr["start"] = max(int(last_it["start"]), end_t - want_dur)
                tr["duration"] = want_dur
                kept_tr.append(tr)
            elif tr_dur > 0:
                tr["duration"] = tr_dur
                kept_tr.append(tr)
        atrack["transitions"] = kept_tr

    max_audio_track_ticks = max(
        (
            int(it["start"]) + int(it["duration"])
            for trk in audio_tracks
            for it in trk.get("items", [])
        ),
        default=0,
    )
    if max_audio_track_ticks > total_v1_ticks:
        raise AudioTrackDurationOverflowError(
            f"Audio track duration ({max_audio_track_ticks} ticks) exceeds V1 duration ({total_v1_ticks} ticks)."
        )
    if has_a2_items and max_audio_track_ticks != total_v1_ticks:
        # Extend final A2 segment if an explicit short bgm_tracks end_s left a trailing silence gap before V1 EOF
        a2_items = audio_tracks[1]["items"]
        last_a2 = a2_items[-1]
        last_a2["duration"] = total_v1_ticks - int(last_a2["start"])
        for tr in audio_tracks[1].get("transitions", []):
            if tr.get("to") is None and tr.get("from") == last_a2.get("id"):
                want_dur = min(int(tr.get("duration", 0)), int(last_a2["duration"]))
                tr["start"] = max(int(last_a2["start"]), total_v1_ticks - want_dur)
                tr["duration"] = want_dur
        max_audio_track_ticks = max(
            (int(it["start"]) + int(it["duration"]) for trk in audio_tracks for it in trk.get("items", [])),
            default=0,
        )
    if has_a2_items and total_v1_ticks != max_audio_track_ticks:
        raise AudioTrackDurationOverflowError(
            f"Expected total_v1_ticks ({total_v1_ticks}) == max_audio_track_ticks ({max_audio_track_ticks})."
        )
    return total_v1_ticks, max_audio_track_ticks


def attach_bookend_cuts_if_needed(
    cuts: list[dict[str, Any]],
    bookends_cfg: dict[str, Any] | None,
    overlays_dir: Path,
    raw_dir: Path,
) -> list[dict[str, Any]]:
    """
    Attach opening (`bookend_intro_4K.mp4`) and closing (`bookend_outro_4K.mp4`) cuts when
    `bookends.enabled` is true and they are not already explicitly listed in `cuts`, and
    ensure closing `bookend_outro` holds readable credits for `>= 4.5s` (`5.5s` v3.2 default).
    """
    out = [dict(c) for c in cuts]
    if not bookends_cfg or not bookends_cfg.get("enabled", False):
        return out

    default_outro_dur = _resolve_default_outro_duration_s()
    intro_dur = float(bookends_cfg.get("intro_dur_s", bookends_cfg.get("intro_duration_s", 3.5)))
    explicit_outro_cfg = bookends_cfg.get("outro_dur_s", bookends_cfg.get("outro_duration_s"))
    outro_dur = float(explicit_outro_cfg) if explicit_outro_cfg is not None else default_outro_dur

    has_intro = bool(out and str(out[0].get("source", "")).startswith("bookend_intro"))
    has_outro = bool(out and str(out[-1].get("source", "")).startswith("bookend_outro"))

    intro_p = (
        overlays_dir / "bookend_intro_4K.mp4"
        if (overlays_dir / "bookend_intro_4K.mp4").exists()
        else (raw_dir / "bookend_intro_4K.mp4")
    )
    outro_p = (
        overlays_dir / "bookend_outro_4K.mp4"
        if (overlays_dir / "bookend_outro_4K.mp4").exists()
        else (raw_dir / "bookend_outro_4K.mp4")
    )
    intro_exists = intro_p.exists()
    outro_exists = outro_p.exists()

    # Upgrade legacy 4.5s bookend_outro cuts to v3.2 5.5s default when no explicit short outro_dur_s was requested
    if outro_exists and explicit_outro_cfg is None:
        if outro_p.stat().st_size > 50_000:
            try:
                probed_outro_s = round(float(get_audio_duration(outro_p)), 2)
            except Exception:
                probed_outro_s = 0.0
            if probed_outro_s >= 5.2:
                outro_dur = max(outro_dur, min(default_outro_dur, probed_outro_s))
                if has_outro and float(out[-1].get("dur", 0.0)) < 5.2:
                    out[-1]["dur"] = round(outro_dur, 2)
        elif has_outro and float(out[-1].get("dur", 0.0)) < default_outro_dur:
            out[-1]["dur"] = round(default_outro_dur, 2)

    if not has_intro and intro_exists:
        out.insert(0, {
            "cut_num": 1,
            "source": "bookend_intro_4K.mp4",
            "is_still": False,
            "src_in": 0.0,
            "dur": intro_dur,
            "a1_gain": -60.0,
            "hud": False,
            "desc": "AGVS Opening Bookend",
        })
    if not has_outro and outro_exists:
        out.append({
            "cut_num": len(out) + 1,
            "source": "bookend_outro_4K.mp4",
            "is_still": False,
            "src_in": 0.0,
            "dur": outro_dur,
            "a1_gain": -60.0,
            "hud": False,
            "desc": "AGVS Closing Bookend",
        })

    for idx, c in enumerate(out, 1):
        c["cut_num"] = idx
        if str(c.get("source", "")).startswith("bookend_") and not c.get("allow_bookend_audio", False):
            c["a1_gain"] = -60.0
    return out


_WHISPER_HALLUCINATION_SUBSTRINGS = (
    "dimatorzok",
    "субтитры",
    "продолжение следует",
    "подписывайтесь",
    "дякую за перегляд",
    "thanks for watching",
    "thank you for watching",
    "[blank_audio]",
    "(wind blowing)",
    "[музика]",
    "[музыка]",
    "[music]",
)


def _probe_whisper_words_and_rms_around_boundary(
    media_path: Path,
    probe_start_s: float,
    probe_span_s: float,
    *,
    cache_dir: Path | None = None,
) -> tuple[list[tuple[float, float, str]], list[tuple[float, float]]]:
    """
    Extract `[(word_start_s, word_end_s, token), ...]` (via cached or on-demand `whisper-cli -ml 1`)
    and 50ms speech-band (`240-3600 Hz`) RMS `[(t_s, rms), ...]` across `[probe_start_s, probe_start_s + probe_span_s]`.
    """
    if not media_path.exists() or probe_span_s <= 0.2:
        return ([], [])

    cache_file = (cache_dir / ".whisper_tail_boundary_cache.json") if cache_dir else None
    cache_key = f"{media_path.name}:{int(media_path.stat().st_size)}:{probe_start_s:.2f}:{probe_span_s:.2f}"
    cache_data: dict[str, Any] = {}
    if cache_file and cache_file.exists():
        try:
            cache_data = json.loads(cache_file.read_text(encoding="utf-8"))
            if cache_key in cache_data:
                entry = cache_data[cache_key]
                words_c = [(float(w[0]), float(w[1]), str(w[2])) for w in entry.get("words", [])]
                rms_c = [(float(r[0]), float(r[1])) for r in entry.get("rms", [])]
                return (words_c, rms_c)
        except Exception:
            cache_data = {}

    ffmpeg_bin = find_binary("ffmpeg", required=False)
    if not ffmpeg_bin:
        return ([], [])

    res_pcm = subprocess.run(
        [
            ffmpeg_bin,
            "-vn",
            "-i",
            str(media_path),
            "-af",
            f"atrim=start={probe_start_s:.3f}:duration={probe_span_s:.3f},asetpts=PTS-STARTPTS,highpass=f=240,lowpass=f=3600",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    rms_series: list[tuple[float, float]] = []
    if res_pcm.returncode == 0 and len(res_pcm.stdout) >= 3200:
        samples = array.array("h", res_pcm.stdout)
        sr = 16000
        win = 1600  # 100ms
        step = 800  # 50ms
        for idx in range(0, len(samples) - win + 1, step):
            chunk = samples[idx : idx + win]
            rms_v = math.sqrt(sum(int(x) * int(x) for x in chunk) / float(win))
            rms_series.append((round(probe_start_s + (idx + 0.5 * win) / float(sr), 3), round(rms_v, 2)))

    words: list[tuple[float, float, str]] = []
    whisper_bin = shutil.which("whisper-cli") or find_binary("whisper-cli", required=False)
    whisper_model = Path.home() / ".cache" / "whisper" / "ggml-large-v3-turbo.bin"
    if whisper_bin and whisper_model.exists():
        with tempfile.TemporaryDirectory(prefix="agvs_tail_whisper_") as tmpdir:
            tmp = Path(tmpdir)
            wav_p = tmp / "slice.wav"
            out_pref = tmp / "out"
            rc_w = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-vn",
                    "-i",
                    str(media_path),
                    "-af",
                    f"atrim=start={probe_start_s:.3f}:duration={probe_span_s:.3f},asetpts=PTS-STARTPTS",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    str(wav_p),
                ],
                capture_output=True,
                check=False,
            )
            if rc_w.returncode == 0 and wav_p.exists():
                subprocess.run(
                    [
                        whisper_bin,
                        "-m",
                        str(whisper_model),
                        "-f",
                        str(wav_p),
                        "-l",
                        "auto",
                        "-ml",
                        "1",
                        "-oj",
                        "-of",
                        str(out_pref),
                        "-np",
                    ],
                    capture_output=True,
                    check=False,
                )
                j_p = Path(f"{out_pref}.json")
                if j_p.exists():
                    try:
                        raw_j = json.loads(j_p.read_text(encoding="utf-8", errors="replace"))
                        full_slice_txt = "".join(str(x.get("text") or "") for x in raw_j.get("transcription", [])).lower()
                        if not any(h in full_slice_txt for h in _WHISPER_HALLUCINATION_SUBSTRINGS):
                            for tok_item in raw_j.get("transcription", []):
                                raw_tok = str(tok_item.get("text") or "")
                                clean_tok = re.sub(r"^[\s.,!?;:—–\-]+|[\s.,!?;:—–\-]+$", "", raw_tok)
                                if not clean_tok:
                                    continue
                                offs = tok_item.get("offsets") or {}
                                w_st = round(probe_start_s + float(offs.get("from", 0.0)) / 1000.0, 3)
                                w_ed = round(probe_start_s + float(offs.get("to", 0.0)) / 1000.0, 3)
                                if w_ed > w_st:
                                    words.append((w_st, w_ed, clean_tok))
                    except Exception:
                        pass

    if cache_file is not None:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_data[cache_key] = {"words": words, "rms": rms_series}
            cache_file.write_text(json.dumps(cache_data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    return (words, rms_series)


def ensure_final_speech_cut_silence_valley(
    cuts_spec: list[dict[str, Any]],
    boosted_dialogs: list[dict[str, Any]],
    *,
    raw_dir: Path | None = None,
    overlays_dir: Path | None = None,
    overlays_spec: list[dict[str, Any]] | None = None,
    live_subtitles: list[dict[str, Any]] | None = None,
    vo_cues: list[dict[str, Any]] | None = None,
    sfx_cues: list[dict[str, Any]] | None = None,
    word_timestamps_by_file: dict[str, list[dict[str, Any] | tuple[float, float, str]]] | None = None,
    rms_by_file: dict[str, list[tuple[float, float]]] | None = None,
    min_silence_hold_s: float = 0.50,
    max_extend_s: float = 4.0,
    auto_heal: bool = True,
) -> dict[str, Any]:
    """
    Guardrail (QA #03): Before cutting into `bookend_outro_4K.mp4` (or ending the final live-speech `A1` cut),
    verify via `whisper-cli` word timestamps (+ speech-band RMS) that the cut terminates in a genuine
    `>= 0.50s` post-syllable silence valley — NEVER mid-word!
    Auto-heals `cut["dur"]` (and matching `boosted_dialogs`, overlays, and subtitles) when `auto_heal=True`.
    """
    if not cuts_spec:
        return {"checked": False, "healed": False}

    bd_by_cut = {int(bd["cut_num"]): bd for bd in boosted_dialogs if "cut_num" in bd}

    target_idx: int | None = None
    for idx in range(len(cuts_spec) - 1, -1, -1):
        c = cuts_spec[idx]
        src_name = str(c.get("source", ""))
        if src_name.startswith("bookend_"):
            continue
        if bool(c.get("is_still", False)):
            continue
        cnum = int(c["cut_num"])
        a1_gain = float(c.get("a1_gain", -14.0) if c.get("a1_gain") is not None else -14.0)
        if cnum in bd_by_cut or (not c.get("silent_camera_audio", False) and a1_gain > -35.0):
            target_idx = idx
            break

    if target_idx is None:
        return {"checked": False, "healed": False}

    cut = cuts_spec[target_idx]
    cnum = int(cut["cut_num"])
    src_name = str(cut["source"])
    src_in = float(cut.get("src_in", 0.0))
    old_dur = float(cut["dur"])
    old_src_out = round(src_in + old_dur, 3)

    probe_lo = round(max(0.0, math.floor(max(0.0, old_src_out - 3.5) / 4.0) * 4.0), 2)
    probe_span = round(max(10.0, (old_src_out - probe_lo) + max_extend_s + 1.5), 1)
    # Quantize probe_span to 2.0s grid so post-heal verification reuses the exact cached probe window
    probe_span = round(math.ceil(probe_span / 2.0) * 2.0, 1)

    words: list[tuple[float, float, str]] = []
    rms_series: list[tuple[float, float]] = []

    if word_timestamps_by_file and src_name in word_timestamps_by_file:
        for item in word_timestamps_by_file[src_name]:
            if isinstance(item, dict):
                w_st = float(item.get("start_s", item.get("start", 0.0)))
                w_ed = float(item.get("end_s", item.get("end", w_st)))
                w_tx = str(item.get("word", item.get("text", ""))).strip()
            else:
                w_st, w_ed, w_tx = float(item[0]), float(item[1]), str(item[2]).strip()
            if w_tx and w_ed > w_st:
                words.append((w_st, w_ed, w_tx))
    if rms_by_file and src_name in rms_by_file:
        rms_series = [(float(t), float(r)) for t, r in rms_by_file[src_name]]

    if not words and not rms_series and raw_dir is not None:
        media_p = (
            overlays_dir / src_name
            if (overlays_dir is not None and (overlays_dir / src_name).exists())
            else (raw_dir / src_name)
        )
        words, rms_series = _probe_whisper_words_and_rms_around_boundary(
            media_p,
            probe_lo,
            probe_span,
            cache_dir=overlays_dir,
        )

    if not words and not rms_series:
        return {"checked": True, "healed": False, "cut_num": cnum}

    # Build unified active-speech intervals `[s0, s1]` across `[probe_lo, probe_lo + probe_span]`
    if rms_series:
        sorted_r = sorted(r for _, r in rms_series)
        noise_floor = max(90.0, sorted_r[max(0, int(len(sorted_r) * 0.22))])
        quiet_thresh = max(145.0, noise_floor * 1.75)
        active_thresh = max(210.0, noise_floor * 2.35)
    else:
        quiet_thresh = 0.0
        active_thresh = 0.0

    speech_spans: list[tuple[float, float]] = []
    for w_st, w_ed, _ in words:
        eff_st, eff_ed = w_st, w_ed
        if rms_series:
            in_word_active = [t_r for t_r, r in rms_series if (w_st - 0.05) <= t_r <= (w_ed + 0.05) and r >= quiet_thresh]
            if in_word_active:
                eff_st = max(w_st, min(in_word_active) - 0.04)
                eff_ed = min(w_ed, max(eff_st + 0.04, max(in_word_active) + 0.04))
            else:
                # Ignore phantom Whisper tokens emitted inside pure acoustic silence
                continue
        speech_spans.append((eff_st, eff_ed))

    if rms_series:
        for t_r, r_val in rms_series:
            if r_val >= active_thresh:
                speech_spans.append((t_r - 0.04, t_r + 0.04))

    if not speech_spans:
        return {"checked": True, "healed": False, "cut_num": cnum}

    # Merge micro-syllable gaps (< 0.14s) into continuous word/utterance islands
    speech_spans.sort(key=lambda x: x[0])
    islands: list[list[float]] = []
    for s0, s1 in speech_spans:
        if islands and s0 <= islands[-1][1] + 0.14:
            islands[-1][1] = max(islands[-1][1], s1)
        else:
            islands.append([s0, s1])

    def is_clean_valley_at(t_cand: float) -> bool:
        if t_cand < src_in + 1.0:
            return False
        for u0, u1 in islands:
            # Must not fall inside an island `[u0 - 0.08, u1]` or within `min_silence_hold_s` after `u1`
            if (u0 - 0.08) < t_cand < (u1 + min_silence_hold_s - 0.02):
                return False
        if rms_series:
            tail_vals = [r for t_r, r in rms_series if (t_cand - min_silence_hold_s + 0.06) <= t_r <= (t_cand + 0.04)]
            if tail_vals and max(tail_vals) > quiet_thresh * 1.25:
                return False
        return True

    if is_clean_valley_at(old_src_out):
        return {"checked": True, "healed": False, "cut_num": cnum, "src_out": old_src_out}

    if not auto_heal:
        raise MidWordCutChopError(
            f"Cut {cnum} ('{src_name}') chops active A1 speech at src_out={old_src_out:.2f}s without a "
            f">={min_silence_hold_s:.2f}s silence valley."
        )

    # Candidate 1 (trim stray newly-started fragment): if an utterance island started `< 0.90s` before `old_src_out`
    # right after a clean `>= min_silence_hold_s + 0.08s` silence valley `[prev_u1, curr_u0]`, snap cleanly
    # into that silence valley (`prev_u1 + 0.54s`) before the stray fragment starts!
    new_src_out: float | None = None
    for idx_u, (u0, u1) in enumerate(islands):
        if u0 <= old_src_out <= u1 + min_silence_hold_s:
            prev_u1 = islands[idx_u - 1][1] if idx_u > 0 else src_in
            gap_before = u0 - prev_u1
            into_island = old_src_out - u0
            if idx_u > 0 and 0.0 <= into_island <= 0.90 and gap_before >= (min_silence_hold_s + 0.08):
                cand_trim = round(min(u0 - 0.09, prev_u1 + max(min_silence_hold_s + 0.03, min(0.58, gap_before - 0.10))), 2)
                if cand_trim >= src_in + 1.5 and is_clean_valley_at(cand_trim):
                    new_src_out = cand_trim
                    break

    # Candidate 2 (extend forward into the first post-utterance `>= min_silence_hold_s` valley)
    if new_src_out is None:
        max_out_cap = old_src_out + max_extend_s
        for idx_u, (u0, u1) in enumerate(islands):
            if u1 + min_silence_hold_s < old_src_out - 0.05:
                continue
            nxt_u0 = islands[idx_u + 1][0] if (idx_u + 1) < len(islands) else (max_out_cap + 5.0)
            cand_ext = round(u1 + max(min_silence_hold_s + 0.05, 0.55), 2)
            if cand_ext <= nxt_u0 - 0.09 and cand_ext <= max_out_cap and is_clean_valley_at(cand_ext):
                new_src_out = cand_ext
                break
        if new_src_out is None and islands:
            last_u1 = round(min(max_out_cap, islands[-1][1] + max(min_silence_hold_s + 0.05, 0.55)), 2)
            if last_u1 > old_src_out and is_clean_valley_at(last_u1):
                new_src_out = last_u1

    if new_src_out is None or abs(new_src_out - old_src_out) < 0.03:
        return {"checked": True, "healed": False, "cut_num": cnum, "src_out": old_src_out}

    cut_start_tl_s = round(sum(float(c["dur"]) for c in cuts_spec[:target_idx]), 3)
    old_cut_end_tl_s = round(cut_start_tl_s + old_dur, 3)
    new_dur = round(max(1.0, new_src_out - src_in), 2)
    new_cut_end_tl_s = round(cut_start_tl_s + new_dur, 3)
    delta_s = round(new_dur - old_dur, 3)

    cut["dur"] = new_dur
    if cnum in bd_by_cut:
        bd = bd_by_cut[cnum]
        bd["dur"] = new_dur
        bd["protect_speech_tail"] = False
        bd.pop("stem_dur", None)

    for ov in overlays_spec or []:
        if not isinstance(ov, dict) or "start_s" not in ov:
            continue
        ov_st = float(ov["start_s"])
        ov_du = float(ov.get("dur_s", 0.0))
        if ov_st >= old_cut_end_tl_s - 0.02:
            ov["start_s"] = round(max(0.0, ov_st + delta_s), 2)
        elif cut_start_tl_s - 0.05 <= ov_st < old_cut_end_tl_s and (ov_st + ov_du) > new_cut_end_tl_s:
            ov["dur_s"] = round(max(0.5, new_cut_end_tl_s - ov_st - 0.05), 2)

    for lsub in live_subtitles or []:
        if not isinstance(lsub, dict) or "start_s" not in lsub or "end_s" not in lsub:
            continue
        ls_st = float(lsub["start_s"])
        ls_ed = float(lsub["end_s"])
        if ls_st >= old_cut_end_tl_s - 0.02:
            lsub["start_s"] = round(max(0.0, ls_st + delta_s), 2)
            lsub["end_s"] = round(max(lsub["start_s"] + 0.4, ls_ed + delta_s), 2)
        elif cut_start_tl_s - 0.05 <= ls_st < old_cut_end_tl_s and ls_ed > new_cut_end_tl_s:
            lsub["end_s"] = round(max(ls_st + 0.4, new_cut_end_tl_s - 0.05), 2)

    for cue in vo_cues or []:
        if isinstance(cue, dict) and float(cue.get("start_s", 0.0)) >= old_cut_end_tl_s - 0.02:
            cue["start_s"] = round(max(0.0, float(cue["start_s"]) + delta_s), 2)

    for sc in sfx_cues or []:
        if isinstance(sc, dict) and float(sc.get("start_s", 0.0)) >= old_cut_end_tl_s - 0.02:
            sc["start_s"] = round(max(0.0, float(sc["start_s"]) + delta_s), 2)

    print(
        f"  [SILENCE-VALLEY GUARD] Adjusted Cut {cnum} ('{src_name}') dur {old_dur:.2f}s -> {new_dur:.2f}s "
        f"(src_out {old_src_out:.2f}s -> {src_in + new_dur:.2f}s) for >={min_silence_hold_s:.2f}s post-speech silence hold."
    )
    return {
        "checked": True,
        "healed": True,
        "cut_num": cnum,
        "old_dur": old_dur,
        "new_dur": new_dur,
        "delta_s": delta_s,
    }


_EN_NUM_WORDS: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}

_SLAVIC_NUM_PREFIXES: tuple[tuple[str, int], ...] = (
    ("дев'ятисот", 900), ("девятисот", 900), ("девятьсот", 900),
    ("восьмисот", 800), ("восемьсот", 800),
    ("семисот", 700), ("семьсот", 700),
    ("шестисот", 600), ("шестьсот", 600),
    ("п'ятисот", 500), ("пятисот", 500), ("пятьсот", 500),
    ("чотирьохсот", 400), ("четырёхсот", 400), ("четырехсот", 400), ("четыреста", 400), ("чотириста", 400),
    ("трьохсот", 300), ("трёхсот", 300), ("трехсот", 300), ("триста", 300),
    ("двохсот", 200), ("двухсот", 200), ("двести", 200), ("двісті", 200),
    ("ста", 100), ("сто", 100),
    ("дев'яност", 90), ("девяност", 90),
    ("вісімдесят", 80), ("восьмидесят", 80), ("восемьдесят", 80),
    ("сімдесят", 70), ("семидесят", 70), ("семьдесят", 70),
    ("шістдесят", 60), ("шестидесят", 60), ("шестьдесят", 60),
    ("п'ятдесят", 50), ("пятидесят", 50), ("пятьдесят", 50),
    ("сорок", 40),
    ("тридцят", 30), ("тридцат", 30),
    ("двадцят", 20), ("двадцат", 20),
    ("дев'ятнадцят", 19), ("девятнадцат", 19),
    ("вісімнадцят", 18), ("восемнадцат", 18),
    ("сімнадцят", 17), ("семнадцат", 17),
    ("шістнадцят", 16), ("шестнадцат", 16),
    ("п'ятнадцят", 15), ("пятнадцат", 15),
    ("чотирнадцят", 14), ("четырнадцат", 14),
    ("тринадцят", 13), ("тринадцат", 13),
    ("дванадцят", 12), ("двенадцат", 12),
    ("одинадцят", 11), ("одиннадцат", 11),
    ("десят", 10),
    ("дев'ят", 9), ("девят", 9),
    ("вісім", 8), ("восьм", 8), ("восем", 8),
    ("сім", 7), ("сем", 7),
    ("шіст", 6), ("шест", 6),
    ("п'ят", 5), ("пят", 5),
    ("чотир", 4), ("четыр", 4),
    ("трьох", 3), ("трёх", 3), ("трех", 3), ("три", 3),
    ("двох", 2), ("двух", 2), ("два", 2), ("дві", 2), ("две", 2),
    ("одн", 1), ("один", 1),
)


def _parse_en_number_phrase(phrase: str) -> float | None:
    toks = [t for t in re.split(r"[\s\-]+", phrase.strip().lower()) if t and t != "and"]
    if not toks:
        return None
    total = 0
    curr = 0
    matched = False
    for tok in toks[-5:]:
        if tok == "hundred":
            curr = (curr or 1) * 100
            matched = True
        elif tok in _EN_NUM_WORDS:
            curr += _EN_NUM_WORDS[tok]
            matched = True
        elif matched:
            total = 0
            curr = 0
            matched = False
    val = total + curr
    return float(val) if matched and val > 0 else None


def _parse_slavic_number_phrase(phrase: str) -> float | None:
    toks = [t for t in re.split(r"[\s\-]+", phrase.strip().lower()) if t]
    if not toks:
        return None
    val = 0
    matched = False
    for tok in toks[-4:]:
        tok_val: int | None = None
        for pref, num in _SLAVIC_NUM_PREFIXES:
            if tok.startswith(pref):
                tok_val = num
                break
        if tok_val is not None:
            val += tok_val
            matched = True
        elif matched:
            val = 0
            matched = False
    return float(val) if matched and val > 0 else None


def extract_cited_telemetry_metrics(text: str) -> dict[str, float]:
    """
    Extract explicit speed (`speed_mph`, `speed_kmh`) and power (`power_w`) claims from VO scripts,
    supporting BOTH numeric digits (`29.2 mph`, `47 км/ч`, `450 W`) AND TTS spelled-out number words
    (`twenty-nine miles an hour`, `four hundred fifty watts`, `сорока семи километров в час`).
    """
    if not text or not text.strip():
        return {}
    metrics: dict[str, float] = {}

    for m in re.finditer(r"(\d+(?:[.,]\d+)?)\s*(?:mph\b|miles?\s+(?:an|per)\s+hour|мил[ьия]\w*\s+в\s+час)", text, re.IGNORECASE):
        v = float(m.group(1).replace(",", "."))
        if 12.0 <= v <= 75.0:
            metrics["speed_mph"] = max(metrics.get("speed_mph", 0.0), v)

    for m in re.finditer(
        r"(\d+(?:[.,]\d+)?)\s*(?:km/?h\b|км/?ч\b|километр\w*\s+в\s+час|кілометр\w*\s+за\s+годину|kilometers?\s+(?:an|per)\s+hour)",
        text,
        re.IGNORECASE,
    ):
        v_kmh = float(m.group(1).replace(",", "."))
        if 18.0 <= v_kmh <= 120.0:
            metrics["speed_kmh"] = max(metrics.get("speed_kmh", 0.0), v_kmh)
            metrics["speed_mph"] = max(metrics.get("speed_mph", 0.0), round(v_kmh * 0.621371, 2))

    for m in re.finditer(r"(\d+(?:[.,]\d+)?)\s*(?:W\b|[Ww]atts?\b|Вт\b|ватт\w*|ватів\b)", text):
        v_w = float(m.group(1).replace(",", "."))
        if 140.0 <= v_w <= 2200.0:
            metrics["power_w"] = max(metrics.get("power_w", 0.0), v_w)

    # Spelled-out English number words immediately preceding speed/power units
    for m in re.finditer(r"((?:[A-Za-z]+[\s\-]+){1,4})(?:mph\b|miles?\s+(?:an|per)\s+hour)", text, re.IGNORECASE):
        v = _parse_en_number_phrase(m.group(1))
        if v is not None and 12.0 <= v <= 75.0:
            metrics["speed_mph"] = max(metrics.get("speed_mph", 0.0), v)

    for m in re.finditer(r"((?:[A-Za-z]+[\s\-]+){1,4})(?:km/?h\b|kilometers?\s+(?:an|per)\s+hour)", text, re.IGNORECASE):
        v_kmh = _parse_en_number_phrase(m.group(1))
        if v_kmh is not None and 18.0 <= v_kmh <= 120.0:
            metrics["speed_kmh"] = max(metrics.get("speed_kmh", 0.0), v_kmh)
            metrics["speed_mph"] = max(metrics.get("speed_mph", 0.0), round(v_kmh * 0.621371, 2))

    for m in re.finditer(r"((?:[A-Za-z]+[\s\-]+){1,5})watts?\b", text, re.IGNORECASE):
        v_w = _parse_en_number_phrase(m.group(1))
        if v_w is not None and 140.0 <= v_w <= 2200.0:
            metrics["power_w"] = max(metrics.get("power_w", 0.0), v_w)

    # Spelled-out Russian/Ukrainian number words immediately preceding speed/power units
    for m in re.finditer(
        r"((?:[А-Яа-яЁёІіЇїЄєҐґ']+[\s\-]+){1,4})(?:км/?ч\b|километр\w*\s+в\s+час|кілометр\w*\s+за\s+годину)",
        text,
        re.IGNORECASE,
    ):
        v_kmh = _parse_slavic_number_phrase(m.group(1))
        if v_kmh is not None and 18.0 <= v_kmh <= 120.0:
            metrics["speed_kmh"] = max(metrics.get("speed_kmh", 0.0), v_kmh)
            metrics["speed_mph"] = max(metrics.get("speed_mph", 0.0), round(v_kmh * 0.621371, 2))

    for m in re.finditer(r"((?:[А-Яа-яЁёІіЇїЄєҐґ']+[\s\-]+){1,4})(?:Вт\b|ватт\w*|ватів\b)", text, re.IGNORECASE):
        v_w = _parse_slavic_number_phrase(m.group(1))
        if v_w is not None and 140.0 <= v_w <= 2200.0:
            metrics["power_w"] = max(metrics.get("power_w", 0.0), v_w)

    return metrics


def _collect_timeline_telemetry_samples(
    cuts_spec: list[dict[str, Any]],
    *,
    proj_dir: Path | None = None,
    raw_dir: Path | None = None,
    manifest: dict[str, Any] | None = None,
    gpx_points: list[dict[str, Any]] | None = None,
) -> list[dict[str, float]]:
    """Map 1Hz GPX trackpoints (or per-cut/manifest editorial peak anchors) onto timeline seconds."""
    if manifest is None and proj_dir is not None and (proj_dir / "project_manifest.json").exists():
        try:
            manifest = json.loads((proj_dir / "project_manifest.json").read_text(encoding="utf-8"))
        except Exception:
            manifest = None

    pts = gpx_points
    if pts is None:
        from agvs_core.telemetry_gpx import parse_gpx_with_summary, select_primary_ride_gpx

        for search_d in (raw_dir, proj_dir):
            if search_d is not None and search_d.exists():
                primary_gpx, _ = select_primary_ride_gpx(search_d, project_name=search_d.name)
                if primary_gpx and primary_gpx.exists():
                    pts, _, _ = parse_gpx_with_summary(primary_gpx)
                    break

    items_by_name = {
        str(m.get("filename") or "").lower(): m
        for m in ((manifest or {}).get("media_inventory") or [])
        if isinstance(m, dict)
    }

    from agvs_core.ingest_sync import parse_media_utc

    samples: list[dict[str, float]] = []
    curr_tl = 0.0
    for cut in cuts_spec:
        dur = float(cut.get("dur", 0.0))
        st_tl = curr_tl
        curr_tl += dur
        src = str(cut.get("source", ""))
        if (
            bool(cut.get("is_still", False))
            or bool(cut.get("is_flashback", False))
            or src.lower().startswith(("bookend_", "dualcam_"))
        ):
            continue

        # 1. Explicit inline telemetry samples on cut (used in unit tests or enriched specs)
        inline_samples = cut.get("telemetry_samples")
        if isinstance(inline_samples, list) and inline_samples:
            for smp in inline_samples:
                if isinstance(smp, dict):
                    rel_t = float(smp.get("offset_s", smp.get("rel_s", 0.0)))
                    tl_t = float(smp["tl_s"]) if "tl_s" in smp else (st_tl + max(0.0, min(dur, rel_t)))
                    spd_mph = float(smp.get("speed_mph", float(smp.get("speed_kmh", 0.0)) * 0.621371))
                    pwr_w = float(smp.get("power_w", smp.get("power", 0.0)) or 0.0)
                    samples.append({"tl_s": round(tl_t, 2), "speed_mph": spd_mph, "power_w": pwr_w})
            continue

        src_in = float(cut.get("src_in", 0.0))
        item = items_by_name.get(src.lower())

        # 2. Exact 1Hz GPX trackpoints mapped via clip UTC creation timestamp + src_in
        added_gpx = False
        if pts and item:
            base_dt = parse_media_utc(item, pts)
            if base_dt is not None:
                w_st = base_dt + dt.timedelta(seconds=src_in)
                w_ed = w_st + dt.timedelta(seconds=dur)
                for p in pts:
                    if w_st <= p["time"] <= w_ed:
                        tl_t = st_tl + (p["time"] - w_st).total_seconds()
                        pt_mph = (
                            float(p["spd_mph_exact"])
                            if p.get("spd_mph_exact") is not None
                            else float(p.get("speed_mph", p.get("spd_mph", float(p.get("speed_kmh", 0.0)) * 0.621371)))
                        )
                        samples.append({
                            "tl_s": round(tl_t, 2),
                            "speed_mph": round(pt_mph, 2),
                            "power_w": float(p.get("power") or 0.0),
                        })
                        added_gpx = True
        if added_gpx:
            continue

        # 3. Fallback to cut or manifest `editorial` peak offsets
        ed = (item or {}).get("editorial") if isinstance((item or {}).get("editorial"), dict) else {}
        max_spd = cut.get("max_speed_mph", ed.get("max_speed_mph"))
        spd_off = float(cut.get("max_speed_offset_s", ed.get("max_speed_offset_s", src_in + 0.5 * dur)) or 0.0)
        max_pwr = cut.get("max_power_w", ed.get("max_power_w"))
        pwr_off = float(cut.get("max_power_offset_s", ed.get("max_power_offset_s", src_in + 0.5 * dur)) or 0.0)
        if max_spd is not None and (src_in - 1.0) <= spd_off <= (src_in + dur + 1.0):
            tl_t = st_tl + max(0.0, min(dur, spd_off - src_in))
            samples.append({
                "tl_s": round(tl_t, 2),
                "speed_mph": float(max_spd),
                "power_w": float(max_pwr or 0.0) if abs(pwr_off - spd_off) <= 3.0 else float(ed.get("power_w") or 0.0),
            })
        if max_pwr is not None and (src_in - 1.0) <= pwr_off <= (src_in + dur + 1.0):
            tl_t = st_tl + max(0.0, min(dur, pwr_off - src_in))
            samples.append({
                "tl_s": round(tl_t, 2),
                "speed_mph": float(max_spd or ed.get("speed_mph") or 0.0),
                "power_w": float(max_pwr),
            })

    samples.sort(key=lambda s: s["tl_s"])
    return samples


def verify_and_align_vo_telemetry_peaks(
    vo_cues: list[dict[str, Any]],
    cuts_spec: list[dict[str, Any]],
    *,
    narration_scripts: dict[str, Any] | None = None,
    proj_dir: Path | None = None,
    raw_dir: Path | None = None,
    manifest: dict[str, Any] | None = None,
    gpx_points: list[dict[str, Any]] | None = None,
    boosted_dialogs: list[dict[str, Any]] | None = None,
    live_subtitles: list[dict[str, Any]] | None = None,
    edition: str = "en",
    max_drift_s: float = VO_PEAK_MAX_DRIFT_S,
    auto_align_vo_peaks: bool = True,
    search_radius_s: float = 35.0,
) -> list[dict[str, Any]]:
    """
    Guardrail (QA #09): When a VO cue cites explicit speed (`mph`, `km/h`, `км/ч`) or wattage (`W`, `watts`, `Вт`),
    cross-check the underlying chapter's 1Hz GPX/manifest telemetry window and auto-align (`auto_align_vo_peaks=True`)
    or fail (`VOTelemetryPeakSyncError`) whenever the narrated cue lags or leads the actual telemetry peak by `> max_drift_s` (3.0s).
    """
    if not vo_cues or not cuts_spec:
        return []

    if narration_scripts is None and proj_dir is not None and (proj_dir / "narration_scripts.json").exists():
        try:
            narration_scripts = json.loads((proj_dir / "narration_scripts.json").read_text(encoding="utf-8"))
        except Exception:
            narration_scripts = None

    samples = _collect_timeline_telemetry_samples(
        cuts_spec,
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        manifest=manifest,
        gpx_points=gpx_points,
    )
    if not samples:
        return []

    total_v1_s = sum(float(c.get("dur", 0.0)) for c in cuts_spec)

    def _cue_dur_s(cue: dict[str, Any]) -> float:
        cid = str(cue.get("id", ""))
        durs: list[float] = []
        if proj_dir is not None:
            from agvs_core.config import resolve_project_scratch_file

            for lg in ("en", "ru", "ua", "es"):
                pw = resolve_project_scratch_file(proj_dir, f"voiceover_{lg}_{cid}_paced.wav")
                if pw.exists() and pw.stat().st_size > 256:
                    try:
                        durs.append(float(get_audio_duration(pw)))
                    except Exception:
                        pass
        if durs:
            return max(durs)
        return float(cue.get("dur_s", cue.get("max_dur_s", 8.0)))

    # Collect active dialogue windows so auto-alignment never collides with boosted A1 dialogue
    dlg_windows: list[tuple[float, float]] = []
    bd_by_cut = {int(bd["cut_num"]): bd for bd in (boosted_dialogs or []) if "cut_num" in bd}
    t_acc = 0.0
    for c in cuts_spec:
        cn = int(c["cut_num"])
        du = float(c.get("dur", 0.0))
        if cn in bd_by_cut:
            dlg_windows.append((t_acc, t_acc + du))
        t_acc += du
    if not dlg_windows and live_subtitles:
        for ls in live_subtitles:
            if "start_s" in ls and "end_s" in ls:
                dlg_windows.append((float(ls["start_s"]), float(ls["end_s"])))

    alignments: list[dict[str, Any]] = []
    for idx, cue in enumerate(vo_cues):
        cid = str(cue.get("id", f"cue_{idx}"))
        if cid.startswith("qa_vo_") or bool(cue.get("skip_peak_sync")):
            continue
        texts: list[str] = []
        for k in ("text", "script", "en", "ru", "ua"):
            if isinstance(cue.get(k), str):
                texts.append(str(cue[k]))
        if isinstance(narration_scripts, dict):
            for lg in ("en", "ru", "ua"):
                lg_map = narration_scripts.get(lg)
                if isinstance(lg_map, dict) and isinstance(lg_map.get(cid), str):
                    texts.append(str(lg_map[cid]))

        cited: dict[str, float] = {}
        for txt in texts:
            m = extract_cited_telemetry_metrics(txt)
            for mk, mv in m.items():
                cited[mk] = max(cited.get(mk, 0.0), mv)
        if not cited:
            continue

        cue_st = float(cue["start_s"])
        cue_du = _cue_dur_s(cue)
        win_lo = max(0.0, cue_st - search_radius_s)
        win_hi = min(total_v1_s, cue_st + cue_du + search_radius_s)
        nearby = [s for s in samples if win_lo <= s["tl_s"] <= win_hi]
        if not nearby:
            continue

        want_spd = cited.get("speed_mph")
        want_pwr = cited.get("power_w")
        max_near_spd = max((s["speed_mph"] for s in nearby), default=0.0)
        max_near_pwr = max((s["power_w"] for s in nearby), default=0.0)

        has_valid_spd = want_spd is not None and max_near_spd >= want_spd * 0.78
        has_valid_pwr = want_pwr is not None and max_near_pwr >= want_pwr * 0.72
        if not has_valid_spd and not has_valid_pwr:
            continue

        def _score_sample(smp: dict[str, float]) -> float:
            sc = 0.0
            if has_valid_spd and max_near_spd > 0:
                sc += smp["speed_mph"] / max_near_spd
            if has_valid_pwr and max_near_pwr > 0:
                sc += smp["power_w"] / max_near_pwr
            return sc

        best_smp = max(nearby, key=_score_sample)
        best_score = _score_sample(best_smp)
        crest_pts = [s["tl_s"] for s in nearby if _score_sample(s) >= best_score * 0.96]
        peak_lo_s = min(crest_pts) if crest_pts else best_smp["tl_s"]
        peak_hi_s = max(crest_pts) if crest_pts else best_smp["tl_s"]
        peak_tl_s = round(0.5 * (peak_lo_s + peak_hi_s), 2)

        if peak_lo_s <= cue_st <= peak_hi_s:
            drift_s = 0.0
        elif cue_st > peak_hi_s:
            drift_s = round(cue_st - peak_hi_s, 2)
        else:
            drift_s = round(cue_st - peak_lo_s, 2)

        if abs(drift_s) <= max_drift_s:
            alignments.append({
                "cue_id": cid,
                "cited": cited,
                "peak_tl_s": peak_tl_s,
                "start_s": cue_st,
                "drift_s": drift_s,
                "aligned": False,
            })
            continue

        if not auto_align_vo_peaks:
            raise VOTelemetryPeakSyncError(
                f"VO cue '{cid}' at {cue_st:.2f}s cites {cited} but drifts {drift_s:+.2f}s from telemetry peak "
                f"at {peak_tl_s:.2f}s (max allowed +- {max_drift_s:.1f}s)."
            )

        prev_vo_end = (
            float(vo_cues[idx - 1]["start_s"]) + _cue_dur_s(vo_cues[idx - 1]) + 0.75
            if idx > 0
            else 0.5
        )
        next_vo_start = (
            float(vo_cues[idx + 1]["start_s"]) - cue_du - 0.75
            if (idx + 1) < len(vo_cues)
            else (total_v1_s - cue_du - 0.5)
        )
        lo_bound = max(0.5, prev_vo_end)
        hi_bound = min(total_v1_s - cue_du - 0.5, next_vo_start)
        for d_st, d_ed in dlg_windows:
            if d_ed <= peak_tl_s + 1.0:
                lo_bound = max(lo_bound, d_ed + 0.35)
            elif d_st >= peak_tl_s - 1.0:
                hi_bound = min(hi_bound, d_st - cue_du - 0.35)

        ideal_st = max(peak_lo_s - 0.8, min(peak_hi_s, peak_tl_s - 0.5))
        if lo_bound <= hi_bound:
            new_st = round(max(lo_bound, min(hi_bound, ideal_st)), 2)
        else:
            new_st = round(max(prev_vo_end, min(next_vo_start, ideal_st)), 2)

        if peak_lo_s <= new_st <= peak_hi_s:
            new_drift_s = 0.0
        elif new_st > peak_hi_s:
            new_drift_s = round(new_st - peak_hi_s, 2)
        else:
            new_drift_s = round(new_st - peak_lo_s, 2)

        if abs(new_drift_s) > max_drift_s:
            raise VOTelemetryPeakSyncError(
                f"VO cue '{cid}' cites {cited} (peak at {peak_tl_s:.2f}s) and could only shift {cue_st:.2f}s -> "
                f"{new_st:.2f}s (residual drift {new_drift_s:+.2f}s > {max_drift_s:.1f}s due to adjacent speech)."
            )

        print(
            f"  [VO-PEAK SYNC] Shifted VO cue '{cid}' {cue_st:.2f}s -> {new_st:.2f}s to align {cited} "
            f"with telemetry peak at {peak_tl_s:.2f}s (was {drift_s:+.2f}s lag)."
        )
        cue["start_s"] = new_st
        alignments.append({
            "cue_id": cid,
            "cited": cited,
            "peak_tl_s": peak_tl_s,
            "old_start_s": cue_st,
            "start_s": new_st,
            "drift_s": new_drift_s,
            "aligned": True,
        })

    return alignments


def make_volume_effect(fade_in_s: float | None = None, fade_out_s: float | None = None, duration_s: float = 0.0) -> list[dict[str, Any]]:
    dur_ticks = int(duration_s * TICKS_PER_SEC)
    keyframes = []
    if fade_in_s:
        in_ticks = int(fade_in_s * TICKS_PER_SEC)
        keyframes.append({"time": 0, "value": {"Float": -60.0}, "interp": "EaseIn", "in_influence": 1 / 3, "out_influence": 1 / 3})
        keyframes.append({"time": in_ticks, "value": {"Float": 0.0}, "interp": "EaseOut", "in_influence": 1 / 3, "out_influence": 1 / 3})
    if fade_out_s:
        out_start_ticks = max(0, dur_ticks - int(fade_out_s * TICKS_PER_SEC))
        keyframes.append({"time": out_start_ticks, "value": {"Float": 0.0}, "interp": "EaseIn", "in_influence": 1 / 3, "out_influence": 1 / 3})
        keyframes.append({"time": dur_ticks, "value": {"Float": -60.0}, "interp": "EaseOut", "in_influence": 1 / 3, "out_influence": 1 / 3})

    param_val: dict[str, Any] = {"value": {"Float": 0.0}}
    if keyframes:
        param_val["keyframes"] = keyframes
    return [
        {"effect": "volume", "enabled": True, "params": {"bypass": {"value": {"Bool": False}}, "level": param_val}},
        {"effect": "channel_volume", "enabled": True, "params": {"bypass": {"value": {"Bool": False}}, "left": {"value": {"Float": 0.0}}, "right": {"value": {"Float": 0.0}}}},
        {"effect": "panner", "enabled": True, "params": {"balance": {"value": {"Float": 0.0}}}},
    ]


def resolve_spec_bgm_duck_db(spec: dict[str, Any]) -> float | None:
    """Resolve optional BGM ducking override from `timeline_spec.audio_mix.bgm_duck_db` (or top-level `bgm_duck_db`)."""
    audio_mix = spec.get("audio_mix")
    if isinstance(audio_mix, dict) and audio_mix.get("bgm_duck_db") is not None:
        return float(audio_mix["bgm_duck_db"])
    if spec.get("bgm_duck_db") is not None:
        return float(spec["bgm_duck_db"])
    return None


def make_bgm_ducking_effects(
    clip_start_s: float,
    clip_dur_s: float,
    speech_windows: list[tuple[float, float]],
    duck_db: float = DEFAULT_BGM_DUCK_DB,
    ramp_s: float = BGM_DUCK_RAMP_S,
    intro_fade_s: float = 0.0,
    outro_fade_s: float = 0.0,
    source_in_s: float = 0.0,
    lift_points: list[tuple[float, float]] | None = None,
) -> list[dict[str, Any]]:
    """
    Build deterministic FilmCraft `volume` keyframes for an A2 music clip so live GUI preview
    and CLI exports smoothly duck music by `-duck_db` across all speech windows (`vo_cues` + `boosted_dialogs`),
    apply optional quiet-intro dynamic fader lift (`lift_points`), and anchor keyframe `time` ticks in
    FilmCraft's source-media coordinate frame (`source_in_s + local_s`).
    """
    ticks_per_frame = TICKS_PER_SEC // 30
    dur_ticks = max(ticks_per_frame, int(round(clip_dur_s * 30)) * ticks_per_frame)
    src_in_ticks = int(round(max(0.0, float(source_in_s)) * TICKS_PER_SEC))
    clip_end_s = clip_start_s + clip_dur_s
    duck_val = -abs(float(duck_db))
    ramp = max(0.10, float(ramp_s))
    merge_gap = float(getattr(_audio_dsp_mod, "BGM_SPEECH_MERGE_GAP_S", BGM_SPEECH_MERGE_GAP_S))
    merged = merge_speech_windows(speech_windows, min_gap_s=max(merge_gap, 2.0 * ramp + 0.10))
    sorted_lift = sorted(lift_points or [], key=lambda x: float(x[0]))

    def eval_lift_db(local_s: float) -> float:
        if not sorted_lift:
            return 0.0
        if local_s <= sorted_lift[0][0]:
            return float(sorted_lift[0][1])
        if local_s >= sorted_lift[-1][0]:
            return float(sorted_lift[-1][1])
        for idx in range(len(sorted_lift) - 1):
            t0, g0 = float(sorted_lift[idx][0]), float(sorted_lift[idx][1])
            t1, g1 = float(sorted_lift[idx + 1][0]), float(sorted_lift[idx + 1][1])
            if t0 <= local_s <= t1:
                if t1 - t0 < 1e-4:
                    return g1
                return g0 + (g1 - g0) * ((local_s - t0) / (t1 - t0))
        return 0.0

    def eval_env_db_no_intro(t_global: float) -> float:
        val = 0.0
        for st, ed in merged:
            a0 = max(0.0, st - ramp)
            a1 = st
            b0 = ed
            b1 = ed + ramp
            if a1 <= t_global <= b0:
                val = min(val, duck_val)
            elif a0 < t_global < a1 and a1 > a0:
                val = min(val, duck_val * ((t_global - a0) / (a1 - a0)))
            elif b0 < t_global < b1:
                val = min(val, duck_val * (1.0 - (t_global - b0) / ramp))
        return round(val, 2)

    eff_in_fade = min(max(0.0, float(intro_fade_s)), clip_dur_s * 0.48)
    eff_out_fade = min(max(0.0, float(outro_fade_s)), clip_dur_s * 0.48)

    def eval_total_db(t_global: float) -> float:
        local_s = max(0.0, min(clip_dur_s, t_global - clip_start_s))
        base_target = eval_env_db_no_intro(t_global) + eval_lift_db(local_s)
        if eff_in_fade > 0.02 and local_s < eff_in_fade:
            if local_s <= 0.01:
                return -44.0
            end_in_g = clip_start_s + eff_in_fade
            target_after = eval_env_db_no_intro(end_in_g) + eval_lift_db(eff_in_fade)
            u = max(0.0, min(1.0, local_s / eff_in_fade))
            s_curve = 0.5 - 0.5 * math.cos(math.pi * u)
            base_target = min(base_target, -44.0 + (target_after - (-44.0)) * s_curve)
        if eff_out_fade > 0.02 and local_s > clip_dur_s - eff_out_fade:
            rem_s = clip_dur_s - local_s
            if rem_s <= 0.01:
                return -44.0
            st_out_local = max(0.0, clip_dur_s - eff_out_fade)
            st_out_g = clip_start_s + st_out_local
            target_before = eval_env_db_no_intro(st_out_g) + eval_lift_db(st_out_local)
            u = max(0.0, min(1.0, rem_s / eff_out_fade))
            s_curve = 0.5 - 0.5 * math.cos(math.pi * u)
            base_target = min(base_target, -44.0 + (target_before - (-44.0)) * s_curve)
        return round(base_target, 2)

    bp_globals: list[float] = [clip_start_s, clip_end_s]
    if eff_in_fade > 0.02:
        for frac_f in (0.2, 0.45, 0.72, 1.0):
            gf = clip_start_s + eff_in_fade * frac_f
            if clip_start_s + 0.02 < gf < clip_end_s - 0.02:
                bp_globals.append(gf)
    if eff_out_fade > 0.02:
        for frac_f in (0.0, 0.28, 0.55, 0.8):
            gf = (clip_end_s - eff_out_fade) + eff_out_fade * frac_f
            if clip_start_s + 0.02 < gf < clip_end_s - 0.02:
                bp_globals.append(gf)
    for st, ed in merged:
        for gpt in (max(0.0, st - ramp), st, ed, ed + ramp):
            if clip_start_s + 0.03 < gpt < clip_end_s - 0.03:
                bp_globals.append(gpt)
    for lt, _lg in sorted_lift:
        gpt_lift = clip_start_s + float(lt)
        if clip_start_s + 0.03 < gpt_lift < clip_end_s - 0.03:
            bp_globals.append(gpt_lift)

    by_tick: dict[int, float] = {}
    for gpt in sorted(bp_globals):
        lvl = eval_total_db(gpt)
        local_s = max(0.0, min(clip_dur_s, gpt - clip_start_s))
        t_tick = src_in_ticks + min(dur_ticks, max(0, int(round(local_s * 30)) * ticks_per_frame))
        by_tick[t_tick] = lvl

    keyframes = [
        {
            "time": t_tick,
            "value": {"Float": float(by_tick[t_tick])},
            "interp": "EaseInOut" if hasattr(dict, "_never") else "Linear",
            "in_influence": 1 / 3,
            "out_influence": 1 / 3,
        }
        for t_tick in sorted(by_tick.keys())
    ]
    base_float = float(keyframes[0]["value"]["Float"]) if keyframes else 0.0
    param_val: dict[str, Any] = {"value": {"Float": base_float}}
    if len(keyframes) >= 2 and any(abs(kf["value"]["Float"] - base_float) > 0.05 for kf in keyframes):
        param_val["keyframes"] = keyframes
    return [
        {"effect": "volume", "enabled": True, "params": {"bypass": {"value": {"Bool": False}}, "level": param_val}},
        {"effect": "channel_volume", "enabled": True, "params": {"bypass": {"value": {"Bool": False}}, "left": {"value": {"Float": 0.0}}, "right": {"value": {"Float": 0.0}}}},
        {"effect": "panner", "enabled": True, "params": {"balance": {"value": {"Float": 0.0}}}},
    ]


def min_rotation_cover_scale_pct(rotation_deg: float, aspect_w_over_h: float = 16.0 / 9.0) -> float:
    """Minimum uniform scale (%) required so rotating an aspect-matched frame by `rotation_deg` leaves zero black corners."""
    rad = abs(math.radians(float(rotation_deg or 0.0)))
    sin_r = abs(math.sin(rad))
    if sin_r < 1e-6:
        return 100.0
    cos_r = abs(math.cos(rad))
    ratio = max(float(aspect_w_over_h), 1.0 / max(1e-6, float(aspect_w_over_h)))
    return round((cos_r + ratio * sin_r) * 100.0 + 0.6, 2)


def make_static_motion(
    src_w: int,
    src_h: int,
    seq_w: int = 3840,
    seq_h: int = 2160,
    scale: float = 100.0,
    pos: tuple[float, float] | list[float] | None = None,
    rotation: float = 0.0,
) -> dict[str, Any]:
    px, py = (float(pos[0]), float(pos[1])) if pos is not None else (seq_w / 2.0, seq_h / 2.0)
    return {
        "effect": "motion",
        "enabled": True,
        "params": {
            "position": {"value": {"Vec2": {"x": px, "y": py}}},
            "scale": {"value": {"Float": float(scale)}},
            "scale_width": {"value": {"Float": 100.0}},
            "uniform_scale": {"value": {"Bool": True}},
            "rotation": {"value": {"Float": float(rotation)}},
            "anchor": {"value": {"Vec2": {"x": src_w / 2.0, "y": src_h / 2.0}}},
            "anti_flicker": {"value": {"Float": 0.0}},
        },
    }


def make_motion_ken_burns(
    duration_s: float,
    src_w: int,
    src_h: int,
    seq_w: int = 3840,
    seq_h: int = 2160,
    zoom_in: bool = True,
    start_pos: tuple[float, float] | list[float] | None = None,
    end_pos: tuple[float, float] | list[float] | None = None,
    start_scale: float | None = None,
    end_scale: float | None = None,
) -> dict[str, Any]:
    dur_ticks = int(duration_s * TICKS_PER_SEC)
    cx = seq_w / 2.0
    cy = seq_h / 2.0
    min_cover_scale = max(seq_w / max(1, src_w), seq_h / max(1, src_h)) * 100.0

    if start_scale is None or end_scale is None:
        base_s = round(min_cover_scale * 1.03, 2)
        zoom_s = round(min_cover_scale * 1.11, 2)
        start_scale = base_s if zoom_in else zoom_s
        end_scale = zoom_s if zoom_in else base_s

    if start_pos is None or end_pos is None:
        if src_h > src_w:
            start_pos = (cx, cy + seq_h * 0.52)
            end_pos = (cx, cy + seq_h * 0.46)
        else:
            pan_x = seq_w * 0.025
            pan_y = seq_h * 0.03
            start_pos = (cx + (pan_x if zoom_in else -pan_x), cy + (pan_y if zoom_in else -pan_y))
            end_pos = (cx + (-pan_x if zoom_in else pan_x), cy + (-pan_y if zoom_in else pan_y))

    pos_keyframes = [
        {"time": 0, "value": {"Vec2": {"x": float(start_pos[0]), "y": float(start_pos[1])}}, "interp": "EaseOut", "in_influence": 1 / 3, "out_influence": 1 / 3},
        {"time": dur_ticks, "value": {"Vec2": {"x": float(end_pos[0]), "y": float(end_pos[1])}}, "interp": "EaseIn", "in_influence": 1 / 3, "out_influence": 1 / 3},
    ]
    scale_keyframes = [
        {"time": 0, "value": {"Float": float(start_scale)}, "interp": "EaseOut", "in_influence": 1 / 3, "out_influence": 1 / 3},
        {"time": dur_ticks, "value": {"Float": float(end_scale)}, "interp": "EaseIn", "in_influence": 1 / 3, "out_influence": 1 / 3},
    ]
    return {
        "effect": "motion",
        "enabled": True,
        "params": {
            "position": {"value": {"Vec2": {"x": float(start_pos[0]), "y": float(start_pos[1])}}, "keyframes": pos_keyframes},
            "scale": {"value": {"Float": float(start_scale)}, "keyframes": scale_keyframes},
            "scale_width": {"value": {"Float": 100.0}},
            "uniform_scale": {"value": {"Bool": True}},
            "rotation": {"value": {"Float": 0.0}},
            "anchor": {"value": {"Vec2": {"x": src_w / 2.0, "y": src_h / 2.0}}},
            "anti_flicker": {"value": {"Float": 0.0}},
        },
    }


def make_opacity_in_out(duration_s: float, fade_in_s: float = 0.25, fade_out_s: float = 0.30) -> dict[str, Any]:
    ticks_per_frame = TICKS_PER_SEC // 30
    dur_ticks = int(round(duration_s * 30)) * ticks_per_frame
    in_ticks = int(round(fade_in_s * 30)) * ticks_per_frame
    out_ticks = int(round(fade_out_s * 30)) * ticks_per_frame
    out_start_ticks = max(in_ticks, dur_ticks - out_ticks)

    kfs = []
    if in_ticks > 0:
        kfs.append({"time": 0, "value": {"Float": 0.0}, "interp": "EaseIn", "in_influence": 0.33, "out_influence": 0.33})
        kfs.append({"time": in_ticks, "value": {"Float": 100.0}, "interp": "EaseOut", "in_influence": 0.33, "out_influence": 0.33})
    else:
        kfs.append({"time": 0, "value": {"Float": 100.0}, "interp": "Linear", "in_influence": 0.33, "out_influence": 0.33})

    if out_ticks > 0:
        kfs.append({"time": out_start_ticks, "value": {"Float": 100.0}, "interp": "EaseIn", "in_influence": 0.33, "out_influence": 0.33})
        kfs.append({"time": dur_ticks, "value": {"Float": 0.0}, "interp": "EaseOut", "in_influence": 0.33, "out_influence": 0.33})
    else:
        kfs.append({"time": dur_ticks, "value": {"Float": 100.0}, "interp": "Linear", "in_influence": 0.33, "out_influence": 0.33})

    return {
        "effect": "opacity",
        "enabled": True,
        "params": {"opacity": {"value": {"Float": 100.0}, "keyframes": kfs}, "blend": {"value": {"Choice": 0}}},
    }


def check_article_xx_plain_human_timeline_preflight(
    proj_dir: Path,
    spec: dict[str, Any],
    narration_scripts_disk: Any = None,
) -> None:
    """Enforce Article XX (Plain-Human Storytelling Law) across V2 overlay badges, bookends, and VO cues."""
    ov_text_keys = (
        "title", "subtitle", "detail", "pill", "date_event",
        "header", "subheader", "badge1", "badge2", "scene_label",
        "title_ru", "subtitle_ru", "detail_ru", "pill_ru", "date_event_ru",
        "header_ru", "subheader_ru", "badge1_ru", "badge2_ru", "scene_label_ru",
        "title_ua", "subtitle_ua", "detail_ua",
        "title_es", "subtitle_es", "detail_es",
    )
    for idx, ov in enumerate(spec.get("overlays") or [], 1):
        if not isinstance(ov, dict):
            continue
        if ov.get("kind") in ("translation_subtitle", "live_telemetry_hud", "telemetry_hud"):
            continue
        for key in ov_text_keys:
            val = ov.get(key)
            if isinstance(val, str) and val.strip():
                assert_plain_human_storytelling(val, field_name=f"{proj_dir.name}/overlays[{idx}].{key}")

    bk = spec.get("bookends") or {}
    if isinstance(bk, dict):
        for key in ("short_title", "short_title_ru", "route_subtitle", "route_subtitle_ru", "studio_motto", "studio_motto_ru"):
            val = bk.get(key)
            if isinstance(val, str) and val.strip():
                assert_plain_human_storytelling(val, field_name=f"{proj_dir.name}/bookends.{key}")

    for cue in spec.get("vo_cues") or []:
        if isinstance(cue, dict):
            for key in ("text", "script", "en", "ru", "ua"):
                val = cue.get(key)
                if isinstance(val, str) and val.strip():
                    assert_plain_human_storytelling(val, field_name=f"{proj_dir.name}/vo_cues[{cue.get('id', '?')}].{key}")

    if isinstance(narration_scripts_disk, dict):
        for lang, cues_map in narration_scripts_disk.items():
            if isinstance(cues_map, dict):
                for cue_id, cue_text in cues_map.items():
                    if isinstance(cue_text, str) and cue_text.strip():
                        assert_plain_human_storytelling(
                            cue_text,
                            field_name=f"{proj_dir.name}/narration_scripts.json[{lang}][{cue_id}]",
                        )


def verify_zero_project_scripts(proj_or_fcproj_path: Path) -> None:
    """Enforce Zero-Script Project Law across assemble_*.py, build_*.py, and render_*.py."""
    proj_dir = proj_or_fcproj_path.parent if proj_or_fcproj_path.is_file() or proj_or_fcproj_path.suffix == ".fcproj" else proj_or_fcproj_path
    rogue: list[Path] = []
    for pat in ("assemble_*.py", "build_*.py", "render_*.py"):
        rogue.extend(proj_dir.glob(pat))
    if rogue:
        names = ", ".join(sorted(p.name for p in rogue))
        raise RuntimeError(
            f"Zero-Script Project Law Violation in {proj_dir.name}: banned per-project script(s): {names}."
        )


check_zero_project_scripts_preflight = verify_zero_project_scripts


def check_bgm_content_id_preflight(proj_dir: Path, spec: dict[str, Any]) -> None:
    """Enforce YouTube Content ID Global-Block Artist pre-flight gate across `bgm_track` and `bgm_tracks`."""
    candidates: list[str] = []
    if spec.get("bgm_track"):
        candidates.append(str(spec["bgm_track"]))
    for bt in spec.get("bgm_tracks") or []:
        if isinstance(bt, dict) and bt.get("file"):
            candidates.append(str(bt["file"]))
        elif isinstance(bt, str):
            candidates.append(bt)
    for raw in candidates:
        assert_no_content_id_global_block(raw, context=f"{proj_dir.name}/timeline_spec.json")


def check_bgm_non_reuse_preflight(proj_dir: Path, bgm_relpath: str, allow_used: bool = False) -> None:
    bgm_name = Path(bgm_relpath).name
    catalog_dir = get_studio_root() / "04_Project_Catalog"
    curr_resolved = proj_dir.resolve()

    conflicts = []
    for other_proj in catalog_dir.glob("*/*"):
        if not other_proj.is_dir() or other_proj.resolve() == curr_resolved:
            continue
        for ext in ("*.fcproj", "timeline_spec.json"):
            for f in other_proj.glob(ext):
                if bgm_name in f.read_text(errors="ignore"):
                    conflicts.append((bgm_name, other_proj.name, f.name))

    if conflicts and not allow_used:
        lines = [f"  - '{c[0]}' already used in {c[1]} ({c[2]})" for c in conflicts]
        raise ValueError(
            f"Article I Music Non-Reuse Law Violation: '{bgm_name}' in {proj_dir.name} already used:\n" + "\n".join(lines)
        )


def verify_music_non_reuse(fcproj_path: Path, seq: dict[str, Any], items: dict[str, Any], strict: bool = True) -> None:
    audio_exts = (".mp3", ".m4a", ".wav", ".flac", ".aac")
    bgm_names: set[str] = set()
    for idx, track in enumerate(seq.get("audio_tracks", [])):
        tname = (track.get("name") or "").lower()
        if idx == 1 or "music" in tname or "bgm" in tname:
            for it in track.get("items", []):
                name = it.get("name")
                if name and name.lower().endswith(audio_exts):
                    bgm_names.add(name)
                mid = str(it.get("item", it.get("media_id")))
                file_p = items.get(mid, {}).get("kind", {}).get("Media", {}).get("media", {}).get("File", {}).get("path")
                if file_p and file_p.lower().endswith(audio_exts):
                    bgm_names.add(Path(file_p).name)

    for bgm in bgm_names:
        try:
            check_bgm_non_reuse_preflight(fcproj_path.parent, bgm, allow_used=not strict)
        except ValueError:
            if strict:
                raise


def _parse_iso_utc(val: str | None) -> dt.datetime | None:
    if not val:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def check_landmark_synchronization_preflight(proj_dir: Path, cuts: list[dict[str, Any]], overlays: list[dict[str, Any]] | None = None) -> None:
    """Enforce calibration photo ban, monotonic GPX mileposts, and chronological UTC continuity."""
    manifest_path = proj_dir / "project_manifest.json"
    if not manifest_path.exists():
        return
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return

    items_by_name = {m.get("filename", "").lower(): m for m in (manifest.get("media_inventory") or [])}
    last_video_utc: dt.datetime | None = None
    last_ride_src = ""
    last_gpx_km = -1.0
    last_gpx_src = ""
    max_src_in_by_video: dict[str, tuple[float, int]] = {}

    for c in cuts:
        src = str(c.get("source", ""))
        src_low = Path(src).name.lower()
        is_explicit_flashback = bool(
            c.get("is_flashback")
            or "flashback" in str(c.get("desc", "")).lower()
            or str(c.get("archival_treatment") or "none") != "none"
            or bool(c.get("conceptual_illustration"))
            or src_low.startswith(("ai_", "bookend_", "dualcam_", "nb3_"))
        )
        # Same-file monotonic subclip law: `allow_out_of_order` only excuses multi-camera clock jitter across
        # DIFFERENT cameras — never jumping backward in `src_in` on the exact same camera clip!
        if (
            not bool(c.get("is_still"))
            and not is_explicit_flashback
            and not bool(c.get("allow_same_clip_rewind"))
            and src_low.endswith((".mp4", ".mov", ".m4v"))
        ):
            cur_in = float(c.get("src_in", 0.0) or 0.0)
            prev_pair = max_src_in_by_video.get(src_low)
            if prev_pair is not None and cur_in < prev_pair[0] - 1.0:
                raise RouteContinuityError(
                    f"Same-camera chronological reversal on Cut {c.get('cut_num')} ('{src}' @ {cur_in:.2f}s < "
                    f"earlier Cut {prev_pair[1]} @ {prev_pair[0]:.2f}s). Keep physical route subclips monotonic."
                )
            if prev_pair is None or cur_in > prev_pair[0]:
                max_src_in_by_video[src_low] = (cur_in, int(c.get("cut_num", 0) or 0))

        item = items_by_name.get(src.lower())
        if item and (item.get("exclude_from_timeline") or item.get("calibration_clock_only")):
            raise CalibrationMediaInTimelineError(
                f"Cut {c.get('cut_num')} references '{src}', flagged calibration_clock_only/exclude_from_timeline."
            )

        is_flashback_or_exempt = bool(
            c.get("allow_out_of_order")
            or "flashback" in str(c.get("desc", "")).lower()
            or src.lower().startswith(("ai_", "bookend_", "dualcam_", "nb3_"))
            or str(c.get("archival_treatment") or "none") != "none"
            or bool(c.get("conceptual_illustration"))
        )

        ed = (item or {}).get("editorial") or {}
        if item and not is_flashback_or_exempt and ed.get("in_gpx_ride_window") and ed.get("distance_km") is not None:
            curr_km = float(ed["distance_km"])
            if last_gpx_km >= 0.0 and curr_km < last_gpx_km - 0.15:
                raise RouteContinuityError(
                    f"GPX Route Sequence Violation on Cut {c.get('cut_num')} ({src} at {curr_km:.2f} km < {last_gpx_src} at {last_gpx_km:.2f} km)."
                )
            if curr_km > last_gpx_km:
                last_gpx_km = curr_km
                last_gpx_src = src

        if item and item.get("media_type") == "video" and not is_flashback_or_exempt:
            base_utc = _parse_iso_utc(item.get("creation_time_utc"))
            src_in_off = float(c.get("src_in", 0.0) or 0.0)
            curr_utc = (base_utc + dt.timedelta(seconds=src_in_off)) if base_utc is not None else None
            if curr_utc is not None and last_video_utc is not None and curr_utc < last_video_utc - dt.timedelta(seconds=4.5):
                raise RouteContinuityError(
                    f"Out-of-order chronological video cut {c.get('cut_num')} ({src}@{src_in_off:.1f}s, {curr_utc.isoformat()} < {last_ride_src})."
                )
            if curr_utc is not None and (last_video_utc is None or curr_utc > last_video_utc):
                last_video_utc = curr_utc
                last_ride_src = f"{src}@{src_in_off:.1f}s"


def generate_srt_subtitles(proj_dir: Path, vo_cues: list[dict[str, Any]], live_subtitles: list[dict[str, Any]]) -> None:
    scripts_path = proj_dir / "narration_scripts.json"
    scripts = json.loads(scripts_path.read_text(encoding="utf-8")) if scripts_path.exists() else {"en": {}, "ua": {}, "ru": {}}

    for lang in ("en", "ua", "ru", "es", "tr"):
        entries: list[tuple[float, float, str]] = []
        for lsub in live_subtitles:
            txt = (lsub.get("text") or {}).get(lang)
            if txt:
                entries.append((float(lsub["start_s"]), float(lsub["end_s"]), sanitize_caption_text(txt)))

        for cue in vo_cues:
            from agvs_core.config import resolve_project_scratch_file

            cue_key = cue["id"]
            start_s = float(cue["start_s"])
            text = (scripts.get(lang) or {}).get(cue_key, "") if isinstance(scripts.get(lang), dict) else ""
            paced_wav = resolve_project_scratch_file(proj_dir, f"voiceover_{lang}_{cue_key}_paced.wav")
            if paced_wav.exists():
                dur = get_audio_duration(paced_wav)
            else:
                fb_wav = next(
                    (
                        resolve_project_scratch_file(proj_dir, f"voiceover_{fb}_{cue_key}_paced.wav")
                        for fb in ("en", "ru")
                        if resolve_project_scratch_file(proj_dir, f"voiceover_{fb}_{cue_key}_paced.wav").exists()
                    ),
                    None,
                )
                dur = get_audio_duration(fb_wav) if fb_wav else float(cue.get("max_dur_s", 10.0))
            if text:
                entries.append((start_s, start_s + dur, sanitize_caption_text(text)))

        if not entries:
            stale_srt = proj_dir / f"captions.{lang}.srt"
            if stale_srt.exists():
                stale_srt.unlink()
            continue

        entries.sort(key=lambda x: x[0])
        lines: list[str] = []
        for idx, (st, et, txt) in enumerate(entries, 1):
            lines.extend([str(idx), f"{fmt_srt_tc(st)} --> {fmt_srt_tc(et)}", txt, ""])
        srt_text = "\n".join(lines)
        (proj_dir / f"captions.{lang}.srt").write_text(srt_text, encoding="utf-8")
        if lang == "en":
            (proj_dir / "captions.en_US.srt").write_text(srt_text, encoding="utf-8")


def _convert_heic_master_to_scratch_jpeg(
    stem: str,
    *,
    search_dirs: Sequence[Path],
    overlays_dir: Path,
) -> Path | None:
    """
    Locate a case-insensitive `<stem>.HEIC` master across `search_dirs` and convert it once via `/usr/bin/sips`
    into `overlays_dir / '<stem>.jpg'` so `.HEIC`-only folders (after Stage A duplicate-JPEG cleanup) build cleanly.
    """
    target_low = f"{stem.lower()}.heic"
    heic_master: Path | None = None
    for d in search_dirs:
        if not d.is_dir():
            continue
        direct = d / f"{stem}.HEIC"
        direct_low = d / f"{stem}.heic"
        if direct.exists():
            heic_master = direct
            break
        if direct_low.exists():
            heic_master = direct_low
            break
        for entry in d.iterdir():
            if entry.name.lower() == target_low and entry.is_file():
                heic_master = entry
                break
        if heic_master is not None:
            break

    if heic_master is None:
        return None

    overlays_dir.mkdir(parents=True, exist_ok=True)
    out_jpg = overlays_dir / f"{stem}.jpg"
    if not out_jpg.exists() or out_jpg.stat().st_size == 0:
        subprocess.run(
            [
                "/usr/bin/sips",
                "-s",
                "format",
                "jpeg",
                "-s",
                "formatOptions",
                "95",
                str(heic_master),
                "--out",
                str(out_jpg),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return out_jpg


def resolve_cut_media_path(
    src: str,
    *,
    proj_dir: Path,
    overlays_dir: Path,
    raw_dir: Path,
) -> Path:
    """Resolves a cut source filename across generated AI restore assets, overlays, raw media, archival folders, and `.HEIC` masters."""
    src_p = Path(src)
    ext_low = src_p.suffix.lower()
    # Still-Level Law: BleeqUP Rover snapshots (`IMG_<epoch_ms>.JPG`) MUST come from the Lightroom-curated, leveled export.
    # If `lr_curated/<stem>.jp(e)g` exists it always wins over the raw dump (which is typically head-tilted).
    if re.fullmatch(r"IMG_\d{13}\.jpe?g", src_p.name, flags=re.IGNORECASE):
        for lr_ext in (".jpg", ".jpeg"):
            lr_cand = raw_dir / "lr_curated" / f"{src_p.stem}{lr_ext}"
            if lr_cand.exists():
                return lr_cand
        print(
            f"  [STILL-LEVEL-LAW WARNING] Raw BleeqUP Rover snapshot '{src_p.name}' is used without a Lightroom-curated export "
            f"(`lr_curated/`); raw Rover stills are head-tilted — run Stage 0.5 `import-stills --open-lr`, level in Lightroom, then re-export."
        )
    if ext_low == ".heic":
        converted = _convert_heic_master_to_scratch_jpeg(
            src_p.stem,
            search_dirs=(raw_dir, raw_dir / "archival", proj_dir, proj_dir / "archival"),
            overlays_dir=overlays_dir,
        )
        if converted is not None:
            return converted

    candidates = (
        overlays_dir / src,
        proj_dir / "overlays" / src,
        proj_dir / src,
        proj_dir / "generated" / "ai_restore" / src,
        proj_dir / "generated" / "nb3" / src,
        raw_dir / src,
        raw_dir / "archival" / src,
        proj_dir / "archival" / src,
    )
    for cand in candidates:
        if cand.exists():
            return cand

    if ext_low in (".jpg", ".jpeg"):
        converted = _convert_heic_master_to_scratch_jpeg(
            src_p.stem,
            search_dirs=(raw_dir, raw_dir / "archival", proj_dir, proj_dir / "archival"),
            overlays_dir=overlays_dir,
        )
        if converted is not None:
            return converted

    return raw_dir / src


def prepare_timeline_restore_cuts(
    cuts_spec: list[dict[str, Any]],
    *,
    proj_dir: Path,
    raw_dir: Path,
    overlays_dir: Path,
    skip_render: bool = False,
    skip_video_encode: bool = False,
    client: Any = None,
    cache_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """
    Resolves declarative archival restoration & story-illustration fields on `cuts_spec`:
      - `archival_treatment`: `"none" | "memory_dissolve" | "restored_color" | "restored_bw" | "living_parallax"`
      - `outpaint_16x9`: `bool` (upgrades still cuts to full-bleed `3840x2160` instead of 62% `blur_pillarbox`)
      - `era_hint` (or legacy `nb3_era_hint`): `str | None`
      - `conceptual_illustration`: `{prompt, era_or_style, stamp_label}`
    Automatically discovers human-approved Lightroom/Photoshop siblings (`<stem>-NN.jpg`/`.tif`, `-Edit`, etc.)
    in the same folder or `archival/` with zero redundant API calls.
    """
    has_restore_work = any(
        (str(c.get("archival_treatment") or "none").strip().lower() != "none")
        or bool(c.get("outpaint_16x9", False))
        or bool(c.get("conceptual_illustration"))
        for c in cuts_spec
    )
    if not has_restore_work:
        return [dict(c) for c in cuts_spec]

    from agvs_core.photo_restore import (
        find_lightroom_restored_sibling,
        generate_vintage_story_illustration,
        outpaint_still_to_16x9,
        render_living_parallax_clip,
        render_memory_dissolve_clip,
        restore_archival_photo,
    )

    gen_dir = proj_dir / "generated" / "ai_restore"
    gen_dir.mkdir(parents=True, exist_ok=True)
    extra_dirs = (raw_dir, raw_dir / "archival", proj_dir, proj_dir / "archival", gen_dir)

    prepared: list[dict[str, Any]] = []
    for raw_cut in cuts_spec:
        c = dict(raw_cut)
        src = str(c.get("source", ""))
        treatment = str(c.get("archival_treatment") or "none").strip().lower()
        wants_outpaint = bool(c.get("outpaint_16x9", False))
        era_hint = c.get("era_hint") or c.get("nb3_era_hint")
        ci_spec = c.get("conceptual_illustration")

        if ci_spec:
            ci_dict = ci_spec if isinstance(ci_spec, dict) else ci_spec.model_dump()
            out_illust = gen_dir / f"{Path(src).stem}_illustration.jpg"
            if not (skip_render and out_illust.exists()):
                generate_vintage_story_illustration(
                    prompt=str(ci_dict["prompt"]),
                    output_path=out_illust,
                    era_or_style=ci_dict.get("era_or_style") or era_hint,
                    stamp_label=ci_dict.get("stamp_label", "AGVS ILLUSTRATED RECONSTRUCTION"),
                    thinking_level=ci_dict.get("thinking_level", "medium"),
                    client=client,
                    cache_dir=cache_dir,
                )
            c["source"] = out_illust.name
            c["is_still"] = True
            c["framing"] = "full_bleed_16x9"
            c.setdefault("ken_burns", {"start_scale": 100.0, "end_scale": 103.8})
            prepared.append(c)
            continue

        if treatment == "none" and not wants_outpaint:
            prepared.append(c)
            continue

        src_path = resolve_cut_media_path(src, proj_dir=proj_dir, overlays_dir=overlays_dir, raw_dir=raw_dir)
        if src_path.suffix.lower() in {".mp4", ".mov", ".m4v"}:
            c["is_still"] = False
            prepared.append(c)
            continue
        dur = float(c["dur"])
        dur_tag = int(round(dur * 100))

        if treatment == "memory_dissolve":
            out_mp4 = gen_dir / f"{src_path.stem}_memory_dissolve_{dur_tag:05d}.mp4"
            plan = render_memory_dissolve_clip(
                src_path,
                out_mp4,
                dur,
                era_hint=era_hint,
                outpaint_16x9=wants_outpaint,
                extra_search_dirs=extra_dirs,
                skip_encode=(skip_render or skip_video_encode),
                client=client,
                cache_dir=cache_dir,
            )
            plan_payload = {
                **plan,
                "original_path": str(plan["original_path"]),
                "color_path": str(plan["color_path"]),
                "output_mp4": str(plan["output_mp4"]),
            }
            c["_memory_dissolve_plan"] = plan_payload
            c["_nb3_memory_dissolve_plan"] = plan_payload
            c["source"] = out_mp4.name
            c["is_still"] = False
            c["src_in"] = 0.0
            c["framing"] = None
            c["silent_camera_audio"] = True
            c["a1_gain"] = -60.0
            prepared.append(c)
            continue

        if treatment == "living_parallax":
            base_still = find_lightroom_restored_sibling(src_path, kind="color", extra_search_dirs=extra_dirs) or src_path
            out_mp4 = gen_dir / f"{src_path.stem}_living_parallax_{dur_tag:05d}.mp4"
            if not (skip_render or skip_video_encode):
                render_living_parallax_clip(
                    base_still,
                    out_mp4,
                    duration_s=dur,
                    era_hint=era_hint,
                    thinking_level="high",
                    outpaint_16x9=True,
                    client=client,
                    cache_dir=cache_dir,
                )
            c["source"] = out_mp4.name
            c["is_still"] = False
            c["src_in"] = 0.0
            c["framing"] = None
            c["silent_camera_audio"] = True
            c["a1_gain"] = -60.0
            prepared.append(c)
            continue

        active_still = src_path
        if treatment in ("restored_color", "restored_bw"):
            sib_kind = "color" if treatment == "restored_color" else "restored_bw"
            sibling = find_lightroom_restored_sibling(src_path, kind=sib_kind, extra_search_dirs=extra_dirs)
            if sibling is not None:
                active_still = sibling
                c["_used_lightroom_sibling"] = True
            else:
                mode = "restore_and_colorize" if treatment == "restored_color" else "restore_only"
                active_still = restore_archival_photo(
                    src_path,
                    output_dir=gen_dir,
                    mode=mode,  # type: ignore[arg-type]
                    era_hint=era_hint,
                    reuse_existing_slot=True,
                    client=client,
                    cache_dir=cache_dir,
                )[0]
                c["_used_lightroom_sibling"] = False

        if wants_outpaint:
            sib_16x9 = (
                find_lightroom_restored_sibling(active_still, kind="16x9", extra_search_dirs=extra_dirs)
                or find_lightroom_restored_sibling(src_path, kind="16x9", extra_search_dirs=extra_dirs)
            )
            if sib_16x9 is not None:
                active_still = sib_16x9
            else:
                out_16x9 = gen_dir / f"{active_still.stem}_16x9.jpg"
                res_16x9 = outpaint_still_to_16x9(
                    active_still,
                    output_path=out_16x9,
                    era_hint=era_hint,
                    client=client,
                    cache_dir=cache_dir,
                )
                assert isinstance(res_16x9, Path)
                active_still = res_16x9
            c["framing"] = "full_bleed_16x9"
            c.setdefault("ken_burns", {"start_scale": 100.0, "end_scale": 104.2})

        c["source"] = active_still.name
        c["is_still"] = True
        prepared.append(c)

    return prepared


prepare_nb3_timeline_cuts = prepare_timeline_restore_cuts


def build_fcproj_document(
    proj_dir: Path,
    raw_dir: Path,
    overlays_dir: Path,
    bgm_track: Path,
    cuts_spec: list[dict[str, Any]],
    expanded_overlays: list[dict[str, Any]],
    boosted_dialogs: list[dict[str, Any]],
    sfx_cues: list[dict[str, Any]],
    vo_cues: list[dict[str, Any]],
    riding_gain_db: float = -8.0,
    edition: str = "en",
    total_dur: float | None = None,
    dimension_lookup: Callable[[Path, bool], tuple[int, int]] | None = None,
    duration_lookup: Callable[[Path], float] | None = None,
    seq_w: int = 3840,
    seq_h: int = 2160,
    bgm_tracks_spec: list[dict[str, Any]] | None = None,
    bgm_in_s: float = 0.0,
    overlay_render_mode: str = "vector_graphics",
    camera_color_match: bool | str = "auto",
    bgm_duck_db_override: float | None = None,
) -> dict[str, Any]:
    """
    Construct an in-memory FilmCraft schema v19 `.fcproj` JSON document with:
    - 4K UHD (3840x2160) 30fps sequence
    - Native GPU vector `ItemKind::Graphic` clips on V2/V3 (`overlay_render_mode="vector_graphics"`)
    - 3-Camera `.cube` color-match LUTs & Lumetri grading on V1 (`camera_color_match="auto"`)
    - Post-bookend zero-gap V1 continuity enforced automatically
    - Caption tracks C1 (`en`), C2 (`uk`), C3 (`ru`) created with `enabled=False` (clean 4K frames)
    - Unified 2.2s `constant_power` A2 outro fade
    """
    studio_root = get_studio_root()
    dim_fn = dimension_lookup or probe_media_dimensions
    dur_fn = duration_lookup or get_audio_duration

    exact_v1_frames = sum(int(round(float(c["dur"]) * 30)) for c in cuts_spec)
    if cuts_spec:
        total_dur = exact_v1_frames / 30.0
    elif total_dur is None:
        total_dur = 0.0
    bgm_tracks_spec = clamp_bgm_tracks_to_duration(bgm_tracks_spec, total_dur) if total_dur > 0 else bgm_tracks_spec

    next_id = 1
    items: dict[str, Any] = {}
    root_children: list[dict[str, int]] = []

    def register_media(
        path: Path,
        kind_type: str,
        width: int | None = None,
        height: int | None = None,
        dur_s: float = 180.0,
        rgba_png: bool = False,
        alpha_movie: bool = False,
    ) -> int:
        nonlocal next_id
        mid = next_id
        next_id += 1
        root_children.append({"Item": mid})
        file_sz = path.stat().st_size if path.exists() else 0
        fp = hashlib.md5(path.name.encode()).hexdigest()[:16]

        if kind_type == "Still":
            is_png = path.suffix.lower() == ".png"
            media_info: dict[str, Any] = {
                "name": path.name,
                "kind": "Still",
                "duration": int(round(dur_s * 30)) * (TICKS_PER_SEC // 30),
                "video": {
                    "width": width or 3840,
                    "height": height or 2160,
                    "frame_rate": {"num": 30, "den": 1},
                    "par": [1, 1],
                    "codec": "PNG" if is_png else "JPG",
                    "pixel_format": "RGBA 8-bit" if (is_png and rgba_png) else "RGB 8-bit",
                    "color": {"matrix": "Bt709", "transfer": "Srgb", "primaries": "Bt709", "range": "Full"},
                    "has_alpha": bool(is_png and rgba_png),
                    "bitrate": None,
                },
                "audio_streams": [],
                "container": "Image",
                "start_timecode": None,
                "file_size": file_sz,
            }
            lbl = "Lavender"
        elif kind_type == "Movie":
            media_info = {
                "name": path.name,
                "kind": "Movie",
                "duration": int(round(dur_s * 30)) * (TICKS_PER_SEC // 30),
                "video": {
                    "width": width or 3840,
                    "height": height or 2160,
                    "frame_rate": {"num": 30, "den": 1},
                    "par": [1, 1],
                    "codec": "ProRes" if alpha_movie else ("HEVC" if "MOV" in path.name.upper() else "H.264"),
                    "pixel_format": "YUVA 4:4:4:4 10-bit" if alpha_movie else "YUV 4:2:0 8-bit",
                    "color": {"matrix": "Bt709", "transfer": "Bt709", "primaries": "Bt709", "range": "Limited"},
                    "has_alpha": bool(alpha_movie),
                    "bitrate": 75000000,
                },
                "audio_streams": [] if alpha_movie else [{"sample_rate": 48000, "channels": 2, "codec": "AAC", "bits_per_sample": None}],
                "container": "QuickTime",
                "start_timecode": None,
                "file_size": file_sz,
            }
            lbl = "Cerulean" if alpha_movie else "Iris"
        else:
            is_wav = path.suffix.lower() == ".wav"
            media_info = {
                "name": path.name,
                "kind": "AudioOnly",
                "duration": int(round(dur_s * 30)) * (TICKS_PER_SEC // 30),
                "audio_streams": [{
                    "sample_rate": 48000 if is_wav else 44100,
                    "channels": 2,
                    "codec": "PCM" if is_wav else "MP3",
                    "bits_per_sample": 16 if is_wav else None,
                }],
                "container": "WAV" if is_wav else "MP3",
                "start_timecode": None,
                "file_size": file_sz,
            }
            lbl = "Teal"

        items[str(mid)] = {
            "id": mid,
            "name": path.name,
            "label": lbl,
            "kind": {
                "Media": {
                    "media": {"File": {"path": str(path.resolve())}},
                    "info": media_info,
                    "interpret": {"frame_rate": None, "par": None, "ignore_alpha": False, "invert_alpha": False},
                    "mark_in": None,
                    "mark_out": None,
                    "markers": [],
                    "offline": False,
                    "proxy": None,
                    "identity": {"size": file_sz, "fingerprint": fp},
                }
            },
            "metadata": {},
            "created": mid,
        }
        return mid

    eff_single_bgm_in_s = max(
        0.0,
        float(
            (bgm_tracks_spec[0].get("bgm_in_s") if bgm_tracks_spec and isinstance(bgm_tracks_spec[0], dict) and "bgm_in_s" in bgm_tracks_spec[0] else bgm_in_s)
            or 0.0
        ),
    )
    bgm_file_dur = max(10.0, dur_fn(bgm_track)) if bgm_track.exists() else max(10.0, total_dur + eff_single_bgm_in_s)
    bgm_media_id = register_media(bgm_track, "AudioOnly", dur_s=max(bgm_file_dur, total_dur + eff_single_bgm_in_s))

    stem_media_ids: dict[str, int] = {}
    bd_aids: dict[int, int] = {}
    bd_by_cut: dict[int, dict[str, Any]] = {}
    stem_max_end: dict[str, float] = {}
    for bd in boosted_dialogs:
        sfile = str(bd["stem_file"])
        req_end = max(
            float(bd.get("stem_dur", bd["dur"])),
            float(bd.get("stem_in", 0.0)) + float(bd["dur"]),
        )
        stem_max_end[sfile] = max(stem_max_end.get(sfile, 0.0), req_end)
    from agvs_core.config import resolve_project_scratch_file

    for bd in boosted_dialogs:
        cnum = int(bd["cut_num"])
        bd_by_cut[cnum] = bd
        sfile = str(bd["stem_file"])
        if sfile not in stem_media_ids:
            stem_p = resolve_project_scratch_file(proj_dir, sfile)
            sdur = dur_fn(stem_p) if stem_p.exists() else stem_max_end[sfile]
            stem_media_ids[sfile] = register_media(
                stem_p,
                "AudioOnly",
                dur_s=max(sdur, stem_max_end[sfile]),
            )
        bd_aids[cnum] = stem_media_ids[sfile]

    alt_vo_lang = edition if edition not in ("en", "") else "ru"
    vo_en_ids: dict[str, tuple[int, float]] = {}
    vo_alt_ids: dict[str, tuple[int, float]] = {}
    for cue in vo_cues:
        ckey = cue["id"]
        p_en = resolve_project_scratch_file(proj_dir, f"voiceover_en_{ckey}_paced.wav")
        p_alt = resolve_project_scratch_file(proj_dir, f"voiceover_{alt_vo_lang}_{ckey}_paced.wav")
        if p_en.exists():
            d_en = dur_fn(p_en)
            vo_en_ids[ckey] = (register_media(p_en, "AudioOnly", dur_s=d_en), d_en)
        if p_alt.exists():
            d_alt = dur_fn(p_alt)
            vo_alt_ids[ckey] = (register_media(p_alt, "AudioOnly", dur_s=d_alt), d_alt)

    sfx_ids: dict[str, tuple[int, float]] = {}
    for sc in sfx_cues:
        sname = sc["file"]
        if sname not in sfx_ids:
            p = studio_root / "03_Audio_Library" / "02_SFX" / sname
            d_sfx = dur_fn(p) if p.exists() else 0.6
            sfx_ids[sname] = (register_media(p, "AudioOnly", dur_s=d_sfx), d_sfx)

    use_vec_overlays = str(overlay_render_mode or "vector_graphics").strip().lower() != "png"
    enable_cam_match = str(camera_color_match).strip().lower() not in ("false", "0", "off", "none", "disable")
    used_lut_profiles: list[str] = []

    overlay_ids: dict[str, int] = {}
    overlay_dims: dict[str, tuple[int, int]] = {}
    for ov in expanded_overlays:
        if use_vec_overlays and is_vector_graphic_overlay(ov):
            continue
        oname = ov["file"]
        if oname not in overlay_ids:
            p = overlays_dir / oname
            if not p.exists() and (proj_dir / "overlays" / oname).exists():
                p = proj_dir / "overlays" / oname
            is_ov_mov = p.suffix.lower() in (".mov", ".webm", ".mp4")
            ov_w, ov_h = (dim_fn(p, not is_ov_mov) if p.exists() else (seq_w, seq_h))
            overlay_dims[oname] = (ov_w, ov_h)
            if is_ov_mov:
                ov_dur = max(float(ov.get("dur_s", 5.0)), dur_fn(p) if p.exists() else 5.0)
                overlay_ids[oname] = register_media(p, "Movie", width=ov_w, height=ov_h, dur_s=ov_dur, alpha_movie=True)
            else:
                overlay_ids[oname] = register_media(p, "Still", width=ov_w, height=ov_h, dur_s=total_dur, rgba_png=True)

    cuts_media_ids: dict[int, int] = {}
    cuts_dims: dict[int, tuple[int, int]] = {}
    cuts_resolved_names: dict[int, str] = {}
    cuts_resolved_paths: dict[int, Path] = {}
    cuts_file_durs: dict[int, float] = {}
    cuts_src_in_override: dict[int, float] = {}
    cuts_is_pillarboxed_still: dict[int, bool] = {}
    still_paths_for_vision: list[Path] = []
    for cut in cuts_spec:
        cnum = int(cut["cut_num"])
        src = str(cut["source"])
        if edition != "en" and src.endswith("_4K.mp4"):
            loc_src = src[:-7] + f"_4K_{edition.upper()}.mp4"
            if (overlays_dir / loc_src).exists() or (raw_dir / loc_src).exists():
                src = loc_src
        is_still = bool(cut.get("is_still", False))
        dur = float(cut["dur"])
        src_in = float(cut.get("src_in", 0.0))
        if is_still and src.lower().startswith("pillarbox_") and cut.get("framing") != "blur_pillarbox_strict":
            orig_stem = Path(src).stem[len("pillarbox_") :]
            for ext_cand in (".jpg", ".JPG", ".jpeg", ".JPEG", ".png", ".PNG"):
                raw_cand = resolve_cut_media_path(
                    f"{orig_stem}{ext_cand}",
                    proj_dir=proj_dir,
                    overlays_dir=overlays_dir,
                    raw_dir=raw_dir,
                )
                if raw_cand.exists():
                    cw, ch = dim_fn(raw_cand, True)
                    if not is_static_chart_or_card(raw_cand.name, cw, ch, seq_w=seq_w, seq_h=seq_h):
                        src = raw_cand.name
                    break
        p = resolve_cut_media_path(src, proj_dir=proj_dir, overlays_dir=overlays_dir, raw_dir=raw_dir)
        # Article IV.2 Full-Bleed Stills Law: photographic stills (4:3, 3:2, 16:10, 16:9, 3:4) render
        # full-bleed via agvs_core.still_choreography; restrict ensure_blur_pillarbox_still strictly
        # to is_static_chart_or_card(name, w, h) or cut.get("framing") == "blur_pillarbox_strict".
        if is_still and p.exists():
            raw_w, raw_h = dim_fn(p, True)
            if should_pillarbox_still_cut(cut, src, raw_w, raw_h, seq_w=seq_w, seq_h=seq_h):
                p = ensure_blur_pillarbox_still(p, overlays_dir, seq_w=seq_w, seq_h=seq_h)
                src = p.name
                cuts_is_pillarboxed_still[cnum] = True
            elif cut.get("framing") == "x3_left_viewport":
                p = ensure_x3_left_viewport_still(p, overlays_dir)
                src = p.name
            elif duration_lookup is None and cut.get("auto_polish") is not False:
                p = ensure_polished_movie_still(p, overlays_dir, raw_dir=raw_dir, crop_to_16x9=True)
                src = p.name
        elif not is_still and cut.get("framing") == "blur_pillarbox" and p.exists():
            raw_w, raw_h = dim_fn(p, False)
            if raw_h > raw_w or abs((raw_w / max(1, raw_h)) - (seq_w / max(1, seq_h))) > 0.15:
                p = ensure_blur_pillarbox_video(p, src_in, dur, overlays_dir, seq_w=seq_w, seq_h=seq_h)
                src = p.name
                src_in = 0.0
                cuts_src_in_override[cnum] = 0.0
        w, h = dim_fn(p, is_still)
        cuts_dims[cnum] = (w, h)
        cuts_resolved_names[cnum] = src
        cuts_resolved_paths[cnum] = p
        if is_still:
            still_paths_for_vision.append(p)
            cuts_file_durs[cnum] = dur + STILL_PREROLL_S + 4.0
            cuts_media_ids[cnum] = register_media(p, "Still", width=w, height=h, dur_s=dur + STILL_PREROLL_S + 4.0)
        else:
            real_m_dur = (
                max(src_in + dur, dur_fn(p))
                if (duration_lookup is None and p.exists())
                else (src_in + dur + 10.0)
            )
            cuts_file_durs[cnum] = real_m_dur
            cuts_media_ids[cnum] = register_media(p, "Movie", width=w, height=h, dur_s=max(real_m_dur, src_in + dur + 10.0))

    still_vision_map = detect_still_subjects_batch(
        still_paths_for_vision,
        cache_file=overlays_dir / ".vision_saliency_cache.json",
        enable_vision=(duration_lookup is None),
    )
    scene_trims_by_cut = compute_per_cut_scene_equalization(
        cuts_spec,
        cuts_resolved_paths,
        cuts_src_in_override=cuts_src_in_override,
        cache_file=overlays_dir / ".scene_luma_cache.json",
        enabled=(enable_cam_match and duration_lookup is None),
    )
    recent_kb_styles: list[str] = []
    still_seq_idx = 0

    ticks_per_frame = TICKS_PER_SEC // 30
    v1_items: list[dict[str, Any]] = []
    a1_items: list[dict[str, Any]] = []
    v2_items: list[dict[str, Any]] = []
    v3_items: list[dict[str, Any]] = []
    v4_items: list[dict[str, Any]] = []
    a2_items: list[dict[str, Any]] = []
    a3_items: list[dict[str, Any]] = []
    a4_items: list[dict[str, Any]] = []
    a5_items: list[dict[str, Any]] = []

    curr_frame = 0
    dialog_speech_windows: list[tuple[float, float]] = []
    # Pre-compute per-cut timeline start frames and voiced boundaries so `SPEECH-GUARD` L-cut overhangs
    # play in full inside `.fcproj` across silent/still follow-on cuts without colliding with the next voice!
    cut_start_frames_map: dict[int, int] = {}
    tmp_frame = 0
    for c_pre in cuts_spec:
        cn_pre = int(c_pre["cut_num"])
        cut_start_frames_map[cn_pre] = tmp_frame
        tmp_frame += int(round(float(c_pre["dur"]) * 30))
    active_vo_ids_for_overhang = vo_alt_ids if (edition != "en" and vo_alt_ids) else vo_en_ids
    vo_start_frames_sorted = sorted(
        int(round(float(vc["start_s"]) * 30))
        for vc in vo_cues
        if (not active_vo_ids_for_overhang or vc.get("id") in active_vo_ids_for_overhang)
    )
    a1_overhang_end_frame = 0

    for idx_cut, cut in enumerate(cuts_spec):
        cnum = int(cut["cut_num"])
        src = cuts_resolved_names[cnum]
        is_still = bool(cut.get("is_still", False))
        src_in = cuts_src_in_override.get(cnum, float(cut.get("src_in", 0.0)))
        dur = float(cut["dur"])
        a1_gain = cut.get("a1_gain")

        dur_frames = int(round(dur * 30))
        cut_start_s = curr_frame / 30.0
        start_ticks = curr_frame * ticks_per_frame
        dur_ticks = dur_frames * ticks_per_frame
        in_ticks = int(round((STILL_PREROLL_S if is_still and not cut.get("ken_burns") else src_in) * 30)) * ticks_per_frame
        mid = cuts_media_ids[cnum]
        w, h = cuts_dims[cnum]
        if cnum in bd_by_cut:
            bd_cfg = bd_by_cut[cnum]
            if bd_cfg.get("duck_bgm", True):
                eff_bd_dur = max(dur, float(bd_cfg.get("stem_dur", bd_cfg.get("dur", dur))))
                stem_file_p = resolve_project_scratch_file(proj_dir, str(bd_cfg["stem_file"]))
                if "duck_start_offset_s" in bd_cfg or "duck_end_offset_s" in bd_cfg or duration_lookup is not None or not stem_file_p.exists():
                    duck_off = max(0.0, float(bd_cfg.get("duck_start_offset_s", 0.0)))
                    duck_end = min(eff_bd_dur, float(bd_cfg["duck_end_offset_s"])) if "duck_end_offset_s" in bd_cfg else eff_bd_dur
                    if cut_start_s + duck_off < cut_start_s + duck_end:
                        dialog_speech_windows.append((cut_start_s + duck_off, cut_start_s + duck_end))
                else:
                    dialog_speech_windows.extend(
                        detect_stem_speech_subwindows(
                            stem_file_p,
                            cut_start_s=cut_start_s,
                            stem_in_s=float(bd_cfg.get("stem_in", 0.0)),
                            dur_s=eff_bd_dur,
                        )
                    )

        if is_still and cut.get("ken_burns"):
            kb = cut["ken_burns"]
            clip_effects = [
                make_motion_ken_burns(
                    dur,
                    w,
                    h,
                    seq_w,
                    seq_h,
                    start_pos=kb.get("start_pos"),
                    end_pos=kb.get("end_pos"),
                    start_scale=kb.get("start_scale"),
                    end_scale=kb.get("end_scale"),
                )
            ]
            clip_scale_to_frame = False
        elif is_still and (cut.get("framing") == "blur_pillarbox_strict" or cuts_is_pillarboxed_still.get(cnum, False)):
            clip_effects = [
                make_motion_ken_burns(
                    dur,
                    w,
                    h,
                    seq_w,
                    seq_h,
                    start_pos=[seq_w / 2.0, seq_h / 2.0],
                    end_pos=[seq_w / 2.0, seq_h / 2.0],
                    start_scale=100.0,
                    end_scale=103.5,
                )
            ]
            in_ticks = 0
            clip_scale_to_frame = False
        elif cut.get("framing") == "x3_left_viewport":
            vp_scale = round(max(1154.0 / max(1, w), 2050.0 / max(1, h)) * 100.0, 3)
            clip_effects = [make_static_motion(w, h, seq_w, seq_h, scale=vp_scale, pos=(686.0, 1080.0))]
            in_ticks = 0
            clip_scale_to_frame = False
        elif cut.get("motion"):
            mot = cut["motion"]
            m_rot = float(mot.get("rotation", cut.get("rotation_deg", 0.0)) or 0.0)
            m_scale = float(mot.get("scale", 100.0))
            if abs(m_rot) > 1e-6 and mot.get("pos") is None:
                m_scale = max(m_scale, min_rotation_cover_scale_pct(m_rot, seq_w / max(1, seq_h)))
            m_pos = mot.get("pos")
            clip_effects = [
                make_static_motion(
                    w, h, seq_w, seq_h,
                    scale=m_scale,
                    pos=(float(m_pos[0]), float(m_pos[1])) if m_pos else None,
                    rotation=m_rot,
                )
            ]
            clip_scale_to_frame = bool(mot.get("scale_to_frame", False))
        elif is_still:
            p_still = cuts_resolved_paths[cnum]
            if is_static_chart_or_card(src, w, h, seq_w=seq_w, seq_h=seq_h):
                kb_eff, _ = build_ken_burns_keyframes(
                    "chart_focus_push",
                    {"kind": "chart", "primary": (0.56, 0.46), "secondary": (0.50, 0.50)},
                    dur,
                    w,
                    h,
                    seq_w=seq_w,
                    seq_h=seq_h,
                    source_in_s=STILL_PREROLL_S,
                )
            else:
                det = still_vision_map.get(str(p_still), {})
                anchors = extract_story_anchors(det, w, h)
                if cut.get("ken_burns_focus"):
                    fu, fv = cut["ken_burns_focus"]
                    anchors["primary"] = (float(fu), float(fv))
                if cut.get("ken_burns_start"):
                    su, sv = cut["ken_burns_start"]
                    anchors["secondary"] = (float(su), float(sv))
                    anchors["explicit_start"] = True
                if cut.get("ken_burns_zoom_start") is not None:
                    anchors["zoom_start"] = float(cut["ken_burns_zoom_start"])
                if cut.get("ken_burns_zoom_end") is not None:
                    anchors["zoom_end"] = float(cut["ken_burns_zoom_end"])
                if cut.get("ken_burns_target_xy"):
                    tx, ty = cut["ken_burns_target_xy"]
                    anchors["target_screen_xy"] = (float(tx), float(ty))
                chosen_style = choose_ken_burns_style(
                    anchors,
                    w,
                    h,
                    recent_kb_styles,
                    cut_index=still_seq_idx,
                    explicit_style=cut.get("ken_burns_style"),
                )
                recent_kb_styles.append(chosen_style)
                still_seq_idx += 1
                kb_eff, _ = build_ken_burns_keyframes(
                    chosen_style,
                    anchors,
                    dur,
                    w,
                    h,
                    seq_w=seq_w,
                    seq_h=seq_h,
                    source_in_s=STILL_PREROLL_S,
                )
            clip_effects = [kb_eff]
            clip_scale_to_frame = False
        else:
            if "rotation_deg" in cut and cut.get("rotation_deg") is not None:
                rot_deg = float(cut.get("rotation_deg") or 0.0)
            elif (
                not cut.get("disable_auto_horizon_level")
                and Path(src).name.upper().startswith("DJI_")
                and cuts_resolved_paths.get(cnum) is not None
            ):
                from agvs_core.still_choreography import detect_video_static_horizon_roll_deg

                rot_deg = detect_video_static_horizon_roll_deg(
                    cuts_resolved_paths[cnum],
                    start_s=src_in,
                    dur_s=dur,
                    cache_dir=overlays_dir,
                )
                if abs(rot_deg) >= 1.5:
                    cut["_auto_leveled_rotation_deg"] = rot_deg
            else:
                rot_deg = 0.0
            auto_scale = max(
                float(cut.get("scale_pct", 100.0) or 100.0),
                min_rotation_cover_scale_pct(rot_deg, seq_w / max(1, seq_h)),
            )
            clip_effects = [make_static_motion(w, h, seq_w, seq_h, scale=auto_scale, rotation=rot_deg)]
            clip_scale_to_frame = True

        if enable_cam_match:
            cam_prof = detect_camera_color_profile(src, cut=cut, is_still=is_still)
            if cam_prof:
                if cam_prof not in used_lut_profiles:
                    used_lut_profiles.append(cam_prof)
                # Keep `use_project_lut_ref=False` so `lumetri` executes 100% in Metal WGSL (`gpufx.rs:616`)!
                clip_effects = [
                    build_camera_lumetri_effect(
                        cam_prof,
                        use_project_lut_ref=False,
                        scene_trim=scene_trims_by_cut.get(cnum),
                    )
                ] + clip_effects

        v1_items.append({
            "id": next_id,
            "item": mid,
            "name": src,
            "label": "Iris" if not is_still else "Lavender",
            "start": start_ticks,
            "duration": dur_ticks,
            "source_in": in_ticks,
            "speed": 1.0,
            "reverse": False,
            "enabled": True,
            "link": None,
            "group": None,
            "effects": clip_effects,
            "markers": [],
            "gain_db": 0.0,
            "essential_sound": None,
            "frame_hold": None,
            "scale_to_frame": clip_scale_to_frame,
        })
        next_id += 1

        if cnum in bd_by_cut:
            cid_a1 = next_id
            next_id += 1
            bd = bd_by_cut[cnum]
            stem_in_s = float(bd.get("stem_in", 0.0))
            stem_in_ticks = int(round(stem_in_s * 30)) * ticks_per_frame
            eff_stem_dur_s = max(dur, float(bd.get("_effective_stem_dur", dur)) - stem_in_s)
            eff_stem_frames = max(dur_frames, int(round(eff_stem_dur_s * 30)))

            # Bound L-cut overhang ONLY before the next active boosted dialogue cut, active edition VO, or closing bookend
            # NEVER cancel an L-cut overhang just because outdoor ambient road noise has a1_gain > -35.0!
            max_end_frame = tmp_frame
            for nxt_c in cuts_spec[idx_cut + 1 :]:
                nxt_cn = int(nxt_c["cut_num"])
                nxt_st_f = cut_start_frames_map[nxt_cn]
                nxt_src = str(nxt_c.get("source", ""))
                nxt_blocks_overhang = (nxt_cn in bd_by_cut) or (
                    nxt_src.startswith("bookend_") and not nxt_c.get("allow_bookend_audio", False)
                )
                if nxt_blocks_overhang:
                    max_end_frame = min(max_end_frame, nxt_st_f)
                    break
            for vf in vo_start_frames_sorted:
                if vf >= curr_frame + dur_frames - 2:
                    max_end_frame = min(max_end_frame, vf)
                    break

            allowed_a1_frames = max(dur_frames, min(eff_stem_frames, max_end_frame - curr_frame))
            if eff_stem_frames > allowed_a1_frames + 4 and edition == "en":
                blocked_s = (eff_stem_frames - allowed_a1_frames) / 30.0
                print(
                    f"  [SPEECH-AUDIT WARNING] Cut {cnum} ({bd['stem_file']}) needed +{blocked_s:.2f}s speech tail "
                    f"at {cut_start_s + dur:.2f}s, but was blocked by an immediately adjacent speech/VO cue! "
                    f"Extend Cut {cnum}'s `dur` in timeline_spec.json."
                )
            a1_overhang_end_frame = max(a1_overhang_end_frame, curr_frame + allowed_a1_frames)
            a1_items.append({
                "id": cid_a1,
                "item": bd_aids[cnum],
                "name": bd["stem_file"],
                "label": "Caribbean",
                "start": start_ticks,
                "duration": allowed_a1_frames * ticks_per_frame,
                "source_in": stem_in_ticks,
                "speed": 1.0,
                "reverse": False,
                "enabled": True,
                "link": None,
                "group": None,
                "effects": [],
                "markers": [],
                "gain_db": float(bd.get("mix_gain_db", 0.0)),
                "frame_hold": None,
                "scale_to_frame": False,
            })
        elif (
            not is_still
            and not cut.get("silent_camera_audio", False)
            and not (str(src).startswith("bookend_") and not cut.get("allow_bookend_audio", False))
        ):
            eff_a1_start_f = max(curr_frame, a1_overhang_end_frame)
            rem_a1_frames = (curr_frame + dur_frames) - eff_a1_start_f
            if rem_a1_frames > 0:
                shift_ticks = (eff_a1_start_f - curr_frame) * ticks_per_frame
                cid_a1 = next_id
                next_id += 1
                a1_items.append({
                    "id": cid_a1,
                    "item": mid,
                    "name": src,
                    "label": "Iris",
                    "start": eff_a1_start_f * ticks_per_frame,
                    "duration": rem_a1_frames * ticks_per_frame,
                    "source_in": in_ticks + shift_ticks,
                    "speed": 1.0,
                    "reverse": False,
                    "enabled": True,
                    "link": None,
                    "group": None,
                    "effects": [],
                    "markers": [],
                    "gain_db": float(a1_gain if a1_gain is not None else -14.0),
                    "frame_hold": None,
                    "scale_to_frame": False,
                })
        curr_frame += dur_frames

    for ov in expanded_overlays:
        target_track = ov.get("track", "V2")
        if use_vec_overlays and is_vector_graphic_overlay(ov):
            gid = next_id
            next_id += 1
            items[str(gid)] = make_graphic_project_item(gid, width=seq_w, height=seq_h)
            clip_id = next_id
            next_id += 1
            item_dict = build_vector_graphic_track_clip(
                clip_id=clip_id,
                graphic_item_id=gid,
                ov=ov,
                seq_w=seq_w,
                seq_h=seq_h,
            )
        else:
            oname = ov["file"]
            st_s = float(ov["start_s"])
            dur_s = float(ov["dur_s"])
            fade_in_s = float(ov.get("fade_in_s", 0.25))
            fade_out_s = float(ov.get("fade_out_s", 0.30))
            ov_src_w, ov_src_h = overlay_dims.get(oname, (seq_w, seq_h))
            ov_effects = [make_static_motion(ov_src_w, ov_src_h, seq_w, seq_h)]
            if fade_in_s > 0.01 or fade_out_s > 0.01:
                ov_effects.append(make_opacity_in_out(dur_s, fade_in_s=fade_in_s, fade_out_s=fade_out_s))
            item_dict = {
                "id": next_id,
                "item": overlay_ids[oname],
                "name": Path(oname).name,
                "label": "Cerulean" if target_track == "V2" else ("Mango" if target_track == "V3" else "Lavender"),
                "start": int(round(st_s * 30)) * ticks_per_frame,
                "duration": int(round(dur_s * 30)) * ticks_per_frame,
                "source_in": 0,
                "speed": 1.0,
                "reverse": False,
                "enabled": True,
                "link": None,
                "group": None,
                "effects": ov_effects,
                "markers": [],
                "gain_db": 0.0,
                "frame_hold": None,
                "scale_to_frame": True,
            }
            next_id += 1
        if target_track == "V4":
            v4_items.append(item_dict)
        elif target_track == "V3":
            v3_items.append(item_dict)
        else:
            v2_items.append(item_dict)

    active_vo_map = vo_alt_ids if edition != "en" else vo_en_ids
    vo_speech_windows: list[tuple[float, float]] = []
    for cue in vo_cues:
        ckey = cue["id"]
        st_s = float(cue["start_s"])
        if ckey in active_vo_map:
            _, v_dur = active_vo_map[ckey]
            vo_speech_windows.append((st_s, st_s + v_dur))
    all_speech_windows = dialog_speech_windows + vo_speech_windows
    eff_duck_arg = float(bgm_duck_db_override) if bgm_duck_db_override is not None else DEFAULT_BGM_DUCK_DB
    bgm_duck_db = eff_duck_arg
    if bgm_duck_db_override is None and bgm_track.exists() and duration_lookup is None:
        try:
            bgm_duck_db = float(calculate_bgm_gains(bgm_track, duck_amount_db=eff_duck_arg)["swell_boost_db"])
        except Exception:
            bgm_duck_db = DEFAULT_BGM_DUCK_DB

    last_bgm_clip_id = None
    if bgm_tracks_spec and len(bgm_tracks_spec) > 1:
        from agvs_core.config import resolve_bgm_track_path

        prev_end_frames = 0
        for b_idx, b_item in enumerate(bgm_tracks_spec):
            bp = resolve_bgm_track_path(b_item["file"], studio_root=studio_root)
            b_src_offset_s = max(0.0, float(b_item.get("bgm_in_s", 0.0) or 0.0))
            bp_dur = max(10.0, dur_fn(bp)) if bp.exists() else max(10.0, total_dur + b_src_offset_s)
            b_mid = bgm_media_id if bp.resolve() == bgm_track.resolve() else register_media(bp, "AudioOnly", dur_s=max(bp_dur, total_dur + b_src_offset_s))
            raw_start_s = float(b_item.get("start_s", 0.0))
            bst_frames = max(prev_end_frames, int(round(raw_start_s * 30)))
            overlap_shift_s = max(0.0, (bst_frames / 30.0) - raw_start_s)
            bend_frames = min(int(round(float(b_item.get("end_s", total_dur)) * 30)), int(round(total_dur * 30)))
            rem_frames = max(0, bend_frames - bst_frames)
            seg_cursor_frames = bst_frames
            cur_src_in_s = (b_src_offset_s + overlap_shift_s) % bp_dur if bp_dur > 0 else 0.0
            if bp.exists() and duration_lookup is None:
                b_cal = calculate_bgm_gains(bp, duck_amount_db=eff_duck_arg, start_s=cur_src_in_s, dur_s=max(1.0, rem_frames / 30.0))
                track_gain_db = float(b_cal["riding_gain_db"])
                track_duck_db = eff_duck_arg if bgm_duck_db_override is not None else float(b_cal["swell_boost_db"])
            else:
                track_gain_db = float(riding_gain_db)
                track_duck_db = bgm_duck_db
            prev_same_song = b_idx > 0 and str(bgm_tracks_spec[b_idx - 1].get("file")) == str(b_item.get("file"))
            next_same_song = (b_idx + 1 < len(bgm_tracks_spec)) and str(bgm_tracks_spec[b_idx + 1].get("file")) == str(b_item.get("file"))
            default_track_fin = 0.6 if b_idx == 0 else (0.0 if prev_same_song else 2.4)
            default_track_fout = 2.4 if b_idx == len(bgm_tracks_spec) - 1 else (0.0 if next_same_song else 3.0)
            track_fin_s = float(b_item["fade_in_s"]) if b_item.get("fade_in_s") is not None else default_track_fin
            track_fout_s = float(b_item["fade_out_s"]) if b_item.get("fade_out_s") is not None else default_track_fout
            first_seg_of_track = True
            while rem_frames > 0:
                avail_frames = max(1, int(round((bp_dur - cur_src_in_s) * 30)))
                seg_frames = min(avail_frames, rem_frames)
                is_last_seg_of_track = (rem_frames - seg_frames) <= 0
                seg_cursor_s = seg_cursor_frames / 30.0
                seg_dur = seg_frames / 30.0
                seg_lift_pts = (
                    compute_bgm_dynamic_lift_curve(bp, src_in_s=cur_src_in_s, seg_dur_s=seg_dur, riding_gain_db=track_gain_db)
                    if bp.exists() and duration_lookup is None
                    else []
                )
                bgm_clip_id = next_id
                next_id += 1
                last_bgm_clip_id = bgm_clip_id
                a2_items.append({
                    "id": bgm_clip_id,
                    "item": b_mid,
                    "name": bp.name,
                    "label": "Caribbean",
                    "start": seg_cursor_frames * ticks_per_frame,
                    "duration": seg_frames * ticks_per_frame,
                    "source_in": int(round(cur_src_in_s * TICKS_PER_SEC)),
                    "speed": 1.0,
                    "reverse": False,
                    "enabled": True,
                    "link": None,
                    "group": None,
                    "effects": make_bgm_ducking_effects(
                        seg_cursor_s,
                        seg_dur,
                        all_speech_windows,
                        duck_db=track_duck_db,
                        ramp_s=BGM_DUCK_RAMP_S,
                        intro_fade_s=track_fin_s if first_seg_of_track else 0.0,
                        outro_fade_s=track_fout_s if is_last_seg_of_track else 0.0,
                        source_in_s=cur_src_in_s,
                        lift_points=seg_lift_pts,
                    ),
                    "markers": [],
                    "gain_db": track_gain_db,
                    "frame_hold": None,
                    "scale_to_frame": False,
                })
                first_seg_of_track = False
                cur_src_in_s = 0.0
                seg_cursor_frames += seg_frames
                rem_frames -= seg_frames
            prev_end_frames = seg_cursor_frames
    else:
        total_frames = int(round(total_dur * 30))
        rem_frames = total_frames
        bgm_cursor_frames = 0
        cur_src_in_s = eff_single_bgm_in_s % bgm_file_dur if bgm_file_dur > 0 else 0.0
        while rem_frames > 0:
            avail_frames = max(1, int(round((bgm_file_dur - cur_src_in_s) * 30)))
            seg_frames = min(avail_frames, rem_frames)
            bgm_cursor_s = bgm_cursor_frames / 30.0
            seg_dur = seg_frames / 30.0
            seg_lift_pts = (
                compute_bgm_dynamic_lift_curve(bgm_track, src_in_s=cur_src_in_s, seg_dur_s=seg_dur, riding_gain_db=float(riding_gain_db))
                if bgm_track.exists() and duration_lookup is None
                else []
            )
            bgm_clip_id = next_id
            next_id += 1
            last_bgm_clip_id = bgm_clip_id
            a2_items.append({
                "id": bgm_clip_id,
                "item": bgm_media_id,
                "name": bgm_track.name,
                "label": "Caribbean",
                "start": bgm_cursor_frames * ticks_per_frame,
                "duration": seg_frames * ticks_per_frame,
                "source_in": int(round(cur_src_in_s * TICKS_PER_SEC)),
                "speed": 1.0,
                "reverse": False,
                "enabled": True,
                "link": None,
                "group": None,
                "effects": make_bgm_ducking_effects(
                    bgm_cursor_s,
                    seg_dur,
                    all_speech_windows,
                    duck_db=bgm_duck_db,
                    ramp_s=BGM_DUCK_RAMP_S,
                    intro_fade_s=0.6 if bgm_cursor_frames == 0 else 0.0,
                    source_in_s=cur_src_in_s,
                    lift_points=seg_lift_pts,
                ),
                "markers": [],
                "gain_db": float(riding_gain_db),
                "frame_hold": None,
                "scale_to_frame": False,
            })
            cur_src_in_s = 0.0
            bgm_cursor_frames += seg_frames
            rem_frames -= seg_frames

    a2_items.sort(key=lambda x: x["start"])
    a2_transitions = []
    for idx_a2 in range(len(a2_items) - 1):
        c_prev = a2_items[idx_a2]
        c_next = a2_items[idx_a2 + 1]
        cut_ticks = c_next["start"]
        # Only use CenterAtCut constant_power when c_next has >= 0.8s of source_in pre-roll handle (e.g. same-song loop/re-lock);
        # different-song transitions already use smooth multi-second S-curve volume fade-out & fade-in keyframes!
        if abs((c_prev["start"] + c_prev["duration"]) - cut_ticks) <= ticks_per_frame * 2 and int(c_next.get("source_in", 0)) >= int(0.8 * TICKS_PER_SEC):
            xfade_ticks = int(round(1.0 * 30)) * ticks_per_frame
            if c_prev["duration"] > xfade_ticks * 2 and c_next["duration"] > xfade_ticks * 2:
                tid_xf = next_id
                next_id += 1
                a2_transitions.append({
                    "id": tid_xf,
                    "effect": {"effect": "constant_power", "enabled": True, "params": {}},
                    "start": max(0, cut_ticks - xfade_ticks // 2),
                    "duration": xfade_ticks,
                    "from": c_prev["id"],
                    "to": c_next["id"],
                    "align": "CenterAtCut",
                    "reverse": False,
                })
    if a2_items:
        last_bgm_clip = a2_items[-1]
        last_bgm_clip_id = last_bgm_clip["id"]
        tid_outro = next_id
        next_id += 1
        outro_fade_s = 2.2
        outro_ticks = int(round(outro_fade_s * 30)) * ticks_per_frame
        end_ticks = last_bgm_clip["start"] + last_bgm_clip["duration"]
        a2_transitions.append({
            "id": tid_outro,
            "effect": {"effect": "constant_power", "enabled": True, "params": {}},
            "start": max(last_bgm_clip["start"], end_ticks - outro_ticks),
            "duration": outro_ticks,
            "from": last_bgm_clip_id,
            "to": None,
            "align": "EndAtCut",
            "reverse": False,
        })

    for sc in sfx_cues:
        sname = sc["file"]
        st_s = resolve_sfx_start_s(sname, float(sc["start_s"]), align_peak=bool(sc.get("align_peak", False)))
        sgain = float(sc.get("gain_db", -10.0))
        sfx_mid, dur = sfx_ids[sname]
        a3_items.append({
            "id": next_id,
            "item": sfx_mid,
            "name": Path(sname).name,
            "label": "Mango",
            "start": int(round(st_s * 30)) * ticks_per_frame,
            "duration": int(round(dur * 30)) * ticks_per_frame,
            "source_in": 0,
            "speed": 1.0,
            "reverse": False,
            "enabled": True,
            "link": None,
            "group": None,
            "effects": [],
            "markers": [],
            "gain_db": sgain,
            "frame_hold": None,
            "scale_to_frame": False,
        })
        next_id += 1

    for cue in vo_cues:
        ckey = cue["id"]
        st_s = float(cue["start_s"])
        if ckey in vo_en_ids:
            en_mid, dur_en = vo_en_ids[ckey]
            a4_items.append({
                "id": next_id,
                "item": en_mid,
                "name": f"voiceover_en_{ckey}_paced.wav",
                "label": "Forest",
                "start": int(round(st_s * 30)) * ticks_per_frame,
                "duration": int(round(dur_en * 30)) * ticks_per_frame,
                "source_in": 0,
                "speed": 1.0,
                "reverse": False,
                "enabled": True,
                "link": None,
                "group": None,
                "effects": [],
                "markers": [],
                "gain_db": 0.0,
                "frame_hold": None,
                "scale_to_frame": False,
            })
            next_id += 1

        if ckey in vo_alt_ids:
            ru_mid, dur_ru = vo_alt_ids[ckey]
            a5_items.append({
                "id": next_id,
                "item": ru_mid,
                "name": f"voiceover_{alt_vo_lang}_{ckey}_paced.wav",
                "label": "Forest",
                "start": int(round(st_s * 30)) * ticks_per_frame,
                "duration": int(round(dur_ru * 30)) * ticks_per_frame,
                "source_in": 0,
                "speed": 1.0,
                "reverse": False,
                "enabled": True,
                "link": None,
                "group": None,
                "effects": [],
                "markers": [],
                "gain_db": 0.0,
                "frame_hold": None,
                "scale_to_frame": False,
            })
            next_id += 1

    def parse_srt(srt_file: Path) -> list[dict[str, Any]]:
        caps = []
        nonlocal next_id
        if not srt_file.exists():
            return caps
        content = srt_file.read_text(encoding="utf-8")
        for b in content.strip().split("\n\n"):
            b_lines = [ln.strip() for ln in b.splitlines() if ln.strip()]
            if len(b_lines) >= 3 and "-->" in b_lines[1]:
                t_parts = b_lines[1].split("-->")
                st = int(t_parts[0].split(":")[0]) * 3600 + int(t_parts[0].split(":")[1]) * 60 + float(t_parts[0].split(":")[2].replace(",", "."))
                et = int(t_parts[1].split(":")[0]) * 3600 + int(t_parts[1].split(":")[1]) * 60 + float(t_parts[1].split(":")[2].replace(",", "."))
                cid = next_id
                next_id += 1
                caps.append({
                    "id": cid,
                    "text": sanitize_caption_text(" ".join(b_lines[2:])),
                    "speaker": None,
                    "cue_id": None,
                    "settings": "",
                    "start": int(round(st * 30)) * ticks_per_frame,
                    "duration": int(round((et - st) * 30)) * ticks_per_frame,
                })
        return caps

    c1_en = parse_srt(proj_dir / "captions.en.srt")
    c2_ua = parse_srt(proj_dir / "captions.ua.srt")
    c3_ru = parse_srt(proj_dir / "captions.ru.srt")
    c4_es = parse_srt(proj_dir / "captions.es.srt")
    c5_tr = parse_srt(proj_dir / "captions.tr.srt")

    cap_style = {
        "font": "Inter",
        "size": 54.0,
        "color": [255, 255, 255, 255],
        "background": True,
        "background_color": [0, 0, 0, 191],
        "align": "Center",
        "anchor": "Bottom",
        "margin": 0.08,
        "line_spacing": 1.25,
        "outline": 0.0,
        "outline_color": [0, 0, 0, 255],
        "font_style": "SemiBold",
    }

    # FilmCraft's Rust timeline evaluator uses binary search (`partition_point`) over track items:
    # EVERY video and audio track MUST be strictly sorted by `start` ticks, and overlay tracks
    # (V2/V3/V4) must never suffer 1-frame rounding overlaps!
    for trk_list in (v2_items, v3_items, v4_items, a1_items, a2_items, a3_items, a4_items, a5_items):
        trk_list.sort(key=lambda x: int(x.get("start", 0)))
    for ov_list in (v2_items, v3_items, v4_items):
        cleaned_ov: list[dict[str, Any]] = []
        for it in ov_list:
            if cleaned_ov and cleaned_ov[-1]["start"] + cleaned_ov[-1]["duration"] > it["start"]:
                avail = it["start"] - cleaned_ov[-1]["start"]
                if avail >= ticks_per_frame:
                    cleaned_ov[-1]["duration"] = avail
                else:
                    continue
            cleaned_ov.append(it)
        ov_list[:] = cleaned_ov

    v1_transitions, next_id = plan_v1_transitions(
        cuts_spec=cuts_spec,
        v1_items=v1_items,
        file_durations_s=cuts_file_durs,
        next_id_start=next_id,
    )
    v1_transitions = sanitize_v1_transitions_for_clean_decode(v1_transitions, v1_items, cuts_spec=cuts_spec)

    # Smooth 0.35s (`A1_BOUNDARY_FADE_S`) audio J/L crossfades across abutting distinct-source A1 boundaries
    a1_fade_s = float(getattr(_audio_dsp_mod, "A1_BOUNDARY_FADE_S", A1_BOUNDARY_FADE_S))
    a1_xfade_ticks = max(ticks_per_frame * 2, int(round(a1_fade_s * 30)) * ticks_per_frame)
    a1_transitions: list[dict[str, Any]] = []
    a1_has_head_xf: set[int] = set()
    a1_has_tail_xf: set[int] = set()
    for idx_a1 in range(len(a1_items) - 1):
        c_prev = a1_items[idx_a1]
        c_next = a1_items[idx_a1 + 1]
        cut_ticks = int(c_next["start"])
        if abs((int(c_prev["start"]) + int(c_prev["duration"])) - cut_ticks) <= ticks_per_frame * 2:
            same_continuous_stem = (
                c_prev.get("item") == c_next.get("item")
                and abs((int(c_prev.get("source_in", 0)) + int(c_prev["duration"])) - int(c_next.get("source_in", 0)))
                <= ticks_per_frame * 2
            )
            if same_continuous_stem:
                a1_has_tail_xf.add(int(c_prev["id"]))
                a1_has_head_xf.add(int(c_next["id"]))
                continue
            if int(c_prev["duration"]) > a1_xfade_ticks * 2 and int(c_next["duration"]) > a1_xfade_ticks * 2:
                tid_a1 = next_id
                next_id += 1
                can_center = int(c_next.get("source_in", 0)) >= (a1_xfade_ticks // 2)
                align_mode = "CenterAtCut" if can_center else "StartAtCut"
                st_xf = max(0, cut_ticks - a1_xfade_ticks // 2) if can_center else cut_ticks
                a1_transitions.append({
                    "id": tid_a1,
                    "effect": {"effect": "constant_power", "enabled": True, "params": {}},
                    "start": st_xf,
                    "duration": a1_xfade_ticks,
                    "from": c_prev["id"],
                    "to": c_next["id"],
                    "align": align_mode,
                    "reverse": False,
                })
                a1_has_tail_xf.add(int(c_prev["id"]))
                a1_has_head_xf.add(int(c_next["id"]))

    for c_a1 in a1_items:
        if c_a1.get("label") == "Iris" and not c_a1.get("effects"):
            c_dur_s = int(c_a1["duration"]) / float(TICKS_PER_SEC)
            if c_dur_s >= a1_fade_s * 2.5:
                fin_s = a1_fade_s if int(c_a1["id"]) not in a1_has_head_xf else None
                fout_s = a1_fade_s if int(c_a1["id"]) not in a1_has_tail_xf else None
                if fin_s or fout_s:
                    c_a1["effects"] = make_volume_effect(fade_in_s=fin_s, fade_out_s=fout_s, duration_s=c_dur_s)

    seq_id = next_id
    next_id += 1
    root_children.append({"Item": seq_id})

    def make_track(tid: int, kind: str, name: str, track_items: list[dict[str, Any]], transitions: list[dict[str, Any]] | None = None, muted: bool = False) -> dict[str, Any]:
        return {
            "id": tid,
            "kind": kind,
            "name": name,
            "enabled": True,
            "locked": False,
            "sync_lock": True,
            "muted": muted,
            "solo": False,
            "channels": "Stereo",
            "volume_db": 0.0,
            "pan": 0.0,
            "effects": [],
            "mixer": {"mode": "Read", "output": None, "record_arm": False, "solo_safe": False, "input_map": "Stereo"},
            "items": track_items,
            "transitions": transitions or [],
        }

    seq_markers: list[dict[str, Any]] = []
    try:
        spec_for_mk = json.loads((proj_dir / "timeline_spec.json").read_text(encoding="utf-8")) if (proj_dir / "timeline_spec.json").exists() else {}
    except Exception:
        spec_for_mk = {}
    _VALID_MARKER_COLORS = {
        "Violet", "Iris", "Caribbean", "Lavender", "Cerulean", "Forest", "Rose", "Mango",
        "Purple", "Blue", "Teal", "Magenta", "Tan", "Green", "Brown", "Yellow",
    }
    _MARKER_COLOR_ALIASES = {"Cyan": "Cerulean", "Orange": "Mango", "Red": "Rose"}
    for mk in (spec_for_mk.get("review_markers") or []):
        if not isinstance(mk, dict):
            continue
        mk_t = max(0.0, float(mk.get("time_s", 0.0)))
        mk_d = max(0.0, float(mk.get("dur_s", 0.0)))
        raw_col = str(mk.get("color") or "Green").strip()
        eff_col = _MARKER_COLOR_ALIASES.get(raw_col, raw_col)
        if eff_col not in _VALID_MARKER_COLORS:
            eff_col = "Green"
        seq_markers.append({
            "id": next_id,
            "start": int(round(mk_t * 30)) * ticks_per_frame,
            "duration": int(round(mk_d * 30)) * ticks_per_frame,
            "name": str(mk.get(f"name_{edition}") or mk.get("name") or "Review"),
            "comment": str(mk.get(f"comment_{edition}") or mk.get("comment") or ""),
            "color": eff_col,
            "kind": "Comment",
            "author": "AGVS",
            "url": "",
        })
        next_id += 1

    seq_obj = {
        "settings": {
            "width": seq_w,
            "height": seq_h,
            "frame_rate": {"num": 30, "den": 1},
            "par": [1, 1],
            "sample_rate": 48000,
            "drop_frame": False,
            "preset": f"{seq_w}x{seq_h} 30",
            "audio_master": "Stereo",
            "preview_codec": "ProRes 422",
            "max_bit_depth": False,
            "max_render_quality": False,
            "working_space": "Rec. 709",
            "color": {"working": "Rec709", "wide_gamut": False, "auto_tone_map": True},
        },
        "start_timecode": 0,
        "video_tracks": [
            make_track(1, "Video", "Video 1", v1_items, transitions=v1_transitions),
            make_track(2, "Video", "V2 (Overlays / Badges)", v2_items),
            make_track(3, "Video", f"V3 ({edition.upper()} Speech Cards)" if edition != "en" else "V3 (English Speech Cards)", v3_items),
            make_track(4, "Video", "V4 (Live Metric Telemetry HUD)" if edition != "en" else "V4 (Live Imperial Telemetry HUD)", v4_items),
        ],
        "audio_tracks": [
            make_track(1, "Audio", "A1 - Camera Audio", a1_items, transitions=a1_transitions),
            make_track(2, "Audio", f"A2 - Music ({bgm_track.stem})", a2_items, transitions=a2_transitions),
            make_track(3, "Audio", "A3 - Cinematic SFX", a3_items),
            make_track(4, "Audio", "Voice-Over (EN)", a4_items, muted=(edition != "en")),
            make_track(5, "Audio", f"{alt_vo_lang.upper()} Voice-Over" if edition != "en" else "Russian Voice-Over (Alt)", a5_items, muted=(edition == "en")),
        ],
        "caption_tracks": [
            {"id": 1, "name": "English", "format": "Subtitle", "language": "en", "style": cap_style, "enabled": False, "locked": False, "sync_lock": True, "captions": c1_en, "vtt_blocks": []},
            {"id": 2, "name": "Українська", "format": "Subtitle", "language": "uk", "style": cap_style, "enabled": False, "locked": False, "sync_lock": True, "captions": c2_ua, "vtt_blocks": []},
            {"id": 3, "name": "Русский", "format": "Subtitle", "language": "ru", "style": cap_style, "enabled": False, "locked": False, "sync_lock": True, "captions": c3_ru, "vtt_blocks": []},
            *(
                [{"id": 4, "name": "Español", "format": "Subtitle", "language": "es", "style": cap_style, "enabled": False, "locked": False, "sync_lock": True, "captions": c4_es, "vtt_blocks": []}]
                if c4_es
                else []
            ),
            *(
                [{"id": 5, "name": "Türkçe", "format": "Subtitle", "language": "tr", "style": cap_style, "enabled": False, "locked": False, "sync_lock": True, "captions": c5_tr, "vtt_blocks": []}]
                if c5_tr
                else []
            ),
        ],
        "markers": seq_markers,
        "mark_in": None,
        "mark_out": None,
        "work_area": None,
        "master_volume_db": 0.0,
        "master_effects": [],
        "master_mixer": {"mode": "Read", "output": None, "record_arm": False, "solo_safe": False, "input_map": "Stereo"},
        "submix_tracks": [],
    }

    # Post-bookend V1 zero-gap continuity & strict total_v1_ticks == max_audio_track_ticks enforcement
    verify_and_repair_v1_continuity(seq_obj)
    clamp_and_assert_audio_tracks_to_v1(seq_obj)

    items[str(seq_id)] = {
        "id": seq_id,
        "name": proj_dir.name,
        "label": "Iris",
        "kind": {"Sequence": seq_obj},
        "metadata": {},
        "created": seq_id,
    }

    proj_name = f"{proj_dir.name}_{edition.upper()}" if edition != "en" else proj_dir.name
    project_luts = [build_project_lut_entry(pk, studio_root=studio_root) for pk in used_lut_profiles]
    project_obj: dict[str, Any] = {
        "name": proj_name,
        "settings": {
            "renderer": "FilmCraft GPU Acceleration (wgpu)",
            "video_display": "Timecode",
            "audio_display_samples": True,
            "default_still_duration": 1270080000000,
            "default_transition_duration_frames": 24,
            "default_audio_transition_duration": 254016000000,
            "ingest": {"enabled": False, "action": "createProxies", "destination": None, "preset": ""},
            "title_safe": [20.0, 20.0],
            "action_safe": [10.0, 10.0],
            "capture_format": "DV",
            "scratch": {"captured": None, "videoPreviews": None, "audioPreviews": None, "autoSave": None},
        },
        "root": {"id": 0, "name": proj_name, "children": root_children},
        "items": items,
        "next_id": next_id + 50,
    }
    if project_luts:
        project_obj["luts"] = project_luts

    return {
        "format": "filmcraft.project",
        "schema_version": 19,
        "generator": "FilmCraft 0.21.1",
        "project": project_obj,
        "view": {
            "open_sequences": [seq_id],
            "active_sequence": seq_id,
            "sequences": {str(seq_id): {"pps": 50.0, "scroll": 0.0, "v_scroll": 0.0, "a_scroll": 0.0, "video_track_h": 60.0, "audio_track_h": 56.0}},
            "playheads": {str(seq_id): 0},
        },
    }


def build_fcproj_from_spec(
    proj_dir: Path,
    raw_dir: Path,
    overlays_dir: Path,
    fcproj_path: Path,
    bgm_track: Path,
    total_dur: float,
    cuts_spec: list[dict[str, Any]],
    expanded_overlays: list[dict[str, Any]],
    boosted_dialogs: list[dict[str, Any]],
    sfx_cues: list[dict[str, Any]],
    vo_cues: list[dict[str, Any]],
    riding_gain_db: float = -8.0,
    edition: str = "en",
    seq_w: int = 3840,
    seq_h: int = 2160,
    bgm_tracks_spec: list[dict[str, Any]] | None = None,
    bgm_in_s: float = 0.0,
    overlay_render_mode: str = "vector_graphics",
    camera_color_match: bool | str = "auto",
    bgm_duck_db_override: float | None = None,
) -> Path:
    doc = build_fcproj_document(
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=overlays_dir,
        bgm_track=bgm_track,
        cuts_spec=cuts_spec,
        expanded_overlays=expanded_overlays,
        boosted_dialogs=boosted_dialogs,
        sfx_cues=sfx_cues,
        vo_cues=vo_cues,
        riding_gain_db=riding_gain_db,
        edition=edition,
        total_dur=total_dur,
        seq_w=seq_w,
        seq_h=seq_h,
        bgm_tracks_spec=bgm_tracks_spec,
        bgm_in_s=bgm_in_s,
        overlay_render_mode=overlay_render_mode,
        camera_color_match=camera_color_match,
        bgm_duck_db_override=bgm_duck_db_override,
    )
    fcproj_path.parent.mkdir(parents=True, exist_ok=True)
    fcproj_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return fcproj_path


def apply_v017_essential_sound_via_cli(cli_bin: str, fcproj_path: Path, seq: dict[str, Any]) -> None:
    dialogue_ids, ambience_ids, music_ids, sfx_ids = [], [], [], []
    has_prebaked_ducking = False
    for idx, track in enumerate(seq.get("audio_tracks", [])):
        if track.get("muted", False):
            continue
        tname = (track.get("name") or "").lower()
        for it in track.get("items", []):
            cid = it.get("id")
            cname = (it.get("name") or "").lower()
            if idx >= 3 or "voiceover" in tname or "dialog" in cname or "boosted" in cname or "voiceover" in cname:
                dialogue_ids.append(cid)
            elif idx == 1 or "music" in tname or "bgm" in tname:
                music_ids.append(cid)
                for eff in it.get("effects", []):
                    if eff.get("effect") == "volume" and "keyframes" in eff.get("params", {}).get("level", {}):
                        has_prebaked_ducking = True
            elif idx == 2 or "sfx" in tname:
                sfx_ids.append(cid)
            else:
                ambience_ids.append(cid)

    commands = []
    if dialogue_ids:
        commands.append({"id": "essentialSound.setType", "params": {"clips": dialogue_ids, "type": "dialogue"}})
    if ambience_ids:
        commands.append({"id": "essentialSound.setType", "params": {"clips": ambience_ids, "type": "ambience"}})
    if sfx_ids:
        commands.append({"id": "essentialSound.setType", "params": {"clips": sfx_ids, "type": "sfx"}})
    if music_ids:
        commands.append({"id": "essentialSound.setType", "params": {"clips": music_ids, "type": "music"}})
        if not has_prebaked_ducking:
            commands.append({
                "id": "essentialSound.set",
                "params": {"clips": music_ids, "values": {"ducking.enabled": True, "ducking.reduceDb": -DEFAULT_BGM_DUCK_DB, "ducking.fadeS": BGM_DUCK_RAMP_S, "ducking.sensitivity": 6.0}},
            })
            if dialogue_ids:
                commands.append({"id": "essentialSound.generateDucking", "params": {"clips": music_ids}})

    if not commands:
        return

    cache_dir = get_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    jsonl_payload = "\n".join(json.dumps(c) for c in commands) + "\n"
    subprocess.run(
        [cli_bin, "--project", str(fcproj_path), "--save", "run", "-"],
        input=jsonl_payload,
        capture_output=True,
        text=True,
        check=False,
        cwd=str(cache_dir),
    )


def polish_and_render_project(
    fcproj_path: Path,
    output_mp4: Path | None = None,
    burn_captions: bool = False,
    allow_used_music: bool = False,
    run_essential_sound: bool = True,
    force_resolution: tuple[int, int] | None = None,
) -> Path:
    """Apply Studio v3 quality standards (4K UHD, zero-gap V1, Ken Burns, Dip-to-Black, disabled burn captions)."""
    cli_bin = find_binary("filmcraft-cli")
    if run_essential_sound or output_mp4:
        env_status = verify_filmcraft_environment(auto_sync_cli=True, check_remote=False)
        cli_bin = env_status.get("cli_binary") or cli_bin or "filmcraft-cli"

    data = json.loads(fcproj_path.read_text(encoding="utf-8"))
    proj = data["project"]
    items = proj["items"]
    seq_id = str(data["view"].get("active_sequence") or "")
    if seq_id not in items or "Sequence" not in items[seq_id].get("kind", {}):
        for k, v in items.items():
            if "Sequence" in v.get("kind", {}):
                seq_id = k
                break
    seq = items[seq_id]["kind"]["Sequence"]
    next_id = int(proj.get("next_id", data.get("next_id", 300)))

    if len(seq.get("video_tracks", [])) > 1:
        v1_names = {it.get("name") for it in seq["video_tracks"][0].get("items", [])}
        v2_items = seq["video_tracks"][1].get("items", [])
        if any(it.get("name") in v1_names for it in v2_items):
            seq["video_tracks"][1]["items"] = []
            seq["video_tracks"][1]["transitions"] = []

    verify_zero_project_scripts(fcproj_path)
    verify_music_non_reuse(fcproj_path, seq, items, strict=not allow_used_music)

    video_tracks = seq.get("video_tracks", [])
    if video_tracks and video_tracks[0].get("items"):
        v1 = video_tracks[0]
        verify_and_repair_v1_continuity(seq)
        all_v1_items = v1.get("items", [])
        max_src_w = max(
            (items.get(str(it.get("item", it.get("media_id"))), {}).get("kind", {}).get("Media", {}).get("info", {}).get("video") or {}).get("width", 1920)
            for it in all_v1_items
        )
        seq_w, seq_h = force_resolution if force_resolution else ((3840, 2160) if max_src_w > 1920 else (1920, 1080))
        seq.setdefault("settings", {})["width"] = seq_w
        seq.setdefault("settings", {})["height"] = seq_h
        seq.setdefault("settings", {})["preset"] = f"{seq_w}x{seq_h} 30"

        ticks_per_frame = TICKS_PER_SEC // 30
        for ov_track in video_tracks[1:]:
            ov_its = ov_track.get("items", [])
            ov_its.sort(key=lambda x: int(x.get("start", 0)))
            cleaned_ov_its: list[dict[str, Any]] = []
            for ov_it in ov_its:
                ov_proj_item = items.get(str(ov_it.get("item")), {})
                gfx_meta = ov_proj_item.get("kind", {}).get("Graphic")
                if isinstance(gfx_meta, dict):
                    ov_it["scale_to_frame"] = False
                    gw = float(gfx_meta.get("width", seq_w))
                    gh = float(gfx_meta.get("height", seq_h))
                    fit_scale = round((seq_w / max(1.0, gw)) * 100.0, 4)
                    for eff in ov_it.get("effects", []):
                        if eff.get("effect") == "motion":
                            eff["params"]["anchor"] = {"value": {"Vec2": {"x": gw / 2.0, "y": gh / 2.0}}}
                            eff["params"]["position"] = {"value": {"Vec2": {"x": seq_w / 2.0, "y": seq_h / 2.0}}}
                            eff["params"]["scale"] = {"value": {"Float": fit_scale}}
                else:
                    ov_it["scale_to_frame"] = True
                    for eff in ov_it.get("effects", []):
                        if eff.get("effect") == "motion":
                            eff["params"]["position"] = {"value": {"Vec2": {"x": seq_w / 2.0, "y": seq_h / 2.0}}}
                if cleaned_ov_its and cleaned_ov_its[-1]["start"] + cleaned_ov_its[-1]["duration"] > ov_it["start"]:
                    avail = ov_it["start"] - cleaned_ov_its[-1]["start"]
                    if avail >= ticks_per_frame:
                        cleaned_ov_its[-1]["duration"] = avail
                    else:
                        continue
                cleaned_ov_its.append(ov_it)
            ov_track["items"] = cleaned_ov_its

        legacy_recent_styles: list[str] = []
        legacy_still_idx = 0
        for it in all_v1_items:
            has_custom_viewport = (
                it.get("scale_to_frame") is False
                and any(
                    e.get("effect") == "motion"
                    and "keyframes" not in e.get("params", {}).get("scale", {})
                    and (
                        abs(
                            float(
                                e.get("params", {})
                                .get("position", {})
                                .get("value", {})
                                .get("Vec2", {})
                                .get("x", seq_w / 2.0)
                            )
                            - (seq_w / 2.0)
                        )
                        > 1.0
                        or abs(
                            float(
                                e.get("params", {})
                                .get("position", {})
                                .get("value", {})
                                .get("Vec2", {})
                                .get("y", seq_h / 2.0)
                            )
                            - (seq_h / 2.0)
                        )
                        > 1.0
                        or abs(
                            float(
                                e.get("params", {})
                                .get("scale", {})
                                .get("value", {})
                                .get("Float", 100.0)
                            )
                            - 100.0
                        )
                        > 0.1
                    )
                    for e in it.get("effects", [])
                )
            )
            if has_custom_viewport:
                continue
            name = it.get("name", "")
            dur_s = it.get("duration", 0) / TICKS_PER_SEC
            media_id = str(it.get("item", it.get("media_id")))
            vinfo = items.get(media_id, {}).get("kind", {}).get("Media", {}).get("info", {}).get("video") or {}
            src_w = vinfo.get("width", 1920)
            src_h = vinfo.get("height", 1080)
            is_static_graphic = "-4k." in name.lower() or "graphic" in name.lower() or "card" in name.lower() or (src_w == seq_w and src_h == seq_h and "strava" in name.lower())
            if name.lower().endswith((".jpg", ".jpeg", ".png", ".heic")) and not is_static_graphic:
                it["scale_to_frame"] = False
                effects = it.get("effects", [])
                has_custom_kb = any(e.get("effect") == "motion" and "keyframes" in e.get("params", {}).get("scale", {}) for e in effects)
                if not has_custom_kb:
                    effects = [e for e in effects if e.get("effect") != "motion"]
                    src_in_s = float(it.get("source_in", 0)) / TICKS_PER_SEC
                    anc = {"kind": "scenic_vista", "primary": (0.48, 0.44), "secondary": (0.64, 0.58)}
                    st_choice = choose_ken_burns_style(anc, src_w, src_h, legacy_recent_styles, cut_index=legacy_still_idx)
                    legacy_recent_styles.append(st_choice)
                    legacy_still_idx += 1
                    kb_eff, _ = build_ken_burns_keyframes(
                        st_choice, anc, dur_s, src_w, src_h, seq_w=seq_w, seq_h=seq_h, source_in_s=src_in_s, handle_pad_s=0.0
                    )
                    effects.insert(0, kb_eff)
                    it["effects"] = effects
            elif is_static_graphic:
                it["scale_to_frame"] = True
                effects = [e for e in it.get("effects", []) if e.get("effect") != "motion"]
                effects.insert(0, make_static_motion(src_w, src_h, seq_w, seq_h))
                it["effects"] = effects
            else:
                it["scale_to_frame"] = True
                for eff in it.get("effects", []):
                    if eff.get("effect") == "motion":
                        rot_v = float(eff.get("params", {}).get("rotation", {}).get("value", {}).get("Float", 0.0) or 0.0)
                        prev_sc = float(eff.get("params", {}).get("scale", {}).get("value", {}).get("Float", 100.0) or 100.0)
                        safe_sc = max(prev_sc if abs(rot_v) > 1e-6 else 100.0, min_rotation_cover_scale_pct(rot_v, seq_w / max(1, seq_h)))
                        eff["params"]["position"] = {"value": {"Vec2": {"x": seq_w / 2.0, "y": seq_h / 2.0}}}
                        eff["params"]["anchor"] = {"value": {"Vec2": {"x": src_w / 2.0, "y": src_h / 2.0}}}
                        eff["params"]["scale"] = {"value": {"Float": safe_sc}}

        last_clip = all_v1_items[-1]
        last_end_ticks = last_clip["start"] + last_clip["duration"]
        fade_ticks = compute_closing_dip_to_black_ticks(last_clip, ticks_per_frame=ticks_per_frame)
        kept_v1_transitions = [tr for tr in v1.get("transitions", []) if tr.get("to") is not None]
        kept_v1_transitions.append({
            "id": next_id,
            "effect": {"effect": "dip_to_black", "enabled": True, "params": {}},
            "start": max(last_clip["start"], last_end_ticks - fade_ticks),
            "duration": fade_ticks,
            "from": last_clip["id"],
            "to": None,
            "align": "EndAtCut",
            "reverse": False,
        })
        v1["transitions"] = sanitize_v1_transitions_for_clean_decode(kept_v1_transitions, all_v1_items)
        next_id += 1

        clamp_and_assert_audio_tracks_to_v1(seq)

        audio_tracks = seq.get("audio_tracks", [])
        if len(audio_tracks) > 1 and audio_tracks[1].get("items"):
            a2 = audio_tracks[1]
            a2["items"].sort(key=lambda x: int(x.get("start", 0)))
            last_music_clip = a2["items"][-1]
            music_end_ticks = last_music_clip["start"] + last_music_clip["duration"]
            audio_fade_ticks = min(int(2.2 * TICKS_PER_SEC), int(last_music_clip["duration"]))
            kept_transitions = [tr for tr in a2.get("transitions", []) if tr.get("to") is not None]
            kept_transitions.append({
                "id": next_id,
                "effect": {"effect": "constant_power", "enabled": True, "params": {}},
                "start": max(last_music_clip["start"], music_end_ticks - audio_fade_ticks),
                "duration": audio_fade_ticks,
                "from": last_music_clip["id"],
                "to": None,
                "align": "EndAtCut",
                "reverse": False,
            })
            a2["transitions"] = kept_transitions
            next_id += 1

    if seq.get("caption_tracks"):
        for ct in seq["caption_tracks"]:
            ct["enabled"] = False
            for cap in ct.get("captions", []):
                cap["text"] = sanitize_caption_text(cap.get("text", ""))
                cap.setdefault("speaker", None)
                cap.setdefault("cue_id", None)
                cap.setdefault("settings", "")

    proj["next_id"] = next_id
    fcproj_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    if run_essential_sound and cli_bin:
        apply_v017_essential_sound_via_cli(cli_bin, fcproj_path, seq)

    if output_mp4 and cli_bin:
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        cache_dir = get_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
        burn_json = "true" if burn_captions else "false"
        subprocess.run(
            [
                cli_bin,
                "--project", str(fcproj_path),
                "export", str(output_mp4),
                "--preset", PRESET_4K_MATCH_SOURCE,
                "--settings", f'{{"burnCaptions": {burn_json}, "hardwareEncoding": "auto"}}',
            ],
            capture_output=True,
            text=True,
            check=True,
            cwd=str(cache_dir),
        )
    return fcproj_path


# ---------------------------------------------------------------------------
# Mandatory Refinement #2: 4K Edition Export Plan (Zero `-f concat` Splicing)
# ---------------------------------------------------------------------------
_AUDIO_LANG_META: dict[str, tuple[str, str, str]] = {
    "en": ("eng", "English", ""),
    "ua": ("ukr", "Українська", "_UA"),
    "ru": ("rus", "Русский", "_RU"),
    "es": ("spa", "Español", "_ES"),
}


def _resolve_publishing_and_flickr_policy(proj_dir: Path, spec: dict[str, Any]) -> tuple[str, str, str]:
    """Return `(publishing_mode, flickr_publishing, release_tier)` across `spec`, `Storyboard.md`, and `youtube_metadata.json`."""
    pub_mode = str(spec.get("publishing_mode") or "").strip().lower()
    fl_choice = str(spec.get("flickr_publishing") or spec.get("flickr_mode") or "").strip().lower()
    rel_tier = str(spec.get("release_tier") or "").strip().lower()

    meta_p = proj_dir / "youtube_metadata.json"
    if meta_p.exists() and not (pub_mode and fl_choice and rel_tier):
        try:
            ym = json.loads(meta_p.read_text(encoding="utf-8"))
            if not pub_mode:
                pub_mode = str(ym.get("publishing_mode") or "").strip().lower()
            if not fl_choice:
                fl_choice = str(ym.get("flickr_publishing") or ym.get("flickr_mode") or "").strip().lower()
            if not rel_tier:
                rel_tier = str(ym.get("release_tier") or "").strip().lower()
        except Exception:
            pass

    sb_path = proj_dir / "Storyboard.md"
    if sb_path.exists() and not (pub_mode and fl_choice and rel_tier):
        sb_txt = sb_path.read_text(encoding="utf-8", errors="replace")
        if not pub_mode:
            m_pub = re.search(r'publishing_mode:\s*["\']?([A-Za-z0-9_-]+)["\']?', sb_txt, re.IGNORECASE)
            if m_pub:
                pub_mode = m_pub.group(1).strip().lower()
        if not fl_choice:
            m_fl = re.search(r'flickr_publishing:\s*["\']?([A-Za-z0-9_-]+)["\']?', sb_txt, re.IGNORECASE)
            if m_fl:
                fl_choice = m_fl.group(1).strip().lower()
        if not rel_tier:
            m_rt = re.search(r'release_tier:\s*["\']?([A-Za-z0-9_-]+)["\']?', sb_txt, re.IGNORECASE)
            if m_rt:
                rel_tier = m_rt.group(1).strip().lower()

    return pub_mode, fl_choice, rel_tier or "main_feature"


def should_render_secondary_ru_edition(proj_dir: Path, spec: dict[str, Any]) -> bool:
    """Return True iff secondary `_RU.mp4` should be rendered:
    - `en_only` / `lab_exercise` / `flickr_publishing: skip`: False (render ONLY Primary 4K!).
    - `option_b` (Special/Director's Cut Dual YouTube, where Flickr is dropped): True (4K RU for YouTube).
    - Default `option_a` (with Flickr RU confirmed / not skipped): True (1080p `< 980 MB` Flickr RU ONLY).
    """
    explicit_eds = {str(x).strip().lower() for x in (spec.get("editions") or []) if str(x).strip()}
    if "ru" in explicit_eds:
        return True
    pub_mode, fl_choice, rel_tier = _resolve_publishing_and_flickr_policy(proj_dir, spec)
    if pub_mode == "option_b":
        return True
    if pub_mode in {"en_only", "single_en"} or rel_tier == "lab_exercise":
        return False
    if fl_choice in {"skip", "none", "false", "disabled", "no", "en_only", "en"}:
        return False
    return True


def resolve_effective_edition_visual_mode(proj_dir: Path, spec: dict[str, Any]) -> str:
    """
    Resolve effective render mode:
    - Default standard production (`Option A` / routine): Primary 4K (`en`) + Secondary Flickr 1080p (`_RU.mp4`, `< 980 MB`)
      whenever secondary RU is active without `Option B` 4K YouTube RU (NEVER rendering an unnecessary 4K `_RU.mp4`!).
    - `Option B` (`publishing_mode == "option_b"`, `force_ru_4k: true`, or `primary_language == "ru"`): Dual 4K (`localized_4k_render`, Flickr dropped).
    """
    raw_mode = (spec.get("edition_visual_mode") or "universal_4k_remux").strip().lower()
    if raw_mode == "flickr_1080p":
        return "localized_flickr_1080p"
    if raw_mode == "localized_4k":
        raw_mode = "localized_4k_render"
    prim_lang = str(spec.get("primary_language") or "en").strip().lower()
    if spec.get("force_ru_4k") or prim_lang == "ru":
        return "localized_4k_render" if raw_mode == "universal_4k_remux" else raw_mode

    pub_mode, _, _ = _resolve_publishing_and_flickr_policy(proj_dir, spec)
    yt_editions = [str(x).strip().lower() for x in (spec.get("youtube_editions") or [])]
    if not yt_editions:
        sb_path = proj_dir / "Storyboard.md"
        if sb_path.exists():
            sb_txt = sb_path.read_text(encoding="utf-8", errors="replace")
            m_yted = re.search(r"youtube_editions:\s*\[([^\]]*)\]", sb_txt)
            if m_yted:
                yt_editions = [x.strip().strip("\"'").lower() for x in m_yted.group(1).split(",") if x.strip()]

    is_option_b_ru_4k = pub_mode == "option_b" and (not yt_editions or "ru" in yt_editions)
    ru_fcproj_exists = (proj_dir / f"{proj_dir.name}_RU.fcproj").exists()

    if raw_mode == "universal_4k_remux" and ru_fcproj_exists:
        return "localized_4k_render" if is_option_b_ru_4k else "localized_flickr_1080p"
    if raw_mode != "localized_4k_render":
        return raw_mode
    if not is_option_b_ru_4k:
        return "localized_flickr_1080p"
    return raw_mode


def build_edition_export_plan(
    proj_dir: Path,
    exports_dir: Path,
    edition_visual_mode: str = "universal_4k_remux",
    available_audio_langs: tuple[str, ...] = ("en", "ru"),
    seq_size: tuple[int, int] = (3840, 2160),
) -> dict[str, Any]:
    """
    Build a deterministic export & remux plan with ZERO mid-stream `-f concat` splicing:
    - `universal_4k_remux` (default): Renders Master 4K (`3840x2160`) once via `filmcraft-cli`,
      then losslessly remuxes `en` (`<proj>.mp4`), `ua` (`<proj>_UA.mp4`), `ru` (`<proj>_RU.mp4`),
      and optional `es` (`<proj>_ES.mp4`) via `ffmpeg -map 0:v:0 -map 1:a:0 -c:v copy -c:a copy` in 0.2s.
    - `localized_4k_render` (YouTube Option B): Renders Master (`en`) plus localized (`ru`, `es`) `.fcproj`
      timelines at full 4K UHD (`3840x2160`), then losslessly remuxes audio + soft subtitles.
    - `localized_flickr_1080p` (Option A + Flickr RU): Renders Master (`en` + optional YouTube `es`) at
      full 4K UHD (`3840x2160`), and renders Flickr-bound `ru` (`_RU.fcproj`) directly at `1080p` (`16 Mbps`,
      `< 1 GB`) so exports run 3-4x faster with zero redundant `ffmpeg` downscale pass during Flickr upload.
    """
    mode = (edition_visual_mode or "universal_4k_remux").strip().lower()
    if mode == "flickr_1080p":
        mode = "localized_flickr_1080p"
    elif mode == "localized_4k":
        mode = "localized_4k_render"
    if mode not in ("universal_4k_remux", "localized_4k_render", "localized_flickr_1080p"):
        raise ValueError(f"Unsupported edition_visual_mode: {edition_visual_mode!r}")

    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    proj_name = proj_dir.name
    master_mp4 = exports_dir / f"{proj_name}.mp4"
    ru_render_mp4 = exports_dir / f"{proj_name}_RU.mp4"
    es_render_mp4 = exports_dir / f"{proj_name}_ES.mp4"
    is_portrait = int(seq_size[0]) < int(seq_size[1])

    norm_avail = [l.lower() for l in available_audio_langs]
    filmcraft_renders: list[dict[str, Any]] = []
    if "en" in norm_avail or mode == "universal_4k_remux":
        filmcraft_renders.append(
            {"edition": "en", "resolution": seq_size, "preset": PRESET_4K_MATCH_SOURCE}
        )
    if mode == "localized_4k_render":
        for loc_ed in ("ru", "es"):
            if loc_ed in norm_avail:
                filmcraft_renders.append(
                    {"edition": loc_ed, "resolution": seq_size, "preset": PRESET_4K_MATCH_SOURCE}
                )
    elif mode == "localized_flickr_1080p":
        if "ru" in norm_avail:
            ru_res = (1080, 1920) if is_portrait else (1920, 1080)
            ru_preset = PRESET_FLICKR_1080P_PORTRAIT if is_portrait else PRESET_FLICKR_1080P_LANDSCAPE
            filmcraft_renders.append(
                {"edition": "ru", "resolution": ru_res, "preset": ru_preset}
            )
        if "es" in norm_avail:
            filmcraft_renders.append(
                {"edition": "es", "resolution": seq_size, "preset": PRESET_4K_MATCH_SOURCE}
            )

    srt_candidates = [
        ("en", "eng", "English", proj_dir / "captions.en.srt"),
        ("ua", "ukr", "Українська", proj_dir / "captions.ua.srt"),
        ("ru", "rus", "Русский", proj_dir / "captions.ru.srt"),
        ("es", "spa", "Español", proj_dir / "captions.es.srt"),
        ("tr", "tur", "Türkçe", proj_dir / "captions.tr.srt"),
    ]
    present_srts = [(code, s_iso3, s_title, p) for code, s_iso3, s_title, p in srt_candidates if p.exists()]
    has_srts = any(code == "en" for code, _, _, _ in present_srts) and len(present_srts) >= 2

    is_localized_mode = mode in ("localized_4k_render", "localized_flickr_1080p")
    ffmpeg_remuxes: list[dict[str, Any]] = []
    for lang in available_audio_langs:
        lang_clean = lang.lower()
        iso3, title, suffix = _AUDIO_LANG_META.get(lang_clean, ("eng", lang_clean.upper(), f"_{lang_clean.upper()}"))
        if is_localized_mode and lang_clean == "ru":
            video_src = ru_render_mp4
            visual_ed = "ru"
        elif is_localized_mode and lang_clean == "es":
            video_src = es_render_mp4
            visual_ed = "es"
        else:
            video_src = master_mp4
            visual_ed = "en"
        edition_stamp = f"agvs_visual_edition={visual_ed};agvs_audio_edition={lang_clean};agvs_export_mode={mode}"
        final_out = exports_dir / f"{proj_name}{suffix}.mp4"
        temp_out = final_out.with_suffix(f".tmp_{lang_clean}.mp4") if final_out == video_src else final_out
        from agvs_core.config import resolve_project_scratch_file

        audio_in = resolve_project_scratch_file(proj_dir, f"full_audio_{lang_clean}.m4a")

        cmd = [ffmpeg_bin, "-y", "-i", str(video_src), "-i", str(audio_in)]
        if has_srts:
            for _, _, _, srt_p in present_srts:
                cmd.extend(["-i", str(srt_p)])
            cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])
            for s_idx in range(len(present_srts)):
                cmd.extend(["-map", f"{s_idx + 2}:s:0"])
            cmd.extend([
                "-c:v", "copy", "-c:a", "copy", "-c:s", "mov_text",
                "-metadata", f"comment={edition_stamp}",
                "-metadata:s:a:0", f"language={iso3}", "-metadata:s:a:0", f"title={title}",
            ])
            for s_idx, (_, s_iso3, s_title, _) in enumerate(present_srts):
                cmd.extend([
                    f"-metadata:s:s:{s_idx}", f"language={s_iso3}",
                    f"-metadata:s:s:{s_idx}", f"title={s_title}",
                ])
            cmd.append(str(temp_out))
        else:
            cmd.extend([
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", "-c:a", "copy",
                "-metadata", f"comment={edition_stamp}",
                "-metadata:s:a:0", f"language={iso3}", "-metadata:s:a:0", f"title={title}",
                str(temp_out),
            ])

        ffmpeg_remuxes.append({
            "edition": lang_clean,
            "video_source": video_src,
            "audio_source": audio_in,
            "temp_output": temp_out,
            "final_output": final_out,
            "cmd": cmd,
        })

    return {
        "mode": mode,
        "filmcraft_renders": filmcraft_renders,
        "ffmpeg_remuxes": ffmpeg_remuxes,
    }


class PreRenderApprovalRequiredError(PermissionError):
    """Raised when `execute_edition_exports` is invoked without a current spec-hash-bound human pre-render approval."""


def compute_timeline_render_fingerprint(proj_dir: Path) -> str:
    """Compute a deterministic SHA-256 fingerprint over `timeline_spec.json` + `narration_scripts.json`.

    Binding `pre_render_approval.json` to this fingerprint guarantees that ANY post-approval edit
    to cuts, stills, transitions, overlays, or voice-over scripts automatically invalidates prior
    `"Render"` sign-offs and re-arms the Mandatory Pre-Render Gate!
    """
    proj_dir = Path(proj_dir).expanduser().resolve()
    h = hashlib.sha256()
    for fname in ("timeline_spec.json", "narration_scripts.json"):
        fp = proj_dir / fname
        h.update(f"=={fname}==\n".encode("utf-8"))
        if fp.exists():
            try:
                canonical = json.dumps(json.loads(fp.read_text(encoding="utf-8")), sort_keys=True, ensure_ascii=False)
                h.update(canonical.encode("utf-8"))
            except Exception:
                h.update(fp.read_bytes())
        h.update(b"\n")
    return h.hexdigest()


def record_human_pre_render_approval(
    proj_dir: Path,
    *,
    approved_by_quote: str,
) -> Path:
    """Persist `<proj_dir>/pre_render_approval.json` bound to the exact current timeline SHA-256 fingerprint."""
    proj_dir = Path(proj_dir).expanduser().resolve()
    clean_quote = str(approved_by_quote or "").strip()
    if len(clean_quote) < 3:
        raise PreRenderApprovalRequiredError(
            "STOP: `approved_by_quote` must quote Alexander's explicit approval of the CURRENT timeline "
            "(>= 3 chars) before unlocking 4K MP4 export."
        )
    fp_sha = compute_timeline_render_fingerprint(proj_dir)
    receipt_p = proj_dir / "pre_render_approval.json"
    payload = {
        "project_name": proj_dir.name,
        "approved_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "timeline_fingerprint_sha256": fp_sha,
        "approved_by_quote": clean_quote,
    }
    receipt_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return receipt_p


def assert_human_pre_render_approval(
    proj_dir: Path,
    *,
    mux_audio_only: bool = False,
    human_approved_quote: str | None = None,
    autonomous_overnight: bool = False,
) -> None:
    """Enforce the Mandatory Human Pre-Render Gate directly at the `execute_edition_exports` chokepoint."""
    if mux_audio_only or autonomous_overnight:
        return
    proj_dir = Path(proj_dir).expanduser().resolve()
    if human_approved_quote is not None and str(human_approved_quote).strip():
        record_human_pre_render_approval(proj_dir, approved_by_quote=str(human_approved_quote))

    receipt_p = proj_dir / "pre_render_approval.json"
    current_sha = compute_timeline_render_fingerprint(proj_dir)
    if not receipt_p.exists():
        raise PreRenderApprovalRequiredError(
            f"STOP: Mandatory Pre-Render Gate blocked 4K MP4 export for '{proj_dir.name}'! "
            "Open the verified `.fcproj` in FilmCraft, pause for Alexander to scrub/review the cut, "
            "and pass `--approve-render \"<user approval quote>\"` only AFTER he approves this exact timeline "
            "(or `--autonomous-overnight` ONLY when multi-chat zero-touch batch execution was requested upfront)."
        )

    try:
        receipt = json.loads(receipt_p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PreRenderApprovalRequiredError(
            f"STOP: Corrupt `pre_render_approval.json` in '{proj_dir.name}' ({exc}). Re-confirm render approval."
        ) from exc

    approved_sha = str(receipt.get("timeline_fingerprint_sha256") or "").strip()
    if approved_sha != current_sha:
        raise PreRenderApprovalRequiredError(
            f"STOP: Stale pre-render approval invalidated for '{proj_dir.name}'! "
            f"`timeline_spec.json` or `narration_scripts.json` changed after the previous approval "
            f"(approved={approved_sha[:12]} != current={current_sha[:12]}). "
            "Pause and let Alexander review the revised `.fcproj` in FilmCraft before rendering!"
        )


def execute_edition_exports(
    proj_dir: Path,
    exports_dir: Path,
    edition_visual_mode: str = "universal_4k_remux",
    mux_audio_only: bool = False,
    render_en_only: bool = False,
    render_ru_only: bool = False,
    render_es_only: bool = False,
    seq_size: tuple[int, int] = (3840, 2160),
    human_approved_quote: str | None = None,
    autonomous_overnight: bool = False,
) -> list[Path]:
    """Execute FilmCraft renders (4K Master + 4K or Flickr-1080p localized) and lossless 0.2s FFmpeg remuxes."""
    assert_human_pre_render_approval(
        proj_dir,
        mux_audio_only=mux_audio_only,
        human_approved_quote=human_approved_quote,
        autonomous_overnight=autonomous_overnight,
    )
    caller_explicit_mode = edition_visual_mode if edition_visual_mode != "universal_4k_remux" else None
    spec_p = proj_dir / "timeline_spec.json"
    spec_data: dict[str, Any] = {}
    if spec_p.exists():
        try:
            spec_data = json.loads(spec_p.read_text(encoding="utf-8"))
            merged_mode = caller_explicit_mode or spec_data.get("edition_visual_mode") or edition_visual_mode
            edition_visual_mode = (
                "localized_flickr_1080p"
                if caller_explicit_mode in ("localized_flickr_1080p", "flickr_1080p")
                else resolve_effective_edition_visual_mode(proj_dir, {**spec_data, "edition_visual_mode": merged_mode})
            )
        except Exception:
            pass
    from agvs_core.config import resolve_project_scratch_file

    # Retired UA video/audio edition production by default.
    # Only include secondary `ru` when confirmed (`option_a` 1080p Flickr RU, `option_b` 4K YouTube RU, or `--render-ru-only`),
    # strictly omitting `ru` on `en_only` / `lab_exercise` / `flickr_publishing: skip` so zero unnecessary secondary renders run!
    prim_lang_exp = str(spec_data.get("primary_language") or "en").strip().lower()
    pub_mode_exp, _, _ = _resolve_publishing_and_flickr_policy(proj_dir, spec_data)
    explicit_editions = {str(x).strip().lower() for x in (spec_data.get("editions") or []) if str(x).strip()}
    candidate_langs: list[str] = []
    if render_en_only or prim_lang_exp != "ru" or pub_mode_exp == "option_b" or "en" in explicit_editions:
        candidate_langs.append("en")
    if (
        render_ru_only
        or prim_lang_exp == "ru"
        or (not render_en_only and should_render_secondary_ru_edition(proj_dir, spec_data))
    ):
        candidate_langs.append("ru")
    if render_es_only or "es" in explicit_editions:
        candidate_langs.append("es")
    if "ua" in explicit_editions:
        candidate_langs.append("ua")

    avail_langs = tuple(
        lang for lang in candidate_langs if resolve_project_scratch_file(proj_dir, f"full_audio_{lang}.m4a").exists()
    ) or ("en",)
    plan = build_edition_export_plan(
        proj_dir=proj_dir,
        exports_dir=exports_dir,
        edition_visual_mode=edition_visual_mode,
        available_audio_langs=avail_langs,
        seq_size=seq_size,
    )
    exports_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = get_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)

    is_localized_mode = edition_visual_mode in ("localized_4k_render", "localized_flickr_1080p")
    res_by_edition: dict[str, tuple[int, int]] = {
        str(r["edition"]).lower(): tuple(r["resolution"]) for r in plan["filmcraft_renders"]
    }

    if not mux_audio_only:
        from agvs_core.concurrency import acquire_resource
        from agvs_core.export_qa import ExportVerificationError, verify_fcproj_before_render

        # Pre-flight audit EVERY `.fcproj` (< 30 ms) BEFORE acquiring `gpu_render` or spending 90m rendering!
        render_targets: list[tuple[dict[str, Any], Path, Path]] = []
        for render_step in plan["filmcraft_renders"]:
            ed = render_step["edition"]
            if render_en_only and ed != "en":
                continue
            if render_ru_only and ed != "ru":
                continue
            if render_es_only and ed != "es":
                continue
            ed_suffix = f"_{ed.upper()}" if ed != "en" else ""
            fcproj = proj_dir / f"{proj_dir.name}{ed_suffix}.fcproj"
            out_mp4 = exports_dir / f"{proj_dir.name}{ed_suffix}.mp4"
            if not fcproj.exists():
                if ed != "en" and is_localized_mode:
                    raise ExportVerificationError(
                        f"Missing localized FilmCraft project '{fcproj.name}' required for '{ed}' render "
                        f"in mode '{edition_visual_mode}' (refusing to fall back to English '{proj_dir.name}.fcproj')!"
                    )
                fcproj = proj_dir / f"{proj_dir.name}.fcproj"
            verify_fcproj_before_render(fcproj, ed, spec_data=spec_data)
            render_targets.append((render_step, fcproj, out_mp4))

        with acquire_resource("gpu_render", project=proj_dir.name, operation="filmcraft-4k-export"):
            env_status = verify_filmcraft_environment(auto_sync_cli=True, check_remote=False)
            cli_bin = env_status.get("cli_binary") or find_binary("filmcraft-cli") or "filmcraft-cli"
            for render_step, fcproj, out_mp4 in render_targets:
                subprocess.run(
                    [
                        cli_bin,
                        "--project", str(fcproj),
                        "export", str(out_mp4),
                        "--preset", render_step["preset"],
                        "--settings", '{"burnCaptions": false, "hardwareEncoding": "auto"}',
                    ],
                    check=True,
                    cwd=str(cache_dir),
                )

    from agvs_core.export_qa import (
        verify_exported_edition_mp4,
        verify_localized_pair_visual_divergence,
    )

    produced: list[Path] = []
    produced_by_edition: dict[str, Path] = {}
    for remux in plan["ffmpeg_remuxes"]:
        ed_remux = str(remux["edition"]).lower()
        if render_en_only and ed_remux != "en":
            continue
        if render_ru_only and ed_remux != "ru":
            continue
        if render_es_only and ed_remux != "es":
            continue
        if not remux["video_source"].exists() or not remux["audio_source"].exists():
            continue
        subprocess.run(remux["cmd"], check=True, capture_output=True)
        if remux["temp_output"] != remux["final_output"]:
            remux["temp_output"].replace(remux["final_output"])
        exp_res = res_by_edition.get(ed_remux) or res_by_edition.get("en")
        req_loc_vis = is_localized_mode and ed_remux in ("ru", "es")
        verify_exported_edition_mp4(
            remux["final_output"],
            ed_remux,
            expected_resolution=exp_res,
            require_localized_visuals=req_loc_vis,
        )
        produced.append(remux["final_output"])
        produced_by_edition[ed_remux] = remux["final_output"]

    if is_localized_mode and "en" in produced_by_edition:
        for loc_ed in ("ru", "es"):
            if loc_ed in produced_by_edition:
                verify_localized_pair_visual_divergence(
                    produced_by_edition["en"],
                    produced_by_edition[loc_ed],
                )

    en_srt = proj_dir / "captions.en.srt"
    if en_srt.exists() and exports_dir.exists():
        shutil.copy2(en_srt, exports_dir / f"{proj_dir.name}.en_US.srt")
    return produced


def resolve_split_screen_panel_labels(comp: dict[str, Any]) -> tuple[str, str] | None:
    """Resolve per-panel corner labels (`HB · LOCKED` vs `WIDE · LEAN`) for `mode == "split_screen"` composites."""
    if comp.get("labels") is False or comp.get("show_labels") is False:
        return None
    def_left = str(getattr(_vintage_cards_mod, "DEFAULT_SPLIT_LEFT_LABEL", "HB · LOCKED"))
    def_right = str(getattr(_vintage_cards_mod, "DEFAULT_SPLIT_RIGHT_LABEL", "WIDE · LEAN"))
    raw_left = comp.get("label_a") if comp.get("label_a") is not None else comp.get("left_label")
    raw_right = comp.get("label_b") if comp.get("label_b") is not None else comp.get("right_label")
    if raw_left is None or raw_right is None:
        src_a_l = str(comp.get("source_a", "")).lower()
        src_b_l = str(comp.get("source_b", "")).lower()
        out_l = str(comp.get("output_file", "")).lower()
        if "wide" in src_a_l and "hb" in src_b_l and "hb_vs_wide" not in out_l:
            def_left, def_right = def_right, def_left
    left = str(raw_left).strip() if raw_left is not None else def_left
    right = str(raw_right).strip() if raw_right is not None else def_right
    if not left and not right:
        return None
    return (left, right)


def _render_split_screen_labels_overlay_png(
    out_png: Path,
    left_label: str,
    right_label: str,
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """Delegate 4K RGBA split-screen corner labels PNG rendering to `agvs_core.vintage_cards` (with Pillow fallback)."""
    helper = getattr(_vintage_cards_mod, "render_split_screen_labels_png", None)
    if callable(helper):
        return Path(helper(out_png, left_label=left_label, right_label=right_label, canvas_size=canvas_size))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    mid_x = cw // 2
    y_top = 376
    for idx, (lbl, x0, accent) in enumerate(((left_label, 72, (168, 36, 44, 235)), (right_label, mid_x + 72, (34, 114, 74, 235)))):
        if not lbl:
            continue
        box_w = max(360, len(lbl) * 28 + 64)
        box_h = 88
        draw.rounded_rectangle([x0, y_top, x0 + box_w, y_top + box_h], radius=16, fill=(246, 240, 230, 232), outline=accent, width=4)
        draw.text((x0 + 28, y_top + 28), lbl, fill=(32, 24, 20, 255), font=font)
    img.save(out_png, "PNG")
    return out_png


def render_dual_cam_composites(
    dual_cam_spec: list[dict[str, Any]],
    raw_dir: Path,
    overlays_dir: Path,
    skip_render: bool = False,
) -> None:
    """Render declarative 4K 30fps simultaneous multi-camera `pip` and `split_screen` composites into `overlays/`."""
    if not dual_cam_spec or skip_render:
        return
    overlays_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"

    for comp in dual_cam_spec:
        out_name = str(comp["output_file"])
        out_path = overlays_dir / Path(out_name).name
        mode = str(comp.get("mode", "pip")).strip().lower()
        panel_labels = resolve_split_screen_panel_labels(comp) if mode == "split_screen" else None
        hash_payload = {
            "schema": "v3.2_idr_split_labels",
            "comp": comp,
            "panel_labels": list(panel_labels) if panel_labels else None,
        }
        hash_val = hashlib.sha256(json.dumps(hash_payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        hash_file = overlays_dir / f".{out_path.stem}.sha256"
        if out_path.exists() and out_path.stat().st_size > 100_000 and hash_file.exists() and hash_file.read_text().strip() == hash_val:
            continue

        src_a = raw_dir / str(comp["source_a"])
        src_b = raw_dir / str(comp["source_b"])
        in_a = float(comp.get("src_in_a", 0.0))
        in_b = float(comp.get("src_in_b", 0.0))
        dur = float(comp["dur"])
        pre_args_a, rel_a = build_idr_safe_seek_args(in_a, dur, pre_roll_s=2.0, tail_pad_s=0.5)
        pre_args_b, rel_b = build_idr_safe_seek_args(in_b, dur, pre_roll_s=2.0, tail_pad_s=0.5)
        border_hex = str(comp.get("border_color", "#F4EFE6"))
        rot_a = float(comp.get("rotation_deg_a", 0.0) or 0.0) % 360.0
        rot_b = float(comp.get("rotation_deg_b", 0.0) or 0.0) % 360.0
        rf_a = "hflip,vflip," if abs(rot_a - 180.0) < 1.0 else (
            f"rotate={rot_a}*PI/180:fillcolor=black," if abs(rot_a) > 0.05 and abs(rot_a - 360.0) > 0.05 else ""
        )
        rf_b = "hflip,vflip," if abs(rot_b - 180.0) < 1.0 else (
            f"rotate={rot_b}*PI/180:fillcolor=black," if abs(rot_b) > 0.05 and abs(rot_b - 360.0) > 0.05 else ""
        )

        extra_label_inputs: list[str] = []
        if mode == "split_screen":
            crop_ax = int(round((3840 - 1916) * float(comp.get("crop_x_pct_a", 0.5))))
            crop_bx = int(round((3840 - 1916) * float(comp.get("crop_x_pct_b", 0.5))))
            if panel_labels is not None:
                labels_png = overlays_dir / f".{out_path.stem}_panel_labels_4K.png"
                _render_split_screen_labels_overlay_png(
                    labels_png,
                    left_label=panel_labels[0],
                    right_label=panel_labels[1],
                    canvas_size=(3840, 2160),
                )
                extra_label_inputs = ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(labels_png)]
                vf = (
                    f"color=c={border_hex}:s=3840x2160:r=30:d={dur:.3f}[bg];"
                    f"[0:v]trim=start={rel_a:.3f}:duration={dur:.3f},setpts=PTS-STARTPTS,"
                    f"{rf_a}scale=3840:2160:flags=lanczos,crop=1916:2160:{crop_ax}:0,fps=30[va];"
                    f"[1:v]trim=start={rel_b:.3f}:duration={dur:.3f},setpts=PTS-STARTPTS,"
                    f"{rf_b}scale=3840:2160:flags=lanczos,crop=1916:2160:{crop_bx}:0,fps=30[vb];"
                    f"[bg][va]overlay=0:0:shortest=1[tmp];"
                    f"[tmp][vb]overlay=1924:0:shortest=1[vsplit];"
                    f"[vsplit][3:v]overlay=0:0:shortest=1:format=auto,format=yuv420p[vout]"
                )
            else:
                vf = (
                    f"color=c={border_hex}:s=3840x2160:r=30:d={dur:.3f}[bg];"
                    f"[0:v]trim=start={rel_a:.3f}:duration={dur:.3f},setpts=PTS-STARTPTS,"
                    f"{rf_a}scale=3840:2160:flags=lanczos,crop=1916:2160:{crop_ax}:0,fps=30[va];"
                    f"[1:v]trim=start={rel_b:.3f}:duration={dur:.3f},setpts=PTS-STARTPTS,"
                    f"{rf_b}scale=3840:2160:flags=lanczos,crop=1916:2160:{crop_bx}:0,fps=30[vb];"
                    f"[bg][va]overlay=0:0:shortest=1[tmp];"
                    f"[tmp][vb]overlay=1924:0:shortest=1,format=yuv420p[vout]"
                )
        else:
            pip_w = int(comp.get("pip_w", 1312))
            pip_h = int(comp.get("pip_h", 738))
            pad_px = int(comp.get("border_px", 8))
            corner = str(comp.get("corner", "bottom_right")).strip().lower()
            margin = int(comp.get("margin_px", 72))
            if corner == "top_right":
                ox, oy = f"W-w-{margin}", f"{margin}"
            elif corner == "bottom_left":
                ox, oy = f"{margin}", f"H-h-{margin}"
            elif corner == "top_left":
                ox, oy = f"{margin}", f"{margin}"
            else:
                ox, oy = f"W-w-{margin}", f"H-h-{margin}"
            vf = (
                f"[0:v]trim=start={rel_a:.3f}:duration={dur:.3f},setpts=PTS-STARTPTS,"
                f"{rf_a}scale=3840:2160:flags=lanczos,fps=30[va];"
                f"[1:v]trim=start={rel_b:.3f}:duration={dur:.3f},setpts=PTS-STARTPTS,"
                f"{rf_b}scale={pip_w}:{pip_h}:flags=lanczos,fps=30,"
                f"pad={pip_w + 2 * pad_px}:{pip_h + 2 * pad_px}:{pad_px}:{pad_px}:color={border_hex}[vb];"
                f"[va][vb]overlay={ox}:{oy}:shortest=1,format=yuv420p[vout]"
            )

        cmd = [
            ffmpeg_bin, "-y",
            *pre_args_a, "-i", str(src_a),
            *pre_args_b, "-i", str(src_b),
            "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
            *extra_label_inputs,
            "-filter_complex", vf,
            "-map", "[vout]", "-map", "2:a:0",
            "-c:v", "hevc_videotoolbox", "-b:v", "55M", "-g", "30", "-tag:v", "hvc1",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest",
            str(out_path),
        ]
        assert_no_mid_gop_stream_copy(cmd)
        from agvs_core.concurrency import acquire_resource

        with acquire_resource("gpu_render", project=raw_dir.name, operation="dual-cam-4k-composite"):
            subprocess.run(cmd, check=True, capture_output=True)
        hash_file.write_text(hash_val, encoding="utf-8")


def render_headless_qa_proof_frames(
    fcproj_path: Path,
    overlays: list[dict[str, Any]],
    cuts_spec: list[dict[str, Any]],
    max_frames: int = 6,
) -> list[Path]:
    """Render headless GPU proof frames via `filmcraft-cli render` into `~/Movies/Cache_And_Previews/qa_frames/<proj>/`.

    Validates that every sampled `.fcproj` timestamp (vector badges, flashbacks, split-screens, HUD cuts) decodes and
    composites cleanly on FilmCraft's Metal WGSL pipeline without offline-media errors or macOS GUI App Nap timeouts.
    """
    cli_bin = find_binary("filmcraft-cli", required=False)
    if not cli_bin or not fcproj_path.exists():
        return []
    qa_dir = get_cache_dir() / "qa_frames" / fcproj_path.stem
    qa_dir.mkdir(parents=True, exist_ok=True)

    probe_points: list[tuple[float, str]] = []
    for ov in overlays:
        kind = str(ov.get("kind", "")).strip().lower()
        if kind in {"character_badge", "flashback_badge", "lower_third", "chapter_card"}:
            st = float(ov.get("start_s", 0.0))
            du = float(ov.get("dur_s", 3.0))
            probe_points.append((round(st + min(1.4, 0.45 * du), 2), kind))
    t_cur = 0.0
    for c in cuts_spec:
        du = float(c.get("dur", 0.0))
        if c.get("is_flashback") or "dualcam" in str(c.get("source", "")):
            probe_points.append((round(t_cur + 0.5 * du, 2), f"cut{c.get('cut_num', 0):02d}"))
        t_cur += du

    # Deduplicate nearby timestamps (>= 2.5s apart) and cap at `max_frames`
    selected: list[tuple[float, str]] = []
    for ts, lbl in sorted(probe_points, key=lambda x: x[0]):
        if any(abs(ts - prev_ts) < 2.5 for prev_ts, _ in selected):
            continue
        selected.append((ts, lbl))
        if len(selected) >= max_frames:
            break

    rendered: list[Path] = []
    if not selected:
        return rendered
    from agvs_core.concurrency import acquire_resource

    with acquire_resource("gpu_render", project=fcproj_path.stem, operation="headless-gpu-proof-frames"):
        for idx, (ts, lbl) in enumerate(selected, start=1):
            out_png = qa_dir / f"qa_{idx:02d}_{ts:06.2f}s_{lbl}.png"
            res = subprocess.run(
                [
                    cli_bin,
                    "--project",
                    str(fcproj_path),
                    "render",
                    "--seconds",
                    f"{ts:.2f}",
                    "--out",
                    str(out_png),
                    "--scale",
                    "0.5",
                ],
                capture_output=True,
                text=True,
                check=False,
                cwd=str(get_cache_dir()),
            )
            if res.returncode != 0:
                raise RuntimeError(
                    f"[QA-RENDER FAILED] Headless GPU render failed on '{fcproj_path.name}' at t={ts:.2f}s ({lbl}): "
                    f"{(res.stderr or res.stdout).strip()}"
                )
            rendered.append(out_png)
    if rendered:
        print(f"  [QA-RENDER] Verified {len(rendered)} headless GPU proof frames -> {qa_dir}")
    return rendered


def build_project_timeline(
    proj_dir: Path,
    render_export: bool = False,
    render_ru_only: bool = False,
    render_en_only: bool = False,
    render_es_only: bool = False,
    mux_audio_only: bool = False,
    allow_used_music: bool = False,
    open_gui: bool = True,
    run_qa_loop: bool = False,
    qa_max_iterations: int = 3,
    qa_skip_multimodal: bool = False,
    persist_healed_spec: bool = True,
    human_approved_quote: str | None = None,
    autonomous_overnight: bool = False,
) -> dict[str, Any]:
    """Full declarative pipeline entrypoint for building `.fcproj`, running closed-loop QA, and exporting 4K editions."""
    proj_dir = Path(proj_dir).expanduser().resolve()
    spec_path = proj_dir / "timeline_spec.json"
    if not spec_path.exists():
        raise FileNotFoundError(f"Missing declarative timeline_spec.json in {proj_dir}")

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    orig_spec_serialized = json.dumps(spec, sort_keys=True, ensure_ascii=False)
    year_str = proj_dir.parent.name
    raw_dir = get_hot_media_dir() / year_str / proj_dir.name
    from agvs_core.config import get_project_overlays_dir, resolve_project_scratch_file

    overlays_dir = get_project_overlays_dir(proj_dir, create=True)
    exports_dir = get_exports_dir() / year_str
    fcproj_path = proj_dir / f"{proj_dir.name}.fcproj"
    fcproj_ru_path = proj_dir / f"{proj_dir.name}_RU.fcproj"
    fcproj_es_path = proj_dir / f"{proj_dir.name}_ES.fcproj"

    verify_zero_project_scripts(proj_dir)
    narration_scripts_disk: Any = None
    ns_path = proj_dir / "narration_scripts.json"
    if ns_path.exists():
        try:
            narration_scripts_disk = json.loads(ns_path.read_text(encoding="utf-8"))
        except Exception:
            narration_scripts_disk = None

    manifest_disk: dict[str, Any] | None = None
    manifest_p = proj_dir / "project_manifest.json"
    if manifest_p.exists():
        try:
            manifest_disk = json.loads(manifest_p.read_text(encoding="utf-8"))
        except Exception:
            manifest_disk = None

    offline_tx_disk: dict[str, Any] | None = None
    for tx_cand in (raw_dir / ".proxies" / "offline_transcripts.json", proj_dir / ".proxies" / "offline_transcripts.json"):
        if tx_cand.exists():
            try:
                offline_tx_disk = json.loads(tx_cand.read_text(encoding="utf-8"))
                break
            except Exception:
                pass

    assert_no_private_residence_pii(
        {
            "bookends": spec.get("bookends"),
            "overlays": spec.get("overlays"),
            "live_subtitles": spec.get("live_subtitles"),
            "vo_cues": spec.get("vo_cues"),
            "narration_scripts": narration_scripts_disk,
            "cuts_desc": [c.get("desc") for c in (spec.get("cuts") or []) if c.get("desc")],
            "cuts_ai_restore": [
                {
                    "era_hint": c.get("era_hint") or c.get("nb3_era_hint"),
                    "conceptual_illustration": c.get("conceptual_illustration"),
                }
                for c in (spec.get("cuts") or [])
                if c.get("era_hint") or c.get("nb3_era_hint") or c.get("conceptual_illustration")
            ],
        },
        context=f"{proj_dir.name}/timeline_spec.json",
    )
    check_article_xx_plain_human_timeline_preflight(proj_dir, spec, narration_scripts_disk=narration_scripts_disk)
    check_bgm_content_id_preflight(proj_dir, spec)
    bgm_rel = spec["bgm_track"]
    from agvs_core.config import resolve_bgm_track_path

    check_bgm_non_reuse_preflight(proj_dir, bgm_rel, allow_used=allow_used_music)
    bgm_track = resolve_bgm_track_path(bgm_rel, studio_root=get_studio_root())

    bookends_cfg = spec.get("bookends", {})
    if not mux_audio_only and bookends_cfg.get("enabled", False):
        overlays_dir.mkdir(parents=True, exist_ok=True)
        bookends_hash = _compute_bookends_cache_hash(bookends_cfg)
        bookends_hash_file = overlays_dir / ".bookends_hash"
        prev_hash = bookends_hash_file.read_text(encoding="utf-8").strip() if bookends_hash_file.exists() else ""
        intro_mp4 = overlays_dir / "bookend_intro_4K.mp4"
        outro_mp4 = overlays_dir / "bookend_outro_4K.mp4"
        intro_ru_mp4 = overlays_dir / "bookend_intro_4K_RU.mp4"
        outro_ru_mp4 = overlays_dir / "bookend_outro_4K_RU.mp4"
        intro_es_mp4 = overlays_dir / "bookend_intro_4K_ES.mp4"
        outro_es_mp4 = overlays_dir / "bookend_outro_4K_ES.mp4"
        wants_es_bookend = any(k.endswith("_es") for k in bookends_cfg)
        all_valid = (
            prev_hash == bookends_hash
            and intro_mp4.exists() and outro_mp4.exists()
            and intro_ru_mp4.exists() and outro_ru_mp4.exists()
            and (not wants_es_bookend or (intro_es_mp4.exists() and outro_es_mp4.exists()))
            and intro_mp4.stat().st_size > 100_000 and outro_mp4.stat().st_size > 100_000
        )
        if not all_valid:
            first_c = (
                resolve_cut_media_path(str(bookends_cfg["first_clip"]), proj_dir=proj_dir, overlays_dir=overlays_dir, raw_dir=raw_dir)
                if bookends_cfg.get("first_clip")
                else None
            )
            last_c = (
                resolve_cut_media_path(str(bookends_cfg["last_clip"]), proj_dir=proj_dir, overlays_dir=overlays_dir, raw_dir=raw_dir)
                if bookends_cfg.get("last_clip")
                else None
            )
            generate_project_bookends(proj_dir, overlays_dir, first_clip=first_c, last_clip=last_c)
            bookends_hash_file.write_text(bookends_hash, encoding="utf-8")

    render_dual_cam_composites(
        spec.get("dual_cam_composites") or [],
        raw_dir=raw_dir,
        overlays_dir=overlays_dir,
        skip_render=mux_audio_only,
    )
    cuts_spec = attach_bookend_cuts_if_needed(spec["cuts"], bookends_cfg, overlays_dir=overlays_dir, raw_dir=raw_dir)
    overlays_spec = [dict(ov) for ov in (spec.get("overlays") or [])]
    boosted_dialogs = [dict(bd) for bd in (spec.get("boosted_dialogs") or [])]
    sfx_cues = [dict(sc) for sc in (spec.get("sfx_cues") or [])]
    vo_cues = [dict(vc) for vc in (spec.get("vo_cues") or [])]
    live_subtitles = [dict(ls) for ls in (spec.get("live_subtitles") or [])]

    check_landmark_synchronization_preflight(proj_dir, cuts_spec, overlays_spec)
    cuts_spec = prepare_nb3_timeline_cuts(
        cuts_spec,
        proj_dir=proj_dir,
        raw_dir=raw_dir,
        overlays_dir=overlays_dir,
        skip_render=mux_audio_only,
    )

    if not mux_audio_only:
        ensure_final_speech_cut_silence_valley(
            cuts_spec,
            boosted_dialogs,
            raw_dir=raw_dir,
            overlays_dir=overlays_dir,
            overlays_spec=overlays_spec,
            live_subtitles=live_subtitles,
            vo_cues=vo_cues,
            sfx_cues=sfx_cues,
            auto_heal=True,
        )

    prim_edition = str(spec.get("primary_language") or "en").strip().lower() or "en"
    explicit_editions = [str(x).strip().lower() for x in (spec.get("editions") or []) if str(x).strip()]
    need_ru_edition = bool(
        render_ru_only
        or prim_edition == "ru"
        or "ru" in explicit_editions
        or should_render_secondary_ru_edition(proj_dir, spec)
    )
    langs_acc: list[str] = [prim_edition]
    if need_ru_edition and "ru" not in langs_acc:
        langs_acc.append("ru")
    for ex_lg in explicit_editions:
        if ex_lg not in langs_acc:
            langs_acc.append(ex_lg)
    active_build_langs = tuple(langs_acc)
    ensure_v3_fn = getattr(_vintage_cards_mod, "ensure_foreign_speech_v3_cards", None)
    assert_v3_fn = getattr(_vintage_cards_mod, "assert_foreign_speech_v3_coverage", None)
    if not mux_audio_only and callable(ensure_v3_fn):
        editions_to_cover = [prim_edition]
        if need_ru_edition and "ru" not in editions_to_cover and str(spec.get("edition_visual_mode") or "").strip().lower() in (
            "localized_4k_render",
            "localized_flickr_1080p",
            "flickr_1080p",
        ):
            editions_to_cover.append("ru")
        for ed_cov in editions_to_cover:
            overlays_spec = ensure_v3_fn(
                overlays_spec,
                cuts_spec,
                edition=ed_cov,
                raw_dir=raw_dir,
                proj_dir=proj_dir,
                overlays_dir=overlays_dir,
                boosted_dialogs=boosted_dialogs,
                live_subtitles=live_subtitles,
                manifest=manifest_disk,
                offline_transcripts=offline_tx_disk,
                run_whisper=True,
            )

    total_v1_frames = sum(int(round(float(c["dur"]) * 30)) for c in cuts_spec)
    total_dur = round(total_v1_frames / 30.0, 4) if cuts_spec else 0.0
    clamped_bgm_tracks = clamp_bgm_tracks_to_duration(spec.get("bgm_tracks"), total_dur)
    sfx_cues = ensure_polaroid_popin_shutter_sfx(
        overlays_spec,
        sfx_cues,
        vo_cues=vo_cues,
        boosted_dialogs=boosted_dialogs,
        cuts_spec=cuts_spec,
        studio_root=get_studio_root(),
    )

    pv_sig = inspect.signature(prepare_paced_voiceovers)
    if "languages" in pv_sig.parameters:
        prepare_paced_voiceovers(proj_dir, vo_cues, languages=active_build_langs)
    else:
        prepare_paced_voiceovers(proj_dir, vo_cues)
    if not mux_audio_only and vo_cues:
        verify_and_align_vo_telemetry_peaks(
            vo_cues,
            cuts_spec,
            narration_scripts=narration_scripts_disk,
            proj_dir=proj_dir,
            raw_dir=raw_dir,
            manifest=manifest_disk,
            boosted_dialogs=boosted_dialogs,
            live_subtitles=live_subtitles,
            edition=prim_edition,
            auto_align_vo_peaks=True,
        )
        # Hard validation assertion post-alignment
        verify_and_align_vo_telemetry_peaks(
            vo_cues,
            cuts_spec,
            narration_scripts=narration_scripts_disk,
            proj_dir=proj_dir,
            raw_dir=raw_dir,
            manifest=manifest_disk,
            boosted_dialogs=boosted_dialogs,
            live_subtitles=live_subtitles,
            edition=prim_edition,
            auto_align_vo_peaks=False,
        )

    res_cfg = spec.get("resolution")
    if isinstance(res_cfg, (list, tuple)) and len(res_cfg) == 2:
        seq_w, seq_h = int(res_cfg[0]), int(res_cfg[1])
        force_res: tuple[int, int] | None = (seq_w, seq_h)
    else:
        seq_w, seq_h = 3840, 2160
        force_res = None

    ov_render_mode = str(spec.get("overlay_render_mode") or "vector_graphics").strip().lower()
    cam_color_match = spec.get("camera_color_match", "auto")

    expanded_overlays_map = render_declarative_overlays(
        overlays_spec,
        overlays_dir,
        raw_dir=raw_dir,
        skip_render=mux_audio_only,
        cuts_spec=cuts_spec,
        hud_mode=spec.get("hud_mode", "auto"),
        hud_position=spec.get("hud_position", "bottom_right"),
        hud_opacity=float(spec.get("hud_opacity", 1.0)),
        canvas_size=(seq_w, seq_h),
        overlay_render_mode=ov_render_mode,
        hud_theme=str(spec.get("hud_theme", "edge1040")),
        hud_layout=str(spec.get("hud_layout", "landscape")),
    )
    expanded_overlays_en = expanded_overlays_map["en"]
    expanded_overlays_ru = expanded_overlays_map["ru"]
    expanded_overlays_es = expanded_overlays_map.get("es", expanded_overlays_en)

    if not mux_audio_only and callable(assert_v3_fn):
        assert_v3_fn(
            overlays_spec,
            cuts_spec,
            edition=prim_edition,
            expanded_overlays=expanded_overlays_map.get(prim_edition, expanded_overlays_en),
            raw_dir=raw_dir,
            proj_dir=proj_dir,
            overlays_dir=overlays_dir,
            boosted_dialogs=boosted_dialogs,
            live_subtitles=live_subtitles,
            manifest=manifest_disk,
            offline_transcripts=offline_tx_disk,
            run_whisper=False,
        )

    generate_srt_subtitles(proj_dir, vo_cues, live_subtitles)

    bd_sig = inspect.signature(prepare_boosted_dialog_stems)
    bd_kwargs: dict[str, Any] = {}
    if "cuts_spec" in bd_sig.parameters:
        bd_kwargs["cuts_spec"] = cuts_spec
    if "manifest" in bd_sig.parameters:
        bd_kwargs["manifest"] = manifest_disk
    prepare_boosted_dialog_stems(proj_dir, raw_dir, boosted_dialogs, **bd_kwargs)

    # Persist healed spec fields back to `timeline_spec.json` cleanly (stripping ephemeral `_...` runtime keys)
    if persist_healed_spec and not mux_audio_only:
        spec["cuts"] = [{k: v for k, v in c.items() if not str(k).startswith("_")} for c in cuts_spec]
        spec["overlays"] = [{k: v for k, v in ov.items() if not str(k).startswith("_")} for ov in overlays_spec]
        spec["boosted_dialogs"] = [{k: v for k, v in bd.items() if not str(k).startswith("_")} for bd in boosted_dialogs]
        spec["vo_cues"] = [{k: v for k, v in vc.items() if not str(k).startswith("_")} for vc in vo_cues]
        spec["live_subtitles"] = [{k: v for k, v in ls.items() if not str(k).startswith("_")} for ls in live_subtitles]
        spec["sfx_cues"] = [{k: v for k, v in sc.items() if not str(k).startswith("_")} for sc in sfx_cues]
        if clamped_bgm_tracks is not None:
            spec["bgm_tracks"] = clamped_bgm_tracks
        new_spec_serialized = json.dumps(spec, sort_keys=True, ensure_ascii=False)
        if new_spec_serialized != orig_spec_serialized:
            spec_path.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    spec_bgm_in_s = float(spec.get("bgm_in_s", 0.0) or 0.0)
    spec_bgm_duck_db = resolve_spec_bgm_duck_db(spec)
    mix_sig = inspect.signature(build_broadcast_audio_mixes)
    mix_extra_kw: dict[str, Any] = {}
    if "total_v1_dur_s" in mix_sig.parameters:
        mix_extra_kw["total_v1_dur_s"] = total_dur
    if "a1_crossfade_s" in mix_sig.parameters:
        mix_extra_kw["a1_crossfade_s"] = float(getattr(_audio_dsp_mod, "A1_BOUNDARY_FADE_S", A1_BOUNDARY_FADE_S))
    if "languages" in mix_sig.parameters:
        mix_extra_kw["languages"] = active_build_langs

    riding_gain_db = build_broadcast_audio_mixes(
        proj_dir,
        raw_dir,
        overlays_dir,
        bgm_track,
        total_dur,
        cuts_spec,
        boosted_dialogs,
        sfx_cues,
        vo_cues,
        bgm_tracks_spec=clamped_bgm_tracks,
        live_subtitles=live_subtitles,
        bgm_in_s=spec_bgm_in_s,
        bgm_duck_db=spec_bgm_duck_db,
        **mix_extra_kw,
    )

    build_fcproj_from_spec(
        proj_dir, raw_dir, overlays_dir, fcproj_path, bgm_track, total_dur,
        cuts_spec, expanded_overlays_en, boosted_dialogs, sfx_cues, vo_cues,
        riding_gain_db=riding_gain_db, edition="en", seq_w=seq_w, seq_h=seq_h,
        bgm_tracks_spec=clamped_bgm_tracks, bgm_in_s=spec_bgm_in_s,
        overlay_render_mode=ov_render_mode, camera_color_match=cam_color_match,
        bgm_duck_db_override=spec_bgm_duck_db,
    )
    polish_and_render_project(fcproj_path, allow_used_music=allow_used_music, force_resolution=force_res)
    if need_ru_edition:
        build_fcproj_from_spec(
            proj_dir, raw_dir, overlays_dir, fcproj_ru_path, bgm_track, total_dur,
            cuts_spec, expanded_overlays_ru, boosted_dialogs, sfx_cues, vo_cues,
            riding_gain_db=riding_gain_db, edition="ru", seq_w=seq_w, seq_h=seq_h,
            bgm_tracks_spec=clamped_bgm_tracks, bgm_in_s=spec_bgm_in_s,
            overlay_render_mode=ov_render_mode, camera_color_match=cam_color_match,
            bgm_duck_db_override=spec_bgm_duck_db,
        )
        polish_and_render_project(fcproj_ru_path, allow_used_music=allow_used_music, force_resolution=force_res)
    if not mux_audio_only:
        render_headless_qa_proof_frames(fcproj_path, overlays_spec, cuts_spec)

    has_es_edition = resolve_project_scratch_file(proj_dir, "full_audio_es.m4a").exists()
    if has_es_edition:
        build_fcproj_from_spec(
            proj_dir, raw_dir, overlays_dir, fcproj_es_path, bgm_track, total_dur,
            cuts_spec, expanded_overlays_es, boosted_dialogs, sfx_cues, vo_cues,
            riding_gain_db=riding_gain_db, edition="es", seq_w=seq_w, seq_h=seq_h,
            bgm_tracks_spec=clamped_bgm_tracks, bgm_in_s=spec_bgm_in_s,
            overlay_render_mode=ov_render_mode, camera_color_match=cam_color_match,
            bgm_duck_db_override=spec_bgm_duck_db,
        )
        polish_and_render_project(fcproj_es_path, allow_used_music=allow_used_music, force_resolution=force_res)

    qa_report: Any = None
    if run_qa_loop and not mux_audio_only:
        from agvs_core.qa_critic import run_autonomous_timeline_qa

        qa_report = run_autonomous_timeline_qa(
            proj_dir,
            max_iterations=qa_max_iterations,
            edition=prim_edition,
            allow_used_music=allow_used_music,
            skip_multimodal=qa_skip_multimodal,
            rebuild_before_first_audit=False,
        )
        if spec_path.exists():
            try:
                spec = json.loads(spec_path.read_text(encoding="utf-8"))
                reloaded_cuts = spec.get("cuts") or []
                if reloaded_cuts:
                    total_dur = round(sum(int(round(float(c["dur"]) * 30)) for c in reloaded_cuts) / 30.0, 4)
            except Exception:
                pass

    if open_gui:
        from agvs_core.concurrency import acquire_resource, is_other_chat_rendering_or_uploading

        other_busy, other_reason = is_other_chat_rendering_or_uploading()
        if other_busy:
            print(
                f"  [AGVS-FIFO] Deferring live FilmCraft GUI switch ({other_reason}) — "
                f"'{fcproj_path.name}' saved cleanly without interrupting parallel chat.",
                flush=True,
            )
        else:
            with acquire_resource("filmcraft_gui", project=proj_dir.name, operation="filmcraft-gui-open"):
                cache_dir = get_cache_dir()
                cache_dir.mkdir(parents=True, exist_ok=True)
                prim_lang = str(spec.get("primary_language") or "en").strip().lower()
                gui_fcproj = (
                    fcproj_ru_path
                    if prim_lang == "ru" and fcproj_ru_path.exists()
                    else (fcproj_es_path if prim_lang == "es" and fcproj_es_path.exists() else fcproj_path)
                )
                cli_bin = find_binary("filmcraft-cli")
                opened_via_bridge = False
                if cli_bin:
                    res_open = subprocess.run(
                        [cli_bin, "--bridge", "127.0.0.1:9876", "run", "-"],
                        input=json.dumps({"id": "file.open", "params": {"path": str(gui_fcproj)}}) + "\n",
                        capture_output=True,
                        text=True,
                        check=False,
                        cwd=str(cache_dir),
                    )
                    opened_via_bridge = res_open.returncode == 0
                if not opened_via_bridge:
                    subprocess.run(["open", "-a", "FilmCraft", "--args", "--control", "9876", str(gui_fcproj)], cwd=str(cache_dir), check=False)
                    subprocess.run(["open", "-a", "FilmCraft", str(gui_fcproj)], cwd=str(cache_dir), check=False)

    edition_visual_mode = resolve_effective_edition_visual_mode(proj_dir, spec)
    if (render_ru_only or render_es_only) and edition_visual_mode == "universal_4k_remux":
        edition_visual_mode = resolve_effective_edition_visual_mode(
            proj_dir, {**spec, "edition_visual_mode": "localized_4k_render"}
        )

    exported: list[Path] = []
    if mux_audio_only or render_export or render_en_only or render_ru_only or render_es_only:
        exported = execute_edition_exports(
            proj_dir=proj_dir,
            exports_dir=exports_dir,
            edition_visual_mode=edition_visual_mode,
            mux_audio_only=mux_audio_only,
            render_en_only=render_en_only,
            render_ru_only=render_ru_only,
            render_es_only=render_es_only,
            seq_size=(seq_w, seq_h),
            human_approved_quote=human_approved_quote,
            autonomous_overnight=autonomous_overnight,
        )

    result: dict[str, Any] = {
        "fcproj_en": fcproj_path,
        "fcproj_ru": fcproj_ru_path,
        "exported_mp4s": exported,
        "edition_visual_mode": edition_visual_mode,
        "total_dur_s": round(total_dur, 2),
        "qa_report": qa_report,
    }
    if has_es_edition:
        result["fcproj_es"] = fcproj_es_path
    return result


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Universal Declarative 4K Timeline Builder (AGVS v3.2)")
    p.add_argument("--project-dir", required=True, help="Path to project directory in 04_Project_Catalog/YEAR/<project>")
    p.add_argument("--render-export", action="store_true", help="Render 4K MP4 via filmcraft-cli and remux editions")
    p.add_argument("--render-ru-only", action="store_true", help="Render 4K Russian Edition (_RU.mp4) via filmcraft-cli")
    p.add_argument("--render-es-only", action="store_true", help="Render 4K Spanish Edition (_ES.mp4) via filmcraft-cli")
    p.add_argument("--render-en-only", action="store_true", help="Render 4K Master EN Video via filmcraft-cli")
    p.add_argument("--mux-audio-only", action="store_true", help="Losslessly remux updated audio/subtitles into existing 4K MP4")
    p.add_argument(
        "--approve-render",
        default=None,
        help="Quote Alexander's explicit approval of the CURRENT timeline to unlock the Mandatory Pre-Render Gate",
    )
    p.add_argument(
        "--autonomous-overnight",
        action="store_true",
        help="Bypass manual Pre-Render Gate ONLY when upfront multi-chat overnight batch execution was requested",
    )
    p.add_argument("--allow-used-music", action="store_true", help="Override Music Non-Reuse Law check")
    p.add_argument("--no-open-gui", action="store_true", help="Skip launching FilmCraft.app GUI")
    qa_grp = p.add_mutually_exclusive_group()
    qa_grp.add_argument("--qa-loop", dest="qa_loop", action="store_true", default=False, help="Run closed-loop autonomous multimodal QA critic before sign-off")
    qa_grp.add_argument("--skip-qa-loop", dest="qa_loop", action="store_false", help="Skip closed-loop autonomous multimodal QA critic")
    p.add_argument("--qa-max-iterations", type=int, default=3, help="Max self-healing QA loop iterations (default: 3)")
    p.add_argument("--qa-skip-multimodal", action="store_true", help="Run deterministic QA checks only without Gemini video upload")
    args = p.parse_args(argv)

    if args.approve_render and not (
        args.render_export or args.render_ru_only or args.render_es_only or args.render_en_only
    ):
        record_human_pre_render_approval(Path(args.project_dir), approved_by_quote=args.approve_render)

    build_project_timeline(
        proj_dir=Path(args.project_dir),
        render_export=args.render_export,
        render_ru_only=args.render_ru_only,
        render_es_only=args.render_es_only,
        render_en_only=args.render_en_only,
        mux_audio_only=args.mux_audio_only,
        allow_used_music=args.allow_used_music,
        open_gui=not args.no_open_gui,
        run_qa_loop=bool(args.qa_loop),
        qa_max_iterations=int(args.qa_max_iterations),
        qa_skip_multimodal=bool(args.qa_skip_multimodal),
        human_approved_quote=args.approve_render,
        autonomous_overnight=bool(args.autonomous_overnight),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
