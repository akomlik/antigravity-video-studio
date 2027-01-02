"""
Two-Stage Self-Contained Side-Panel Multimedia Director Cockpit (`agvs-cockpit`).

Eliminates 1990s-style multi-turn chat Q&A cards by splitting decisions along their natural dependency boundary:
    - **Part 1 (`--stage creative`, Stage 0 / `/storyboard` -> `/build-timeline`):**
      * Primary VO Language (`EN` / `RU` + one-off `ES`, `UA`, `TR`, or any custom ISO code) & CC Subtitles (`.srt` defaults `EN / UA / RU` + 1-click `ES`, `TR`, `DE`, `FR`, `IT`, or `+ Add ISO`), Telemetry HUD Mode, and Review-Gate vs. Autopilot toggle
      * 1-Click Stereo Music Candidate Audition Deck (`18s` scrubbable hooks)
      * Side-by-Side Visual Archival & AI Treatment Comparison Groups (click to zoom/play actual
        rendered examples — e.g. Original B&W vs. B&W->Color Memory Dissolve video vs. Colorized Still,
        or Real Camera Frame vs. Warm Vintage Illustration Candidates vs. Skip)
      * Curated Stills & Historical Flashbacks Gallery (`☑ Include` + Lightbox zoom)
      * 3-Tier Click-to-Play Scene Matrix (`Short YT` / `Medium Compromise` / `Full Documentary`)
        with `5s` upright video+audio previews and live Projected Movie Runtime.
  - **Part 2 (`--stage publish`, Pre-Render & Multi-Platform Release Gate after timeline/QA build):**
      * Live Editable YouTube Title (`<= 65` chars) with instant preview of Synced Strava Title (`<= 52` chars),
        Tight Antigravity Sidebar Chat Name (`YYYY-MM-DD <Short Hook>`), CC Subtitles & Metadata Localizations bar (`EN / UA / RU` defaults + one-offs), and optional extra localized titles
      * Side-by-Side Click-to-Zoom Composite Thumbnails (`EN` / `RU`) with `P0` Identity QA badge
      * Orthogonal Per-Platform Publishing Columns (`YouTube EN`, `YouTube RU`, `Flickr`, plus `+ Add Edition / Platform Column`
        for one-offs like `YouTube ES` or `Vimeo`) where every platform column shares the exact same uniform controls:
          1. `Publish?` (`☑ Enable / Skip`)
          2. `Audio Track` (`en` / `ru` / `es` / `ua` / `tr` / custom ISO / `music_only`)
          3. `Resolution` (`4k_uhd` / `1080p_hd` / `9x16_vertical`, with duration-aware file-size check)
          4. `Visibility / Privacy` (`public` / `unlisted` / `private` / `unlisted_gear_lab` or Flickr `public` / `friends_family` / `family` / `private`)
          5. `Flip-to-Public Policy` (`enqueue_84h_fifo` / `stagger_after_primary_18h` / `suspend_reserve` / `no_flip` / `na`)
          6. `Queue Priority` (`normal` / `high_front` / `high` / `low`)
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agvs_core.config import (
    find_binary,
    get_studio_root,
    load_config,
    resolve_bgm_track_path,
    resolve_media_path,
    resolve_studio_path,
)

FLICKR_SAFE_MAX_SIZE_MB = 980
FLICKR_MIN_CLEAN_4K_CAP_MBPS = 20.0  # Broadcast-clean 4K 30fps floor (~390s / 6m30s under ~946 MiB)
FLICKR_MAX_4K_CAP_MBPS = 42.0
FLICKR_4K_CAP_TARGET_RATIO = 0.965   # 980 * 0.965 = ~946 MiB (~992 MB decimal, matching flickr_pub.py)
NATIVE_4K_MB_PER_SEC = 5.75  # ~48 Mbps FilmCraft Adaptive High Bitrate 4K VideoToolbox (184.15s -> ~1,051 MiB)
HD_1080P_MB_PER_SEC = 1.45  # ~12 Mbps 1080p export (~266 MiB @ 184s; adaptive-capped <= 925 MiB on long films)
VERTICAL_9X16_MB_PER_SEC = 1.85


def projected_native_4k_mb(duration_s: float, actual_4k_size_mb: Optional[float] = None) -> int:
    """Estimates native unconstrained 4K UHD MP4 size in MiB (or returns actual 4K export size when known)."""
    if actual_4k_size_mb is not None and float(actual_4k_size_mb) > 0:
        return max(1, round(float(actual_4k_size_mb)))
    if not duration_s or duration_s <= 0:
        return 0
    return max(1, round(float(duration_s) * NATIVE_4K_MB_PER_SEC))


def can_fit_clean_4k_within_cap(
    duration_s: float,
    max_size_mb: int = FLICKR_SAFE_MAX_SIZE_MB,
    actual_4k_size_mb: Optional[float] = None,
) -> bool:
    """
    True when a movie fits under `max_size_mb` in 4K UHD either natively (Regime A, <= ~2m50s)
    or via smart rate-capped 4K at >= 20.0 Mbps (Regime B, <= ~390s / 6m30s).
    """
    est_native_4k_mb = projected_native_4k_mb(duration_s, actual_4k_size_mb=actual_4k_size_mb)
    if est_native_4k_mb <= 0:
        return False
    if est_native_4k_mb <= max_size_mb:
        return True
    if duration_s and float(duration_s) > 0:
        cap_target_mb = max(1, round(max_size_mb * FLICKR_4K_CAP_TARGET_RATIO))
        raw_cap_mbps = ((cap_target_mb * 8.388608) / float(duration_s)) - 0.32
        return raw_cap_mbps >= FLICKR_MIN_CLEAN_4K_CAP_MBPS
    return False


def projected_1080p_mb(duration_s: float) -> int:
    """Estimates 1080p HD MP4 size in MiB (adaptive-capped below 925 MiB for Flickr safety)."""
    if not duration_s or duration_s <= 0:
        return 0
    return min(925, max(1, round(float(duration_s) * HD_1080P_MB_PER_SEC)))


def estimate_file_size_mb(
    duration_s: float,
    resolution: str,
    actual_4k_size_mb: Optional[float] = None,
) -> int:
    """Duration-aware MiB estimate matching Cockpit Part 2 client-side JS."""
    if resolution == "4k_uhd":
        return projected_native_4k_mb(duration_s, actual_4k_size_mb=actual_4k_size_mb)
    if not duration_s or duration_s <= 0:
        return 0
    if resolution == "9x16_vertical":
        return max(1, round(float(duration_s) * VERTICAL_9X16_MB_PER_SEC))
    return projected_1080p_mb(duration_s)


class TierOptionSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    s: int = Field(ge=0, description="Projected duration in seconds (0 = dropped in this tier)")
    desc: str = Field(default="", description="Concise explanation of this tier's cut")


class CockpitControllingIdeaOption(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    label: str = Field(description="Short angle name, e.g. 'Coach Plan vs. Tailwind Temptation (Recommended)'")
    idea: str = Field(description="1-2 sentence overarching Controlling Idea (Сверхзадача) statement")
    tone_note: str = Field(default="", description="Optional note on how this angle shapes VO, music & title focus")
    linked_treatments: dict[str, str] = Field(
        default_factory=dict,
        description="Optional map of treatment group_id -> option_id to auto-select when this idea is chosen",
    )
    drop_scenes: list[str] = Field(
        default_factory=list,
        description="Optional scene IDs (e.g. ['TL-01']) to uncheck when this idea is chosen; non-dropped scenes re-enable",
    )
    scene_tier: Optional[str] = Field(
        default=None,
        description="Optional tier override ('short', 'medium', or 'full') applied when this idea is chosen",
    )


ControllingIdeaOption = CockpitControllingIdeaOption


class CockpitMusicCandidate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    file: str
    title: str
    artist: str = ""
    meta: str = ""
    hook_start_s: float = Field(default=20.0, ge=0.0)
    hook_dur_s: float = Field(default=18.0, ge=3.0, le=30.0)
    selected: bool = False


class CockpitStillCandidate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    file: str
    title: str
    caption: str = ""
    kind: Literal["image", "video"] = "image"
    selected: bool = True


class CockpitTreatmentOption(BaseModel):
    """One clickable visual example inside an Archival / AI Treatment comparison group."""

    model_config = ConfigDict(extra="ignore")
    id: str
    label: str
    desc: str = ""
    file: Optional[str] = Field(default=None, description="Image or video path (None for a pure 'Skip cutaway' option)")
    preview_start_s: float = Field(default=0.0, ge=0.0)
    preview_dur_s: float = Field(default=5.0, ge=0.0, le=10.0)
    kind: Literal["image", "video", "none"] = "image"


class CockpitTreatmentGroup(BaseModel):
    """Side-by-side visual audition group for an archival photo or AI illustration beat."""

    model_config = ConfigDict(extra="ignore")
    group_id: str
    scene_ref: str = ""
    title: str
    prompt_note: str = ""
    selected_option_id: str
    existing_option_id: str = ""
    custom_note: str = Field(
        default="",
        description="Optional custom tweak or 'Brainstorm: ...' prompt for this visual beat",
    )
    options: list[CockpitTreatmentOption] = Field(default_factory=list)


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


DEFAULT_SUBTITLE_LANGUAGES: tuple[str, ...] = ("en", "ua", "ru")


def _normalize_lang_code(code: str, *, default: str = "en") -> str:
    cleaned = (code or "").strip().lower().replace("_", "-")
    return cleaned or default


def _normalize_subtitle_list(codes: list[str] | None) -> list[str]:
    if codes is None:
        return list(DEFAULT_SUBTITLE_LANGUAGES)
    out: list[str] = []
    for raw in codes:
        c = (raw or "").strip().lower().replace("_", "-")
        if c and c not in ("none", "music_only", "music-only") and c not in out:
            out.append(c)
    return out


class CockpitCreativeSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")
    primary_language: str = Field(
        default="en",
        description="Primary VO & editing unit language ('en', 'ru', 'es', 'ua', 'tr', custom ISO code, or 'none')",
    )
    subtitle_languages: list[str] = Field(
        default_factory=lambda: list(DEFAULT_SUBTITLE_LANGUAGES),
        description="CC .srt & YouTube metadata localization tracks (studio default: ['en', 'ua', 'ru'])",
    )
    hud_mode: Literal["auto", "always_on", "off"] = "auto"
    execution_flow: Literal["pause_for_part2_and_filmcraft", "autopilot_end_to_end"] = "pause_for_part2_and_filmcraft"

    @field_validator("primary_language", mode="before")
    @classmethod
    def _clean_primary_lang(cls, v: Any) -> str:
        return _normalize_lang_code(str(v) if v is not None else "en", default="en")

    @field_validator("subtitle_languages", mode="before")
    @classmethod
    def _clean_subtitles(cls, v: Any) -> list[str]:
        if v is None:
            return list(DEFAULT_SUBTITLE_LANGUAGES)
        return _normalize_subtitle_list(list(v))


class PlatformVisibilityOption(BaseModel):
    model_config = ConfigDict(extra="ignore")
    value: str
    label: str


class CockpitPlatformColumn(BaseModel):
    """
    Uniform orthogonal column for any publishing destination (`YouTube EN`, `YouTube RU`, `Flickr`,
    one-off `YouTube ES`, and future `Instagram`, `Vimeo`, `Google Drive`, etc.).
    """

    model_config = ConfigDict(extra="ignore")
    platform_id: str
    label: str
    icon_badge: str = ""
    enabled: bool = True
    audio_track: str = Field(
        default="en",
        description="Audio edition ('en', 'ru', 'es', 'ua', 'tr', custom ISO code, or 'music_only')",
    )
    resolution: Literal["4k_uhd", "1080p_hd", "9x16_vertical"] = "4k_uhd"
    max_size_mb: Optional[int] = Field(default=None, description="Platform upload size cap in MB (e.g. 980 for Flickr)")
    auto_resolution_by_cap: bool = Field(
        default=True,
        description="When True and max_size_mb is set, auto-select 4k_uhd when projected 4K fits cap, else 1080p_hd",
    )
    visibility: str = "unlisted"
    visibility_options: list[PlatformVisibilityOption] = Field(default_factory=list)
    supports_flip_queue: bool = True
    flip_policy: Literal["enqueue_84h_fifo", "stagger_after_primary_18h", "suspend_reserve", "no_flip", "na"] = "enqueue_84h_fifo"
    next_open_slot_hint: str = ""
    priority: Literal["normal", "high_front", "high", "low"] = "normal"

    @field_validator("audio_track", mode="before")
    @classmethod
    def _clean_audio_track(cls, v: Any) -> str:
        raw = (str(v) if v is not None else "en").strip().lower()
        if raw in ("music-only", "none"):
            return "music_only"
        return raw.replace("_", "-") if raw != "music_only" else "music_only"


class CockpitThumbnailPreview(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    label: str
    file: str
    qa_passed: bool = True
    headline: str = ""


class CockpitPackagingSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    youtube_title_en: str = ""
    youtube_title_en_options: list[str] = Field(
        default_factory=list,
        description="3 suggested YouTube EN titles (Universal Single-Choice Law)",
    )
    existing_youtube_title_en: str = Field(
        default="",
        description="Optional pre-existing live/Storyboard YouTube EN title for 'Leave As-Is'",
    )
    youtube_title_ru: str = ""
    youtube_title_ru_options: list[str] = Field(
        default_factory=list,
        description="3 suggested localized RU titles (Universal Single-Choice Law)",
    )
    existing_youtube_title_ru: str = Field(
        default="",
        description="Optional pre-existing live/Storyboard RU title for 'Leave As-Is'",
    )
    localized_titles: dict[str, str] = Field(
        default_factory=dict,
        description="Optional extra localized YouTube titles keyed by ISO code (e.g. {'es': '...', 'tr': '...'})",
    )
    has_strava_activity: Optional[bool] = Field(
        default=None,
        description="Whether an actual Strava activity exists for this project (auto-detected from project metadata/GPX/Storyboard when None; hides Strava UI & recipe fields on non-activity vlogs/events)",
    )
    strava_activity_id: str = Field(
        default="",
        description="Optional explicit Strava activity ID when known",
    )
    strava_title: str = Field(
        default="",
        description="Optional bespoke wry Strava ride title (<= 95 chars; falls back to auto-derived YouTube hook if empty)",
    )
    strava_title_options: list[str] = Field(
        default_factory=list,
        description="3 suggested wry, curiosity-gap Strava titles drawn from real on-ride irony/moments",
    )
    existing_strava_title: str = Field(
        default="",
        description="Original rider-authored Strava activity title (enables 'Leave As-Is' pill!)",
    )
    strava_title_mode: Literal["custom_or_option", "leave_as_is", "sync_youtube"] = "custom_or_option"
    strava_story_teaser: str = Field(
        default="",
        description="Optional 1-2 line curiosity teaser placed below `🎬 4K Video:` on Strava ('see video for the story behind the title')",
    )
    strava_teaser_options: list[str] = Field(
        default_factory=list,
        description="3 suggested Strava teaser angles (e.g. Curiosity Gap, Wry 2-Line Irony, Link-Only Minimal)",
    )
    existing_strava_teaser: str = Field(
        default="",
        description="Optional pre-existing custom teaser line on Strava for 'Leave As-Is'",
    )
    timeline_duration_s: float = 0.0
    actual_4k_size_mb: Optional[float] = Field(
        default=None,
        description="Optional actual rendered 4K MP4 size in MiB on disk (overrides 4K bitrate estimate when > 0)",
    )
    qa_summary: str = ""
    thumbnails: list[CockpitThumbnailPreview] = Field(default_factory=list)


_OPTION_B_AUDIENCE_KEYWORDS_RE = re.compile(
    r"(?i)(?:"
    r"\bwith[\s_]+nina\b|\bw[\s_]+nina\b|\bnina\b|\banniversary\b|\bcouples?\b|\bwedding\b|\bfamily\b"
    r"|\barchitecture\b|\bmodernism\b|\bmid[-\s]?century\b|\bmuseum\b|\bhistor(?:y|ical)\b|\barchive\b|\breunion\b"
    r"|\bcircus\b|\bcaballero\b|\bzumba\b|\bdance\b|\bparty\b|\bdinner\b|\bceviche\b|\brestaurant\b|\bconcert\b|\bshow\b"
    r"|\btravelogue\b|\bexcursion\b|\bsightseeing\b|\bold[\s_]+town\b|\bcathedral\b|\bcastle\b|\bruins\b"
    r")"
)
_OPTION_A_ATHLETIC_WORKOUT_RE = re.compile(
    r"(?i)(?:"
    r"\bworkout\b|\btraining\b|\binterval(?:s)?\b|\bftp\b|\bwatts?\b|\bsprint\b|\bsegment\b|\bpr\b|\bkom\b"
    r"|\bclimb(?:ing)?\b|\bdescent\b|\btailwind\b|\bheadwind\b|\bcadence\b|\bzone[\s_]*[1-6]\b|\blap(?:s)?\b"
    r")"
)


def infer_audience_publishing_mode(
    *,
    project_name: str = "",
    title: str = "",
    subtitle: str = "",
    controlling_idea: str = "",
    has_strava_activity: Optional[bool] = None,
) -> Literal["option_a", "option_b"]:
    """
    Audience-Matched Publishing Mode Selector (v3.4):
      - Couples (`with Nina`), cultural, architecture, history, circus/Zumba, dinner/party, and travelogue
        stories default to `option_b` (Dual 4K YouTube `EN` + `RU`, with Flickr `_RU` exposed as an opt-in toggle).
      - Pure athletic / segment-PR cycling workouts default to `option_a` (`4K EN` YouTube + `<980MB RU` Flickr).
    """
    hay = f"{project_name}\n{title}\n{subtitle}\n{controlling_idea}"
    if _OPTION_B_AUDIENCE_KEYWORDS_RE.search(hay):
        return "option_b"
    if has_strava_activity is False and not _OPTION_A_ATHLETIC_WORKOUT_RE.search(hay):
        return "option_b"
    return "option_a"


def default_platform_columns(
    next_en_slot: str = "",
    next_ru_slot: str = "",
    duration_s: float = 0.0,
    actual_4k_size_mb: Optional[float] = None,
    publishing_mode: Literal["option_a", "option_b"] = "option_a",
    enable_flickr_on_option_b: bool = False,
) -> list[CockpitPlatformColumn]:
    yt_vis = [
        PlatformVisibilityOption(value="unlisted", label="Unlisted (Default staging)"),
        PlatformVisibilityOption(value="public", label="Public (Immediate)"),
        PlatformVisibilityOption(value="private", label="Private"),
        PlatformVisibilityOption(value="unlisted_gear_lab", label="Unlisted · Gear Lab Playlist"),
    ]
    flickr_vis = [
        PlatformVisibilityOption(value="public", label="Public"),
        PlatformVisibilityOption(value="friends_family", label="Friends & Family"),
        PlatformVisibilityOption(value="family", label="Family Only"),
        PlatformVisibilityOption(value="private", label="Private (Only Me)"),
    ]
    flickr_res: Literal["4k_uhd", "1080p_hd"] = (
        "4k_uhd"
        if can_fit_clean_4k_within_cap(duration_s, FLICKR_SAFE_MAX_SIZE_MB, actual_4k_size_mb=actual_4k_size_mb)
        else "1080p_hd"
    )
    is_opt_b = str(publishing_mode or "option_a").strip().lower() == "option_b"
    return [
        CockpitPlatformColumn(
            platform_id="youtube_en",
            label="YouTube (EN)",
            icon_badge="YT · EN",
            enabled=True,
            audio_track="en",
            resolution="4k_uhd",
            visibility="unlisted",
            visibility_options=yt_vis,
            supports_flip_queue=True,
            flip_policy="enqueue_84h_fifo",
            next_open_slot_hint=next_en_slot,
            priority="normal",
        ),
        CockpitPlatformColumn(
            platform_id="youtube_ru",
            label="YouTube (RU)",
            icon_badge="YT · RU",
            enabled=is_opt_b,
            audio_track="ru",
            resolution="4k_uhd",
            visibility="unlisted",
            visibility_options=yt_vis,
            supports_flip_queue=True,
            flip_policy="stagger_after_primary_18h",
            next_open_slot_hint=next_ru_slot,
            priority="normal",
        ),
        CockpitPlatformColumn(
            platform_id="flickr",
            label="Flickr",
            icon_badge="FLICKR",
            enabled=(bool(enable_flickr_on_option_b) if is_opt_b else True),
            audio_track="ru",
            resolution=flickr_res,
            max_size_mb=FLICKR_SAFE_MAX_SIZE_MB,
            auto_resolution_by_cap=True,
            visibility="public",
            visibility_options=flickr_vis,
            supports_flip_queue=False,
            flip_policy="na",
            priority="normal",
        ),
    ]


class CockpitSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    stage: Literal["creative", "publish", "combined"] = "creative"
    project_name: str
    title: str
    subtitle: str = ""
    controlling_idea: str = ""
    existing_controlling_idea: str = ""
    controlling_idea_options: list[CockpitControllingIdeaOption] = Field(default_factory=list)
    selected_controlling_idea_id: str = ""
    raw_dir: Optional[str] = None
    actual_4k_size_mb: Optional[float] = None
    settings: CockpitCreativeSettings = Field(default_factory=CockpitCreativeSettings)
    music_candidates: list[CockpitMusicCandidate] = Field(default_factory=list)
    treatment_groups: list[CockpitTreatmentGroup] = Field(default_factory=list)
    stills: list[CockpitStillCandidate] = Field(default_factory=list)
    scenes: list[CockpitSceneRow] = Field(default_factory=list)
    packaging: CockpitPackagingSpec = Field(default_factory=CockpitPackagingSpec)
    platforms: list[CockpitPlatformColumn] = Field(default_factory=default_platform_columns)

    @model_validator(mode="after")
    def _sync_dynamic_platform_defaults(self) -> "CockpitSpec":
        if self.actual_4k_size_mb and not self.packaging.actual_4k_size_mb:
            self.packaging.actual_4k_size_mb = float(self.actual_4k_size_mb)
        if "platforms" not in self.model_fields_set:
            rec_mode = infer_audience_publishing_mode(
                project_name=self.project_name,
                title=self.title,
                subtitle=self.subtitle,
                controlling_idea=self.controlling_idea,
                has_strava_activity=self.packaging.has_strava_activity,
            )
            eff_dur = _infer_spec_projected_duration_s(self)
            self.platforms = default_platform_columns(
                duration_s=eff_dur,
                actual_4k_size_mb=self.packaging.actual_4k_size_mb,
                publishing_mode=rec_mode,
                enable_flickr_on_option_b=False,
            )
        _sync_spec_auto_platform_resolutions(self)
        return self


def _infer_spec_projected_duration_s(spec: CockpitSpec) -> float:
    """Computes projected movie runtime in seconds from built timeline_duration_s or active scene tiers."""
    if spec.stage == "publish" and spec.packaging.timeline_duration_s > 0:
        return float(spec.packaging.timeline_duration_s)
    if spec.scenes:
        any_cascade = any(
            bool(o.linked_treatments or o.drop_scenes or o.scene_tier)
            for o in spec.controlling_idea_options
        )
        active_opt: Optional[CockpitControllingIdeaOption] = None
        if any_cascade and spec.controlling_idea_options:
            sel_id = spec.selected_controlling_idea_id
            active_opt = next((o for o in spec.controlling_idea_options if o.id == sel_id), None)
            if active_opt is None and spec.controlling_idea:
                active_opt = next(
                    (o for o in spec.controlling_idea_options if o.idea.strip() == spec.controlling_idea.strip()),
                    None,
                )
            if active_opt is None and not spec.controlling_idea:
                active_opt = spec.controlling_idea_options[0]
        drop_set = set(active_opt.drop_scenes) if active_opt else set()
        tier_override = (
            active_opt.scene_tier
            if (active_opt and active_opt.scene_tier in ("short", "medium", "full"))
            else None
        )
        total_s = 0.0
        for sc in spec.scenes:
            if sc.id in drop_set:
                continue
            tier_key = tier_override or sc.default_tier or "medium"
            tier_spec: TierOptionSpec = getattr(sc, tier_key, sc.medium)
            if tier_spec.s > 0:
                total_s += float(tier_spec.s)
        if total_s > 0:
            return total_s
    return float(spec.packaging.timeline_duration_s or 0.0)


def _sync_spec_auto_platform_resolutions(spec: CockpitSpec) -> None:
    """Snaps capped landscape columns (e.g. Flickr 980 MB) to 4k_uhd across Regimes A & B (<= ~6m30s), else 1080p_hd."""
    eff_dur_s = _infer_spec_projected_duration_s(spec)
    est_4k_mb = projected_native_4k_mb(eff_dur_s, actual_4k_size_mb=spec.packaging.actual_4k_size_mb)
    if est_4k_mb <= 0:
        return
    for col in spec.platforms:
        if col.max_size_mb and col.auto_resolution_by_cap and col.resolution in ("4k_uhd", "1080p_hd"):
            fits_4k = can_fit_clean_4k_within_cap(
                eff_dur_s,
                col.max_size_mb,
                actual_4k_size_mb=spec.packaging.actual_4k_size_mb,
            )
            col.resolution = "4k_uhd" if fits_4k else "1080p_hd"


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
        search_roots.extend([raw_dir, raw_dir / "lr_curated", raw_dir / "archival", raw_dir / ".proxies" / "ai_candidates"])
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
            "-movflags", "+faststart", "-write_tmcd", "0",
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


def _extract_visual_card_media(
    ffmpeg_bin: str,
    tmp_dir: Path,
    item_id: str,
    file_str: str,
    kind: str,
    raw_dir: Optional[Path],
    spec_dir: Path,
    start_s: float = 0.0,
    dur_s: float = 5.0,
) -> tuple[str, str, str, str]:
    src = _resolve_asset_path(file_str, raw_dir=raw_dir, spec_dir=spec_dir)
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in item_id)
    thumb_out = tmp_dir / f"vc_thumb_{safe_id}.jpg"
    is_vid_source = src.suffix.lower() in {".mp4", ".mov", ".m4v"}

    if kind == "video" and is_vid_source:
        ss_thumb = start_s + min(1.5, max(0.2, dur_s * 0.4))
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-loglevel", "error",
                "-ss", f"{ss_thumb:.2f}", "-i", str(src), "-frames:v", "1",
                "-vf", "scale=360:202:force_original_aspect_ratio=increase,crop=360:202,format=yuvj420p",
                "-q:v", "5", str(thumb_out),
            ],
            check=True,
        )
        clip_out = tmp_dir / f"vc_clip_{safe_id}.mp4"
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-loglevel", "error",
                "-ss", f"{start_s:.2f}", "-t", f"{max(1.0, dur_s):.2f}",
                "-i", str(src), "-dn",
                "-vf", "scale=512:288:force_original_aspect_ratio=decrease,pad=512:288:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                "-an", "-movflags", "+faststart",
                str(clip_out),
            ],
            check=True,
        )
        return item_id, "video", _b64(thumb_out), _b64(clip_out)

    # Image still OR single-frame extraction from a raw camera video clip (e.g. holding Fig Bar to lens at t=35s!)
    ss_args = ["-ss", f"{start_s:.2f}"] if (is_vid_source and start_s > 0) else []
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-loglevel", "error",
            *ss_args, "-i", str(src), "-frames:v", "1",
            "-vf", "scale=360:202:force_original_aspect_ratio=increase,crop=360:202,format=yuvj420p",
            "-q:v", "5", str(thumb_out),
        ],
        check=True,
    )
    full_out = tmp_dir / f"vc_full_{safe_id}.jpg"
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-loglevel", "error",
            *ss_args, "-i", str(src), "-frames:v", "1",
            "-vf", "scale='min(960,iw)':-2,format=yuvj420p",
            "-q:v", "4", str(full_out),
        ],
        check=True,
    )
    return item_id, "image", _b64(thumb_out), _b64(full_out)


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

    <!-- Top Header -->
    <div class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-3">
      <div class="flex flex-wrap items-start justify-between gap-4">
        <div class="space-y-1 min-w-0">
          <div class="flex items-center gap-2 text-xs font-mono uppercase tracking-wider text-[var(--muted-foreground)]">
            <span id="hdrStagePill" class="px-2 py-0.5 rounded bg-[var(--background)] border border-[var(--border)] font-semibold text-[var(--primary)]"></span>
            <span>•</span>
            <span id="hdrProject"></span>
          </div>
          <h1 id="hdrTitle" class="text-lg sm:text-xl font-semibold tracking-tight"></h1>
          <p id="hdrSubtitle" class="text-xs text-[var(--muted-foreground)]"></p>
        </div>

        <div class="flex flex-wrap items-center gap-3 shrink-0">
          <div id="runtimeBox" class="bg-[var(--background)] border border-[var(--border)] rounded-lg px-3.5 py-2 flex items-center gap-4">
            <div>
              <div id="runtimeBoxLabel" class="text-xs text-[var(--muted-foreground)]">Projected Runtime</div>
              <div id="totalRuntime" class="text-xl font-bold font-mono tabular-nums text-[var(--primary)]">—</div>
            </div>
            <div id="creativeCountsBox" class="border-l border-[var(--border)] pl-3 text-xs font-mono space-y-0.5">
              <div><span id="keptCount" class="font-semibold">0</span>/<span id="allCount">0</span> scenes</div>
              <div><span id="musicCount" class="font-semibold">0</span> songs • <span id="stillCount" class="font-semibold">0</span> stills</div>
            </div>
          </div>
          <button onclick="copyRecipe()" id="mainCopyBtn" class="px-3.5 py-2.5 rounded-lg text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)] hover:opacity-90 transition">
            Copy Recipe for Chat
          </button>
        </div>
      </div>

      <!-- PART 1 CREATIVE BAR (Only shown in creative / combined stage) -->
      <div id="creativeTopControls" class="space-y-3 hidden">
        <div class="grid grid-cols-1 sm:grid-cols-3 gap-2.5 pt-2.5 border-t border-[var(--card-border)] text-xs">
          <div class="space-y-1">
            <span class="text-[var(--muted-foreground)] font-medium block">Primary Editing / VO Language</span>
            <select id="selLang" onchange="onPrimaryLangSelectChange(this.value)" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs"></select>
            <div id="customVoLangBox" class="hidden flex items-center gap-1.5 pt-1">
              <input id="inpCustomVoLang" type="text" maxlength="10" placeholder="ISO code (e.g. pt, pl, it)" onkeydown="if(event.key==='Enter'){event.preventDefault();applyCustomVoLang();}" class="flex-1 rounded-md border border-[var(--border)] bg-[var(--background)] px-2 py-1 text-xs font-mono" />
              <button type="button" onclick="applyCustomVoLang()" class="px-2.5 py-1 rounded-md text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)]">Set VO</button>
            </div>
          </div>
          <label class="space-y-1">
            <span class="text-[var(--muted-foreground)] font-medium block">Telemetry HUD Mode</span>
            <select id="selHud" onchange="updateCreativeSettings()" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
              <option value="auto">Auto (&gt;2 mph + ClimbPro / 20s Xert Graph)</option>
              <option value="always_on">Always ON</option>
              <option value="off">OFF (Clean Cinema Screen)</option>
            </select>
          </label>
          <label class="space-y-1">
            <span class="text-[var(--muted-foreground)] font-medium block">Next Gate After Timeline Build &amp; QA</span>
            <select id="selFlow" onchange="updateCreativeSettings()" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
              <option value="pause_for_part2_and_filmcraft">Pause for FilmCraft Review + Part 2 Publishing Cockpit</option>
              <option value="autopilot_end_to_end">1-Shot Autopilot (Configure Publishing Matrix Now)</option>
            </select>
          </label>
        </div>

        <!-- CC SUBTITLES & METADATA LOCALIZATIONS (.SRT) BAR (PART 1) -->
        <div class="pt-2.5 border-t border-[var(--card-border)] space-y-1.5 text-xs">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <span class="font-medium text-[var(--muted-foreground)]">CC Subtitles &amp; YouTube Localizations (<code class="text-[var(--code-foreground)]">.srt</code>)</span>
              <span class="text-[var(--muted-foreground)] ml-1.5">— Defaults: <strong class="text-[var(--foreground)]">EN / UA / RU</strong>; toggle one-offs (<strong class="text-[var(--foreground)]">ES, TR, …</strong>) anytime</span>
            </div>
            <button type="button" onclick="resetDefaultSubtitles()" class="text-xs font-mono text-[var(--primary)] hover:underline">Reset EN/UA/RU</button>
          </div>
          <div id="subtitlesBarCreative" class="flex flex-wrap items-center gap-1.5"></div>
        </div>

        <div class="flex flex-wrap items-center justify-between gap-3 pt-2.5 border-t border-[var(--card-border)]">
          <div class="flex items-center gap-1.5 overflow-x-auto">
            <button onclick="setTab('all')" id="tab-all" class="px-3 py-1 rounded-md text-xs font-semibold border border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)]">All Creative</button>
            <button onclick="setTab('idea')" id="tab-idea" class="px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]">Super Idea</button>
            <button onclick="setTab('music')" id="tab-music" class="px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]">Music</button>
            <button onclick="setTab('treatments')" id="tab-treatments" class="px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]">AI &amp; Archival Examples</button>
            <button onclick="setTab('stills')" id="tab-stills" class="px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]">Stills</button>
            <button onclick="setTab('scenes')" id="tab-scenes" class="px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]">Scene Matrix</button>
          </div>

          <div class="flex flex-wrap items-center gap-1.5">
            <span class="text-xs text-[var(--muted-foreground)] mr-1">1-Click Cut Preset:</span>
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
    </div>

    <!-- =================================================================== -->
    <!-- PART 1 SECTIONS: SUPER IDEA, MUSIC, VISUAL AI, STILLS & SCENES      -->
    <!-- =================================================================== -->

    <!-- 0. CONTROLLING IDEA (СВЕРХЗАДАЧА / MAIN SUPER IDEA) SELECTOR -->
    <div id="sec-idea" class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-3 hidden">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-sm font-semibold">Movie Controlling Idea (Сверхзадача / Main Super Idea)</h2>
          <p class="text-xs text-[var(--muted-foreground)]">3 suggestions + Leave As-Is (when pre-existing) + Custom or <code class="text-[var(--code-foreground)]">Brainstorm: …</code> to riff interactively in chat.</p>
        </div>
        <div class="flex items-center gap-1.5">
          <button type="button" id="btnLeaveIdeaAsIs" onclick="pickLeaveIdeaAsIs()" class="hidden px-2.5 py-1 rounded-md text-xs font-mono border border-[var(--border)] hover:border-[var(--primary)]">🔒 Leave As-Is</button>
          <button type="button" onclick="startBrainstormOnInput('inpCustomIdea', onCustomIdeaInput)" class="px-2.5 py-1 rounded-md text-xs font-semibold border border-[var(--primary)] text-[var(--primary)] hover:bg-[var(--primary)] hover:text-[var(--primary-foreground)] transition">💬 Brainstorm…</button>
        </div>
      </div>
      <div id="ideaOptionsGrid" class="grid grid-cols-1 md:grid-cols-3 gap-2.5"></div>
      <div class="pt-1 space-y-1">
        <div class="flex items-center justify-between text-xs">
          <label for="inpCustomIdea" class="font-medium text-[var(--muted-foreground)]">Active / Custom Controlling Idea (or type <code class="text-[var(--code-foreground)]">Brainstorm: your direction</code>):</label>
          <span id="activeIdeaBadge" class="font-mono text-xs text-[var(--primary)]"></span>
        </div>
        <textarea id="inpCustomIdea" rows="2" oninput="onCustomIdeaInput(this.value)" placeholder="Write/refine your Controlling Idea, or start with 'Brainstorm: ...' to open an interactive dialog..." class="w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-xs leading-relaxed"></textarea>
      </div>
    </div>

    <!-- 1. MUSIC AUDITION DECK -->
    <div id="sec-music" class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-3 hidden">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-sm font-semibold">Music Candidates — Click ▶ to Play Hook &amp; Click Bar to Scrub</h2>
          <p class="text-xs text-[var(--muted-foreground)]">Instant stereo preview. Check one or more tracks for the movie score.</p>
        </div>
        <button onclick="stopAllAudio()" id="stopAudioBtn" class="hidden px-2.5 py-1 rounded-md text-xs font-medium border border-[var(--border)] text-[var(--error)]">⏹ Stop Audio</button>
      </div>
      <audio id="globalAudio" class="hidden"></audio>
      <div id="musicGrid" class="grid grid-cols-1 md:grid-cols-2 gap-2.5"></div>
    </div>

    <!-- 2. SIDE-BY-SIDE ARCHIVAL & AI VISUAL TREATMENT EXAMPLES -->
    <div id="sec-treatments" class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-4 hidden">
      <div>
        <h2 class="text-sm font-semibold">Archival &amp; AI Visual Treatment Auditions — Compare Side-by-Side Examples</h2>
        <p class="text-xs text-[var(--muted-foreground)]">Click any thumbnail to watch/zoom the actual rendered treatment, and select the radio button for the version that looks best.</p>
      </div>
      <div id="treatmentsContainer" class="space-y-4"></div>
    </div>

    <!-- 3. STILLS & FLASHBACKS GALLERY -->
    <div id="sec-stills" class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-3 hidden">
      <div>
        <h2 class="text-sm font-semibold">Curated Stills &amp; Historical Flashbacks — Click Any Card to Zoom</h2>
        <p class="text-xs text-[var(--muted-foreground)]">Check the photos to weave into the film (selected Rover/iPhone stills also stage in Lightroom Classic).</p>
      </div>
      <div id="stillsGrid" class="grid grid-cols-2 sm:grid-cols-4 gap-3"></div>
    </div>

    <!-- 4. 3-TIER SCENE MATRIX -->
    <div id="sec-scenes" class="bg-[var(--card)] border border-[var(--border)] rounded-xl overflow-hidden hidden">
      <div class="p-4 border-b border-[var(--card-border)] flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-sm font-semibold">Complete 3-Tier Scene &amp; Thought-Line Matrix (Click Any Thumbnail ▶ to Play Clip)</h2>
          <p class="text-xs text-[var(--muted-foreground)]">Check/uncheck any row or click any Short / Medium / Full cell to build a custom cut.</p>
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

    <!-- =================================================================== -->
    <!-- PART 2 SECTIONS: PACKAGING, THUMBNAILS & ORTHOGONAL PLATFORM MATRIX -->
    <!-- =================================================================== -->

    <!-- 5. PACKAGING, LIVE TITLE SYNC & COMPOSITE THUMBNAILS -->
    <div id="sec-packaging" class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-4 hidden">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="sec5Heading" class="text-sm font-semibold">Title, 4-Surface Sync Preview &amp; Composite Thumbnails</h2>
          <p id="sec5Sub" class="text-xs text-[var(--muted-foreground)]">Edit the primary title once — Strava ride name, tight Antigravity chat sidebar name, and Finder <code class="text-[var(--code-foreground)]">.webloc</code> stay synchronized automatically.</p>
        </div>
        <span id="qaBadge" class="px-2.5 py-1 rounded-md text-xs font-mono font-semibold bg-[var(--background)] border border-[var(--border)] text-[var(--success)] hidden"></span>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
        <div class="space-y-1.5">
          <div class="flex items-center justify-between gap-2">
            <span class="font-medium text-[var(--muted-foreground)]">YouTube Primary Title (EN, &le; 65 chars)</span>
            <div class="flex items-center gap-2">
              <button type="button" onclick="startBrainstormOnInput('inpYtTitleEn', () => updatePackaging())" class="px-2 py-0.5 rounded border border-[var(--primary)] text-[var(--primary)] font-semibold hover:bg-[var(--primary)] hover:text-[var(--primary-foreground)] transition">💬 Brainstorm…</button>
              <span id="ytTitleLen" class="font-mono">0 / 65</span>
            </div>
          </div>
          <div id="ytEnOptionPills" class="flex flex-wrap items-center gap-1.5 hidden"></div>
          <input id="inpYtTitleEn" type="text" oninput="updatePackaging()" placeholder="Pick one of 3 suggestions, type custom, or 'Brainstorm: ...'" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-xs font-medium" />
          <div class="pt-1 space-y-1 font-mono text-xs text-[var(--muted-foreground)]">
            <div>💬 Chat Sidebar (&le;36): <span id="prevChatTitle" class="text-[var(--primary)] font-semibold"></span></div>
          </div>
        </div>

        <div class="space-y-1.5">
          <div class="flex items-center justify-between gap-2">
            <span class="font-medium text-[var(--muted-foreground)]">Russian Localized Title (RU, Flickr / YT RU)</span>
            <div class="flex items-center gap-2">
              <button type="button" onclick="startBrainstormOnInput('inpYtTitleRu', () => updatePackaging())" class="px-2 py-0.5 rounded border border-[var(--primary)] text-[var(--primary)] font-semibold hover:bg-[var(--primary)] hover:text-[var(--primary-foreground)] transition">💬 Brainstorm…</button>
              <span id="ruTitleLen" class="font-mono">0 / 65</span>
            </div>
          </div>
          <div id="ytRuOptionPills" class="flex flex-wrap items-center gap-1.5 hidden"></div>
          <input id="inpYtTitleRu" type="text" oninput="updatePackaging()" placeholder="Pick suggestion, type custom, or 'Brainstorm: ...'" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-xs font-medium" />
          <div id="thumbsRow" class="grid grid-cols-2 gap-2.5 pt-1"></div>
        </div>
      </div>

      <!-- STRAVA WRY TITLE SELECTOR & CURIOSITY TEASER (ONLY SHOWN WHEN PROJECT HAS AN ACTUAL STRAVA ACTIVITY) -->
      <div id="stravaPackagingSection" class="pt-3 border-t border-[var(--card-border)] space-y-2.5 text-xs">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <span class="font-semibold">🧡 Strava Ride Title &amp; Curiosity Teaser (Below <code class="text-[var(--code-foreground)]">🎬 4K Video</code> Link)</span>
            <span class="text-[var(--muted-foreground)] ml-1.5">— 3 wry suggestions + Leave As-Is (keep original Strava title) + Custom / <code class="text-[var(--code-foreground)]">Brainstorm: …</code></span>
          </div>
          <div class="flex items-center gap-2">
            <button type="button" onclick="syncStravaFromYoutube()" class="text-xs font-mono text-[var(--primary)] hover:underline">↺ Match YouTube Title</button>
          </div>
        </div>
        <div id="stravaTitlePills" class="flex flex-wrap items-center gap-1.5"></div>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div class="space-y-1.5">
            <div class="flex items-center justify-between gap-2">
              <span class="font-medium text-[var(--muted-foreground)]">Active Strava Activity Title (&le; 95 chars)</span>
              <div class="flex items-center gap-2">
                <button type="button" onclick="startBrainstormOnInput('inpStravaTitle', onStravaTitleInput)" class="px-2 py-0.5 rounded border border-[var(--primary)] text-[var(--primary)] font-semibold hover:bg-[var(--primary)] hover:text-[var(--primary-foreground)] transition">💬 Brainstorm…</button>
                <span id="stravaTitleLen" class="font-mono">0 / 95</span>
              </div>
            </div>
            <input id="inpStravaTitle" type="text" oninput="onStravaTitleInput(this.value)" placeholder="Pick suggestion, Leave As-Is, type custom, or 'Brainstorm: ...'" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-3 py-2 text-xs font-medium" />
            <div id="stravaModeBadge" class="text-xs font-mono text-[var(--primary)]"></div>
          </div>
          <div class="space-y-1.5">
            <div class="flex items-center justify-between gap-2">
              <span class="font-medium text-[var(--muted-foreground)]">Strava Description Teaser (Below <code class="text-[var(--code-foreground)]">🎬 4K Video</code>, Above Riduck)</span>
              <button type="button" onclick="startBrainstormOnInput('inpStravaTeaser', onStravaTeaserInput)" class="px-2 py-0.5 rounded border border-[var(--primary)] text-[var(--primary)] font-semibold hover:bg-[var(--primary)] hover:text-[var(--primary-foreground)] transition">💬 Brainstorm…</button>
            </div>
            <div id="stravaTeaserPills" class="flex flex-wrap items-center gap-1.5 hidden"></div>
            <textarea id="inpStravaTeaser" rows="2" oninput="onStravaTeaserInput(this.value)" placeholder="Pick teaser option, type custom, leave empty for link-only, or 'Brainstorm: ...'" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-3 py-1.5 text-xs leading-relaxed"></textarea>
          </div>
        </div>
      </div>

      <!-- CC SUBTITLES & ONE-OFF LOCALIZATIONS (.SRT) BAR (PART 2) -->
      <div class="pt-3 border-t border-[var(--card-border)] space-y-2 text-xs">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <span class="font-semibold">CC Subtitles &amp; YouTube Metadata Localizations (<code class="text-[var(--code-foreground)]">.srt</code>)</span>
            <span class="text-[var(--muted-foreground)] ml-1.5">— Studio defaults <strong class="text-[var(--foreground)]">EN / UA / RU</strong> + 1-click one-offs (<strong class="text-[var(--foreground)]">ES, TR, …</strong>)</span>
          </div>
          <button type="button" onclick="resetDefaultSubtitles()" class="text-xs font-mono text-[var(--primary)] hover:underline">Reset EN/UA/RU</button>
        </div>
        <div id="subtitlesBarPublish" class="flex flex-wrap items-center gap-1.5"></div>
        <div id="extraLocalizedTitlesBox" class="grid grid-cols-1 md:grid-cols-2 gap-2.5 pt-1 hidden"></div>
      </div>
    </div>

    <!-- 6. ORTHOGONAL MULTI-PLATFORM PUBLISHING MATRIX (COLUMNS = PLATFORMS) -->
    <div id="sec-platforms" class="bg-[var(--card)] border border-[var(--border)] rounded-xl overflow-hidden hidden">
      <div class="p-4 border-b border-[var(--card-border)] flex flex-wrap items-start justify-between gap-3">
        <div class="space-y-1.5">
          <h2 class="text-sm font-semibold">Multi-Platform Publishing Matrix — Audience-Matched Presets &amp; Per-Platform Columns</h2>
          <p class="text-xs text-[var(--muted-foreground)]">Pure cycling workouts default to <strong>Option A</strong> (<code class="text-[var(--code-foreground)]">YT EN 4K + Flickr RU &lt;980MB</code>); couples, cultural, architecture, history &amp; travelogues default to <strong>Option B</strong> (<code class="text-[var(--code-foreground)]">Dual 4K YT EN + RU</code>, with <strong>Flickr _RU</strong> available as an explicit opt-in toggle).</p>
          <div class="flex flex-wrap items-center gap-1.5 pt-0.5 text-xs">
            <button type="button" onclick="applyPublishingPreset('option_a')" class="px-2.5 py-1 rounded-md border border-[var(--border)] bg-[var(--background)] hover:border-[var(--primary)] font-medium">🚴 Option A (Workout: YT EN + Flickr RU)</button>
            <button type="button" onclick="applyPublishingPreset('option_b')" class="px-2.5 py-1 rounded-md border border-[var(--border)] bg-[var(--background)] hover:border-[var(--primary)] font-medium">🎭 Option B (Story/Couples: Dual 4K YT EN+RU)</button>
            <button type="button" id="btnToggleFlickrOptIn" onclick="toggleFlickrRuOptIn()" class="px-2.5 py-1 rounded-md border border-[var(--border)] bg-[var(--background)] hover:border-[var(--primary)] font-mono">+ Opt-In Flickr _RU (&lt;980MB)</button>
          </div>
        </div>
        <div class="flex flex-wrap items-center gap-1.5 text-xs shrink-0">
          <select id="selAddPlatformPreset" onchange="onAddPlatformPresetChange()" class="rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
            <option value="yt_es">+ YouTube (ES · Spanish 4K)</option>
            <option value="yt_custom">+ YouTube (Custom Lang 4K)</option>
            <option value="vimeo">+ Vimeo (4K Master)</option>
            <option value="instagram">+ Instagram / Reels (9:16)</option>
            <option value="gdrive">+ Google Drive (4K Share)</option>
          </select>
          <input id="inpAddPlatformLang" type="text" maxlength="10" placeholder="ISO (e.g. tr)" class="hidden w-24 rounded-md border border-[var(--border)] bg-[var(--background)] px-2 py-1.5 text-xs font-mono" />
          <button type="button" onclick="addPlatformColumn()" class="px-2.5 py-1.5 rounded-md text-xs font-semibold border border-[var(--primary)] text-[var(--primary)] hover:bg-[var(--primary)] hover:text-[var(--primary-foreground)] transition">
            + Add Column
          </button>
        </div>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-left border-collapse text-xs">
          <thead id="platHead"></thead>
          <tbody id="platBody" class="divide-y divide-[var(--card-border)]"></tbody>
        </table>
      </div>
    </div>

      <!-- UNIFIED RECIPE -->
    <div id="recipeCard" class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-2">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span id="recipeHeaderLabel" class="text-xs font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">Director Recipe (Paste into Chat When Ready)</span>
        <div class="flex items-center gap-2">
          <span id="copyToast" class="text-xs font-semibold text-[var(--success)] hidden">Copied to clipboard!</span>
          <button type="button" onclick="copyRecipe()" class="px-2.5 py-1 rounded-md text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)] hover:opacity-90 transition">
            Copy Recipe
          </button>
        </div>
      </div>
      <pre id="recipePreview" onclick="selectRecipePre()" title="Click to highlight all, then press Cmd+C" class="select-all cursor-pointer text-xs font-mono text-[var(--code-foreground)] bg-[var(--background)] border border-[var(--border)] rounded-lg p-3 overflow-x-auto whitespace-pre-wrap"></pre>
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
          <button id="modalPrevBtn" onclick="stepModal(-1)" class="px-2.5 py-1 rounded border border-[var(--border)] text-xs font-mono hover:border-[var(--primary)]">◀ Prev</button>
          <button id="modalNextBtn" onclick="stepModal(1)" class="px-2.5 py-1 rounded border border-[var(--border)] text-xs font-mono hover:border-[var(--primary)]">Next ▶</button>
          <button onclick="closeModal()" class="px-2.5 py-1 rounded border border-[var(--border)] text-xs font-semibold hover:border-[var(--error)]">✕ Close</button>
        </div>
      </div>
      <div class="bg-black flex items-center justify-center min-h-[240px] max-h-[62vh]">
        <video id="modalVideo" controls playsinline class="hidden w-full max-h-[62vh]"></video>
        <img id="modalImage" alt="Preview" class="hidden w-full max-h-[62vh] object-contain" />
      </div>
      <div class="px-4 py-3 flex flex-wrap items-center justify-between gap-3 bg-[var(--card)] border-t border-[var(--card-border)]">
        <div id="modalSubtitle" class="text-xs text-[var(--muted-foreground)] flex-1 min-w-[180px]"></div>
        <button id="modalSelectBtn" onclick="selectFromModal()" class="px-3 py-1.5 rounded-md text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)]"></button>
      </div>
    </div>
  </div>

  <script>
    const SPEC = /*__SPEC_JSON__*/ {};
    const MEDIA_PACK = /*__MEDIA_PACK__*/ { thumbs: {}, clips: {}, music: {}, stills: {} };

    const STAGE = SPEC.stage || "creative"; // 'creative' | 'publish' | 'combined'
    const MUSIC_CANDIDATES = SPEC.music_candidates || [];
    const TREATMENT_GROUPS = SPEC.treatment_groups || [];
    const STILL_ITEMS = SPEC.stills || [];
    const SCENES = SPEC.scenes || [];
    const PLATFORMS = SPEC.platforms || [];
    const PACKAGING = Object.assign({ youtube_title_en: "", youtube_title_ru: "", localized_titles: {}, timeline_duration_s: 0, qa_summary: "", thumbnails: [] }, SPEC.packaging || {});
    PACKAGING.localized_titles = Object.assign({}, PACKAGING.localized_titles || {});
    const settings = Object.assign({
      primary_language: "en",
      subtitle_languages: ["en", "ua", "ru"],
      hud_mode: "auto",
      execution_flow: "pause_for_part2_and_filmcraft"
    }, SPEC.settings || {});
    if (!Array.isArray(settings.subtitle_languages)) {
      settings.subtitle_languages = ["en", "ua", "ru"];
    }

    const KNOWN_LANGUAGES = [
      { code: "en", short: "EN", name: "English", units: "Imperial mi/ft/mph", isDefaultSub: true },
      { code: "ua", short: "UA", name: "Ukrainian", units: "Metric · YT uk", isDefaultSub: true },
      { code: "ru", short: "RU", name: "Russian", units: "Metric km/m/km/h", isDefaultSub: true },
      { code: "es", short: "ES", name: "Spanish", units: "Metric · Español", isDefaultSub: false },
      { code: "tr", short: "TR", name: "Turkish", units: "Metric · Türkçe", isDefaultSub: false },
      { code: "de", short: "DE", name: "German", units: "Metric · Deutsch", isDefaultSub: false },
      { code: "fr", short: "FR", name: "French", units: "Metric · Français", isDefaultSub: false },
      { code: "it", short: "IT", name: "Italian", units: "Metric · Italiano", isDefaultSub: false }
    ];

    function getLangMeta(code) {
      const c = (code || "").trim().toLowerCase();
      const found = KNOWN_LANGUAGES.find(l => l.code === c);
      if (found) return found;
      return { code: c, short: c.toUpperCase(), name: c.toUpperCase(), units: "Metric", isDefaultSub: false };
    }

    function ensureSubtitleChecked(code) {
      const c = (code || "").trim().toLowerCase();
      if (!c || c === "none" || c === "music_only" || c === "__custom__") return;
      if (!settings.subtitle_languages.includes(c)) {
        settings.subtitle_languages.push(c);
      }
    }

    // Ensure initial primary VO language is automatically present in subtitles if voiced
    if (settings.primary_language && settings.primary_language !== "none") {
      ensureSubtitleChecked(settings.primary_language);
    }

    function renderPrimaryLangDropdown() {
      const sel = document.getElementById("selLang");
      if (!sel) return;
      const voCodes = ["en", "ru", "es", "ua", "tr"];
      const cur = (settings.primary_language || "en").toLowerCase();
      if (cur !== "none" && !voCodes.includes(cur)) {
        voCodes.push(cur);
      }
      const optsHtml = voCodes.map(c => {
        const m = getLangMeta(c);
        const unitTag = c === "en" ? "Imperial mi / ft / mph" : `Metric km / m / km/h${c === "ru" ? "" : " · One-Off"}`;
        return `<option value="${m.code}" ${cur === m.code ? "selected" : ""}>${m.name} (${m.short} · ${unitTag})</option>`;
      });
      optsHtml.push(`<option value="none" ${cur === "none" ? "selected" : ""}>No Voice-Over (Music + Live Ambience)</option>`);
      optsHtml.push(`<option value="__custom__">+ Custom VO Language (ISO code)...</option>`);
      sel.innerHTML = optsHtml.join("");
    }

    function onPrimaryLangSelectChange(val) {
      const box = document.getElementById("customVoLangBox");
      if (val === "__custom__") {
        if (box) {
          box.classList.remove("hidden");
          document.getElementById("inpCustomVoLang")?.focus();
        }
        return;
      }
      if (box) box.classList.add("hidden");
      settings.primary_language = val;
      ensureSubtitleChecked(val);
      renderSubtitleBars();
      renderExtraLocalizedTitles();
      renderPlatforms();
      updateCreativeSettings();
    }

    function applyCustomVoLang() {
      const inp = document.getElementById("inpCustomVoLang");
      const raw = (inp?.value || "").trim().toLowerCase().replace(/[^a-z0-9-]/g, "");
      if (!raw) return;
      settings.primary_language = raw;
      ensureSubtitleChecked(raw);
      if (inp) inp.value = "";
      document.getElementById("customVoLangBox")?.classList.add("hidden");
      renderPrimaryLangDropdown();
      renderSubtitleBars();
      renderExtraLocalizedTitles();
      renderPlatforms();
      updateSummaryAndRecipe();
    }

    function toggleSubtitleLang(code) {
      const c = (code || "").trim().toLowerCase();
      if (!c) return;
      const idx = settings.subtitle_languages.indexOf(c);
      if (idx >= 0) {
        settings.subtitle_languages.splice(idx, 1);
      } else {
        settings.subtitle_languages.push(c);
      }
      renderSubtitleBars();
      renderExtraLocalizedTitles();
      updateSummaryAndRecipe();
    }

    function addCustomSubtitleFromInput(inputId) {
      const inp = document.getElementById(inputId);
      const raw = (inp?.value || "").trim().toLowerCase().replace(/[^a-z0-9-]/g, "");
      if (!raw) return;
      ensureSubtitleChecked(raw);
      if (inp) inp.value = "";
      renderPrimaryLangDropdown();
      renderSubtitleBars();
      renderExtraLocalizedTitles();
      renderPlatforms();
      updateSummaryAndRecipe();
    }

    function resetDefaultSubtitles() {
      settings.subtitle_languages = ["en", "ua", "ru"];
      if (settings.primary_language && settings.primary_language !== "none") {
        ensureSubtitleChecked(settings.primary_language);
      }
      renderSubtitleBars();
      renderExtraLocalizedTitles();
      updateSummaryAndRecipe();
    }

    function renderSubtitleBars() {
      const allCodes = KNOWN_LANGUAGES.map(l => l.code);
      settings.subtitle_languages.forEach(c => {
        if (!allCodes.includes(c)) allCodes.push(c);
      });
      if (settings.primary_language && settings.primary_language !== "none" && !allCodes.includes(settings.primary_language)) {
        allCodes.push(settings.primary_language);
      }

      ["subtitlesBarCreative", "subtitlesBarPublish"].forEach(barId => {
        const bar = document.getElementById(barId);
        if (!bar) return;
        const inpId = barId + "_inp";
        const pillsHtml = allCodes.map(c => {
          const m = getLangMeta(c);
          const on = settings.subtitle_languages.includes(c);
          const cls = on
            ? "border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold"
            : "border-[var(--border)] bg-[var(--background)] text-[var(--muted-foreground)] hover:border-[var(--primary)] hover:text-[var(--foreground)]";
          return `<button type="button" onclick="toggleSubtitleLang('${c}')" class="px-2.5 py-1 rounded-md text-xs font-mono border transition ${cls}">${on ? "✓ " : "+ "}${m.short} · ${m.name}</button>`;
        }).join("");

        bar.innerHTML = `
          ${pillsHtml}
          <span class="inline-flex items-center gap-1 pl-1">
            <input id="${inpId}" type="text" maxlength="10" placeholder="+ ISO (pt, pl)" onkeydown="if(event.key==='Enter'){event.preventDefault();addCustomSubtitleFromInput('${inpId}');}" class="w-24 rounded-md border border-[var(--border)] bg-[var(--background)] px-2 py-1 text-xs font-mono" />
            <button type="button" onclick="addCustomSubtitleFromInput('${inpId}')" class="px-2 py-1 rounded-md text-xs font-semibold border border-[var(--border)] hover:border-[var(--primary)]">+ Add</button>
          </span>
        `;
      });
    }

    function isBrainstormText(s) {
      return /^\\s*brainstorm\\s*:/i.test(s || "");
    }

    function extractBrainstormPrompt(s) {
      return (s || "").replace(/^\\s*brainstorm\\s*:\\s*/i, "").trim() || "(open interactive brainstorm)";
    }

    function startBrainstormOnInput(inpId, handlerFn) {
      const el = document.getElementById(inpId);
      if (!el) return;
      const cur = (el.value || "").trim();
      if (!isBrainstormText(cur)) {
        el.value = cur ? `Brainstorm: ${cur}` : "Brainstorm: ";
      }
      el.focus();
      if (el.setSelectionRange) {
        const len = el.value.length;
        el.setSelectionRange(len, len);
      }
      if (handlerFn) handlerFn(el.value);
    }

    const IDEA_OPTIONS = Array.isArray(SPEC.controlling_idea_options) ? SPEC.controlling_idea_options : [];
    const EXISTING_IDEA = (SPEC.existing_controlling_idea || "").trim();
    let selectedIdeaId = SPEC.selected_controlling_idea_id || (IDEA_OPTIONS.length > 0 ? IDEA_OPTIONS[0].id : "__custom__");
    let activeControllingIdea = SPEC.controlling_idea || "";
    if (!activeControllingIdea && IDEA_OPTIONS.length > 0) {
      const foundOpt = IDEA_OPTIONS.find(o => o.id === selectedIdeaId) || IDEA_OPTIONS[0];
      selectedIdeaId = foundOpt.id;
      activeControllingIdea = foundOpt.idea;
    } else if (IDEA_OPTIONS.length > 0) {
      const matchOpt = IDEA_OPTIONS.find(o => o.id === selectedIdeaId || o.idea === activeControllingIdea);
      if (matchOpt) {
        selectedIdeaId = matchOpt.id;
        if (!SPEC.controlling_idea) activeControllingIdea = matchOpt.idea;
      } else {
        selectedIdeaId = "__custom__";
      }
    }

    function syncHeaderControllingIdea() {
      document.getElementById("hdrSubtitle").textContent = activeControllingIdea
        ? `Controlling Idea: ${activeControllingIdea}`
        : (SPEC.subtitle || "");
    }

    function pickLeaveIdeaAsIs() {
      if (!EXISTING_IDEA) return;
      selectedIdeaId = "leave_as_is";
      activeControllingIdea = EXISTING_IDEA;
      const ta = document.getElementById("inpCustomIdea");
      if (ta) ta.value = activeControllingIdea;
      syncHeaderControllingIdea();
      renderControllingIdeas();
      updateSummaryAndRecipe();
    }

    function renderControllingIdeas() {
      const grid = document.getElementById("ideaOptionsGrid");
      const ta = document.getElementById("inpCustomIdea");
      const badge = document.getElementById("activeIdeaBadge");
      const leaveBtn = document.getElementById("btnLeaveIdeaAsIs");
      if (leaveBtn) {
        leaveBtn.classList.toggle("hidden", !EXISTING_IDEA);
        leaveBtn.className = `${EXISTING_IDEA ? "" : "hidden "}px-2.5 py-1 rounded-md text-xs font-mono border transition ${
          selectedIdeaId === "leave_as_is"
            ? "border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold"
            : "border-[var(--border)] hover:border-[var(--primary)]"
        }`;
      }
      if (ta && ta.value !== activeControllingIdea) {
        ta.value = activeControllingIdea;
      }
      if (badge) {
        if (isBrainstormText(activeControllingIdea)) {
          badge.textContent = "💬 Interactive Brainstorm Requested";
        } else if (selectedIdeaId === "leave_as_is") {
          badge.textContent = "🔒 Leave As-Is";
        } else if (selectedIdeaId === "__custom__") {
          badge.textContent = "✏️ Custom / Edited";
        } else {
          const opt = IDEA_OPTIONS.find(o => o.id === selectedIdeaId);
          badge.textContent = opt ? `✓ ${opt.label}` : "";
        }
      }
      if (!grid) return;
      if (IDEA_OPTIONS.length === 0) {
        grid.classList.add("hidden");
        return;
      }
      grid.classList.remove("hidden");
      grid.innerHTML = "";
      IDEA_OPTIONS.forEach((opt) => {
        const isSel = selectedIdeaId === opt.id;
        const cascadeHint = formatIdeaCascadeHint(opt);
        const card = document.createElement("button");
        card.type = "button";
        card.onclick = () => pickControllingIdea(opt.id);
        card.className = `text-left rounded-lg border p-3 flex flex-col justify-between gap-2 transition ${
          isSel
            ? "border-[var(--primary)] ring-1 ring-[var(--primary)] bg-[var(--background)]"
            : "border-[var(--card-border)] hover:border-[var(--border)] opacity-85"
        }`;
        card.innerHTML = `
          <div class="space-y-1.5">
            <div class="flex items-start justify-between gap-2">
              <span class="text-xs font-semibold ${isSel ? "text-[var(--primary)]" : "text-[var(--foreground)]"}">${opt.label}</span>
              <input type="radio" name="controlling_idea_radio" ${isSel ? "checked" : ""} class="mt-0.5 accent-[var(--primary)] shrink-0" />
            </div>
            <p class="text-xs leading-relaxed text-[var(--foreground)]">${opt.idea}</p>
          </div>
          ${(opt.tone_note || cascadeHint) ? `
          <div class="space-y-1 pt-1 border-t border-[var(--card-border)]">
            ${opt.tone_note ? `<div class="text-xs font-mono text-[var(--muted-foreground)]">${opt.tone_note}</div>` : ""}
            ${cascadeHint ? `<div class="text-[11px] font-mono text-[var(--primary)]">${cascadeHint}</div>` : ""}
          </div>` : ""}
        `;
        const radio = card.querySelector("input[type='radio']");
        if (radio) {
          radio.value = opt.id;
          radio.onclick = (ev) => {
            ev.stopPropagation();
            pickControllingIdea(opt.id);
          };
          radio.onchange = () => pickControllingIdea(opt.id);
        }
        grid.appendChild(card);
      });
    }

    function pickControllingIdea(optId) {
      const opt = IDEA_OPTIONS.find(o => o.id === optId);
      if (!opt) return;
      selectedIdeaId = opt.id;
      activeControllingIdea = opt.idea;
      const ta = document.getElementById("inpCustomIdea");
      if (ta) ta.value = activeControllingIdea;
      syncHeaderControllingIdea();
      applyControllingIdeaCascade(opt, true);
      renderControllingIdeas();
      updateSummaryAndRecipe();
    }

    function selectIdea(optId) {
      pickControllingIdea(optId);
    }

    function onCustomIdeaInput(val) {
      activeControllingIdea = (val || "").trim();
      const exactMatch = IDEA_OPTIONS.find(o => o.idea.trim() === activeControllingIdea);
      selectedIdeaId = exactMatch ? exactMatch.id : "__custom__";
      syncHeaderControllingIdea();
      const badge = document.getElementById("activeIdeaBadge");
      if (badge) {
        if (isBrainstormText(activeControllingIdea)) {
          badge.textContent = "💬 Interactive Brainstorm Requested";
        } else if (EXISTING_IDEA && activeControllingIdea === EXISTING_IDEA) {
          selectedIdeaId = "leave_as_is";
          badge.textContent = "🔒 Leave As-Is";
        } else {
          badge.textContent = selectedIdeaId === "__custom__"
            ? "✏️ Custom / Edited"
            : `✓ ${exactMatch.label}`;
        }
      }
      // Update radio visual highlight without clobbering textarea cursor
      const grid = document.getElementById("ideaOptionsGrid");
      if (grid && IDEA_OPTIONS.length > 0) {
        Array.from(grid.children).forEach((el, idx) => {
          const opt = IDEA_OPTIONS[idx];
          const isSel = opt && selectedIdeaId === opt.id;
          el.className = `text-left rounded-lg border p-3 flex flex-col justify-between gap-2 transition ${
            isSel
              ? "border-[var(--primary)] ring-1 ring-[var(--primary)] bg-[var(--background)]"
              : "border-[var(--card-border)] hover:border-[var(--border)] opacity-85"
          }`;
          const r = el.querySelector("input[type='radio']");
          if (r) r.checked = Boolean(isSel);
        });
      }
      updateSummaryAndRecipe();
    }

    const stageLabels = {
      creative: "Cockpit Part 1 of 2 · Story, Scenes & Creative Audition",
      publish: "Cockpit Part 2 of 2 · Packaging, Thumbnails & Platform Release Matrix",
      combined: "Unified AGVS Cockpit · Part 1 Creative + Part 2 Publishing"
    };
    document.getElementById("hdrStagePill").textContent = stageLabels[STAGE] || stageLabels.creative;
    document.getElementById("hdrProject").textContent = SPEC.project_name || "";
    document.getElementById("hdrTitle").textContent = SPEC.title || SPEC.project_name || "";
    syncHeaderControllingIdea();

    const showCreative = (STAGE === "creative" || STAGE === "combined");
    const showPublish = (STAGE === "publish" || STAGE === "combined");

    document.getElementById("creativeTopControls").classList.toggle("hidden", !showCreative);
    document.getElementById("creativeCountsBox").classList.toggle("hidden", !showCreative);
    document.getElementById("mainCopyBtn").textContent = STAGE === "creative"
      ? "Copy Part 1 Creative Recipe"
      : STAGE === "publish"
        ? "Copy Part 2 Render & Publish Recipe"
        : "Copy Unified Recipe for Chat";

    if (showCreative) {
      renderPrimaryLangDropdown();
      document.getElementById("selHud").value = settings.hud_mode;
      document.getElementById("selFlow").value = settings.execution_flow;
      const tabIdea = document.getElementById("tab-idea");
      if (tabIdea) {
        tabIdea.textContent = IDEA_OPTIONS.length > 0 ? `Super Idea (${IDEA_OPTIONS.length})` : "Super Idea";
      }
      document.getElementById("tab-music").textContent = `Music (${MUSIC_CANDIDATES.length})`;
      document.getElementById("tab-treatments").textContent = `AI & Archival (${TREATMENT_GROUPS.length})`;
      document.getElementById("tab-stills").textContent = `Stills (${STILL_ITEMS.length})`;
      document.getElementById("tab-scenes").textContent = `Scene Matrix (${SCENES.length})`;
      if (TREATMENT_GROUPS.length === 0) document.getElementById("tab-treatments").classList.add("hidden");
    }
    renderSubtitleBars();

    const sceneState = SCENES.map(sc => {
      const dt = sc.default_tier || "medium";
      return { enabled: Boolean(sc[dt] && sc[dt].s > 0), tier: dt };
    });
    let currentPresetName = "Medium · Recommended";
    let currentTab = "all";
    let playingMusicId = null;
    let modalContext = null; // { group: 'scenes'|'stills'|'treatment'|'thumbs', gIdx?: number, index: number }

    const IDEA_HAS_LINKED_TREATMENTS = IDEA_OPTIONS.some(
      o => o && o.linked_treatments && typeof o.linked_treatments === "object" && Object.keys(o.linked_treatments).length > 0
    );
    const IDEA_HAS_DROP_SCENES = IDEA_OPTIONS.some(
      o => o && Array.isArray(o.drop_scenes) && o.drop_scenes.length > 0
    );
    const IDEA_HAS_SCENE_TIER = IDEA_OPTIONS.some(
      o => o && typeof o.scene_tier === "string" && ["short", "medium", "full"].includes(o.scene_tier)
    );
    const IDEA_HAS_CASCADE = IDEA_HAS_LINKED_TREATMENTS || IDEA_HAS_DROP_SCENES || IDEA_HAS_SCENE_TIER;

    const LINKED_TREATMENT_DEFAULTS = {};
    IDEA_OPTIONS.forEach(o => {
      if (o && o.linked_treatments && typeof o.linked_treatments === "object") {
        Object.keys(o.linked_treatments).forEach(gid => {
          if (!(gid in LINKED_TREATMENT_DEFAULTS)) {
            const grp = TREATMENT_GROUPS.find(g => g.group_id === gid);
            if (grp) LINKED_TREATMENT_DEFAULTS[gid] = grp.selected_option_id;
          }
        });
      }
    });

    function formatIdeaCascadeHint(opt) {
      if (!opt || !IDEA_HAS_CASCADE) return "";
      const parts = [];
      if (typeof opt.scene_tier === "string" && ["short", "medium", "full"].includes(opt.scene_tier)) {
        parts.push(`tier → ${opt.scene_tier}`);
      }
      const drops = Array.isArray(opt.drop_scenes) ? opt.drop_scenes.filter(Boolean) : [];
      if (drops.length > 0) {
        parts.push(`unchecks ${drops.join(", ")}`);
      } else if (IDEA_HAS_DROP_SCENES && SCENES.length > 0) {
        parts.push(`keeps all ${SCENES.length} scenes`);
      }
      const lt = (opt.linked_treatments && typeof opt.linked_treatments === "object") ? opt.linked_treatments : {};
      const ltKeys = Object.keys(lt);
      if (ltKeys.length > 0) {
        parts.push(`syncs ${ltKeys.length === 1 ? "linked visual choice" : `${ltKeys.length} visual choices`}`);
      }
      return parts.length > 0 ? `⚡ Auto-syncs: ${parts.join(" • ")}` : "";
    }

    function syncCurrentPresetName() {
      const presetLabels = {
        short: "Short · YT Performance",
        medium: "Medium · Recommended",
        full: "Full Set · Documentary"
      };
      for (const k of ["short", "medium", "full"]) {
        const matches = SCENES.length > 0 && SCENES.every((sc, i) => {
          const wantOn = Boolean(sc[k] && sc[k].s > 0);
          return sceneState[i].enabled === wantOn && (!wantOn || sceneState[i].tier === k);
        });
        if (matches) {
          currentPresetName = presetLabels[k];
          return;
        }
      }
      currentPresetName = "Custom Mix";
    }

    function applyControllingIdeaCascade(opt, shouldRender = true) {
      if (!opt || !IDEA_HAS_CASCADE) return;
      const lt = (opt.linked_treatments && typeof opt.linked_treatments === "object") ? opt.linked_treatments : {};
      Object.keys(LINKED_TREATMENT_DEFAULTS).forEach(gid => {
        const targetOptId = lt[gid] || LINKED_TREATMENT_DEFAULTS[gid];
        const grp = TREATMENT_GROUPS.find(g => g.group_id === gid);
        if (grp && targetOptId && (grp.options.length === 0 || grp.options.some(o => o.id === targetOptId))) {
          grp.selected_option_id = targetOptId;
        }
      });
      Object.entries(lt).forEach(([gid, targetOptId]) => {
        const grp = TREATMENT_GROUPS.find(g => g.group_id === gid);
        if (grp && targetOptId && (grp.options.length === 0 || grp.options.some(o => o.id === targetOptId))) {
          grp.selected_option_id = targetOptId;
        }
      });

      const tierOverride = (typeof opt.scene_tier === "string" && ["short", "medium", "full"].includes(opt.scene_tier))
        ? opt.scene_tier
        : null;
      const dropSet = new Set(Array.isArray(opt.drop_scenes) ? opt.drop_scenes : []);
      SCENES.forEach((sc, i) => {
        if (tierOverride && sc[tierOverride]) {
          sceneState[i].tier = tierOverride;
        } else if (IDEA_HAS_SCENE_TIER && !tierOverride) {
          const dt = sc.default_tier || "medium";
          if (sc[dt]) sceneState[i].tier = dt;
        }
        if (dropSet.has(sc.id)) {
          sceneState[i].enabled = false;
        } else {
          if (!sc[sceneState[i].tier] || sc[sceneState[i].tier].s === 0) {
            const dt = sc.default_tier || "medium";
            if (sc[dt] && sc[dt].s > 0) sceneState[i].tier = dt;
            else if (sc.medium && sc.medium.s > 0) sceneState[i].tier = "medium";
            else if (sc.full && sc.full.s > 0) sceneState[i].tier = "full";
            else if (sc.short && sc.short.s > 0) sceneState[i].tier = "short";
          }
          sceneState[i].enabled = Boolean(sc[sceneState[i].tier] && sc[sceneState[i].tier].s > 0);
        }
      });
      syncCurrentPresetName();

      if (shouldRender) {
        renderTreatments();
        renderScenes();
        renderPlatforms();
      }
    }

    function fmtTime(sec) {
      const n = Math.round(sec || 0);
      if (n <= 0) return "0s";
      const m = Math.floor(n / 60);
      const s = n % 60;
      return m > 0 ? `${m}m ${String(s).padStart(2, "0")}s` : `${s}s`;
    }

    function activeMovieDurationSec() {
      if (STAGE === "publish" && (PACKAGING.timeline_duration_s || SPEC.timeline_duration_s || 0) > 0) {
        return PACKAGING.timeline_duration_s || SPEC.timeline_duration_s;
      }
      if (SCENES.length > 0) {
        return SCENES.reduce((acc, sc, i) => acc + (sceneState[i].enabled ? sc[sceneState[i].tier].s : 0), 0);
      }
      return PACKAGING.timeline_duration_s || SPEC.timeline_duration_s || 0;
    }

    const NATIVE_4K_MB_PER_SEC = 5.75; // ~48 Mbps FilmCraft Adaptive High Bitrate 4K VideoToolbox (~1,051 MiB @ 184s)
    const HD_1080P_MB_PER_SEC = 1.45;  // ~12 Mbps 1080p export (~266 MiB @ 184s; adaptive-capped <= 925 MiB on long films)
    const VERTICAL_9X16_MB_PER_SEC = 1.85;
    const MIN_CLEAN_4K_CAP_MBPS = 20.0; // Broadcast-clean 4K 30fps floor (~390s / 6m30s under ~946 MiB)
    const MAX_4K_CAP_MBPS = 42;
    const CAP_TARGET_RATIO = 0.965;     // 980 * 0.965 = ~946 MiB (~992 MB decimal, matching flickr_pub.py)

    function fmtMb(mb) {
      return Math.round(mb || 0).toLocaleString("en-US");
    }

    function estimateFileSizeMb(durSec, resKey) {
      const actual4k = Number(PACKAGING.actual_4k_size_mb || SPEC.actual_4k_size_mb || 0);
      if (resKey === "4k_uhd") {
        if (actual4k > 0) {
          const baseDur = Number(PACKAGING.timeline_duration_s || SPEC.timeline_duration_s || 0);
          if (STAGE === "publish" || baseDur <= 0 || !durSec || Math.abs(durSec - baseDur) < 0.5) {
            return Math.max(1, Math.round(actual4k));
          }
          return Math.max(1, Math.round(actual4k * (durSec / baseDur)));
        }
        if (!durSec || durSec <= 0) return 0;
        return Math.max(1, Math.round(durSec * NATIVE_4K_MB_PER_SEC));
      }
      if (!durSec || durSec <= 0) return 0;
      if (resKey === "9x16_vertical") return Math.max(1, Math.round(durSec * VERTICAL_9X16_MB_PER_SEC));
      return Math.min(925, Math.max(1, Math.round(durSec * HD_1080P_MB_PER_SEC)));
    }

    function evaluate4kCapRegime(durSec, maxSizeMb) {
      const estNative4kMb = estimateFileSizeMb(durSec, "4k_uhd");
      if (!maxSizeMb || estNative4kMb <= 0) {
        return { regime: "uncapped", estNative4kMb, cappedMb: estNative4kMb, capMbps: 0, fits4k: true };
      }
      if (estNative4kMb <= maxSizeMb) {
        return { regime: "native_fits", estNative4kMb, cappedMb: estNative4kMb, capMbps: 0, fits4k: true };
      }
      const capTargetMb = Math.max(1, Math.round(maxSizeMb * CAP_TARGET_RATIO));
      const rawCapMbps = durSec > 0 ? ((capTargetMb * 8.388608) / durSec) - 0.32 : 0;
      if (rawCapMbps >= MIN_CLEAN_4K_CAP_MBPS) {
        const displayMbps = Math.min(MAX_4K_CAP_MBPS, Math.max(20, Math.round(rawCapMbps)));
        const effCappedMb = Math.min(
          capTargetMb,
          Math.max(1, Math.round(((displayMbps + 0.32) * durSec) / 8.388608))
        );
        return {
          regime: "rate_capped_fits",
          estNative4kMb,
          cappedMb: effCappedMb,
          capMbps: displayMbps,
          rawCapMbps,
          fits4k: true
        };
      }
      return {
        regime: "too_long_for_4k",
        estNative4kMb,
        cappedMb: capTargetMb,
        capMbps: Math.max(1, Math.round(rawCapMbps)),
        rawCapMbps,
        fits4k: false
      };
    }

    function syncAutoPlatformResolutions() {
      const durSec = activeMovieDurationSec();
      const est4kMb = estimateFileSizeMb(durSec, "4k_uhd");
      if (est4kMb <= 0) return;
      PLATFORMS.forEach(p => {
        if (
          p.max_size_mb &&
          p.auto_resolution_by_cap !== false &&
          !p._userPinnedRes &&
          (p.resolution === "4k_uhd" || p.resolution === "1080p_hd")
        ) {
          const reg = evaluate4kCapRegime(durSec, p.max_size_mb);
          p.resolution = reg.fits4k ? "4k_uhd" : "1080p_hd";
        }
      });
    }

    function updateCreativeSettings() {
      const selVal = document.getElementById("selLang")?.value;
      if (selVal && selVal !== "__custom__") {
        settings.primary_language = selVal;
      }
      settings.hud_mode = document.getElementById("selHud").value;
      settings.execution_flow = document.getElementById("selFlow").value;
      applyVisibilityRules();
      renderPlatforms();
      updateSummaryAndRecipe();
    }

    function setTab(tab) {
      currentTab = tab;
      ["all", "idea", "music", "treatments", "stills", "scenes"].forEach(t => {
        const btn = document.getElementById("tab-" + t);
        if (!btn) return;
        btn.className = t === tab
          ? "px-3 py-1 rounded-md text-xs font-semibold border border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)]"
          : "px-3 py-1 rounded-md text-xs font-medium border border-[var(--border)]";
      });
      applyVisibilityRules();
    }

    function applyVisibilityRules() {
      const hasIdeaBlock = Boolean(activeControllingIdea || IDEA_OPTIONS.length > 0 || showCreative);
      document.getElementById("sec-idea").classList.toggle("hidden", !showCreative || (currentTab !== "all" && currentTab !== "idea") || !hasIdeaBlock);
      document.getElementById("sec-music").classList.toggle("hidden", !showCreative || (currentTab !== "all" && currentTab !== "music") || MUSIC_CANDIDATES.length === 0);
      document.getElementById("sec-treatments").classList.toggle("hidden", !showCreative || (currentTab !== "all" && currentTab !== "treatments") || TREATMENT_GROUPS.length === 0);
      document.getElementById("sec-stills").classList.toggle("hidden", !showCreative || (currentTab !== "all" && currentTab !== "stills") || STILL_ITEMS.length === 0);
      document.getElementById("sec-scenes").classList.toggle("hidden", !showCreative || (currentTab !== "all" && currentTab !== "scenes") || SCENES.length === 0);

      const wantAutopilotPlatforms = showCreative && settings.execution_flow === "autopilot_end_to_end";
      document.getElementById("sec-packaging").classList.toggle("hidden", !showPublish);
      document.getElementById("sec-platforms").classList.toggle("hidden", !(showPublish || wantAutopilotPlatforms) || PLATFORMS.length === 0);
    }

    // --- Audio Player ---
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
      const sb = document.getElementById("stopAudioBtn");
      if (sb) sb.classList.add("hidden");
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
      const grid = document.getElementById("musicGrid");
      if (!grid) return;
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

    // --- Side-by-Side Visual Archival & AI Treatment Examples ---
    function pickTreatmentOption(gIdx, optId) {
      TREATMENT_GROUPS[gIdx].selected_option_id = optId;
      renderTreatments();
      updateSummaryAndRecipe();
    }

    function onTreatmentNoteInput(gIdx, val) {
      TREATMENT_GROUPS[gIdx].custom_note = (val || "").trim();
      updateSummaryAndRecipe();
    }

    function startTreatmentBrainstorm(gIdx) {
      const inpId = "inpTgNote_" + gIdx;
      startBrainstormOnInput(inpId, (v) => onTreatmentNoteInput(gIdx, v));
    }

    function renderTreatments() {
      const wrap = document.getElementById("treatmentsContainer");
      if (!wrap) return;
      wrap.innerHTML = "";
      TREATMENT_GROUPS.forEach((grp, gIdx) => {
        const box = document.createElement("div");
        box.className = "rounded-lg border border-[var(--border)] bg-[var(--background)] p-3.5 space-y-2.5";
        const colsHtml = grp.options.map((opt, oIdx) => {
          const isSel = grp.selected_option_id === opt.id;
          const thumbB64 = MEDIA_PACK.thumbs[opt.id] || MEDIA_PACK.stills[opt.id] || "";
          const hasMedia = opt.kind !== "none" && (thumbB64 || MEDIA_PACK.clips[opt.id]);
          const borderCls = isSel
            ? "border-[var(--primary)] ring-1 ring-[var(--primary)] bg-[var(--card)]"
            : "border-[var(--border)] bg-[var(--card)] opacity-80 hover:opacity-100";
          return `
            <div class="rounded-lg border ${borderCls} overflow-hidden flex flex-col justify-between transition">
              ${hasMedia ? `
              <div onclick="openModal('treatment', ${oIdx}, ${gIdx})" class="relative aspect-video bg-black cursor-pointer group overflow-hidden">
                ${thumbB64 ? `<img src="data:image/jpeg;base64,${thumbB64}" alt="${opt.label}" class="w-full h-full object-cover group-hover:scale-105 transition" />` : ""}
                <span class="absolute bottom-1.5 right-1.5 px-1.5 py-0.5 rounded bg-black/75 text-white text-xs font-mono">
                  ${opt.kind === "video" ? "▶ Play Example" : "🔍 Zoom Example"}
                </span>
              </div>` : `
              <div onclick="pickTreatmentOption(${gIdx}, '${opt.id}')" class="aspect-video bg-[var(--sidebar)] flex items-center justify-center text-xs font-mono text-[var(--muted-foreground)] cursor-pointer px-3 text-center">
                No Cutaway Overlay (Keep Road Video)
              </div>`}
              <label onclick="pickTreatmentOption(${gIdx}, '${opt.id}')" class="p-2.5 space-y-1 cursor-pointer block">
                <div class="flex items-center gap-2">
                  <input type="radio" name="tg_${grp.group_id}" ${isSel ? "checked" : ""} class="accent-[var(--primary)]" />
                  <span class="text-xs font-semibold ${isSel ? "text-[var(--primary)]" : ""}">${opt.label}</span>
                </div>
                <div class="text-xs text-[var(--muted-foreground)] leading-snug pl-5">${opt.desc}</div>
              </label>
            </div>
          `;
        }).join("");

        box.innerHTML = `
          <div class="flex flex-wrap items-baseline justify-between gap-2">
            <div>
              <span class="text-xs font-mono font-bold text-[var(--primary)] mr-1.5">${grp.scene_ref || grp.group_id}</span>
              <span class="text-xs font-semibold">${grp.title}</span>
            </div>
            <div class="flex items-center gap-2">
              ${grp.prompt_note ? `<span class="text-xs text-[var(--muted-foreground)]">${grp.prompt_note}</span>` : ""}
              <button type="button" onclick="startTreatmentBrainstorm(${gIdx})" class="px-2 py-0.5 rounded border border-[var(--primary)] text-[var(--primary)] text-xs font-semibold hover:bg-[var(--primary)] hover:text-[var(--primary-foreground)] transition">💬 Brainstorm…</button>
            </div>
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">${colsHtml}</div>
          <div class="pt-1">
            <input id="inpTgNote_${gIdx}" type="text" value="${(grp.custom_note || "").replace(/"/g, "&quot;")}" oninput="onTreatmentNoteInput(${gIdx}, this.value)" placeholder="Optional custom tweak or 'Brainstorm: try tighter crop / different style...'" class="w-full rounded-md border border-[var(--border)] bg-[var(--card)] px-2.5 py-1.5 text-xs" />
          </div>
        `;
        wrap.appendChild(box);
      });
    }

    // --- Stills Gallery ---
    function toggleSelectStill(idx, ev) {
      if (ev) ev.stopPropagation();
      STILL_ITEMS[idx].selected = !STILL_ITEMS[idx].selected;
      renderStills();
      updateSummaryAndRecipe();
    }

    function renderStills() {
      const grid = document.getElementById("stillsGrid");
      if (!grid) return;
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

    // --- Part 2 Packaging & Orthogonal Platform Columns ---
    function stripUnclosedClause(str, minPrefix = 10) {
      let s = (str || "").trim().replace(/[\\s·\\-—–,:;]+$/, "");
      const pairs = [["(", ")"], ["[", "]"], ["«", "»"], ["\\u201c", "\\u201d"]];
      let changed = true;
      while (changed && s) {
        changed = false;
        for (const [op, cl] of pairs) {
          const lo = s.lastIndexOf(op);
          const lc = s.lastIndexOf(cl);
          if (lo > lc) {
            s = (lo >= minPrefix ? s.slice(0, lo) : (s.slice(0, lo) + s.slice(lo + 1))).trim().replace(/[\\s·\\-—–,:;]+$/, "");
            changed = true;
            break;
          }
        }
        if (!changed && ((s.match(/"/g) || []).length % 2 === 1)) {
          const lq = s.lastIndexOf('"');
          s = (lq >= minPrefix && lq < s.length - 1 ? s.slice(0, lq) : (s.slice(0, lq) + s.slice(lq + 1))).trim().replace(/[\\s·\\-—–,:;]+$/, "");
          changed = true;
        }
      }
      return s;
    }

    function deriveStravaTitle(ytTitle) {
      let s = (ytTitle || "")
        .replace(/^\\d{4}-\\d{2}-\\d{2}\\s*[·\\-–—]\\s*/, "")
        .replace(/\\s*\\|\\s*[^|]+$/, "")
        .replace(/\\s*\\(\\d+(?:[.,]\\d+)?\\s*(?:mi|km|миль|км)[^)]*\\)\\s*$/i, "")
        .trim()
        .replace(/[\\s·\\-—–,:]+$/, "");
      if (s.length <= 52) return s || "—";

      const mParen = s.match(/^(.+?)\\s*([\\(\\[])([^()\\[\\]]+)([\\)\\]])$/);
      if (mParen) {
        const head = mParen[1].trim().replace(/[\\s·\\-—–,:]+$/, "");
        let inner = mParen[3].trim()
          .replace(/\\bwithout\\s+going\\s+/i, m => (m[0] === "W" ? "Without " : "without "))
          .replace(/\\bwithout\\s+having\\s+to\\s+/i, m => (m[0] === "W" ? "Without " : "without "))
          .replace(/\\bfirst\\s+time\\s+ever\\b/i, m => (m[0] === "F" ? "First Time" : "first time"))
          .replace(/\\bmiles\\s+per\\s+hour\\b/i, "MPH");
        const compact = `${head} ${mParen[2]}${inner}${mParen[4]}`;
        if (compact.length <= 52) return compact;
        if (head.length >= 8 && head.length <= 52) return head;
      }

      const mLoc = s.match(/^(.{14,}?)\\s+in\\s+[A-Z][A-Za-z]+(?:\\s+[A-Z][A-Za-z]+){0,2}$/);
      if (mLoc && mLoc[1].trim().length <= 52) return mLoc[1].trim().replace(/[\\s·\\-—–,:]+$/, "");

      for (const sep of [" — ", " – ", ": ", " · "]) {
        if (s.includes(sep)) {
          const head = stripUnclosedClause(s.split(sep)[0], 8);
          if (head.length >= 12 && head.length <= 52) return head;
          if (head.length > 52) { s = head; break; }
        }
      }

      s = s.slice(0, 53).replace(/\\s+\\S*$/, "").trim();
      s = stripUnclosedClause(s, 8).replace(/\\s+(?:&|and|with|in|on|at|for|to|of|from|the|a|an)$/i, "").trim();
      return stripUnclosedClause(s, 8) || "—";
    }

    function deriveTightChatTitle(projName, ytTitle) {
      const m = (projName || "").match(/^(20\\d{2}-\\d{2}-\\d{2})/);
      const dt = m ? m[1] : "2026-12-21";
      let s = (ytTitle || "").replace(/\\s*\\|\\s*[^|]+$/, "").trim();
      if (s.length > 36) {
        let cut = "";
        [", ", " & ", ": ", " - ", " — ", " – ", " (", " ["].forEach(sep => {
          const idx = s.lastIndexOf(sep, 36);
          if (idx >= 8 && idx > cut.length) cut = s.slice(0, idx);
        });
        s = cut || s.slice(0, 37).replace(/\\s+\\S*$/, "");
        s = stripUnclosedClause(s, 8);
      }
      return `${dt} ${s}`.trim();
    }

    let stravaTitleLockedCustom = Boolean((PACKAGING.strava_title && PACKAGING.strava_title.trim()) || PACKAGING.strava_title_mode === "leave_as_is");

    function renderUniversalChoicePills(containerId, optionsArr, existingVal, currentVal, onPickFn, isLeaveAsIsActive) {
      const box = document.getElementById(containerId);
      if (!box) return;
      const opts = Array.isArray(optionsArr) ? optionsArr : [];
      const ex = (existingVal || "").trim();
      if (opts.length === 0 && !ex) {
        box.classList.add("hidden");
        return;
      }
      box.classList.remove("hidden");
      box.innerHTML = "";
      if (ex) {
        const isSel = Boolean(isLeaveAsIsActive) || (!isBrainstormText(currentVal) && (currentVal || "").trim() === ex && Boolean(isLeaveAsIsActive));
        const exBtn = document.createElement("button");
        exBtn.type = "button";
        exBtn.onclick = () => onPickFn("__leave_as_is__", ex);
        exBtn.className = `text-left px-2.5 py-1 rounded-lg border text-xs transition ${
          isSel
            ? "border-[var(--primary)] ring-1 ring-[var(--primary)] bg-[var(--background)] text-[var(--primary)] font-semibold"
            : "border-[var(--border)] bg-[var(--background)] hover:border-[var(--primary)]"
        }`;
        const shortEx = ex.length > 46 ? ex.slice(0, 45) + "…" : ex;
        exBtn.textContent = `${isSel ? "✓ " : ""}🔒 Leave As-Is: "${shortEx}"`;
        exBtn.title = `Keep existing untouched: ${ex}`;
        box.appendChild(exBtn);
      }
      opts.forEach((optText, idx) => {
        const cleanOpt = (optText || "").trim();
        const isSel = !isLeaveAsIsActive && (currentVal || "").trim() === cleanOpt;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.onclick = () => onPickFn(idx, cleanOpt);
        btn.className = `text-left px-2.5 py-1 rounded-lg border text-xs transition ${
          isSel
            ? "border-[var(--primary)] ring-1 ring-[var(--primary)] bg-[var(--background)] text-[var(--primary)] font-semibold"
            : "border-[var(--border)] bg-[var(--background)] hover:border-[var(--primary)]"
        }`;
        const shortLbl = cleanOpt.length > 62 ? cleanOpt.slice(0, 61) + "…" : cleanOpt;
        btn.textContent = `${isSel ? "✓ " : ""}#${idx + 1}: ${shortLbl}`;
        btn.title = cleanOpt;
        box.appendChild(btn);
      });
    }

    function renderAllPackagingPills() {
      renderUniversalChoicePills(
        "ytEnOptionPills",
        PACKAGING.youtube_title_en_options,
        PACKAGING.existing_youtube_title_en,
        PACKAGING.youtube_title_en,
        (modeOrIdx, val) => {
          PACKAGING.youtube_title_en = val;
          const inp = document.getElementById("inpYtTitleEn");
          if (inp) inp.value = val;
          updatePackaging();
        },
        PACKAGING.existing_youtube_title_en && PACKAGING.youtube_title_en === PACKAGING.existing_youtube_title_en
      );
      renderUniversalChoicePills(
        "ytRuOptionPills",
        PACKAGING.youtube_title_ru_options,
        PACKAGING.existing_youtube_title_ru,
        PACKAGING.youtube_title_ru,
        (modeOrIdx, val) => {
          PACKAGING.youtube_title_ru = val;
          const inp = document.getElementById("inpYtTitleRu");
          if (inp) inp.value = val;
          updatePackaging();
        },
        PACKAGING.existing_youtube_title_ru && PACKAGING.youtube_title_ru === PACKAGING.existing_youtube_title_ru
      );
      if (PACKAGING.has_strava_activity === false) return;
      renderUniversalChoicePills(
        "stravaTitlePills",
        PACKAGING.strava_title_options,
        PACKAGING.existing_strava_title,
        PACKAGING.strava_title,
        (modeOrIdx, val) => {
          stravaTitleLockedCustom = true;
          if (modeOrIdx === "__leave_as_is__") {
            PACKAGING.strava_title_mode = "leave_as_is";
            PACKAGING.strava_title = val;
          } else {
            PACKAGING.strava_title_mode = "custom_or_option";
            PACKAGING.strava_title = val;
          }
          const inp = document.getElementById("inpStravaTitle");
          if (inp) inp.value = PACKAGING.strava_title;
          renderAllPackagingPills();
          updateStravaCounter();
          updateSummaryAndRecipe();
        },
        PACKAGING.strava_title_mode === "leave_as_is"
      );
      renderUniversalChoicePills(
        "stravaTeaserPills",
        PACKAGING.strava_teaser_options,
        PACKAGING.existing_strava_teaser,
        PACKAGING.strava_story_teaser,
        (modeOrIdx, val) => {
          PACKAGING.strava_story_teaser = val === "(No teaser — YouTube link only)" ? "" : val;
          const ta = document.getElementById("inpStravaTeaser");
          if (ta) ta.value = PACKAGING.strava_story_teaser;
          renderAllPackagingPills();
          updateSummaryAndRecipe();
        },
        PACKAGING.existing_strava_teaser && PACKAGING.strava_story_teaser === PACKAGING.existing_strava_teaser
      );
    }

    function syncStravaFromYoutube() {
      stravaTitleLockedCustom = false;
      PACKAGING.strava_title_mode = "sync_youtube";
      const autoTitle = deriveStravaTitle(PACKAGING.youtube_title_en || SPEC.title || "");
      PACKAGING.strava_title = autoTitle === "—" ? "" : autoTitle;
      const inp = document.getElementById("inpStravaTitle");
      if (inp) inp.value = PACKAGING.strava_title;
      renderAllPackagingPills();
      updateStravaCounter();
      updateSummaryAndRecipe();
    }

    function onStravaTitleInput(val) {
      const trimmed = (val || "").trim();
      stravaTitleLockedCustom = Boolean(trimmed);
      PACKAGING.strava_title = trimmed;
      if (PACKAGING.existing_strava_title && trimmed === PACKAGING.existing_strava_title.trim()) {
        PACKAGING.strava_title_mode = "leave_as_is";
      } else {
        PACKAGING.strava_title_mode = "custom_or_option";
      }
      renderAllPackagingPills();
      updateStravaCounter();
      updateSummaryAndRecipe();
    }

    function onStravaTeaserInput(val) {
      PACKAGING.strava_story_teaser = (val || "").trim();
      renderAllPackagingPills();
      updateSummaryAndRecipe();
    }

    function updateStravaCounter() {
      const stLenEl = document.getElementById("stravaTitleLen");
      const badgeEl = document.getElementById("stravaModeBadge");
      const val = (PACKAGING.strava_title || "").trim();
      if (stLenEl) {
        stLenEl.textContent = `${val.length} / 95`;
        stLenEl.className = `font-mono ${val.length > 95 ? "text-[var(--error)] font-bold" : "text-[var(--muted-foreground)]"}`;
      }
      if (badgeEl) {
        if (isBrainstormText(val)) {
          badgeEl.textContent = "💬 Interactive Brainstorm Requested in Chat";
        } else if (PACKAGING.strava_title_mode === "leave_as_is") {
          badgeEl.textContent = "🔒 Leave As-Is (Original Strava ride title will NOT be overwritten)";
        } else if (PACKAGING.strava_title_mode === "sync_youtube") {
          badgeEl.textContent = "↺ Auto-synced from YouTube title";
        } else {
          badgeEl.textContent = "";
        }
      }
    }

    function initPackaging() {
      const hasStrava = PACKAGING.has_strava_activity !== false;
      const stravaSec = document.getElementById("stravaPackagingSection");
      if (stravaSec) stravaSec.classList.toggle("hidden", !hasStrava);
      const sec5H = document.getElementById("sec5Heading");
      const sec5S = document.getElementById("sec5Sub");
      if (!hasStrava) {
        if (sec5H) sec5H.textContent = "Title, 3-Surface Sync Preview & Composite Thumbnails";
        if (sec5S) sec5S.innerHTML = 'Edit the primary title once — tight Antigravity chat sidebar name and Finder <code class="text-[var(--code-foreground)]">.webloc</code> stay synchronized automatically.';
      }
      const enInp = document.getElementById("inpYtTitleEn");
      const ruInp = document.getElementById("inpYtTitleRu");
      if (enInp) enInp.value = PACKAGING.youtube_title_en || SPEC.title || "";
      if (ruInp) ruInp.value = PACKAGING.youtube_title_ru || "";
      if (hasStrava && !PACKAGING.strava_title && PACKAGING.strava_title_mode !== "leave_as_is") {
        const opts = Array.isArray(PACKAGING.strava_title_options) ? PACKAGING.strava_title_options : [];
        if (opts.length > 0) {
          PACKAGING.strava_title = opts[0].trim();
          stravaTitleLockedCustom = true;
        } else if (PACKAGING.existing_strava_title) {
          PACKAGING.strava_title = PACKAGING.existing_strava_title.trim();
          PACKAGING.strava_title_mode = "leave_as_is";
          stravaTitleLockedCustom = true;
        } else {
          const autoTitle = deriveStravaTitle(PACKAGING.youtube_title_en || SPEC.title || "");
          PACKAGING.strava_title = autoTitle === "—" ? "" : autoTitle;
        }
      } else if (PACKAGING.strava_title_mode === "leave_as_is" && PACKAGING.existing_strava_title && !PACKAGING.strava_title) {
        PACKAGING.strava_title = PACKAGING.existing_strava_title.trim();
      }
      const stInp = document.getElementById("inpStravaTitle");
      if (stInp) stInp.value = PACKAGING.strava_title || "";
      const teaserInp = document.getElementById("inpStravaTeaser");
      if (teaserInp) teaserInp.value = PACKAGING.strava_story_teaser || "";
      if (PACKAGING.qa_summary) {
        const qb = document.getElementById("qaBadge");
        qb.textContent = PACKAGING.qa_summary;
        qb.classList.remove("hidden");
      }
      const tr = document.getElementById("thumbsRow");
      if (tr) {
        tr.innerHTML = "";
        (PACKAGING.thumbnails || []).forEach((th, idx) => {
          const b64 = MEDIA_PACK.thumbs[th.id] || MEDIA_PACK.stills[th.id] || "";
          const div = document.createElement("div");
          div.onclick = () => openModal("thumbs", idx);
          div.className = "rounded-lg border border-[var(--border)] overflow-hidden cursor-pointer bg-black relative group aspect-video";
          div.innerHTML = `
            ${b64 ? `<img src="data:image/jpeg;base64,${b64}" alt="${th.label}" class="w-full h-full object-cover group-hover:scale-105 transition" />` : ""}
            <span class="absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded bg-black/75 text-white text-xs font-mono">${th.label}</span>
            <span class="absolute bottom-1.5 right-1.5 px-1.5 py-0.5 rounded bg-black/75 text-white text-xs font-mono">${th.qa_passed ? "P0 QA ✅ • 🔍" : "🔍 Zoom"}</span>
          `;
          tr.appendChild(div);
        });
      }
      renderAllPackagingPills();
      updateStravaCounter();
      renderExtraLocalizedTitles();
      updatePackaging();
    }

    function activeExtraTitleLanguages() {
      const extra = [];
      const addIfExtra = (c) => {
        const k = (c || "").trim().toLowerCase();
        // EN & RU already have dedicated primary boxes above; UA auto-localizes unless UA is primary VO or explicitly populated
        if (!k || k === "en" || k === "ru" || k === "none" || k === "music_only") return;
        if (k === "ua" && settings.primary_language !== "ua" && !PACKAGING.localized_titles.ua && !PLATFORMS.some(p => p.enabled && p.audio_track === "ua")) return;
        if (!extra.includes(k)) extra.push(k);
      };
      addIfExtra(settings.primary_language);
      settings.subtitle_languages.forEach(addIfExtra);
      PLATFORMS.forEach(p => { if (p.enabled) addIfExtra(p.audio_track); });
      Object.keys(PACKAGING.localized_titles || {}).forEach(addIfExtra);
      return extra;
    }

    function updateExtraLocalizedTitle(code, val) {
      PACKAGING.localized_titles[code] = val;
      const cnt = document.getElementById("locLen_" + code);
      if (cnt) {
        const n = (val || "").trim().length;
        cnt.textContent = `${n} / 65`;
        cnt.className = `font-mono ${n > 65 ? "text-[var(--error)] font-bold" : "text-[var(--muted-foreground)]"}`;
      }
      updateSummaryAndRecipe();
    }

    function renderExtraLocalizedTitles() {
      const box = document.getElementById("extraLocalizedTitlesBox");
      if (!box) return;
      const langs = activeExtraTitleLanguages();
      if (langs.length === 0) {
        box.classList.add("hidden");
        box.innerHTML = "";
        return;
      }
      box.classList.remove("hidden");
      box.innerHTML = "";
      langs.forEach(code => {
        const m = getLangMeta(code);
        const curVal = PACKAGING.localized_titles[code] || "";
        const wrap = document.createElement("div");
        wrap.className = "space-y-1";
        wrap.innerHTML = `
          <div class="flex justify-between">
            <span class="font-medium text-[var(--muted-foreground)]">${m.name} Localized Title (${m.short}, optional — auto-translated if blank)</span>
            <span id="locLen_${code}" class="font-mono ${(curVal.trim().length > 65) ? "text-[var(--error)] font-bold" : "text-[var(--muted-foreground)]"}">${curVal.trim().length} / 65</span>
          </div>
          <input type="text" data-lang="${code}" placeholder="Auto-translated ${m.name} title if left blank" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-3 py-1.5 text-xs font-medium" />
        `;
        const inp = wrap.querySelector("input");
        inp.value = curVal;
        inp.addEventListener("input", (ev) => updateExtraLocalizedTitle(code, ev.target.value));
        box.appendChild(wrap);
      });
    }

    function onAddPlatformPresetChange() {
      const sel = document.getElementById("selAddPlatformPreset");
      const inp = document.getElementById("inpAddPlatformLang");
      if (!sel || !inp) return;
      inp.classList.toggle("hidden", sel.value !== "yt_custom");
      if (sel.value === "yt_custom") inp.focus();
    }

    function addPlatformColumn() {
      const preset = document.getElementById("selAddPlatformPreset")?.value || "yt_es";
      const ytVis = [
        { value: "unlisted", label: "Unlisted (Default staging)" },
        { value: "public", label: "Public (Immediate)" },
        { value: "private", label: "Private" },
        { value: "unlisted_gear_lab", label: "Unlisted · Gear Lab Playlist" }
      ];
      let newCol = null;
      if (preset === "yt_es" || preset === "yt_custom") {
        let code = "es";
        if (preset === "yt_custom") {
          const inp = document.getElementById("inpAddPlatformLang");
          code = (inp?.value || "").trim().toLowerCase().replace(/[^a-z0-9-]/g, "");
          if (!code) { inp?.focus(); return; }
          if (inp) inp.value = "";
        }
        const m = getLangMeta(code);
        const pid = "youtube_" + code;
        const existing = PLATFORMS.findIndex(p => p.platform_id === pid);
        if (existing >= 0) {
          PLATFORMS[existing].enabled = true;
          ensureSubtitleChecked(code);
          renderSubtitleBars();
          renderExtraLocalizedTitles();
          renderPlatforms();
          updateSummaryAndRecipe();
          return;
        }
        ensureSubtitleChecked(code);
        newCol = {
          platform_id: pid,
          label: `YouTube (${m.short})`,
          icon_badge: `YT · ${m.short}`,
          enabled: true,
          audio_track: code,
          resolution: "4k_uhd",
          max_size_mb: null,
          visibility: "unlisted",
          visibility_options: ytVis,
          supports_flip_queue: true,
          flip_policy: settings.primary_language === code ? "enqueue_84h_fifo" : "stagger_after_primary_18h",
          next_open_slot_hint: "",
          priority: "normal"
        };
      } else if (preset === "vimeo") {
        newCol = {
          platform_id: "vimeo",
          label: "Vimeo",
          icon_badge: "VIMEO",
          enabled: true,
          audio_track: settings.primary_language !== "none" ? settings.primary_language : "en",
          resolution: "4k_uhd",
          max_size_mb: null,
          visibility: "unlisted",
          visibility_options: [{ value: "public", label: "Public" }, { value: "unlisted", label: "Unlisted Link" }, { value: "private", label: "Password / Private" }],
          supports_flip_queue: false,
          flip_policy: "na",
          next_open_slot_hint: "",
          priority: "normal"
        };
      } else if (preset === "instagram") {
        newCol = {
          platform_id: "instagram_reels",
          label: "Instagram Reels",
          icon_badge: "IG · 9:16",
          enabled: true,
          audio_track: settings.primary_language !== "none" ? settings.primary_language : "music_only",
          resolution: "9x16_vertical",
          max_size_mb: 650,
          auto_resolution_by_cap: false,
          visibility: "public",
          visibility_options: [{ value: "public", label: "Public Reel" }, { value: "close_friends", label: "Close Friends" }],
          supports_flip_queue: false,
          flip_policy: "na",
          next_open_slot_hint: "",
          priority: "normal"
        };
      } else {
        newCol = {
          platform_id: "google_drive",
          label: "Google Drive",
          icon_badge: "GDRIVE",
          enabled: true,
          audio_track: settings.primary_language !== "none" ? settings.primary_language : "en",
          resolution: "4k_uhd",
          max_size_mb: null,
          visibility: "unlisted",
          visibility_options: [{ value: "unlisted", label: "Anyone With Link" }, { value: "private", label: "Restricted / Family" }],
          supports_flip_queue: false,
          flip_policy: "na",
          next_open_slot_hint: "",
          priority: "normal"
        };
      }
      if (newCol && !PLATFORMS.some(p => p.platform_id === newCol.platform_id)) {
        PLATFORMS.push(newCol);
      }
      renderSubtitleBars();
      renderExtraLocalizedTitles();
      renderPlatforms();
      updateSummaryAndRecipe();
    }

    function updatePackaging() {
      const enVal = (document.getElementById("inpYtTitleEn")?.value || "").trim();
      const ruVal = (document.getElementById("inpYtTitleRu")?.value || "").trim();
      PACKAGING.youtube_title_en = enVal;
      PACKAGING.youtube_title_ru = ruVal;
      const enLenEl = document.getElementById("ytTitleLen");
      const ruLenEl = document.getElementById("ruTitleLen");
      if (enLenEl) {
        enLenEl.textContent = `${enVal.length} / 65`;
        enLenEl.className = `font-mono ${enVal.length > 65 ? "text-[var(--error)] font-bold" : "text-[var(--muted-foreground)]"}`;
      }
      if (ruLenEl) {
        ruLenEl.textContent = `${ruVal.length} / 65`;
        ruLenEl.className = `font-mono ${ruVal.length > 65 ? "text-[var(--error)] font-bold" : "text-[var(--muted-foreground)]"}`;
      }
      const stEl = document.getElementById("prevStravaTitle");
      const chEl = document.getElementById("prevChatTitle");
      if (PACKAGING.has_strava_activity !== false && !stravaTitleLockedCustom) {
        const autoTitle = deriveStravaTitle(enVal);
        PACKAGING.strava_title = autoTitle === "—" ? "" : autoTitle;
        const stInp = document.getElementById("inpStravaTitle");
        if (stInp) stInp.value = PACKAGING.strava_title;
        updateStravaCounter();
      }
      if (stEl && PACKAGING.has_strava_activity !== false) stEl.textContent = PACKAGING.strava_title || deriveStravaTitle(enVal);
      if (chEl) chEl.textContent = deriveTightChatTitle(SPEC.project_name, enVal);
      renderAllPackagingPills();
      updateSummaryAndRecipe();
    }

    function updatePlatformField(pIdx, field, val) {
      PLATFORMS[pIdx][field] = val;
      if (field === "resolution") {
        PLATFORMS[pIdx]._userPinnedRes = true;
      }
      if (field === "audio_track" && PLATFORMS[pIdx].enabled) {
        ensureSubtitleChecked(val);
        renderSubtitleBars();
      }
      if (field === "enabled" && val && PLATFORMS[pIdx].audio_track) {
        ensureSubtitleChecked(PLATFORMS[pIdx].audio_track);
        renderSubtitleBars();
      }
      if (field === "visibility") {
        if (val === "public" || val === "unlisted_gear_lab") {
          PLATFORMS[pIdx].flip_policy = "no_flip";
        } else if (PLATFORMS[pIdx].supports_flip_queue && PLATFORMS[pIdx].flip_policy === "no_flip" && val === "unlisted") {
          PLATFORMS[pIdx].flip_policy = PLATFORMS[pIdx].platform_id.endsWith("_ru") ? "stagger_after_primary_18h" : "enqueue_84h_fifo";
        }
      }
      renderExtraLocalizedTitles();
      renderPlatforms();
      updateSummaryAndRecipe();
    }

    function applyPublishingPreset(mode) {
      const ytEn = PLATFORMS.find(p => p.platform_id === "youtube_en");
      const ytRu = PLATFORMS.find(p => p.platform_id === "youtube_ru");
      const fl = PLATFORMS.find(p => p.platform_id === "flickr");
      if (ytEn) ytEn.enabled = true;
      if (mode === "option_b") {
        if (ytRu) { ytRu.enabled = true; ytRu.audio_track = "ru"; }
        if (fl) fl.enabled = false;
      } else {
        if (ytRu) ytRu.enabled = false;
        if (fl) { fl.enabled = true; fl.audio_track = "ru"; }
      }
      renderSubtitleBars();
      renderExtraLocalizedTitles();
      renderPlatforms();
      updateSummaryAndRecipe();
    }

    function toggleFlickrRuOptIn() {
      const fl = PLATFORMS.find(p => p.platform_id === "flickr");
      if (!fl) return;
      fl.enabled = !fl.enabled;
      if (fl.enabled && !fl.audio_track) fl.audio_track = "ru";
      renderPlatforms();
      updateSummaryAndRecipe();
    }

    function renderPlatforms() {
      syncAutoPlatformResolutions();
      const flCol = PLATFORMS.find(p => p.platform_id === "flickr");
      const flBtn = document.getElementById("btnToggleFlickrOptIn");
      if (flBtn && flCol) {
        flBtn.textContent = `${flCol.enabled ? "✓ Flickr _RU Enabled" : "+ Opt-In Flickr _RU"} (<${flCol.max_size_mb || 980}MB)`;
        flBtn.className = flCol.enabled
          ? "px-2.5 py-1 rounded-md border border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)] font-mono font-semibold"
          : "px-2.5 py-1 rounded-md border border-[var(--border)] bg-[var(--background)] hover:border-[var(--primary)] font-mono";
      }
      const thead = document.getElementById("platHead");
      const tbody = document.getElementById("platBody");
      if (!thead || !tbody || PLATFORMS.length === 0) return;

      const durSec = activeMovieDurationSec();

      thead.innerHTML = `
        <tr class="border-b border-[var(--border)] bg-[var(--sidebar)]">
          <th class="py-3 px-4 w-44 text-xs font-semibold uppercase tracking-wider text-[var(--muted-foreground)]">Platform Setting</th>
          ${PLATFORMS.map((p, idx) => `
            <th class="py-3 px-4 min-w-[210px] border-l border-[var(--card-border)] ${p.enabled ? "" : "opacity-55"}">
              <div class="flex items-center justify-between gap-2">
                <div>
                  <span class="px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--border)] font-mono text-xs mr-1">${p.icon_badge || p.platform_id}</span>
                  <span class="font-semibold text-xs text-[var(--foreground)]">${p.label}</span>
                </div>
                <label class="flex items-center gap-1.5 text-xs font-semibold cursor-pointer">
                  <input type="checkbox" ${p.enabled ? "checked" : ""} onchange="updatePlatformField(${idx}, 'enabled', this.checked)" class="w-4 h-4 accent-[var(--primary)]" />
                  <span>${p.enabled ? "Publish" : "Skip"}</span>
                </label>
              </div>
            </th>
          `).join("")}
        </tr>
      `;

      const rowDefs = [
        {
          label: "Audio Edition",
          sub: "Voice-over / mix track",
          cell: (p, idx) => {
            const trackCodes = ["en", "ru", "es", "ua", "tr"];
            if (settings.primary_language && settings.primary_language !== "none" && !trackCodes.includes(settings.primary_language)) {
              trackCodes.push(settings.primary_language);
            }
            settings.subtitle_languages.forEach(c => { if (!trackCodes.includes(c)) trackCodes.push(c); });
            if (p.audio_track && p.audio_track !== "music_only" && !trackCodes.includes(p.audio_track)) {
              trackCodes.push(p.audio_track);
            }
            const opts = trackCodes.map(c => {
              const m = getLangMeta(c);
              const unitLbl = c === "en" ? "Imperial" : "Metric";
              return `<option value="${c}" ${p.audio_track === c ? "selected" : ""}>${m.name} VO (${m.short} · ${unitLbl})</option>`;
            });
            opts.push(`<option value="music_only" ${p.audio_track === "music_only" ? "selected" : ""}>Music + Live Audio Only</option>`);
            return `
              <select ${!p.enabled ? "disabled" : ""} onchange="updatePlatformField(${idx}, 'audio_track', this.value)" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
                ${opts.join("")}
              </select>
            `;
          }
        },
        {
          label: "Resolution & Size",
          sub: "Auto-fits cap when applicable",
          cell: (p, idx) => {
            const reg = evaluate4kCapRegime(durSec, p.max_size_mb);
            const est4kMb = reg.estNative4kMb;
            const est1080Mb = estimateFileSizeMb(durSec, "1080p_hd");
            const est9x16Mb = estimateFileSizeMb(durSec, "9x16_vertical");
            const estCurMb = estimateFileSizeMb(durSec, p.resolution);
            const hasSize = est4kMb > 0;
            const isFlickr = (p.platform_id || "").toLowerCase().includes("flickr") || p.max_size_mb === 980;
            const capShort = isFlickr ? "1 GB" : `${p.max_size_mb} MB`;
            const limitPhrase = isFlickr ? "Flickr 1 GB limit" : `${p.max_size_mb} MB cap`;

            let opt4kLbl = "4K UHD (3840×2160)";
            if (hasSize) {
              if (!p.max_size_mb || reg.regime === "native_fits") {
                opt4kLbl = `4K UHD (~${fmtMb(est4kMb)} MB)`;
              } else if (reg.regime === "rate_capped_fits") {
                opt4kLbl = `4K UHD (~${fmtMb(reg.cappedMb)} MB @ ${reg.capMbps} Mbps — fits &lt;${capShort})`;
              } else {
                opt4kLbl = `4K UHD (~${fmtMb(est4kMb)} MB — &gt;${capShort} cap, &lt;20 Mbps)`;
              }
            }
            const opt1080Lbl = hasSize && durSec > 0
              ? (p.max_size_mb && reg.regime === "too_long_for_4k"
                  ? `1080p HD (~${fmtMb(est1080Mb)} MB — fits &lt;${capShort})`
                  : `1080p HD (~${fmtMb(est1080Mb)} MB)`)
              : "1080p HD (1920×1080)";
            const opt9x16Lbl = durSec > 0
              ? `9:16 Vertical (~${fmtMb(est9x16Mb)} MB)`
              : "9:16 Vertical (1080×1920)";

            let sizeHint = "";
            if (hasSize && p.max_size_mb) {
              if (p.resolution === "9x16_vertical") {
                sizeHint = est9x16Mb > p.max_size_mb
                  ? `<div class="text-xs font-mono text-[var(--warning)] mt-1">⚠️ ~${fmtMb(est9x16Mb)} MB exceeds ${limitPhrase}</div>`
                  : `<div class="text-xs font-mono text-emerald-600 dark:text-emerald-400 mt-1">✓ ~${fmtMb(est9x16Mb)} MB fits ${limitPhrase}</div>`;
              } else if (reg.regime === "native_fits") {
                if (p.resolution === "4k_uhd") {
                  sizeHint = `<div class="text-xs font-mono text-emerald-600 dark:text-emerald-400 mt-1">✓ 4K UHD (~${fmtMb(est4kMb)} MB native) fits ${limitPhrase} — ${p._userPinnedRes ? "preferred 4K selected" : "preferred 4K auto-selected"}</div>`;
                } else {
                  sizeHint = `<div class="text-xs font-mono text-[var(--muted-foreground)] mt-1">ℹ️ 1080p HD (~${fmtMb(est1080Mb)} MB) selected — 4K UHD (~${fmtMb(est4kMb)} MB native) also fits ${limitPhrase}</div>`;
                }
              } else if (reg.regime === "rate_capped_fits") {
                if (p.resolution === "4k_uhd") {
                  sizeHint = `<div class="text-xs font-mono text-emerald-600 dark:text-emerald-400 mt-1">✓ 4K UHD fits ${limitPhrase} via ~${reg.capMbps} Mbps smart rate-cap (~${fmtMb(reg.cappedMb)} MB vs ~${fmtMb(est4kMb)} MB raw) — ${p._userPinnedRes ? "preferred 4K selected" : "preferred 4K auto-selected"}</div>`;
                } else {
                  sizeHint = `<div class="text-xs font-mono text-[var(--muted-foreground)] mt-1">ℹ️ 1080p HD (~${fmtMb(est1080Mb)} MB) selected — 4K UHD also fits ${limitPhrase} via ~${reg.capMbps} Mbps smart rate-cap</div>`;
                }
              } else {
                if (p.resolution === "1080p_hd") {
                  sizeHint = `<div class="text-xs font-mono text-amber-600 dark:text-amber-400 mt-1">ℹ️ Movie length exceeds clean 4K &lt;${capShort} budget (&lt;20 Mbps) — 1080p HD (~${fmtMb(est1080Mb)} MB) ${p._userPinnedRes ? "selected" : "auto-selected"}</div>`;
                } else {
                  sizeHint = `<div class="text-xs font-mono text-[var(--warning)] mt-1">⚠️ Movie length exceeds clean 4K &lt;${capShort} budget (&lt;20 Mbps; ~${fmtMb(est4kMb)} MB raw) — uploader will auto-downscale to 1080p (&lt;${p.max_size_mb} MB)</div>`;
                }
              }
            } else if (hasSize && estCurMb > 0) {
              sizeHint = `<div class="text-xs font-mono text-[var(--muted-foreground)] mt-1">Est. ~${fmtMb(estCurMb)} MB</div>`;
            }

            return `
              <select ${!p.enabled ? "disabled" : ""} onchange="updatePlatformField(${idx}, 'resolution', this.value)" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
                <option value="4k_uhd" ${p.resolution === "4k_uhd" ? "selected" : ""}>${opt4kLbl}</option>
                <option value="1080p_hd" ${p.resolution === "1080p_hd" ? "selected" : ""}>${opt1080Lbl}</option>
                <option value="9x16_vertical" ${p.resolution === "9x16_vertical" ? "selected" : ""}>${opt9x16Lbl}</option>
              </select>
              ${sizeHint}
            `;
          }
        },
        {
          label: "Visibility / Privacy",
          sub: "Initial privacy on upload",
          cell: (p, idx) => {
            const opts = (p.visibility_options && p.visibility_options.length)
              ? p.visibility_options
              : [{ value: "public", label: "Public" }, { value: "unlisted", label: "Unlisted" }, { value: "private", label: "Private" }];
            return `
              <select ${!p.enabled ? "disabled" : ""} onchange="updatePlatformField(${idx}, 'visibility', this.value)" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
                ${opts.map(o => `<option value="${o.value}" ${p.visibility === o.value ? "selected" : ""}>${o.label}</option>`).join("")}
              </select>
            `;
          }
        },
        {
          label: "Flip-to-Public Policy",
          sub: "Automated 84h release pacing",
          cell: (p, idx) => {
            if (!p.supports_flip_queue) {
              return `<div class="text-xs font-mono text-[var(--muted-foreground)] py-1.5">Set directly at upload (N/A)</div>`;
            }
            const alreadyPub = (p.visibility === "public" || p.visibility === "unlisted_gear_lab");
            const slotNote = (!alreadyPub && p.flip_policy === "enqueue_84h_fifo" && p.next_open_slot_hint)
              ? `<div class="text-xs font-mono text-[var(--primary)] mt-1">Next slot: ${p.next_open_slot_hint}</div>`
              : (!alreadyPub && p.flip_policy === "suspend_reserve")
                ? `<div class="text-xs font-mono text-[var(--muted-foreground)] mt-1">Auto-flips when newer shoots clear</div>`
                : "";
            return `
              <select ${(!p.enabled || alreadyPub) ? "disabled" : ""} onchange="updatePlatformField(${idx}, 'flip_policy', this.value)" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs">
                <option value="enqueue_84h_fifo" ${p.flip_policy === "enqueue_84h_fifo" ? "selected" : ""}>Auto-Flip in 84h Daytime Queue</option>
                <option value="stagger_after_primary_18h" ${p.flip_policy === "stagger_after_primary_18h" ? "selected" : ""}>Auto-Flip +18h After Primary EN</option>
                <option value="suspend_reserve" ${p.flip_policy === "suspend_reserve" ? "selected" : ""}>Suspend in Dry-Spell Reserve Vault</option>
                <option value="no_flip" ${p.flip_policy === "no_flip" ? "selected" : ""}>No Flip (Stay ${p.visibility})</option>
              </select>
              ${slotNote}
            `;
          }
        },
        {
          label: "Queue Priority",
          sub: "Overtake normal/low items",
          cell: (p, idx) => {
            if (!p.supports_flip_queue) {
              return `<div class="text-xs font-mono text-[var(--muted-foreground)] py-1.5">—</div>`;
            }
            const usesQueue = p.enabled && p.visibility !== "public" && p.visibility !== "unlisted_gear_lab" && p.flip_policy !== "no_flip" && p.flip_policy !== "na";
            return `
              <select ${!usesQueue ? "disabled" : ""} onchange="updatePlatformField(${idx}, 'priority', this.value)" class="w-full rounded-md border border-[var(--border)] bg-[var(--background)] px-2.5 py-1.5 text-xs ${usesQueue ? "" : "opacity-50"}">
                <option value="normal" ${p.priority === "normal" ? "selected" : ""}>Normal (Standard FIFO)</option>
                <option value="high_front" ${p.priority === "high_front" ? "selected" : ""}>High — Jump to Front!</option>
                <option value="high" ${p.priority === "high" ? "selected" : ""}>High (Ahead of Normal/Low)</option>
                <option value="low" ${p.priority === "low" ? "selected" : ""}>Low (Backlog Lane)</option>
              </select>
            `;
          }
        }
      ];

      tbody.innerHTML = rowDefs.map(rd => `
        <tr>
          <td class="py-3 px-4 align-top bg-[var(--sidebar)]">
            <div class="font-semibold text-xs">${rd.label}</div>
            <div class="text-xs text-[var(--muted-foreground)]">${rd.sub}</div>
          </td>
          ${PLATFORMS.map((p, idx) => `
            <td class="py-3 px-4 align-top border-l border-[var(--card-border)] ${p.enabled ? "" : "opacity-45"}">
              ${rd.cell(p, idx)}
            </td>
          `).join("")}
        </tr>
      `).join("");
    }

    // --- Modal Viewer ---
    function openModal(group, index, gIdx) {
      stopAllAudio();
      modalContext = { group, index, gIdx: gIdx || 0 };
      const vid = document.getElementById("modalVideo");
      const img = document.getElementById("modalImage");
      const selBtn = document.getElementById("modalSelectBtn");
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
        const isKept = st.enabled && sc[st.tier].s > 0;
        selBtn.textContent = isKept ? "✓ Kept in Timeline (Click to Drop)" : "+ Keep Scene in Timeline";
        if (MEDIA_PACK.clips[sc.id]) {
          vid.src = "data:video/mp4;base64," + MEDIA_PACK.clips[sc.id];
          vid.classList.remove("hidden");
          vid.play().catch(() => {});
        } else if (MEDIA_PACK.thumbs[sc.id]) {
          img.src = "data:image/jpeg;base64," + MEDIA_PACK.thumbs[sc.id];
          img.classList.remove("hidden");
        }
      } else if (group === "treatment") {
        const grp = TREATMENT_GROUPS[gIdx];
        const opt = grp.options[index];
        const isPicked = grp.selected_option_id === opt.id;
        document.getElementById("modalBadge").textContent = `${grp.scene_ref || grp.group_id} • Visual Comparison`;
        document.getElementById("modalTitle").textContent = `${grp.title} — ${opt.label}`;
        document.getElementById("modalSubtitle").textContent = opt.desc;
        selBtn.textContent = isPicked ? "✓ Selected Visual Option" : "Choose This Visual Option";
        if (opt.kind === "video" && MEDIA_PACK.clips[opt.id]) {
          vid.src = "data:video/mp4;base64," + MEDIA_PACK.clips[opt.id];
          vid.classList.remove("hidden");
          vid.play().catch(() => {});
        } else if (MEDIA_PACK.stills[opt.id] || MEDIA_PACK.thumbs[opt.id]) {
          img.src = "data:image/jpeg;base64," + (MEDIA_PACK.stills[opt.id] || MEDIA_PACK.thumbs[opt.id]);
          img.classList.remove("hidden");
        }
      } else if (group === "thumbs") {
        const th = PACKAGING.thumbnails[index];
        document.getElementById("modalBadge").textContent = `Composite Thumbnail • ${th.qa_passed ? "P0 Identity QA Passed ✅" : "Draft"}`;
        document.getElementById("modalTitle").textContent = th.label;
        document.getElementById("modalSubtitle").textContent = th.headline ? `Headline: ${th.headline}` : th.file;
        selBtn.textContent = "Close Preview";
        if (MEDIA_PACK.stills[th.id] || MEDIA_PACK.thumbs[th.id]) {
          img.src = "data:image/jpeg;base64," + (MEDIA_PACK.stills[th.id] || MEDIA_PACK.thumbs[th.id]);
          img.classList.remove("hidden");
        }
      } else {
        const item = STILL_ITEMS[index];
        document.getElementById("modalBadge").textContent = item.kind === "video" ? "Archival Video" : "Curated Still / Flashback";
        document.getElementById("modalTitle").textContent = item.title;
        document.getElementById("modalSubtitle").textContent = item.caption || item.file;
        selBtn.textContent = item.selected ? "✓ Included (Click to Exclude)" : "+ Include in Movie";
        if (item.kind === "video" && MEDIA_PACK.clips[item.id]) {
          vid.src = "data:video/mp4;base64," + MEDIA_PACK.clips[item.id];
          vid.classList.remove("hidden");
          vid.play().catch(() => {});
        } else if (MEDIA_PACK.stills[item.id] || MEDIA_PACK.thumbs[item.id]) {
          img.src = "data:image/jpeg;base64," + (MEDIA_PACK.stills[item.id] || MEDIA_PACK.thumbs[item.id]);
          img.classList.remove("hidden");
        }
      }
      document.getElementById("previewModal").classList.remove("hidden");
    }

    function stepModal(delta) {
      if (!modalContext) return;
      const g = modalContext.group;
      if (g === "treatment") {
        const opts = TREATMENT_GROUPS[modalContext.gIdx].options.filter(o => o.kind !== "none");
        if (!opts.length) return;
        const allOpts = TREATMENT_GROUPS[modalContext.gIdx].options;
        const nextIdx = (modalContext.index + delta + allOpts.length) % allOpts.length;
        openModal("treatment", nextIdx, modalContext.gIdx);
        return;
      }
      const list = g === "scenes" ? SCENES : g === "thumbs" ? PACKAGING.thumbnails : STILL_ITEMS;
      if (!list.length) return;
      openModal(g, (modalContext.index + delta + list.length) % list.length);
    }

    function selectFromModal() {
      if (!modalContext) return;
      const g = modalContext.group;
      if (g === "scenes") {
        toggleRow(modalContext.index);
        openModal("scenes", modalContext.index);
      } else if (g === "treatment") {
        const grp = TREATMENT_GROUPS[modalContext.gIdx];
        pickTreatmentOption(modalContext.gIdx, grp.options[modalContext.index].id);
        openModal("treatment", modalContext.index, modalContext.gIdx);
      } else if (g === "stills") {
        STILL_ITEMS[modalContext.index].selected = !STILL_ITEMS[modalContext.index].selected;
        renderStills();
        updateSummaryAndRecipe();
        openModal("stills", modalContext.index);
      } else {
        closeModal();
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

    // --- 3-Tier Scene Matrix ---
    function tierSum(k) { return SCENES.reduce((a, sc) => a + (sc[k] ? sc[k].s : 0), 0); }

    function applyPreset(k) {
      SCENES.forEach((sc, i) => {
        sceneState[i].tier = k;
        sceneState[i].enabled = sc[k].s > 0;
      });
      currentPresetName = k === "short" ? "Short · YT Performance" : k === "medium" ? "Medium · Recommended" : "Full Set · Documentary";
      renderScenes();
      renderPlatforms();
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
      renderPlatforms();
      updateSummaryAndRecipe();
    }

    function pickCellTier(i, k) {
      sceneState[i].tier = k;
      sceneState[i].enabled = SCENES[i][k].s > 0;
      currentPresetName = "Custom Mix";
      renderScenes();
      renderPlatforms();
      updateSummaryAndRecipe();
    }

    function renderScenes() {
      const tbody = document.getElementById("sceneRows");
      if (!tbody) return;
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
      const durSec = activeMovieDurationSec();
      document.getElementById("runtimeBoxLabel").textContent = STAGE === "publish" ? "Built Timeline Length" : "Projected Runtime";
      document.getElementById("totalRuntime").textContent = fmtTime(durSec);

      const lines = [`project: "${SPEC.project_name}"`, `cockpit_stage: "${STAGE}"`];
      const brainstormItems = [];
      if (showCreative) {
        if (isBrainstormText(activeControllingIdea)) {
          brainstormItems.push(`  - controlling_idea: "${extractBrainstormPrompt(activeControllingIdea).replace(/"/g, '\\\\"')}"`);
        }
        TREATMENT_GROUPS.forEach(g => {
          if (isBrainstormText(g.custom_note)) {
            brainstormItems.push(`  - treatment_${g.group_id}: "${extractBrainstormPrompt(g.custom_note).replace(/"/g, '\\\\"')}"`);
          }
        });
      }
      if (showPublish) {
        if (isBrainstormText(PACKAGING.youtube_title_en)) {
          brainstormItems.push(`  - youtube_title_en: "${extractBrainstormPrompt(PACKAGING.youtube_title_en).replace(/"/g, '\\\\"')}"`);
        }
        if (isBrainstormText(PACKAGING.youtube_title_ru)) {
          brainstormItems.push(`  - youtube_title_ru: "${extractBrainstormPrompt(PACKAGING.youtube_title_ru).replace(/"/g, '\\\\"')}"`);
        }
        if (PACKAGING.has_strava_activity !== false && isBrainstormText(PACKAGING.strava_title)) {
          brainstormItems.push(`  - strava_title: "${extractBrainstormPrompt(PACKAGING.strava_title).replace(/"/g, '\\\\"')}"`);
        }
        if (PACKAGING.has_strava_activity !== false && isBrainstormText(PACKAGING.strava_story_teaser)) {
          brainstormItems.push(`  - strava_story_teaser: "${extractBrainstormPrompt(PACKAGING.strava_story_teaser).replace(/"/g, '\\\\"')}"`);
        }
      }
      if (brainstormItems.length > 0) {
        lines.push(`action_mode: "INTERACTIVE_BRAINSTORM_FIRST"  # Lock in other choices & open dialog before render/upload!`);
        lines.push("brainstorm_requests:");
        brainstormItems.forEach(b => lines.push(b));
      }
      const mainBtn = document.getElementById("mainCopyBtn");
      if (mainBtn && !mainBtn.textContent.startsWith("✓") && !mainBtn.textContent.startsWith("Selected")) {
        mainBtn.textContent = brainstormItems.length > 0
          ? "💬 Copy Recipe & Open Brainstorm"
          : (STAGE === "creative" ? "Copy Part 1 Creative Recipe" : STAGE === "publish" ? "Copy Part 2 Render & Publish Recipe" : "Copy Unified Recipe for Chat");
      }

      if (showCreative) {
        const sShort = tierSum("short"), sMed = tierSum("medium"), sFull = tierSum("full");
        document.getElementById("sum-short").textContent = fmtTime(sShort);
        document.getElementById("sum-medium").textContent = fmtTime(sMed);
        document.getElementById("sum-full").textContent = fmtTime(sFull);
        document.getElementById("footShort").textContent = fmtTime(sShort);
        document.getElementById("footMed").textContent = fmtTime(sMed);
        document.getElementById("footFull").textContent = fmtTime(sFull);
        document.getElementById("footActive").textContent = fmtTime(durSec);

        let keptScenes = 0;
        SCENES.forEach((sc, i) => { if (sceneState[i].enabled && sc[sceneState[i].tier].s > 0) keptScenes++; });
        const keptMusic = MUSIC_CANDIDATES.filter(m => m.selected);
        const keptStills = STILL_ITEMS.filter(s => s.selected);
        const skippedStills = STILL_ITEMS.filter(s => !s.selected);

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

        const unitSys = settings.primary_language === "en" ? "imperial" : "metric";
        if (activeControllingIdea) {
          const safeIdea = activeControllingIdea.replace(/"/g, '\\\\"').replace(/\\s+/g, " ");
          lines.push(`controlling_idea (${selectedIdeaId}): "${safeIdea}"`);
        }
        lines.push(`creative_settings: { primary_vo: "${settings.primary_language}", units: "${unitSys}", hud: "${settings.hud_mode}", next_gate: "${settings.execution_flow}" }`);
        lines.push(`subtitles_srt (${settings.subtitle_languages.length}): ${settings.subtitle_languages.join(", ") || "none"}`);
        lines.push(`cut_tier: "${currentPresetName}"  # Projected Runtime: ${fmtTime(durSec)} (${Math.round(durSec)}s)`);
        lines.push(`selected_music (${keptMusic.length}): ${keptMusic.map(m => m.file).join(" | ") || "none"}`);
        if (TREATMENT_GROUPS.length > 0) {
          lines.push(`visual_treatments: { ${TREATMENT_GROUPS.map(g => `${g.group_id}: "${g.selected_option_id}"${g.custom_note ? ` (note: "${g.custom_note.replace(/"/g, '\\\\"')}")` : ""}`).join(", ")} }`);
        }
        lines.push(`selected_stills (${keptStills.length}/${STILL_ITEMS.length}): ${keptStills.map(s => s.id).join(", ") || "none"}${skippedStills.length ? `  [excluded: ${skippedStills.map(s => s.id).join(", ")}]` : ""}`);
        const keptTokens = SCENES.map((sc, i) => (sceneState[i].enabled && sc[sceneState[i].tier].s > 0) ? `${sc.id}:${sceneState[i].tier}(${sc[sceneState[i].tier].s}s)` : null).filter(Boolean);
        const droppedTokens = SCENES.filter((sc, i) => !(sceneState[i].enabled && sc[sceneState[i].tier].s > 0)).map(sc => sc.id);
        lines.push(`kept_scenes (${keptTokens.length}): ${keptTokens.join(", ")}`);
        lines.push(`dropped_scenes (${droppedTokens.length}): ${droppedTokens.join(", ") || "none"}`);
      }

      const includePlatformMatrix = showPublish || (showCreative && settings.execution_flow === "autopilot_end_to_end");
      if (showPublish) {
        lines.push(`youtube_title_en: "${PACKAGING.youtube_title_en}"`);
        if (PACKAGING.youtube_title_ru) lines.push(`youtube_title_ru: "${PACKAGING.youtube_title_ru}"`);
        Object.keys(PACKAGING.localized_titles || {}).forEach(code => {
          const v = (PACKAGING.localized_titles[code] || "").trim();
          if (v) lines.push(`youtube_title_${code}: "${v}"`);
        });
        if (!showCreative) {
          lines.push(`subtitles_srt (${settings.subtitle_languages.length}): ${settings.subtitle_languages.join(", ") || "none"}`);
        }
        if (PACKAGING.has_strava_activity !== false) {
          if (PACKAGING.strava_title_mode === "leave_as_is") {
            lines.push(`synced_strava_title: LEAVE_AS_IS ("${(PACKAGING.existing_strava_title || PACKAGING.strava_title || "").replace(/"/g, '\\\\"')}")`);
          } else {
            const finalStravaTitle = (PACKAGING.strava_title || "").trim() || deriveStravaTitle(PACKAGING.youtube_title_en);
            lines.push(`synced_strava_title: "${finalStravaTitle.replace(/"/g, '\\\\"')}"`);
          }
          if (PACKAGING.strava_story_teaser && PACKAGING.strava_story_teaser.trim()) {
            const cleanTeaser = PACKAGING.strava_story_teaser.trim().replace(/"/g, '\\\\"').replace(/\\s+/g, " ");
            lines.push(`strava_story_teaser: "${cleanTeaser}"`);
          }
        }
        lines.push(`synced_chat_sidebar: "${deriveTightChatTitle(SPEC.project_name, PACKAGING.youtube_title_en)}"`);
      }
      if (includePlatformMatrix && PLATFORMS.length > 0) {
        syncAutoPlatformResolutions();
        lines.push("platforms:");
        PLATFORMS.forEach(p => {
          if (!p.enabled) {
            lines.push(`  - ${p.platform_id}: SKIP`);
          } else {
            const flipStr = p.supports_flip_queue ? `, flip: "${p.flip_policy}", priority: "${p.priority}"` : "";
            lines.push(`  - ${p.platform_id}: { publish: true, audio: "${p.audio_track}", res: "${p.resolution}", visibility: "${p.visibility}"${flipStr} }`);
          }
        });
      }

      document.getElementById("recipePreview").textContent = lines.join("\\n");
    }

    function selectRecipePre() {
      const pre = document.getElementById("recipePreview");
      if (!pre) return;
      const sel = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(pre);
      sel.removeAllRanges();
      sel.addRange(range);
    }

    function showCopyFeedback(msg, isFallback) {
      const t = document.getElementById("copyToast");
      const btn = document.getElementById("mainCopyBtn");
      if (t) {
        t.textContent = msg;
        t.classList.remove("hidden");
        setTimeout(() => t.classList.add("hidden"), 3200);
      }
      if (btn) {
        const orig = btn.dataset.origLabel || btn.textContent;
        btn.dataset.origLabel = orig;
        btn.textContent = isFallback ? "Selected below — press ⌘C" : "✓ Copied!";
        setTimeout(() => { btn.textContent = orig; }, 2600);
      }
    }

    function fallbackExecCopy(text) {
      let ok = false;
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.top = "0";
        ta.style.left = "-9999px";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        ta.setSelectionRange(0, text.length);
        ok = document.execCommand("copy");
        document.body.removeChild(ta);
      } catch (e) {
        ok = false;
      }
      if (ok) {
        showCopyFeedback("Copied to clipboard!", false);
      } else {
        const card = document.getElementById("recipeCard") || document.getElementById("recipePreview");
        if (card) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
        selectRecipePre();
        showCopyFeedback("Recipe highlighted below — press ⌘C to copy!", true);
      }
    }

    function copyRecipe() {
      const pre = document.getElementById("recipePreview");
      const text = pre ? pre.textContent : "";
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => {
          showCopyFeedback("Copied to clipboard!", false);
        }).catch(() => {
          fallbackExecCopy(text);
        });
      } else {
        fallbackExecCopy(text);
      }
    }

    if (showCreative) {
      if (IDEA_HAS_CASCADE) {
        const initOpt = IDEA_OPTIONS.find(o => o.id === selectedIdeaId);
        if (initOpt) applyControllingIdeaCascade(initOpt, false);
      }
      renderControllingIdeas();
      renderMusic();
      renderTreatments();
      renderStills();
      renderScenes();
    }
    if (showPublish) {
      initPackaging();
    }
    renderPlatforms();
    applyVisibilityRules();
    updateSummaryAndRecipe();
  </script>
</body>
</html>
"""


def _detect_actual_4k_export_size_mb(
    spec: CockpitSpec,
    spec_dir: Path,
    raw_spec_dict: dict[str, Any],
) -> Optional[float]:
    """
    Returns actual rendered 4K MP4 size in MiB when explicitly provided or when an exported
    4K master (`<project_name>.mp4` / `<project_name>_EN.mp4`) already exists on disk.
    """
    for val in (
        spec.packaging.actual_4k_size_mb,
        spec.actual_4k_size_mb,
        raw_spec_dict.get("actual_4k_size_mb"),
        (raw_spec_dict.get("packaging") or {}).get("actual_4k_size_mb")
        if isinstance(raw_spec_dict.get("packaging"), dict)
        else None,
    ):
        if val is not None:
            try:
                fval = float(val)
                if fval > 0:
                    return round(fval, 1)
            except (TypeError, ValueError):
                pass

    candidates: list[Path] = [
        spec_dir / f"{spec.project_name}.mp4",
        spec_dir / f"{spec.project_name}_EN.mp4",
    ]
    try:
        studio_root = get_studio_root().resolve()
        if spec_dir.resolve().is_relative_to(studio_root):
            exports_cfg = load_config().get("storage", {}).get("exports_dir", "~/Movies/Exports")
            exports_root = Path(exports_cfg).expanduser()
            year = ""
            if len(spec.project_name) >= 4 and spec.project_name[:4].isdigit():
                year = spec.project_name[:4]
            elif spec_dir.parent.name.isdigit() and len(spec_dir.parent.name) == 4:
                year = spec_dir.parent.name
            if year:
                candidates.append(exports_root / year / f"{spec.project_name}.mp4")
                candidates.append(exports_root / year / f"{spec.project_name}_EN.mp4")
            candidates.append(exports_root / f"{spec.project_name}.mp4")
    except Exception:
        pass

    for cand in candidates:
        try:
            if cand.is_file():
                sz = cand.stat().st_size
                if sz > 0:
                    return round(sz / (1024 * 1024), 1)
        except Exception:
            continue
    return None


def _detect_project_has_strava_activity(
    spec: CockpitSpec,
    spec_dir: Path,
    raw_dir: Optional[Path],
) -> bool:
    """
    Determines whether an actual Strava activity exists for this project.
    Non-activity vlogs (circus, parties, dinners, dental trips, archival slideshows)
    hide the Strava title/teaser section and omit Strava lines from Cockpit Part 2.
    """
    import re

    if spec.packaging.has_strava_activity is not None:
        return bool(spec.packaging.has_strava_activity)
    if (spec.packaging.strava_activity_id or "").strip():
        return True

    ym_file = spec_dir / "youtube_metadata.json"
    if ym_file.exists():
        try:
            ym = json.loads(ym_file.read_text(encoding="utf-8"))
            if str(ym.get("strava_activity_id") or "").strip() or str(ym.get("strava_url") or "").strip():
                return True
        except Exception:
            pass

    pm_file = spec_dir / "project_manifest.json"
    if pm_file.exists():
        try:
            pm = json.loads(pm_file.read_text(encoding="utf-8"))
            if (
                str(pm.get("strava_activity_id") or "").strip()
                or str(pm.get("gpx_file") or "").strip()
                or bool(pm.get("telemetry_summary"))
            ):
                return True
        except Exception:
            pass

    sb_file = spec_dir / "Storyboard.md"
    if sb_file.exists():
        try:
            sb_txt = sb_file.read_text(encoding="utf-8")
            if re.search(r"(?:Strava\s*#\s*\d{6,}|strava\.com/activities/\d{6,})", sb_txt, flags=re.IGNORECASE):
                return True
        except Exception:
            pass

    for folder in (raw_dir, spec_dir):
        if folder and folder.exists():
            try:
                if any(p.suffix.lower() in (".gpx", ".fit") for p in folder.iterdir() if p.is_file()):
                    return True
            except Exception:
                pass

    has_project_context = (
        raw_dir is not None
        or ym_file.exists()
        or pm_file.exists()
        or sb_file.exists()
        or (spec_dir / "timeline_spec.json").exists()
    )
    if has_project_context:
        return False

    return bool(
        spec.packaging.existing_strava_title
        or spec.packaging.strava_title_options
        or spec.packaging.strava_title
        or spec.packaging.strava_story_teaser
    )


def build_director_cockpit_html(
    spec_or_path: CockpitSpec | Path | str,
    html_out: Path | str,
    *,
    stage_override: Optional[Literal["creative", "publish", "combined"]] = None,
    max_workers: int = 8,
) -> dict[str, Any]:
    """
    Generates a self-contained Side-Panel Multimedia Cockpit HTML (`Part 1 Creative`,
    `Part 2 Publishing Matrix`, or `Combined`) from `CockpitSpec` / `cockpit_spec.json`
    with `0` base64 bytes passing through LLM context.
    """
    ffmpeg_bin = find_binary("ffmpeg", required=True)
    assert ffmpeg_bin is not None

    if isinstance(spec_or_path, CockpitSpec):
        spec = spec_or_path
        spec_dir = Path.cwd()
        raw_spec_dict: dict[str, Any] = {}
    else:
        spec_file = Path(spec_or_path).expanduser().resolve()
        spec_raw_text = spec_file.read_text(encoding="utf-8")
        raw_spec_dict = json.loads(spec_raw_text)
        spec = CockpitSpec.model_validate_json(spec_raw_text)
        spec_dir = spec_file.parent

    if stage_override:
        spec = spec.model_copy(update={"stage": stage_override})

    # Always synchronize `packaging.timeline_duration_s` from the actual built `.fcproj` on disk when available
    # (or top-level `timeline_duration_s` fallback) so Cockpit Part 2 runtime & file-size caps match FilmCraft 1:1.
    fcproj_candidates = sorted(spec_dir.glob(f"{spec.project_name}.fcproj")) or sorted(spec_dir.glob("*.fcproj"))
    live_fcproj_dur_s = 0.0
    if fcproj_candidates:
        try:
            fc_data = json.loads(fcproj_candidates[0].read_text(encoding="utf-8"))
            ticks_per_sec = 254_016_000_000.0
            max_ticks = 0
            for seq in fc_data.get("sequences") or []:
                for trk in (seq.get("video_tracks") or []) + (seq.get("audio_tracks") or []):
                    for it in trk.get("items") or []:
                        end_t = int(it.get("start") or 0) + int(it.get("duration") or 0)
                        if end_t > max_ticks:
                            max_ticks = end_t
            if max_ticks > 0:
                live_fcproj_dur_s = round(max_ticks / ticks_per_sec, 2)
        except Exception:
            live_fcproj_dur_s = 0.0

    if live_fcproj_dur_s > 0:
        spec.packaging.timeline_duration_s = live_fcproj_dur_s
    elif spec.packaging.timeline_duration_s <= 0 and float(raw_spec_dict.get("timeline_duration_s") or 0.0) > 0:
        spec.packaging.timeline_duration_s = float(raw_spec_dict["timeline_duration_s"])
    if not spec.packaging.qa_summary and raw_spec_dict.get("qa_summary"):
        spec.packaging.qa_summary = str(raw_spec_dict["qa_summary"])

    detected_4k_mb = _detect_actual_4k_export_size_mb(spec, spec_dir, raw_spec_dict)
    if detected_4k_mb is not None and detected_4k_mb > 0:
        spec.packaging.actual_4k_size_mb = detected_4k_mb
        spec.actual_4k_size_mb = detected_4k_mb
    _sync_spec_auto_platform_resolutions(spec)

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

    need_creative = spec.stage in ("creative", "combined")
    need_publish = spec.stage in ("publish", "combined")
    resolved_has_strava = _detect_project_has_strava_activity(spec, spec_dir, raw_dir)
    spec.packaging.has_strava_activity = resolved_has_strava
    video_crf = 32 if len(spec.scenes) >= 22 else 30

    pack: dict[str, dict[str, str]] = {"thumbs": {}, "clips": {}, "music": {}, "stills": {}}
    with tempfile.TemporaryDirectory(prefix="agvs_cockpit_") as tmp_s:
        tmp_dir = Path(tmp_s)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            sc_futs = [
                pool.submit(_extract_scene_media, ffmpeg_bin, tmp_dir, sc, raw_dir, spec_dir, video_crf)
                for sc in (spec.scenes if need_creative else [])
            ]
            mu_futs = [
                pool.submit(_extract_music_hook, ffmpeg_bin, tmp_dir, mu, raw_dir, spec_dir)
                for mu in (spec.music_candidates if need_creative else [])
            ]

            vc_futs = []
            if need_creative:
                for st in spec.stills:
                    vc_futs.append(
                        pool.submit(_extract_visual_card_media, ffmpeg_bin, tmp_dir, st.id, st.file, st.kind, raw_dir, spec_dir)
                    )
                for grp in spec.treatment_groups:
                    for opt in grp.options:
                        if opt.file and opt.kind != "none":
                            vc_futs.append(
                                pool.submit(
                                    _extract_visual_card_media,
                                    ffmpeg_bin,
                                    tmp_dir,
                                    opt.id,
                                    opt.file,
                                    opt.kind,
                                    raw_dir,
                                    spec_dir,
                                    opt.preview_start_s,
                                    opt.preview_dur_s,
                                )
                            )
            if need_publish:
                for th in spec.packaging.thumbnails:
                    vc_futs.append(
                        pool.submit(_extract_visual_card_media, ffmpeg_bin, tmp_dir, th.id, th.file, "image", raw_dir, spec_dir)
                    )

            for f in sc_futs:
                sid, th_b64, cl_b64 = f.result()
                if th_b64:
                    pack["thumbs"][sid] = th_b64
                if cl_b64:
                    pack["clips"][sid] = cl_b64

            for f in mu_futs:
                mid, au_b64 = f.result()
                pack["music"][mid] = au_b64

            for f in vc_futs:
                vid_id, eff_kind, th_b64, payload_b64 = f.result()
                pack["thumbs"][vid_id] = th_b64
                if eff_kind == "video":
                    pack["clips"][vid_id] = payload_b64
                else:
                    pack["stills"][vid_id] = payload_b64

    spec_json = spec.model_dump_json().replace("</", "<\\/")
    pack_json = json.dumps(pack, separators=(",", ":")).replace("</", "<\\/")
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
        "stage": spec.stage,
        "project_name": spec.project_name,
        "html_out": str(out_path),
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "counts": {
            "scenes": len(spec.scenes) if need_creative else 0,
            "treatment_groups": len(spec.treatment_groups) if need_creative else 0,
            "video_clips": len(pack["clips"]),
            "music_hooks": len(pack["music"]),
            "stills_and_thumbs": len(pack["stills"]),
            "platforms": len(spec.platforms),
        },
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build 2-stage Side-Panel Multimedia Director Cockpit HTML (Part 1 Creative / Part 2 Publishing Matrix)"
    )
    parser.add_argument("--spec", required=True, help="Path to cockpit_spec.json")
    parser.add_argument("--html-out", required=True, help="Target .html path inside conversation Artifact Directory")
    parser.add_argument("--stage", choices=["creative", "publish", "combined"], help="Override cockpit stage view")
    parser.add_argument("--workers", type=int, default=8, help="Parallel ffmpeg worker count")
    parser.add_argument("--json", action="store_true", help="Output structured JSON summary")
    args = parser.parse_args(argv)

    result = build_director_cockpit_html(
        args.spec,
        args.html_out,
        stage_override=args.stage,
        max_workers=max(1, args.workers),
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        c = result["counts"]
        print(
            f"[agvs-cockpit:{result['stage']}] Built {result['html_out']} ({result['size_mb']:.2f} MB) — "
            f"scenes={c['scenes']}, treatments={c['treatment_groups']}, clips={c['video_clips']}, "
            f"songs={c['music_hooks']}, platforms={c['platforms']}."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
