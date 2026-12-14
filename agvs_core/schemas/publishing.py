"""Pydantic v2 schemas for YouTube & Flickr release metadata (`agvs_core/schemas/publishing.py`)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

PLAIN_HUMAN_JARGON_RE: re.Pattern[str] = re.compile(
    r"(?i)("
    r"\d+\s*ms\s*HRV\b"
    r"|\bHRV\b"
    r"|[+-]?\d+\s*Perf(?:ormance)?\s*Condition\b"
    r"|\bPerf(?:ormance)?\s*Condition(?:\s+(?:plung(?:ed|es|ing)|dropped|fell|hit|at|to))*\s*(?:[+-]?\d+|minus\s+[a-z]+)"
    r"|\bFirstbeat(?:\s+Stamina)?\b"
    r"|\bTSS\b"
    r"|\bIF\s*[:=]\s*0\.\d+"
    r")"
)


class PlainHumanStorytellingViolationError(ValueError):
    """Raised when cryptic physiological/algorithmic .FIT jargon leaks into user-facing titles, chapters, badges, or VO."""


class MobileTitleLengthViolationError(ValueError):
    """Raised when a YouTube title (> 65 chars) or Strava ride title (> 52 chars) exceeds mobile length limits."""


def assert_plain_human_storytelling(text: str, field_name: str = "text") -> str:
    """
    Enforce GEMINI.md Article XX (Plain-Human Storytelling Law):
    Reject raw cryptic physiological .FIT jargon (HRV, Perf Condition -7, Firstbeat Stamina, TSS, IF)
    across YouTube/Flickr titles, 00:00 chapter titles, V2 overlay badge strings, and VO cues.
    """
    if not text:
        return text
    s = str(text)
    m = PLAIN_HUMAN_JARGON_RE.search(s)
    if m:
        matched = m.group(0).strip()
        raise PlainHumanStorytellingViolationError(
            f"Article XX Plain-Human Storytelling Violation in {field_name}: cryptic physiological jargon "
            f"{matched!r} detected in {s!r}. Replace raw .FIT metrics with relatable plain-human phrasing "
            'such as "morning fatigue", "heavy legs", or "empty tank".'
        )
    return s


class YoutubeChapterSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    start_sec: float
    timecode: str
    title: str


class ThumbnailSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    mode: Literal["composite_ai", "preserve", "frame"] = "composite_ai"
    headline_text: str = "THE 140 BPM RULE"
    headline_text_ua: Optional[str] = None
    headline_text_ru: Optional[str] = None
    hero_image: Optional[str] = None
    prop_image: Optional[str] = None


class YoutubeMetadataSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_name: str
    recording_date: Optional[str] = None
    video_file: str
    thumbnail_file: Optional[str] = None
    thumbnail_timestamp_sec: float = 15.0
    title: str
    title_ua: Optional[str] = None
    title_ru: Optional[str] = None
    title_alternatives: list[str] = Field(default_factory=list)
    playlists: list[str] = Field(default_factory=list)
    description: str
    localizations: dict[str, dict[str, str]] = Field(default_factory=dict)
    srt_files: dict[str, str] = Field(default_factory=dict)
    narration_scripts: dict[str, dict[str, str]] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    category_id: str = "17"
    release_tier: Literal["main_feature", "lab_exercise"] = "main_feature"
    privacy_status: Literal["unlisted", "public", "private"] = "unlisted"
    made_for_kids: bool = False
    chapters: list[YoutubeChapterSpec] = Field(default_factory=list)
    music_credits: list[str] = Field(default_factory=list)
    related_youtube_links: list[str] = Field(default_factory=list)
    published_youtube_url: Optional[str] = None
    published_video_id: Optional[str] = None
    edition_urls: dict[str, str] = Field(default_factory=dict)
    caption_hashes: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def from_file(cls, path: Path) -> "YoutubeMetadataSpec":
        return cls.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


class FlickrReleaseSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_name: str
    cat_dir: str
    video_file: str
    title: str
    description: str
    tags: list[str] = Field(default_factory=list)
    album_title: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    is_public: bool = False
    is_friend: bool = True
    is_family: bool = True
    extra: dict[str, Any] = Field(default_factory=dict)
