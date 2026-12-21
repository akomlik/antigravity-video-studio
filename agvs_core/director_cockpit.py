"""
Self-Contained Side-Panel Multimedia Director Cockpit Generator (`agvs-cockpit`).

Bundles clickable 18s stereo music candidate hooks, clickable high-res still/illustration/flashback
previews (plus archival memory-dissolve clips), clickable 5s upright video+audio scene previews across
the 3-Tier Thought-Line Matrix (`Short YT` / `Medium Compromise` / `Full Documentary`), and Stage 1
settings pills (`Primary Language`, `Telemetry HUD`, `Publishing Mode`, `Flickr Privacy`) into ONE
zero-server, CSP-safe self-contained HTML artifact (`< 8.5 MB`, `0` base64 bytes in LLM context).
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from agvs_core.config import (
    find_binary,
    get_studio_root,
    resolve_bgm_track_path,
    resolve_media_path,
    resolve_studio_path,
)


class TierOptionSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    s: int = Field(ge=0, description="Projected duration in seconds (0 = dropped in this tier)")
    desc: str = Field(default="", description="Concise explanation of this tier's cut")


class CockpitMusicCandidate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    file: str = Field(description="Portable track path (03_Audio_Library/..., personal_music/..., or local path)")
    title: str
    artist: str = ""
    meta: str = ""
    hook_start_s: float = Field(default=20.0, ge=0.0)
    hook_dur_s: float = Field(default=18.0, ge=3.0, le=30.0)
    selected: bool = False


class CockpitStillCandidate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    file: str = Field(description="Image or memory-dissolve video path relative to raw_dir, catalog_dir, or studio_root")
    title: str
    caption: str = ""
    kind: Literal["image", "video"] = "image"
    selected: bool = True


class CockpitSceneRow(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    title: str
    refs: str = ""
    preview_src: Optional[str] = None
    preview_start_s: float = Field(default=0.0, ge=0.0)
    preview_dur_s: float = Field(default=5.0, ge=0.0, le=12.0)
    rotation_deg: float = 0.0
    short: TierOptionSpec
    medium: TierOptionSpec
    full: TierOptionSpec
    default_tier: Literal["short", "medium", "full"] = "medium"


class CockpitStageSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")
    primary_language: Literal["en", "ru", "none"] = "en"
    publishing_mode: Literal["option_a", "en_only", "option_b", "lab_exercise"] = "option_a"
    youtube_public_policy: Literal["enqueue_fifo", "suspend_reserve", "keep_unlisted", "keep_private"] = "enqueue_fifo"
    youtube_queue_priority: Literal["normal", "high_front", "high", "low"] = "normal"
    flickr_privacy: Literal["public", "friends_family", "family", "private", "skip"] = "public"
    hud_mode: Literal["auto", "always_on", "off"] = "auto"
    archival_treatment: Literal["memory_dissolve", "living_parallax", "pure_stills"] = "memory_dissolve"
    execution_flow: Literal["pause_for_filmcraft_review", "autopilot_end_to_end"] = "pause_for_filmcraft_review"


class CockpitSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    project_name: str
    title: str
    subtitle: str = "1-click audio audition, video clip preview, still/illustration lightbox & 3-tier scene matrix."
    controlling_idea: str = ""
    raw_dir: Optional[str] = None
    settings: CockpitStageSettings = Field(default_factory=CockpitStageSettings)
    music_candidates: list[CockpitMusicCandidate] = Field(default_factory=list)
    stills: list[CockpitStillCandidate] = Field(default_factory=list)
    scenes: list[CockpitSceneRow] = Field(default_factory=list)


_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff"}


def _b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _resolve_asset_path(
    path_str: str,
    *,
    raw_dir: Optional[Path],
    spec_dir: Path,
    is_bgm: bool = False,
) -> Path:
    raw_val = (path_str or "").strip()
    if not raw_val:
        raise FileNotFoundError("Empty media path")

    if is_bgm:
        try:
            p = resolve_bgm_track_path(raw_val)
            if p.exists():
                return p
        except Exception:
            pass

    cand = Path(raw_val).expanduser()
    if cand.is_absolute() and cand.exists():
        return cand

    search_roots = []
    if raw_dir:
        search_roots.extend([raw_dir, raw_dir / "lr_curated", raw_dir / "archival"])
    search_roots.extend([spec_dir, get_studio_root()])
    for root in search_roots:
        p = (root / raw_val).resolve()
        if p.exists():
            return p

    for resolver in (resolve_media_path, resolve_studio_path):
        try:
            p = resolver(raw_val)
            if p.exists():
                return p
        except Exception:
            continue

    raise FileNotFoundError(f"Could not resolve cockpit media path: {raw_val}")


def _rotation_vf_prefix(rotation_deg: float) -> str:
    deg = int(round(rotation_deg)) % 360
    if deg == 180:
        return "hflip,vflip,"
    if deg == 90:
        return "transpose=1,"
    if deg == 270:
        return "transpose=2,"
    return ""


def _extract_scene_media(
    ffmpeg_bin: str,
    tmp_dir: Path,
    scene: CockpitSceneRow,
    raw_dir: Optional[Path],
    spec_dir: Path,
    video_crf: int,
) -> tuple[str, Optional[str], Optional[str]]:
    if not scene.preview_src:
        return scene.id, None, None
    src = _resolve_asset_path(scene.preview_src, raw_dir=raw_dir, spec_dir=spec_dir)
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in scene.id)
    thumb_out = tmp_dir / f"sc_thumb_{safe_id}.jpg"
    rot_vf = _rotation_vf_prefix(scene.rotation_deg)

    if src.suffix.lower() in _IMAGE_EXTS or scene.preview_dur_s <= 0.0:
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-loglevel", "error", "-i", str(src),
                "-frames:v", "1",
                "-vf", f"{rot_vf}scale=320:180:force_original_aspect_ratio=increase,crop=320:180,format=yuvj420p",
                "-q:v", "6", str(thumb_out),
            ],
            check=True,
        )
        return scene.id, _b64(thumb_out), None

    thumb_ss = scene.preview_start_s + min(1.2, scene.preview_dur_s * 0.35)
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-loglevel", "error",
            "-ss", f"{thumb_ss:.2f}", "-i", str(src),
            "-frames:v", "1",
            "-vf", f"{rot_vf}scale=320:180:force_original_aspect_ratio=increase,crop=320:180,format=yuvj420p",
            "-q:v", "6", str(thumb_out),
        ],
        check=True,
    )

    clip_out = tmp_dir / f"sc_clip_{safe_id}.mp4"
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-loglevel", "error",
            "-ss", f"{scene.preview_start_s:.2f}",
            "-t", f"{scene.preview_dur_s:.2f}",
            "-i", str(src),
            "-dn",
            "-vf", f"{rot_vf}scale=426:240:force_original_aspect_ratio=decrease,pad=426:240:(ow-iw)/2:(oh-ih)/2,fps=20,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", str(video_crf),
            "-c:a", "aac", "-b:a", "48k", "-ac", "1", "-ar", "32000",
            "-movflags", "+faststart",
            str(clip_out),
        ],
        check=True,
    )
    return scene.id, _b64(thumb_out), _b64(clip_out)


def _extract_music_hook(
    ffmpeg_bin: str,
    tmp_dir: Path,
    item: CockpitMusicCandidate,
    raw_dir: Optional[Path],
    spec_dir: Path,
) -> tuple[str, str]:
    src = _resolve_asset_path(item.file, raw_dir=raw_dir, spec_dir=spec_dir, is_bgm=True)
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in item.id)
    out = tmp_dir / f"mu_{safe_id}.m4a"
    fade_out_st = max(0.2, item.hook_dur_s - 0.8)
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-loglevel", "error",
            "-ss", f"{item.hook_start_s:.2f}",
            "-t", f"{item.hook_dur_s:.2f}",
            "-i", str(src),
            "-vn", "-dn",
            "-af", f"afade=t=in:st=0:d=0.35,afade=t=out:st={fade_out_st:.2f}:d=0.75",
            "-c:a", "aac", "-b:a", "56k", "-ac", "2", "-ar", "44100",
            "-movflags", "+faststart",
            str(out),
        ],
        check=True,
    )
    return item.id, _b64(out)


def _extract_still_media(
    ffmpeg_bin: str,
    tmp_dir: Path,
    item: CockpitStillCandidate,
    raw_dir: Optional[Path],
    spec_dir: Path,
) -> tuple[str, str, str, str]:
    src = _resolve_asset_path(item.file, raw_dir=raw_dir, spec_dir=spec_dir)
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in item.id)
    thumb_out = tmp_dir / f"st_thumb_{safe_id}.jpg"
    if item.kind == "video" or src.suffix.lower() in {".mp4", ".mov", ".m4v"}:
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-loglevel", "error",
                "-ss", "1.5", "-i", str(src), "-frames:v", "1",
                "-vf", "scale=360:202:force_original_aspect_ratio=increase,crop=360:202,format=yuvj420p",
                "-q:v", "5", str(thumb_out),
            ],
            check=True,
        )
        clip_out = tmp_dir / f"st_clip_{safe_id}.mp4"
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-loglevel", "error",
                "-i", str(src), "-t", "5.0", "-dn",
                "-vf", "scale=512:288:force_original_aspect_ratio=decrease,pad=512:288:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                "-an", "-movflags", "+faststart",
                str(clip_out),
            ],
            check=True,
        )
        return item.id, "video", _b64(thumb_out), _b64(clip_out)

    subprocess.run(
        [
            ffmpeg_bin, "-y", "-loglevel", "error",
            "-i", str(src), "-frames:v", "1",
            "-vf", "scale=360:202:force_original_aspect_ratio=increase,crop=360:202,format=yuvj420p",
            "-q:v", "5", str(thumb_out),
        ],
        check=True,
    )
    full_out = tmp_dir / f"st_full_{safe_id}.jpg"
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-loglevel", "error",
            "-i", str(src), "-frames:v", "1",
            "-vf", "scale='min(960,iw)':-2,format=yuvj420p",
            "-q:v", "4", str(full_out),
        ],
        check=True,
    )
    return item.id, "image", _b64(thumb_out), _b64(full_out)


_COCKPIT_HTML_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>AGVS Director Cockpit</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
</head>
<body class="bg-[var(--background)] text-[var(--foreground)] antialiased p-3 sm:p-5 m-0">
  <div class="max-w-6xl mx-auto space-y-4 pb-10">

    <!-- Top Cockpit Bar -->
    <div class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-3">
      <div class="flex flex-wrap items-start justify-between gap-4">
        <div class="space-y-1 min-w-0">
          <div class="flex items-center gap-2 text-xs font-mono uppercase tracking-wider text-[var(--muted-foreground)]">
            <span>AGVS Multimedia Director Cockpit</span>
            <span>•</span>
            <span id="hdrProject"></span>
          </div>
          <h1 id="hdrTitle" class="text-lg sm:text-xl font-semibold tracking-tight"></h1>
          <p id="hdrSubtitle" class="text-xs text-[var(--muted-foreground)]"></p>
        </div>

        <div class="flex flex-wrap items-center gap-3 shrink-0">
          <div class="bg-[var(--background)] border border-[var(--border)] rounded-lg px-3.5 py-2 flex items-center gap-4">
            <div>
              <div class="text-xs text-[var(--muted-foreground)]">Projected Runtime</div>
              <div id="totalRuntime" class="text-xl font-bold font-mono tabular-nums text-[var(--primary)]">—</div>
            </div>
            <div class="border-l border-[var(--border)] pl-3 text-xs font-mono space-y-0.5">
              <div><span id="keptCount" class="font-semibold">0</span>/<span id="allCount">0</span> scenes</div>
              <div><span id="musicCount" class="font-semibold">0</span> songs • <span id="stillCount" class="font-semibold">0</span> stills</div>
            </div>
          </div>
          <button onclick="copyRecipe()" class="px-3.5 py-2.5 rounded-lg text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)] hover:opacity-90 transition">
            Copy Unified Recipe for Chat
          </button>
        </div>
      </div>

      <!-- Complete Stage 1 + Stage 2 Production & Publishing Control Deck (Replaces All Sequential Q&A Dialogs) -->
      <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5 pt-3 border-t border-[var(--card-border)] text-xs">
        <label class="space-y-1">
          <span class="text-[var(--muted-foreground)] font-medium block">1. Primary VO Language</span>
          <select id="selLang" onchange="updateSettings('lang')" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
            <option value="en">English (Imperial mi/ft/mph)</option>
            <option value="ru">Russian (Metric km/m/kmh)</option>
            <option value="none">No Voice-Over (Music + Ambience)</option>
          </select>
        </label>
        <label class="space-y-1">
          <span class="text-[var(--muted-foreground)] font-medium block">2. Edition Mode (YT + Flickr)</span>
          <select id="selPub" onchange="updateSettings('pub')" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
            <option value="option_a">Option A: 4K YT EN + 1080p Flickr RU</option>
            <option value="en_only">English Only: 4K YT EN (Skip Flickr)</option>
            <option value="option_b">Option B: Dual 4K YT EN+RU (Skip Flickr)</option>
            <option value="lab_exercise">Lab Exercise: Unlisted Gear Lab Playlist</option>
          </select>
        </label>
        <label class="space-y-1">
          <span class="text-[var(--muted-foreground)] font-medium block">3. YouTube Public Flip Policy</span>
          <select id="selYtPolicy" onchange="updateSettings('yt_policy')" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
            <option value="enqueue_fifo">Auto-Flip Public in 84h Daytime Queue</option>
            <option value="suspend_reserve">Suspend in Dry-Spell Reserve Vault</option>
            <option value="keep_unlisted">Keep Permanently Unlisted (No Public Flip)</option>
            <option value="keep_private">Keep Private</option>
          </select>
        </label>
        <label class="space-y-1" id="wrapYtPrio">
          <span class="text-[var(--muted-foreground)] font-medium block">4. YouTube Queue Priority</span>
          <select id="selYtPrio" onchange="updateSettings('yt_prio')" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
            <option value="normal">Normal Priority (Standard FIFO)</option>
            <option value="high_front">High Priority — Jump to Front!</option>
            <option value="high">High Priority (Ahead of Normal/Low)</option>
            <option value="low">Low Priority (Backlog Lane)</option>
          </select>
        </label>
        <label class="space-y-1" id="wrapFlickr">
          <span class="text-[var(--muted-foreground)] font-medium block">5. Flickr Viewing Privacy</span>
          <select id="selFlickr" onchange="updateSettings('flickr')" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
            <option value="public">Public on Flickr</option>
            <option value="friends_family">Friends &amp; Family Only</option>
            <option value="family">Family Only</option>
            <option value="private">Private (Only Me)</option>
            <option value="skip">Skip Flickr Upload</option>
          </select>
        </label>
        <label class="space-y-1">
          <span class="text-[var(--muted-foreground)] font-medium block">6. Telemetry HUD Mode</span>
          <select id="selHud" onchange="updateSettings('hud')" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
            <option value="auto">Auto (&gt;2 mph + ClimbPro / Xert Graph)</option>
            <option value="always_on">Always ON</option>
            <option value="off">OFF (Clean Cinema Screen)</option>
          </select>
        </label>
        <label class="space-y-1">
          <span class="text-[var(--muted-foreground)] font-medium block">7. Archival &amp; AI Treatment</span>
          <select id="selArchival" onchange="updateSettings('archival')" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
            <option value="memory_dissolve">Doc + B&amp;W -&gt; Color Memory Dissolve</option>
            <option value="living_parallax">2.5D Living Parallax on Scans</option>
            <option value="pure_stills">Pure Stills Only (No AI Dissolve)</option>
          </select>
        </label>
        <label class="space-y-1">
          <span class="text-[var(--muted-foreground)] font-medium block">8. Build &amp; Publish Execution</span>
          <select id="selFlow" onchange="updateSettings('flow')" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
            <option value="pause_for_filmcraft_review">Pause at FilmCraft Review Before Render</option>
            <option value="autopilot_end_to_end">Autopilot: Build -&gt; QA -&gt; Render -&gt; Publish</option>
          </select>
        </label>
      </div>

      <!-- Filter Tabs + 1-Click Master Cut Presets -->
      <div class="flex flex-wrap items-center justify-between gap-3 pt-2.5 border-t border-[var(--card-border)]">
        <div class="flex items-center gap-1.5 overflow-x-auto">
          <button onclick="setTab('all')" id="tab-all" class="px-3 py-1 rounded-md text-xs font-semibold border border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)]">All Sections</button>
          <button onclick="setTab('music')" id="tab-music" class="px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]">Music</button>
          <button onclick="setTab('stills')" id="tab-stills" class="px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]">Stills &amp; Illustrations</button>
          <button onclick="setTab('scenes')" id="tab-scenes" class="px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]">Scene Matrix</button>
        </div>

        <div class="flex flex-wrap items-center gap-1.5">
          <span class="text-xs text-[var(--muted-foreground)] mr-1">Scene Cut Preset:</span>
          <button onclick="applyPreset('short')" id="btn-short" class="px-2.5 py-1 rounded-md text-xs font-medium border border-[var(--border)]">
            ⚡ Short YT (<span id="sum-short" class="font-mono"></span>)
          </button>
          <button onclick="applyPreset('medium')" id="btn-medium" class="px-2.5 py-1 rounded-md text-xs font-medium border border-[var(--border)]">
            ⭐ Medium (<span id="sum-medium" class="font-mono"></span>)
          </button>
          <button onclick="applyPreset('full')" id="btn-full" class="px-2.5 py-1 rounded-md text-xs font-medium border border-[var(--border)]">
            🎬 Full Doc (<span id="sum-full" class="font-mono"></span>)
          </button>
        </div>
      </div>
    </div>

    <!-- SECTION 1: MUSIC CANDIDATES -->
    <div id="sec-music" class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-sm font-semibold">1. Music Candidates — Click ▶ to Play Hook &amp; Click Bar to Scrub</h2>
          <p class="text-xs text-[var(--muted-foreground)]">Instant stereo preview. Check one or more tracks for the movie score.</p>
        </div>
        <button onclick="stopAllAudio()" id="stopAudioBtn" class="hidden px-2.5 py-1 rounded-md text-xs font-medium border border-[var(--border)] text-[var(--error)]">⏹ Stop Audio</button>
      </div>
      <audio id="globalAudio" class="hidden"></audio>
      <div id="musicGrid" class="grid grid-cols-1 md:grid-cols-2 gap-2.5"></div>
    </div>

    <!-- SECTION 2: STILLS, ILLUSTRATIONS & FLASHBACKS -->
    <div id="sec-stills" class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-3">
      <div>
        <h2 class="text-sm font-semibold">2. Stills, AI Illustrations &amp; Archival Flashbacks — Click Any Card to Inspect / Play</h2>
        <p class="text-xs text-[var(--muted-foreground)]">Inspect curated photos, flashbacks, and Warm Vintage illustrations (uncheck any card you want excluded or regenerated).</p>
      </div>
      <div id="stillsGrid" class="grid grid-cols-2 sm:grid-cols-4 gap-3"></div>
    </div>

    <!-- SECTION 3: 3-TIER SCENE MATRIX -->
    <div id="sec-scenes" class="bg-[var(--card)] border border-[var(--border)] rounded-xl overflow-hidden">
      <div class="p-4 border-b border-[var(--card-border)] flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-sm font-semibold">3. Complete 3-Tier Scene &amp; Thought-Line Matrix (Click Any Thumbnail ▶ to Watch &amp; Hear Clip)</h2>
          <p class="text-xs text-[var(--muted-foreground)]">Check/uncheck any row or click any Short / Medium / Full box to mix custom scene lengths.</p>
        </div>
        <span id="activeModeTag" class="text-xs font-mono text-[var(--muted-foreground)]"></span>
      </div>

      <div class="overflow-x-auto">
        <table class="w-full text-left border-collapse text-xs">
          <thead>
            <tr class="border-b border-[var(--border)] bg-[var(--sidebar)] text-[var(--muted-foreground)] uppercase tracking-wider">
              <th class="py-2.5 px-2.5 w-12 text-center">Keep</th>
              <th class="py-2.5 px-2 w-32">Clip Preview</th>
              <th class="py-2.5 px-2.5 min-w-[210px]">Thought Line &amp; Source</th>
              <th class="py-2.5 px-2 min-w-[150px]">⚡ Short (YT Perf)</th>
              <th class="py-2.5 px-2 min-w-[165px]">⭐ Medium (Compromise)</th>
              <th class="py-2.5 px-2 min-w-[165px]">🎬 Full Set (Doc)</th>
              <th class="py-2.5 px-2.5 w-16 text-right">Active</th>
            </tr>
          </thead>
          <tbody id="sceneRows" class="divide-y divide-[var(--card-border)]"></tbody>
          <tfoot>
            <tr class="border-t-2 border-[var(--border)] bg-[var(--sidebar)] font-semibold text-xs">
              <td class="py-3 px-2.5 text-center font-mono" id="footKept">—</td>
              <td class="py-3 px-2 font-mono">TOTAL</td>
              <td class="py-3 px-2.5">Projected Movie Runtime (incl. Bookends &amp; Swells)</td>
              <td class="py-3 px-2 font-mono tabular-nums" id="footShort">—</td>
              <td class="py-3 px-2 font-mono tabular-nums" id="footMed">—</td>
              <td class="py-3 px-2 font-mono tabular-nums" id="footFull">—</td>
              <td class="py-3 px-2.5 text-right font-mono tabular-nums text-sm text-[var(--primary)]" id="footActive">—</td>
            </tr>
          </tfoot>
        </table>
      </div>
    </div>

    <!-- UNIFIED RECIPE -->
    <div class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-2">
      <div class="flex items-center justify-between">
        <span class="text-xs font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">Unified Director Recipe (Paste into Chat When Ready)</span>
        <span id="copyToast" class="text-xs font-semibold text-[var(--success)] hidden">Copied to clipboard!</span>
      </div>
      <pre id="recipePreview" class="text-xs font-mono text-[var(--code-foreground)] bg-[var(--background)] border border-[var(--border)] rounded-lg p-3 overflow-x-auto whitespace-pre-wrap"></pre>
    </div>
  </div>

  <!-- QUICK-LOOK MODAL -->
  <div id="previewModal" onclick="if(event.target===this)closeModal()" class="fixed inset-0 z-50 hidden bg-black/75 flex items-center justify-center p-3 sm:p-6">
    <div class="bg-[var(--card)] border border-[var(--border)] rounded-xl max-w-2xl w-full overflow-hidden shadow-2xl">
      <div class="flex items-center justify-between px-4 py-2.5 border-b border-[var(--card-border)]">
        <div class="min-w-0 pr-3">
          <div id="modalBadge" class="text-xs font-mono text-[var(--primary)] font-semibold"></div>
          <div id="modalTitle" class="text-sm font-semibold truncate"></div>
        </div>
        <div class="flex items-center gap-2 shrink-0">
          <button onclick="stepModal(-1)" class="px-2.5 py-1 rounded border border-[var(--border)] text-xs font-mono hover:border-[var(--primary)]">◀ Prev</button>
          <button onclick="stepModal(1)" class="px-2.5 py-1 rounded border border-[var(--border)] text-xs font-mono hover:border-[var(--primary)]">Next ▶</button>
          <button onclick="closeModal()" class="px-2.5 py-1 rounded border border-[var(--border)] text-xs font-semibold hover:border-[var(--error)]">✕ Close</button>
        </div>
      </div>
      <div class="bg-black flex items-center justify-center min-h-[240px] max-h-[62vh]">
        <video id="modalVideo" controls playsinline class="hidden w-full max-h-[62vh]"></video>
        <img id="modalImage" alt="Preview" class="hidden w-full max-h-[62vh] object-contain" />
      </div>
      <div class="px-4 py-3 flex flex-wrap items-center justify-between gap-3 bg-[var(--card)] border-t border-[var(--card-border)]">
        <div id="modalSubtitle" class="text-xs text-[var(--muted-foreground)] flex-1 min-w-[180px]"></div>
        <label class="flex items-center gap-2 text-xs font-semibold cursor-pointer select-none">
          <input id="modalKeepCheck" type="checkbox" onchange="toggleFromModal()" class="w-4 h-4 accent-[var(--primary)]" />
          <span id="modalKeepLabel">Keep</span>
        </label>
      </div>
    </div>
  </div>

  <script>
    const SPEC = /*__SPEC_JSON__*/ {};
    const MEDIA_PACK = /*__MEDIA_PACK__*/ { thumbs: {}, clips: {}, music: {}, stills: {} };

    const MUSIC_CANDIDATES = SPEC.music_candidates || [];
    const STILL_ITEMS = SPEC.stills || [];
    const SCENES = SPEC.scenes || [];
    const settings = Object.assign({
      primary_language: "en",
      publishing_mode: "option_a",
      youtube_public_policy: "enqueue_fifo",
      youtube_queue_priority: "normal",
      flickr_privacy: "public",
      hud_mode: "auto",
      archival_treatment: "memory_dissolve",
      execution_flow: "pause_for_filmcraft_review"
    }, SPEC.settings || {});

    document.getElementById("hdrProject").textContent = SPEC.project_name || "";
    document.getElementById("hdrTitle").textContent = SPEC.title || SPEC.project_name || "";
    document.getElementById("hdrSubtitle").textContent = SPEC.controlling_idea
      ? `Controlling Idea: ${SPEC.controlling_idea}`
      : (SPEC.subtitle || "");
    document.getElementById("selLang").value = settings.primary_language;
    document.getElementById("selPub").value = settings.publishing_mode;
    document.getElementById("selYtPolicy").value = settings.youtube_public_policy;
    document.getElementById("selYtPrio").value = settings.youtube_queue_priority;
    document.getElementById("selFlickr").value = settings.flickr_privacy;
    document.getElementById("selHud").value = settings.hud_mode;
    document.getElementById("selArchival").value = settings.archival_treatment;
    document.getElementById("selFlow").value = settings.execution_flow;
    document.getElementById("tab-music").textContent = `Music (${MUSIC_CANDIDATES.length})`;
    document.getElementById("tab-stills").textContent = `Stills & Illustrations (${STILL_ITEMS.length})`;
    document.getElementById("tab-scenes").textContent = `Scene Matrix (${SCENES.length})`;

    const sceneState = SCENES.map(sc => {
      const dt = sc.default_tier || "medium";
      return { enabled: (sc[dt] && sc[dt].s > 0), tier: dt };
    });
    let currentPresetName = "Medium · Recommended";
    let playingMusicId = null;
    let modalContext = null;

    function fmtTime(sec) {
      if (sec <= 0) return "0s";
      const m = Math.floor(sec / 60);
      const s = sec % 60;
      return m > 0 ? `${m}m ${String(s).padStart(2, "0")}s` : `${s}s`;
    }

    function syncControlDependencies(changedField) {
      const pub = document.getElementById("selPub").value;
      const flickrEl = document.getElementById("selFlickr");
      const ytPolEl = document.getElementById("selYtPolicy");
      const ytPrioEl = document.getElementById("selYtPrio");

      if (changedField === "pub") {
        if (pub === "en_only" || pub === "option_b" || pub === "lab_exercise") {
          flickrEl.value = "skip";
        } else if (pub === "option_a" && flickrEl.value === "skip") {
          flickrEl.value = "public";
        }
        if (pub === "lab_exercise") {
          ytPolEl.value = "keep_unlisted";
        }
      }
      const noFlickr = (pub === "en_only" || pub === "option_b" || pub === "lab_exercise");
      flickrEl.disabled = noFlickr;
      document.getElementById("wrapFlickr").classList.toggle("opacity-55", noFlickr);

      const pol = ytPolEl.value;
      const noQueue = (pol === "keep_unlisted" || pol === "keep_private");
      ytPrioEl.disabled = noQueue;
      document.getElementById("wrapYtPrio").classList.toggle("opacity-55", noQueue);
    }

    function updateSettings(changedField) {
      syncControlDependencies(changedField || "");
      settings.primary_language = document.getElementById("selLang").value;
      settings.publishing_mode = document.getElementById("selPub").value;
      settings.youtube_public_policy = document.getElementById("selYtPolicy").value;
      settings.youtube_queue_priority = document.getElementById("selYtPrio").value;
      settings.flickr_privacy = document.getElementById("selFlickr").value;
      settings.hud_mode = document.getElementById("selHud").value;
      settings.archival_treatment = document.getElementById("selArchival").value;
      settings.execution_flow = document.getElementById("selFlow").value;
      updateSummaryAndRecipe();
    }

    function setTab(tab) {
      ["all", "music", "stills", "scenes"].forEach(t => {
        const btn = document.getElementById("tab-" + t);
        btn.className = t === tab
          ? "px-3 py-1 rounded-md text-xs font-semibold border border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)]"
          : "px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]";
      });
      document.getElementById("sec-music").classList.toggle("hidden", (tab !== "all" && tab !== "music") || MUSIC_CANDIDATES.length === 0);
      document.getElementById("sec-stills").classList.toggle("hidden", (tab !== "all" && tab !== "stills") || STILL_ITEMS.length === 0);
      document.getElementById("sec-scenes").classList.toggle("hidden", tab !== "all" && tab !== "scenes");
    }

    const audioEl = document.getElementById("globalAudio");
    audioEl.addEventListener("timeupdate", () => {
      if (!playingMusicId || !audioEl.duration) return;
      const bar = document.getElementById("prog-" + playingMusicId);
      const lbl = document.getElementById("time-" + playingMusicId);
      if (bar) bar.style.width = `${(audioEl.currentTime / audioEl.duration) * 100}%`;
      if (lbl) lbl.textContent = `${Math.floor(audioEl.currentTime)}s / ${Math.floor(audioEl.duration)}s`;
    });
    audioEl.addEventListener("ended", () => stopAllAudio());

    function stopAllAudio() {
      audioEl.pause();
      playingMusicId = null;
      document.getElementById("stopAudioBtn").classList.add("hidden");
      renderMusic();
    }

    function togglePlayMusic(id) {
      const vid = document.getElementById("modalVideo");
      if (vid && !vid.paused) vid.pause();
      if (playingMusicId === id) { stopAllAudio(); return; }
      const b64 = MEDIA_PACK.music[id];
      if (!b64) return;
      playingMusicId = id;
      audioEl.src = "data:audio/mp4;base64," + b64;
      audioEl.play().catch(() => {});
      document.getElementById("stopAudioBtn").classList.remove("hidden");
      renderMusic();
    }

    function scrubMusic(e, id) {
      if (playingMusicId !== id || !audioEl.duration) { togglePlayMusic(id); return; }
      const rect = e.currentTarget.getBoundingClientRect();
      audioEl.currentTime = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)) * audioEl.duration;
    }

    function toggleSelectMusic(idx) {
      MUSIC_CANDIDATES[idx].selected = !MUSIC_CANDIDATES[idx].selected;
      renderMusic();
      updateSummaryAndRecipe();
    }

    function renderMusic() {
      const sec = document.getElementById("sec-music");
      if (MUSIC_CANDIDATES.length === 0) { sec.classList.add("hidden"); return; }
      const grid = document.getElementById("musicGrid");
      grid.innerHTML = "";
      MUSIC_CANDIDATES.forEach((m, idx) => {
        const isPlaying = playingMusicId === m.id;
        const card = document.createElement("div");
        card.className = `rounded-lg border p-3 flex flex-col gap-2 transition ${
          isPlaying ? "border-[var(--primary)] ring-1 ring-[var(--primary)] bg-[var(--background)]"
            : m.selected ? "border-[var(--border)] bg-[var(--background)]" : "border-[var(--card-border)] opacity-70"
        }`;
        card.innerHTML = `
          <div class="flex items-start justify-between gap-2.5">
            <button onclick="togglePlayMusic('${m.id}')" class="w-9 h-9 rounded-full shrink-0 flex items-center justify-center font-bold text-xs ${
              isPlaying ? "bg-[var(--primary)] text-[var(--primary-foreground)]" : "border border-[var(--border)] bg-[var(--card)] hover:border-[var(--primary)]"
            }">${isPlaying ? "⏸" : "▶"}</button>
            <div class="min-w-0 flex-1 cursor-pointer" onclick="togglePlayMusic('${m.id}')">
              <div class="text-xs font-semibold truncate">${m.title}</div>
              <div class="text-xs text-[var(--muted-foreground)] truncate">${m.artist || m.file}</div>
              <div class="text-xs font-mono text-[var(--muted-foreground)] mt-0.5">${m.meta || ""}</div>
            </div>
            <label class="flex items-center gap-1.5 text-xs font-medium cursor-pointer shrink-0 pt-0.5">
              <input type="checkbox" ${m.selected ? "checked" : ""} onchange="toggleSelectMusic(${idx})" class="w-4 h-4 accent-[var(--primary)]" />
              <span>Use</span>
            </label>
          </div>
          <div onclick="scrubMusic(event, '${m.id}')" class="w-full h-2 rounded-full bg-[var(--card)] border border-[var(--card-border)] overflow-hidden cursor-pointer">
            <div id="prog-${m.id}" class="h-full bg-[var(--primary)] transition-all" style="width:${isPlaying ? "5%" : "0%"}"></div>
          </div>
          <div class="flex justify-between text-xs font-mono text-[var(--muted-foreground)]">
            <span>${isPlaying ? "Playing preview..." : "Click ▶ to audition"}</span>
            <span id="time-${m.id}">${Math.round(m.hook_dur_s || 18)}s clip</span>
          </div>
        `;
        grid.appendChild(card);
      });
    }

    function toggleSelectStill(idx, ev) {
      if (ev) ev.stopPropagation();
      STILL_ITEMS[idx].selected = !STILL_ITEMS[idx].selected;
      renderStills();
      updateSummaryAndRecipe();
    }

    function renderStills() {
      const sec = document.getElementById("sec-stills");
      if (STILL_ITEMS.length === 0) { sec.classList.add("hidden"); return; }
      const grid = document.getElementById("stillsGrid");
      grid.innerHTML = "";
      STILL_ITEMS.forEach((st, idx) => {
        const thumbB64 = MEDIA_PACK.thumbs[st.id] || MEDIA_PACK.stills[st.id] || "";
        const card = document.createElement("div");
        card.className = `rounded-lg border overflow-hidden flex flex-col transition cursor-pointer ${
          st.selected ? "border-[var(--border)] bg-[var(--background)]" : "border-[var(--card-border)] opacity-55"
        }`;
        card.onclick = () => openModal("stills", idx);
        card.innerHTML = `
          <div class="relative aspect-video bg-black overflow-hidden group">
            ${thumbB64 ? `<img src="data:image/jpeg;base64,${thumbB64}" alt="${st.title}" class="w-full h-full object-cover group-hover:scale-105 transition duration-200" />` : ""}
            <span class="absolute bottom-1.5 right-1.5 px-1.5 py-0.5 rounded bg-black/75 text-white text-xs font-mono">
              ${st.kind === "video" ? "▶ Video" : "🔍 Zoom"}
            </span>
          </div>
          <div class="p-2.5 flex-1 flex flex-col justify-between gap-1.5">
            <div class="text-xs font-semibold leading-snug">${st.title}</div>
            <label onclick="event.stopPropagation()" class="flex items-center gap-1.5 text-xs text-[var(--muted-foreground)] cursor-pointer">
              <input type="checkbox" ${st.selected ? "checked" : ""} onchange="toggleSelectStill(${idx}, event)" class="w-3.5 h-3.5 accent-[var(--primary)]" />
              <span>${st.selected ? "Included" : "Excluded"}</span>
            </label>
          </div>
        `;
        grid.appendChild(card);
      });
    }

    function openModal(group, index) {
      stopAllAudio();
      modalContext = { group, index };
      const vid = document.getElementById("modalVideo");
      const img = document.getElementById("modalImage");
      vid.pause();
      vid.removeAttribute("src");
      vid.classList.add("hidden");
      img.classList.add("hidden");

      if (group === "scenes") {
        const sc = SCENES[index];
        const st = sceneState[index];
        document.getElementById("modalBadge").textContent = `${sc.id} • ${sc.refs || ""}`;
        document.getElementById("modalTitle").textContent = sc.title;
        document.getElementById("modalSubtitle").textContent = `Active (${st.tier}): ${sc[st.tier].desc}`;
        document.getElementById("modalKeepCheck").checked = st.enabled && sc[st.tier].s > 0;
        document.getElementById("modalKeepLabel").textContent = "Keep Scene in Timeline";
        if (MEDIA_PACK.clips[sc.id]) {
          vid.src = "data:video/mp4;base64," + MEDIA_PACK.clips[sc.id];
          vid.classList.remove("hidden");
          vid.play().catch(() => {});
        } else if (MEDIA_PACK.thumbs[sc.id]) {
          img.src = "data:image/jpeg;base64," + MEDIA_PACK.thumbs[sc.id];
          img.classList.remove("hidden");
        }
      } else {
        const item = STILL_ITEMS[index];
        document.getElementById("modalBadge").textContent = item.kind === "video" ? "Archival Video" : "Still / Illustration";
        document.getElementById("modalTitle").textContent = item.title;
        document.getElementById("modalSubtitle").textContent = item.caption || item.file;
        document.getElementById("modalKeepCheck").checked = item.selected;
        document.getElementById("modalKeepLabel").textContent = "Include in Movie";
        if (item.kind === "video" && MEDIA_PACK.clips[item.id]) {
          vid.src = "data:video/mp4;base64," + MEDIA_PACK.clips[item.id];
          vid.classList.remove("hidden");
          vid.play().catch(() => {});
        } else if (MEDIA_PACK.stills[item.id]) {
          img.src = "data:image/jpeg;base64," + MEDIA_PACK.stills[item.id];
          img.classList.remove("hidden");
        }
      }
      document.getElementById("previewModal").classList.remove("hidden");
    }

    function stepModal(delta) {
      if (!modalContext) return;
      const len = modalContext.group === "scenes" ? SCENES.length : STILL_ITEMS.length;
      openModal(modalContext.group, (modalContext.index + delta + len) % len);
    }

    function toggleFromModal() {
      if (!modalContext) return;
      if (modalContext.group === "scenes") toggleRow(modalContext.index);
      else {
        STILL_ITEMS[modalContext.index].selected = document.getElementById("modalKeepCheck").checked;
        renderStills();
        updateSummaryAndRecipe();
      }
    }

    function closeModal() {
      const vid = document.getElementById("modalVideo");
      vid.pause();
      vid.removeAttribute("src");
      document.getElementById("previewModal").classList.add("hidden");
      modalContext = null;
    }

    window.addEventListener("keydown", (e) => {
      if (!modalContext) return;
      if (e.key === "Escape") closeModal();
      if (e.key === "ArrowRight") stepModal(1);
      if (e.key === "ArrowLeft") stepModal(-1);
    });

    function tierSum(k) { return SCENES.reduce((a, sc) => a + (sc[k] ? sc[k].s : 0), 0); }

    function applyPreset(k) {
      SCENES.forEach((sc, i) => {
        sceneState[i].tier = k;
        sceneState[i].enabled = sc[k].s > 0;
      });
      currentPresetName = k === "short" ? "Short · YT Performance" : k === "medium" ? "Medium · Recommended" : "Full Set · Documentary";
      renderScenes();
      updateSummaryAndRecipe();
    }

    function toggleRow(i) {
      const sc = SCENES[i];
      sceneState[i].enabled = !sceneState[i].enabled;
      if (sceneState[i].enabled && sc[sceneState[i].tier].s === 0) {
        if (sc.medium.s > 0) sceneState[i].tier = "medium";
        else if (sc.full.s > 0) sceneState[i].tier = "full";
        else if (sc.short.s > 0) sceneState[i].tier = "short";
      }
      currentPresetName = "Custom Mix";
      renderScenes();
      updateSummaryAndRecipe();
    }

    function pickCellTier(i, k) {
      sceneState[i].tier = k;
      sceneState[i].enabled = SCENES[i][k].s > 0;
      currentPresetName = "Custom Mix";
      renderScenes();
      updateSummaryAndRecipe();
    }

    function renderScenes() {
      const tbody = document.getElementById("sceneRows");
      tbody.innerHTML = "";
      SCENES.forEach((sc, idx) => {
        const st = sceneState[idx];
        const rowSec = st.enabled ? sc[st.tier].s : 0;
        const thumbB64 = MEDIA_PACK.thumbs[sc.id] || "";
        const hasClip = Boolean(MEDIA_PACK.clips[sc.id]);
        const tr = document.createElement("tr");
        tr.className = st.enabled && rowSec > 0 ? "transition" : "opacity-55 transition";

        const cellHtml = (tKey) => {
          const opt = sc[tKey];
          const isSel = st.enabled && st.tier === tKey && opt.s > 0;
          const isDropSel = (!st.enabled || rowSec === 0) && st.tier === tKey && opt.s === 0;
          const cls = isSel
            ? "border-[var(--primary)] ring-1 ring-[var(--primary)] bg-[var(--background)]"
            : isDropSel ? "border-[var(--border)] bg-[var(--background)]" : "border-transparent hover:border-[var(--border)]";
          const lbl = opt.s === 0
            ? `<span class="font-mono text-[var(--muted-foreground)]">❌ 0s</span>`
            : `<span class="font-mono font-semibold ${isSel ? "text-[var(--primary)]" : ""}">${isSel ? "✅ " : ""}${opt.s}s</span>`;
          return `
            <td class="py-2 px-1.5 align-top">
              <button onclick="pickCellTier(${idx}, '${tKey}')" class="w-full text-left p-2 rounded-lg border ${cls} transition space-y-0.5">
                <div>${lbl}</div>
                <div class="text-xs text-[var(--muted-foreground)] leading-snug">${opt.desc}</div>
              </button>
            </td>
          `;
        };

        tr.innerHTML = `
          <td class="py-2.5 px-2.5 text-center align-top pt-5">
            <input type="checkbox" ${st.enabled && rowSec > 0 ? "checked" : ""}
              ${sc.short.s === 0 && sc.medium.s === 0 && sc.full.s === 0 ? "disabled" : ""}
              onchange="toggleRow(${idx})" class="w-4 h-4 accent-[var(--primary)] cursor-pointer" />
          </td>
          <td class="py-2 px-2 align-top">
            ${thumbB64 ? `
            <button onclick="openModal('scenes', ${idx})" class="relative w-28 aspect-video rounded-md overflow-hidden border border-[var(--border)] bg-black group block">
              <img src="data:image/jpeg;base64,${thumbB64}" alt="${sc.id}" class="w-full h-full object-cover group-hover:scale-105 transition" />
              <span class="absolute inset-0 flex items-center justify-center bg-black/30 group-hover:bg-black/15 transition">
                <span class="px-1.5 py-0.5 rounded bg-black/75 text-white font-mono text-xs">${hasClip ? "▶ Play" : "🔍 View"}</span>
              </span>
            </button>` : `<span class="text-xs font-mono text-[var(--muted-foreground)] pl-2">—</span>`}
          </td>
          <td class="py-2.5 px-2.5 align-top pt-3">
            <div class="font-mono text-xs font-bold text-[var(--primary)]">${sc.id}</div>
            <div class="font-medium leading-snug">${sc.title}</div>
            <div class="text-xs font-mono text-[var(--muted-foreground)] mt-0.5">${sc.refs || ""}</div>
          </td>
          ${cellHtml("short")}
          ${cellHtml("medium")}
          ${cellHtml("full")}
          <td class="py-2.5 px-2.5 text-right font-mono tabular-nums font-semibold align-top pt-5">
            ${rowSec > 0 ? rowSec + "s" : "—"}
          </td>
        `;
        tbody.appendChild(tr);
      });
    }

    function updateSummaryAndRecipe() {
      const sShort = tierSum("short"), sMed = tierSum("medium"), sFull = tierSum("full");
      document.getElementById("sum-short").textContent = fmtTime(sShort);
      document.getElementById("sum-medium").textContent = fmtTime(sMed);
      document.getElementById("sum-full").textContent = fmtTime(sFull);
      document.getElementById("footShort").textContent = fmtTime(sShort);
      document.getElementById("footMed").textContent = fmtTime(sMed);
      document.getElementById("footFull").textContent = fmtTime(sFull);

      let activeSec = 0, keptScenes = 0;
      SCENES.forEach((sc, i) => {
        const sec = sceneState[i].enabled ? sc[sceneState[i].tier].s : 0;
        if (sec > 0) keptScenes++;
        activeSec += sec;
      });

      const keptMusic = MUSIC_CANDIDATES.filter(m => m.selected);
      const keptStills = STILL_ITEMS.filter(s => s.selected);
      const skippedStills = STILL_ITEMS.filter(s => !s.selected);

      document.getElementById("totalRuntime").textContent = fmtTime(activeSec);
      document.getElementById("footActive").textContent = fmtTime(activeSec);
      document.getElementById("keptCount").textContent = keptScenes;
      document.getElementById("allCount").textContent = SCENES.length;
      document.getElementById("footKept").textContent = `${keptScenes}/${SCENES.length}`;
      document.getElementById("musicCount").textContent = keptMusic.length;
      document.getElementById("stillCount").textContent = keptStills.length;
      document.getElementById("activeModeTag").textContent = `Mode: ${currentPresetName}`;

      ["short", "medium", "full"].forEach(k => {
        const b = document.getElementById("btn-" + k);
        const matches = SCENES.length > 0 && SCENES.every((sc, i) => {
          const wantOn = sc[k].s > 0;
          return sceneState[i].enabled === wantOn && (!wantOn || sceneState[i].tier === k);
        });
        b.className = matches
          ? "px-2.5 py-1 rounded-md text-xs font-semibold border border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)]"
          : "px-2.5 py-1 rounded-md text-xs font-medium border border-[var(--border)] hover:border-[var(--primary)]";
      });

      const keptTokens = SCENES.map((sc, i) => {
        const sec = sceneState[i].enabled ? sc[sceneState[i].tier].s : 0;
        return sec > 0 ? `${sc.id}:${sceneState[i].tier}(${sec}s)` : null;
      }).filter(Boolean);
      const droppedTokens = SCENES.filter((sc, i) => !(sceneState[i].enabled && sc[sceneState[i].tier].s > 0)).map(sc => sc.id);

      document.getElementById("recipePreview").textContent =
        `project: "${SPEC.project_name}"\n` +
        `settings: { lang: "${settings.primary_language}", pub: "${settings.publishing_mode}", yt_public: "${settings.youtube_public_policy}", yt_priority: "${settings.youtube_queue_priority}", flickr: "${settings.flickr_privacy}", hud: "${settings.hud_mode}", archival: "${settings.archival_treatment}", flow: "${settings.execution_flow}" }\n` +
        `cut_tier: "${currentPresetName}"  # Projected Runtime: ${fmtTime(activeSec)} (${activeSec}s)\n` +
        `selected_music (${keptMusic.length}): ${keptMusic.map(m => m.file).join(" | ") || "none"}\n` +
        `selected_stills (${keptStills.length}/${STILL_ITEMS.length}): ${keptStills.map(s => s.id).join(", ") || "none"}` +
        (skippedStills.length ? `  [excluded: ${skippedStills.map(s => s.id).join(", ")}]` : "") + `\n` +
        `kept_scenes (${keptTokens.length}): ${keptTokens.join(", ")}\n` +
        `dropped_scenes (${droppedTokens.length}): ${droppedTokens.join(", ") || "none"}`;
    }

    function copyRecipe() {
      navigator.clipboard.writeText(document.getElementById("recipePreview").textContent).then(() => {
        const t = document.getElementById("copyToast");
        t.classList.remove("hidden");
        setTimeout(() => t.classList.add("hidden"), 2500);
      });
    }

    syncControlDependencies("");
    renderMusic();
    renderStills();
    renderScenes();
    updateSummaryAndRecipe();
  </script>
</body>
</html>
"""


def build_director_cockpit_html(
    spec_or_path: CockpitSpec | Path | str,
    html_out: Path | str,
    *,
    max_workers: int = 8,
) -> dict[str, Any]:
    """
    Generates a self-contained Side-Panel Multimedia Cockpit HTML file from a `CockpitSpec`
    or `cockpit_spec.json` path without passing any base64 payloads through LLM context.
    """
    ffmpeg_bin = find_binary("ffmpeg", required=True)
    assert ffmpeg_bin is not None

    if isinstance(spec_or_path, CockpitSpec):
        spec = spec_or_path
        spec_dir = Path.cwd()
    else:
        spec_file = Path(spec_or_path).expanduser().resolve()
        spec = CockpitSpec.model_validate_json(spec_file.read_text(encoding="utf-8"))
        spec_dir = spec_file.parent

    raw_dir: Optional[Path] = None
    if spec.raw_dir:
        cand_raw = Path(spec.raw_dir).expanduser()
        if cand_raw.is_absolute() and cand_raw.exists():
            raw_dir = cand_raw
        else:
            try:
                resolved = resolve_media_path(spec.raw_dir)
                if resolved.exists():
                    raw_dir = resolved
            except Exception:
                pass

    # Adaptive CRF so large 30-scene movies still stay safely under Antigravity's 10 MiB view ceiling
    video_crf = 32 if len(spec.scenes) >= 22 else 30

    pack: dict[str, dict[str, str]] = {"thumbs": {}, "clips": {}, "music": {}, "stills": {}}
    with tempfile.TemporaryDirectory(prefix="agvs_cockpit_") as tmp_s:
        tmp_dir = Path(tmp_s)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            sc_futs = [
                pool.submit(_extract_scene_media, ffmpeg_bin, tmp_dir, sc, raw_dir, spec_dir, video_crf)
                for sc in spec.scenes
            ]
            mu_futs = [
                pool.submit(_extract_music_hook, ffmpeg_bin, tmp_dir, mu, raw_dir, spec_dir)
                for mu in spec.music_candidates
            ]
            st_futs = [
                pool.submit(_extract_still_media, ffmpeg_bin, tmp_dir, st, raw_dir, spec_dir)
                for st in spec.stills
            ]

            for f in sc_futs:
                sid, th, cl = f.result()
                if th:
                    pack["thumbs"][sid] = th
                if cl:
                    pack["clips"][sid] = cl

            for f in mu_futs:
                mid, au = f.result()
                pack["music"][mid] = au

            for f in st_futs:
                stid, kind, th, payload = f.result()
                pack["thumbs"][stid] = th
                if kind == "video":
                    pack["clips"][stid] = payload
                else:
                    pack["stills"][stid] = payload

    spec_json = spec.model_dump_json()
    pack_json = json.dumps(pack, separators=(",", ":"))
    html_text = (
        _COCKPIT_HTML_TEMPLATE
        .replace("/*__SPEC_JSON__*/ {}", spec_json, 1)
        .replace("/*__MEDIA_PACK__*/ { thumbs: {}, clips: {}, music: {}, stills: {} }", pack_json, 1)
    )

    out_path = Path(html_out).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_text, encoding="utf-8")

    size_bytes = out_path.stat().st_size
    return {
        "status": "ok",
        "project_name": spec.project_name,
        "html_out": str(out_path),
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "counts": {
            "scenes": len(spec.scenes),
            "video_clips": len(pack["clips"]),
            "music_hooks": len(pack["music"]),
            "stills": len(spec.stills),
        },
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build self-contained Side-Panel Multimedia Director Cockpit HTML from cockpit_spec.json"
    )
    parser.add_argument("--spec", required=True, help="Path to cockpit_spec.json")
    parser.add_argument("--html-out", required=True, help="Target .html path inside conversation Artifact Directory")
    parser.add_argument("--workers", type=int, default=8, help="Parallel ffmpeg worker count")
    parser.add_argument("--json", action="store_true", help="Output structured JSON summary")
    args = parser.parse_args(argv)

    result = build_director_cockpit_html(args.spec, args.html_out, max_workers=max(1, args.workers))
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        c = result["counts"]
        print(
            f"[agvs-cockpit] Built {result['html_out']} ({result['size_mb']:.2f} MB) — "
            f"{c['scenes']} scenes ({c['video_clips']} video previews), {c['music_hooks']} song hooks, {c['stills']} stills."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
