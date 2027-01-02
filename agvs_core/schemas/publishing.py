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

TOPONYM_GLOSSARY_RU_PREFIX = "📍 Места и маршрут:"

# 1. Dictionary parenthetical translation calques:
#    - `Палм-Спрингс («Пальмовые источники»)`, `Palm Springs («Пальмовые источники»)`
#    - `фитнес-клуб «Стальной» (Steel Gym)`, `клуб «Стальной» (Steel Gym)`
_RU_TOPONYM_PAREN_QUOTED_GLOSS_RE: re.Pattern[str] = re.compile(
    r"(?:[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9'’-]+(?:\s+[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9'’-]+){0,3})\s*"
    r"\(\s*[«„\"'][^()«»\"'\n]{2,64}[»“\"']\s*\)"
)
_RU_VENUE_QUOTED_CALQUE_LATIN_PAREN_RE: re.Pattern[str] = re.compile(
    r"[«„\"'][А-ЯЁа-яё0-9\s\-]{2,48}[»“\"']\s*\(\s*[A-Z][A-Za-z0-9'’&\s\.\-]{2,48}\s*\)"
)

# 2. Coined synthetic Slavic proper-noun city calques (`Горновидово`, `Краснолесье`, `Собороград`, etc.)
_RU_COINED_SYNTHETIC_TOPONYM_RE: re.Pattern[str] = re.compile(
    r"(?i)\b(?:"
    r"Горновидов[а-яё]*"
    r"|Краснолесь[а-яё]*"
    r"|Собороград[а-яё]*"
    r"|Пекарск[а-яё]*"
    r"|Пальмоисточников[а-яё]*"
    r"|Солнечнодолинск[а-яё]*"
    r"|Кошкоград[а-яё]*"
    r"|Полумесяцебухт[а-яё]*"
    r")\b"
)

# 3. Dead phonetic landform transliterations (`Палм-Кэньон`, `Индиан-Кэньонс`, `Таузанд-Палмс`, etc.)
_RU_DEAD_PHONETIC_LANDFORM_RE: re.Pattern[str] = re.compile(
    r"(?i)\b(?:"
    r"[а-яё-]+-кэньон(?:с|[а-яё]*)"
    r"|кэньонс?"
    r"|палм-каньон[а-яё]*"
    r"|индиан-к[эа]ньонс[а-яё]*"
    r"|таузанд-палм[сз][а-яё]*"
    r"|андреас-к[эа]ньон[а-яё]*"
    r"|такиц-к[эа]ньон[а-яё]*"
    r"|мюррей-к[эа]ньон[а-яё]*"
    r")\b"
)


class PlainHumanStorytellingViolationError(ValueError):
    """Raised when cryptic physiological/algorithmic .FIT jargon leaks into user-facing titles, chapters, badges, or VO."""


class MobileTitleLengthViolationError(ValueError):
    """Raised when a YouTube title (> 65 chars) or Strava ride title (> 52 chars) exceeds mobile length limits."""


class RuToponymStorytellingViolationError(ValueError):
    """Raised when `_RU` titles, hooks, or VO contain parenthetical dictionary calques, coined city nouns, or dead landform transliterations."""


class EditorialChaptersViolationError(ValueError):
    """Raised when YouTube `00:00` chapters leak raw VO transcript sentences, >54-char/tightly-spaced dumps, or `lab_exercise` chapter labels on `main_feature`."""


def format_toponym_glossary_ru(entries: list[str] | None) -> str:
    """Render `toponym_glossary_ru` items into a clean single-block footer line (`📍 Места и маршрут: A · B · C`)."""
    if not entries:
        return ""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in entries:
        if not isinstance(raw, str):
            continue
        item = raw.strip().lstrip("-•* ").strip()
        if item.startswith(TOPONYM_GLOSSARY_RU_PREFIX):
            item = item[len(TOPONYM_GLOSSARY_RU_PREFIX) :].strip()
        # Support a single entry containing ` · `-joined items
        parts = [p.strip() for p in item.split(" · ") if p.strip()] if " · " in item else ([item] if item else [])
        for p in parts:
            key = p.lower()
            if p and key not in seen:
                seen.add(key)
                cleaned.append(p)
    if not cleaned:
        return ""
    return f"{TOPONYM_GLOSSARY_RU_PREFIX} {' · '.join(cleaned)}"


def inject_toponym_glossary_ru(description: str, entries: list[str] | None) -> str:
    """Idempotently inject or update `📍 Места и маршрут: ...` inside a Russian YouTube or Flickr description."""
    glossary_line = format_toponym_glossary_ru(entries)
    desc = str(description or "")
    if not glossary_line:
        return desc
    if TOPONYM_GLOSSARY_RU_PREFIX in desc:
        return re.sub(
            r"(?m)^📍\s*Места и маршрут:[^\n]*$",
            glossary_line,
            desc,
        )
    stripped = desc.rstrip()
    if not stripped:
        return glossary_line
    # Insert cleanly above trailing `#Hashtag` or `🎬 Связанное видео` footer blocks when present
    m_tail = re.search(r"(?m)\n\n(?=(?:🎬\s+|#[A-Za-zА-Яа-яЁёІіЇїЄєҐґ]))", stripped)
    if m_tail:
        idx = m_tail.start()
        return f"{stripped[:idx].rstrip()}\n\n{glossary_line}{stripped[idx:]}"
    return f"{stripped}\n\n{glossary_line}"


def find_ru_toponym_violations(text: str, *, field_name: str = "ru_text") -> list[dict[str, str]]:
    """
    Scan Russian titles, opening description hooks, VO cues, or V2 story badges for v3.4 Toponym Strategy violations:
      1. Parenthetical dictionary brackets (`Палм-Спрингс («Пальмовые источники»)`, `клуб «Стальной» (Steel Gym)`),
      2. Coined synthetic Slavic city nouns (`Горновидово`, `Краснолесье`, `Собороград`),
      3. Untranslated dead phonetic landforms (`Палм-Кэньон`, `Индиан-Кэньонс`, `Таузанд-Палмс`).
    """
    if not text or not isinstance(text, str):
        return []
    # Exclude the explicit `📍 Места и маршрут:` glossary line itself from prose scans
    prose = re.sub(r"(?m)^📍\s*Места и маршрут:[^\n]*$", "", text)
    violations: list[dict[str, str]] = []
    for rx, v_kind, hint in (
        (
            _RU_TOPONYM_PAREN_QUOTED_GLOSS_RE,
            "parenthetical_dictionary_calque",
            "Weave place/venue meaning via a bracket-free Storyteller's Micro-Bridge or `📍 Места и маршрут:` footer glossary instead of `Name («Перевод»)`.",
        ),
        (
            _RU_VENUE_QUOTED_CALQUE_LATIN_PAREN_RE,
            "soviet_venue_replacement_bracket",
            "Keep the real Latin sign (`Steel Gym`, `Can Rafel`) visible in prose and weave meaning naturally instead of `«Стальной» (Steel Gym)`.",
        ),
        (
            _RU_COINED_SYNTHETIC_TOPONYM_RE,
            "coined_synthetic_city_calque",
            "Never coin artificial Slavic proper nouns (`Горновидово`); use the real Russian map name (`Маунтин-Вью`) and convey imagery organically.",
        ),
        (
            _RU_DEAD_PHONETIC_LANDFORM_RE,
            "dead_phonetic_landform_translit",
            "Translate natural landforms into living Russian (`Пальмовый каньон`, `Индейские каньоны`, `Оазис Тысячи Пальм`) instead of dead phonetic transliteration.",
        ),
    ):
        for m in rx.finditer(prose):
            matched = m.group(0).strip()
            violations.append(
                {
                    "field": field_name,
                    "kind": v_kind,
                    "matched": matched,
                    "message": f"{field_name}: {matched!r} ({v_kind}) — {hint}",
                }
            )
    return violations


def assert_clean_ru_toponyms(text: str, field_name: str = "ru_text") -> str:
    """Raise `RuToponymStorytellingViolationError` if `text` violates the v3.4 Russian Toponym & Venue Meaning System."""
    if not text:
        return text
    found = find_ru_toponym_violations(str(text), field_name=field_name)
    if found:
        first = found[0]
        raise RuToponymStorytellingViolationError(
            f"v3.4 Russian Toponym & Venue Meaning Violation in {first['message']}"
        )
    return text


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
    toponym_glossary_ru: list[str] = Field(default_factory=list)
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
