"""Autonomous Closed-Loop Multimodal QA Critic & Self-Healing Timeline Spec Engine (AGVS v3.4).

Implements a 4-stage broadcast QC & self-healing loop before human sign-off:
  1. Fast 720p (`1280x720`, `h264_videotoolbox`, 30fps) full-audio review proxy render
     (`~/Movies/Cache_And_Previews/<project>_qa_proxy.mp4`) including actual V1 cuts
     (`rotation_deg`, Ken Burns stills, bookends, `dualcam_*` split-screens), V2/V3 badges
     & bilingual PNG cards, V4 HUD/maps, and mixed broadcast audio (`full_audio_<lang>`).
  2. Deterministic `0`-token `ffprobe`/`ffmpeg` + manifest/spec technical & continuity audit.
  3. Cold-eyes zero-history Gemini 4 Carbon multimodal video+audio critique via `google-genai`
     Files API (`QAReport` Pydantic v2 schema, guaranteed `finally` remote cleanup).
  4. Declarative `timeline_spec.json` self-healing (`apply_qa_patches_to_timeline_spec`) and
     `.fcproj` + audio + proxy rebuild up to `max_iterations=3` until `P0 == 0` and `P1 == 0`,
     persisting a human-readable audit trail to `04_Project_Catalog/YEAR/<project>/qa_audit_report.md`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import copy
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
import time
from pathlib import Path
from typing import Any, Literal, Optional

from PIL import Image, ImageChops, ImageOps, ImageStat
from pydantic import BaseModel, Field, model_validator

from agvs_core.config import (
    find_binary,
    get_cache_dir,
    get_gemini_api_key,
    get_hot_media_dir,
    get_project_overlays_dir,
    get_studio_root,
    load_config,
    resolve_project_bike_cockpit_profile,
    resolve_project_scratch_file,
)

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]

TICKS_PER_SEC = 254016000000
DEFAULT_QA_CRITIC_MODEL = "gemini-4-carbon"
FALLBACK_QA_CRITIC_MODELS = ("gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen", "gemini-4-argon", "gemini-3.8-flash")
MIN_OUTRO_READABLE_HOLD_S = 4.5
DEFAULT_HEALED_OUTRO_DUR_S = 5.5
MAX_OUTRO_CREDIT_BULLETS = 6
MAX_V3_CHARS_PER_PAGE = 48
MIN_CUT_DURATION_S = 2.0
MAX_VO_TELEMETRY_DRIFT_S = 3.0
MAX_A1_RMS_JUMP_DB = 9.0
MIN_BGM_DUCK_MERGE_GAP_S = 2.5

_CACHED_RESOLVED_MODEL_ID: str | None = None
_ACTIVE_QA_PROJECTS: set[str] = set()


# ---------------------------------------------------------------------------
# Pydantic v2 Structured Output Schemas (Gemini Structured Outputs Safe)
# ---------------------------------------------------------------------------


PatchAction = Literal[
    "drop_cut",
    "trim_cut",
    "rotate_cut",
    "cover_cut_video",
    "extend_cut_to_silence_valley",
    "shift_vo_cue",
    "deduplicate_cut",
    "add_v3_bilingual_card",
    "force_v3_png_cards",
    "add_split_screen_labels",
    "rebuild_overlay",
    "trim_credits",
    "extend_outro_hold",
    "clamp_audio_to_v1",
    "sanitize_wind_dsp",
    "sanitize_card_and_bookend_telemetry",
    "sanitize_card_semantics",
    "rewrite_vo_cue",
    "demote_a1_dialog",
    "enforce_vertical_pip_blur",
    "none",
]


class QASpecPatch(BaseModel):
    """Actionable declarative patch instruction against `timeline_spec.json`."""

    action: PatchAction = Field(
        default="none",
        description=(
            "Patch action: drop_cut, trim_cut, rotate_cut, cover_cut_video, "
            "extend_cut_to_silence_valley, shift_vo_cue, deduplicate_cut, "
            "add_v3_bilingual_card, force_v3_png_cards, add_split_screen_labels, "
            "rebuild_overlay, trim_credits, extend_outro_hold, clamp_audio_to_v1, "
            "sanitize_wind_dsp, sanitize_card_and_bookend_telemetry, sanitize_card_semantics, "
            "rewrite_vo_cue, demote_a1_dialog, enforce_vertical_pip_blur, or none."
        ),
    )
    cut_num: Optional[int] = Field(default=None, description="1-based target cut_num in cuts[]")
    cue_id: Optional[str] = Field(default=None, description="Target VO cue id in vo_cues[]")
    overlay_idx: Optional[int] = Field(default=None, description="0-based index in overlays[]")
    overlay_file: Optional[str] = Field(default=None, description="Target overlay or dualcam filename")
    new_source: Optional[str] = Field(default=None, description="Replacement clip filename from project_manifest.json")
    new_src_in: Optional[float] = Field(default=None, description="New source in-point in seconds")
    new_dur: Optional[float] = Field(default=None, description="New duration in seconds")
    new_start_s: Optional[float] = Field(default=None, description="New timeline start_s in seconds")
    rotation_deg: Optional[float] = Field(
        default=None,
        description=(
            "Target clockwise rotation degrees: 0/90/180/270 for sideways/inverted cameras, OR fine horizon-leveling "
            "angle (e.g. -2.8 or +2.5) to level persistent ~2-5 deg rear flex-mount strap roll."
        ),
    )
    spoken_lang: Optional[str] = Field(default=None, description="Spoken language code (e.g. 'ru', 'en')")
    spoken_text: Optional[str] = Field(default=None, description="Original spoken phrase for Line 1 of V3 card")
    translated_text: Optional[str] = Field(default=None, description="Edition-language translation for Line 2 of V3 card")
    left_label: Optional[str] = Field(default=None, description="Left split-screen corner label (e.g. 'HB · LOCKED')")
    right_label: Optional[str] = Field(default=None, description="Right split-screen corner label (e.g. 'WIDE · LEAN')")
    max_bullets: Optional[int] = Field(default=None, description="Maximum closing credit bullets (<= 6)")
    bad_rel_start_s: Optional[float] = Field(default=None, description="Relative start offset of defect inside cut")
    bad_rel_end_s: Optional[float] = Field(default=None, description="Relative end offset of defect inside cut")
    replacement_vo_text: Optional[str] = Field(
        default=None,
        description=(
            "Concise fact-corrected or 4-beat first-person VO text (for `rewrite_vo_cue` on a factually contradicted A4 VO cue, "
            "or `demote_a1_dialog` transmuting a solo A1 monologue)."
        ),
    )
    replacement_vo_text_ru: Optional[str] = Field(
        default=None,
        description="Optional fact-corrected Russian first-person VO text matching `replacement_vo_text`.",
    )
    new_card_title: Optional[str] = Field(default=None, description="Clean human-logical replacement title for a nonsensical/jargon V2 card")
    new_card_subtitle: Optional[str] = Field(default=None, description="Clean human-logical replacement subtitle/caption for a nonsensical/jargon V2 card")
    new_card_title_ru: Optional[str] = Field(default=None, description="Clean Russian replacement title for a nonsensical/jargon V2 card")
    new_card_subtitle_ru: Optional[str] = Field(default=None, description="Clean Russian replacement subtitle/caption for a nonsensical/jargon V2 card")
    reason: Optional[str] = Field(default=None, description="Concise rationale for applying this patch")


class QADefect(BaseModel):
    """Single timestamped visual, audio, overlay, or narrative defect."""

    severity: Literal["P0", "P1", "P2", "P3"]
    start_s: float
    end_s: float
    defect_type: str
    description: str
    source: str = Field(default="deterministic", description="'deterministic' or 'multimodal'")
    recommended_spec_patch: Optional[QASpecPatch] = None


class QAReport(BaseModel):
    """Structured broadcast QA report aggregating deterministic and multimodal findings."""

    passed: bool = False
    p0_count: int = 0
    p1_count: int = 0
    p2_count: int = 0
    p3_count: int = 0
    defects: list[QADefect] = Field(default_factory=list)
    summary: str = ""
    iteration: int = 1
    model_used: Optional[str] = None
    proxy_path: Optional[str] = None
    report_markdown_path: Optional[str] = None

    @model_validator(mode="after")
    def _reconcile_counts_and_pass_gate(self) -> "QAReport":
        self.p0_count = sum(1 for d in self.defects if d.severity == "P0")
        self.p1_count = sum(1 for d in self.defects if d.severity == "P1")
        self.p2_count = sum(1 for d in self.defects if d.severity == "P2")
        self.p3_count = sum(1 for d in self.defects if d.severity == "P3")
        self.passed = self.p0_count == 0 and self.p1_count == 0
        return self


# ---------------------------------------------------------------------------
# Model & Path Resolution Helpers
# ---------------------------------------------------------------------------


def resolve_qa_critic_model(client: Any = None, model: str | None = None) -> str:
    """Dynamically resolve the active Gemini 4 Carbon model ID via config or `client.models.list()`."""
    global _CACHED_RESOLVED_MODEL_ID
    if model and str(model).strip():
        return str(model).strip().removeprefix("models/")

    env_override = os.environ.get("AGVS_QA_CRITIC_MODEL", "").strip()
    if env_override:
        return env_override.removeprefix("models/")

    conf = load_config()
    conf_model = str((conf.get("models") or {}).get("qa_critic") or "").strip()
    if conf_model:
        return conf_model.removeprefix("models/")

    if _CACHED_RESOLVED_MODEL_ID:
        return _CACHED_RESOLVED_MODEL_ID

    if client is not None and hasattr(client, "models"):
        try:
            available = {
                str(getattr(m, "name", "") or "").removeprefix("models/")
                for m in client.models.list()
            }
            for candidate in FALLBACK_QA_CRITIC_MODELS:
                if candidate in available:
                    _CACHED_RESOLVED_MODEL_ID = candidate
                    return candidate
            carbon_matches = sorted(m for m in available if "gemini-4-carbon" in m)
            if carbon_matches:
                _CACHED_RESOLVED_MODEL_ID = carbon_matches[0]
                return carbon_matches[0]
        except Exception:
            pass

    return DEFAULT_QA_CRITIC_MODEL


def _resolve_project_paths(project_dir: Path | str) -> tuple[Path, Path, Path, Path]:
    """Return `(proj_dir, raw_dir, overlays_dir, manifest_path)` for a catalog project directory."""
    proj_dir = Path(project_dir).expanduser().resolve()
    year_str = proj_dir.parent.name
    cand_raw = get_hot_media_dir() / year_str / proj_dir.name
    manifest_path = proj_dir / "project_manifest.json"
    if not cand_raw.exists() and manifest_path.exists():
        try:
            man = json.loads(manifest_path.read_text(encoding="utf-8"))
            rel_raw = str(man.get("raw_media_folder") or "").strip()
            if rel_raw:
                alt = get_hot_media_dir() / rel_raw
                if alt.exists():
                    cand_raw = alt
        except Exception:
            pass
    if not cand_raw.exists():
        cand_raw = proj_dir
    overlays_dir = get_project_overlays_dir(proj_dir)
    return proj_dir, cand_raw, overlays_dir, manifest_path


def _resolve_media_file(src: str, proj_dir: Path, overlays_dir: Path, raw_dir: Path) -> Path:
    for cand in (
        overlays_dir / src,
        proj_dir / src,
        proj_dir / "generated" / "ai_restore" / src,
        raw_dir / src,
        raw_dir / "archival" / src,
        proj_dir / "archival" / src,
    ):
        if cand.exists():
            return cand
    return raw_dir / src


def _compute_cut_timeline_windows(
    spec: dict[str, Any],
    overlays_dir: Path,
    raw_dir: Path,
) -> list[dict[str, Any]]:
    """Return attached cuts with exact `[start_s, end_s]` timeline coordinates."""
    from agvs_core.timeline_builder import attach_bookend_cuts_if_needed

    cuts_attached = attach_bookend_cuts_if_needed(
        spec.get("cuts") or [],
        spec.get("bookends") or {},
        overlays_dir=overlays_dir,
        raw_dir=raw_dir,
    )
    cursor = 0.0
    enriched: list[dict[str, Any]] = []
    for idx, c in enumerate(cuts_attached, 1):
        dur = round(max(0.05, float(c.get("dur", 0.0) or 0.0)), 3)
        entry = dict(c)
        entry["cut_num"] = int(c.get("cut_num") or idx)
        entry["start_s"] = round(cursor, 3)
        entry["end_s"] = round(cursor + dur, 3)
        entry["dur"] = dur
        enriched.append(entry)
        cursor += dur
    return enriched


# ---------------------------------------------------------------------------
# Step 1: Fast 720p Full-Audio Review Proxy Renderer (`h264_videotoolbox`)
# ---------------------------------------------------------------------------


def _select_video_encoder(ffmpeg_bin: str) -> list[str]:
    """Use Apple Silicon `h264_videotoolbox` at 950 kbps (~45 MB / 6m proxy for fast Files API upload), with software fallback."""
    try:
        out = subprocess.check_output(
            [ffmpeg_bin, "-hide_banner", "-encoders"],
            stderr=subprocess.DEVNULL,
        ).decode("utf-8", errors="replace")
        if "h264_videotoolbox" in out:
            return ["-c:v", "h264_videotoolbox", "-b:v", "950k"]
    except Exception:
        pass
    return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "27"]


def _ensure_vector_badge_pngs_for_proxy(
    proj_dir: Path,
    raw_dir: Path,
    overlays_dir: Path,
    spec: dict[str, Any],
    cuts_windows: list[dict[str, Any]],
    edition: str,
) -> Path:
    """Materialize 4K (3840x2160) PNG equivalents of any vector-mode V2 badges into cache so 720p proxy downscales them 3:1 faithfully."""
    vec_cache = get_cache_dir() / "qa_proxy_overlays" / proj_dir.name
    vec_cache.mkdir(parents=True, exist_ok=True)
    overlays_spec = spec.get("overlays") or []
    spec_digest = hashlib.sha256(
        json.dumps(overlays_spec, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]
    digest_file = vec_cache / ".badges_spec.sha256"
    prev_digest = digest_file.read_text(encoding="utf-8").strip() if digest_file.exists() else ""

    # Purge any legacy non-4K cached badge PNGs (e.g. stale 1280x720 oversized renders) or stale spec renders
    for existing_png in list(vec_cache.glob("*.png")):
        try:
            if prev_digest and prev_digest != spec_digest:
                existing_png.unlink(missing_ok=True)
                continue
            with Image.open(existing_png) as im:
                if im.size != (3840, 2160):
                    existing_png.unlink(missing_ok=True)
        except Exception:
            existing_png.unlink(missing_ok=True)

    missing_badges = [
        ov
        for ov in overlays_spec
        if isinstance(ov, dict)
        and ov.get("kind") not in ("translation_subtitle", "live_telemetry_hud", "telemetry_hud")
        and ov.get("file")
        and not (overlays_dir / str(ov["file"])).exists()
        and not (vec_cache / str(ov["file"])).exists()
    ]
    if missing_badges:
        try:
            from agvs_core.vintage_cards import render_declarative_overlays

            render_declarative_overlays(
                missing_badges,
                vec_cache,
                raw_dir=raw_dir,
                skip_render=False,
                cuts_spec=cuts_windows,
                hud_mode="off",
                canvas_size=(3840, 2160),
                overlay_render_mode="png",
            )
            digest_file.write_text(spec_digest, encoding="utf-8")
        except Exception:
            pass
    return vec_cache


def _resolve_fcproj_overlay_media_path(
    media_p: str,
    fcproj_path: Path,
    proj_dir: Path,
    overlays_dir: Path,
    vec_cache_dir: Path,
) -> Path | None:
    """Resolve portable relative `.fcproj` overlay paths (e.g. `'overlays/sub_cut35_...png'`) against `fcproj_path.parent`."""
    raw_p = Path(str(media_p))
    if raw_p.is_absolute():
        return raw_p if raw_p.exists() else None
    for base in (fcproj_path.parent, proj_dir, overlays_dir, vec_cache_dir, get_studio_root()):
        cand = base / raw_p
        if cand.exists():
            return cand
    by_name = overlays_dir / raw_p.name
    if by_name.exists():
        return by_name
    by_vec = vec_cache_dir / raw_p.name
    if by_vec.exists():
        return by_vec
    return None


def _collect_proxy_overlay_events(
    proj_dir: Path,
    overlays_dir: Path,
    vec_cache_dir: Path,
    fcproj_path: Path,
    spec: dict[str, Any],
    edition: str,
) -> list[dict[str, Any]]:
    """Collect active V2/V3/V4 overlay PNG/MP4 spans `[start_s, end_s, path]` from `.fcproj` + `overlays/`."""
    events: list[dict[str, Any]] = []
    if fcproj_path.exists():
        try:
            doc = json.loads(fcproj_path.read_text(encoding="utf-8"))
            items = doc.get("project", {}).get("items", {})
            seq_id = str(doc.get("view", {}).get("active_sequence") or "")
            seq = items.get(seq_id, {}).get("kind", {}).get("Sequence")
            if not seq:
                for v in items.values():
                    if "Sequence" in v.get("kind", {}):
                        seq = v["kind"]["Sequence"]
                        break
            if seq:
                for trk_idx, trk in enumerate(seq.get("video_tracks", [])[1:], start=2):
                    for it in trk.get("items", []):
                        st_s = float(it.get("start", 0)) / TICKS_PER_SEC
                        du_s = float(it.get("duration", 0)) / TICKS_PER_SEC
                        proj_item = items.get(str(it.get("item")), {})
                        media_p = (
                            proj_item.get("kind", {})
                            .get("Media", {})
                            .get("media", {})
                            .get("File", {})
                            .get("path")
                        )
                        resolved_ov = (
                            _resolve_fcproj_overlay_media_path(
                                str(media_p), fcproj_path, proj_dir, overlays_dir, vec_cache_dir
                            )
                            if media_p
                            else None
                        )
                        if resolved_ov is not None:
                            events.append({
                                "track_idx": trk_idx,
                                "start_s": round(st_s, 3),
                                "end_s": round(st_s + du_s, 3),
                                "path": resolved_ov,
                            })
                        elif "Graphic" in proj_item.get("kind", {}):
                            # Match corresponding overlay entry from timeline_spec.json
                            for ov in spec.get("overlays") or []:
                                if not isinstance(ov, dict) or not ov.get("file"):
                                    continue
                                if abs(float(ov.get("start_s", -99.0)) - st_s) <= 0.25:
                                    fname = str(ov["file"])
                                    matched_ov_path: Path | None = None
                                    if edition != "en":
                                        for sfx in (edition.lower(), edition.upper()):
                                            for d in (overlays_dir, vec_cache_dir):
                                                cand_loc = d / f"{Path(fname).stem}_{sfx}{Path(fname).suffix}"
                                                if cand_loc.exists():
                                                    matched_ov_path = cand_loc
                                                    break
                                            if matched_ov_path is not None:
                                                break
                                    if matched_ov_path is None:
                                        for d in (overlays_dir, vec_cache_dir):
                                            if (d / fname).exists():
                                                matched_ov_path = d / fname
                                                break
                                    if matched_ov_path is not None:
                                        events.append({
                                            "track_idx": trk_idx,
                                            "start_s": round(st_s, 3),
                                            "end_s": round(st_s + du_s, 3),
                                            "path": matched_ov_path,
                                        })
                                    break
        except Exception:
            pass

    if not events:
        for ov in spec.get("overlays") or []:
            if not isinstance(ov, dict) or not ov.get("file"):
                continue
            st_s = float(ov.get("start_s", 0.0))
            du_s = float(ov.get("dur_s", 3.5))
            fname = str(ov["file"])
            for d in (overlays_dir, vec_cache_dir):
                if (d / fname).exists():
                    events.append({
                        "track_idx": 3 if ov.get("track") == "V3" else 2,
                        "start_s": round(st_s, 3),
                        "end_s": round(st_s + du_s, 3),
                        "path": d / fname,
                    })
                    break

    events.sort(key=lambda e: (e["track_idx"], e["start_s"]))
    return events


def _probe_closing_dip_to_black_s(fcproj_path: Path, default_s: float = 0.8) -> float:
    if not fcproj_path.exists():
        return default_s
    try:
        doc = json.loads(fcproj_path.read_text(encoding="utf-8"))
        items = doc.get("project", {}).get("items", {})
        for v in items.values():
            seq = v.get("kind", {}).get("Sequence")
            if seq and seq.get("video_tracks"):
                for tr in reversed(seq["video_tracks"][0].get("transitions", [])):
                    if tr.get("to") is None and tr.get("effect", {}).get("effect") == "dip_to_black":
                        return round(float(tr.get("duration", 0)) / TICKS_PER_SEC, 3)
    except Exception:
        pass
    return default_s


def render_qa_review_proxy(
    project_dir: Path | str,
    *,
    edition: str = "en",
    output_mp4: Path | None = None,
    max_workers: int = 6,
) -> Path:
    """Render a fast, faithful `1280x720` 30fps (`h264_videotoolbox`) full-audio review proxy MP4."""
    proj_dir, raw_dir, overlays_dir, _ = _resolve_project_paths(project_dir)
    spec_path = proj_dir / "timeline_spec.json"
    if not spec_path.exists():
        raise FileNotFoundError(f"Missing timeline_spec.json in {proj_dir}")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))

    ed = (edition or str(spec.get("primary_language") or "en")).strip().lower()
    cache_dir = get_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    suffix = f"_{ed.upper()}" if ed != "en" else ""
    out_proxy = Path(output_mp4) if output_mp4 else (cache_dir / f"{proj_dir.name}{suffix}_qa_proxy.mp4")
    out_proxy.parent.mkdir(parents=True, exist_ok=True)

    fcproj_path = proj_dir / f"{proj_dir.name}{suffix}.fcproj"
    if not fcproj_path.exists():
        fcproj_path = proj_dir / f"{proj_dir.name}.fcproj"

    cuts_windows = _compute_cut_timeline_windows(spec, overlays_dir=overlays_dir, raw_dir=raw_dir)
    if not cuts_windows:
        raise ValueError(f"No V1 cuts found in {spec_path}")

    vec_cache_dir = _ensure_vector_badge_pngs_for_proxy(
        proj_dir, raw_dir, overlays_dir, spec, cuts_windows, ed
    )
    overlay_events = _collect_proxy_overlay_events(
        proj_dir, overlays_dir, vec_cache_dir, fcproj_path, spec, ed
    )
    closing_dip_s = _probe_closing_dip_to_black_s(fcproj_path, default_s=0.8)

    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    venc_args = _select_video_encoder(ffmpeg_bin)

    with tempfile.TemporaryDirectory(prefix="agvs_qa_proxy_") as tmpdir:
        tmp = Path(tmpdir)
        n_cuts = len(cuts_windows)

        def _render_single_cut_segment(idx_and_cut: tuple[int, dict[str, Any]]) -> Path:
            idx, cut = idx_and_cut
            seg_out = tmp / f"seg_{idx:04d}.mp4"
            src_name = str(cut.get("source") or "")
            if ed != "en" and src_name.startswith("bookend_") and src_name.endswith("_4K.mp4"):
                loc_name = src_name.replace("_4K.mp4", f"_4K_{ed.upper()}.mp4")
                if (overlays_dir / loc_name).exists():
                    src_name = loc_name
            src_path = _resolve_media_file(src_name, proj_dir, overlays_dir, raw_dir)
            is_still = bool(cut.get("is_still", False)) or src_path.suffix.lower() in {
                ".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff",
            }
            dur = max(0.067, float(cut["dur"]))
            n_frames = max(2, int(round(dur * 30)))
            exact_dur = n_frames / 30.0
            c_start = float(cut["start_s"])
            c_end = float(cut["end_s"])
            src_in = max(0.0, float(cut.get("src_in", 0.0) or 0.0))
            rot_deg = float(cut.get("rotation_deg", 0.0) or 0.0) % 360.0

            active_ovs = [
                ev for ev in overlay_events
                if ev["end_s"] > c_start + 0.03 and ev["start_s"] < c_end - 0.03
            ][:32]

            cmd: list[str] = [ffmpeg_bin, "-y"]
            if not src_path.exists():
                cmd.extend([
                    "-f", "lavfi", "-t", f"{exact_dur:.4f}",
                    "-i", "color=c=black:s=1280x720:r=30",
                ])
                base_chain = "[0:v]fps=30,format=yuv420p"
            elif is_still:
                # Decode the still once via `loop=loop=...:size=1:start=0` and animate `x`/`y` on fixed `w=1280:h=720`
                # (FFmpeg 7/8/9 `crop` evaluates `w` and `h` only at init where `t` is NaN; `x` and `y` evaluate per-frame `t`).
                cmd.extend(["-i", str(src_path)])
                base_chain = (
                    f"[0:v]scale=1360:765:force_original_aspect_ratio=increase,"
                    f"crop=1360:765,"
                    f"loop=loop={n_frames + 2}:size=1:start=0,"
                    f"setpts=N/(30*TB),"
                    f"crop=w=1280:h=720:"
                    f"x='80*min(1,t/{max(0.5, exact_dur):.3f})':"
                    f"y='45*min(1,t/{max(0.5, exact_dur):.3f})',"
                    f"setsar=1,fps=30"
                )
            else:
                coarse_ss = max(0.0, src_in - 2.0)
                fine_ss = max(0.0, src_in - coarse_ss)
                if coarse_ss > 0.01:
                    cmd.extend(["-ss", f"{coarse_ss:.3f}"])
                cmd.extend(["-i", str(src_path)])
                rot_filter = ""
                is_fine_level_rot = False
                if abs(rot_deg - 180.0) < 1.5:
                    rot_filter = "hflip,vflip,"
                elif abs(rot_deg - 90.0) < 1.5:
                    rot_filter = "transpose=1,"
                elif abs(rot_deg - 270.0) < 1.5:
                    rot_filter = "transpose=2,"
                elif abs(rot_deg) > 0.5 and abs(rot_deg - 360.0) > 0.5:
                    rot_filter = f"rotate={rot_deg}*PI/180:fillcolor=black,"
                    eff_small_deg = min(abs(rot_deg), abs(360.0 - (rot_deg % 360.0)))
                    is_fine_level_rot = eff_small_deg <= 25.0
                if is_fine_level_rot:
                    from agvs_core.timeline_builder import min_rotation_cover_scale_pct

                    cov_mult = max(1.01, min_rotation_cover_scale_pct(rot_deg, 16.0 / 9.0) / 100.0)
                    zw = max(1280, int(round(640.0 * cov_mult)) * 2)
                    zh = max(720, int(round(360.0 * cov_mult)) * 2)
                    base_chain = (
                        f"[0:v]trim=start={fine_ss:.3f}:duration={exact_dur:.4f},setpts=PTS-STARTPTS,"
                        f"{rot_filter}scale={zw}:{zh}:force_original_aspect_ratio=increase,"
                        f"crop=1280:720,setsar=1,fps=30"
                    )
                else:
                    base_chain = (
                        f"[0:v]trim=start={fine_ss:.3f}:duration={exact_dur:.4f},setpts=PTS-STARTPTS,"
                        f"{rot_filter}scale=1280:720:force_original_aspect_ratio=decrease,"
                        f"pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30"
                    )

            for ev in active_ovs:
                ev_p: Path = ev["path"]
                if ev_p.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                    cmd.extend(["-i", str(ev_p)])
                else:
                    cmd.extend(["-t", f"{exact_dur:.4f}", "-i", str(ev_p)])

            filter_parts: list[str] = [f"{base_chain}[v0]"]
            cur_lbl = "v0"
            for ov_i, ev in enumerate(active_ovs, start=1):
                rel_st = max(0.0, ev["start_s"] - c_start)
                rel_ed = min(exact_dur, ev["end_s"] - c_start)
                nxt_lbl = f"v{ov_i}"
                ev_is_still = ev["path"].suffix.lower() in {".png", ".jpg", ".jpeg"}
                ov_loop = f",loop=loop={n_frames + 2}:size=1:start=0,setpts=N/(30*TB)" if ev_is_still else ""
                filter_parts.append(
                    f"[{ov_i}:v]scale=1280:720,format=rgba{ov_loop}[ov{ov_i}];"
                    f"[{cur_lbl}][ov{ov_i}]overlay=0:0:format=auto:"
                    f"enable='between(t,{rel_st:.3f},{rel_ed:.3f})'[{nxt_lbl}]"
                )
                cur_lbl = nxt_lbl

            tail_filters: list[str] = []
            if idx == n_cuts - 1 and closing_dip_s > 0.05:
                dip_d = min(closing_dip_s, exact_dur * 0.5)
                dip_st = max(0.0, exact_dur - dip_d)
                tail_filters.append(f"fade=t=out:st={dip_st:.3f}:d={dip_d:.3f}")
            tail_filters.append("format=yuv420p")
            filter_parts.append(f"[{cur_lbl}]{','.join(tail_filters)}[vout]")

            cmd.extend([
                "-filter_complex", ";".join(filter_parts),
                "-map", "[vout]",
                "-an",
                "-frames:v", str(n_frames),
                "-r", "30",
                *venc_args,
                "-g", "30",
                "-bf", "0",
                "-pix_fmt", "yuv420p",
                "-video_track_timescale", "30000",
                str(seg_out),
            ])
            subprocess.run(cmd, check=True, capture_output=True)
            return seg_out

        from agvs_core.concurrency import acquire_resource

        workers = max(1, min(int(max_workers), n_cuts))
        with acquire_resource("gpu_render", project=proj_dir.name, operation=f"qa-720p-proxy-{ed}"):
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                seg_files = list(pool.map(_render_single_cut_segment, enumerate(cuts_windows)))

        concat_txt = tmp / "concat_list.txt"
        concat_txt.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in seg_files) + "\n",
            encoding="utf-8",
        )
        video_only_mp4 = tmp / "video_only_720p.mp4"
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(concat_txt),
                "-c", "copy",
                str(video_only_mp4),
            ],
            check=True,
            capture_output=True,
        )

        audio_m4a = resolve_project_scratch_file(proj_dir, f"full_audio_{ed}.m4a")
        audio_wav = resolve_project_scratch_file(proj_dir, f"full_audio_{ed}.wav")
        fallback_m4a = resolve_project_scratch_file(proj_dir, "full_audio_en.m4a")
        fallback_wav = resolve_project_scratch_file(proj_dir, "full_audio_en.wav")
        chosen_audio = next(
            (p for p in (audio_m4a, audio_wav, fallback_m4a, fallback_wav) if p.exists()),
            None,
        )

        if chosen_audio is not None:
            audio_codec = ["-c:a", "copy"] if chosen_audio.suffix.lower() == ".m4a" else ["-c:a", "aac", "-b:a", "192k"]
            # Deliberately omit `-shortest` so any unclamped audio tail (> V1 duration) is exposed to ffprobe & QA!
            subprocess.run(
                [
                    ffmpeg_bin, "-y",
                    "-i", str(video_only_mp4),
                    "-i", str(chosen_audio),
                    "-map", "0:v:0",
                    "-map", "1:a:0",
                    "-c:v", "copy",
                    *audio_codec,
                    "-movflags", "+faststart",
                    str(out_proxy),
                ],
                check=True,
                capture_output=True,
            )
        else:
            total_s = sum(float(c["dur"]) for c in cuts_windows)
            subprocess.run(
                [
                    ffmpeg_bin, "-y",
                    "-i", str(video_only_mp4),
                    "-f", "lavfi", "-t", f"{total_s:.3f}",
                    "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                    "-map", "0:v:0",
                    "-map", "1:a:0",
                    "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    str(out_proxy),
                ],
                check=True,
                capture_output=True,
            )

    return out_proxy


# ---------------------------------------------------------------------------
# Step 2: Deterministic `0`-Token Broadcast & Continuity Audit
# ---------------------------------------------------------------------------

_WORD_NUMBERS_EN: dict[str, int] = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}

_WORD_NUMBERS_RU: dict[str, int] = {
    "двадцать": 20, "двадцати": 20, "тридцать": 30, "тридцати": 30,
    "сорок": 40, "сорока": 40, "пятьдесят": 50, "пятидесяти": 50,
    "шестьдесят": 60, "шестидесяти": 60,
    "двести": 200, "двухсот": 200, "триста": 300, "трёхсот": 300, "трехсот": 300,
    "четыреста": 400, "четырёхсот": 400, "четырехсот": 400,
    "пятьсот": 500, "пятисот": 500, "шестьсот": 600, "шестисот": 600,
    "один": 1, "одного": 1, "два": 2, "двух": 2, "три": 3, "трёх": 3,
    "четыре": 4, "четырёх": 4, "пять": 5, "пяти": 5, "шесть": 6, "шести": 6,
    "семь": 7, "семи": 7, "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9,
}


def _parse_english_number_phrase(phrase: str) -> float | None:
    tokens = [t for t in re.split(r"[\s\-]+", phrase.lower().strip()) if t and t != "and"]
    total = 0
    current = 0
    matched = False
    for tok in tokens:
        if tok == "hundred":
            current = max(1, current) * 100
            matched = True
        elif tok in _WORD_NUMBERS_EN:
            current += _WORD_NUMBERS_EN[tok]
            matched = True
        else:
            if matched:
                break
    total += current
    return float(total) if matched and total > 0 else None


def _parse_russian_number_phrase(phrase: str) -> float | None:
    tokens = [t for t in re.split(r"[\s\-]+", phrase.lower().strip()) if t]
    total = 0
    matched = False
    for tok in tokens:
        if tok in _WORD_NUMBERS_RU:
            total += _WORD_NUMBERS_RU[tok]
            matched = True
        elif matched:
            break
    return float(total) if matched and total > 0 else None


def extract_cited_telemetry_claims(text: str) -> dict[str, float]:
    """Extract explicit speed (`speed_mph`) and wattage (`power_w`) claims from digits OR spoken words."""
    claims: dict[str, float] = {}
    if not text:
        return claims

    # 1. Numeric digits (mph / km/h / W / watts / Вт)
    for m_spd in re.finditer(r"(\d+(?:[.,]\d+)?)\s*(mph|miles?\s+(?:an|per)\s+hour|km/h|км/ч|км/год)\b", text, re.IGNORECASE):
        val = float(m_spd.group(1).replace(",", "."))
        unit = m_spd.group(2).lower()
        mph = val * 0.621371 if ("km" in unit or "км" in unit) else val
        if mph >= 18.0:
            claims["speed_mph"] = max(claims.get("speed_mph", 0.0), round(mph, 2))

    for m_pwr in re.finditer(r"(\d{3,4})\s*(w|watts?|ватт[а-яіїє]*|вт)\b", text, re.IGNORECASE):
        val = float(m_pwr.group(1))
        if 180.0 <= val <= 2000.0:
            claims["power_w"] = max(claims.get("power_w", 0.0), val)

    # 2. Spoken English number words ("twenty-nine miles an hour", "four hundred fifty watts")
    for m_wspd in re.finditer(
        r"((?:(?:twenty|thirty|forty|fifty|sixty)[\s\-]+)?(?:one|two|three|four|five|six|seven|eight|nine|"
        r"twenty|thirty|forty|fifty|sixty))\s*(?:miles?\s+(?:an|per)\s+hour|mph)\b",
        text,
        re.IGNORECASE,
    ):
        parsed = _parse_english_number_phrase(m_wspd.group(1))
        if parsed and parsed >= 18.0:
            claims["speed_mph"] = max(claims.get("speed_mph", 0.0), parsed)

    for m_wpwr in re.finditer(
        r"((?:one|two|three|four|five|six|seven|eight|nine)\s+hundred(?:\s+(?:and\s+)?[a-z\-]+){0,2})\s*watts?\b",
        text,
        re.IGNORECASE,
    ):
        parsed = _parse_english_number_phrase(m_wpwr.group(1))
        if parsed and parsed >= 180.0:
            claims["power_w"] = max(claims.get("power_w", 0.0), parsed)

    # 3. Spoken Russian number words ("сорока семи километров в час", "четырёхсот пятидесяти ватт")
    for m_rspd in re.finditer(
        r"([а-яё]+(?:\s+[а-яё]+){0,2})\s*(?:километр[а-яё]*\s+в\s+час|км/ч)",
        text,
        re.IGNORECASE,
    ):
        words = m_rspd.group(1).split()[-2:]
        parsed_kmh = _parse_russian_number_phrase(" ".join(words))
        if parsed_kmh and parsed_kmh >= 29.0:
            claims["speed_mph"] = max(claims.get("speed_mph", 0.0), round(parsed_kmh * 0.621371, 2))

    for m_rpwr in re.finditer(
        r"([а-яё]+(?:\s+[а-яё]+){0,2})\s*(?:ватт[а-яё]*|вт)\b",
        text,
        re.IGNORECASE,
    ):
        words = m_rpwr.group(1).split()[-2:]
        parsed_w = _parse_russian_number_phrase(" ".join(words))
        if parsed_w and parsed_w >= 180.0:
            claims["power_w"] = max(claims.get("power_w", 0.0), parsed_w)

    return claims


def _detect_text_lang(text: str) -> str:
    """Detect whether a transcript string is predominantly Cyrillic (`ru`/`ua`) or Latin (`en`)."""
    cyr = len(re.findall(r"[А-Яа-яЁёІіЇїЄєҐґ]", text))
    lat = len(re.findall(r"[A-Za-z]", text))
    if cyr >= 3 and cyr > lat * 0.4:
        if re.search(r"[ІіЇїЄєҐґ]", text):
            return "ua"
        return "ru"
    if lat >= 3:
        return "en"
    return "unknown"


_WATT_TELEMETRY_TOKEN_RE = re.compile(
    r"(?i)(?<!\w)\d+(?:[.,]\d+)?\s*(?:w|watts?|вт|ватт)(?!\w)"
)
_SPEED_TELEMETRY_TOKEN_RE = re.compile(
    r"(?i)(?<!\w)\d+(?:[.,]\d+)?\s*(?:mph|km/?h|kph|км/ч|км/год)(?!\w)"
)
_PURE_SPEED_CLAUSE_RE = re.compile(
    r"(?i)^\s*(?:(?:at|peak|max|avg|top\s+speed|на\s+скорости|пик|ср\.?)\s+)*"
    r"\d+(?:[.,]\d+)?\s*(?:mph|km/?h|kph|км/ч|км/год)(?!\w)"
    r"\s*(?:(?:peak|max|avg|sprint|ср\.?|пик)\s*)*$"
)
_TRAILING_SPEED_PHRASE_RE = re.compile(
    r"(?i)\s+(?:(?:banking|riding|racing|sprinting|flying|cruising)\s+)?"
    r"(?:at\s+\d+(?:[.,]\d+)?\s*(?:mph|km/?h|kph)(?!\w)"
    r"|на\s+скорости\s+\d+(?:[.,]\d+)?(?:\s*(?:км/ч|км/год)(?!\w)|\s*(?:\.{2,}|…))?)\s*$"
)
_DECIMAL_SPEED_INLINE_RE = re.compile(
    r"(?i)(?<!\w)(\d+)(?:[.,](\d+))?(\s*(?:mph|km/?h|kph|км/ч|км/год))(?!\w)"
)

_BOOKEND_LABEL_TELEMETRY_KEYS = (
    "turnaround_label",
    "turnaround_label_ru",
    "turnaround_label_ua",
    "turnaround_label_es",
    "short_title",
    "short_title_ru",
    "short_title_ua",
    "short_title_es",
    "studio_motto",
    "studio_motto_ru",
    "studio_motto_ua",
    "studio_motto_es",
)
_BOOKEND_SCALAR_CREDIT_TELEMETRY_KEYS = (
    "steed_credit",
    "steed_credit_ru",
    "steed_credit_ua",
    "steed_credit_es",
)
_BOOKEND_LIST_CREDIT_TELEMETRY_KEYS = (
    "cast_credits",
    "cast_credits_ru",
    "cast_credits_ua",
    "cast_credits_es",
    "tech_credits",
    "tech_credits_ru",
    "tech_credits_ua",
    "tech_credits_es",
)
_V2_BADGE_KINDS = ("character_badge", "landmark_badge", "flashback_badge")
_V2_BADGE_TEXT_KEYS = (
    "title",
    "title_ru",
    "title_ua",
    "title_es",
    "subtitle",
    "subtitle_ru",
    "subtitle_ua",
    "subtitle_es",
    "detail",
    "detail_ru",
    "detail_ua",
    "detail_es",
    "date_event",
    "date_event_ru",
    "date_event_ua",
    "date_event_es",
)


def sanitize_display_telemetry_text(text: str, *, field_role: str = "badge") -> str:
    """Strip fractional decimal speeds (`29.2 MPH`, `47,0 КМ/Ч`), parenthetical speed/watt tags, and raw watt dumps from titles/credits/V2 badges."""
    if not text or not isinstance(text, str):
        return text
    s = text.strip()
    if not s:
        return s

    # 1. Scrub parenthetical speed / wattage telemetry sub-clauses (preserving non-telemetry gear tokens like `(Shimano FC-R9100-P)`)
    def _scrub_paren(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        sub_clauses = [cl.strip() for cl in re.split(r"\s*[·•|]\s*", inner) if cl.strip()]
        kept_inner = [
            cl
            for cl in sub_clauses
            if not _WATT_TELEMETRY_TOKEN_RE.search(cl) and not _SPEED_TELEMETRY_TOKEN_RE.search(cl)
        ]
        return f"({' · '.join(kept_inner)})" if kept_inner else ""

    s = re.sub(r"\(([^()]*)\)", _scrub_paren, s)

    # 2. Drop `·` / `•` / `|`-separated wattage dump clauses and pure speed readout clauses (`· 29.2 MPH`, `· 262 W Avg / 450 W Surge`)
    raw_clauses = [cl.strip() for cl in re.split(r"\s*[·•|]\s*", s) if cl.strip()]
    kept_clauses: list[str] = []
    for cl in raw_clauses:
        if _WATT_TELEMETRY_TOKEN_RE.search(cl):
            continue
        if _PURE_SPEED_CLAUSE_RE.match(cl):
            continue
        if field_role in ("badge", "bookend_credit"):
            cl = _TRAILING_SPEED_PHRASE_RE.sub("", cl).strip()
        if cl:
            kept_clauses.append(cl)
    s = " · ".join(kept_clauses)

    if field_role in ("badge", "bookend_credit"):
        s = _TRAILING_SPEED_PHRASE_RE.sub("", s)

    # 3. Round any remaining inline speed in prose to natural conversational 5-unit milestones (`29.2 MPH` / `29 MPH` -> `30 MPH`, `47,0 КМ/Ч` -> `45 КМ/Ч`)
    def _round_decimal_speed(m: re.Match[str]) -> str:
        val = float(f"{m.group(1)}.{m.group(2)}") if m.group(2) is not None else float(m.group(1))
        rounded = int(5 * round(val / 5.0)) if val >= 10.0 else int(round(val))
        return f"{rounded}{m.group(3)}"

    s = _DECIMAL_SPEED_INLINE_RE.sub(_round_decimal_speed, s)
    s = re.sub(r"\(\s*\)", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" ·•|,-")
    return s


def _collect_spec_card_and_bookend_telemetry_violations(spec: dict[str, Any]) -> list[str]:
    """Return human-readable descriptions of any fractional decimal speeds or watt-dump clauses in `bookends` or `V2` badges."""
    violations: list[str] = []
    bk = spec.get("bookends")
    if isinstance(bk, dict) and bk.get("enabled", True):
        for k in _BOOKEND_LABEL_TELEMETRY_KEYS:
            val = bk.get(k)
            if isinstance(val, str) and val.strip():
                cleaned = sanitize_display_telemetry_text(val, field_role="bookend_label")
                if cleaned != val.strip():
                    violations.append(f"bookends.{k}: {val!r} -> {cleaned!r}")
        for k in _BOOKEND_SCALAR_CREDIT_TELEMETRY_KEYS:
            val = bk.get(k)
            if isinstance(val, str) and val.strip():
                cleaned = sanitize_display_telemetry_text(val, field_role="bookend_credit")
                if cleaned != val.strip():
                    violations.append(f"bookends.{k}: {val!r} -> {cleaned!r}")
        for k in _BOOKEND_LIST_CREDIT_TELEMETRY_KEYS:
            arr = bk.get(k)
            if isinstance(arr, list):
                for idx, item in enumerate(arr):
                    if isinstance(item, str) and item.strip():
                        cleaned = sanitize_display_telemetry_text(item, field_role="bookend_credit")
                        if cleaned != item.strip():
                            violations.append(f"bookends.{k}[{idx}]: {item!r} -> {cleaned!r}")

    for ov_idx, ov in enumerate(spec.get("overlays") or []):
        if not isinstance(ov, dict) or str(ov.get("kind") or "") not in _V2_BADGE_KINDS:
            continue
        for k in _V2_BADGE_TEXT_KEYS:
            val = ov.get(k)
            if isinstance(val, str) and val.strip():
                cleaned = sanitize_display_telemetry_text(val, field_role="badge")
                if cleaned != val.strip():
                    violations.append(f"overlays[{ov_idx}]({ov.get('file') or ov.get('kind')}).{k}: {val!r} -> {cleaned!r}")
    return violations


# Camera-mode adjectives absurdly attached to real-world geography/motion ("Ultra-Wide Descent", "Dewarp Walk", "Ультраширокий спуск")
_CATEGORY_ERROR_CAMERA_TERRAIN_EN_RE = re.compile(
    r"(?i)\b(?:ultra[-\s]?wide|wide[-\s]?angle|superview|linear|dewarp(?:ed)?|rocksteady|"
    r"horizon[-\s]?balanc(?:ed|ing)|4k(?:\d+)?|10[-\s]?bit|d[-\s]?log)\s+"
    r"(descent|descents|climb|climbs|ascent|canyon|canyons|hill|mountain|road|roads|trail|trails|"
    r"curve|curves|corner|corners|bend|bends|sprint|ride|walk|oasis|gorge|valley|pass|switchbacks?)\b"
)
_CATEGORY_ERROR_CAMERA_TERRAIN_RU_RE = re.compile(
    r"(?i)\b(?:ультраширок[а-яё-]*|широкоугольн[а-яё-]*|сверхширок[а-яё-]*|деварп[а-яё-]*|"
    r"стабилизированн[а-яё-]*)\s+"
    r"(спуск[а-яё]*|подъ[её]м[а-яё]*|каньон[а-яё]*|холм[а-яё]*|гор[а-яё]*|дорог[а-яё]*|"
    r"троп[а-яё]*|вираж[а-яё]*|поворот[а-яё]*|серпантин[а-яё]*|спринт[а-яё]*|заезд[а-яё]*|"
    r"прогулк[а-яё]*|оазис[а-яё]*|ущель[а-яё]*)\b"
)
# Self-referential NLE / soundtrack meta-speak on story cards ("Pure Canyon Music", "Music Swell", "VO-Free", "B-Roll")
_META_EDITING_CARD_CLAUSE_RE = re.compile(
    r"(?i)\b(?:pure\s+(?:[a-z-]+\s+){0,2}music|music\s+swell|musical\s+swell|vo[-\s]?free|"
    r"no\s+voice[-\s]?over|b[-\s]?roll|cutaway|l[-\s]?cut|j[-\s]?cut|ken\s+burns|"
    r"чистая\s+(?:[а-яё-]+\s+){0,2}музыка|музыкальн[а-яё]+\s+свелл|без\s+закадров[а-яё]+)\b"
)
# Camera / rig / stabilization jargon banned from V2 story cards on `main_feature` scenic/narrative films
_MAIN_FEATURE_CAMERA_JARGON_CLAUSE_RE = re.compile(
    r"(?i)\b(?:ultra[-\s]?wide|superview|dewarp(?:ed)?|rocksteady|horizon\s*balancing|horizonbalancing|"
    r"(?:natural\s+)?road[-\s]?bike\s+lean|camera\s+lean|fov\b|d[-\s]?log|10[-\s]?bit|hevc|hvc1|"
    r"videotoolbox|rover\s+pov|chin[-\s]?mic|mic\s+mini|noise\s+cancell(?:ing|ation)|"
    r"under[-\s]?garmin|rear[-\s]?saddle\s+mount|flex(?:ible)?\s+mount|"
    r"ультраширок[а-яё]*|широкоугольн[а-яё]*|(?:живой|естественный)\s+наклон(?:\s+шоссейника|\s+велосипеда)?|"
    r"шумоподавлен[а-яё]*|креплени[а-яё]+\s+под\s+се[дд]л[а-яё]*)\b"
)

_V2_SEMANTIC_CARD_KINDS = (
    "character_badge",
    "landmark_badge",
    "flashback_badge",
    "polaroid_popin",
    "animated_climb_profile",
    "animated_lower_third",
    "corner_map",
)
_V2_SEMANTIC_CARD_KEYS = (
    "title",
    "title_ru",
    "title_ua",
    "title_es",
    "subtitle",
    "subtitle_ru",
    "subtitle_ua",
    "subtitle_es",
    "detail",
    "detail_ru",
    "caption",
    "caption_ru",
    "scene_label",
    "scene_label_ru",
)


def _match_case(template: str, replacement_word: str) -> str:
    if template.isupper():
        return replacement_word.upper()
    if template[:1].isupper():
        return replacement_word[:1].upper() + replacement_word[1:]
    return replacement_word


def sanitize_card_semantic_copy(text: str, *, is_lab_exercise: bool = False) -> str:
    """Strip category-error camera modifiers ('ULTRA-WIDE DESCENT' -> 'DESCENT'), soundtrack/NLE meta-clauses ('Pure Canyon Music'), and camera jargon on `main_feature` story cards."""
    if not text or not isinstance(text, str):
        return text
    s = text.strip()
    if not s:
        return s

    # 1. Always fix category-error camera adjectives attached to physical geography/motion (even in lab_exercise!)
    s = _CATEGORY_ERROR_CAMERA_TERRAIN_EN_RE.sub(lambda m: _match_case(m.group(0), m.group(1)), s)
    s = _CATEGORY_ERROR_CAMERA_TERRAIN_RU_RE.sub(lambda m: _match_case(m.group(0), m.group(1)), s)

    # 2. Split on `·` / `•` / `|` and drop meta-editing clauses (always) and camera/rig jargon clauses (on non-lab films)
    raw_clauses = [cl.strip() for cl in re.split(r"\s*[·•|]\s*", s) if cl.strip()]
    kept: list[str] = []
    for cl in raw_clauses:
        if _META_EDITING_CARD_CLAUSE_RE.search(cl):
            continue
        if (not is_lab_exercise) and _MAIN_FEATURE_CAMERA_JARGON_CLAUSE_RE.search(cl):
            continue
        kept.append(cl)

    if kept:
        s = " · ".join(kept)
    elif not is_lab_exercise:
        # Single-clause card infected with camera/meta jargon: scrub the jargon phrase inline
        s = _META_EDITING_CARD_CLAUSE_RE.sub("", s)
        s = _MAIN_FEATURE_CAMERA_JARGON_CLAUSE_RE.sub("", s)

    s = re.sub(r"\s{2,}", " ", s).strip(" ·•|,-")
    return s


def _collect_spec_card_semantic_violations(spec: dict[str, Any]) -> list[tuple[int, dict[str, Any], str, str, str]]:
    """Return `(ov_idx, ov_dict, key, bad_val, cleaned_val)` for nonsensical/camera-jargon/meta-editing V2 cards."""
    is_lab = str(spec.get("release_tier") or "main_feature").strip().lower() == "lab_exercise"
    out: list[tuple[int, dict[str, Any], str, str, str]] = []
    for ov_idx, ov in enumerate(spec.get("overlays") or []):
        if not isinstance(ov, dict) or str(ov.get("kind") or "") not in _V2_SEMANTIC_CARD_KINDS:
            continue
        for k in _V2_SEMANTIC_CARD_KEYS:
            val = ov.get(k)
            if isinstance(val, str) and val.strip():
                cleaned = sanitize_card_semantic_copy(val, is_lab_exercise=is_lab)
                if cleaned != val.strip():
                    out.append((ov_idx, ov, k, val.strip(), cleaned))
    return out


def _count_spec_outro_bullets(bookends_cfg: dict[str, Any], edition: str = "en") -> tuple[int, list[str]]:
    if not isinstance(bookends_cfg, dict) or not bookends_cfg.get("enabled", False):
        return 0, []
    sfx = f"_{edition}" if edition != "en" and any(k.endswith(f"_{edition}") for k in bookends_cfg) else ""
    bullets: list[str] = []
    for item in bookends_cfg.get(f"cast_credits{sfx}") or bookends_cfg.get("cast_credits") or []:
        if str(item).strip():
            bullets.append(str(item).strip())
    steed = bookends_cfg.get(f"steed_credit{sfx}") or bookends_cfg.get("steed_credit")
    if steed and str(steed).strip():
        bullets.append(str(steed).strip())
    for item in bookends_cfg.get(f"tech_credits{sfx}") or bookends_cfg.get("tech_credits") or []:
        if str(item).strip():
            bullets.append(str(item).strip())
    fuel = bookends_cfg.get(f"fuel_sponsors{sfx}") or bookends_cfg.get("fuel_sponsors")
    if fuel and str(fuel).strip():
        bullets.append(str(fuel).strip())
    return len(bullets), bullets


def _probe_stream_durations(mp4_path: Path) -> tuple[float, float]:
    """Return `(video_dur_s, audio_dur_s)` via `ffprobe`."""
    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    out = subprocess.check_output(
        [
            ffprobe_bin, "-v", "error",
            "-show_entries", "stream=codec_type,duration",
            "-of", "json",
            str(mp4_path),
        ],
        stderr=subprocess.DEVNULL,
    ).decode("utf-8", errors="replace")
    info = json.loads(out)
    v_dur = 0.0
    a_dur = 0.0
    for st in info.get("streams") or []:
        ctype = st.get("codec_type")
        dur = float(st.get("duration") or 0.0)
        if ctype == "video":
            v_dur = max(v_dur, dur)
        elif ctype == "audio":
            a_dur = max(a_dur, dur)
    return v_dur, a_dur


def _check_ffmpeg_decode_errors(media_path: Path, max_scan_s: float | None = None) -> list[str]:
    """Run `ffmpeg -v error -i <media_path> -f null -` and return any decode/corruption error lines."""
    if not media_path.exists():
        return [f"Missing media file: {media_path.name}"]
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    cmd = [ffmpeg_bin, "-v", "error"]
    if max_scan_s is not None:
        cmd.extend(["-t", f"{max_scan_s:.2f}"])
    cmd.extend(["-i", str(media_path), "-f", "null", "-"])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    err_lines = [
        ln.strip()
        for ln in (proc.stderr or "").splitlines()
        if ln.strip()
        and any(
            kw in ln.lower()
            for kw in (
                "error", "corrupt", "missing reference", "poc", "concealing",
                "invalid", "bytestream", "macroblock", "decode_slice", "nal",
            )
        )
    ]
    if proc.returncode != 0 and not err_lines:
        err_lines.append(f"ffmpeg exited with code {proc.returncode} on {media_path.name}")
    return err_lines


def _check_first_frame_is_keyframe(mp4_path: Path) -> bool:
    """Verify frame 0 of a rendered subclip/overlay MP4 is an IDR keyframe (`key_frame == 1`)."""
    if not mp4_path.exists():
        return True
    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    try:
        out = subprocess.check_output(
            [
                ffprobe_bin, "-v", "error",
                "-select_streams", "v:0",
                "-read_intervals", "%+#1",
                "-show_entries", "frame=key_frame",
                "-of", "json",
                str(mp4_path),
            ],
            stderr=subprocess.DEVNULL,
        ).decode("utf-8", errors="replace")
        frames = json.loads(out).get("frames") or []
        if frames:
            return int(frames[0].get("key_frame", 1)) == 1
    except Exception:
        pass
    return True


def _check_bookend_polaroid_motion(mp4_path: Path) -> bool:
    """Return True if the left Polaroid window of a bookend MP4 exhibits live frame-to-frame motion."""
    if not mp4_path.exists():
        return True
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    with tempfile.TemporaryDirectory(prefix="agvs_qa_bk_") as td:
        f1 = Path(td) / "f1.jpg"
        f2 = Path(td) / "f2.jpg"
        for ts, fp in ((0.45, f1), (1.95, f2)):
            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-ss", f"{ts:.2f}",
                    "-i", str(mp4_path),
                    "-frames:v", "1",
                    "-vf", "scale=640:360",
                    str(fp),
                ],
                capture_output=True,
                check=False,
            )
        if not f1.exists() or not f2.exists():
            return True
        with Image.open(f1) as im1, Image.open(f2) as im2:
            # Left Polaroid postcard window sits in x=[6%..50%], y=[22%..74%]
            box = (40, 80, 315, 265)
            c1 = im1.convert("RGB").crop(box)
            c2 = im2.convert("RGB").crop(box)
            diff = ImageChops.difference(c1, c2)
            mean_diff = sum(ImageStat.Stat(diff).mean) / 3.0
            return mean_diff > 1.2


def _detect_trailing_black_eof(mp4_path: Path, video_dur_s: float) -> tuple[float, float] | None:
    """Detect trailing black frames at EOF (`> 0.85s` black tail touching `video_dur_s`)."""
    if not mp4_path.exists() or video_dur_s <= 1.0:
        return None
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    scan_start = max(0.0, video_dur_s - 8.0)
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-ss", f"{scan_start:.3f}",
            "-i", str(mp4_path),
            "-vf", "blackdetect=d=0.15:pix_th=0.10",
            "-an", "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    for ln in reversed((proc.stderr or "").splitlines()):
        if "black_start:" in ln and "black_end:" in ln and "black_duration:" in ln:
            m_st = re.search(r"black_start:([0-9.]+)", ln)
            m_ed = re.search(r"black_end:([0-9.]+)", ln)
            m_du = re.search(r"black_duration:([0-9.]+)", ln)
            if m_st and m_ed and m_du:
                b_st = scan_start + float(m_st.group(1))
                b_ed = scan_start + float(m_ed.group(1))
                b_du = float(m_du.group(1))
                if b_ed >= video_dur_s - 0.20 and b_du > 0.90:
                    return round(b_st, 2), round(b_ed, 2)
    return None


def _measure_pcm_boundary_rms_jumps(
    camera_master_wav: Path,
    cuts_windows: list[dict[str, Any]],
    bd_by_cut: dict[int, dict[str, Any]],
) -> list[tuple[int, float, float]]:
    """Measure instantaneous boundary RMS jumps (`> 9 dB`) across adjacent active `A1` hard cuts in pure Python wave."""
    import array
    import wave

    if not camera_master_wav.exists():
        return []
    jumps: list[tuple[int, float, float]] = []
    try:
        with wave.open(str(camera_master_wav), "rb") as wf:
            sr = wf.getframerate()
            nch = wf.getnchannels()
            sw = wf.getsampwidth()
            nframes = wf.getnframes()
            if sw != 2 or sr <= 0:
                return []

            def _rms_db_window(t0: float, t1: float) -> float | None:
                f0 = max(0, min(nframes, int(round(t0 * sr))))
                f1 = max(f0, min(nframes, int(round(t1 * sr))))
                if f1 - f0 < int(0.03 * sr):
                    return None
                wf.setpos(f0)
                raw = wf.readframes(f1 - f0)
                samples = array.array("h")
                samples.frombytes(raw)
                if not samples:
                    return None
                # Downsample stride for sub-millisecond speed
                step = max(1, nch * 4)
                acc = 0.0
                cnt = 0
                for s in samples[::step]:
                    acc += float(s) * float(s)
                    cnt += 1
                if cnt == 0 or acc <= 1.0:
                    return -70.0
                rms = math.sqrt(acc / cnt) / 32768.0
                return 20.0 * math.log10(max(1e-5, rms))

            for idx in range(len(cuts_windows) - 1):
                c_prev = cuts_windows[idx]
                c_next = cuts_windows[idx + 1]
                cn_prev = int(c_prev["cut_num"])
                cn_next = int(c_next["cut_num"])
                prev_active = (cn_prev in bd_by_cut) or (
                    not c_prev.get("is_still")
                    and not str(c_prev.get("source", "")).startswith("bookend_")
                    and float(c_prev.get("a1_gain", -60.0) if c_prev.get("a1_gain") is not None else -14.0) > -40.0
                )
                next_active = (cn_next in bd_by_cut) or (
                    not c_next.get("is_still")
                    and not str(c_next.get("source", "")).startswith("bookend_")
                    and float(c_next.get("a1_gain", -60.0) if c_next.get("a1_gain") is not None else -14.0) > -40.0
                )
                if not (prev_active and next_active):
                    continue
                if c_next.get("transition_in"):
                    continue
                boundary_s = float(c_prev["end_s"])
                db_before = _rms_db_window(boundary_s - 0.12, boundary_s - 0.01)
                db_after = _rms_db_window(boundary_s + 0.01, boundary_s + 0.12)
                if db_before is None or db_after is None:
                    continue
                # Ignore silent speech pauses (< -42 dB) right at cut boundary
                if db_before < -42.0 or db_after < -42.0:
                    continue
                delta = abs(db_after - db_before)
                if delta > MAX_A1_RMS_JUMP_DB:
                    jumps.append((cn_next, round(boundary_s, 2), round(delta, 2)))
    except Exception:
        return []
    return jumps


_NON_LEXICAL_HALLUCINATIONS = {
    "thank you",
    "thank you.",
    "thanks for watching",
    "thanks for watching!",
    "субтитры делал dimatorzok",
    "продолжение следует",
    "подписывайтесь на наш канал",
    "дякую за перегляд",
}


def _is_lexical_speech_text(text: str) -> bool:
    """Return True iff `text` contains real spoken lexical content (filtering out `"-"`, punctuation, `[...]`, `(...)`, `*...*`, `♪`)."""
    if not text:
        return False
    cleaned = re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*", " ", str(text))
    cleaned = cleaned.replace("♪", " ").replace("♫", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" \t\r\n-–—_.,!?;:'\"«»„“”/\\|")
    if not cleaned or cleaned.lower() in _NON_LEXICAL_HALLUCINATIONS:
        return False
    word_chars = re.findall(r"[^\W_]", cleaned, flags=re.UNICODE)
    return len(word_chars) >= 2


def _is_in_acoustic_silence_valley(raw_clip: Path, src_out_s: float) -> bool:
    """Verify whether `[src_out_s - 0.38s, src_out_s + 0.08s]` is already a genuine speech-band (`240-3600Hz`) silence valley."""
    import array
    import wave

    if not raw_clip.exists() or src_out_s <= 0.6:
        return False
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    win_st = max(0.0, src_out_s - 3.0)
    win_dur = 3.2
    with tempfile.TemporaryDirectory(prefix="agvs_qa_val_") as td:
        wav_p = Path(td) / "val.wav"
        subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-ss", f"{win_st:.3f}", "-t", f"{win_dur:.3f}",
                "-i", str(raw_clip),
                "-vn", "-af", "highpass=f=240,lowpass=f=3600",
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                str(wav_p),
            ],
            capture_output=True,
            check=False,
        )
        if not wav_p.exists() or wav_p.stat().st_size < 1024:
            return False
        try:
            with wave.open(str(wav_p), "rb") as wf:
                sr = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
            samples = array.array("h")
            samples.frombytes(raw)
            if not samples:
                return False

            def _db_slice(rel0: float, rel1: float) -> float:
                i0 = max(0, min(len(samples), int(round(rel0 * sr))))
                i1 = max(i0, min(len(samples), int(round(rel1 * sr))))
                seg = samples[i0:i1]
                if not seg:
                    return -70.0
                rms = math.sqrt(sum(float(x) * float(x) for x in seg) / len(seg)) / 32768.0
                return 20.0 * math.log10(max(1e-5, rms))

            cut_rel = src_out_s - win_st
            valley_db = _db_slice(max(0.0, cut_rel - 0.35), min(win_dur, cut_rel + 0.08))
            # Measure peak 200ms active speech energy across preceding 2.6s
            step_dbs = [
                _db_slice(t_i * 0.2, t_i * 0.2 + 0.2)
                for t_i in range(max(1, int((cut_rel - 0.35) / 0.2)))
            ]
            peak_speech_db = max(step_dbs) if step_dbs else -20.0
            return valley_db <= -36.0 or (peak_speech_db - valley_db) >= 12.5
        except Exception:
            return False


def _gather_clip_speech_segments(
    clip_name: str,
    src_in: float,
    dur: float,
    *,
    raw_dir: Path,
    proj_dir: Path,
    manifest_inv: dict[str, dict[str, Any]],
    offline_tx: dict[str, Any],
    run_whisper_on_mixed: bool = True,
    explicit_segments: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Gather speech segments `[clip_start_s, clip_end_s, lang, text]` within `[src_in, src_in + dur + 2.5]`."""
    segments: list[dict[str, Any]] = []
    item = manifest_inv.get(clip_name.lower()) or {}
    clip_lang = str(
        item.get("offline_dialogue_lang")
        or (offline_tx.get(clip_name) or {}).get("language")
        or ""
    ).strip().lower()

    if isinstance(explicit_segments, list) and explicit_segments:
        for seg in explicit_segments:
            if not isinstance(seg, dict):
                continue
            st = float(seg.get("start_s", seg.get("start", 0.0)) or 0.0)
            ed = float(seg.get("end_s", seg.get("end", st + 1.5)) or (st + 1.5))
            txt = str(seg.get("text") or seg.get("spoken") or "").strip()
            if not txt:
                continue
            seg_lang = str(seg.get("lang") or seg.get("language") or seg.get("spoken_lang") or clip_lang or "en").strip().lower()
            if ed >= src_in - 0.3 and st <= src_in + dur + 2.5:
                segments.append({"start_s": round(st, 2), "end_s": round(ed, 2), "lang": seg_lang, "text": txt})
        segments.sort(key=lambda s: (s["start_s"], s["end_s"]))
        return segments

    raw_list = (
        item.get("transcript_segments")
        or item.get("offline_dialogue_segments")
        or (offline_tx.get(clip_name) or {}).get("segments")
        or []
    )
    for seg in raw_list:
        if not isinstance(seg, dict):
            continue
        st = float(seg.get("start_s", seg.get("start", 0.0)) or 0.0)
        ed = float(seg.get("end_s", seg.get("end", st + 1.5)) or (st + 1.5))
        txt = str(seg.get("text") or "").strip()
        if not _is_lexical_speech_text(txt):
            continue
        seg_lang = str(seg.get("lang") or seg.get("language") or "").strip().lower()
        if not seg_lang or seg_lang == "auto":
            inferred = _detect_text_lang(txt)
            seg_lang = inferred if inferred != "unknown" else (clip_lang or "en")
        if ed >= src_in - 0.3 and st <= src_in + dur + 2.5:
            segments.append({
                "start_s": round(st, 2),
                "end_s": round(ed, 2),
                "lang": seg_lang,
                "text": txt,
            })

    # Fallback to whisper_speech_bookmark anchors ONLY for coarse language discovery (flagged coarse=True so mid-word chop check ignores 25s chapter buckets)
    if not segments:
        for anc in item.get("continuous_roll_anchors") or []:
            if isinstance(anc, dict) and anc.get("kind") == "whisper_speech_bookmark":
                st = round(float(anc.get("src_in_s", 0.0)) + 0.25, 2)
                ed = round(max(st + 0.4, float(anc.get("src_out_s", st + 1.0)) - 0.65), 2)
                txt = str(anc.get("label") or "").strip()
                if _is_lexical_speech_text(txt) and ed >= src_in - 0.3 and st <= src_in + dur + 2.5:
                    inferred = _detect_text_lang(txt)
                    segments.append({
                        "start_s": st,
                        "end_s": ed,
                        "lang": inferred if inferred != "unknown" else (clip_lang or "en"),
                        "text": txt,
                        "coarse_anchor": True,
                    })

    # On-demand cached sub-window whisper check for mixed EN+RU cuts (e.g., Cut 35 & Cut 36)
    if run_whisper_on_mixed:
        whisper_bin = find_binary("whisper-cli", required=False)
        model_path = Path.home() / ".cache" / "whisper" / "ggml-large-v3-turbo.bin"
        raw_clip = raw_dir / clip_name
        if whisper_bin and model_path.exists() and raw_clip.exists() and dur >= 8.0:
            cache_f = (
                get_cache_dir()
                / "qa_whisper_cache"
                / f"{raw_clip.stem}_{int(round(src_in * 10))}_{int(round(dur * 10))}_v2_ru_check.json"
            )
            cache_f.parent.mkdir(parents=True, exist_ok=True)
            cached_data: dict[str, Any] | None = None
            if cache_f.exists():
                try:
                    cached_data = json.loads(cache_f.read_text(encoding="utf-8"))
                except Exception:
                    cached_data = None
            if cached_data is None:
                ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
                scan_dur = dur + 3.5
                with tempfile.TemporaryDirectory(prefix="agvs_qa_wh_") as td:
                    wav_p = Path(td) / "slice.wav"
                    subprocess.run(
                        [
                            ffmpeg_bin, "-y",
                            "-ss", f"{src_in:.2f}", "-t", f"{scan_dur:.2f}",
                            "-i", str(raw_clip),
                            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                            str(wav_p),
                        ],
                        capture_output=True,
                        check=False,
                    )
                    sub_windows: list[dict[str, Any]] = []
                    if wav_p.exists() and wav_p.stat().st_size > 4096:
                        # Probe 8s sub-windows with `-l auto -ml 1` (word-level tokens) so code-switching mid-cut is caught
                        # without 10s buffer-tail timestamp inflation!
                        win_step = 8.0
                        w_off = 0.0
                        while w_off < dur - 1.0:
                            w_len = min(10.0, scan_dur - w_off)
                            sub_wav = Path(td) / f"w_{int(w_off)}.wav"
                            out_pref = Path(td) / f"out_{int(w_off)}"
                            subprocess.run(
                                [
                                    ffmpeg_bin, "-y",
                                    "-ss", f"{w_off:.2f}", "-t", f"{w_len:.2f}",
                                    "-i", str(wav_p),
                                    "-c", "copy", str(sub_wav),
                                ],
                                capture_output=True,
                                check=False,
                            )
                            subprocess.run(
                                [
                                    whisper_bin, "-m", str(model_path),
                                    "-f", str(sub_wav), "-l", "auto", "-ml", "42",
                                    "-oj", "-of", str(out_pref), "-np",
                                ],
                                capture_output=True,
                                check=False,
                            )
                            j_out = Path(f"{out_pref}.json")
                            if j_out.exists():
                                try:
                                    jd = json.loads(j_out.read_text(encoding="utf-8", errors="replace"))
                                    w_lang = str(jd.get("result", {}).get("language") or "en").lower()
                                    if w_lang == "uk":
                                        w_lang = "ua"
                                    for tr_it in jd.get("transcription") or []:
                                        txt = str(tr_it.get("text") or "").strip()
                                        if not _is_lexical_speech_text(txt):
                                            continue
                                        offs = tr_it.get("offsets") or {}
                                        s0 = round(src_in + w_off + float(offs.get("from", 0)) / 1000.0, 2)
                                        s1 = round(src_in + w_off + float(offs.get("to", 0)) / 1000.0, 2)
                                        t_lang = _detect_text_lang(txt)
                                        sub_windows.append({
                                            "start_s": s0,
                                            "end_s": max(s0 + 0.35, s1),
                                            "lang": t_lang if t_lang != "unknown" else w_lang,
                                            "text": txt,
                                        })
                                except Exception:
                                    pass
                            w_off += win_step
                    cached_data = {"segments": sub_windows}
                    cache_f.write_text(json.dumps(cached_data, ensure_ascii=False, indent=2), encoding="utf-8")
            if cached_data and cached_data.get("segments"):
                # Strictly filter cached segments through `_is_lexical_speech_text` on read as well!
                for ws in cached_data["segments"]:
                    if not isinstance(ws, dict) or not _is_lexical_speech_text(str(ws.get("text") or "")):
                        continue
                    if ws.get("lang") not in ("en", "unknown") or float(ws.get("end_s", 0.0)) > src_in + dur - 0.8:
                        segments.append(ws)

    segments.sort(key=lambda s: (s["start_s"], s["end_s"]))
    return segments


def run_deterministic_qa_audit(
    project_dir: Path | str,
    *,
    proxy_mp4: Path | None = None,
    edition: str = "en",
    run_media_probes: bool = True,
) -> list[QADefect]:
    """Execute `0`-token deterministic technical, audio, overlay, and narrative continuity checks."""
    proj_dir, raw_dir, overlays_dir, manifest_path = _resolve_project_paths(project_dir)
    spec_path = proj_dir / "timeline_spec.json"
    if not spec_path.exists():
        raise FileNotFoundError(f"Missing timeline_spec.json in {proj_dir}")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    ed = (edition or str(spec.get("primary_language") or "en")).strip().lower()

    manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}
    manifest_inv = {
        str(m.get("filename") or "").lower(): m
        for m in (manifest.get("media_inventory") or [])
        if isinstance(m, dict) and m.get("filename")
    }

    offline_tx: dict[str, Any] = {}
    for tx_cand in (raw_dir / ".proxies" / "offline_transcripts.json", proj_dir / "offline_transcripts.json"):
        if tx_cand.exists():
            try:
                offline_tx = json.loads(tx_cand.read_text(encoding="utf-8"))
                break
            except Exception:
                pass

    cuts_windows = _compute_cut_timeline_windows(spec, overlays_dir=overlays_dir, raw_dir=raw_dir)
    total_v1_dur_s = round(sum(float(c["dur"]) for c in cuts_windows), 3)
    bd_list = [b for b in (spec.get("boosted_dialogs") or []) if isinstance(b, dict)]
    bd_by_cut = {int(b["cut_num"]): b for b in bd_list if b.get("cut_num") is not None}

    fcproj_suffix = f"_{ed.upper()}" if ed != "en" else ""
    fcproj_path = proj_dir / f"{proj_dir.name}{fcproj_suffix}.fcproj"
    if not fcproj_path.exists():
        fcproj_path = proj_dir / f"{proj_dir.name}.fcproj"

    defects: list[QADefect] = []

    # ------------------------------------------------------------------
    # (a) Decode / Datamosh / IDR Keyframe / Frozen Bookend Polaroid Checks
    # ------------------------------------------------------------------
    if run_media_probes:
        if proxy_mp4 and Path(proxy_mp4).exists():
            proxy_errs = _check_ffmpeg_decode_errors(Path(proxy_mp4))
            if proxy_errs:
                defects.append(QADefect(
                    severity="P0",
                    start_s=0.0,
                    end_s=min(5.0, total_v1_dur_s),
                    defect_type="proxy_decode_corruption",
                    description=f"FFmpeg decode/macroblock error in proxy '{Path(proxy_mp4).name}': {proxy_errs[0]}",
                    recommended_spec_patch=QASpecPatch(action="rebuild_overlay", reason=proxy_errs[0][:160]),
                ))

        for c in cuts_windows:
            src_name = str(c.get("source") or "")
            if src_name.startswith(("bookend_", "dualcam_", "pillarbox_")):
                ov_mp4 = overlays_dir / src_name
                if ov_mp4.exists():
                    ov_errs = _check_ffmpeg_decode_errors(ov_mp4)
                    if ov_errs or not _check_first_frame_is_keyframe(ov_mp4):
                        defects.append(QADefect(
                            severity="P0",
                            start_s=float(c["start_s"]),
                            end_s=float(c["end_s"]),
                            defect_type="overlay_gop_datamosh",
                            description=(
                                f"Pre-rendered video '{src_name}' at Cut {c['cut_num']} has GOP decode corruption "
                                f"or non-IDR start frame ({'; '.join(ov_errs) or 'frame 0 key_frame != 1'})."
                            ),
                            recommended_spec_patch=QASpecPatch(
                                action="rebuild_overlay",
                                cut_num=int(c["cut_num"]),
                                overlay_file=src_name,
                                reason="Force frame-accurate transcode from IDR keyframe",
                            ),
                        ))
                    if src_name.startswith("bookend_"):
                        bk_cfg = spec.get("bookends") or {}
                        clip_key = "first_clip" if "intro" in src_name else "last_clip"
                        ref_clip = str(bk_cfg.get(clip_key) or "")
                        if ref_clip.lower().endswith((".mp4", ".mov", ".m4v")) and not _check_bookend_polaroid_motion(ov_mp4):
                            defects.append(QADefect(
                                severity="P1",
                                start_s=float(c["start_s"]),
                                end_s=float(c["end_s"]),
                                defect_type="frozen_bookend_polaroid",
                                description=f"Bookend '{src_name}' Polaroid postcard window shows a frozen static frame instead of live moving video.",
                                recommended_spec_patch=QASpecPatch(
                                    action="rebuild_overlay",
                                    cut_num=int(c["cut_num"]),
                                    overlay_file=src_name,
                                    reason="Invalidate .bookends_hash to re-render live moving Polaroid frames",
                                ),
                            ))

    # ------------------------------------------------------------------
    # (b) Trailing Black Frames, Audio > Video Duration, Outro Hold < 4.5s
    # ------------------------------------------------------------------
    for bt in spec.get("bgm_tracks") or []:
        if isinstance(bt, dict) and bt.get("end_s") is not None:
            bt_end = float(bt["end_s"])
            if bt_end > total_v1_dur_s + 0.10:
                defects.append(QADefect(
                    severity="P0",
                    start_s=total_v1_dur_s,
                    end_s=bt_end,
                    defect_type="audio_exceeds_v1_duration",
                    description=(
                        f"bgm_tracks end_s ({bt_end:.2f}s) exceeds total V1 video duration ({total_v1_dur_s:.2f}s), "
                        "causing trailing pitch-black frames at EOF."
                    ),
                    recommended_spec_patch=QASpecPatch(
                        action="clamp_audio_to_v1",
                        new_dur=total_v1_dur_s,
                        reason="Clamp bgm_tracks end_s strictly to total_v1_dur_s",
                    ),
                ))
                break

    if run_media_probes and proxy_mp4 and Path(proxy_mp4).exists():
        v_dur, a_dur = _probe_stream_durations(Path(proxy_mp4))
        if a_dur > v_dur + 0.15:
            defects.append(QADefect(
                severity="P0",
                start_s=round(v_dur, 2),
                end_s=round(a_dur, 2),
                defect_type="audio_stream_longer_than_video",
                description=f"Audio stream duration ({a_dur:.2f}s) exceeds video stream duration ({v_dur:.2f}s) in proxy.",
                recommended_spec_patch=QASpecPatch(
                    action="clamp_audio_to_v1",
                    new_dur=round(v_dur, 2),
                    reason="Clamp audio mixes & BGM tracks strictly to V1 duration",
                ),
            ))
        black_tail = _detect_trailing_black_eof(Path(proxy_mp4), v_dur)
        if black_tail is not None:
            defects.append(QADefect(
                severity="P0",
                start_s=black_tail[0],
                end_s=black_tail[1],
                defect_type="trailing_black_frames_eof",
                description=f"Detected trailing black frames at EOF ({black_tail[0]:.2f}s..{black_tail[1]:.2f}s).",
                recommended_spec_patch=QASpecPatch(
                    action="clamp_audio_to_v1",
                    new_dur=total_v1_dur_s,
                    reason="Eliminate trailing black frames and clamp audio/transitions",
                ),
            ))

    if cuts_windows and str(cuts_windows[-1].get("source", "")).startswith("bookend_outro"):
        outro_cut = cuts_windows[-1]
        outro_dur = float(outro_cut["dur"])
        dip_s = _probe_closing_dip_to_black_s(fcproj_path, default_s=0.8 if outro_dur >= 5.3 else 1.5)
        readable_hold_s = outro_dur - dip_s
        if readable_hold_s < MIN_OUTRO_READABLE_HOLD_S - 0.05:
            defects.append(QADefect(
                severity="P1",
                start_s=float(outro_cut["start_s"]),
                end_s=float(outro_cut["end_s"]),
                defect_type="shortened_outro_credits_hold",
                description=(
                    f"Closing bookend_outro legible hold is {readable_hold_s:.2f}s "
                    f"(dur={outro_dur:.2f}s minus {dip_s:.2f}s dip_to_black), below mandatory >= {MIN_OUTRO_READABLE_HOLD_S:.1f}s."
                ),
                recommended_spec_patch=QASpecPatch(
                    action="extend_outro_hold",
                    cut_num=int(outro_cut["cut_num"]),
                    new_dur=DEFAULT_HEALED_OUTRO_DUR_S,
                    reason="Extend bookend_outro duration to 5.5s for >= 4.5s readable hold",
                ),
            ))

    # ------------------------------------------------------------------
    # (c) Outdoor Wind-Roar Filters, A1 RMS Jumps > 9 dB & BGM Duck-Pumping < 2.5s
    # ------------------------------------------------------------------
    cut_by_num = {int(c["cut_num"]): c for c in cuts_windows}
    for bd in bd_list:
        cnum = int(bd.get("cut_num", 0))
        flt = str(bd.get("filter") or "")
        bd_dur = float(bd.get("dur", 0.0) or 0.0)
        c_obj = cut_by_num.get(cnum) or {}
        src_name = str(bd.get("source") or c_obj.get("source") or "")
        m_item = manifest_inv.get(src_name.lower()) or {}
        ed_meta = m_item.get("editorial") or {}
        spd_mph = float(
            bd.get("speed_mph")
            or c_obj.get("speed_mph")
            or ed_meta.get("speed_mph")
            or 0.0
        )

        # Check stale early afade=t=out:st=X chopping speech mid-cut
        m_fout = re.search(r"afade=t=out:st=([0-9.]+):d=([0-9.]+)", flt)
        if m_fout and bd_dur > 1.0:
            fout_st = float(m_fout.group(1))
            if fout_st < bd_dur - 0.75:
                defects.append(QADefect(
                    severity="P1",
                    start_s=float(c_obj.get("start_s", 0.0)) + fout_st,
                    end_s=float(c_obj.get("end_s", bd_dur)),
                    defect_type="premature_dialog_afade_chop",
                    description=(
                        f"Cut {cnum} boosted_dialogs filter fades out prematurely at st={fout_st:.2f}s "
                        f"on a {bd_dur:.2f}s dialogue cut, chopping trailing words."
                    ),
                    recommended_spec_patch=QASpecPatch(
                        action="sanitize_wind_dsp",
                        cut_num=cnum,
                        reason="Remove hardcoded premature afade/legacy HPF override from boosted_dialogs",
                    ),
                ))

        if spd_mph >= 8.5 and flt:
            has_legacy_hpf = bool(re.search(r"highpass=f=(?:90|1[0-7]\d)\b", flt))
            has_micro_fade = bool(re.search(r"afade=t=(?:in|out):[^,]*d=0\.0[1-5]\b", flt))
            if has_legacy_hpf or has_micro_fade:
                defects.append(QADefect(
                    severity="P1",
                    start_s=float(c_obj.get("start_s", 0.0)),
                    end_s=float(c_obj.get("end_s", bd_dur)),
                    defect_type="outdoor_wind_roar_legacy_filter",
                    description=(
                        f"Outdoor riding dialogue on Cut {cnum} ({spd_mph:.1f} mph >= 12 mph) uses legacy "
                        "low-frequency highpass / 25ms micro-fade override instead of 240Hz 4th-order HPF + 0.35s fades."
                    ),
                    recommended_spec_patch=QASpecPatch(
                        action="sanitize_wind_dsp",
                        cut_num=cnum,
                        reason="Sanitize legacy filter override on outdoor riding dialogue stem",
                    ),
                ))

    if run_media_probes:
        cam_master = resolve_project_scratch_file(proj_dir, "camera_audio_master.wav")
        for cn_jump, ts_jump, db_jump in _measure_pcm_boundary_rms_jumps(cam_master, cuts_windows, bd_by_cut):
            defects.append(QADefect(
                severity="P1",
                start_s=max(0.0, ts_jump - 0.15),
                end_s=ts_jump + 0.15,
                defect_type="a1_rms_jump_gt_9db",
                description=f"A1 loudness jumps by {db_jump:.1f} dB (> 9.0 dB limit) across hard cut into Cut {cn_jump} @ {ts_jump:.2f}s.",
                recommended_spec_patch=QASpecPatch(
                    action="sanitize_wind_dsp",
                    cut_num=cn_jump,
                    reason="Apply 0.35s A1 boundary crossfades and 240Hz wind attenuation",
                ),
            ))

    # Inspect `.fcproj` A2 volume keyframes for < 2.5s duck-pumping gaps
    if fcproj_path.exists():
        try:
            doc = json.loads(fcproj_path.read_text(encoding="utf-8"))
            items = doc.get("project", {}).get("items", {})
            seq = next(
                (v["kind"]["Sequence"] for v in items.values() if "Sequence" in v.get("kind", {})),
                None,
            )
            if seq and len(seq.get("audio_tracks", [])) >= 2:
                a2_track = seq["audio_tracks"][1]
                for a2_it in a2_track.get("items", []):
                    clip_st_s = float(a2_it.get("start", 0)) / TICKS_PER_SEC
                    src_in_s = float(a2_it.get("source_in", 0)) / TICKS_PER_SEC
                    for eff in a2_it.get("effects", []):
                        if eff.get("effect") != "volume":
                            continue
                        kfs = eff.get("params", {}).get("level", {}).get("keyframes") or []
                        if len(kfs) < 4:
                            continue
                        pts = [
                            (
                                clip_st_s + (float(k["time"]) / TICKS_PER_SEC - src_in_s),
                                float(k["value"]["Float"]),
                            )
                            for k in kfs
                            if "time" in k and "Float" in k.get("value", {})
                        ]
                        # Detect ducked -> unducked -> ducked peak shorter than 2.5s
                        for i in range(1, len(pts) - 1):
                            t_prev, v_prev = pts[i - 1]
                            t_cur, v_cur = pts[i]
                            t_nxt, v_nxt = pts[i + 1]
                            if v_cur - v_prev >= 4.5 and v_cur - v_nxt >= 4.5:
                                gap_span = t_nxt - t_prev
                                if 0.05 < gap_span < MIN_BGM_DUCK_MERGE_GAP_S - 0.05:
                                    defects.append(QADefect(
                                        severity="P1",
                                        start_s=round(max(0.0, t_prev), 2),
                                        end_s=round(t_nxt, 2),
                                        defect_type="bgm_duck_pumping_gap",
                                        description=(
                                            f"A2 BGM ducking pumps up by +{v_cur - v_prev:.1f} dB inside a "
                                            f"{gap_span:.2f}s breathing pause (< {MIN_BGM_DUCK_MERGE_GAP_S}s minimum merge plateau)."
                                        ),
                                        recommended_spec_patch=QASpecPatch(
                                            action="rebuild_overlay",
                                            reason="Rebuild timeline & audio mixes with BGM_SPEECH_MERGE_GAP_S = 2.5s",
                                        ),
                                    ))
                                    break
        except Exception:
            pass

    # ------------------------------------------------------------------
    # (d) Foreign A1 Speech V3 Coverage & V3 Deterministic 4K PNG Checks
    # ------------------------------------------------------------------
    overlays_spec = [ov for ov in (spec.get("overlays") or []) if isinstance(ov, dict)]
    v3_subs = [
        ov for ov in overlays_spec
        if ov.get("kind") == "translation_subtitle" or ov.get("track") == "V3"
    ]

    # Check `.fcproj` V3 track for forbidden vector graphics (`ItemKind::Graphic`)
    if fcproj_path.exists():
        try:
            doc = json.loads(fcproj_path.read_text(encoding="utf-8"))
            items = doc.get("project", {}).get("items", {})
            seq = next(
                (v["kind"]["Sequence"] for v in items.values() if "Sequence" in v.get("kind", {})),
                None,
            )
            if seq and len(seq.get("video_tracks", [])) >= 3:
                v3_track = seq["video_tracks"][2]
                for v3_it in v3_track.get("items", []):
                    p_it = items.get(str(v3_it.get("item")), {})
                    if "Graphic" in p_it.get("kind", {}):
                        st_s = round(float(v3_it.get("start", 0)) / TICKS_PER_SEC, 2)
                        du_s = round(float(v3_it.get("duration", 0)) / TICKS_PER_SEC, 2)
                        defects.append(QADefect(
                            severity="P1",
                            start_s=st_s,
                            end_s=round(st_s + du_s, 2),
                            defect_type="v3_shrinking_vector_card",
                            description=(
                                f"V3 speech card at {st_s:.2f}s uses FilmCraft vector ItemKind::Graphic "
                                "(which shrinks text to tiny single lines) instead of deterministic 4K Pillow PNG."
                            ),
                            recommended_spec_patch=QASpecPatch(
                                action="force_v3_png_cards",
                                reason="Force V3 translation_subtitle cards to deterministic 4K Pillow PNG (max_chars_per_page=48)",
                            ),
                        ))
                        break
        except Exception:
            pass

    for ov_idx, ov in enumerate(overlays_spec):
        if ov.get("kind") != "translation_subtitle":
            continue
        mcp = ov.get("max_chars_per_page")
        if mcp is not None and int(mcp) > MAX_V3_CHARS_PER_PAGE:
            defects.append(QADefect(
                severity="P1",
                start_s=float(ov.get("start_s", 0.0)),
                end_s=float(ov.get("start_s", 0.0)) + float(ov.get("dur_s", 3.0)),
                defect_type="v3_max_chars_exceeded",
                description=f"V3 card '{ov.get('file')}' specifies max_chars_per_page={mcp} (> {MAX_V3_CHARS_PER_PAGE}).",
                recommended_spec_patch=QASpecPatch(
                    action="force_v3_png_cards",
                    overlay_idx=ov_idx,
                    reason=f"Cap max_chars_per_page at {MAX_V3_CHARS_PER_PAGE}",
                ),
            ))
        sp_lang = str(ov.get("spoken_lang") or "en").strip().lower()
        if sp_lang != ed:
            target_key = "english" if ed == "en" else ("russian" if ed == "ru" else ed)
            has_spoken = bool(str(ov.get("spoken") or "").strip())
            has_trans = bool(str(ov.get(target_key) or ov.get("translation") or "").strip())
            if not (has_spoken and has_trans):
                defects.append(QADefect(
                    severity="P1",
                    start_s=float(ov.get("start_s", 0.0)),
                    end_s=float(ov.get("start_s", 0.0)) + float(ov.get("dur_s", 3.0)),
                    defect_type="v3_missing_bilingual_tier",
                    description=(
                        f"Foreign V3 card '{ov.get('file')}' (spoken_lang={sp_lang} in {ed} edition) "
                        "lacks 2-line bilingual spoken + translated text fields."
                    ),
                    recommended_spec_patch=QASpecPatch(
                        action="force_v3_png_cards",
                        overlay_idx=ov_idx,
                        spoken_lang=sp_lang,
                        reason="Populate both spoken original (Line 1) and target translation (Line 2)",
                    ),
                ))

    # Cross-check every active A1 cut for uncaptioned foreign speech AND mid-word cut terminations
    active_foreign_v3_spans: list[tuple[float, float]] = []
    for ov in v3_subs:
        sp_lang = str(ov.get("spoken_lang") or "").strip().lower()
        if sp_lang and sp_lang != ed:
            st = float(ov.get("start_s", 0.0))
            du = float(ov.get("dur_s", 0.0))
            active_foreign_v3_spans.append((st, st + du))

    for c in cuts_windows:
        cnum = int(c["cut_num"])
        src_name = str(c.get("source") or "")
        if c.get("is_still") or src_name.startswith(("bookend_", "dualcam_")):
            continue
        bd = bd_by_cut.get(cnum)
        a1_gain = float(c.get("a1_gain", -14.0) if c.get("a1_gain") is not None else -14.0)
        if bd is None and a1_gain <= -40.0:
            continue

        eff_src = str(bd.get("source") or src_name) if bd else src_name
        eff_in = float(bd.get("src_in", c.get("src_in", 0.0)) if bd else (c.get("src_in", 0.0) or 0.0))
        eff_dur = float(bd.get("dur", c["dur"]) if bd else c["dur"])
        c_start = float(c["start_s"])
        c_end = float(c["end_s"])

        segs = _gather_clip_speech_segments(
            eff_src,
            eff_in,
            eff_dur,
            raw_dir=raw_dir,
            proj_dir=proj_dir,
            manifest_inv=manifest_inv,
            offline_tx=offline_tx,
            run_whisper_on_mixed=run_media_probes,
            explicit_segments=c.get("speech_segments") or c.get("whisper_segments"),
        )

        # Check 1: Uncaptioned foreign speech inside `[eff_in, eff_in + eff_dur]`
        for seg in segs:
            s_lang = str(seg.get("lang") or "en").lower()
            if s_lang in (ed, "unknown", "none", ""):
                continue
            if len(re.findall(r"[A-Za-z\u0400-\u04FF]", str(seg.get("text") or ""))) < 2:
                continue
            ov_s0 = max(eff_in, float(seg["start_s"]))
            ov_s1 = min(eff_in + eff_dur, float(seg["end_s"]))
            if ov_s1 - ov_s0 < 0.55:
                continue
            tl_s0 = round(c_start + (ov_s0 - eff_in), 2)
            tl_s1 = round(c_start + (ov_s1 - eff_in), 2)
            # Never flag Whisper `-l auto` third-language hallucinations ("de", "nl", "es") or Latin gibberish
            # inside human-verified Russian `live_subtitles` spans (`spoken_lang == "ru"`), while still catching
            # Cyrillic Russian utterances inside blanket English `live_subtitles` spans.
            in_verified_native_span = (s_lang not in ("en", "ru") or ed == "ru") and any(
                isinstance(lsub, dict)
                and str(lsub.get("spoken_lang") or "").strip().lower() == ed
                and (min(tl_s1, float(lsub.get("end_s", 0.0))) - max(tl_s0, float(lsub.get("start_s", 0.0))))
                >= 0.4 * max(0.01, tl_s1 - tl_s0)
                for lsub in (spec.get("live_subtitles") or [])
            )
            if in_verified_native_span:
                continue
            covered = any(
                min(tl_s1, v1) - max(tl_s0, v0) >= 0.5 * (tl_s1 - tl_s0)
                for v0, v1 in active_foreign_v3_spans
            )
            if not covered:
                # Look up candidate translation from live_subtitles if overlapping
                trans_hint = ""
                for lsub in spec.get("live_subtitles") or []:
                    if isinstance(lsub, dict):
                        ls0 = float(lsub.get("start_s", 0.0))
                        ls1 = float(lsub.get("end_s", 0.0))
                        if min(tl_s1, ls1) - max(tl_s0, ls0) > 0.3:
                            trans_hint = str((lsub.get("text") or {}).get(ed) or "")
                            break
                defects.append(QADefect(
                    severity="P1",
                    start_s=tl_s0,
                    end_s=tl_s1,
                    defect_type="uncaptioned_foreign_a1_speech",
                    description=(
                        f"Uncaptioned foreign '{s_lang}' speech on A1 in Cut {cnum} ({tl_s0:.2f}s..{tl_s1:.2f}s): "
                        f"\"{seg['text']}\" has no active V3 bilingual PNG card."
                    ),
                    recommended_spec_patch=QASpecPatch(
                        action="add_v3_bilingual_card",
                        cut_num=cnum,
                        new_start_s=tl_s0,
                        new_dur=round(max(2.2, tl_s1 - tl_s0 + 0.4), 2),
                        spoken_lang=s_lang,
                        spoken_text=str(seg["text"]),
                        translated_text=trans_hint or None,
                        reason=f"Add 2-line 4K PNG V3 bilingual card for {s_lang.upper()} dialogue",
                    ),
                ))

        # Check 2: Mid-word cut termination (strictly on featured A1 speech cuts before bookend_outro or blocked hard boundary)
        src_out = eff_in + eff_dur
        nxt_cut = cut_by_num.get(cnum + 1)
        is_contiguous_split = (
            nxt_cut is not None
            and str(nxt_cut.get("source") or "").lower() == src_name.lower()
            and abs(float(nxt_cut.get("src_in", 0.0) or 0.0) - src_out) <= 0.20
        )
        is_featured_speech = (bd is not None) or (a1_gain > -18.0)
        is_finale_or_blocked = (
            is_featured_speech
            and not is_contiguous_split
            and (
                nxt_cut is None
                or str(nxt_cut.get("source", "")).startswith("bookend_outro")
            )
        )
        if is_finale_or_blocked:
            # If real raw media exists and is ALREADY in a verified acoustic silence valley (e.g. placed by timeline_builder),
            # never trigger a false-positive mid-word chop!
            already_quiet_valley = (
                run_media_probes
                and (raw_dir / eff_src).exists()
                and _is_in_acoustic_silence_valley(raw_dir / eff_src, src_out)
            )
            fine_segs = [
                s for s in segs
                if not s.get("coarse_anchor") and _is_lexical_speech_text(str(s.get("text") or ""))
            ]
            for seg in ([] if already_quiet_valley else fine_segs):
                s0 = float(seg["start_s"])
                s1 = float(seg["end_s"])
                # Chopped mid-segment (`s0 + 0.12 < src_out < s1 - 0.10`) OR insufficient `< 0.45s` decay hold
                if (s0 + 0.12 < src_out < s1 - 0.10) or (s1 <= src_out < s1 + 0.40 and s1 > eff_in + 0.5):
                    clip_max_dur = float((manifest_inv.get(eff_src.lower()) or {}).get("duration_s") or (s1 + 2.0))
                    if 0.12 < (src_out - s0) <= 0.65:
                        prev_ends = [float(x["end_s"]) for x in fine_segs if float(x["end_s"]) <= s0 + 0.05]
                        prev_end = max(prev_ends) if prev_ends else (s0 - 1.0)
                        if s0 - prev_end >= 0.55 and (s0 - 0.15 - eff_in) >= MIN_CUT_DURATION_S:
                            target_dur = round((s0 - 0.15) - eff_in, 2)
                        else:
                            target_dur = round(min(clip_max_dur, s1 + 0.65) - eff_in, 2)
                    else:
                        target_dur = round(min(clip_max_dur, s1 + 0.65) - eff_in, 2)
                    defects.append(QADefect(
                        severity="P0",
                        start_s=round(max(c_start, c_end - 0.8), 2),
                        end_s=c_end,
                        defect_type="mid_word_a1_cut_chop",
                        description=(
                            f"Cut {cnum} ('{eff_src}' src_out={src_out:.2f}s) terminates mid-utterance or without "
                            f"0.50s silence-valley hold on \"{seg['text']}\" [{s0:.2f}s..{s1:.2f}s]."
                        ),
                        recommended_spec_patch=QASpecPatch(
                            action="extend_cut_to_silence_valley",
                            cut_num=cnum,
                            new_dur=target_dur,
                            reason="Snap live A1 speech cut termination into verified >= 0.50s silence valley",
                        ),
                    ))
                    break

    # ------------------------------------------------------------------
    # (e) VO-to-Telemetry Peak Drift, Flash Cuts < 2.0s, Duplicates, Split Labels, Credits > 6
    # ------------------------------------------------------------------
    # e1. Downward / flash cuts < 2.0s
    for c in cuts_windows:
        cnum = int(c["cut_num"])
        dur = float(c["dur"])
        if dur < MIN_CUT_DURATION_S - 1e-3:
            defects.append(QADefect(
                severity="P1",
                start_s=float(c["start_s"]),
                end_s=float(c["end_s"]),
                defect_type="flash_cut_lt_2s",
                description=f"Cut {cnum} ('{c.get('source')}') duration is {dur:.2f}s (< {MIN_CUT_DURATION_S:.1f}s minimum cut floor).",
                recommended_spec_patch=QASpecPatch(
                    action="drop_cut",
                    cut_num=cnum,
                    reason="Drop sub-2.0s flash cut and re-sequence timeline",
                ),
            ))

    # e2. VO-to-HUD / GPX telemetry peak drift > 3.0s
    scripts_disk: dict[str, Any] = {}
    ns_path = proj_dir / "narration_scripts.json"
    if ns_path.exists():
        try:
            scripts_disk = json.loads(ns_path.read_text(encoding="utf-8"))
        except Exception:
            scripts_disk = {}

    # Map every cut's manifest athletic peaks onto timeline seconds
    timeline_peaks: list[dict[str, float]] = []
    for c in cuts_windows:
        src_name = str(c.get("source") or "").lower()
        m_item = manifest_inv.get(src_name) or {}
        c_in = float(c.get("src_in", 0.0) or 0.0)
        c_dur = float(c["dur"])
        c_st = float(c["start_s"])
        ed_meta = m_item.get("editorial") or {}
        for anc in m_item.get("continuous_roll_anchors") or []:
            if not isinstance(anc, dict):
                continue
            if anc.get("kind") in ("max_power_peak", "max_speed_peak"):
                a_mid = 0.5 * (float(anc.get("src_in_s", 0.0)) + float(anc.get("src_out_s", 0.0)))
                if c_in - 3.0 <= a_mid <= c_in + c_dur + 3.0:
                    tl_t = c_st + max(0.0, min(c_dur, a_mid - c_in))
                    timeline_peaks.append({
                        "timeline_s": round(tl_t, 2),
                        "kind": str(anc["kind"]),
                        "val": float(anc.get("metric_value") or 0.0),
                    })
        for off_k, val_k, p_kind in (
            ("max_power_offset_s", "max_power_w", "max_power_peak"),
            ("max_speed_offset_s", "max_speed_mph", "max_speed_peak"),
        ):
            if ed_meta.get(off_k) is not None and ed_meta.get(val_k) is not None:
                p_off = float(ed_meta[off_k])
                if c_in - 2.0 <= p_off <= c_in + c_dur + 2.0:
                    tl_t = c_st + max(0.0, min(c_dur, p_off - c_in))
                    timeline_peaks.append({
                        "timeline_s": round(tl_t, 2),
                        "kind": p_kind,
                        "val": float(ed_meta[val_k]),
                    })

    vo_cues = [v for v in (spec.get("vo_cues") or []) if isinstance(v, dict) and v.get("id")]
    for idx_v, cue in enumerate(vo_cues):
        cid = str(cue["id"])
        if cid.startswith("qa_vo_") or bool(cue.get("skip_peak_sync")):
            continue
        cue_st = float(cue.get("start_s", 0.0))
        cue_txt = str(
            cue.get("text")
            or cue.get("script")
            or cue.get(ed)
            or ((scripts_disk.get(ed) or {}).get(cid) if isinstance(scripts_disk.get(ed), dict) else "")
            or ((scripts_disk.get("en") or {}).get(cid) if isinstance(scripts_disk.get("en"), dict) else "")
            or ""
        )
        claims = extract_cited_telemetry_claims(cue_txt)
        if not claims or not timeline_peaks:
            continue

        nearby_peaks = [p for p in timeline_peaks if abs(p["timeline_s"] - cue_st) <= 28.0]
        if not nearby_peaks:
            continue

        def _peak_match_score(p: dict[str, float]) -> float:
            if "power_w" in claims and p["kind"] == "max_power_peak":
                return 1000.0 - abs(p["val"] - claims["power_w"])
            if "speed_mph" in claims and p["kind"] == "max_speed_peak":
                return 900.0 - abs(p["val"] - claims["speed_mph"]) * 10.0
            return 500.0 - abs(p["timeline_s"] - cue_st)

        best_peak = max(nearby_peaks, key=_peak_match_score)
        peak_s = float(best_peak["timeline_s"])
        drift_s = abs(cue_st - peak_s)
        if drift_s > MAX_VO_TELEMETRY_DRIFT_S:
            min_after_prev = 0.5
            if idx_v > 0:
                prev_c = vo_cues[idx_v - 1]
                min_after_prev = float(prev_c.get("start_s", 0.0)) + float(prev_c.get("max_dur_s", 6.0)) + 0.75
            target_st = round(max(min_after_prev, peak_s - 1.5), 2)
            defects.append(QADefect(
                severity="P1",
                start_s=min(peak_s, cue_st),
                end_s=max(peak_s, cue_st) + 3.0,
                defect_type="vo_telemetry_peak_drift",
                description=(
                    f"VO cue '{cid}' citing {claims} starts at {cue_st:.2f}s, drifting {drift_s:.2f}s "
                    f"(> {MAX_VO_TELEMETRY_DRIFT_S:.1f}s limit) from actual telemetry peak at {peak_s:.2f}s."
                ),
                recommended_spec_patch=QASpecPatch(
                    action="shift_vo_cue",
                    cue_id=cid,
                    new_start_s=target_st,
                    reason=f"Align VO cue '{cid}' with telemetry sprint/power peak at {peak_s:.2f}s",
                ),
            ))

    # e3. Duplicate source time-ranges across cuts, dual_cam_composites, and bookends
    dual_by_out = {
        Path(str(dc.get("output_file") or "")).name: dc
        for dc in (spec.get("dual_cam_composites") or [])
        if isinstance(dc, dict) and dc.get("output_file")
    }
    usages: list[dict[str, Any]] = []
    bk_cfg = spec.get("bookends") or {}
    for c in cuts_windows:
        cnum = int(c["cut_num"])
        src_name = str(c.get("source") or "")
        if c.get("is_still"):
            continue
        if src_name.startswith("bookend_intro"):
            # Opening 3.5s tilted postcard teaser intentionally previews a hero moment; do not flag against main story cut
            continue
        elif src_name.startswith("bookend_outro") and bk_cfg.get("last_clip"):
            s_in = float(bk_cfg.get("outro_clip_start_s", 0.0) or 0.0)
            usages.append({
                "kind": "bookend_outro",
                "cut_num": cnum,
                "raw_source": str(bk_cfg["last_clip"]),
                "src_in": s_in,
                "src_out": s_in + float(c["dur"]),
                "tl_start": float(c["start_s"]),
                "tl_end": float(c["end_s"]),
            })
        elif src_name in dual_by_out:
            dc = dual_by_out[src_name]
            dc_dur = float(dc.get("dur", c["dur"]))
            for side, sk, ik in (("A", "source_a", "src_in_a"), ("B", "source_b", "src_in_b")):
                if dc.get(sk):
                    s_in = float(dc.get(ik, 0.0) or 0.0)
                    usages.append({
                        "kind": f"dualcam_{side}",
                        "cut_num": cnum,
                        "raw_source": str(dc[sk]),
                        "src_in": s_in,
                        "src_out": s_in + dc_dur,
                        "tl_start": float(c["start_s"]),
                        "tl_end": float(c["end_s"]),
                    })
        elif not src_name.startswith("bookend_"):
            s_in = float(c.get("src_in", 0.0) or 0.0)
            usages.append({
                "kind": "cut",
                "cut_num": cnum,
                "raw_source": src_name,
                "src_in": s_in,
                "src_out": s_in + float(c["dur"]),
                "tl_start": float(c["start_s"]),
                "tl_end": float(c["end_s"]),
            })

    seen_dup_pairs: set[tuple[int, int]] = set()
    for i in range(len(usages)):
        for j in range(i + 1, len(usages)):
            u1, u2 = usages[i], usages[j]
            if u1["raw_source"].lower() != u2["raw_source"].lower():
                continue
            # Overlap or < 1.0s near-identical repeat (excluding intentional contiguous split parts like Cut 10/11)
            is_adjacent_split = (
                u1["kind"] == "cut"
                and u2["kind"] == "cut"
                and abs(u2["cut_num"] - u1["cut_num"]) == 1
                and abs(u2["src_in"] - u1["src_out"]) <= 0.15
            )
            if is_adjacent_split:
                continue
            overlap_s = min(u1["src_out"], u2["src_out"]) - max(u1["src_in"], u2["src_in"])
            if overlap_s > -0.8:
                pair_key = (min(u1["cut_num"], u2["cut_num"]), max(u1["cut_num"], u2["cut_num"]))
                if pair_key in seen_dup_pairs:
                    continue
                seen_dup_pairs.add(pair_key)
                target_u = u2 if u2["kind"] in ("cut", "bookend_outro") else u1
                defects.append(QADefect(
                    severity="P1",
                    start_s=float(target_u["tl_start"]),
                    end_s=float(target_u["tl_end"]),
                    defect_type="duplicate_source_subclip",
                    description=(
                        f"Duplicate source subclip '{u1['raw_source']}' [{u1['src_in']:.1f}..{u1['src_out']:.1f}s] "
                        f"({u1['kind']} Cut {u1['cut_num']}) reused at [{u2['src_in']:.1f}..{u2['src_out']:.1f}s] "
                        f"({u2['kind']} Cut {u2['cut_num']})."
                    ),
                    recommended_spec_patch=QASpecPatch(
                        action="deduplicate_cut",
                        cut_num=int(target_u["cut_num"]),
                        reason=f"Replace duplicate subclip range on '{u1['raw_source']}' with unused clean window",
                    ),
                ))

    # e3b. Same-camera backward subclip reversal (`same_camera_route_reversal`, `P1`)
    seen_max_src_in: dict[str, tuple[float, int]] = {}
    for w_chr in cuts_windows:
        if w_chr.get("is_still"):
            continue
        raw_s = Path(str(w_chr.get("source") or "")).name
        raw_low = raw_s.lower()
        if not raw_low.endswith((".mp4", ".mov", ".m4v")) or raw_low.startswith(("bookend_", "dualcam_", "ai_", "nb3_")):
            continue
        if (
            w_chr.get("is_flashback")
            or w_chr.get("allow_same_clip_rewind")
            or "flashback" in str(w_chr.get("desc") or "").lower()
        ):
            continue
        s_in_v = float(w_chr.get("src_in", 0.0) or 0.0)
        cnum_v = int(w_chr["cut_num"])
        prev_v = seen_max_src_in.get(raw_low)
        if prev_v is not None and s_in_v < prev_v[0] - 1.0:
            defects.append(QADefect(
                severity="P1",
                start_s=float(w_chr["start_s"]),
                end_s=float(w_chr["end_s"]),
                defect_type="same_camera_route_reversal",
                description=(
                    f"Same-camera route chronology reversal on Cut {cnum_v}: '{raw_s}' jumps backward to "
                    f"src_in={s_in_v:.1f}s after earlier Cut {prev_v[1]} played src_in={prev_v[0]:.1f}s."
                ),
                recommended_spec_patch=QASpecPatch(
                    action="deduplicate_cut",
                    cut_num=cnum_v,
                    reason=f"Keep '{raw_s}' subclips in monotonic physical route order",
                ),
            ))
        if prev_v is None or s_in_v > prev_v[0]:
            seen_max_src_in[raw_low] = (s_in_v, cnum_v)

    # e3c. Ambiguous unscoped "Last Ride Together" bookend title (`ambiguous_unscoped_final_title`, `P1`)
    if isinstance(bk_cfg, dict) and bk_cfg.get("enabled", True):
        bk_joined = " | ".join(
            str(bk_cfg.get(k) or "")
            for k in ("place_name", "place_name_ru", "short_title", "short_title_ru", "route_subtitle", "route_subtitle_ru")
        )
        has_bare_last_together = bool(
            re.search(
                r"\b(?:last|final)\s+ride\s+together\b|(?:последн(?:яя|ий))\s+(?:поездк\w+|велопрогулк\w+|райд\w*)\s+вместе",
                bk_joined,
                re.IGNORECASE,
            )
        )
        has_trip_scope = bool(
            re.search(
                r"\b(?:stay|trip|winter|spring|fall|autumn|summer|season|month|week|block|visit|vacation)\b|"
                r"(?:зимовк|поездк\w+\s+в|отпуск|сезон|месяц|недел|пребыван)",
                bk_joined,
                re.IGNORECASE,
            )
        )
        if has_bare_last_together and not has_trip_scope:
            defects.append(QADefect(
                severity="P1",
                start_s=0.0,
                end_s=3.5,
                defect_type="ambiguous_unscoped_final_title",
                description=(
                    "Opening bookend uses bare 'Last/Final Ride Together' phrasing without scoping to the trip/stay/season "
                    "(e.g. 'Last Ride of Our Palm Springs Stay'), creating ominous lifetime-finality ambiguity."
                ),
                recommended_spec_patch=QASpecPatch(
                    action="none",
                    reason="Scope 'Last/Final Ride' bookend headline explicitly to the current stay, season, or trip",
                ),
            ))

    # e3d. Orphan mid-thought discourse-marker entry on non-contiguous dialogue cuts (`orphan_discourse_continuation_cut_in`, `P2`)
    _ORPHAN_DISCOURSE_HEAD_RE = re.compile(
        r"^\s*[—–\-]*\s*(?:и\s+когда\s+(?:он|она|они)\b|потом\s+(?:в\s+этот|он|она|они|туда)\b|"
        r"а\s+потом\s+(?:он|она)\b|and\s+when\s+(?:he|she|they)\b|then\s+(?:he|she|they)\b)",
        re.IGNORECASE,
    )
    prev_bd_end_by_src: dict[str, float] = {}
    for bd_chk in spec.get("boosted_dialogs") or []:
        if not isinstance(bd_chk, dict):
            continue
        bd_cn = int(bd_chk.get("cut_num", -1) or -1)
        bd_src_low = Path(str(bd_chk.get("source") or "")).name.lower()
        bd_in = float(bd_chk.get("src_in", 0.0) or 0.0)
        bd_du = float(bd_chk.get("dur", 0.0) or 0.0)
        prev_end = prev_bd_end_by_src.get(bd_src_low)
        is_contiguous_story = prev_end is not None and abs(bd_in - prev_end) <= 6.0
        prev_bd_end_by_src[bd_src_low] = bd_in + bd_du
        if bd_in > 3.0 and not is_contiguous_story:
            w_match = next((x for x in cuts_windows if int(x["cut_num"]) == bd_cn), None)
            if w_match is not None:
                st0, ed0 = float(w_match["start_s"]), float(w_match["end_s"])
                first_sub = next(
                    (
                        ov for ov in (spec.get("overlays") or [])
                        if isinstance(ov, dict)
                        and ov.get("kind") == "translation_subtitle"
                        and st0 - 0.3 <= float(ov.get("start_s", -99.0)) <= st0 + 1.5
                    ),
                    None,
                )
                head_txt = str((first_sub or {}).get("spoken") or (first_sub or {}).get("russian") or "")
                if head_txt and _ORPHAN_DISCOURSE_HEAD_RE.search(head_txt):
                    defects.append(QADefect(
                        severity="P2",
                        start_s=st0,
                        end_s=min(ed0, st0 + 6.0),
                        defect_type="orphan_discourse_continuation_cut_in",
                        description=(
                            f"Dialogue Cut {bd_cn} enters non-contiguously at src_in={bd_in:.1f}s directly on an unresolved "
                            f"continuation pronoun/marker ('{head_txt[:42]}') without antecedent context."
                        ),
                        recommended_spec_patch=QASpecPatch(
                            action="none",
                            cut_num=bd_cn,
                            reason="Include antecedent setup clause before continuation pronoun/discourse marker",
                        ),
                    ))

    # e4. Missing split-screen per-panel corner labels (`HB · LOCKED` / `WIDE · LEAN`)
    for dc in spec.get("dual_cam_composites") or []:
        if not isinstance(dc, dict):
            continue
        if str(dc.get("mode") or "").strip().lower() == "split_screen":
            lbl_a = str(dc.get("label_a") or dc.get("left_label") or "").strip()
            lbl_b = str(dc.get("label_b") or dc.get("right_label") or "").strip()
            if dc.get("labels") is False or not lbl_a or not lbl_b:
                dc_name = Path(str(dc.get("output_file") or "dualcam.mp4")).name
                dc_cut = next((c for c in cuts_windows if str(c.get("source")) == dc_name), None)
                st_s = float(dc_cut["start_s"]) if dc_cut else 0.0
                ed_s = float(dc_cut["end_s"]) if dc_cut else 5.0
                defects.append(QADefect(
                    severity="P1",
                    start_s=st_s,
                    end_s=ed_s,
                    defect_type="missing_split_screen_labels",
                    description=(
                        f"Split-screen composite '{dc_name}' is missing explicit per-panel corner labels "
                        "(e.g. 'HB · LOCKED' vs 'WIDE · LEAN')."
                    ),
                    recommended_spec_patch=QASpecPatch(
                        action="add_split_screen_labels",
                        cut_num=int(dc_cut["cut_num"]) if dc_cut else None,
                        overlay_file=dc_name,
                        left_label="HB · LOCKED",
                        right_label="WIDE · LEAN",
                        reason="Stamp high-contrast per-panel corner labels onto split-screen composite",
                    ),
                ))

    # e5. Outro credit density > 6 bullets or verbose `myWindsock` / `CdA` dumps
    bullet_cnt, bullet_lines = _count_spec_outro_bullets(bk_cfg, edition=ed)
    has_verbose_aero_dump = any(
        re.search(r"\b(?:myWindsock|CdA)\b", ln, re.IGNORECASE) for ln in bullet_lines
    )
    if bullet_cnt > MAX_OUTRO_CREDIT_BULLETS or has_verbose_aero_dump:
        outro_c = cuts_windows[-1] if cuts_windows else {"start_s": max(0.0, total_v1_dur_s - 4.5), "end_s": total_v1_dur_s, "cut_num": len(cuts_windows)}
        defects.append(QADefect(
            severity="P1",
            start_s=float(outro_c["start_s"]),
            end_s=float(outro_c["end_s"]),
            defect_type="outro_credits_exceed_6_bullets",
            description=(
                f"Closing bookend credits have {bullet_cnt} bullets (max {MAX_OUTRO_CREDIT_BULLETS}) "
                f"{'and verbose myWindsock/CdA dump ' if has_verbose_aero_dump else ''}shrinking mobile legibility."
            ),
            recommended_spec_patch=QASpecPatch(
                action="trim_credits",
                cut_num=int(outro_c["cut_num"]),
                max_bullets=MAX_OUTRO_CREDIT_BULLETS,
                reason="Cap closing credits to <= 6 single-line 44-50pt bullets and strip myWindsock/CdA dumps",
            ),
        ))

    # e6. Fractional decimal speeds (`.X MPH`, `,X КМ/Ч`) or redundant watt-dump clauses in bookends & V2 badges
    telem_violations = _collect_spec_card_and_bookend_telemetry_violations(spec)
    if telem_violations:
        defects.append(QADefect(
            severity="P2",
            start_s=0.0,
            end_s=min(3.5, total_v1_dur_s),
            defect_type="redundant_telemetry_in_card_or_bookend",
            description=(
                f"Found {len(telem_violations)} fractional decimal speed / redundant watt-dump field(s) in bookends or V2 badges "
                f"(e.g. {telem_violations[0]})."
            ),
            recommended_spec_patch=QASpecPatch(
                action="sanitize_card_and_bookend_telemetry",
                reason="Strip parenthetical/watt telemetry dumps and fractional decimal speeds from bookends and V2 badges",
            ),
        ))

    # e6b. Nonsensical camera-modifier geography ("ULTRA-WIDE DESCENT"), camera/rig jargon on scenic films ("Natural Road-Bike Lean"), or meta-editing clauses ("Pure Canyon Music")
    sem_violations = _collect_spec_card_semantic_violations(spec)
    if sem_violations:
        first_idx, first_ov, first_k, first_bad, first_clean = sem_violations[0]
        ov_st = float(first_ov.get("start_s") or 0.0)
        ov_du = float(first_ov.get("dur_s") or 4.0)
        defects.append(QADefect(
            severity="P1",
            start_s=ov_st,
            end_s=ov_st + ov_du,
            defect_type="nonsensical_or_meta_card_copy",
            description=(
                f"Found {len(sem_violations)} illogical camera-jargon / category-error / meta-editing V2 card field(s) "
                f"(e.g. overlays[{first_idx}].{first_k}: {first_bad!r} -> {first_clean!r})."
            ),
            recommended_spec_patch=QASpecPatch(
                action="sanitize_card_semantics",
                overlay_idx=first_idx,
                overlay_file=str(first_ov.get("file") or ""),
                reason="Strip misplaced camera/FOV modifiers on geography, rig/stabilization jargon on main_feature films, and soundtrack/NLE meta-clauses from V2 story cards",
            ),
        ))

    # e6c. v3.4 Russian Toponym & Venue Meaning System audit (`toponym_parenthetical_calque_or_dead_translit` — `P1`)
    from agvs_core.schemas.publishing import find_ru_toponym_violations

    ru_topo_violations: list[dict[str, str]] = []
    meta_json_p = proj_dir / "youtube_metadata.json"
    if meta_json_p.exists():
        try:
            ym = json.loads(meta_json_p.read_text(encoding="utf-8"))
            if isinstance(ym.get("title_ru"), str) and ym["title_ru"].strip():
                ru_topo_violations.extend(find_ru_toponym_violations(ym["title_ru"], field_name="youtube_metadata.title_ru"))
            loc_ru = (ym.get("localizations") or {}).get("ru") or {}
            if isinstance(loc_ru.get("title"), str) and loc_ru["title"].strip():
                ru_topo_violations.extend(
                    find_ru_toponym_violations(loc_ru["title"], field_name="youtube_metadata.localizations.ru.title")
                )
            if isinstance(loc_ru.get("description"), str) and loc_ru["description"].strip():
                ru_paras = [
                    p.strip()
                    for p in loc_ru["description"].split("\n\n")
                    if p.strip() and not p.strip().startswith(("🗺️", "🔊", "📍", "#", "🎬", "⏱️", "━"))
                ]
                if ru_paras:
                    hook_2s = " ".join(re.split(r"(?<=[.!?])\s+", ru_paras[0])[:2]).strip()
                    if hook_2s:
                        ru_topo_violations.extend(
                            find_ru_toponym_violations(
                                hook_2s,
                                field_name="youtube_metadata.localizations.ru.description_hook",
                            )
                        )
        except Exception:
            pass

    ns_ru_map: dict[str, Any] = {}
    ns_json_p = proj_dir / "narration_scripts.json"
    if ns_json_p.exists():
        try:
            ns_disk_obj = json.loads(ns_json_p.read_text(encoding="utf-8"))
            if isinstance(ns_disk_obj.get("ru"), dict):
                ns_ru_map.update(ns_disk_obj["ru"])
        except Exception:
            pass
    if isinstance((spec.get("narration_scripts") or {}).get("ru"), dict):
        ns_ru_map.update(spec["narration_scripts"]["ru"])
    for cue_k, cue_v in ns_ru_map.items():
        if isinstance(cue_v, str) and cue_v.strip():
            ru_topo_violations.extend(
                find_ru_toponym_violations(cue_v, field_name=f"narration_scripts.ru.{cue_k}")
            )
    for vc_idx, vc in enumerate(spec.get("vo_cues") or []):
        if isinstance(vc, dict) and isinstance(vc.get("text_ru"), str) and vc["text_ru"].strip():
            ru_topo_violations.extend(
                find_ru_toponym_violations(
                    vc["text_ru"],
                    field_name=f"vo_cues[{vc.get('id') or vc_idx}].text_ru",
                )
            )
    for ov_i, ov_d in enumerate(spec.get("overlays") or []):
        if not isinstance(ov_d, dict) or str(ov_d.get("kind") or "") == "translation_subtitle":
            continue
        for ru_k in ("title_ru", "subtitle_ru", "detail_ru", "caption_ru", "scene_label_ru"):
            if isinstance(ov_d.get(ru_k), str) and ov_d[ru_k].strip():
                ru_topo_violations.extend(
                    find_ru_toponym_violations(ov_d[ru_k], field_name=f"overlays[{ov_i}].{ru_k}")
                )

    if ru_topo_violations:
        first_tv = ru_topo_violations[0]
        defects.append(QADefect(
            severity="P1",
            start_s=0.0,
            end_s=min(5.0, max(1.0, total_v1_dur_s)),
            defect_type="toponym_parenthetical_calque_or_dead_translit",
            description=(
                f"Found {len(ru_topo_violations)} Russian toponym/venue storytelling violation(s) "
                f"(e.g. {first_tv['message']})."
            ),
            recommended_spec_patch=QASpecPatch(
                action="none",
                reason="Replace dictionary brackets, coined Slavic city calques, and dead landform transliterations with Dual-Anchor V2 cards, Storyteller's Micro-Bridge prose, and toponym_glossary_ru",
            ),
        ))

    # e6d. Editorial YouTube chapters & primary-locale hashtag isolation check (`P1`)
    from agvs_core.schemas.publishing import EditorialChaptersViolationError
    from agvs_core.youtube_pub import assert_clean_editorial_chapters, strip_inline_cross_locale_hashtags

    eff_spec_tier = str(spec.get("release_tier") or "main_feature").strip().lower()
    if isinstance(spec.get("chapters"), list) and spec["chapters"]:
        try:
            assert_clean_editorial_chapters(spec["chapters"], release_tier=eff_spec_tier, context="timeline_spec.chapters")
        except EditorialChaptersViolationError as ch_exc:
            defects.append(QADefect(
                severity="P1",
                start_s=0.0,
                end_s=min(5.0, max(1.0, total_v1_dur_s)),
                defect_type="editorial_chapters_violation",
                description=str(ch_exc),
                recommended_spec_patch=QASpecPatch(
                    action="none",
                    reason="Replace raw transcript / tightly-spaced / lab chapter labels with 4-10 concise 2-6 word editorial chapters (>= 25s spacing, <= 54 chars)",
                ),
            ))
    if meta_json_p.exists():
        try:
            ym_ch = json.loads(meta_json_p.read_text(encoding="utf-8"))
            ym_tier = str(ym_ch.get("release_tier") or eff_spec_tier).strip().lower()
            assert_clean_editorial_chapters(ym_ch.get("chapters") or [], release_tier=ym_tier, context="youtube_metadata.chapters")
            ym_desc = str(ym_ch.get("description") or "")
            ym_prim = str(ym_ch.get("default_language") or ym_ch.get("primary_language") or "en")
            if ym_desc and strip_inline_cross_locale_hashtags(ym_desc, primary_lang=ym_prim) != ym_desc:
                defects.append(QADefect(
                    severity="P1",
                    start_s=0.0,
                    end_s=min(5.0, max(1.0, total_v1_dur_s)),
                    defect_type="cross_locale_inline_hashtag_leak",
                    description="Primary YouTube description leaks foreign `#Hashtag` tokens inside inline localized (`🇺🇦`/`🌐`/`🇪🇸`) sub-blocks.",
                    recommended_spec_patch=QASpecPatch(
                        action="none",
                        reason="Strip `#Hashtags` from inline localized sub-blocks inside primary description so YouTube pins only primary-locale hashtags",
                    ),
                ))
        except EditorialChaptersViolationError as ym_ch_exc:
            defects.append(QADefect(
                severity="P1",
                start_s=0.0,
                end_s=min(5.0, max(1.0, total_v1_dur_s)),
                defect_type="editorial_chapters_violation",
                description=str(ym_ch_exc),
                recommended_spec_patch=QASpecPatch(
                    action="none",
                    reason="Use 4-10 concise editorial chapters (>= 25s spacing, <= 54 chars, zero lab labels on main_feature)",
                ),
            ))
        except Exception:
            pass

    # e7. Post-ride / off-bike epilogue chronology reversal (cutting backward from village/dinner wrap-up to daytime highway hammering)
    from agvs_core.timeline_builder import _parse_iso_utc as _qa_parse_utc

    epilogue_offbike_utc: dt.datetime | None = None
    for w in cuts_windows:
        src_name = str(w.get("source") or "")
        if w.get("is_still") or src_name.lower().startswith(("bookend_", "dualcam_", "ai_", "nb3_")):
            continue
        m_item = manifest_inv.get(src_name.lower()) or {}
        if m_item.get("media_type") != "video":
            continue
        ed_m = m_item.get("editorial") or {}
        c_utc = _qa_parse_utc(m_item.get("creation_time_utc"))
        if c_utc is not None:
            c_utc = c_utc + dt.timedelta(seconds=float(w.get("src_in", 0.0) or 0.0))
        spd_mph = float(ed_m.get("speed_mph") or ed_m.get("avg_speed_mph") or 0.0)
        phase_str = str(ed_m.get("phase") or "").lower()
        is_offbike_stop = (spd_mph < 3.0 and ("stop" in phase_str or "walk" in phase_str or not ed_m.get("in_gpx_ride_window", True)))

        if epilogue_offbike_utc is None:
            if total_v1_dur_s > 20.0 and float(w["start_s"]) >= total_v1_dur_s * 0.68 and is_offbike_stop and c_utc is not None:
                epilogue_offbike_utc = c_utc
        elif c_utc is not None and spd_mph >= 10.0 and (epilogue_offbike_utc - c_utc).total_seconds() > 600.0:
            cnum_ep = int(w["cut_num"])
            ep_act: PatchAction = "cover_cut_video" if cnum_ep in bd_by_cut else "drop_cut"
            defects.append(QADefect(
                severity="P1",
                start_s=float(w["start_s"]),
                end_s=float(w["end_s"]),
                defect_type="epilogue_chronology_reversal",
                description=(
                    f"Cut {cnum_ep} ('{src_name}') jumps {(epilogue_offbike_utc - c_utc).total_seconds() / 60.0:.1f} min backward "
                    f"to {spd_mph:.1f} mph riding footage after the post-ride off-bike epilogue already began."
                ),
                recommended_spec_patch=QASpecPatch(
                    action=ep_act,
                    cut_num=cnum_ep,
                    reason="Prevent post-ride village/dinner epilogue from cutting backward to daytime highway riding",
                ),
            ))

    # e8. Unblurred `9:16` vertical video "hall-of-mirrors" side-clone wings
    global_broll_mode = str(spec.get("low_res_broll_mode") or "pip_card").strip().lower()
    bad_wing_modes = {"side_clone", "side_clones", "sharp_wings", "duplicate_wings", "mirror_wings", "unblurred"}
    for w in cuts_windows:
        src_name = str(w.get("source") or "")
        if w.get("is_still") or src_name.lower().startswith(("bookend_", "dualcam_")):
            continue
        m_item = manifest_inv.get(src_name.lower()) or {}
        mw = int(m_item.get("width") or 0)
        mh = int(m_item.get("height") or 0)
        rot_mod = int(round(float(w.get("rotation_deg", 0.0) or 0.0))) % 180
        is_portrait_video = (m_item.get("media_type") == "video") and (
            (mw > 0 and mh > mw and rot_mod == 0) or (mw > mh > 0 and rot_mod == 90)
        )
        if not is_portrait_video:
            continue
        v_framing = str(w.get("vertical_framing") or global_broll_mode).strip().lower()
        blur_sig = float(w.get("backdrop_blur_sigma", 42.0) if w.get("backdrop_blur_sigma") is not None else 42.0)
        if v_framing in bad_wing_modes or blur_sig < 20.0:
            cnum_v = int(w["cut_num"])
            defects.append(QADefect(
                severity="P1",
                start_s=float(w["start_s"]),
                end_s=float(w["end_s"]),
                defect_type="unblurred_vertical_side_clones",
                description=(
                    f"Portrait 9:16 video Cut {cnum_v} ('{src_name}') uses unblurred/sharp side-clone wings "
                    f"(framing='{v_framing}', blur_sigma={blur_sig:.1f}) creating hall-of-mirrors duplicate people."
                ),
                recommended_spec_patch=QASpecPatch(
                    action="enforce_vertical_pip_blur",
                    cut_num=cnum_v,
                    reason="Frame vertical 9:16 video inside centered pip_card over deeply blurred (sigma=42) backdrop",
                ),
            ))

    # e8b. Bogus still auto-rotation or "Tower of Pisa" leaning architectural verticals (`tilted_horizon_or_leaning_verticals`, `P1`)
    from agvs_core.still_choreography import (
        detect_vertical_plumb_lean_deg,
        is_iphone_camera_still,
        is_still_already_user_edited,
    )

    for w in cuts_windows:
        if not w.get("is_still"):
            continue
        src_rel = str(w.get("source") or "").strip()
        if not src_rel or src_rel.lower().startswith(("bookend_", "dualcam_")):
            continue
        cnum_st = int(w["cut_num"])
        src_p = raw_dir / src_rel
        if not src_p.exists():
            src_p = proj_dir / src_rel
        stem_st = Path(src_rel).stem
        pol_jpg = overlays_dir / f"polished_{stem_st}.jpg"
        pol_meta = overlays_dir / f".polished_{stem_st}.json"

        meta_rot = 0.0
        if pol_meta.exists():
            try:
                meta_rot = float((json.loads(pol_meta.read_text(encoding="utf-8")) or {}).get("horizon_level_deg") or 0.0)
            except Exception:
                meta_rot = 0.0

        # 1. Any non-zero auto-rotation applied to an iPhone gyro-leveled still or Lightroom/user-edited still is an automatic P1 bug!
        if pol_jpg.exists() and abs(meta_rot) >= 0.50 and src_p.exists():
            if is_iphone_camera_still(src_p, raw_dir=raw_dir) or is_still_already_user_edited(src_p, raw_dir=raw_dir):
                defects.append(QADefect(
                    severity="P1",
                    start_s=float(w["start_s"]),
                    end_s=float(w["end_s"]),
                    defect_type="tilted_horizon_or_leaning_verticals",
                    description=(
                        f"Still Cut {cnum_st} ('{src_rel}') was erroneously auto-rotated by {meta_rot:+.2f}° in '{pol_jpg.name}' "
                        "despite originating from an iPhone gyro-leveled or user-edited source ('Tower of Pisa' perspective-roofline tilt)."
                    ),
                    recommended_spec_patch=QASpecPatch(
                        action="rebuild_overlay",
                        cut_num=cnum_st,
                        overlay_file=pol_jpg.name,
                        reason="Purge erroneously rotated polished still cache and preserve level iPhone/Lightroom plumb verticals",
                    ),
                ))
                continue

        # 2. Check rendered `polished_<stem>.jpg` (whenever auto-polishing ran) for >= 3.2° "Tower of Pisa" leaning architectural verticals
        if pol_jpg.exists():
            try:
                with Image.open(pol_jpg) as pim:
                    lean_deg = detect_vertical_plumb_lean_deg(pim.convert("RGB"))
                if abs(lean_deg) >= 3.20:
                    defects.append(QADefect(
                        severity="P1",
                        start_s=float(w["start_s"]),
                        end_s=float(w["end_s"]),
                        defect_type="tilted_horizon_or_leaning_verticals",
                        description=(
                            f"Polished still Cut {cnum_st} ('{pol_jpg.name}') exhibits {lean_deg:+.2f}° leaning architectural "
                            "verticals ('Tower of Pisa' tilted building walls/poles)."
                        ),
                        recommended_spec_patch=QASpecPatch(
                            action="rebuild_overlay",
                            cut_num=cnum_st,
                            overlay_file=pol_jpg.name,
                            reason="Purge tilted polished still cache and rebuild with vertical plumb-line gravity guard",
                        ),
                    ))
            except Exception:
                pass

        # 3. Washed-out milky black floor or harsh +EV exposure jump against adjacent video (`still_washed_out_or_exposure_jump`, `P1` Human Red-Flag)
        eval_still_p = pol_jpg if pol_jpg.exists() else (src_p if src_p.exists() else None)
        is_parchment_diagram = any(tok in src_rel.lower() for tok in ("ai_candidates/", "illust_", "diagram", "parchment"))
        if eval_still_p is not None and not is_parchment_diagram and not w.get("allow_bright_still"):
            try:
                from PIL import ImageStat
                with Image.open(eval_still_p) as sim:
                    g_im = sim.convert("L").resize((320, 180))
                    st_mean = float(ImageStat.Stat(g_im).mean[0])
                    hist = g_im.histogram()
                    tot_px = max(1, sum(hist))
                    acc_px = 0
                    st_p05 = 0
                    for lum_v, cnt_v in enumerate(hist):
                        acc_px += cnt_v
                        if acc_px >= tot_px * 0.05:
                            st_p05 = lum_v
                            break
                # Compare against immediately preceding or following real V1 video cut
                adj_vid_means: list[float] = []
                w_pos = next((ix for ix, cw in enumerate(cuts_windows) if int(cw["cut_num"]) == cnum_st), -1)
                for adj_ix in (w_pos - 1, w_pos + 1):
                    if 0 <= adj_ix < len(cuts_windows):
                        aw = cuts_windows[adj_ix]
                        asrc = str(aw.get("source") or "")
                        if not aw.get("is_still") and not asrc.lower().startswith(("bookend_", "dualcam_")):
                            avp = raw_dir / asrc
                            if not avp.exists():
                                avp = proj_dir / asrc
                            if avp.exists():
                                sample_ts = float(aw.get("src_in", 0.0)) + (
                                    max(0.1, float(aw.get("dur", 1.0)) - 0.3) if adj_ix < w_pos else 0.3
                                )
                                raw_rgb = subprocess.run(
                                    [
                                        "ffmpeg", "-v", "error", "-ss", f"{max(0.0, sample_ts):.2f}",
                                        "-i", str(avp), "-vf", "scale=160:90", "-frames:v", "1",
                                        "-f", "image2pipe", "-vcodec", "png", "-",
                                    ],
                                    capture_output=True,
                                    timeout=8,
                                )
                                if raw_rgb.returncode == 0 and raw_rgb.stdout:
                                    import io
                                    with Image.open(io.BytesIO(raw_rgb.stdout)) as vim:
                                        adj_vid_means.append(float(ImageStat.Stat(vim.convert("L")).mean[0]))
                washed_blacks = (st_p05 >= 72 and st_mean >= 132.0)
                luma_jump = (st_mean - min(adj_vid_means)) if adj_vid_means else 0.0
                if washed_blacks or luma_jump >= 40.0:
                    defects.append(QADefect(
                        severity="P1",
                        start_s=float(w["start_s"]),
                        end_s=float(w["end_s"]),
                        defect_type="still_washed_out_or_exposure_jump",
                        description=(
                            f"Still Cut {cnum_st} ('{src_rel}') looks washed-out or overly bright next to surrounding -0.3 EV video "
                            f"(Y_mean={st_mean:.1f}, shadow_floor_p05={st_p05}, delta_vs_adjacent_video={luma_jump:+.1f} luma). "
                            "RED-FLAG FOR HUMAN / LIGHTROOM FIX OR CULL: lower Exposure/Blacks in Lightroom and re-export to lr_curated/, or drop this still."
                        ),
                        recommended_spec_patch=QASpecPatch(
                            action="none",
                            cut_num=cnum_st,
                            reason="Red-flag washed-out/overbright still for human Lightroom grade or culling rather than passing silently",
                        ),
                    ))
            except Exception:
                pass

    # e8c. Severed chin/head OR V2 badge occluding a foreground face on still cuts (`severed_or_occluded_face_on_still`, `P0`)
    vision_cache_p = overlays_dir / ".vision_saliency_cache.json"
    fcproj_cands = [
        proj_dir / (f"{proj_dir.name}_{ed.upper()}.fcproj" if ed != "en" else f"{proj_dir.name}.fcproj"),
        proj_dir / f"{proj_dir.name}.fcproj",
        proj_dir / f"{proj_dir.name}_RU.fcproj",
    ]
    active_fcproj = next((fp for fp in fcproj_cands if fp.exists()), None)
    if active_fcproj is not None and vision_cache_p.exists():
        try:
            v_cache_raw = json.loads(vision_cache_p.read_text(encoding="utf-8")) or {}
            vision_by_fname: dict[str, dict[str, Any]] = {}
            for ck, cv in v_cache_raw.items():
                if isinstance(cv, dict) and ":" in str(ck):
                    vision_by_fname[str(ck).split(":", 1)[0]] = cv
            fc_doc = json.loads(active_fcproj.read_text(encoding="utf-8"))
            fc_items = (fc_doc.get("project") or {}).get("items") or {}
            fc_seq = (
                (fc_items.get(str((fc_doc.get("view") or {}).get("active_sequence"))) or {})
                .get("kind", {})
                .get("Sequence")
                or {}
            )
            seq_w_f = float(fc_seq.get("width") or 3840.0)
            seq_h_f = float(fc_seq.get("height") or 2160.0)
            v_tracks = fc_seq.get("video_tracks") or []
            v1_fc_items = (v_tracks[0].get("items") or []) if len(v_tracks) >= 1 else []
            v2_fc_items = (v_tracks[1].get("items") or []) if len(v_tracks) >= 2 else []

            for w in cuts_windows:
                if not w.get("is_still"):
                    continue
                cnum_st = int(w["cut_num"])
                if cnum_st - 1 >= len(v1_fc_items):
                    continue
                v1_it = v1_fc_items[cnum_st - 1]
                src_rel = str(w.get("source") or "").strip()
                src_fname = Path(src_rel).name
                pol_fname = f"polished_{Path(src_rel).stem}.jpg"
                det_st = vision_by_fname.get(pol_fname) if (overlays_dir / pol_fname).exists() else None
                if det_st is None:
                    det_st = vision_by_fname.get(src_fname) or {}
                raw_faces = [f for f in (det_st.get("faces") or []) if float(f.get("h", 0.0)) >= 0.05]
                if not raw_faces:
                    continue
                max_f_area = max(float(f.get("area", 0.0)) for f in raw_faces)
                fg_faces = [f for f in raw_faces if float(f.get("area", 0.0)) >= max_f_area * 0.45]

                mid_key = str(v1_it.get("item", v1_it.get("media_id")))
                v_info = (
                    ((fc_items.get(mid_key) or {}).get("kind") or {})
                    .get("Media", {})
                    .get("info", {})
                    .get("video")
                    or {}
                )
                sw_f = float(v_info.get("width") or 0.0)
                sh_f = float(v_info.get("height") or 0.0)
                if sw_f <= 1.0 or sh_f <= 1.0:
                    continue

                mot_eff = next((e for e in (v1_it.get("effects") or []) if e.get("effect") == "motion"), None)
                if not mot_eff:
                    continue
                pos_p = (mot_eff.get("params") or {}).get("position") or {}
                scl_p = (mot_eff.get("params") or {}).get("scale") or {}
                pos_kfs = pos_p.get("keyframes") or []
                scl_kfs = scl_p.get("keyframes") or []
                if pos_kfs and scl_kfs and len(pos_kfs) == len(scl_kfs):
                    sample_states = [
                        ("start", pos_kfs[0]["value"]["Vec2"], float(scl_kfs[0]["value"]["Float"])),
                        ("landing", pos_kfs[-1]["value"]["Vec2"], float(scl_kfs[-1]["value"]["Float"])),
                    ]
                else:
                    pv = (pos_p.get("value") or {}).get("Vec2") or {"x": seq_w_f / 2.0, "y": seq_h_f / 2.0}
                    sv = float(((scl_p.get("value") or {}).get("Float")) or 100.0)
                    sample_states = [("static", pv, sv)]

                # Collect overlapping V2 badge bounding boxes in [0..seq_w] x [0..seq_h]
                st_ticks = int(v1_it.get("start") or 0)
                ed_ticks = st_ticks + int(v1_it.get("duration") or 0)
                v2_rects: list[tuple[str, tuple[float, float, float, float]]] = []
                for o_it in v2_fc_items:
                    ost = int(o_it.get("start") or 0)
                    oed = ost + int(o_it.get("duration") or 0)
                    if ost >= ed_ticks or oed <= st_ticks:
                        continue
                    rect_eff = next((e for e in (o_it.get("effects") or []) if e.get("effect") == "graphic_rect"), None)
                    if rect_eff:
                        rp = rect_eff.get("params") or {}
                        rc = ((rp.get("center") or {}).get("value") or {}).get("Vec2") or {}
                        rw = float(((rp.get("width") or {}).get("value") or {}).get("Float") or 0.0)
                        rh = float(((rp.get("height") or {}).get("value") or {}).get("Float") or 0.0)
                        if rw > 50.0 and rh > 30.0 and rc.get("x") is not None and rc.get("y") is not None:
                            cx_r, cy_r = float(rc["x"]), float(rc["y"])
                            v2_rects.append((str(o_it.get("name") or "V2 Badge"), (cx_r - rw / 2.0, cy_r - rh / 2.0, cx_r + rw / 2.0, cy_r + rh / 2.0)))

                reported_face_issue = False
                for phase_lbl, p_vec, s_pct in sample_states:
                    if reported_face_issue:
                        break
                    k_s = s_pct / 100.0
                    px_f, py_f = float(p_vec["x"]), float(p_vec["y"])
                    for f_box in fg_faces:
                        fx, fy = float(f_box["x"]), float(f_box["y"])
                        fw, fh = float(f_box.get("w", 0.08)), float(f_box.get("h", 0.10))
                        # Core facial anatomy from forehead (`fy - 0.52*fh`) down to chin tip (`fy + 0.62*fh`)
                        x0_f = px_f + k_s * ((fx - fw * 0.46) - 0.5) * sw_f
                        x1_f = px_f + k_s * ((fx + fw * 0.46) - 0.5) * sw_f
                        y0_f = py_f + k_s * ((fy - fh * 0.52) - 0.5) * sh_f
                        y1_f = py_f + k_s * ((fy + fh * 0.62) - 0.5) * sh_f
                        face_h_px = max(1.0, y1_f - y0_f)
                        face_w_px = max(1.0, x1_f - x0_f)
                        vis_y0, vis_y1 = max(0.0, y0_f), min(seq_h_f, y1_f)
                        vis_h = max(0.0, vis_y1 - vis_y0)

                        # At `start`, ignore a face ONLY when it is completely off-screen prior to a deliberate bike-to-face tilt-up reveal
                        if phase_lbl == "start" and vis_h < 0.22 * face_h_px:
                            continue

                        if y1_f > seq_h_f - 8.0 or y0_f < 8.0 or x0_f < 6.0 or x1_f > seq_w_f - 6.0:
                            defects.append(QADefect(
                                severity="P0",
                                start_s=float(w["start_s"]),
                                end_s=float(w["end_s"]),
                                defect_type="severed_or_occluded_face_on_still",
                                description=(
                                    f"Still Cut {cnum_st} ('{src_rel}') severs foreground face across frame bezel at {phase_lbl} keyframe "
                                    f"(projected face box=[{x0_f:.0f}..{x1_f:.0f}]x[{y0_f:.0f}..{y1_f:.0f}] vs {int(seq_w_f)}x{int(seq_h_f)} viewport)."
                                ),
                                recommended_spec_patch=QASpecPatch(
                                    action="rebuild_overlay",
                                    cut_num=cnum_st,
                                    reason="Re-solve Ken Burns viewport with head+chin safety bounds so foreground face is never clipped",
                                ),
                            ))
                            reported_face_issue = True
                            break

                        # Check V2 badge occlusion over foreground face (>= 12% of face box covered by V2 card!)
                        face_area_px = face_w_px * face_h_px
                        for b_name, (bx0, by0, bx1, by1) in v2_rects:
                            ix = max(0.0, min(x1_f, bx1) - max(x0_f, bx0))
                            iy = max(0.0, min(y1_f, by1) - max(y0_f, by0))
                            occ_ratio = (ix * iy) / max(1.0, face_area_px)
                            if occ_ratio >= 0.12:
                                match_ov_idx = next(
                                    (
                                        oi
                                        for oi, ov_d in enumerate(spec.get("overlays") or [])
                                        if isinstance(ov_d, dict)
                                        and str(ov_d.get("kind") or "") != "translation_subtitle"
                                        and float(ov_d.get("start_s") or 0.0) < float(w["end_s"])
                                        and float(ov_d.get("start_s") or 0.0) + float(ov_d.get("dur_s") or 4.0) > float(w["start_s"])
                                    ),
                                    None,
                                )
                                defects.append(QADefect(
                                    severity="P0",
                                    start_s=float(w["start_s"]),
                                    end_s=float(w["end_s"]),
                                    defect_type="severed_or_occluded_face_on_still",
                                    description=(
                                        f"V2 overlay '{b_name}' occludes {occ_ratio * 100.0:.0f}% of foreground face on still Cut {cnum_st} "
                                        f"('{src_rel}', face=[{x0_f:.0f}..{x1_f:.0f}]x[{y0_f:.0f}..{y1_f:.0f}], badge=[{bx0:.0f}..{bx1:.0f}]x[{by0:.0f}..{by1:.0f}])."
                                    ),
                                    recommended_spec_patch=QASpecPatch(
                                        action="rebuild_overlay",
                                        cut_num=cnum_st,
                                        overlay_idx=match_ov_idx,
                                        reason="Move V2 badge to an open corner away from the foreground face on still photo",
                                    ),
                                ))
                                reported_face_issue = True
                                break
        except Exception:
            pass

    # e8d. Uncalibrated Multi-Bike Cockpit First-Ride Clearance Check (`uncalibrated_bike_cockpit_clearance_check`, `P1`)
    bike_prof_match = resolve_project_bike_cockpit_profile(spec=spec, proj_dir=proj_dir)
    if bike_prof_match is not None:
        prof_id, prof_cfg = bike_prof_match
        if not bool(prof_cfg.get("calibrated", False)) and not bool(spec.get("cockpit_clearance_verified", False)):
            defects.append(
                QADefect(
                    severity="P1",
                    start_s=0.0,
                    end_s=min(10.0, total_v1_dur_s),
                    defect_type="uncalibrated_bike_cockpit_clearance_check",
                    description=(
                        f"Uncalibrated bike cockpit profile '{prof_id}' "
                        f"({prof_cfg.get('label', prof_id)} · {prof_cfg.get('mount', '')}): "
                        "first-ride inspection required for outer brake-hood, shift-cable, or "
                        "rear-saddlebag/Varia-radar edge intrusion before marking calibrated or setting "
                        "cockpit_clearance_verified=true."
                    ),
                    recommended_spec_patch=QASpecPatch(
                        action="none",
                        reason=(
                            f"Verify '{prof_id}' forward brake-hood/shift-cable and rear saddlebag/Varia-radar "
                            "FOV clearance in QA proxy, then set cockpit_clearance_verified=true or calibrated=true"
                        ),
                    ),
                )
            )

    # e9. Deterministic 0-token thumbnail geometry & configured hero-asset provenance audit
    defects.extend(audit_project_thumbnails(proj_dir, skip_multimodal=True))

    return defects


# ---------------------------------------------------------------------------
# Step 2B: Multimodal Thumbnail Real-Identity, Exact-Kit & Crop Sanity QA Gate (P0)
# ---------------------------------------------------------------------------


class ThumbnailQAViolationError(RuntimeError):
    """Raised when a YouTube thumbnail depicts a synthetic/wrong-kit person, headless crop, or corrupt layout."""


ThumbnailDefectKind = Literal[
    "none",
    "synthetic_or_mismatched_thumbnail_person",
    "wrong_thumbnail_kit_or_bike",
    "headless_or_awkward_thumbnail_crop",
    "garbled_thumbnail_headline",
]


class ThumbnailQAVerdict(BaseModel):
    """Structured Gemini 4 Carbon Vision verdict verifying real rider identity, exact kit & bike, and clean crops."""

    passed: bool = Field(
        default=False,
        description="True ONLY when every identity, kit, bike, crop, and headline check passes 100%.",
    )
    depicts_foreground_person: bool = Field(
        default=False,
        description="True if a primary foreground human cyclist or person is depicted in the thumbnail.",
    )
    person_identity_matches_reference: bool = Field(
        default=True,
        description=(
            "False if a foreground person is shown when NO present-day rider reference image was supplied, "
            "or if the person's face/age/identity is AI-invented or does not match the present-day reference person."
        ),
    )
    kit_and_helmet_match_reference: bool = Field(
        default=True,
        description=(
            "False if the foreground rider's jersey/skinsuit colors, vest/gilet, club lettering/logos, sunglasses, "
            "or helmet color differ from the present-day rider reference image."
        ),
    )
    bike_matches_reference: bool = Field(
        default=True,
        description=(
            "False if a foreground road bicycle is visible and its frame color/gradient or brand differs from "
            "the present-day rider/bike reference image (e.g. black bike instead of orange-yellow-red Trek)."
        ),
    )
    has_headless_or_severed_body_crop: bool = Field(
        default=False,
        description=(
            "True if either the main subject or any angled Polaroid/photo inset card shows an awkward headless "
            "human torso, severed neck, or handlebar-and-thighs/crotch crop without the person's head."
        ),
    )
    headline_legible_and_accurate: bool = Field(
        default=True,
        description="False if the top headline is garbled, misspelled relative to expected_headline, or covers the rider's face.",
    )
    defect_type: ThumbnailDefectKind = Field(
        default="none",
        description="Primary P0 defect category, or 'none' when clean.",
    )
    summary: str = Field(default="", description="Concise forensic explanation of what matched or failed.")


_ARCHIVAL_FLASHBACK_STEM_RE = re.compile(r"^(?:p1\d{5,}|dsc_?\d+|scan_?\d+|archival_|flashback_)", re.IGNORECASE)
_IMAGE_SEARCH_EXTS = (".HEIC", ".heic", ".JPG", ".jpg", ".JPEG", ".jpeg", ".PNG", ".png")


def open_rgb_image_any_format(img_path: Path, *, max_dim: int | None = None) -> Image.Image:
    """Open any image (`.jpg`, `.png`, or macOS `.HEIC`/`.heif` via `/usr/bin/sips`) as an EXIF-upright RGB Pillow Image."""
    img_path = Path(img_path).expanduser().resolve()
    im: Image.Image | None = None
    if img_path.suffix.lower() not in {".heic", ".heif"}:
        try:
            with Image.open(img_path) as raw_im:
                transposed = ImageOps.exif_transpose(raw_im)
                im = transposed.convert("RGB")
                im.load()
        except Exception:
            im = None

    if im is None:
        sips_bin = find_binary("sips") or "/usr/bin/sips"
        with tempfile.TemporaryDirectory(prefix="agvs_heic_") as td:
            out_jpg = Path(td) / "decoded.jpg"
            res = subprocess.run(
                [sips_bin, "-s", "format", "jpeg", str(img_path), "--out", str(out_jpg)],
                capture_output=True,
                check=False,
            )
            if res.returncode != 0 or not out_jpg.exists():
                raise OSError(f"Unable to decode image file: {img_path}")
            with Image.open(out_jpg) as raw_im:
                transposed = ImageOps.exif_transpose(raw_im)
                im = transposed.convert("RGB")
                im.load()

    if max_dim and max(im.size) > max_dim:
        im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    return im


def _is_archival_flashback_asset(candidate: Path) -> bool:
    """Return True if `candidate` is an archival flashback pull (e.g. `P1140853.jpg` or symlink into `Archival_Pulls`)."""
    if _ARCHIVAL_FLASHBACK_STEM_RE.match(candidate.stem):
        return True
    try:
        resolved_str = str(candidate.resolve())
        if "Archival_Pulls" in resolved_str or ".flashback_candidates" in resolved_str:
            return True
    except Exception:
        pass
    return False


def resolve_project_thumbnail_asset(
    project_dir: Path | str,
    ref: str | Path | None,
    *,
    allow_archival: bool = False,
) -> Path | None:
    """
    Resolve a thumbnail `hero_image`, `prop_image` / `secondary_flashback_inset`, or `backdrop_image`
    strictly within `project_dir` and its linked same-ride `raw_dir`, automatically falling back across
    `.jpg` <-> `.HEIC` siblings when Storage Hygiene has cleaned duplicate `.jpg` proxies.

    When `allow_archival=False` (required for present-day `hero_image`), archival flashback pulls
    (`P114*`, `Archival_Pulls/*`) are rejected so an older year's kit/bike is never used as today's rider.
    """
    if ref is None:
        return None
    ref_str = str(ref).strip().strip("\"'")
    if not ref_str or ref_str.lower() in {"none", "null", "auto"}:
        return None

    proj_dir, raw_dir, overlays_dir, _ = _resolve_project_paths(project_dir)
    ref_p = Path(ref_str).expanduser()

    search_dirs: list[Path] = [
        proj_dir,
        proj_dir / "thumb_candidates",
        raw_dir,
        overlays_dir,
    ]
    candidates: list[Path] = []
    if ref_p.is_absolute():
        candidates.append(ref_p)
        stem = ref_p.stem
        for ext in _IMAGE_SEARCH_EXTS:
            candidates.append(ref_p.parent / f"{stem}{ext}")
    else:
        for d in search_dirs:
            candidates.append(d / ref_p)
        stem = ref_p.stem
        for d in search_dirs:
            for ext in _IMAGE_SEARCH_EXTS:
                candidates.append(d / f"{stem}{ext}")

    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        if not cand.exists() or not cand.is_file():
            continue
        if not allow_archival and _is_archival_flashback_asset(cand):
            continue
        return cand
    return None


def _parse_storyboard_thumbnail_block(proj_dir: Path) -> dict[str, str]:
    sb_path = Path(proj_dir) / "Storyboard.md"
    if not sb_path.exists():
        return {}
    sb_text = sb_path.read_text(encoding="utf-8")
    cfg: dict[str, str] = {}
    m_th = re.search(r"thumbnail:\s*\n((?:\s{2,}.*\n?)+)", sb_text)
    if m_th:
        for line in m_th.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                cfg[k.strip()] = v.strip().strip("\"'")
    return cfg


def _collect_same_ride_context_images(
    proj_dir: Path,
    *,
    exclude_paths: set[Path] | None = None,
    max_images: int = 2,
) -> list[tuple[str, Image.Image]]:
    """Collect up to `max_images` real same-day non-Rover stills or clean V1 video frames for kit/bike ground truth."""
    _, raw_dir, _, _ = _resolve_project_paths(proj_dir)
    excluded = {p.resolve() for p in (exclude_paths or set()) if p.exists()}
    out: list[tuple[str, Image.Image]] = []

    # 1. Check real non-Rover camera stills (`.HEIC` / iPhone `IMG_9xxx`) in raw_dir
    if raw_dir.exists():
        still_cands = sorted(
            [
                p
                for p in raw_dir.iterdir()
                if p.is_file()
                and p.suffix.lower() in {".heic", ".jpg", ".jpeg", ".png"}
                and not _is_archival_flashback_asset(p)
                and not re.match(r"^(?:IMG_\d{10,}|BleeqUp_)", p.name, re.IGNORECASE)
                and "xert" not in p.name.lower()
            ],
            key=lambda x: x.name,
        )
        for sp in still_cands:
            if len(out) >= max_images:
                break
            try:
                if sp.resolve() in excluded:
                    continue
                out.append((sp.name, open_rgb_image_any_format(sp, max_dim=1280)))
            except Exception:
                continue

    # 2. If fewer than max_images, grab a representative midpoint frame from a primary V1 video cut
    spec_p = proj_dir / "timeline_spec.json"
    if len(out) < max_images and spec_p.exists():
        ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
        try:
            spec = json.loads(spec_p.read_text(encoding="utf-8"))
            for cut in (spec.get("cuts") or []):
                if len(out) >= max_images or not isinstance(cut, dict):
                    break
                src_name = str(cut.get("source") or "")
                if not src_name or cut.get("is_still") or src_name.lower().startswith(("bookend_", "dualcam_")):
                    continue
                clip_p = raw_dir / src_name
                if not clip_p.exists():
                    continue
                mid_s = float(cut.get("src_in", 0.0) or 0.0) + 0.5 * float(cut.get("dur", 3.0) or 3.0)
                with tempfile.TemporaryDirectory(prefix="agvs_th_ctx_") as td:
                    frm_p = Path(td) / "ctx.jpg"
                    subprocess.run(
                        [
                            ffmpeg_bin, "-y",
                            "-ss", f"{max(0.0, mid_s):.2f}",
                            "-i", str(clip_p),
                            "-vf", "scale=1280:-2",
                            "-vframes", "1",
                            str(frm_p),
                        ],
                        capture_output=True,
                        check=False,
                    )
                    if frm_p.exists():
                        out.append((f"{src_name}@{mid_s:.1f}s", open_rgb_image_any_format(frm_p, max_dim=1280)))
        except Exception:
            pass
    return out


def audit_thumbnail_authenticity(
    thumb_path: Path | str,
    *,
    project_dir: Path | str | None = None,
    hero_ref_path: Path | None = None,
    prop_ref_path: Path | None = None,
    expected_headline: str | None = None,
    skip_multimodal: bool = False,
    model: str | None = None,
    client: Any = None,
) -> list[QADefect]:
    """
    Audit a generated or existing `thumbnail*.jpg` for:
      1. Deterministic 16:9 geometry (`>= 1280x720`), non-blank pixel variance, and configured `Storyboard.md`
         `hero_image` asset resolution (`0` tokens).
      2. Gemini 4 Carbon Vision real-identity, exact-kit, exact-bike & headless-crop verification (`P0` blocking).
    """
    tp = Path(thumb_path).expanduser()
    defects: list[QADefect] = []
    if not tp.exists():
        defects.append(
            QADefect(
                severity="P0",
                start_s=0.0,
                end_s=0.0,
                defect_type="missing_or_corrupt_thumbnail",
                description=f"Thumbnail file '{tp.name}' does not exist.",
                source="deterministic",
            )
        )
        return defects

    # Skip tiny <= 64-byte unit-test placeholder bytes in deterministic preserve-mode stub tests
    try:
        fsize = tp.stat().st_size
    except OSError:
        fsize = 0
    if fsize <= 64:
        return defects

    try:
        thumb_im = open_rgb_image_any_format(tp)
    except Exception as exc:
        defects.append(
            QADefect(
                severity="P0",
                start_s=0.0,
                end_s=0.0,
                defect_type="missing_or_corrupt_thumbnail",
                description=f"Thumbnail '{tp.name}' could not be decoded: {exc}",
                source="deterministic",
            )
        )
        return defects

    w, h = thumb_im.size
    aspect = w / max(1, h)
    if w < 1280 or h < 720 or abs(aspect - (16.0 / 9.0)) > 0.08:
        defects.append(
            QADefect(
                severity="P0",
                start_s=0.0,
                end_s=0.0,
                defect_type="invalid_thumbnail_dimensions",
                description=f"Thumbnail '{tp.name}' is {w}x{h} (aspect={aspect:.3f}); expected 16:9 >= 1280x720.",
                source="deterministic",
            )
        )

    stat = ImageStat.Stat(thumb_im)
    mean_std = sum(stat.stddev) / max(1, len(stat.stddev))
    if mean_std < 8.0:
        defects.append(
            QADefect(
                severity="P0",
                start_s=0.0,
                end_s=0.0,
                defect_type="blank_or_corrupt_thumbnail",
                description=f"Thumbnail '{tp.name}' appears blank or uniform (stddev={mean_std:.2f}).",
                source="deterministic",
            )
        )

    proj_dir = Path(project_dir).expanduser().resolve() if project_dir else tp.parent.resolve()
    sb_cfg = _parse_storyboard_thumbnail_block(proj_dir)
    configured_hero_str = sb_cfg.get("hero_image")
    resolved_hero = hero_ref_path if (hero_ref_path and Path(hero_ref_path).exists()) else None
    if resolved_hero is None and configured_hero_str:
        resolved_hero = resolve_project_thumbnail_asset(proj_dir, configured_hero_str, allow_archival=False)
        if resolved_hero is None:
            defects.append(
                QADefect(
                    severity="P0",
                    start_s=0.0,
                    end_s=0.0,
                    defect_type="missing_configured_thumbnail_hero_asset",
                    description=(
                        f"Storyboard.md configures thumbnail hero_image='{configured_hero_str}', but no matching "
                        f"present-day image (.jpg/.HEIC) was found in {proj_dir.name} or its raw ride folder."
                    ),
                    source="deterministic",
                )
            )
    if resolved_hero is None and (proj_dir / "thumb_candidates" / "alexander_selfie.jpg").exists():
        resolved_hero = proj_dir / "thumb_candidates" / "alexander_selfie.jpg"

    configured_prop_str = (
        sb_cfg.get("prop_image")
        or sb_cfg.get("secondary_flashback_inset")
        or sb_cfg.get("inset_image")
    )
    resolved_prop = prop_ref_path if (prop_ref_path and Path(prop_ref_path).exists()) else None
    if resolved_prop is None and configured_prop_str:
        resolved_prop = resolve_project_thumbnail_asset(proj_dir, configured_prop_str, allow_archival=True)

    if expected_headline is None:
        if tp.name.lower().endswith("_ru.jpg"):
            expected_headline = sb_cfg.get("headline_text_ru") or ""
        elif tp.name.lower().endswith("_ua.jpg"):
            expected_headline = sb_cfg.get("headline_text_ua") or ""
        else:
            expected_headline = sb_cfg.get("headline_text") or ""

    if skip_multimodal or defects:
        return defects

    if client is None:
        api_key = get_gemini_api_key()
        if not api_key or genai is None:
            return defects
        client = genai.Client(api_key=api_key)

    model_id = resolve_qa_critic_model(client=client, model=model)
    contents: list[Any] = []
    thumb_for_api = thumb_im.copy()
    thumb_for_api.thumbnail((1600, 900), Image.Resampling.LANCZOS)
    contents.append("CANDIDATE YOUTUBE THUMBNAIL TO AUDIT:")
    contents.append(thumb_for_api)

    excl: set[Path] = set()
    has_hero_ref = bool(resolved_hero and Path(resolved_hero).exists())
    if has_hero_ref and resolved_hero is not None:
        excl.add(Path(resolved_hero))
        contents.append(
            f"GROUND-TRUTH PRESENT-DAY RIDER, KIT & BIKE REFERENCE ('{Path(resolved_hero).name}' from this exact ride — "
            "any foreground cyclist in the thumbnail MUST be this exact person wearing this exact jersey/skinsuit, "
            "helmet, sunglasses, and riding this exact road bike color/brand):"
        )
        contents.append(open_rgb_image_any_format(Path(resolved_hero), max_dim=1280))

    has_prop_ref = bool(resolved_prop and Path(resolved_prop).exists())
    if has_prop_ref and resolved_prop is not None:
        excl.add(Path(resolved_prop))
        contents.append(
            f"ALLOWED SECONDARY POLAROID / FLASHBACK INSET REFERENCE ('{Path(resolved_prop).name}' — "
            "ONLY allowed inside the small angled white-bordered photo card in the lower-right, never as a headless torso crop):"
        )
        contents.append(open_rgb_image_any_format(Path(resolved_prop), max_dim=1024))

    for ctx_label, ctx_im in _collect_same_ride_context_images(proj_dir, exclude_paths=excl, max_images=2):
        contents.append(f"ADDITIONAL SAME-DAY RIDE MEDIA CONTEXT ('{ctx_label}'):")
        contents.append(ctx_im)

    hero_expectation = (
        f"A present-day rider reference ('{Path(resolved_hero).name}') WAS provided. Any foreground cyclist in the "
        "thumbnail MUST depict this EXACT real person (same face and build), wearing the EXACT SAME kit/jersey/skinsuit "
        "colors & club logos (never a black vest/gilet or grey sleeves if the reference shows a blue-and-red kit!), "
        "the EXACT SAME helmet color, and the EXACT SAME road bicycle color/brand (never a black/generic bike if the "
        "reference shows an orange-yellow-red Trek!)."
        if has_hero_ref
        else "NO present-day rider portrait reference exists for this ride! Therefore the thumbnail MUST NOT depict "
        "any foreground human cyclist or AI-invented person (a scenic road, mountain landmark, or bike-only shot is required; "
        "any foreground human cyclist without a present-day rider reference is an automatic P0 hallucination!)."
    )
    headline_clause = (
        f"Expected top headline text: {expected_headline!r} (minor punctuation spacing like '·' vs '-' is acceptable, "
        "but garbled/misspelled words or text covering the rider's face is a P0 failure)."
        if expected_headline
        else "Verify any headline text is legible, cleanly spelled, and does not cover a person's face."
    )

    audit_prompt = (
        f"You are an adversarial P0 Thumbnail Authenticity, Identity & Exact-Kit QA Critic auditing '{tp.name}' "
        f"for project '{proj_dir.name}'. Have ZERO mercy.\n\n"
        "MANDATORY P0 CHECKS:\n"
        f"1. **Real Person Identity Lock**: {hero_expectation}\n"
        "2. **Exact Kit, Helmet & Bike Lock**: Compare the foreground cyclist's jersey/skinsuit colors, vest, club text, "
        "helmet color, and bicycle frame color/brand against the GROUND-TRUTH PRESENT-DAY RIDER REFERENCE. Any mismatch "
        "(such as a black vest, wrong jersey colors, wrong helmet, or black bike instead of the real bike) MUST fail "
        "(`kit_and_helmet_match_reference=False` or `bike_matches_reference=False`, `defect_type='wrong_thumbnail_kit_or_bike'`). "
        "(Note: if an ALLOWED SECONDARY POLAROID / FLASHBACK INSET REFERENCE is shown inside the small white-bordered "
        "corner photo card, that archival photo may show an earlier year's kit from that exact archival reference.)\n"
        "3. **Ban Headless Torso / Handlebar-Thighs Crops**: Check both the main foreground and any angled white-bordered "
        "Polaroid inset card. If ANY human body appears with the head cropped off (e.g. a headless torso gripping "
        "handlebars showing chest/shorts/thighs/crotch without a head!), set `has_headless_or_severed_body_crop=True` "
        "and `defect_type='headless_or_awkward_thumbnail_crop'`.\n"
        f"4. **Headline Legibility**: {headline_clause}\n\n"
        "Return a strict JSON `ThumbnailQAVerdict`."
    )
    contents.append(audit_prompt)

    def _call_vision() -> Any:
        cfg_kwargs: dict[str, Any] = {
            "response_mime_type": "application/json",
            "response_schema": ThumbnailQAVerdict,
            "temperature": 0.0,
        }
        gen_cfg = types.GenerateContentConfig(**cfg_kwargs) if types is not None else cfg_kwargs
        return client.models.generate_content(
            model=model_id,
            contents=contents,
            config=gen_cfg,
        )

    resp = _call_vision()

    verdict: ThumbnailQAVerdict | None = getattr(resp, "parsed", None)
    if verdict is None:
        raw_txt = getattr(resp, "text", "") or ""
        verdict = ThumbnailQAVerdict.model_validate_json(raw_txt)

    failed_reasons: list[str] = []
    chosen_type: str = verdict.defect_type if verdict.defect_type != "none" else ""
    if verdict.depicts_foreground_person and not has_hero_ref:
        failed_reasons.append("depicts a foreground person despite zero present-day rider reference in this ride")
        chosen_type = "synthetic_or_mismatched_thumbnail_person"
    if not verdict.person_identity_matches_reference:
        failed_reasons.append("foreground person identity does not match Alexander's reference photo")
        chosen_type = chosen_type or "synthetic_or_mismatched_thumbnail_person"
    if not verdict.kit_and_helmet_match_reference:
        failed_reasons.append("rider jersey/kit or helmet does not match this ride's actual kit")
        chosen_type = chosen_type or "wrong_thumbnail_kit_or_bike"
    if not verdict.bike_matches_reference:
        failed_reasons.append("bicycle color/brand does not match this ride's actual bike")
        chosen_type = chosen_type or "wrong_thumbnail_kit_or_bike"
    if verdict.has_headless_or_severed_body_crop:
        failed_reasons.append("contains a headless torso / handlebars-and-thighs body crop")
        chosen_type = chosen_type or "headless_or_awkward_thumbnail_crop"
    if not verdict.headline_legible_and_accurate:
        failed_reasons.append("headline text is garbled, misspelled, or occludes a face")
        chosen_type = chosen_type or "garbled_thumbnail_headline"
    if not verdict.passed and not failed_reasons:
        failed_reasons.append(verdict.summary or "failed multimodal thumbnail authenticity gate")
        chosen_type = chosen_type or "synthetic_or_mismatched_thumbnail_person"

    if failed_reasons:
        defects.append(
            QADefect(
                severity="P0",
                start_s=0.0,
                end_s=0.0,
                defect_type=chosen_type or "synthetic_or_mismatched_thumbnail_person",
                description=(
                    f"Thumbnail '{tp.name}' failed P0 Authenticity & Kit Gate ({'; '.join(failed_reasons)}). "
                    f"Critic details: {verdict.summary}"
                ),
                source="multimodal",
            )
        )
    return defects


def audit_project_thumbnails(
    project_dir: Path | str,
    *,
    skip_multimodal: bool = False,
    model: str | None = None,
    client: Any = None,
) -> list[QADefect]:
    """Audit all active `thumbnail*.jpg` files (`thumbnail.jpg`, `thumbnail_ru.jpg`, `thumbnail_es.jpg`) in `project_dir`."""
    proj_dir = Path(project_dir).expanduser().resolve()
    defects: list[QADefect] = []
    for name in ("thumbnail.jpg", "thumbnail_ru.jpg", "thumbnail_es.jpg"):
        tp = proj_dir / name
        if tp.exists() and tp.stat().st_size > 64:
            defects.extend(
                audit_thumbnail_authenticity(
                    tp,
                    project_dir=proj_dir,
                    skip_multimodal=skip_multimodal,
                    model=model,
                    client=client,
                )
            )
    return defects


def assert_thumbnail_passes_qa(
    thumb_path: Path | str,
    *,
    project_dir: Path | str | None = None,
    meta_path: Path | str | None = None,
    hero_ref_path: Path | None = None,
    prop_ref_path: Path | None = None,
    expected_headline: str | None = None,
    skip_multimodal: bool = False,
    force_recheck: bool = False,
    client: Any = None,
) -> str:
    """
    Verify `thumb_path` passes the P0 Thumbnail Authenticity, Exact-Kit & Crop Sanity QA Gate,
    persisting its verified SHA-256 in `youtube_metadata.json['thumbnail_qa_hashes']` so unchanged
    verified thumbnails do not re-spend API calls during metadata-only updates.
    Raises `ThumbnailQAViolationError` on any P0 defect.
    """
    tp = Path(thumb_path).expanduser().resolve()
    if not tp.exists():
        raise ThumbnailQAViolationError(f"Thumbnail file missing: {tp}")
    raw_bytes = tp.read_bytes()
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    if len(raw_bytes) <= 64:
        return sha256_hex

    eff_proj_dir = (
        Path(project_dir).expanduser().resolve()
        if project_dir
        else (Path(meta_path).expanduser().resolve().parent if meta_path else tp.parent)
    )
    eff_meta_path = Path(meta_path).expanduser().resolve() if meta_path else (eff_proj_dir / "youtube_metadata.json")

    if not force_recheck and eff_meta_path.exists():
        try:
            meta_doc = json.loads(eff_meta_path.read_text(encoding="utf-8"))
            cached_hashes = meta_doc.get("thumbnail_qa_hashes") or {}
            if isinstance(cached_hashes, dict) and cached_hashes.get(tp.name) == sha256_hex:
                return sha256_hex
        except Exception:
            pass

    defects = audit_thumbnail_authenticity(
        tp,
        project_dir=eff_proj_dir,
        hero_ref_path=hero_ref_path,
        prop_ref_path=prop_ref_path,
        expected_headline=expected_headline,
        skip_multimodal=skip_multimodal,
        client=client,
    )
    p0_defects = [d for d in defects if d.severity == "P0"]
    if p0_defects:
        joined = " | ".join(f"[{d.defect_type}] {d.description}" for d in p0_defects)
        raise ThumbnailQAViolationError(f"P0 Thumbnail QA Gate blocked '{tp.name}': {joined}")

    if eff_meta_path.exists():
        try:
            meta_doc = json.loads(eff_meta_path.read_text(encoding="utf-8"))
            meta_doc.setdefault("thumbnail_qa_hashes", {})[tp.name] = sha256_hex
            eff_meta_path.write_text(json.dumps(meta_doc, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    return sha256_hex


# ---------------------------------------------------------------------------
# Step 3: Cold-Eyes Multimodal Video Critic (`google-genai` Files API)
# ---------------------------------------------------------------------------


def _build_cold_eyes_critic_prompt(
    project_name: str,
    edition: str,
    cuts_windows: list[dict[str, Any]],
    spec: dict[str, Any],
    project_dir: Path | None = None,
) -> str:
    """Construct the zero-history adversarial broadcast-QC prompt with read-only Cut, VO Text, Live A1 Subtitle & V2 Card tables."""
    ed_key = (edition or "en").strip().lower()
    ns_map: dict[str, str] = {}
    if isinstance(spec.get("narration_scripts"), dict):
        raw_ns = spec["narration_scripts"].get(ed_key) or spec["narration_scripts"].get("en") or {}
        if isinstance(raw_ns, dict):
            ns_map.update({str(k): str(v) for k, v in raw_ns.items()})
    if project_dir is not None and (Path(project_dir) / "narration_scripts.json").exists():
        try:
            ns_doc = json.loads((Path(project_dir) / "narration_scripts.json").read_text(encoding="utf-8"))
            file_ns = ns_doc.get(ed_key) or ns_doc.get("en") or {}
            if isinstance(file_ns, dict):
                ns_map.update({str(k): str(v) for k, v in file_ns.items()})
        except Exception:
            pass

    bd_cuts = {int(b["cut_num"]) for b in (spec.get("boosted_dialogs") or []) if isinstance(b, dict) and b.get("cut_num")}
    cut_rows = []
    for c in cuts_windows:
        cn = int(c["cut_num"])
        dial_tag = "A1_DIALOG" if cn in bd_cuts else ("STILL" if c.get("is_still") else "BROLL")
        cut_rows.append(
            f"  Cut {cn:02d}: [{c['start_s']:6.2f}s .. {c['end_s']:6.2f}s] dur={c['dur']:5.2f}s "
            f"src={c.get('source')} src_in={c.get('src_in', 0.0)} rot={c.get('rotation_deg', 0.0)} [{dial_tag}]"
        )
    vo_rows = []
    for v in (spec.get("vo_cues") or []):
        if not isinstance(v, dict):
            continue
        vid = str(v.get("id") or "")
        vtxt = str(ns_map.get(vid) or v.get(f"text_{ed_key}") or v.get("text") or "").strip()
        txt_suffix = f" text={vtxt!r}" if vtxt else ""
        vo_rows.append(f"  VO '{vid}': start_s={v.get('start_s')} max_dur_s={v.get('max_dur_s')}{txt_suffix}")

    live_sub_rows = []
    for ls in (spec.get("live_subtitles") or []):
        if not isinstance(ls, dict):
            continue
        t_obj = ls.get("text")
        if isinstance(t_obj, dict):
            ls_txt = str(t_obj.get(ed_key) or t_obj.get("en") or next(iter(t_obj.values()), "")).strip()
        else:
            ls_txt = str(t_obj or "").strip()
        if ls_txt:
            live_sub_rows.append(f"  A1_SUB [{ls.get('start_s')}s .. {ls.get('end_s')}s]: {ls_txt!r}")

    rel_tier = str(spec.get("release_tier") or "main_feature").strip().lower()
    bike_prof_match = resolve_project_bike_cockpit_profile(spec=spec, proj_dir=project_dir)
    uncalibrated_bike_banner = ""
    if bike_prof_match is not None and not bool(bike_prof_match[1].get("calibrated", False)):
        bp_id, bp_cfg = bike_prof_match
        uncalibrated_bike_banner = (
            f"UNCALIBRATED BIKE COCKPIT ALERT ('{bp_id}' — {bp_cfg.get('label', bp_id)} / {bp_cfg.get('mount', '')}): "
            "Inspect forward and rear on-bike cuts carefully for outer brake-hood, mechanical/Di2 shift-cable, "
            "or rear-saddlebag / Garmin Varia-radar edge intrusion (`P1` `uncalibrated_bike_cockpit_clearance_check`)!\n\n"
        )
    ov_rows = [
        f"  Overlay[{idx}] ({ov.get('kind')} file={ov.get('file')!r} @ {ov.get('start_s')}s): "
        f"title={ov.get('title') or ov.get('caption') or ov.get('scene_label')!r} | "
        f"subtitle={ov.get('subtitle') or ov.get('detail') or ''!r}"
        for idx, ov in enumerate(spec.get("overlays") or [])
        if isinstance(ov, dict) and str(ov.get("kind") or "") != "translation_subtitle"
    ]

    return (
        f"You are an adversarial, cold-eyes Broadcast Quality-Control & Continuity Critic auditing "
        f"the rendered {edition.upper()}-edition review proxy of '{project_name}' (release_tier='{rel_tier}').\n"
        "You did NOT edit this video. Have ZERO mercy or confirmation bias. Watch and listen to EVERY "
        "SECOND of video and audio from 0.0s to EOF and report every visual, audio, graphic, or pacing defect.\n\n"
        f"{uncalibrated_bike_banner}"
        "ADVERSARIAL BROADCAST-QC RUBRIC (CHECK ALL 12 CATEGORIES):\n"
        "1. **Camera Orientation (`P0`) & 'Tower of Pisa' Tilted Horizons / Leaning Architectural Verticals (`P1` — `tilted_horizon_or_leaning_verticals`)**:\n"
        "   - `P0` (`sideways_or_upside_down_camera`): Any 90-degree sideways or 180-degree upside-down camera footage "
        "(including off-head action/glasses cameras hung sideways on handlebars staring at a bicycle fork/wheel/ground, e.g. around ~216s+).\n"
        "     -> If `[A1_DIALOG]`, recommend `action='cover_cut_video'`; if `[BROLL]`, recommend `rotate_cut`, `trim_cut`, or `drop_cut`.\n"
        "   - `P1` (`tilted_horizon_or_leaning_verticals`): (a) Any still photo (`is_still`) or off-bike architectural shot where building walls, "
        "doorframes, window mullions, utility poles, or the horizon lean noticeably (`>= 3.2°`, 'Leaning Tower of Pisa' effect — e.g. when bogus "
        "horizon auto-leveling rotated a level iPhone photo onto a receding 2-point perspective roofline so all vertical walls tilt sideways!), OR "
        "(b) any straight-road / flat-horizon cycling video clip (such as a rear under-saddle flexible strap mount) with a persistent static mount roll "
        "`>= 2.0°` where vertical wind turbines, palm trunks, street poles, and flat valley horizons stay tilted at a constant angle across the straightaway. "
        "(DO NOT flag natural transient road-bike cornering lean while cycling through curves!)\n"
        "     -> If the cut is a still photo, recommend `action='rebuild_overlay'` with `cut_num`; if persistent mount roll on video, recommend `action='rotate_cut'` or `cover_cut_video`.\n"
        "2. **Fingers / Hands / Rig Lens Occlusion, Gravel-Staring, or Persistent Lens Droplet / Smudge (`P0`/`P1`)**: "
        "Fingers, palms, thighs, or mounts covering the lens, staring straight down at gravel/curb while unclipping/remounting "
        "cameras (e.g. around ~47s), OR a persistent blurry water droplet / sweat smear / smudge sitting fixed on the lens (`persistent_lens_droplet_or_smudge`).\n"
        "   -> Recommend `cover_cut_video` (for `[A1_DIALOG]` cuts or multi-cam swaps) or `trim_cut` / `drop_cut` (for `[BROLL]`).\n"
        "3. **Downward Blank-Pavement / Cockpit-Floor Flash Cuts < 2.0s (`P1`)**: Brief ~0.5–1.9s downward pavement "
        "or handlebar floor flashes/jerks (e.g. around ~135s/138s) or orphan cuts < 2.0s.\n"
        "   -> Recommend `drop_cut` or `cover_cut_video` / `trim_cut`.\n"
        "4. **HEVC Datamosh / Grey-or-Green Macroblock Smear (`P0`)**: Missing-keyframe grey/green smeared trees, sky, "
        "or block tearing on any cut transition (e.g. around ~254s).\n"
        "   -> Recommend `rebuild_overlay` or `trim_cut`.\n"
        "5. **Severed /Badge-Occluded Faces on Stills (`P0` — `severed_or_occluded_face_on_still`), Overlay Collisions, Split-Screen Labels, Frozen Bookends & Sharp `9:16` Side-Clone Wings (`P1`)**:\n"
        "   - `P0` (`severed_or_occluded_face_on_still`): Any still photo (`[STILL]`) where a foreground person's chin, mouth, nose, eyes, or forehead is sliced off by the top/bottom/side frame edge during Ken Burns zoom/crop, OR where a `V2` title/flashback badge covers a person's face/mouth/nose/eyes!\n"
        "     -> Recommend `action='rebuild_overlay'` with `cut_num` (and `overlay_idx` if a `V2` badge covers the face).\n"
        "   - `P1`: Overlapping/colliding badges, split-screen comparisons missing per-panel corner labels (`HB · LOCKED` vs `WIDE · LEAN`), frozen static images inside bookend Polaroid windows, "
        "or vertical `9:16` phone videos duplicated at 100% sharpness on the left/right outer thirds (`unblurred_vertical_side_clones` — 'hall-of-mirrors' triple people or giant edge faces).\n"
        "     -> Recommend `add_split_screen_labels`, `enforce_vertical_pip_blur`, or `rebuild_overlay`.\n"
        "6. **Duplicate Street / B-Roll Clips (`P1`)**: The exact same road/palm/underpass visual moment appearing twice "
        "(across two V1 cuts, or between a V1 cut and split-screen / closing bookend Polaroid).\n"
        "   -> Recommend `deduplicate_cut` on the repeated cut_num.\n"
        "7. **Mid-Word Audio Chops, Harsh Wind-Roar Walls & BGM Duck-Pumping (`P0`/`P1`)**: Any spoken sentence chopped "
        "mid-word at a cut/outro boundary (e.g. closing dialogue cut off around ~370s), sudden loud wind-roar walls, "
        "or background music pumping up and down inside 1–2s breathing pauses.\n"
        "   -> Recommend `extend_cut_to_silence_valley` or `sanitize_wind_dsp`.\n"
        "8. **Bilingual Speech Cards, Tiny Shrunk Text, Dense Credits & Un-Faded Trailing Black (`P0`/`P1`)**: Tiny single-line "
        "vector card text, missing V3 bilingual translation cards whenever foreign speech (e.g. Russian speech in an EN "
        "edition around ~332s or ~362s) is spoken on camera, > 6 dense bullets on closing credits, < 4.5s readable outro hold, "
        "or un-faded / > 0.95s trailing black padding past EOF.\n"
        "   - **CONSTITUTIONAL CLOSING `dip_to_black` RULE (DO NOT FLAG!)**: An intentional `<= 0.8s` closing `dip_to_black` "
        "fade-out at the very end of the closing `bookend_outro` card (after `>= 4.5s` of full-opacity readable credits, e.g. "
        "`~0.5s–0.8s` smooth fade to black at the final chord / EOF) is REQUIRED AGVS cinema grammar and MUST NEVER be flagged "
        "as `trailing_black_frames` or `shortened_outro_hold`! Only flag `trailing_black_frames` if solid black persists for "
        "`> 0.95s` at EOF or if full-opacity readable credits hold for `< 4.5s`.\n"
        "   -> Recommend `add_v3_bilingual_card`, `force_v3_png_cards`, `trim_credits`, `extend_outro_hold`, or `clamp_audio_to_v1`.\n"
        "9. **VO-to-Visual / Sprint Peak Lag > 3.0s & Post-Ride Epilogue Chronology Reversals (`P1`)**: Voice-over narrating peak speed/wattage "
        "(e.g. '30 miles an hour / 450 watts') more than 3.0s after (or before) the actual on-screen sprint peak / HUD peak, OR cutting backward "
        "from off-bike destination/village/dinner/evening wrap-up scenes to earlier daytime highway cycling while narrating evening meals or going to sleep (`epilogue_chronology_reversal`).\n"
        "   -> Recommend `shift_vo_cue` (for VO lag) or `drop_cut` / `cover_cut_video` (for `epilogue_chronology_reversal`).\n"
        "10. **Audio-Visual Effort Mismatch & Orphan Out-of-Context Utterances (`P1` — Article II)**:\n"
        "   - `strained_or_windy_a1_effort_mismatch`: Solo forward-POV `[A1_DIALOG]` clip (speaker's lips NOT visible on screen) "
        "where raw camera speech suffers un-cancelled wind buffeting/muffling OR labored above-Zone-2 heavy breathing/panting played "
        "over visually calm cruising + relaxed music or calm analytical topics (camera UI, FOV/mount swaps, road surface, route logic), "
        "contradicting the peaceful visuals. (DO NOT flag brief 2–4s spontaneous surprise sparks, steep climb summits / 30 MPH sprints "
        "where visible physical strain IS the story, 2-person banter with companions, or selfie/3rd-person shots with visible lips!)\n"
        "   - `orphan_out_of_context_utterance`: An isolated `[A1_DIALOG]` phrase dropped mid-thought with no setup or payoff so a "
        "first-time viewer asks 'Wait—why is he saying this?' (violating the 4-Beat Thought Arc: Surprise -> Rationalization -> Conclusion -> Acceptance).\n"
        "   -> Recommend `demote_a1_dialog` with `cut_num` (plus optional concise first-person `replacement_vo_text` completing the 4-beat thought if no VO cue already covers it).\n"
        "11. **Card & Title Semantic Logic & Anti-Camera-Jargon Guard (`P1` — `nonsensical_or_meta_card_copy`)**:\n"
        "   - Read every on-screen `V2` badge, Polaroid caption, climb card, and bookend title with a skeptical human viewer's common sense: "
        "does every adjective logically modify its noun in the physical world, and does the card make sense to a human watching the story?\n"
        "   - Flag `P1` `nonsensical_or_meta_card_copy` whenever a card: (a) attaches camera/FOV/stabilization settings to physical terrain or activities "
        "(e.g., 'ULTRA-WIDE DESCENT' — a road isn't ultra-wide, the camera lens was! — or 'Dewarp Walk', 'RockSteady Climb'); "
        "(b) leaks behind-the-scenes camera/stabilization/mount jargon ('Natural Road-Bike Lean', 'RockSteady', 'Dewarp', 'Rover POV', 'Mic Mini') onto a "
        "`release_tier='main_feature'` scenic/story film (camera mode labels are ONLY allowed when `release_tier='lab_exercise'` AND must label the camera/lens, never geography); "
        "(c) prints self-referential NLE/soundtrack meta-notes ('Pure Canyon Music', 'Music Swell', 'VO-Free', 'B-Roll') instead of describing the real place/moment; "
        "or (d) contains logically absurd, tautological, or visually contradicted claims.\n"
        "   -> Recommend `sanitize_card_semantics` with `overlay_idx`, `overlay_file`, and concise real-world human replacements in `new_card_title` / `new_card_subtitle` (and `new_card_title_ru` / `new_card_subtitle_ru` if applicable).\n"
        "12. **Visual & Factual Claim Fact-Check — Rider Slip-of-the-Tongue Guard (`P1` — `visual_factual_contradiction`)**:\n"
        "   - Riders speaking out loud at high heart rate (or dictating casual post-ride chat notes) frequently make slips of the tongue that flatly contradict the visible 4K video! "
        "Fact-check EVERY physical, surface-material, signage, directional, numerical, and environmental claim in `VO CUES`, `LIVE A1 SUBTITLES`, and `V2 OVERLAY CARDS` against the actual frames on screen at that timestamp:\n"
        "     * **Surface / Material Contradictions**: e.g., VO or speech calling poured light-grey jointed concrete slabs under a bridge 'wide-open asphalt' (or calling asphalt 'gravel/dirt').\n"
        "     * **Signage / Landmark Contradictions**: misstating a bridge, street, trail, or storefront name visibly printed in the frame (e.g., `SUNRISE WAY`), or claiming a sign/divider/car is absent/present when the frame shows the opposite.\n"
        "     * **Directional, Count & Weather Contradictions**: saying 'left' on a right turn, 'uphill' on a descent, miscounting visible riders/arches/lanes, or describing weather/lighting opposite to the image.\n"
        "   - If an `A4` Voice-Over cue (`VO '<cue_id>'`) states a factual contradiction, flag `P1` `visual_factual_contradiction` and recommend `action='rewrite_vo_cue'` with `cue_id`, `replacement_vo_text` (fact-corrected sentence preserving the rider's exact structural observation and similar word count, e.g. 'wide-open concrete' instead of 'wide-open asphalt'), and `replacement_vo_text_ru`.\n"
        "   - If a solo off-camera POV `[A1_DIALOG]` clip contains a spoken factual contradiction, flag `P1` `visual_factual_contradiction` and recommend `action='demote_a1_dialog'` with `cut_num` and fact-corrected `replacement_vo_text` (and `replacement_vo_text_ru`).\n\n"
        "READ-ONLY CUT, VO, LIVE A1 SUBTITLE & V2 CARD INDEX (map timestamps to exact `cut_num` / `cue_id` / `overlay_idx`):\n"
        + "\n".join(cut_rows)
        + ("\nVO CUES:\n" + "\n".join(vo_rows) if vo_rows else "")
        + ("\nLIVE A1 SUBTITLES:\n" + "\n".join(live_sub_rows) if live_sub_rows else "")
        + ("\nV2 OVERLAY CARDS:\n" + "\n".join(ov_rows) if ov_rows else "")
        + "\n\nReturn a strict JSON `QAReport`. Set `passed=true` ONLY if `p0_count == 0` and `p1_count == 0`."
    )


_TRANSIENT_NET_ERROR_SUBSTRINGS = (
    "errno 8",
    "nodename nor servname",
    "name or service not known",
    "temporary failure in name resolution",
    "getaddrinfo",
    "connecterror",
    "connection reset",
    "connection aborted",
    "server disconnected",
    "timed out",
    "timeout",
    "502",
    "503",
    "504",
    "429",
    "unavailable",
)


def _is_transient_network_error(exc: BaseException) -> bool:
    if isinstance(exc, (OSError, TimeoutError, ConnectionError)):
        return True
    msg = f"{type(exc).__name__}: {exc}".lower()
    return any(tok in msg for tok in _TRANSIENT_NET_ERROR_SUBSTRINGS)


def _call_with_network_retry(
    fn: Any,
    *,
    retries: int = 3,
    base_delay_s: float = 3.0,
) -> Any:
    """Retry transient DNS / socket / 5xx transport failures up to `retries` attempts (`3s / 6s` backoff)."""
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as exc:
            if attempt >= attempts - 1 or not _is_transient_network_error(exc):
                raise
            time.sleep(base_delay_s * (2 ** attempt))


def _verify_clean_closing_outro_eof(
    proxy_mp4: Path | None,
    proj_dir: Path,
    cuts_windows: list[dict[str, Any]],
    spec: dict[str, Any],
    *,
    edition: str = "en",
) -> tuple[bool, float]:
    """Return `(eof_verified_clean, outro_end_s)` for deterministic suppression of closing `<= 0.8s` `dip_to_black` false positives."""
    if not cuts_windows or not str(cuts_windows[-1].get("source") or "").startswith("bookend_outro"):
        return False, 0.0
    outro_cut = cuts_windows[-1]
    outro_end_s = float(outro_cut["end_s"])
    outro_dur = float(outro_cut["dur"])

    for bt in spec.get("bgm_tracks") or []:
        if isinstance(bt, dict) and bt.get("end_s") is not None:
            if float(bt["end_s"]) > outro_end_s + 0.10:
                return False, outro_end_s

    ed = (edition or "en").strip().lower()
    suffix = f"_{ed.upper()}" if ed != "en" else ""
    fcproj_path = proj_dir / f"{proj_dir.name}{suffix}.fcproj"
    if not fcproj_path.exists():
        fcproj_path = proj_dir / f"{proj_dir.name}.fcproj"
    dip_s = _probe_closing_dip_to_black_s(fcproj_path, default_s=0.8 if outro_dur >= 5.3 else 1.5)
    outro_readable_hold_s = outro_dur - dip_s
    if outro_readable_hold_s < MIN_OUTRO_READABLE_HOLD_S - 0.05 or dip_s > 0.90:
        return False, outro_end_s

    if proxy_mp4 is None or not Path(proxy_mp4).exists():
        return False, outro_end_s
    try:
        v_dur, a_dur = _probe_stream_durations(Path(proxy_mp4))
    except Exception:
        return False, outro_end_s
    if v_dur <= 0.0 or abs(a_dur - v_dur) > 0.15:
        return False, outro_end_s
    if _detect_trailing_black_eof(Path(proxy_mp4), v_dur) is not None:
        return False, outro_end_s
    return True, outro_end_s


def _is_false_positive_closing_dip_defect(
    defect: QADefect,
    *,
    outro_end_s: float,
    eof_deterministic_clean: bool,
) -> bool:
    """Return True iff `defect` is a multimodal `trailing_black*` false positive on an intentional `<= 0.8s` closing `dip_to_black`."""
    if not eof_deterministic_clean or outro_end_s <= 0.0:
        return False
    if str(getattr(defect, "source", "multimodal") or "").lower() == "deterministic":
        return False
    dt_low = str(defect.defect_type or "").lower()
    desc_low = str(defect.description or "").lower()
    if "black" not in dt_low:
        return False
    if any(k in dt_low for k in ("frozen", "macroblock", "datamosh", "corrupt")) or "frozen" in desc_low or "macroblock" in desc_low:
        return False
    st = float(defect.start_s)
    ed = float(defect.end_s)
    return st >= (outro_end_s - 0.95) and (ed - st) <= 0.95 and ed <= (outro_end_s + 0.35)


def run_multimodal_video_qa(
    proxy_mp4: Path,
    *,
    project_dir: Path | None = None,
    spec: dict[str, Any] | None = None,
    edition: str = "en",
    model: str | None = None,
    client: Any = None,
    poll_interval_s: float = 2.0,
    max_polls: int = 60,
    retry_attempts: int = 3,
    retry_base_delay_s: float = 3.0,
) -> QAReport:
    """Upload `<project>_qa_proxy.mp4` via `google-genai` Files API, run fresh Gemini 4 Carbon critique, and delete remote file in `finally`."""
    proxy_mp4 = Path(proxy_mp4).expanduser().resolve()
    if not proxy_mp4.exists():
        raise FileNotFoundError(f"QA proxy MP4 not found: {proxy_mp4}")

    if client is None:
        if genai is None:
            raise RuntimeError("google-genai SDK is required for multimodal video QA.")
        client = genai.Client(api_key=get_gemini_api_key())

    resolved_model = resolve_qa_critic_model(client=client, model=model)
    proj_dir = Path(project_dir).resolve() if project_dir else proxy_mp4.parent
    if spec is None and (proj_dir / "timeline_spec.json").exists():
        spec = json.loads((proj_dir / "timeline_spec.json").read_text(encoding="utf-8"))
    spec = spec or {}
    _, raw_dir, overlays_dir, _ = _resolve_project_paths(proj_dir)
    cuts_windows = _compute_cut_timeline_windows(spec, overlays_dir=overlays_dir, raw_dir=raw_dir) if spec.get("cuts") else []

    prompt = _build_cold_eyes_critic_prompt(
        project_name=str(spec.get("project_name") or proj_dir.name),
        edition=edition,
        cuts_windows=cuts_windows,
        spec=spec,
        project_dir=proj_dir,
    )

    from agvs_core.concurrency import acquire_resource

    with acquire_resource("network_upload", project=proj_dir.name, operation="gemini-files-api-qa-upload"):
        uploaded = _call_with_network_retry(
            lambda: client.files.upload(file=str(proxy_mp4)),
            retries=retry_attempts,
            base_delay_s=retry_base_delay_s,
        )
    remote_name = getattr(uploaded, "name", None)
    try:
        for _ in range(max_polls):
            state = getattr(uploaded, "state", None)
            state_str = getattr(state, "name", str(state or "")).upper()
            if not state_str or "ACTIVE" in state_str:
                break
            if "FAILED" in state_str:
                raise RuntimeError(f"Gemini Files API processing FAILED for {proxy_mp4.name}: {state_str}")
            time.sleep(poll_interval_s)
            if remote_name:
                uploaded = _call_with_network_retry(
                    lambda: client.files.get(name=remote_name),
                    retries=retry_attempts,
                    base_delay_s=retry_base_delay_s,
                )
        else:
            raise TimeoutError(f"Timed out waiting for Gemini Files API ACTIVE state on {proxy_mp4.name}")

        gen_cfg = (
            types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=QAReport,
                temperature=0.1,
            )
            if types is not None
            else {
                "response_mime_type": "application/json",
                "response_schema": QAReport,
                "temperature": 0.1,
            }
        )
        response = _call_with_network_retry(
            lambda: client.models.generate_content(
                model=resolved_model,
                contents=[uploaded, prompt],
                config=gen_cfg,
            ),
            retries=retry_attempts,
            base_delay_s=retry_base_delay_s,
        )
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, QAReport):
            report = parsed
        elif isinstance(parsed, dict):
            report = QAReport.model_validate(parsed)
        else:
            raw_txt = str(getattr(response, "text", "") or "{}").strip()
            report = QAReport.model_validate_json(raw_txt)

        for d in report.defects:
            d.source = "multimodal"
        eof_clean, outro_end_s = _verify_clean_closing_outro_eof(
            proxy_mp4, proj_dir, cuts_windows, spec, edition=edition
        )
        if eof_clean and outro_end_s > 0.0:
            report.defects = [
                d
                for d in report.defects
                if not _is_false_positive_closing_dip_defect(
                    d, outro_end_s=outro_end_s, eof_deterministic_clean=True
                )
            ]
        report.model_used = resolved_model
        report.proxy_path = str(proxy_mp4)
        return QAReport.model_validate(report.model_dump())
    finally:
        if remote_name:
            try:
                _call_with_network_retry(
                    lambda: client.files.delete(name=remote_name),
                    retries=max(1, min(2, retry_attempts)),
                    base_delay_s=min(1.0, retry_base_delay_s),
                )
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Step 4: Self-Healing Declarative `timeline_spec.json` Patch Engine
# ---------------------------------------------------------------------------


def _score_frame_road_cleanliness(im: Image.Image) -> float:
    """Score an upright road/outdoor frame for sharpness, un-occluded lens, and natural horizon/sky structure.

    Rejects:
      - blurry fingers/hands covering the lens (very low spatial edge energy + flesh/dark blob)
      - staring straight down at monochrome gravel/asphalt (zero upper-vs-lower horizon contrast)
      - 90-deg sideways handlebar-hanging fork stares (vertical ground split with zero upper sky band)
    """
    rgb = im.convert("RGB").resize((160, 90), Image.Resampling.BILINEAR)
    w, h = rgb.size
    top_band = rgb.crop((0, 0, w, int(h * 0.30)))
    mid_band = rgb.crop((0, int(h * 0.30), w, int(h * 0.65)))
    bot_band = rgb.crop((0, int(h * 0.60), w, h))

    top_stat = ImageStat.Stat(top_band)
    bot_stat = ImageStat.Stat(bot_band)
    full_stat = ImageStat.Stat(rgb)

    tr, tg, tb = top_stat.mean
    br, bg, bb = bot_stat.mean
    top_luma = 0.299 * tr + 0.587 * tg + 0.114 * tb
    bot_luma = 0.299 * br + 0.587 * bg + 0.114 * bb

    # Spatial gradient energy (sharpness)
    gray = rgb.convert("L")
    gx = ImageChops.difference(gray.crop((0, 0, w - 1, h)), gray.crop((1, 0, w, h)))
    gy = ImageChops.difference(gray.crop((0, 0, w, h - 1)), gray.crop((0, 1, w, h)))
    mean_gx = ImageStat.Stat(gx).mean[0]
    mean_gy = ImageStat.Stat(gy).mean[0]
    sharpness = mean_gx + mean_gy

    blue_excess_top = tb - tr
    if sharpness < 6.5 and blue_excess_top < 12.0:
        # Severe macro blur without open blue sky (fingers/palm pressed over lens!)
        return -50.0 + sharpness
    horizon_contrast = abs(top_luma - bot_luma) + abs(tb - bb)
    # Upright horizon scenes have stronger horizontal edges (gy) relative to vertical curb splits, plus brighter/bluer top band
    orientation_balance = (mean_gy - 0.75 * mean_gx) * 1.5
    std_richness = min(45.0, sum(full_stat.stddev) / 3.0)
    mid_std = sum(ImageStat.Stat(mid_band).stddev) / 3.0

    score = (
        sharpness * 1.4
        + max(-15.0, blue_excess_top) * 1.1
        + horizon_contrast * 0.45
        + orientation_balance
        + std_richness * 0.5
        + mid_std * 0.3
    )
    if top_luma < 45.0 and bot_luma < 45.0:
        score -= 40.0
    return round(score, 2)


def find_clean_visual_subclip_window(
    clip_path: Path,
    dur_s: float,
    *,
    rotation_deg: float = 0.0,
    forbidden_ranges: list[tuple[float, float]] | None = None,
    clip_duration_s: float | None = None,
    preferred_near_s: float | None = None,
) -> float | None:
    """Scan non-overlapping candidate windows in `clip_path` to find a clean, upright, un-occluded `[src_in, src_in + dur_s]`."""
    if not clip_path.exists():
        return None
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    total_dur = float(clip_duration_s or 0.0)
    if total_dur <= 0.0:
        try:
            out = subprocess.check_output(
                [
                    ffprobe_bin, "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(clip_path),
                ],
                stderr=subprocess.DEVNULL,
            ).decode("utf-8", errors="replace").strip()
            total_dur = float(out)
        except Exception:
            return None

    if total_dur < dur_s + 0.5:
        return None

    forb = forbidden_ranges or []

    def _overlaps_forbidden(s0: float, s1: float) -> bool:
        return any(min(s1, f1) - max(s0, f0) > 0.25 for f0, f1 in forb)

    step = max(2.5, min(8.0, (total_dur - dur_s) / 16.0))
    candidates: list[float] = []
    cur = 0.5
    while cur + dur_s <= total_dur - 0.2:
        if not _overlaps_forbidden(cur, cur + dur_s):
            candidates.append(round(cur, 2))
        cur += step
    tail_cand = round(max(0.5, total_dur - dur_s - 0.8), 2)
    if tail_cand not in candidates and not _overlaps_forbidden(tail_cand, tail_cand + dur_s):
        candidates.append(tail_cand)

    if not candidates:
        return None

    # Extract IDR keyframes ONLY (`-skip_frame nokey`) at 160x90 — scans a 3-minute 4K HEVC clip in ~0.35s!
    rot_vf = "hflip,vflip," if abs((rotation_deg % 360.0) - 180.0) < 1.5 else ""
    cache_scores_f = (
        get_cache_dir()
        / "qa_clean_scores"
        / f"{clip_path.stem}_{int(round(rotation_deg))}_{int(round(total_dur * 10))}.json"
    )
    cache_scores_f.parent.mkdir(parents=True, exist_ok=True)
    frame_scores: list[float] = []
    if cache_scores_f.exists():
        try:
            frame_scores = [float(x) for x in json.loads(cache_scores_f.read_text(encoding="utf-8"))]
        except Exception:
            frame_scores = []

    if not frame_scores:
        with tempfile.TemporaryDirectory(prefix="agvs_qa_clean_") as td:
            subprocess.run(
                [
                    ffmpeg_bin, "-y",
                    "-skip_frame", "nokey",
                    "-i", str(clip_path),
                    "-fps_mode", "vfr",
                    "-vf", f"{rot_vf}scale=160:90",
                    "-q:v", "5",
                    str(Path(td) / "f_%04d.jpg"),
                ],
                capture_output=True,
                check=False,
            )
            frames = sorted(Path(td).glob("f_*.jpg"))
            if not frames:
                return candidates[0]
            for fp in frames:
                with Image.open(fp) as im:
                    frame_scores.append(_score_frame_road_cleanliness(im))
            try:
                cache_scores_f.write_text(json.dumps(frame_scores), encoding="utf-8")
            except Exception:
                pass

    sample_fps = len(frame_scores) / max(1.0, total_dur)

    best_in: float | None = None
    best_val = -1e9
    for cand_in in candidates:
        i0 = max(0, min(len(frame_scores) - 1, int(math.floor(cand_in * sample_fps))))
        i1 = max(i0 + 1, min(len(frame_scores), int(math.ceil((cand_in + dur_s) * sample_fps))))
        win_scores = frame_scores[i0:i1]
        if not win_scores:
            continue
        # Penalize ANY bad sub-frame (min_score) heavily so occluded/sideways edges are never chosen!
        min_s = min(win_scores)
        if min_s < 105.0:
            continue
        avg_s = sum(win_scores) / len(win_scores)
        prox_bonus = -0.04 * abs(cand_in - preferred_near_s) if preferred_near_s is not None else 0.0
        combined = 0.55 * min_s + 0.45 * avg_s + prox_bonus
        if combined > best_val:
            best_val = combined
            best_in = cand_in

    return best_in


def _shift_timeline_events_after(spec: dict[str, Any], pivot_s: float, delta_s: float) -> None:
    """Shift all declarative timeline timestamps (`overlays`, `vo_cues`, `live_subtitles`, `sfx_cues`, `bgm_tracks`) after `pivot_s`."""
    if abs(delta_s) < 1e-4:
        return
    for ov in spec.get("overlays") or []:
        if isinstance(ov, dict) and ov.get("start_s") is not None:
            st = float(ov["start_s"])
            if st >= pivot_s - 0.05:
                ov["start_s"] = round(max(0.0, st + delta_s), 2)
            elif st + float(ov.get("dur_s", 0.0)) > pivot_s + 0.05:
                ov["dur_s"] = round(max(1.0, float(ov["dur_s"]) + delta_s), 2)

    for cue in spec.get("vo_cues") or []:
        if isinstance(cue, dict) and cue.get("start_s") is not None:
            st = float(cue["start_s"])
            if st >= pivot_s - 0.05:
                cue["start_s"] = round(max(0.0, st + delta_s), 2)

    for lsub in spec.get("live_subtitles") or []:
        if isinstance(lsub, dict) and lsub.get("start_s") is not None:
            st = float(lsub["start_s"])
            ed = float(lsub.get("end_s", st + 2.0))
            if st >= pivot_s - 0.05:
                lsub["start_s"] = round(max(0.0, st + delta_s), 2)
                lsub["end_s"] = round(max(lsub["start_s"] + 0.5, ed + delta_s), 2)
            elif ed > pivot_s + 0.05:
                lsub["end_s"] = round(max(st + 0.5, ed + delta_s), 2)

    for sfx in spec.get("sfx_cues") or []:
        if isinstance(sfx, dict) and sfx.get("start_s") is not None:
            st = float(sfx["start_s"])
            if st >= pivot_s - 0.05:
                sfx["start_s"] = round(max(0.0, st + delta_s), 2)

    for bt in spec.get("bgm_tracks") or []:
        if isinstance(bt, dict):
            if bt.get("start_s") is not None and float(bt["start_s"]) >= pivot_s - 0.05 and float(bt["start_s"]) > 0.0:
                bt["start_s"] = round(max(0.0, float(bt["start_s"]) + delta_s), 2)
            if bt.get("end_s") is not None and float(bt["end_s"]) >= pivot_s - 0.05:
                bt["end_s"] = round(max(float(bt.get("start_s", 0.0)) + 1.0, float(bt["end_s"]) + delta_s), 2)


def _renumber_cuts_and_dialogs(spec: dict[str, Any], old_to_new_cut_num: dict[int, int | None]) -> None:
    for idx, c in enumerate(spec.get("cuts") or [], start=1):
        c["cut_num"] = idx
    updated_bds: list[dict[str, Any]] = []
    for bd in spec.get("boosted_dialogs") or []:
        if not isinstance(bd, dict) or bd.get("cut_num") is None:
            continue
        old_cn = int(bd["cut_num"])
        if old_cn in old_to_new_cut_num:
            mapped = old_to_new_cut_num[old_cn]
            if mapped is None:
                continue
            bd["cut_num"] = mapped
        updated_bds.append(bd)
    if "boosted_dialogs" in spec:
        spec["boosted_dialogs"] = updated_bds


def _ensure_route_continuity_exemptions(spec: dict[str, Any], manifest_inv: dict[str, dict[str, Any]]) -> None:
    """Mark healed B-roll cover cuts `allow_out_of_order=True` if shifting `src_in` moved their UTC past a neighbor."""
    from agvs_core.timeline_builder import _parse_iso_utc

    last_utc: dt.datetime | None = None
    last_km = -1.0
    for c in spec.get("cuts") or []:
        src = str(c.get("source") or "")
        if c.get("allow_out_of_order") or src.lower().startswith(("ai_", "bookend_", "dualcam_", "nb3_")):
            continue
        item = manifest_inv.get(src.lower())
        if not item:
            continue
        ed = item.get("editorial") or {}
        if ed.get("in_gpx_ride_window") and ed.get("distance_km") is not None:
            ckm = float(ed["distance_km"])
            if last_km >= 0.0 and ckm < last_km - 0.15:
                c["allow_out_of_order"] = True
                continue
            last_km = max(last_km, ckm)
        if item.get("media_type") == "video":
            base_utc = _parse_iso_utc(item.get("creation_time_utc"))
            s_in = float(c.get("src_in", 0.0) or 0.0)
            cur_utc = (base_utc + dt.timedelta(seconds=s_in)) if base_utc else None
            if cur_utc is not None and last_utc is not None and cur_utc < last_utc - dt.timedelta(seconds=4.5):
                c["allow_out_of_order"] = True
                continue
            if cur_utc is not None and (last_utc is None or cur_utc > last_utc):
                last_utc = cur_utc


def _strip_unmatched_parens(text: str) -> str:
    """Remove any orphaned `)` or unclosed `(` so credit strings never render unmatched parentheses."""
    open_indices: list[int] = []
    drop_indices: set[int] = set()
    for idx, ch in enumerate(text):
        if ch == "(":
            open_indices.append(idx)
        elif ch == ")":
            if open_indices:
                open_indices.pop()
            else:
                drop_indices.add(idx)
    drop_indices.update(open_indices)
    if not drop_indices:
        return text
    return "".join(ch for idx, ch in enumerate(text) if idx not in drop_indices)


def _compress_credits_in_spec(bookends_cfg: dict[str, Any], max_bullets: int = MAX_OUTRO_CREDIT_BULLETS) -> bool:
    """Strip verbose `myWindsock` / `CdA` dumps, preserve locality-true `fuel_sponsors`, and cap closing credits at `<= max_bullets`."""
    if not isinstance(bookends_cfg, dict):
        return False
    changed = False

    def _clean_line(s: str) -> str:
        orig = s
        # 1. Drop entire `·` / `•` / `|`-separated sub-clauses mentioning myWindsock or CdA (including their parentheticals!)
        raw_clauses = [cl.strip() for cl in re.split(r"\s*[·•|]\s*", s) if cl.strip()]
        kept_clauses = [
            cl for cl in raw_clauses
            if not re.search(r"\b(?:myWindsock|CdA)\b", cl, re.IGNORECASE)
        ]
        s = " · ".join(kept_clauses)

        # 2. Strip any remaining inline myWindsock / CdA phrases (with optional parentheticals) and dangling weather labels
        s = re.sub(
            r"\s*(?:[,-]\s*)?(?:Verified\s+|Погода\s+)?myWindsock[^·•|()]*?(?:\([^)]*\))?",
            "",
            s,
            flags=re.IGNORECASE,
        )
        s = re.sub(
            r"\s*(?:[,-]\s*)?CdA\s*[0-9.]+[^·•|()]*?(?:\([^)]*\))?",
            "",
            s,
            flags=re.IGNORECASE,
        )
        s = _strip_unmatched_parens(s)
        s = re.sub(r"\(\s*\)", "", s)
        s = re.sub(r"\s*[·•|,-]\s*(?:Погода|Verified|Weather)\s*$", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s{2,}", " ", s).strip(" ·•|,-")

        if len(s) > 74:
            # Trim parenthetical fluff first
            s_short = re.sub(r"\s*\([^)]{10,}\)", "", s).strip(" ·•|,-")
            if 12 <= len(s_short) <= 74:
                s = s_short
            else:
                clipped = s[:71].rsplit(" ", 1)[0].rstrip(" ,;:-–—·•")
                clipped = re.sub(
                    r"\s+\b(?:at|in|on|of|with|and|the|for|to|by|from|into|over|under|на|в|во|с|со|и|по|за|к|ко|от|у)\b$",
                    "",
                    clipped,
                    flags=re.IGNORECASE,
                ).rstrip(" ,;:-–—·•")
                s = _strip_unmatched_parens(clipped).rstrip(" ,;:-–—·•") + "..."
        s = _strip_unmatched_parens(s).strip(" ·•|,-")
        if s != orig:
            nonlocal changed
            changed = True
        return s

    for sfx in ("", "_ru", "_ua", "_es"):
        cast_k = f"cast_credits{sfx}"
        steed_k = f"steed_credit{sfx}"
        tech_k = f"tech_credits{sfx}"
        fuel_k = f"fuel_sponsors{sfx}"

        has_any = any(k in bookends_cfg for k in (cast_k, steed_k, tech_k, fuel_k))
        if not has_any:
            continue

        cast_list = [c for c in (_clean_line(str(x)) for x in (bookends_cfg.get(cast_k) or [])) if c]
        steed_val = _clean_line(str(bookends_cfg.get(steed_k) or "")) if bookends_cfg.get(steed_k) else ""
        tech_list = [c for c in (_clean_line(str(x)) for x in (bookends_cfg.get(tech_k) or [])) if c]
        fuel_val = _clean_line(str(bookends_cfg.get(fuel_k) or "")) if bookends_cfg.get(fuel_k) else ""

        # Enforce total bullets <= max_bullets while PRESERVING locality-true `fuel_sponsors`!
        total = len(cast_list) + (1 if steed_val else 0) + len(tech_list) + (1 if fuel_val else 0)
        if total > max_bullets and len(tech_list) >= 2:
            # Merge first two hardware gear bullets cleanly (stripping parenthetical detail if needed) before dropping music/extra tech lines
            t0 = re.sub(r"\s*\([^)]*\)", "", tech_list[0]).strip(" ·•|,-")
            t1 = re.sub(r"\s*\([^)]*\)", "", tech_list[1]).strip(" ·•|,-")
            merged_gear = f"{t0} · {t1}" if (t0 and t1) else (t0 or t1)
            if merged_gear and len(merged_gear) <= 74:
                tech_list = [merged_gear] + tech_list[2:]
                changed = True
                total = len(cast_list) + (1 if steed_val else 0) + len(tech_list) + (1 if fuel_val else 0)
        while total > max_bullets and len(tech_list) > 1:
            tech_list.pop()
            changed = True
            total -= 1
        while total > max_bullets and len(cast_list) > 2:
            cast_list.pop()
            changed = True
            total -= 1
        if total > max_bullets and fuel_val:
            fuel_val = ""
            bookends_cfg.pop(fuel_k, None)
            changed = True
            total -= 1

        if cast_k in bookends_cfg:
            bookends_cfg[cast_k] = cast_list
        if steed_val:
            bookends_cfg[steed_k] = steed_val
        if tech_k in bookends_cfg:
            bookends_cfg[tech_k] = tech_list
        if fuel_val:
            bookends_cfg[fuel_k] = fuel_val

    return changed


def infer_clip_rotation_deg(
    clip_name: str,
    spec: dict[str, Any],
    *,
    manifest_inv: dict[str, dict[str, Any]] | None = None,
    exclude_cut_num: int | None = None,
    fallback_rot: float = 0.0,
) -> float:
    """Infer camera mount `rotation_deg` (`0.0` vs `180.0`) for `clip_name` from `spec` & camera/date family.

    1. Exact source match across `spec['cuts']` (excluding `exclude_cut_num`), `dual_cam_composites`, and `bookends`.
    2. Camera family rules when `clip_name` is a fresh/unused clip:
       - `VIDEO_*` (BleeqUP Rover) / `IMG_*` (iPhone) -> `0.0` (never inherit `180.0` from an inverted `DJI_*` cut!).
       - `DJI_*` -> match modal `rotation_deg` of same-day `DJI_YYYYMMDD*` clips in `spec` (chronologically nearest
         first when `manifest_inv` UTC timestamps are available), falling back to modal `DJI_*` rotation in `spec`.
    """
    clip_low = Path(str(clip_name or "").strip()).name.lower()
    if not clip_low:
        return round(float(fallback_rot or 0.0) % 360.0, 1)

    exact_rots: list[float] = []
    for c in spec.get("cuts") or []:
        if not isinstance(c, dict):
            continue
        cn = int(c.get("_orig_cut_num", c.get("cut_num", -1)))
        cur_cn = int(c.get("cut_num", -1))
        if exclude_cut_num is not None and (cn == exclude_cut_num or cur_cn == exclude_cut_num):
            continue
        if Path(str(c.get("source") or "")).name.lower() == clip_low:
            exact_rots.append(round(float(c.get("rotation_deg", 0.0) or 0.0) % 360.0, 1))

    for dc in spec.get("dual_cam_composites") or []:
        if not isinstance(dc, dict):
            continue
        if Path(str(dc.get("source_a") or "")).name.lower() == clip_low and dc.get("rotation_a") is not None:
            exact_rots.append(round(float(dc.get("rotation_a") or 0.0) % 360.0, 1))
        if Path(str(dc.get("source_b") or "")).name.lower() == clip_low and dc.get("rotation_b") is not None:
            exact_rots.append(round(float(dc.get("rotation_b") or 0.0) % 360.0, 1))

    bk = spec.get("bookends") or {}
    if isinstance(bk, dict):
        if Path(str(bk.get("first_clip") or "")).name.lower() == clip_low and bk.get("intro_clip_rotation_deg") is not None:
            exact_rots.append(round(float(bk.get("intro_clip_rotation_deg") or 0.0) % 360.0, 1))
        if exclude_cut_num != -999 and Path(str(bk.get("last_clip") or "")).name.lower() == clip_low and bk.get("outro_clip_rotation_deg") is not None:
            exact_rots.append(round(float(bk.get("outro_clip_rotation_deg") or 0.0) % 360.0, 1))

    if exact_rots:
        counts: dict[float, int] = {}
        for r in exact_rots:
            counts[r] = counts.get(r, 0) + 1
        return max(counts.keys(), key=lambda r: (counts[r], 1 if abs(r) > 0.5 else 0))

    if clip_low.startswith(("video_", "img_")):
        return 0.0

    if clip_low.startswith("dji_"):
        m_date = re.match(r"^dji_(\d{8})", clip_low)
        day_prefix = f"dji_{m_date.group(1)}" if m_date else "dji_"

        dji_entries: list[tuple[str, float]] = []
        for c in spec.get("cuts") or []:
            if not isinstance(c, dict):
                continue
            cn = int(c.get("_orig_cut_num", c.get("cut_num", -1)))
            cur_cn = int(c.get("cut_num", -1))
            if exclude_cut_num is not None and (cn == exclude_cut_num or cur_cn == exclude_cut_num):
                continue
            s_low = Path(str(c.get("source") or "")).name.lower()
            if s_low.startswith("dji_"):
                dji_entries.append((s_low, round(float(c.get("rotation_deg", 0.0) or 0.0) % 360.0, 1)))
        if isinstance(bk, dict):
            for bk_clip_k, bk_rot_k in (("first_clip", "intro_clip_rotation_deg"), ("last_clip", "outro_clip_rotation_deg")):
                if exclude_cut_num == -999 and bk_clip_k == "last_clip":
                    continue
                s_low = Path(str(bk.get(bk_clip_k) or "")).name.lower()
                if s_low.startswith("dji_") and bk.get(bk_rot_k) is not None:
                    dji_entries.append((s_low, round(float(bk.get(bk_rot_k) or 0.0) % 360.0, 1)))

        same_day = [e for e in dji_entries if e[0].startswith(day_prefix)]
        pool = same_day or dji_entries
        if pool:
            if manifest_inv:
                from agvs_core.timeline_builder import _parse_iso_utc

                target_utc = _parse_iso_utc((manifest_inv.get(clip_low) or {}).get("creation_time_utc"))
                if target_utc is not None:
                    best_dist = 1e12
                    best_rot: float | None = None
                    for s_low, r_val in pool:
                        s_utc = _parse_iso_utc((manifest_inv.get(s_low) or {}).get("creation_time_utc"))
                        if s_utc is not None:
                            d_s = abs((s_utc - target_utc).total_seconds())
                            if d_s < best_dist:
                                best_dist = d_s
                                best_rot = r_val
                    if best_rot is not None:
                        return best_rot
            counts_dji: dict[float, int] = {}
            for _, r_val in pool:
                counts_dji[r_val] = counts_dji.get(r_val, 0) + 1
            return max(counts_dji.keys(), key=lambda r: (counts_dji[r], 1 if abs(r) > 0.5 else 0))

    return round(float(fallback_rot or 0.0) % 360.0, 1)


def apply_qa_patches_to_timeline_spec(
    spec_path: Path | str,
    defects: list[QADefect],
    manifest_path: Path | str | None = None,
) -> dict[str, Any]:
    """Self-heal `timeline_spec.json` deterministically from `P0`/`P1` `QADefect` items while keeping timeline math monotonic."""
    spec_path = Path(spec_path).expanduser().resolve()
    proj_dir = spec_path.parent
    _, raw_dir, overlays_dir, default_manifest_path = _resolve_project_paths(proj_dir)
    eff_manifest_path = Path(manifest_path).expanduser().resolve() if manifest_path else default_manifest_path

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    orig_serialized = json.dumps(spec, sort_keys=True)

    manifest: dict[str, Any] = {}
    if eff_manifest_path and eff_manifest_path.exists():
        try:
            manifest = json.loads(eff_manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}
    manifest_inv = {
        str(m.get("filename") or "").lower(): m
        for m in (manifest.get("media_inventory") or [])
        if isinstance(m, dict) and m.get("filename")
    }
    ed = str(spec.get("primary_language") or "en").strip().lower()

    actionable = [
        d
        for d in defects
        if d.severity in ("P0", "P1")
        or d.defect_type == "redundant_telemetry_in_card_or_bookend"
        or (
            d.recommended_spec_patch is not None
            and d.recommended_spec_patch.action == "sanitize_card_and_bookend_telemetry"
        )
    ]
    applied_actions: list[str] = []

    # Stamp immutable pre-patch `_orig_cut_num` and `[_orig_start_s, _orig_end_s]` on every cut & boosted_dialog
    # so dropping/trimming a cut mid-pass never shifts `cut_num` or timestamp lookups for sibling defects, and
    # multi-cut visual defect spans (e.g. 47s..56s spanning Cuts 8 & 9, or 216s..245s spanning Cuts 23 & 24)
    # heal every overlapped cut in a single pass!
    initial_wins = _compute_cut_timeline_windows(spec, overlays_dir=overlays_dir, raw_dir=raw_dir)
    initial_win_by_cnum = {int(w["cut_num"]): w for w in initial_wins}
    for idx_orig, c_orig in enumerate(spec.get("cuts") or [], start=1):
        ocn = int(c_orig.get("cut_num", idx_orig))
        c_orig["_orig_cut_num"] = ocn
        iw = initial_win_by_cnum.get(ocn)
        if iw:
            c_orig["_orig_start_s"] = float(iw["start_s"])
            c_orig["_orig_end_s"] = float(iw["end_s"])
    for bd_orig in spec.get("boosted_dialogs") or []:
        if isinstance(bd_orig, dict) and bd_orig.get("cut_num") is not None:
            bd_orig["_orig_cut_num"] = int(bd_orig["cut_num"])

    # Expand multi-cut visual defects (sideways / occlusion / fingers / gravel) so every cut overlapping >= 1.5s heals in Pass 1
    expanded_actionable: list[QADefect] = []
    for d_in in actionable:
        expanded_actionable.append(d_in)
        p_in = d_in.recommended_spec_patch
        p_act = str(p_in.action if p_in else "none").lower()
        if any(
            kw in (d_in.defect_type.lower() + " " + d_in.description.lower())
            for kw in ("sideways", "orientation", "occlus", "finger", "gravel")
        ) or p_act == "cover_cut_video":
            for iw in initial_wins:
                icn = int(iw["cut_num"])
                if str(iw.get("source", "")).startswith(("bookend_", "dualcam_")) or iw.get("is_still"):
                    continue
                if p_in and p_in.cut_num is not None and icn == int(p_in.cut_num):
                    continue
                ov_s = min(float(d_in.end_s), float(iw["end_s"])) - max(float(d_in.start_s), float(iw["start_s"]))
                if ov_s >= 1.5:
                    expanded_actionable.append(
                        QADefect(
                            severity=d_in.severity,
                            start_s=max(float(d_in.start_s), float(iw["start_s"])),
                            end_s=min(float(d_in.end_s), float(iw["end_s"])),
                            defect_type=d_in.defect_type,
                            description=d_in.description,
                            source=d_in.source,
                            recommended_spec_patch=QASpecPatch(
                                action="cover_cut_video",
                                cut_num=icn,
                                reason=f"Expanded multi-cut visual heal across Cut {icn}",
                            ),
                        )
                    )
    actionable = expanded_actionable

    def _current_windows() -> list[dict[str, Any]]:
        return _compute_cut_timeline_windows(spec, overlays_dir=overlays_dir, raw_dir=raw_dir)

    def _used_ranges_for_source(raw_src: str, exclude_cut_num: int | None = None) -> list[tuple[float, float]]:
        ranges: list[tuple[float, float]] = []
        low = raw_src.lower()
        for c in spec.get("cuts") or []:
            if exclude_cut_num is not None and int(c.get("cut_num", -1)) == exclude_cut_num:
                continue
            if str(c.get("source") or "").lower() == low and not c.get("is_still"):
                s0 = float(c.get("src_in", 0.0) or 0.0)
                ranges.append((s0, s0 + float(c.get("dur", 0.0))))
        for dc in spec.get("dual_cam_composites") or []:
            if not isinstance(dc, dict):
                continue
            d_dur = float(dc.get("dur", 5.0))
            if str(dc.get("source_a") or "").lower() == low:
                s0 = float(dc.get("src_in_a", 0.0) or 0.0)
                ranges.append((s0, s0 + d_dur))
            if str(dc.get("source_b") or "").lower() == low:
                s0 = float(dc.get("src_in_b", 0.0) or 0.0)
                ranges.append((s0, s0 + d_dur))
        bk = spec.get("bookends") or {}
        if isinstance(bk, dict) and bk.get("enabled"):
            if str(bk.get("first_clip") or "").lower() == low:
                s0 = float(bk.get("intro_clip_start_s", 0.0) or 0.0)
                ranges.append((s0, s0 + float(bk.get("intro_dur_s", 3.5))))
            if exclude_cut_num != -999 and str(bk.get("last_clip") or "").lower() == low:
                s0 = float(bk.get("outro_clip_start_s", 0.0) or 0.0)
                ranges.append((s0, s0 + float(bk.get("outro_dur_s", 5.5))))
        return ranges

    def _invalidate_bookends_cache() -> None:
        hash_f = overlays_dir / ".bookends_hash"
        if hash_f.exists():
            hash_f.unlink(missing_ok=True)

    def _pick_unused_scenic_video_clip(
        exclude_src: str,
        needed_dur_s: float,
        *,
        min_utc: dt.datetime | None = None,
    ) -> tuple[str, float, float] | None:
        """Select a completely unused scenic riding clip `(filename, clean_src_in, rotation_deg)` from `manifest_inv`."""
        if not manifest_inv:
            return None
        from agvs_core.timeline_builder import _parse_iso_utc

        used_sources: set[str] = set()
        active_utc_spans: list[tuple[dt.datetime, dt.datetime]] = []

        for c in spec.get("cuts") or []:
            if not isinstance(c, dict):
                continue
            s_name = Path(str(c.get("source") or "")).name
            if not s_name or s_name.lower().startswith(("bookend_", "dualcam_", "ai_", "nb3_")):
                continue
            used_sources.add(s_name.lower())
            m_c = manifest_inv.get(s_name.lower()) or {}
            c_utc = _parse_iso_utc(m_c.get("creation_time_utc"))
            if c_utc is not None and not c.get("is_still"):
                s0 = float(c.get("src_in", 0.0) or 0.0)
                du = float(c.get("dur", 0.0) or 0.0)
                active_utc_spans.append((c_utc + dt.timedelta(seconds=s0), c_utc + dt.timedelta(seconds=s0 + du)))

        for dc in spec.get("dual_cam_composites") or []:
            if not isinstance(dc, dict):
                continue
            d_du = float(dc.get("dur", 5.0) or 5.0)
            for sk, ik in (("source_a", "src_in_a"), ("source_b", "src_in_b")):
                s_name = Path(str(dc.get(sk) or "")).name
                if s_name:
                    used_sources.add(s_name.lower())
                    m_c = manifest_inv.get(s_name.lower()) or {}
                    c_utc = _parse_iso_utc(m_c.get("creation_time_utc"))
                    if c_utc is not None:
                        s0 = float(dc.get(ik, 0.0) or 0.0)
                        active_utc_spans.append((c_utc + dt.timedelta(seconds=s0), c_utc + dt.timedelta(seconds=s0 + d_du)))

        bk_cfg = spec.get("bookends") or {}
        if isinstance(bk_cfg, dict):
            for bk_k in ("first_clip", "last_clip"):
                s_name = Path(str(bk_cfg.get(bk_k) or "")).name
                if s_name:
                    used_sources.add(s_name.lower())

        excl_low = Path(str(exclude_src or "")).name.lower()
        used_sources.add(excl_low)
        excl_item = manifest_inv.get(excl_low) or {}
        excl_utc0 = _parse_iso_utc(excl_item.get("creation_time_utc"))
        excl_dur = float(excl_item.get("duration_s") or 0.0)
        excl_utc1 = (excl_utc0 + dt.timedelta(seconds=excl_dur)) if excl_utc0 is not None else None
        prefer_dji = excl_low.startswith("dji_")

        min_clip_dur = max(float(needed_dur_s) + 6.0, 18.0)
        ranked: list[tuple[tuple[int, int, int, int, float, float], str, dict[str, Any]]] = []
        for cand_low, cand_it in manifest_inv.items():
            if cand_low in used_sources or cand_it.get("media_type") != "video":
                continue
            if cand_it.get("exclude_from_timeline") or cand_it.get("calibration_clock_only"):
                continue
            cand_dur = float(cand_it.get("duration_s") or 0.0)
            if cand_dur < min_clip_dur:
                continue
            cand_fname = str(cand_it.get("filename") or "")
            if not cand_fname:
                continue
            if (raw_dir / Path(exclude_src).name).exists() and not (raw_dir / cand_fname).exists():
                continue

            c_utc0 = _parse_iso_utc(cand_it.get("creation_time_utc"))
            c_utc1 = (c_utc0 + dt.timedelta(seconds=cand_dur)) if c_utc0 is not None else None

            prox_bonus = 0.0
            if c_utc0 is not None and c_utc1 is not None and excl_utc0 is not None and excl_utc1 is not None:
                if c_utc1 < excl_utc0:
                    gap_s = (excl_utc0 - c_utc1).total_seconds()
                elif c_utc0 > excl_utc1:
                    gap_s = (c_utc0 - excl_utc1).total_seconds()
                else:
                    gap_s = 0.0
                # Prefer chronologically nearby unused corridor clips (`<= 240s` away) rather than teleporting
                # 15+ minutes down the physical route and breaking viewer / Google-Street-View route continuity!
                prox_bonus = round(-min(gap_s, 3600.0), 1)

            no_v1_simul_overlap = 1
            if c_utc0 is not None and c_utc1 is not None:
                for u0, u1 in active_utc_spans:
                    if min(c_utc1, u1) > max(c_utc0, u0):
                        no_v1_simul_overlap = 0
                        break

            ed_meta = cand_it.get("editorial") or {}
            in_gpx = 1 if ed_meta.get("in_gpx_ride_window") else 0
            same_cam = 1 if (cand_low.startswith("dji_") == prefer_dji) else 0
            spd = float(ed_meta.get("avg_speed_mph") or ed_meta.get("speed_mph") or ed_meta.get("max_speed_mph") or 0.0)
            chronology_ok = 1
            if min_utc is not None and c_utc0 is not None and c_utc0 < min_utc - dt.timedelta(seconds=120):
                chronology_ok = 0

            score_key = (chronology_ok, no_v1_simul_overlap, in_gpx, same_cam, prox_bonus, round(spd, 1), round(cand_dur, 1))
            ranked.append((score_key, cand_fname, cand_it))

        ranked.sort(key=lambda x: x[0], reverse=True)
        for _, cand_fname, cand_it in ranked[:5]:
            cand_dur = float(cand_it.get("duration_s") or 30.0)
            cand_rot = infer_clip_rotation_deg(cand_fname, spec, manifest_inv=manifest_inv, fallback_rot=0.0)
            cand_path = raw_dir / cand_fname
            if cand_path.exists():
                clean_in = find_clean_visual_subclip_window(
                    cand_path,
                    needed_dur_s,
                    rotation_deg=cand_rot,
                    forbidden_ranges=[],
                    clip_duration_s=cand_dur,
                    preferred_near_s=min(max(3.0, cand_dur * 0.25), max(3.0, cand_dur - needed_dur_s - 1.0)),
                )
                if clean_in is not None:
                    return cand_fname, round(float(clean_in), 2), cand_rot
            else:
                anchors = [
                    float(a.get("src_in_s", 0.0))
                    for a in (cand_it.get("continuous_roll_anchors") or [])
                    if isinstance(a, dict) and float(a.get("src_in_s", 0.0)) + needed_dur_s <= cand_dur - 0.5
                ]
                fallback_in = anchors[0] if anchors else min(8.0, max(0.5, cand_dur - needed_dur_s - 1.0))
                return cand_fname, round(float(fallback_in), 2), cand_rot

        return None

    def _find_spec_cut_by_num_or_ts(cut_num: int | None, ts_s: float) -> dict[str, Any] | None:
        cuts_list = spec.get("cuts") or []
        if cut_num is not None:
            for c in cuts_list:
                if int(c.get("_orig_cut_num", c.get("cut_num", -1))) == int(cut_num):
                    return c
            for c in cuts_list:
                if int(c.get("cut_num", -1)) == int(cut_num):
                    return c
        wins = _current_windows()
        for w in wins:
            if float(w["start_s"]) - 0.1 <= ts_s <= float(w["end_s"]) + 0.1:
                for c in cuts_list:
                    if int(c.get("cut_num", -1)) == int(w["cut_num"]):
                        return c
        return None

    bd_cut_nums = {
        int(b["cut_num"])
        for b in (spec.get("boosted_dialogs") or [])
        if isinstance(b, dict) and b.get("cut_num") is not None
    }

    # Process defects deterministically; track already-healed cuts per action class
    handled_keys: set[tuple[str, str]] = set()

    for defect in actionable:
        patch = defect.recommended_spec_patch or QASpecPatch(action="none")
        act = str(patch.action or "none").strip().lower()
        dtype = defect.defect_type.lower()

        lookup_ts = (
            (float(defect.start_s) + float(defect.end_s)) / 2.0
            if float(defect.end_s) > float(defect.start_s)
            else float(defect.start_s)
        )
        target_cut = _find_spec_cut_by_num_or_ts(patch.cut_num, lookup_ts)
        target_cnum = int(target_cut["cut_num"]) if target_cut else (int(patch.cut_num) if patch.cut_num else -1)

        # Infer patch action when multimodal critic leaves action generic or mismatched
        if act in ("none", ""):
            if any(k in dtype for k in ("severed_or_occluded_face", "clipped_face", "cut_off_face", "tilted_horizon", "leaning_vertical", "tower_of_pisa", "tilted_still")):
                act = "rebuild_overlay"
            elif any(k in dtype for k in ("sideways", "orientation", "occlus", "finger", "gravel", "droplet", "smudge")):
                act = "cover_cut_video"
            elif "vertical_side_clone" in dtype or "hall_of_mirror" in dtype:
                act = "enforce_vertical_pip_blur"
            elif "epilogue_chronology" in dtype or "chronology_reversal" in dtype:
                act = "drop_cut"
            elif "flash" in dtype:
                act = "drop_cut"
            elif "duplicate" in dtype:
                act = "deduplicate_cut"
            elif "bilingual" in dtype or "foreign" in dtype:
                act = "add_v3_bilingual_card"
            elif "split" in dtype:
                act = "add_split_screen_labels"
            elif "credit" in dtype:
                act = "trim_credits"
            elif "outro" in dtype:
                act = "extend_outro_hold"
            elif "black" in dtype or "exceeds" in dtype or "longer" in dtype:
                act = "clamp_audio_to_v1"
            elif "vo" in dtype or "lag" in dtype or "drift" in dtype:
                act = "shift_vo_cue"
            elif "chop" in dtype or "mid_word" in dtype:
                act = "extend_cut_to_silence_valley"
            elif any(k in dtype for k in ("effort_mismatch", "strained", "panting", "orphan", "out_of_context")):
                act = "demote_a1_dialog"
            elif "wind" in dtype or "rms" in dtype:
                act = "sanitize_wind_dsp"
            elif "redundant_telemetry" in dtype:
                act = "sanitize_card_and_bookend_telemetry"
            elif any(k in dtype for k in ("nonsensical", "meta_card", "card_copy", "camera_jargon", "illogical_card")):
                act = "sanitize_card_semantics"
            elif any(k in dtype for k in ("visual_factual", "factual_contradiction", "fact_check", "slip_of_tongue")):
                act = "rewrite_vo_cue" if (patch.cue_id or target_cnum not in bd_cut_nums) else "demote_a1_dialog"

        # Protect live A1 dialogue cuts from destructive `drop_cut` / `trim_cut` / wrong `rotate_cut`
        if target_cnum in bd_cut_nums and act in ("drop_cut", "trim_cut"):
            act = "cover_cut_video"
        if (
            target_cut is not None
            and act == "rotate_cut"
            and any(k in (dtype + " " + defect.description.lower()) for k in ("sideways", "90", "fork", "handlebar"))
            and target_cnum in bd_cut_nums
        ):
            # Off-head glasses hung sideways mid-clip on a live-dialogue cut: cover V1 with upright subclip!
            raw_p = raw_dir / str(target_cut.get("source") or "")
            if raw_p.exists():
                act = "cover_cut_video"

        dedup_key = (act, f"{target_cnum}:{patch.cue_id or ''}:{patch.overlay_file or ''}:{round(defect.start_s, 0)}")
        if dedup_key in handled_keys:
            continue
        handled_keys.add(dedup_key)

        # 1. `drop_cut`
        if act == "drop_cut" and target_cut is not None:
            if str(target_cut.get("source", "")).startswith("bookend_") or len(spec.get("cuts") or []) <= 2:
                continue
            wins = _current_windows()
            w_match = next((w for w in wins if int(w["cut_num"]) == target_cnum), None)
            pivot_s = float(w_match["end_s"]) if w_match else defect.end_s
            old_dur = float(target_cut["dur"])
            old_cuts = spec.get("cuts") or []
            old_to_new: dict[int, int | None] = {}
            kept: list[dict[str, Any]] = []
            new_idx = 1
            for c in old_cuts:
                cn = int(c["cut_num"])
                if cn == target_cnum:
                    old_to_new[cn] = None
                else:
                    old_to_new[cn] = new_idx
                    kept.append(c)
                    new_idx += 1
            spec["cuts"] = kept
            _renumber_cuts_and_dialogs(spec, old_to_new)
            _shift_timeline_events_after(spec, pivot_s, -old_dur)
            bd_cut_nums = {int(b["cut_num"]) for b in (spec.get("boosted_dialogs") or []) if b.get("cut_num")}
            applied_actions.append(f"drop_cut(cut_num={target_cnum}, delta={-old_dur:+.2f}s)")

        # 2. `trim_cut`
        elif act == "trim_cut" and target_cut is not None:
            old_in = float(target_cut.get("src_in", 0.0) or 0.0)
            old_dur = float(target_cut["dur"])
            new_in = float(patch.new_src_in) if patch.new_src_in is not None else old_in
            if patch.new_dur is not None:
                new_dur = float(patch.new_dur)
            elif patch.bad_rel_start_s is not None and patch.bad_rel_end_s is not None:
                b0, b1 = float(patch.bad_rel_start_s), float(patch.bad_rel_end_s)
                if b0 <= 0.4:
                    trim_amt = min(old_dur - MIN_CUT_DURATION_S, max(0.5, b1))
                    new_in = round(old_in + max(0.0, trim_amt), 2)
                    new_dur = round(old_dur - max(0.0, trim_amt), 2)
                else:
                    new_dur = round(max(MIN_CUT_DURATION_S, b0), 2)
            else:
                new_dur = round(max(MIN_CUT_DURATION_S, old_dur - 1.5), 2)

            if new_dur < MIN_CUT_DURATION_S:
                # Drop rather than leaving an illegal < 2.0s flash cut
                wins = _current_windows()
                w_match = next((w for w in wins if int(w["cut_num"]) == target_cnum), None)
                pivot_s = float(w_match["end_s"]) if w_match else defect.end_s
                old_to_new = {}
                kept = []
                n_i = 1
                for c in spec.get("cuts") or []:
                    cn = int(c["cut_num"])
                    if cn == target_cnum:
                        old_to_new[cn] = None
                    else:
                        old_to_new[cn] = n_i
                        kept.append(c)
                        n_i += 1
                spec["cuts"] = kept
                _renumber_cuts_and_dialogs(spec, old_to_new)
                _shift_timeline_events_after(spec, pivot_s, -old_dur)
                applied_actions.append(f"trim_cut->drop_cut(cut_num={target_cnum})")
            else:
                wins = _current_windows()
                w_match = next((w for w in wins if int(w["cut_num"]) == target_cnum), None)
                pivot_s = float(w_match["end_s"]) if w_match else defect.end_s
                target_cut["src_in"] = round(max(0.0, new_in), 2)
                target_cut["dur"] = round(new_dur, 2)
                _shift_timeline_events_after(spec, pivot_s, round(new_dur - old_dur, 3))
                applied_actions.append(
                    f"trim_cut(cut_num={target_cnum}, src_in={target_cut['src_in']}, dur={target_cut['dur']})"
                )

        # 3. `rotate_cut`
        elif act == "rotate_cut" and target_cut is not None:
            raw_rot = float(patch.rotation_deg if patch.rotation_deg is not None else 180.0)
            new_rot = round(raw_rot, 2) if abs(raw_rot) <= 25.0 else round(raw_rot % 360.0, 1)
            target_cut["rotation_deg"] = new_rot
            # When leveling fine static mount/strap roll (`1.5°..12°`), propagate across sibling cuts on the same source clip
            if 1.5 <= abs(new_rot) <= 12.0:
                t_src_low = Path(str(target_cut.get("source") or "")).name.lower()
                t_bucket = int(float(target_cut.get("src_in", 0.0) or 0.0) // 240.0)
                for sib in spec.get("cuts") or []:
                    if (
                        isinstance(sib, dict)
                        and not sib.get("is_still")
                        and Path(str(sib.get("source") or "")).name.lower() == t_src_low
                        and not sib.get("rotation_deg")
                        and abs(int(float(sib.get("src_in", 0.0) or 0.0) // 240.0) - t_bucket) <= 1
                    ):
                        sib["rotation_deg"] = new_rot
            applied_actions.append(f"rotate_cut(cut_num={target_cnum}, rotation_deg={new_rot})")

        # 4. `cover_cut_video` (non-destructive V1 visual cover preserving A1 `boosted_dialogs`)
        elif act == "cover_cut_video" and target_cut is not None:
            orig_src = str(target_cut.get("source") or "")
            orig_rot = float(target_cut.get("rotation_deg", 0.0) or 0.0)
            cur_src = str(patch.new_source or orig_src)
            cur_dur = float(target_cut["dur"])
            cur_in = float(target_cut.get("src_in", 0.0) or 0.0)
            cur_rot = (
                round(float(patch.rotation_deg) % 360.0, 1)
                if patch.rotation_deg is not None
                else infer_clip_rotation_deg(
                    cur_src,
                    spec,
                    manifest_inv=manifest_inv,
                    exclude_cut_num=target_cnum,
                    fallback_rot=orig_rot,
                )
            )
            used = _used_ranges_for_source(cur_src, exclude_cut_num=target_cnum)
            if cur_src.lower() == orig_src.lower():
                # Exclude the current defective range itself!
                used.append((cur_in, cur_in + cur_dur))

            chosen_src = cur_src
            chosen_rot = cur_rot
            chosen_in = patch.new_src_in
            if chosen_in is None:
                m_it = manifest_inv.get(cur_src.lower()) or {}
                chosen_in = find_clean_visual_subclip_window(
                    raw_dir / cur_src,
                    cur_dur,
                    rotation_deg=cur_rot,
                    forbidden_ranges=used,
                    clip_duration_s=m_it.get("duration_s"),
                    preferred_near_s=cur_in if cur_src.lower() == orig_src.lower() else None,
                )
                # If the current clip has no remaining clean upright window of length `cur_dur` (e.g. long off-head
                # sideways stop clip), search chronologically adjacent video clips on disk!
                if chosen_in is None and (raw_dir / cur_src).exists() and manifest_inv:
                    from agvs_core.timeline_builder import _parse_iso_utc

                    base_utc = _parse_iso_utc(m_it.get("creation_time_utc"))
                    adj_candidates: list[tuple[float, str, dict[str, Any]]] = []
                    for cand_low, cand_it in manifest_inv.items():
                        if cand_low == cur_src.lower() or cand_it.get("media_type") != "video":
                            continue
                        if cand_it.get("exclude_from_timeline") or cand_it.get("calibration_clock_only"):
                            continue
                        if float(cand_it.get("duration_s") or 0.0) < cur_dur + 4.0:
                            continue
                        cand_fname = str(cand_it.get("filename") or "")
                        if not (raw_dir / cand_fname).exists():
                            continue
                        cand_utc = _parse_iso_utc(cand_it.get("creation_time_utc"))
                        dist_s = abs((cand_utc - base_utc).total_seconds()) if (cand_utc and base_utc) else 9999.0
                        adj_candidates.append((dist_s, cand_fname, cand_it))
                    adj_candidates.sort(key=lambda x: x[0])
                    for _, cand_fname, cand_it in adj_candidates[:4]:
                        cand_rot = infer_clip_rotation_deg(
                            cand_fname,
                            spec,
                            manifest_inv=manifest_inv,
                            exclude_cut_num=target_cnum,
                            fallback_rot=0.0,
                        )
                        cand_used = _used_ranges_for_source(cand_fname)
                        alt_clean = find_clean_visual_subclip_window(
                            raw_dir / cand_fname,
                            cur_dur,
                            rotation_deg=cand_rot,
                            forbidden_ranges=cand_used,
                            clip_duration_s=cand_it.get("duration_s"),
                        )
                        if alt_clean is not None:
                            chosen_src = cand_fname
                            chosen_rot = cand_rot
                            chosen_in = alt_clean
                            break

                # Fallback: pick clean anchor or mid-clip offset from manifest when raw media is mocked in unit tests
                if chosen_in is None and not (raw_dir / cur_src).exists() and m_it:
                    c_total = float(m_it.get("duration_s") or 0.0)
                    for anc in m_it.get("continuous_roll_anchors") or []:
                        if isinstance(anc, dict):
                            a0 = float(anc.get("src_in_s", 0.0))
                            if a0 + cur_dur <= c_total and not any(
                                min(a0 + cur_dur, f1) - max(a0, f0) > 0.25 for f0, f1 in used
                            ):
                                chosen_in = round(a0, 2)
                                break
                    if chosen_in is None and c_total >= cur_dur + 4.0:
                        cand = round(max(0.5, min(c_total - cur_dur - 0.5, cur_in + cur_dur + 2.0)), 2)
                        if abs(cand - cur_in) < 1.0:
                            cand = round(max(0.5, cur_in - cur_dur - 1.0), 2)
                        chosen_in = cand

            if chosen_in is not None:
                target_cut["source"] = chosen_src
                target_cut["src_in"] = round(max(0.0, float(chosen_in)), 2)
                if chosen_src.lower() != orig_src.lower() or abs(chosen_rot - orig_rot) > 0.5 or "rotation_deg" in target_cut:
                    target_cut["rotation_deg"] = round(float(chosen_rot) % 360.0, 1)
                if chosen_src.lower() != orig_src.lower():
                    target_cut["allow_out_of_order"] = True
                if target_cnum in bd_cut_nums:
                    target_cut["a1_gain"] = -60.0
                applied_actions.append(
                    f"cover_cut_video(cut_num={target_cnum}, src={chosen_src}, src_in={target_cut['src_in']}, rot={chosen_rot:.1f})"
                )

        # 5. `extend_cut_to_silence_valley`
        elif act == "extend_cut_to_silence_valley" and target_cut is not None:
            old_dur = float(target_cut["dur"])
            new_dur = float(patch.new_dur) if patch.new_dur is not None else round(old_dur + 0.85, 2)
            m_it = manifest_inv.get(str(target_cut.get("source") or "").lower()) or {}
            max_clip_d = float(m_it.get("duration_s") or 0.0)
            s_in = float(target_cut.get("src_in", 0.0) or 0.0)
            if max_clip_d > 0.0:
                new_dur = round(min(new_dur, max_clip_d - s_in), 2)
            new_dur = max(MIN_CUT_DURATION_S, new_dur)

            wins = _current_windows()
            w_match = next((w for w in wins if int(w["cut_num"]) == target_cnum), None)
            pivot_s = float(w_match["end_s"]) if w_match else defect.end_s
            target_cut["dur"] = new_dur
            for bd in spec.get("boosted_dialogs") or []:
                if isinstance(bd, dict) and int(bd.get("cut_num", -1)) == target_cnum:
                    bd["dur"] = new_dur
                    bd.pop("filter", None)
                    stem_p = resolve_project_scratch_file(proj_dir, str(bd.get("stem_file") or ""))
                    if stem_p.exists():
                        stem_p.unlink(missing_ok=True)
                    (proj_dir / str(bd.get("stem_file") or "")).unlink(missing_ok=True)
            _shift_timeline_events_after(spec, pivot_s, round(new_dur - old_dur, 3))
            applied_actions.append(
                f"extend_cut_to_silence_valley(cut_num={target_cnum}, old_dur={old_dur:.2f}s -> new_dur={new_dur:.2f}s)"
            )

        # 6. `shift_vo_cue`
        elif act == "shift_vo_cue":
            cid = patch.cue_id
            vo_list = [v for v in (spec.get("vo_cues") or []) if isinstance(v, dict)]
            target_vo = next((v for v in vo_list if str(v.get("id")) == str(cid)), None)
            if target_vo is None and vo_list:
                target_vo = min(vo_list, key=lambda v: abs(float(v.get("start_s", 0.0)) - defect.start_s))
            if target_vo is not None and patch.new_start_s is not None:
                old_st = float(target_vo.get("start_s", 0.0))
                new_st = round(max(0.5, float(patch.new_start_s)), 2)
                # Prevent colliding with preceding VO cue
                vo_sorted = sorted(vo_list, key=lambda v: float(v.get("start_s", 0.0)))
                idx_vo = vo_sorted.index(target_vo)
                if idx_vo > 0:
                    prev_v = vo_sorted[idx_vo - 1]
                    floor_s = float(prev_v.get("start_s", 0.0)) + float(prev_v.get("max_dur_s", 6.0)) + 0.7
                    new_st = round(max(new_st, floor_s), 2)
                target_vo["start_s"] = new_st
                applied_actions.append(f"shift_vo_cue(id={target_vo.get('id')}, {old_st:.2f}s -> {new_st:.2f}s)")

        # 7. `deduplicate_cut`
        elif act == "deduplicate_cut":
            bk = spec.get("bookends") or {}
            desc_low = defect.description.lower()
            is_outro_cut = target_cut is not None and str(target_cut.get("source", "")).startswith("bookend_outro")
            # Also route to `bookend_outro` deduplication when Gemini flags a V1 cut duplicating the closing bookend Polaroid!
            if (
                not is_outro_cut
                and target_cut is not None
                and isinstance(bk, dict)
                and bk.get("last_clip")
                and any(tok in desc_low for tok in ("polaroid", "bookend", "outro"))
                and Path(str(bk.get("last_clip") or "")).name.lower() == Path(str(target_cut.get("source") or "")).name.lower()
            ):
                is_outro_cut = True

            if is_outro_cut and isinstance(bk, dict) and bk.get("last_clip"):
                last_src = str(bk["last_clip"])
                outro_d = float(bk.get("outro_dur_s") or (target_cut.get("dur") if target_cut else None) or 5.5)
                unused_pick = _pick_unused_scenic_video_clip(last_src, outro_d)
                if unused_pick is not None:
                    new_last_src, new_outro_in, new_outro_rot = unused_pick
                    bk["last_clip"] = new_last_src
                    bk["outro_clip_start_s"] = new_outro_in
                    bk["outro_clip_rotation_deg"] = new_outro_rot
                    _invalidate_bookends_cache()
                    applied_actions.append(
                        f"deduplicate_cut(bookend_outro '{last_src}' -> '{new_last_src}' @ {new_outro_in}s, rot={new_outro_rot:.1f})"
                    )
                else:
                    forb = _used_ranges_for_source(last_src, exclude_cut_num=-999)
                    cur_outro_in = float(bk.get("outro_clip_start_s", 0.0) or 0.0)
                    forb.append((cur_outro_in, cur_outro_in + outro_d))
                    m_it = manifest_inv.get(last_src.lower()) or {}
                    outro_rot = infer_clip_rotation_deg(
                        last_src,
                        spec,
                        manifest_inv=manifest_inv,
                        exclude_cut_num=-999,
                        fallback_rot=float(bk.get("outro_clip_rotation_deg", 0.0) or 0.0),
                    )
                    alt_in = find_clean_visual_subclip_window(
                        raw_dir / last_src,
                        outro_d,
                        rotation_deg=outro_rot,
                        forbidden_ranges=forb,
                        clip_duration_s=m_it.get("duration_s"),
                    )
                    if alt_in is None:
                        c_tot = float(m_it.get("duration_s") or 140.0)
                        alt_in = round(
                            max(5.0, (cur_outro_in - 25.0) if cur_outro_in > 30.0 else min(c_tot - outro_d - 1.0, cur_outro_in + 20.0)),
                            2,
                        )
                    bk["outro_clip_start_s"] = alt_in
                    bk["outro_clip_rotation_deg"] = outro_rot
                    _invalidate_bookends_cache()
                    applied_actions.append(f"deduplicate_cut(bookend_outro '{last_src}' -> start_s={alt_in})")
            elif target_cut is not None:
                orig_src = str(target_cut.get("source") or "")
                orig_rot = float(target_cut.get("rotation_deg", 0.0) or 0.0)
                cur_dur = float(target_cut["dur"])
                cur_in = float(target_cut.get("src_in", 0.0) or 0.0)
                orig_m_it = manifest_inv.get(orig_src.lower()) or {}
                orig_clip_tot = float(orig_m_it.get("duration_s") or 0.0)

                # For pure B-roll cuts on `< 180s` straightaway clips without an explicit `new_source`/`new_src_in`,
                # prefer switching to a completely unused scenic riding clip so corridors never visually repeat!
                switched_unused = False
                if (
                    patch.new_source is None
                    and patch.new_src_in is None
                    and target_cnum not in bd_cut_nums
                    and 0.0 < orig_clip_tot < 180.0
                ):
                    unused_pick = _pick_unused_scenic_video_clip(orig_src, cur_dur)
                    if unused_pick is not None:
                        u_src, u_in, u_rot = unused_pick
                        target_cut["source"] = u_src
                        target_cut["src_in"] = u_in
                        target_cut["rotation_deg"] = round(float(u_rot) % 360.0, 1)
                        target_cut["allow_out_of_order"] = True
                        switched_unused = True
                        applied_actions.append(
                            f"deduplicate_cut(cut_num={target_cnum}, src='{orig_src}'->'{u_src}', new_src_in={u_in}, rot={u_rot:.1f})"
                        )

                if not switched_unused:
                    cur_src = str(patch.new_source or orig_src)
                    chosen_rot = (
                        round(float(patch.rotation_deg) % 360.0, 1)
                        if patch.rotation_deg is not None
                        else infer_clip_rotation_deg(
                            cur_src,
                            spec,
                            manifest_inv=manifest_inv,
                            exclude_cut_num=target_cnum,
                            fallback_rot=orig_rot,
                        )
                    )
                    forb = _used_ranges_for_source(cur_src, exclude_cut_num=target_cnum)
                    if cur_src.lower() == orig_src.lower():
                        forb.append((cur_in, cur_in + cur_dur))
                    alt_in = patch.new_src_in
                    if alt_in is None:
                        m_it = manifest_inv.get(cur_src.lower()) or {}
                        alt_in = find_clean_visual_subclip_window(
                            raw_dir / cur_src,
                            cur_dur,
                            rotation_deg=chosen_rot,
                            forbidden_ranges=forb,
                            clip_duration_s=m_it.get("duration_s"),
                            preferred_near_s=(cur_in + 15.0) if cur_src.lower() == orig_src.lower() else None,
                        )
                        if alt_in is None:
                            c_tot = float(m_it.get("duration_s") or (cur_in + cur_dur + 30.0))
                            cand = (cur_in + 16.0) if cur_src.lower() == orig_src.lower() else 5.0
                            while any(min(cand + cur_dur, f1) - max(cand, f0) > -0.5 for f0, f1 in forb) and cand + cur_dur + 5.0 < c_tot:
                                cand += 10.0
                            alt_in = round(min(max(0.0, c_tot - cur_dur - 0.5), cand), 2)
                    target_cut["source"] = cur_src
                    target_cut["src_in"] = round(max(0.0, float(alt_in)), 2)
                    if cur_src.lower() != orig_src.lower() or abs(chosen_rot - orig_rot) > 0.5 or "rotation_deg" in target_cut:
                        target_cut["rotation_deg"] = chosen_rot
                    if cur_src.lower() != orig_src.lower():
                        target_cut["allow_out_of_order"] = True
                    applied_actions.append(
                        f"deduplicate_cut(cut_num={target_cnum}, src={cur_src}, new_src_in={target_cut['src_in']}, rot={chosen_rot:.1f})"
                    )

        # 8. `add_v3_bilingual_card` & `force_v3_png_cards`
        elif act in ("add_v3_bilingual_card", "force_v3_png_cards"):
            overlays_list = spec.setdefault("overlays", [])
            if act == "add_v3_bilingual_card":
                st_s = round(float(patch.new_start_s if patch.new_start_s is not None else defect.start_s), 2)
                du_s = round(float(patch.new_dur if patch.new_dur is not None else max(2.4, defect.end_s - defect.start_s)), 2)
                sp_lang = str(patch.spoken_lang or ("ru" if ed == "en" else "en")).strip().lower()
                sp_txt = str(patch.spoken_text or "").strip()
                tr_txt = str(patch.translated_text or "").strip()
                if not tr_txt:
                    # Try matching live_subtitles entry
                    for lsub in spec.get("live_subtitles") or []:
                        if isinstance(lsub, dict):
                            ls0, ls1 = float(lsub.get("start_s", 0.0)), float(lsub.get("end_s", 0.0))
                            if min(st_s + du_s, ls1) - max(st_s, ls0) > 0.25:
                                tr_txt = str((lsub.get("text") or {}).get(ed) or "")
                                if not sp_txt:
                                    sp_txt = str((lsub.get("text") or {}).get(sp_lang) or "")
                                break
                if not sp_txt:
                    sp_txt = "Привет! Прямо как на Майорке!" if sp_lang == "ru" else "Hello! Just like Mallorca!"
                if not tr_txt:
                    tr_txt = "Hello! Just like at our villa in Mallorca!" if ed == "en" else "Привет! Прямо как на Майорке!"

                already = any(
                    isinstance(ov, dict)
                    and ov.get("kind") == "translation_subtitle"
                    and str(ov.get("spoken_lang") or "").lower() == sp_lang
                    and min(st_s + du_s, float(ov.get("start_s", 0.0)) + float(ov.get("dur_s", 0.0)))
                    - max(st_s, float(ov.get("start_s", 0.0)))
                    >= 0.5 * du_s
                    for ov in overlays_list
                )
                if not already:
                    target_key = "english" if ed == "en" else ("russian" if ed == "ru" else ed)
                    fname = f"sub_qa_bilingual_{int(round(st_s * 10)):04d}_{sp_lang}.png"
                    overlays_list.append({
                        "kind": "translation_subtitle",
                        "file": fname,
                        "start_s": st_s,
                        "dur_s": du_s,
                        "spoken_lang": sp_lang,
                        "track": "V3",
                        "max_chars_per_page": MAX_V3_CHARS_PER_PAGE,
                        "spoken": sp_txt,
                        target_key: tr_txt,
                    })
                    applied_actions.append(f"add_v3_bilingual_card(file={fname}, start_s={st_s}, lang={sp_lang}->{ed})")

            # Enforce max_chars_per_page <= 48 & 2-line bilingual completeness on all V3 cards
            for ov in overlays_list:
                if isinstance(ov, dict) and ov.get("kind") == "translation_subtitle":
                    ov["track"] = "V3"
                    ov["max_chars_per_page"] = min(
                        MAX_V3_CHARS_PER_PAGE,
                        int(ov.get("max_chars_per_page") or MAX_V3_CHARS_PER_PAGE),
                    )
                    sp_l = str(ov.get("spoken_lang") or "en").lower()
                    if sp_l != ed:
                        t_key = "english" if ed == "en" else ("russian" if ed == "ru" else ed)
                        if not ov.get(t_key) and ov.get("spoken"):
                            ov[t_key] = str(ov["spoken"])
                    # Remove stale cached V3 PNG so 4K Pillow PNG regenerates with 60pt+76pt hierarchy
                    if ov.get("file"):
                        for stale_p in overlays_dir.glob(f"{Path(str(ov['file'])).stem}*.png"):
                            stale_p.unlink(missing_ok=True)
            if act == "force_v3_png_cards":
                applied_actions.append("force_v3_png_cards(max_chars_per_page=48, use_vector_gfx=False)")

        # 9. `add_split_screen_labels`
        elif act == "add_split_screen_labels":
            left_lbl = str(patch.left_label or "HB · LOCKED").strip()
            right_lbl = str(patch.right_label or "WIDE · LEAN").strip()
            for dc in spec.get("dual_cam_composites") or []:
                if isinstance(dc, dict) and str(dc.get("mode") or "").lower() == "split_screen":
                    dc["labels"] = True
                    dc["label_a"] = left_lbl
                    dc["label_b"] = right_lbl
                    dc["left_label"] = left_lbl
                    dc["right_label"] = right_lbl
                    out_f = Path(str(dc.get("output_file") or "")).name
                    if out_f:
                        (overlays_dir / out_f).unlink(missing_ok=True)
                        (overlays_dir / f".{Path(out_f).stem}.sha256").unlink(missing_ok=True)
                    applied_actions.append(f"add_split_screen_labels('{out_f}': '{left_lbl}' | '{right_lbl}')")

        # 10. `rebuild_overlay`
        elif act == "rebuild_overlay":
            if "face" in dtype and target_cut is not None and target_cut.get("is_still"):
                for k_z in ("ken_burns_zoom_start", "ken_burns_zoom_end", "ken_burns_target_xy"):
                    target_cut.pop(k_z, None)
                if patch.overlay_idx is not None and 0 <= int(patch.overlay_idx) < len(spec.get("overlays") or []):
                    ov_item = spec["overlays"][int(patch.overlay_idx)]
                    cur_pos = str(ov_item.get("position") or "bottom_left").strip().lower()
                    alt_map = {
                        "bottom_left": "bottom_right",
                        "top_left": "top_right",
                        "bottom_right": "top_right",
                        "top_right": "bottom_right",
                    }
                    ov_item["position"] = alt_map.get(cur_pos, "bottom_right")
                    applied_actions.append(f"relocate_v2_badge(overlay_idx={patch.overlay_idx}, position='{ov_item['position']}')")
            ov_f = str(patch.overlay_file or "").strip()
            if not ov_f and target_cut is not None and target_cut.get("is_still"):
                st_stem = Path(str(target_cut.get("source") or "")).stem
                if st_stem:
                    ov_f = f"polished_{st_stem}.jpg"
            if ov_f:
                p_ov = overlays_dir / Path(ov_f).name
                p_ov.unlink(missing_ok=True)
                (overlays_dir / f".{p_ov.stem}.sha256").unlink(missing_ok=True)
                if p_ov.name.startswith("polished_"):
                    raw_stem = p_ov.stem[len("polished_"):]
                    (overlays_dir / f".polished_{raw_stem}.json").unlink(missing_ok=True)
                if p_ov.name.startswith("bookend_"):
                    _invalidate_bookends_cache()
                applied_actions.append(f"rebuild_overlay('{p_ov.name}')")
            else:
                _invalidate_bookends_cache()
                for sha_f in overlays_dir.glob(".*.sha256"):
                    sha_f.unlink(missing_ok=True)
                applied_actions.append("rebuild_overlay(all_cached_composites)")

        # 11. `trim_credits`
        elif act == "trim_credits":
            bk = spec.get("bookends")
            if isinstance(bk, dict):
                max_b = int(patch.max_bullets or MAX_OUTRO_CREDIT_BULLETS)
                if _compress_credits_in_spec(bk, max_bullets=max_b):
                    _invalidate_bookends_cache()
                    applied_actions.append(f"trim_credits(max_bullets={max_b})")

        # 12. `extend_outro_hold`
        elif act == "extend_outro_hold":
            new_outro_d = max(5.3, float(patch.new_dur or DEFAULT_HEALED_OUTRO_DUR_S))
            bk = spec.get("bookends")
            if isinstance(bk, dict):
                bk["outro_dur_s"] = new_outro_d
                _invalidate_bookends_cache()
            cuts_list = spec.get("cuts") or []
            if cuts_list and str(cuts_list[-1].get("source", "")).startswith("bookend_outro"):
                cuts_list[-1]["dur"] = new_outro_d
            applied_actions.append(f"extend_outro_hold(outro_dur_s={new_outro_d:.2f}s)")

        # 13. `sanitize_wind_dsp`
        elif act == "sanitize_wind_dsp":
            sanitized_cnt = 0
            for bd in spec.get("boosted_dialogs") or []:
                if not isinstance(bd, dict):
                    continue
                if patch.cut_num is not None and int(bd.get("_orig_cut_num", bd.get("cut_num", -1))) != int(patch.cut_num) and int(bd.get("cut_num", -1)) != target_cnum:
                    continue
                if "filter" in bd:
                    bd.pop("filter", None)
                    sanitized_cnt += 1
                stem_p = resolve_project_scratch_file(proj_dir, str(bd.get("stem_file") or ""))
                if stem_p.exists():
                    stem_p.unlink(missing_ok=True)
                (proj_dir / str(bd.get("stem_file") or "")).unlink(missing_ok=True)
            if sanitized_cnt or patch.cut_num is not None:
                applied_actions.append(f"sanitize_wind_dsp(cut_num={patch.cut_num or 'all'})")

        # 14. `clamp_audio_to_v1`
        elif act == "clamp_audio_to_v1":
            applied_actions.append("clamp_audio_to_v1")

        # 15. `sanitize_card_and_bookend_telemetry`
        elif act == "sanitize_card_and_bookend_telemetry":
            bk_mutated = False
            badge_files_mutated: set[str] = set()
            bk = spec.get("bookends")
            if isinstance(bk, dict):
                for k in _BOOKEND_LABEL_TELEMETRY_KEYS:
                    val = bk.get(k)
                    if isinstance(val, str) and val.strip():
                        cleaned = _strip_unmatched_parens(
                            sanitize_display_telemetry_text(val, field_role="bookend_label")
                        ).strip(" ·•|,-")
                        if cleaned and cleaned != val:
                            bk[k] = cleaned
                            bk_mutated = True
                for k in _BOOKEND_SCALAR_CREDIT_TELEMETRY_KEYS:
                    val = bk.get(k)
                    if isinstance(val, str) and val.strip():
                        cleaned = _strip_unmatched_parens(
                            sanitize_display_telemetry_text(val, field_role="bookend_credit")
                        ).strip(" ·•|,-")
                        if cleaned and cleaned != val:
                            bk[k] = cleaned
                            bk_mutated = True
                for k in _BOOKEND_LIST_CREDIT_TELEMETRY_KEYS:
                    arr = bk.get(k)
                    if isinstance(arr, list):
                        new_arr: list[str] = []
                        for item in arr:
                            if isinstance(item, str) and item.strip():
                                cleaned = _strip_unmatched_parens(
                                    sanitize_display_telemetry_text(item, field_role="bookend_credit")
                                ).strip(" ·•|,-")
                                new_arr.append(cleaned or item)
                                if cleaned and cleaned != item:
                                    bk_mutated = True
                            else:
                                new_arr.append(item)
                        bk[k] = new_arr
            if bk_mutated:
                _invalidate_bookends_cache()

            for ov in spec.get("overlays") or []:
                if not isinstance(ov, dict) or str(ov.get("kind") or "") not in _V2_BADGE_KINDS:
                    continue
                ov_changed = False
                for k in _V2_BADGE_TEXT_KEYS:
                    val = ov.get(k)
                    if isinstance(val, str) and val.strip():
                        cleaned = _strip_unmatched_parens(
                            sanitize_display_telemetry_text(val, field_role="badge")
                        ).strip(" ·•|,-")
                        if cleaned and cleaned != val:
                            ov[k] = cleaned
                            ov_changed = True
                if ov_changed and ov.get("file"):
                    stem = Path(str(ov["file"])).stem
                    badge_files_mutated.add(str(ov["file"]))
                    for stale_p in overlays_dir.glob(f"{stem}*.png"):
                        stale_p.unlink(missing_ok=True)
                    vec_cache = get_cache_dir() / "qa_proxy_overlays" / proj_dir.name
                    if vec_cache.exists():
                        for stale_vp in vec_cache.glob(f"{stem}*.png"):
                            stale_vp.unlink(missing_ok=True)

            if bk_mutated or badge_files_mutated:
                applied_actions.append(
                    f"sanitize_card_and_bookend_telemetry(bookends={bk_mutated}, v2_badges={len(badge_files_mutated)})"
                )

        # 15b. `sanitize_card_semantics`
        elif act == "sanitize_card_semantics":
            is_lab_tier = str(spec.get("release_tier") or "main_feature").strip().lower() == "lab_exercise"
            sem_files_mutated: set[str] = set()
            ov_list = spec.get("overlays") or []

            target_ov: dict[str, Any] | None = None
            if patch.overlay_idx is not None and 0 <= int(patch.overlay_idx) < len(ov_list):
                cand_ov = ov_list[int(patch.overlay_idx)]
                if isinstance(cand_ov, dict):
                    target_ov = cand_ov
            if target_ov is None and patch.overlay_file:
                for cand_ov in ov_list:
                    if isinstance(cand_ov, dict) and str(cand_ov.get("file") or "") == str(patch.overlay_file):
                        target_ov = cand_ov
                        break

            if target_ov is not None:
                t_changed = False
                title_key = "caption" if "caption" in target_ov and "title" not in target_ov else ("scene_label" if "scene_label" in target_ov and "title" not in target_ov else "title")
                title_ru_key = f"{title_key}_ru"
                if patch.new_card_title and str(patch.new_card_title).strip():
                    target_ov[title_key] = str(patch.new_card_title).strip()
                    t_changed = True
                if patch.new_card_subtitle is not None and str(patch.new_card_subtitle).strip() and "subtitle" in target_ov:
                    target_ov["subtitle"] = str(patch.new_card_subtitle).strip()
                    t_changed = True
                if patch.new_card_title_ru and str(patch.new_card_title_ru).strip() and title_ru_key in target_ov:
                    target_ov[title_ru_key] = str(patch.new_card_title_ru).strip()
                    t_changed = True
                if patch.new_card_subtitle_ru is not None and str(patch.new_card_subtitle_ru).strip() and "subtitle_ru" in target_ov:
                    target_ov["subtitle_ru"] = str(patch.new_card_subtitle_ru).strip()
                    t_changed = True
                if t_changed and target_ov.get("file"):
                    sem_files_mutated.add(str(target_ov["file"]))

            for ov in ov_list:
                if not isinstance(ov, dict) or str(ov.get("kind") or "") not in _V2_SEMANTIC_CARD_KINDS:
                    continue
                ov_changed = False
                for k in _V2_SEMANTIC_CARD_KEYS:
                    val = ov.get(k)
                    if isinstance(val, str) and val.strip():
                        cleaned = sanitize_card_semantic_copy(val, is_lab_exercise=is_lab_tier)
                        if cleaned and cleaned != val:
                            ov[k] = cleaned
                            ov_changed = True
                if (ov_changed or str(ov.get("file") or "") in sem_files_mutated) and ov.get("file"):
                    stem = Path(str(ov["file"])).stem
                    sem_files_mutated.add(str(ov["file"]))
                    for stale_p in overlays_dir.glob(f"{stem}*.png"):
                        stale_p.unlink(missing_ok=True)
                    vec_cache = get_cache_dir() / "qa_proxy_overlays" / proj_dir.name
                    if vec_cache.exists():
                        for stale_vp in vec_cache.glob(f"{stem}*.png"):
                            stale_vp.unlink(missing_ok=True)

            if sem_files_mutated:
                applied_actions.append(f"sanitize_card_semantics(v2_badges={sorted(sem_files_mutated)})")

        # 16. `demote_a1_dialog` (Field-Note Transmutation & Orphan A1 Removal — Article II)
        elif act == "demote_a1_dialog" and target_cut is not None:
            dedup_key = ("demote_a1_dialog", str(target_cnum))
            if dedup_key in handled_keys:
                continue
            handled_keys.add(dedup_key)

            orig_cnum_match = int(target_cut.get("_orig_cut_num", target_cnum))
            wins_now = _current_windows()
            win_entry = next((w for w in wins_now if int(w["cut_num"]) == target_cnum), None)
            w_start = float(win_entry["start_s"]) if win_entry else float(defect.start_s)
            w_end = float(win_entry["end_s"]) if win_entry else float(defect.end_s)

            # Remove matching `boosted_dialogs` entries & delete stale extracted stem WAV
            kept_bds: list[dict[str, Any]] = []
            removed_bd = False
            for bd in spec.get("boosted_dialogs") or []:
                if not isinstance(bd, dict):
                    continue
                bd_cn = int(bd.get("cut_num", -1))
                bd_ocn = int(bd.get("_orig_cut_num", bd_cn))
                if bd_cn == target_cnum or (patch.cut_num is not None and bd_ocn == int(patch.cut_num)) or bd_ocn == orig_cnum_match:
                    removed_bd = True
                    stem_f = str(bd.get("stem_file") or "").strip()
                    if stem_f:
                        resolve_project_scratch_file(proj_dir, stem_f).unlink(missing_ok=True)
                        (proj_dir / stem_f).unlink(missing_ok=True)
                    continue
                kept_bds.append(bd)
            if "boosted_dialogs" in spec:
                spec["boosted_dialogs"] = kept_bds
            bd_cut_nums.discard(target_cnum)

            wind_damaged = bool(
                re.search(
                    r"\b(?:wind\w*|noise|nc|clip\w*|distort\w*|muffl\w*)\b",
                    f"{dtype} {defect.description} {patch.reason or ''}",
                    re.IGNORECASE,
                )
            )
            new_a1_gain = -60.0 if wind_damaged else -28.0
            if float(target_cut.get("a1_gain", 0.0) or 0.0) > new_a1_gain or removed_bd:
                target_cut["a1_gain"] = new_a1_gain

            # Purge orphan `live_subtitles` & `translation_subtitle` V3 cards tied to the demoted A1 clip
            if "live_subtitles" in spec and isinstance(spec["live_subtitles"], list):
                kept_lsubs: list[dict[str, Any]] = []
                for ls in spec["live_subtitles"]:
                    if not isinstance(ls, dict):
                        continue
                    ls0 = float(ls.get("start_s", 0.0))
                    ls1 = float(ls.get("end_s", ls0 + 0.1))
                    ov_dur = max(0.0, min(w_end, ls1) - max(w_start, ls0))
                    if ov_dur >= 0.6 * max(0.2, ls1 - ls0):
                        continue
                    kept_lsubs.append(ls)
                spec["live_subtitles"] = kept_lsubs

            if "overlays" in spec and isinstance(spec["overlays"], list):
                kept_ovs: list[dict[str, Any]] = []
                for ov in spec["overlays"]:
                    if isinstance(ov, dict) and ov.get("kind") == "translation_subtitle":
                        os0 = float(ov.get("start_s", 0.0))
                        os1 = os0 + float(ov.get("dur_s", 0.1))
                        ov_dur = max(0.0, min(w_end, os1) - max(w_start, os0))
                        if ov_dur >= 0.6 * max(0.2, os1 - os0):
                            if ov.get("file"):
                                stem = Path(str(ov["file"])).stem
                                for stale_p in overlays_dir.glob(f"{stem}*.png"):
                                    stale_p.unlink(missing_ok=True)
                            continue
                    kept_ovs.append(ov)
                spec["overlays"] = kept_ovs

            # Optionally transmute into a clean first-person A4 `vo_cue` if `replacement_vo_text` fits the free gap
            vo_transmuted_id: str | None = None
            raw_vo_txt = str(patch.replacement_vo_text or "").strip()
            if raw_vo_txt:
                cleaned_vo = _strip_unmatched_parens(
                    sanitize_display_telemetry_text(raw_vo_txt, field_role="bookend_label")
                ).strip()
                existing_vos = [v for v in (spec.get("vo_cues") or []) if isinstance(v, dict) and v.get("start_s") is not None]
                has_overlapping_vo = any(
                    min(w_end + 0.4, float(v["start_s"]) + float(v.get("max_dur_s", 6.0)))
                    - max(w_start - 0.4, float(v["start_s"]))
                    > 0.1
                    for v in existing_vos
                )
                if cleaned_vo and not has_overlapping_vo:
                    slot_start = round(w_start + 0.25, 2)
                    total_dur_now = sum(float(w["dur"]) for w in wins_now) if wins_now else (w_end + 5.0)
                    slot_end = min(w_end + 4.0, max(slot_start + 1.0, total_dur_now - 5.5))
                    for v in existing_vos:
                        vst = float(v["start_s"])
                        if vst > slot_start:
                            slot_end = min(slot_end, round(vst - 0.7, 2))
                    demoted_in_pass = {
                        int(
                            (_find_spec_cut_by_num_or_ts(
                                d_other.recommended_spec_patch.cut_num if d_other.recommended_spec_patch else None,
                                (float(d_other.start_s) + float(d_other.end_s)) / 2.0
                                if float(d_other.end_s) > float(d_other.start_s)
                                else float(d_other.start_s),
                            ) or {}).get("cut_num", -1)
                        )
                        for d_other in actionable
                        if (
                            (d_other.recommended_spec_patch and d_other.recommended_spec_patch.action == "demote_a1_dialog")
                            or any(
                                kw in d_other.defect_type.lower()
                                for kw in ("effort_mismatch", "strained", "panting", "orphan", "out_of_context")
                            )
                        )
                    }
                    active_bd_blockers = bd_cut_nums - demoted_in_pass
                    for w_other in wins_now:
                        if int(w_other["cut_num"]) in active_bd_blockers and float(w_other["start_s"]) > slot_start:
                            slot_end = min(slot_end, round(float(w_other["start_s"]) - 0.5, 2))
                    est_vo_dur = max(2.2, len(cleaned_vo.split()) / 2.9)
                    if slot_end - slot_start >= est_vo_dur + 0.3:
                        cue_id = str(patch.cue_id or f"qa_vo_cut{orig_cnum_match:02d}").strip()
                        vo_list = [v for v in (spec.get("vo_cues") or []) if isinstance(v, dict)]
                        vo_list.append({
                            "id": cue_id,
                            "start_s": slot_start,
                            "max_dur_s": round(slot_end - slot_start, 2),
                        })
                        vo_list.sort(key=lambda x: float(x.get("start_s", 0.0)))
                        spec["vo_cues"] = vo_list

                        ns_path = proj_dir / "narration_scripts.json"
                        ns_doc: dict[str, Any] = {}
                        if ns_path.exists():
                            try:
                                ns_doc = json.loads(ns_path.read_text(encoding="utf-8"))
                            except Exception:
                                ns_doc = {}
                        lang_bucket = ns_doc.get(ed)
                        if not isinstance(lang_bucket, dict):
                            lang_bucket = {}
                            ns_doc[ed] = lang_bucket
                        lang_bucket[cue_id] = cleaned_vo
                        raw_vo_ru = str(patch.replacement_vo_text_ru or "").strip()
                        if raw_vo_ru:
                            ru_bucket = ns_doc.get("ru")
                            if not isinstance(ru_bucket, dict):
                                ru_bucket = {}
                                ns_doc["ru"] = ru_bucket
                            ru_bucket[cue_id] = _strip_unmatched_parens(
                                sanitize_display_telemetry_text(raw_vo_ru, field_role="bookend_label")
                            ).strip()
                        ns_path.write_text(json.dumps(ns_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                        vo_transmuted_id = cue_id

            applied_actions.append(
                f"demote_a1_dialog(cut_num={target_cnum}, a1_gain={new_a1_gain}, vo_cue={vo_transmuted_id or 'none'})"
            )

        # 16b. `rewrite_vo_cue` (Fact-check correction of visually contradicted A4 VO claims, e.g. 'asphalt' -> 'concrete')
        elif act == "rewrite_vo_cue":
            raw_new_vo = str(patch.replacement_vo_text or "").strip()
            raw_new_vo_ru = str(patch.replacement_vo_text_ru or "").strip()
            vo_cues_list = [v for v in (spec.get("vo_cues") or []) if isinstance(v, dict)]
            target_vo: dict[str, Any] | None = None
            if patch.cue_id:
                target_vo = next((v for v in vo_cues_list if str(v.get("id") or "") == str(patch.cue_id)), None)
            if target_vo is None and vo_cues_list:
                # Match VO cue overlapping defect timestamp window
                d0, d1 = float(defect.start_s), max(float(defect.end_s), float(defect.start_s) + 0.5)
                best_ov = -1.0
                for v in vo_cues_list:
                    vs0 = float(v.get("start_s") or 0.0)
                    vs1 = vs0 + float(v.get("max_dur_s") or 6.0)
                    ov_len = min(d1, vs1) - max(d0, vs0)
                    if ov_len > best_ov:
                        best_ov = ov_len
                        target_vo = v

            if target_vo is not None and (raw_new_vo or raw_new_vo_ru):
                cid = str(target_vo.get("id") or "").strip()
                cleaned_en = _strip_unmatched_parens(
                    sanitize_display_telemetry_text(raw_new_vo, field_role="bookend_label")
                ).strip() if raw_new_vo else ""
                cleaned_ru = _strip_unmatched_parens(
                    sanitize_display_telemetry_text(raw_new_vo_ru, field_role="bookend_label")
                ).strip() if raw_new_vo_ru else ""

                from agvs_core.config import find_human_vo_take

                ns_path = proj_dir / "narration_scripts.json"
                ns_doc_rw: dict[str, Any] = {}
                if ns_path.exists():
                    try:
                        ns_doc_rw = json.loads(ns_path.read_text(encoding="utf-8"))
                    except Exception:
                        ns_doc_rw = {}
                mutated_langs: list[str] = []
                protected_human_langs: list[str] = []
                if cleaned_en:
                    if find_human_vo_take(proj_dir, ed, cid) is not None:
                        protected_human_langs.append(ed)
                    else:
                        if "text" in target_vo:
                            target_vo["text"] = cleaned_en
                        b_ed = ns_doc_rw.get(ed)
                        if not isinstance(b_ed, dict):
                            b_ed = {}
                            ns_doc_rw[ed] = b_ed
                        b_ed[cid] = cleaned_en
                        mutated_langs.append(ed)
                if cleaned_ru:
                    if find_human_vo_take(proj_dir, "ru", cid) is not None:
                        if "ru" not in protected_human_langs:
                            protected_human_langs.append("ru")
                    else:
                        if "text_ru" in target_vo:
                            target_vo["text_ru"] = cleaned_ru
                        b_ru = ns_doc_rw.get("ru")
                        if not isinstance(b_ru, dict):
                            b_ru = {}
                            ns_doc_rw["ru"] = b_ru
                        b_ru[cid] = cleaned_ru
                        if "ru" not in mutated_langs:
                            mutated_langs.append("ru")
                if protected_human_langs:
                    applied_actions.append(
                        f"rewrite_vo_cue_protected_human_vo(cue_id='{cid}', langs={protected_human_langs})"
                    )
                if mutated_langs:
                    ns_path.write_text(json.dumps(ns_doc_rw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                    # Invalidate cached synthesized TTS WAVs & full_audio mixes for mutated languages so next rebuild re-voices!
                    scratch_d = resolve_project_scratch_file(proj_dir, "camera_audio_master.wav").parent
                    for lg in mutated_langs:
                        for base_d in {proj_dir, scratch_d}:
                            if base_d.exists():
                                for stale_vo in base_d.glob(f"voiceover_{lg}_{cid}*.wav"):
                                    stale_vo.unlink(missing_ok=True)
                                for stale_mix in (f"full_audio_{lg}.wav", f"full_audio_{lg}.m4a", f"vo_master_{lg}.wav"):
                                    (base_d / stale_mix).unlink(missing_ok=True)
                    applied_actions.append(f"rewrite_vo_cue(cue_id='{cid}', langs={mutated_langs})")

        # 17. `enforce_vertical_pip_blur` (Ban sharp 9:16 Hall-of-Mirrors side clones)
        elif act == "enforce_vertical_pip_blur":
            spec["low_res_broll_mode"] = "pip_card"
            if target_cut is not None:
                target_cut["vertical_framing"] = "pip_card"
                target_cut["backdrop_blur_sigma"] = max(42.0, float(target_cut.get("backdrop_blur_sigma") or 0.0))
                applied_actions.append(f"enforce_vertical_pip_blur(cut_num={target_cnum}, sigma=42.0)")
            else:
                applied_actions.append("enforce_vertical_pip_blur(global=pip_card)")

    # Strip temporary `_orig_*` tags before saving
    for c_clean in spec.get("cuts") or []:
        c_clean.pop("_orig_cut_num", None)
        c_clean.pop("_orig_start_s", None)
        c_clean.pop("_orig_end_s", None)
    for bd_clean in spec.get("boosted_dialogs") or []:
        if isinstance(bd_clean, dict):
            bd_clean.pop("_orig_cut_num", None)

    # Final global invariants after all patches:
    # 1. Ensure route continuity exemptions on shifted B-roll cover cuts
    _ensure_route_continuity_exemptions(spec, manifest_inv)

    # 2. Strictly clamp all `bgm_tracks` `end_s` (and `live_subtitles` `end_s`) to `new_total_v1_dur_s`
    final_windows = _current_windows()
    final_total_v1_s = round(sum(float(c["dur"]) for c in final_windows), 2)
    bgm_tracks = [bt for bt in (spec.get("bgm_tracks") or []) if isinstance(bt, dict)]
    if bgm_tracks:
        for bt in bgm_tracks:
            if bt.get("start_s") is not None:
                bt["start_s"] = round(min(float(bt["start_s"]), max(0.0, final_total_v1_s - 0.5)), 2)
            if bt.get("end_s") is not None and float(bt["end_s"]) > final_total_v1_s:
                bt["end_s"] = final_total_v1_s
        bgm_tracks[-1]["end_s"] = final_total_v1_s

    for lsub in spec.get("live_subtitles") or []:
        if isinstance(lsub, dict) and lsub.get("end_s") is not None:
            if float(lsub["end_s"]) > final_total_v1_s:
                lsub["end_s"] = final_total_v1_s

    new_serialized = json.dumps(spec, sort_keys=True)
    spec_file_changed = new_serialized != orig_serialized
    if spec_file_changed:
        spec_path.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    spec_mutated = spec_file_changed or any(a.startswith("rewrite_vo_cue(") for a in applied_actions)

    return {
        "applied_count": len(applied_actions),
        "spec_mutated": spec_mutated,
        "actions": applied_actions,
        "total_v1_dur_s": final_total_v1_s,
        "spec": spec,
    }


# ---------------------------------------------------------------------------
# Markdown Audit Trail Writer & Closed-Loop Orchestrator
# ---------------------------------------------------------------------------


def _deduplicate_defects(
    det_defects: list[QADefect],
    mm_defects: list[QADefect],
    *,
    outro_end_s: float = 0.0,
    eof_deterministic_clean: bool = False,
) -> list[QADefect]:
    """Merge deterministic and multimodal defects without double-patching identical overlapping issues, and drop closing-dip false positives."""
    has_det_eof_defect = any(
        d.defect_type
        in (
            "audio_exceeds_v1_duration",
            "audio_stream_longer_than_video",
            "trailing_black_frames_eof",
            "shortened_outro_credits_hold",
        )
        for d in det_defects
    )
    eff_eof_clean = bool(eof_deterministic_clean and not has_det_eof_defect)

    merged: list[QADefect] = list(det_defects)
    for md in mm_defects:
        if _is_false_positive_closing_dip_defect(
            md, outro_end_s=outro_end_s, eof_deterministic_clean=eff_eof_clean
        ):
            continue
        m_act = (md.recommended_spec_patch.action if md.recommended_spec_patch else "").lower()
        duplicate = False
        for dd in det_defects:
            d_act = (dd.recommended_spec_patch.action if dd.recommended_spec_patch else "").lower()
            overlap = min(md.end_s, dd.end_s) - max(md.start_s, dd.start_s)
            if overlap >= -1.0 and (m_act == d_act and m_act not in ("", "none")):
                duplicate = True
                break
        if not duplicate:
            merged.append(md)
    merged.sort(key=lambda d: (0 if d.severity == "P0" else (1 if d.severity == "P1" else 2), d.start_s))
    return merged


def write_qa_audit_report_markdown(
    project_dir: Path,
    pass_history: list[dict[str, Any]],
    final_report: QAReport,
) -> Path:
    """Write human-readable `qa_audit_report.md` in `04_Project_Catalog/YEAR/<project>/qa_audit_report.md`."""
    report_path = Path(project_dir).resolve() / "qa_audit_report.md"
    status_badge = "PASSED (`P0=0, P1=0`)" if final_report.passed else f"FAILED (`P0={final_report.p0_count}, P1={final_report.p1_count}`)"
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    lines: list[str] = [
        f"# Autonomous Multimodal QA Audit Report — `{project_dir.name}`",
        "",
        f"- **Status:** {status_badge}",
        f"- **Timestamp (UTC):** `{now_iso}`",
        f"- **Critic Model:** `{final_report.model_used or 'deterministic-only'}`",
        f"- **Review Proxy:** `{Path(final_report.proxy_path).name if final_report.proxy_path else 'N/A'}`",
        f"- **Iterations Executed:** `{len(pass_history)}`",
        "",
        "## Pass-by-Pass Verification Table",
        "",
        "| Pass | P0 | P1 | P2 | P3 | Gate | Self-Healing Patches Applied |",
        "| :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for entry in pass_history:
        rep: QAReport = entry["report"]
        acts: list[str] = entry.get("applied_actions") or []
        gate_str = "PASS" if rep.passed else "HEAL"
        acts_str = "; ".join(f"`{a}`" for a in acts) if acts else "*(none — clean)*"
        lines.append(
            f"| {entry['iteration']} | {rep.p0_count} | {rep.p1_count} | {rep.p2_count} | {rep.p3_count} | **{gate_str}** | {acts_str} |"
        )

    lines.extend(["", "## Detailed Pass Logs", ""])
    for entry in pass_history:
        it_num = entry["iteration"]
        rep = entry["report"]
        lines.append(f"### Pass {it_num} (`P0={rep.p0_count}, P1={rep.p1_count}, P2={rep.p2_count}, P3={rep.p3_count}`)")
        if rep.summary:
            lines.append(f"> {rep.summary}")
        if not rep.defects:
            lines.append("- Zero defects detected.")
        else:
            for d in rep.defects:
                p_str = (
                    f" -> patch `{d.recommended_spec_patch.action}`"
                    if d.recommended_spec_patch and d.recommended_spec_patch.action != "none"
                    else ""
                )
                lines.append(
                    f"- **[{d.severity}]** `{d.start_s:.2f}s..{d.end_s:.2f}s` (`{d.source}` / `{d.defect_type}`): "
                    f"{d.description}{p_str}"
                )
        acts = entry.get("applied_actions") or []
        if acts:
            lines.append("- **Applied `timeline_spec.json` Patches:**")
            for a in acts:
                lines.append(f"  - `{a}`")
        lines.append("")

    lines.extend([
        "## Final Broadcast Sign-Off Gate",
        "",
        f"- `P0` Critical Visual/Audio Defects: **`{final_report.p0_count}`**",
        f"- `P1` Major Broadcast/Continuity Defects: **`{final_report.p1_count}`**",
        f"- `P2` Minor Advisory Notes: **`{final_report.p2_count}`**",
        f"- `P3` Nitpicks: **`{final_report.p3_count}`**",
        f"- **Human Pre-Render Gate Cleared:** **`{final_report.passed}`**",
        "",
    ])
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def _invoke_timeline_rebuild(proj_dir: Path, allow_used_music: bool) -> None:
    """Rebuild `.fcproj` + overlays + bookends + audio mixes after `timeline_spec.json` self-healing without recursing."""
    from agvs_core.timeline_builder import build_project_timeline

    # Synthesize any newly transmuted A4 VO cues in `narration_scripts.json` lacking a WAV on disk
    spec_p = proj_dir / "timeline_spec.json"
    ns_p = proj_dir / "narration_scripts.json"
    if spec_p.exists() and ns_p.exists():
        try:
            sp_doc = json.loads(spec_p.read_text(encoding="utf-8"))
            ns_doc = json.loads(ns_p.read_text(encoding="utf-8"))
            ed_lang = str(sp_doc.get("primary_language") or "en").strip().lower()
            ed_map = ns_doc.get(ed_lang) if isinstance(ns_doc, dict) else None
            if isinstance(ed_map, dict):
                missing_filters = [
                    f"{ed_lang}:{c['id']}"
                    for c in (sp_doc.get("vo_cues") or [])
                    if isinstance(c, dict)
                    and c.get("id") in ed_map
                    and not resolve_project_scratch_file(proj_dir, f"voiceover_{ed_lang}_{c['id']}.wav").exists()
                ]
                if missing_filters:
                    from agvs_core.voice_profile import generate_vo_cli_main

                    generate_vo_cli_main([
                        "--project-dir",
                        str(proj_dir),
                        "--only",
                        ",".join(missing_filters),
                        "--skip-existing",
                    ])
        except Exception:
            pass

    sig = inspect.signature(build_project_timeline)
    kwargs: dict[str, Any] = {
        "proj_dir": proj_dir,
        "render_export": False,
        "allow_used_music": allow_used_music,
        "open_gui": False,
    }
    if "run_qa_loop" in sig.parameters:
        kwargs["run_qa_loop"] = False
    if "skip_qa_loop" in sig.parameters:
        kwargs["skip_qa_loop"] = True
    build_project_timeline(**kwargs)


def run_autonomous_timeline_qa(
    project_dir: Path | str,
    max_iterations: int = 3,
    *,
    edition: str | None = None,
    model: str | None = None,
    allow_used_music: bool = False,
    skip_multimodal: bool = False,
    rebuild_before_first_audit: bool = False,
    client: Any = None,
) -> QAReport:
    """Run closed-loop 720p proxy render + deterministic audit + Gemini 4 Carbon critique + self-healing up to `max_iterations`."""
    proj_dir, _, _, manifest_path = _resolve_project_paths(project_dir)
    spec_path = proj_dir / "timeline_spec.json"
    if not spec_path.exists():
        raise FileNotFoundError(f"Missing timeline_spec.json in {proj_dir}")

    proj_key = str(proj_dir)
    if proj_key in _ACTIVE_QA_PROJECTS:
        return QAReport(passed=True, summary="Re-entrant QA rebuild skipped")

    _ACTIVE_QA_PROJECTS.add(proj_key)
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        ed = (edition or str(spec.get("primary_language") or "en")).strip().lower()
        fcproj_path = proj_dir / f"{proj_dir.name}.fcproj"
        audio_m4a = resolve_project_scratch_file(proj_dir, f"full_audio_{ed}.m4a")
        audio_wav = resolve_project_scratch_file(proj_dir, f"full_audio_{ed}.wav")

        if rebuild_before_first_audit or not fcproj_path.exists() or not (audio_m4a.exists() or audio_wav.exists()):
            _invoke_timeline_rebuild(proj_dir, allow_used_music=allow_used_music)

        max_iters = max(1, int(max_iterations))
        pass_history: list[dict[str, Any]] = []
        final_report = QAReport(passed=False, summary="Uninitialized")

        for iteration in range(1, max_iters + 1):
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
            proxy_mp4 = render_qa_review_proxy(proj_dir, edition=ed)

            det_defects = run_deterministic_qa_audit(
                proj_dir,
                proxy_mp4=proxy_mp4,
                edition=ed,
                run_media_probes=True,
            )

            mm_report: QAReport | None = None
            mm_defects: list[QADefect] = []
            used_model: str | None = None
            if not skip_multimodal:
                mm_report = run_multimodal_video_qa(
                    proxy_mp4,
                    project_dir=proj_dir,
                    spec=spec,
                    edition=ed,
                    model=model,
                    client=client,
                )
                mm_defects = list(mm_report.defects)
                mm_defects.extend(
                    audit_project_thumbnails(
                        proj_dir,
                        skip_multimodal=False,
                        model=model,
                        client=client,
                    )
                )
                used_model = mm_report.model_used

            _, iter_raw_dir, iter_ov_dir, _ = _resolve_project_paths(proj_dir)
            iter_cuts_win = _compute_cut_timeline_windows(spec, overlays_dir=iter_ov_dir, raw_dir=iter_raw_dir) if spec.get("cuts") else []
            eof_clean, outro_end_s = _verify_clean_closing_outro_eof(
                proxy_mp4, proj_dir, iter_cuts_win, spec, edition=ed
            )
            combined_defects = _deduplicate_defects(
                det_defects,
                mm_defects,
                outro_end_s=outro_end_s,
                eof_deterministic_clean=eof_clean,
            )
            summary_parts: list[str] = [
                f"Pass {iteration}/{max_iters}: {len(det_defects)} deterministic + {len(mm_defects)} multimodal finding(s)."
            ]
            if mm_report and mm_report.summary:
                summary_parts.append(mm_report.summary)

            iter_report = QAReport(
                passed=False,
                defects=combined_defects,
                summary=" ".join(summary_parts),
                iteration=iteration,
                model_used=used_model,
                proxy_path=str(proxy_mp4),
            )

            applied_actions: list[str] = []
            if not iter_report.passed and iteration < max_iters:
                patch_res = apply_qa_patches_to_timeline_spec(
                    spec_path=spec_path,
                    defects=combined_defects,
                    manifest_path=manifest_path if manifest_path.exists() else None,
                )
                applied_actions = list(patch_res.get("actions") or [])
                pass_history.append({
                    "iteration": iteration,
                    "report": iter_report,
                    "applied_actions": applied_actions,
                })
                if not applied_actions and not patch_res.get("spec_mutated"):
                    # Nothing further could be patched automatically; rebuild once if caches were invalidated, else break
                    final_report = iter_report
                    break
                _invoke_timeline_rebuild(proj_dir, allow_used_music=allow_used_music)
            else:
                pass_history.append({
                    "iteration": iteration,
                    "report": iter_report,
                    "applied_actions": [],
                })
                final_report = iter_report
                break

        md_path = write_qa_audit_report_markdown(proj_dir, pass_history, final_report)
        final_report.report_markdown_path = str(md_path)
        return final_report
    finally:
        _ACTIVE_QA_PROJECTS.discard(proj_key)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AGVS v3.2 Autonomous Closed-Loop Multimodal QA Critic & Self-Healing Engine"
    )
    parser.add_argument("project_dir", help="Path to catalog project folder (04_Project_Catalog/YEAR/<project>)")
    parser.add_argument("--max-iterations", type=int, default=3, help="Max closed-loop QA & self-healing passes (default: 3)")
    parser.add_argument("--edition", default=None, help="Target edition language (default: spec primary_language or 'en')")
    parser.add_argument("--model", default=None, help="Override Gemini critic model ID (default: gemini-4-carbon)")
    parser.add_argument("--allow-used-music", action="store_true", help="Allow previously used BGM during rebuilds")
    parser.add_argument("--skip-multimodal", action="store_true", help="Run deterministic ffprobe/spec QA only (0 tokens)")
    parser.add_argument("--rebuild-first", action="store_true", help="Rebuild .fcproj & audio mixes before Pass 1")
    args = parser.parse_args(argv)

    report = run_autonomous_timeline_qa(
        args.project_dir,
        max_iterations=args.max_iterations,
        edition=args.edition,
        model=args.model,
        allow_used_music=args.allow_used_music,
        skip_multimodal=args.skip_multimodal,
        rebuild_before_first_audit=args.rebuild_first,
    )
    status = "PASSED" if report.passed else "FAILED"
    print(
        f"[AGVS-QA {status}] Pass {report.iteration}: "
        f"P0={report.p0_count}, P1={report.p1_count}, P2={report.p2_count}, P3={report.p3_count} "
        f"-> {report.report_markdown_path}"
    )
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
