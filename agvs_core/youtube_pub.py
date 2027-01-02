"""YouTube Data API v3 publisher, Imperial-first metadata generator, SHA-256 `.srt` hash caching, and Facebook promo copy."""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from agvs_core.config import (
    assert_no_private_residence_pii,
    find_binary,
    find_private_residence_pii_leaks,
    get_cache_dir,
    get_exports_dir,
    get_studio_root,
    redact_private_residence_pii,
)
from agvs_core.release_pacing import (
    LAB_EXERCISE_PLAYLIST_TITLE,
    ReleaseCadenceChallengeError,
    check_public_release_cadence,
    enqueue_option_b_pair,
    enqueue_public_release,
    extract_video_id,
    hydrate_public_release_ledger,
    normalize_cli_leading_hyphen_video_ids,
    rebalance_fifo_release_queue,
    record_public_release,
)
from agvs_core.schemas.publishing import (
    TOPONYM_GLOSSARY_RU_PREFIX,
    EditorialChaptersViolationError,
    MobileTitleLengthViolationError,
    PlainHumanStorytellingViolationError,
    RuToponymStorytellingViolationError,
    assert_clean_ru_toponyms,
    assert_plain_human_storytelling,
    format_toponym_glossary_ru,
    inject_toponym_glossary_ru,
)

TICKS_PER_SEC = 254016000000
DEFAULT_YOUTUBE_PRIVACY_STATUS = "unlisted"

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

OAUTH_DIR = Path("~/.config/antigravity_youtube").expanduser()
TOKEN_FILE = OAUTH_DIR / "token.json"

YT_WIRE_LANG = {"en": "en", "ua": "uk", "ru": "ru", "es": "es", "tr": "tr"}
YT_LANG_NAMES = {"en": "English", "ua": "Українська (UA)", "ru": "Русский", "es": "Español", "tr": "Türkçe"}


def to_youtube_bcp47_lang(lang: str) -> str:
    """Map Studio local language code (`ua`) to YouTube Data API v3 BCP-47 wire code (`uk`)."""
    clean = (lang or "en").strip().lower()
    return YT_WIRE_LANG.get(clean, clean)


def get_yt_index_path() -> Path:
    return get_studio_root() / "00_Archive_Indexes" / "youtube_motion_index.jsonl"


def compute_srt_sha256(srt_path: Path) -> str:
    return hashlib.sha256(srt_path.read_bytes()).hexdigest()


def resolve_thumbnail_headline(
    cli_thumb_text: str | None,
    storyboard_thumb_cfg: dict[str, Any] | None = None,
    key: str = "headline_text",
    fallback: str = "MALLORCA CYCLING",
) -> str:
    """Honor explicit CLI `--thumb-text` when provided; otherwise read Storyboard Section 5 `headline_text`."""
    if cli_thumb_text is not None and str(cli_thumb_text).strip():
        return str(cli_thumb_text).strip()
    if storyboard_thumb_cfg and storyboard_thumb_cfg.get(key):
        val = str(storyboard_thumb_cfg[key]).strip()
        if val:
            return val
    return fallback


def should_skip_video_insert_on_resume(
    meta: dict[str, Any],
    force_reupload: bool = False,
    edition_key: str | None = None,
) -> bool:
    """
    Prevent duplicate 1,600-quota-unit `videos.insert` calls when resuming a partially completed
    upload where `published_video_id` (or `edition_urls[edition_key]`) was already persisted.
    """
    if force_reupload:
        return False
    if edition_key:
        ed_urls = meta.get("edition_urls") or {}
        return bool(ed_urls.get(edition_key))
    return bool(meta.get("published_video_id") or meta.get("youtube_video_id"))


def fmt_mmss(sec: float) -> str:
    sec_i = max(0, int(round(sec)))
    m, s = divmod(sec_i, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def fmt_srt_tc(sec: float) -> str:
    sec = max(0.0, float(sec))
    whole = int(sec)
    ms = int(round((sec - whole) * 1000))
    if ms >= 1000:
        whole += 1
        ms -= 1000
    m, s = divmod(whole, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


MAX_EDITORIAL_CHAPTER_CHARS = 54
MIN_EDITORIAL_CHAPTER_SPACING_S = 25.0
MAX_EDITORIAL_CHAPTER_COUNT = 10

_SPELLED_ONES: dict[str, int] = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_SPELLED_TENS: dict[str, int] = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_COMPOUND_TENS_RE = re.compile(
    r"(?i)\b(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[-\s]+(one|two|three|four|five|six|seven|eight|nine)\b"
)
_SINGLE_NUM_BEFORE_UNIT_RE = re.compile(
    r"(?i)\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
    r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
    r"(?=[-\s]+(?:mph|km/h|kph|w\b|watts?\b|mi\b|miles?\b|km\b|ft\b|feet\b|years?\b|clicks?\b|percent\b|%|sec(?:onds?)?\b|min(?:utes?)?\b|riders?\b|ravens?\b))"
)
_FIRST_PERSON_TRANSCRIPT_CHAPTER_RE = re.compile(
    r"(?i)^(?:"
    r"i['’]m\b|i\s+am\b|i['’]ve\b|i\s+have\b|i\s+was\b|i\s+just\b|i\s+think\b|i\s+decided\b|i\s+turn(?:ed)?\b"
    r"|today\s+i\b|here\s+i\b|so\s+i\b|now\s+i\b|we['’]re\s+rolling\b|let['’]s\s+see\s+if\s+i\b"
    r"|ну\s+вот\s+я\b|сегодня\s+я\b|сейчас\s+я\b|я\s+сейчас\b|я\s+еду\b|тут\s+я\b"
    r")"
)
_LAB_BENCHMARK_CHAPTER_RE = re.compile(
    r"(?i)(?:"
    r"\bhorizon\s*balancing(?:\s+(?:test|vs|proof|benchmark))?\b"
    r"|\brocks?teady\s+vs\b"
    r"|\bbenchtop(?:\s+qs)?\s+proof\b"
    r"|\b\d+\s*clicks?\s*=\s*c[123]\b"
    r"|\bc[123]\s*=\s*(?:standard|wide|ultra[-\s]?wide)\b"
    r"|\bqs\s+(?:preset|button)\s+(?:test|proof)\b"
    r"|\bmic\s+mini\s+nc\s+test\b"
    r"|\bfov\s+benchmark\b"
    r")"
)
_INLINE_CROSS_LOCALE_HEADER_RE = re.compile(
    r"(?m)^(?:🇪🇸\s*EN\s+ESPAÑOL|🇺🇦\s*УКРАЇНСЬКОЮ|🌐\s*ПО-РУССКИ)\s*$"
)
_STANDALONE_HASHTAG_TOKEN_RE = re.compile(r"(?<![/\w&])#[^\s#]+")


def _replace_spelled_out_chapter_numbers(text: str) -> str:
    def _sub_compound(m: re.Match[str]) -> str:
        val = _SPELLED_TENS[m.group(1).lower()] + _SPELLED_ONES[m.group(2).lower()]
        return str(val)

    def _sub_single(m: re.Match[str]) -> str:
        w = m.group(1).lower()
        val = _SPELLED_TENS.get(w, _SPELLED_ONES.get(w, 0))
        return str(val)

    out = _COMPOUND_TENS_RE.sub(_sub_compound, text)
    out = _SINGLE_NUM_BEFORE_UNIT_RE.sub(_sub_single, out)
    out = re.sub(r"(?i)\b(\d+)\s+percent\b", r"\1%", out)
    return out


def normalize_editorial_chapter_label(label: str, *, max_chars: int = MAX_EDITORIAL_CHAPTER_CHARS) -> str:
    """Normalize a chapter label into a concise `<= 54`-char editorial phrase using numerals instead of spelled-out TTS words."""
    from agvs_core.strava_intel import _trim_at_word_boundary

    s = str(label or "").strip()
    if not s:
        return ""
    s = re.sub(r"^\d{4}-\d{2}-\d{2}\s*[·•\-–—]\s*", "", s)
    s = re.sub(r"^(?:Scene|Act)\s*[0-9IVX]+\s*[:\-–—]\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*\(`?\d{1,2}:\d{2}(?:\.\d+)?(?:\s*[–\-—]\s*\d{1,2}:\d{2}(?:\.\d+)?)?`?\)\s*$", "", s)
    s = re.sub(r"[`*_]+", "", s)
    s = _replace_spelled_out_chapter_numbers(s)
    s = re.sub(r"\s+", " ", s).strip().rstrip(".")
    if len(s) > max_chars:
        for sep in (" — ", " – ", " · ", ": "):
            if sep in s:
                head = s.split(sep, 1)[0].strip()
                if 8 <= len(head) <= max_chars:
                    s = head
                    break
    if len(s) > max_chars:
        s = _trim_at_word_boundary(s, max_chars).rstrip(" ,;:-—–.")
    return s


def build_editorial_chapters(
    *,
    spec_data: dict[str, Any] | None = None,
    storyboard_text: str = "",
    min_spacing_s: float = MIN_EDITORIAL_CHAPTER_SPACING_S,
    max_chapters: int = MAX_EDITORIAL_CHAPTER_COUNT,
) -> list[tuple[float, str]]:
    """
    Build YouTube `00:00` editorial chapters strictly from explicit `timeline_spec.json -> chapters`
    or `Storyboard.md` scene headers (`>= 25s` spacing, `<= 54` chars, `<= 10` chapters, NEVER from `.fcproj` `caption_tracks`).
    """
    candidates: list[tuple[float, str]] = []
    if isinstance(spec_data, dict) and isinstance(spec_data.get("chapters"), list):
        for ch_it in spec_data["chapters"]:
            if isinstance(ch_it, dict):
                raw_lbl = str(ch_it.get("label") or ch_it.get("title") or "").strip()
                if raw_lbl:
                    st_val = float(ch_it.get("start_s", ch_it.get("start_sec", 0.0)) or 0.0)
                    candidates.append((max(0.0, st_val), raw_lbl))

    if not candidates and storyboard_text:
        for sm in re.finditer(
            r"^###\s*Scene\s*\d+:\s*([^\n]+?)\s*\(`?(\d+):(\d+(?:\.\d+)?)`?",
            storyboard_text,
            re.MULTILINE,
        ):
            sc_title = sm.group(1).strip()
            sc_sec = int(sm.group(2)) * 60 + float(sm.group(3))
            candidates.append((sc_sec, sc_title))

        if not candidates:
            for row in re.finditer(
                r"\|\s*\*\*(\d+)\*\*\s*\|\s*\*\*`?([0-9.]+)\s*[–-]\s*([0-9.]+)`?\*\*\s*\|\s*`?[0-9.]+s?`?\s*\|\s*([^\|]+)\|\s*([^\|]+)\|",
                storyboard_text,
            ):
                candidates.append((float(row.group(2)), row.group(5).strip()))

    if not candidates:
        return []

    candidates.sort(key=lambda x: x[0])
    spaced: list[tuple[float, str]] = []
    for st, raw_lbl in candidates:
        clean_lbl = normalize_editorial_chapter_label(raw_lbl)
        if not clean_lbl:
            continue
        if not spaced:
            spaced.append((0.0, clean_lbl))
        elif st - spaced[-1][0] >= min_spacing_s:
            spaced.append((round(st, 1), clean_lbl))

    if len(spaced) > max_chapters and max_chapters >= 2:
        # Subsample evenly while preserving `00:00` opening and final chapter anchor
        picked_indices = [0]
        inner_slots = max_chapters - 2
        for i in range(1, inner_slots + 1):
            idx = int(round(i * (len(spaced) - 1) / (inner_slots + 1)))
            if idx not in picked_indices:
                picked_indices.append(idx)
        if (len(spaced) - 1) not in picked_indices:
            picked_indices.append(len(spaced) - 1)
        spaced = [spaced[idx] for idx in sorted(picked_indices)]

    return spaced


def _parse_mmss_to_seconds(tc: str) -> float | None:
    parts = [p.strip() for p in str(tc or "").strip().split(":")]
    try:
        if len(parts) == 2:
            return int(parts[0]) * 60.0 + float(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])
    except Exception:
        return None
    return None


def assert_clean_editorial_chapters(
    chapters: list[Any] | None,
    *,
    release_tier: str = "main_feature",
    context: str = "youtube_metadata.json",
) -> None:
    """
    Validate YouTube `00:00` chapters against raw first-person VO transcript leaks (`MrFvwYcX5ls` bug),
    over-dense / over-long chapter dumps, and engineering-lab chapter titles on `main_feature` releases.
    """
    if not chapters:
        return
    is_main_feature = str(release_tier or "main_feature").strip().lower() != "lab_exercise"
    parsed: list[tuple[float | None, str]] = []
    for item in chapters:
        if isinstance(item, dict):
            lbl = str(item.get("title") or item.get("label") or "").strip()
            st = float(item["start_sec"]) if item.get("start_sec") is not None else (
                float(item["start_s"]) if item.get("start_s") is not None else _parse_mmss_to_seconds(str(item.get("timecode") or ""))
            )
            parsed.append((st, lbl))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            st_raw, lbl_raw = item[0], item[1]
            st = float(st_raw) if isinstance(st_raw, (int, float)) else _parse_mmss_to_seconds(str(st_raw))
            parsed.append((st, str(lbl_raw).strip()))

    if len(parsed) > 12:
        raise EditorialChaptersViolationError(
            f"Editorial Chapter Density Violation in {context}: {len(parsed)} chapters exceeds 10-chapter editorial ceiling "
            "(likely raw `.fcproj` caption_tracks leak; author 4–10 concise editorial chapters instead)."
        )

    prev_st: float | None = None
    for idx, (st, lbl) in enumerate(parsed):
        if not lbl:
            continue
        if len(lbl) > MAX_EDITORIAL_CHAPTER_CHARS:
            raise EditorialChaptersViolationError(
                f"Editorial Chapter Length Violation in {context}: chapters[{idx}] ({len(lbl)} chars > {MAX_EDITORIAL_CHAPTER_CHARS}) "
                f"{lbl!r}. Use a concise 2–6 word editorial label."
            )
        words = lbl.split()
        if _FIRST_PERSON_TRANSCRIPT_CHAPTER_RE.search(lbl) or len(words) > 10 or (len(words) >= 7 and lbl.endswith((".", "?", "!"))):
            raise EditorialChaptersViolationError(
                f"Raw First-Person Transcript Chapter Leak in {context}: chapters[{idx}] {lbl!r}. "
                "Replace raw spoken VO sentences with concise 2–6 word third-person editorial headers."
            )
        if is_main_feature and _LAB_BENCHMARK_CHAPTER_RE.search(lbl):
            raise EditorialChaptersViolationError(
                f"Engineering-Lab Chapter Label Blocked on main_feature in {context}: chapters[{idx}] {lbl!r}. "
                "Either set `release_tier: 'lab_exercise'` or rewrite as an audience-facing story chapter."
            )
        if st is not None and prev_st is not None and (st - prev_st) < (MIN_EDITORIAL_CHAPTER_SPACING_S - 1e-3):
            raise EditorialChaptersViolationError(
                f"Editorial Chapter Spacing Violation in {context}: chapters[{idx}] ({lbl!r} @ {st:.1f}s) is only "
                f"{st - prev_st:.1f}s after previous chapter (< {MIN_EDITORIAL_CHAPTER_SPACING_S:.0f}s minimum spacing)."
            )
        if st is not None:
            prev_st = st


def strip_inline_cross_locale_hashtags(description: str, *, primary_lang: str = "en") -> str:
    """
    Strip standalone `#Hashtag` tokens (preserving URL `#fragment` anchors like `ride-map/#slug`) from inline
    `🇺🇦 УКРАЇНСЬКОЮ`, `🌐 ПО-РУССКИ`, and `🇪🇸 EN ESPAÑOL` sub-blocks inside primary descriptions so YouTube
    never pins Cyrillic/foreign hashtags above the English watch-page title (`oQr4czJQjGs` fix).
    """
    if not description:
        return ""
    m_first = _INLINE_CROSS_LOCALE_HEADER_RE.search(description)
    if not m_first:
        return description

    head_section = description[: m_first.start()]
    tail_section = description[m_first.start() :]

    # Preserve the final primary-locale hashtag footer line at the very bottom of the primary description
    preserved_footer = ""
    tail_lines = tail_section.rstrip().splitlines()
    if tail_lines:
        last_ln = tail_lines[-1].strip()
        if last_ln.startswith("#"):
            is_cyr_line = bool(re.search(r"[\u0400-\u04FF]", last_ln))
            norm_prim = (primary_lang or "en").strip().lower()
            if (norm_prim == "en" and not is_cyr_line) or (norm_prim in ("ru", "ua", "uk") and is_cyr_line):
                preserved_footer = last_ln
                tail_lines = tail_lines[:-1]
                while tail_lines and not tail_lines[-1].strip():
                    tail_lines.pop()

    cleaned_inline_lines: list[str] = []
    for ln in tail_lines:
        scrubbed_ln = _STANDALONE_HASHTAG_TOKEN_RE.sub("", ln)
        scrubbed_ln = re.sub(r"[ \t]{2,}", " ", scrubbed_ln).rstrip()
        # Drop lines that consisted solely of hashtags
        if ln.strip().startswith("#") and not scrubbed_ln.strip():
            continue
        cleaned_inline_lines.append(scrubbed_ln)

    rebuilt_inline = "\n".join(cleaned_inline_lines)
    rebuilt_inline = re.sub(r"\n{3,}", "\n\n", rebuilt_inline).rstrip()
    out = f"{head_section}{rebuilt_inline}"
    if preserved_footer:
        out = f"{out.rstrip()}\n\n{preserved_footer}"
    return out


def extract_cues_and_chapters_from_fcproj(fcproj_path: Path) -> tuple[list[tuple[float, float, str]], list[tuple[float, str]], list[str]]:
    proj_dir = fcproj_path.parent
    spec_data: dict[str, Any] = {}
    spec_json = proj_dir / "timeline_spec.json"
    if spec_json.exists():
        try:
            spec_data = json.loads(spec_json.read_text(encoding="utf-8"))
        except Exception:
            spec_data = {}
    sb_path = proj_dir / "Storyboard.md"
    sb_text = sb_path.read_text(encoding="utf-8") if sb_path.exists() else ""
    chapters = build_editorial_chapters(spec_data=spec_data, storyboard_text=sb_text)

    if not fcproj_path.exists():
        return [], chapters, []

    data = json.loads(fcproj_path.read_text(encoding="utf-8"))
    items = data.get("project", {}).get("items", {})
    seq_id = str(data.get("view", {}).get("active_sequence") or 98)
    seq = items.get(seq_id, {}).get("kind", {}).get("Sequence", {})

    raw_cues: list[tuple[float, float, str]] = []
    for ct in seq.get("caption_tracks", []):
        for cap in ct.get("captions", []):
            st = cap.get("start", 0) / TICKS_PER_SEC
            dur = cap.get("duration", int(3.5 * TICKS_PER_SEC)) / TICKS_PER_SEC
            txt = cap.get("text", "").strip()
            if txt:
                raw_cues.append((st, st + dur, txt))
    raw_cues.sort(key=lambda x: x[0])

    spec_bgm_by_name: dict[str, str] = {}
    if spec_data:
        spec_refs: list[str] = []
        if spec_data.get("bgm_track"):
            spec_refs.append(str(spec_data["bgm_track"]))
        for bt in spec_data.get("bgm_tracks") or []:
            if isinstance(bt, dict) and (bt.get("file") or bt.get("track")):
                spec_refs.append(str(bt.get("file") or bt.get("track")))
        for ref in spec_refs:
            spec_bgm_by_name[Path(ref).name] = ref

    music_tracks: list[str] = []
    audio_tracks = seq.get("audio_tracks", [])
    if len(audio_tracks) > 1:
        for clip in audio_tracks[1].get("items", []):
            name = clip.get("name", "")
            resolved_ref = spec_bgm_by_name.get(name, name)
            if resolved_ref and resolved_ref not in music_tracks:
                music_tracks.append(resolved_ref)

    return raw_cues, chapters, music_tracks


def write_srt(cues: list[tuple[float, float, str]], out_path: Path) -> None:
    lines: list[str] = []
    for idx, (st, end, txt) in enumerate(cues, 1):
        lines.extend([str(idx), f"{fmt_srt_tc(st)} --> {fmt_srt_tc(end)}", txt, ""])
    out_path.write_text("\n".join(lines), encoding="utf-8")


def format_music_credit(filename: str) -> str:
    norm = str(filename).strip()
    if norm.startswith("matched_ride_music/"):
        raw_stem = Path(norm).stem
        if "_-_" in raw_stem:
            art, trk = raw_stem.split("_-_", 1)
            return f'"{trk.replace("_", " ").strip()}" by {art.replace("_", " ").strip()}'
        return f'"{raw_stem.replace("_", " ").strip()}"'
    if norm.startswith("personal_music/"):
        rel_parts = Path(norm[len("personal_music/") :]).parts
        raw_stem = Path(rel_parts[-1]).stem if rel_parts else Path(norm).stem
        clean_title = re.sub(r"^\d+[\s._-]*", "", raw_stem).strip() or raw_stem
        if len(rel_parts) >= 3:
            return f'"{clean_title}" by {rel_parts[0]} ({rel_parts[1]})'
        if len(rel_parts) == 2:
            return f'"{clean_title}" by {rel_parts[0]}'
        return f'"{clean_title}"'
    stem = Path(norm).stem
    parts = stem.split("_")
    if len(parts) >= 5 and parts[3] == "ES":
        bpm, mood, track, artist = parts[0], parts[1], parts[2], parts[4]
        track_spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", track)
        artist_spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", artist)
        return f'"{track_spaced}" by {artist_spaced} (Epidemic Sound, {bpm})'
    if len(parts) >= 4:
        bpm, mood, track, artist = parts[0], parts[1], parts[2], parts[3]
        track_spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", track)
        return f'"{track_spaced}" by {artist} ({mood}, {bpm})'
    return stem


def extract_thumbnail(mp4_path: Path, out_jpg: Path, timestamp_sec: float = 51.0) -> bool:
    if not mp4_path.exists():
        return False
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = find_binary("ffmpeg") or "ffmpeg"
    subprocess.run(
        [
            ffmpeg_bin,
            "-ss", f"{timestamp_sec:.3f}",
            "-i", str(mp4_path),
            "-vf", "scale=1920:1080",
            "-vframes", "1",
            "-q:v", "2",
            "-update", "1",
            str(out_jpg),
            "-y",
        ],
        capture_output=True,
        check=True,
    )
    return out_jpg.exists()


def generate_composite_thumbnail(
    out_jpg: Path,
    headline_text: str,
    hero_img_path: Path | None = None,
    prop_img_path: Path | None = None,
    backdrop_img_path: Path | None = None,
    is_cycling: bool = True,
    extra_critic_feedback: str | None = None,
) -> bool:
    from agvs_core.qa_critic import open_rgb_image_any_format

    load_dotenv_if_needed()
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return False
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        contents: list[Any] = []
        has_hero = bool(hero_img_path and Path(hero_img_path).exists())
        has_prop = bool(prop_img_path and Path(prop_img_path).exists())
        has_backdrop = bool(backdrop_img_path and Path(backdrop_img_path).exists())

        if has_hero and hero_img_path is not None:
            contents.append(
                "REFERENCE IMAGE A (PRESENT-DAY HERO SUBJECT & EXACT KIT/BIKE — PRESERVE THIS EXACT PERSON, "
                "HELMET, SUNGLASSES, JERSEY/SKINSUIT COLORS & CLUB LOGOS, AND EXACT BICYCLE FRAME COLOR/BRAND):"
            )
            contents.append(open_rgb_image_any_format(Path(hero_img_path), max_dim=1920))
        if has_prop and prop_img_path is not None:
            contents.append(
                "REFERENCE IMAGE B (SECONDARY MEMORY / PROP INSET PHOTO — PLACE INSIDE AN ANGLED WHITE-BORDERED "
                "PHOTO CARD IN THE LOWER-RIGHT SHOWING COMPLETE FACES/SUBJECTS, NEVER A HEADLESS TORSO CROP):"
            )
            contents.append(open_rgb_image_any_format(Path(prop_img_path), max_dim=1440))
        if has_backdrop and backdrop_img_path is not None:
            contents.append(
                "REFERENCE IMAGE C (SCENIC LANDMARK / ROAD BACKDROP — KEEP CENTERPIECE LANDMARKS, ROCK ARCHES, "
                "PALM OASES, AND MOUNTAINS CRISP AND RECOGNIZABLE):"
            )
            contents.append(open_rgb_image_any_format(Path(backdrop_img_path), max_dim=1920))

        bg_clause = (
            "over the crisp, sharp, well-lit landmark/scenic backdrop from REFERENCE IMAGE C (keep any centerpiece landmark, rock arch, palm gorge, stage, or mountain sharp and clearly recognizable—never blur out a hero landmark!)"
            if has_backdrop
            else ("over a clean scenic cycling road background" if is_cycling else "over a warm festive evening background")
        )
        if has_hero:
            if is_cycling:
                subject_clause = (
                    "Place the EXACT real cyclist from REFERENCE IMAGE A on the left (CRITICAL IDENTITY, KIT & BIKE LOCK: "
                    "preserve 100% of his real face, age, helmet color & decals, sunglasses, exact jersey/skinsuit colors "
                    "& club lettering/logos, gloves, shorts, and his EXACT road bicycle frame color gradient, brand lettering, "
                    "wheels, and bottles visible in REFERENCE IMAGE A—NEVER invent a different cyclist, NEVER add a black vest/gilet "
                    "or change kit colors, and NEVER substitute a black or generic bicycle!)"
                )
            else:
                subject_clause = (
                    "Place the EXACT real person/couple from REFERENCE IMAGE A on the left (preserving their exact real faces, "
                    "glasses, and outfits with 100% fidelity—strictly NO bicycles and NO invented strangers!)"
                )
            avoid_face_lbl = "the cyclist's face or helmet" if is_cycling else "either person's face"
        else:
            # STRICT BAN ON SYNTHETIC HUMANS WHEN NO SAME-RIDE HERO PORTRAIT EXISTS
            subject_clause = (
                "CRITICAL AUTHENTICITY RULE — NO HERO PORTRAIT WAS PROVIDED: STRICTLY DO NOT generate, draw, or add "
                "any human cyclist, rider, face, or person anywhere in the foreground! Let the dramatic real scenery/landmark"
            )
            bg_clause = (
                "from REFERENCE IMAGE C fill the 16:9 frame cleanly with high-impact contrast"
                if has_backdrop
                else "fill the 16:9 frame cleanly"
            )
            avoid_face_lbl = "any centerpiece landmark"

        inset_clause = (
            ", and place a clean white-bordered angled Polaroid photo card of REFERENCE IMAGE B in the lower-right "
            "(leaving margin for YouTube's bottom-right duration badge, and showing the complete recognizable people/faces "
            "or landmark from REFERENCE IMAGE B—NEVER crop off anyone's head or show a headless handlebar/torso crop!). "
            if has_prop
            else " (do NOT add any Polaroid inset card or secondary cutout since no REFERENCE IMAGE B was provided). "
        )
        retry_clause = (
            f" MANDATORY CORRECTION FROM PREVIOUS QA REJECTION: {extra_critic_feedback}"
            if extra_critic_feedback
            else ""
        )
        prompt = (
            f"Create a high-impact 16:9 YouTube thumbnail in the style of YouTube Studio's thumbnail designer. "
            f"{subject_clause} {bg_clause}"
            f"{inset_clause}"
            f"Across the top, render the bold ALL-CAPS headline '{headline_text}' in high-contrast yellow and white "
            f"condensed sans-serif typography with a clean black outline and drop shadow—strictly avoiding covering {avoid_face_lbl} "
            f"or any centerpiece landmark.{retry_clause}"
        )
        contents.append(prompt)
        from agvs_core.config import get_thumbnail_compositor_model_id, get_thumbnail_thinking_level

        thumb_model = get_thumbnail_compositor_model_id()
        thumb_thinking = get_thumbnail_thinking_level()
        cfg_kwargs: dict[str, Any] = {
            "response_modalities": ["IMAGE"],
            "image_config": types.ImageConfig(aspect_ratio="16:9"),
        }
        if "nano-banana" in thumb_model and hasattr(types, "ThinkingConfig"):
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thumb_thinking)
        try:
            resp = client.models.generate_content(
                model=thumb_model,
                contents=contents,
                config=types.GenerateContentConfig(**cfg_kwargs),
            )
        except Exception:
            resp = client.models.generate_content(
                model="gemini-3-pro-image",
                contents=contents,
                config=types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio="16:9"),
                ),
            )
        for part in resp.candidates[0].content.parts:
            if part.inline_data:
                out_jpg.write_bytes(part.inline_data.data)
                return out_jpg.exists()
    except Exception as exc:
        print(f"[warn] generate_composite_thumbnail failed: {exc}", file=sys.stderr)
    return False


def localize_existing_thumbnail(
    base_jpg: Path,
    out_jpg: Path,
    lang_label: str,
    original_headline: str,
    localized_headline: str,
) -> bool:
    load_dotenv_if_needed()
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key or not base_jpg.exists():
        return False
    try:
        from google import genai
        from google.genai import types
        from PIL import Image

        client = genai.Client(api_key=api_key)
        prompt = (
            f"Keep this exact image, people, background, and prop cutout 100% identical, "
            f"and ONLY replace the top text \"{original_headline}\" with the exact {lang_label} text "
            f"\"{localized_headline}\" (spell every letter identically to \"{localized_headline}\") in the exact same bold uppercase sans-serif font, size, "
            f"drop shadow, and yellow-white word color pattern."
        )
        from agvs_core.config import get_thumbnail_compositor_model_id, get_thumbnail_thinking_level

        thumb_model = get_thumbnail_compositor_model_id()
        thumb_thinking = get_thumbnail_thinking_level()
        loc_kwargs: dict[str, Any] = {
            "response_modalities": ["IMAGE"],
            "image_config": types.ImageConfig(aspect_ratio="16:9"),
        }
        if "nano-banana" in thumb_model and hasattr(types, "ThinkingConfig"):
            loc_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thumb_thinking)
        try:
            resp = client.models.generate_content(
                model=thumb_model,
                contents=[Image.open(base_jpg), prompt],
                config=types.GenerateContentConfig(**loc_kwargs),
            )
        except Exception:
            resp = client.models.generate_content(
                model="gemini-3-pro-image",
                contents=[Image.open(base_jpg), prompt],
                config=types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio="16:9"),
                ),
            )
        for part in resp.candidates[0].content.parts:
            if part.inline_data:
                out_jpg.write_bytes(part.inline_data.data)
                return out_jpg.exists()
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# Facebook Promo Copy Generator (3-Line Visual-First Law — Zero "See More" Fold)
# ---------------------------------------------------------------------------
FB_HOOK_MAX_CHARS = 165


def summarize_fb_three_line_hook(raw_text: str, fallback_title: str, max_chars: int = FB_HOOK_MAX_CHARS) -> str:
    """Distill a multi-paragraph description into a single punchy teaser line (<= max_chars) so FB never collapses behind 'See more'."""
    cleaned = re.sub(r"\s+", " ", (raw_text or "").lstrip(">*•- ")).strip()
    if not cleaned:
        cleaned = fallback_title.strip()
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()]
    first = sentences[0] if sentences else cleaned
    if len(first) <= max_chars:
        return first
    # Prefer trimming cleanly at an em-dash, semicolon, or comma boundary before max_chars
    window = first[: max_chars - 1]
    for sep in (" — ", "—", "; ", ", "):
        idx = window.rfind(sep)
        if idx >= int(max_chars * 0.55):
            return window[:idx].rstrip(" ,;—-") + "…"
    sp = window.rfind(" ")
    cut = window[:sp] if sp > 40 else window
    return cut.rstrip(" ,;—-.") + "…"


def build_facebook_promo(
    project_dir: Path,
    meta: dict[str, Any] | None = None,
    live_url: str | None = None,
    edition_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    project_dir = Path(project_dir).expanduser().resolve()
    project_name = project_dir.name

    if meta is None:
        json_p = project_dir / "youtube_metadata.json"
        meta = json.loads(json_p.read_text(encoding="utf-8")) if json_p.exists() else {}

    yt_url = live_url or meta.get("published_youtube_url") or "https://www.youtube.com/watch?v=YOUR_VIDEO_ID"
    editions = edition_urls or meta.get("edition_urls") or {}
    title = meta.get("title", project_name.replace("_", " "))
    desc = meta.get("description", "")
    chapters = meta.get("chapters", [])
    locs = meta.get("localizations", {})

    has_ua = bool(editions.get("ua") or locs.get("ua"))
    has_es = bool(editions.get("es") or locs.get("es"))
    has_other_langs = bool(has_ua or has_es or editions.get("ru") or locs.get("ru") or meta.get("published_flickr_url"))
    lang_note = ""
    if has_ua:
        lang_note = "(🇺🇦 Українська та інші мовні версії — за посиланнями в описі та коментарях на YouTube)"
    elif has_es:
        lang_note = "(🇪🇸 Versión completa en español disponible en la descripción y el primer comentario en YouTube)"
    elif has_other_langs:
        lang_note = "(Links to other language versions in the YouTube description & comments)"

    clean_title = re.sub(r"^\d{4}-\d{2}-\d{2}\s*[·\-–]\s*", "", title)
    prim_lang = (meta.get("default_language") or meta.get("primary_language") or "en").strip().lower()
    fb_source_desc = desc
    fb_title = title
    if prim_lang != "en" and locs.get("en", {}).get("description"):
        fb_source_desc = locs["en"]["description"]
        fb_title = meta.get("title_en") or locs["en"].get("title") or title
    desc_paras = [
        p.strip()
        for p in fb_source_desc.split("━━━━━━━━━━━━━━━━━━━━")[0].split("\n\n")
        if p.strip() and not p.startswith(("━", "📊", "⏱️", "🎵", "🌐", "🔊", "#"))
    ]
    lead_summary = desc_paras[0] if desc_paras else f"Highlights and scenes from {clean_title}."
    second_summary = desc_paras[1] if len(desc_paras) > 1 else ""
    short_hook_en = summarize_fb_three_line_hook(lead_summary, clean_title)
    yt_cta_suffix = " (other languages in description)" if has_other_langs else ""

    # Auto-resolve Strava activity URL for cycling/GPX projects if not yet cached in metadata
    skip_strava = str(meta.get("strava_publishing", "")).strip().lower() == "skip"
    strava_url = "" if skip_strava else str(meta.get("strava_url") or "").strip()
    strava_activity_id = None if skip_strava else meta.get("strava_activity_id")
    if not strava_url and not skip_strava:
        try:
            from agvs_core.strava_intel import resolve_project_strava_activity
            s_info = resolve_project_strava_activity(project_dir, activity_id=strava_activity_id)
            if s_info:
                strava_activity_id = s_info["activity_id"]
                strava_url = s_info["strava_url"]
                meta["strava_activity_id"] = strava_activity_id
                meta["strava_url"] = strava_url
        except Exception:
            pass
    strava_line_ru = f"\n\n🧡 Трек и телеметрия в Strava: {strava_url}" if strava_url else ""

    # 3-LINE VISUAL-FIRST FACEBOOK LAW (Dec 2026 Empirical 20-vs-10 A/B Standard):
    # Keep Personal Feed copy strictly <= 3 lines (zero blank-line sprawl, zero "See more" collapse)
    # so the 16:9 YouTube composite thumbnail (or native hero photo) dominates the viewport!
    # IMPORTANT: When both Strava and YouTube URLs are included, place Strava on Line 2 and end Line 3
    # on the YouTube URL so Facebook's Lexical composer selects the 16:9 YOUTUBE.COM preview card!
    cta_line = (
        f"🧡 Strava: {strava_url}  ·  🎬 4K Video{yt_cta_suffix}:"
        if strava_url
        else f"🎬 Watch in 4K{yt_cta_suffix}:"
    )
    opt1_body = f"{short_hook_en}\n{cta_line}\n{yt_url}"

    opt2_body = f"{short_hook_en}\n🎬 Full 4K film in the first comment 👇"
    opt2_first_comment = (
        f"🎬 Watch in 4K{yt_cta_suffix}: {yt_url}"
        + (f"\n🧡 Strava: {strava_url}" if strava_url else "")
    )

    ua_raw = locs.get("ua", {}).get("description", "").split("\n\n")[0] if locs.get("ua") else ""
    ru_raw = locs.get("ru", {}).get("description", "").split("\n\n")[0] if locs.get("ru") else ""
    second_lang_hook = summarize_fb_three_line_hook(ua_raw or ru_raw, clean_title, max_chars=140) if (ua_raw or ru_raw) else ""
    opt3_lines = [short_hook_en]
    if second_lang_hook and second_lang_hook != short_hook_en:
        opt3_lines.append(second_lang_hook)
    opt3_lines.append(f"🎬 4K: {yt_url}")
    opt3_body = "\n".join(opt3_lines[:3])

    ru_title = locs.get("ru", {}).get("title", title)
    date_match = re.search(r"(\d{4}-\d{2}-\d{2})", project_name)
    date_str = date_match.group(1) if date_match else ""
    flickr_title = f"{date_str} · {ru_title}" if date_str and not ru_title.startswith(date_str) else ru_title
    ru_desc = locs.get("ru", {}).get("description", desc)
    ru_paras = [
        p.strip()
        for p in ru_desc.split("\n\n")
        if p.strip()
        and not p.strip().startswith(
            ("#", "http", "🎵", "🔊", "🧡", "━━━━━━━━", TOPONYM_GLOSSARY_RU_PREFIX)
        )
    ][:4]
    clean_ru_desc = "\n\n".join(ru_paras)
    glossary_ru_items = (
        [str(x) for x in meta.get("toponym_glossary_ru", []) if str(x).strip()]
        if isinstance(meta.get("toponym_glossary_ru"), list)
        else []
    )
    if not glossary_ru_items:
        m_gl_ru = re.search(r"(?m)^📍\s*Места и маршрут:\s*(.+)$", ru_desc)
        if m_gl_ru:
            glossary_ru_items = [x.strip() for x in m_gl_ru.group(1).split("·") if x.strip()]
    if glossary_ru_items:
        clean_ru_desc = inject_toponym_glossary_ru(clean_ru_desc, glossary_ru_items)
    clean_ru_desc = clean_ru_desc + strava_line_ru

    proj_yr = date_str[:4] if date_str else "2026"
    is_ps_promo = any(
        kw in f"{title}\n{project_dir.name}".lower()
        for kw in ("palm springs", "coachella", "cv link", "sky valley", "indio hills", "beetle-spider", "hwy_74", "highway 74")
    ) or any(kw in desc.lower() for kw in ("palm springs", "coachella valley", "cv link", "sky valley"))
    is_mallorca = not is_ps_promo and (
        bool(re.search(r"\bmallorca\b", f"{title}\n{project_dir.name}", re.IGNORECASE))
        or any(
            bool(re.search(rf"\b{kw}\b", desc.lower()))
            for kw in ("mallorca", "alcúdia", "alcudia", "pollença", "pollenca", "buger", "sa pobla", "caimari", "lluc", "bonaire")
        )
    )
    if is_ps_promo:
        flickr_tags = ["PalmSprings", "California", "CoachellaValley", "cycling", "roadbike", "BleeqUP", "video"]
        rec_flickr_album = f"{proj_yr} Palm Springs Cycling"
    elif is_mallorca:
        flickr_tags = ["Mallorca", "cycling", "roadbike", "BleeqUP", "video"]
        rec_flickr_album = f"{proj_yr} Fall Mallorca Cycling"
    else:
        flickr_tags = ["California", "cycling", "roadbike", "BleeqUP", "video"]
        rec_flickr_album = f"{proj_yr} California Cycling"
    for t in meta.get("tags", []):
        if t not in flickr_tags and len(flickr_tags) < 12:
            flickr_tags.append(t)
    tags_str = ", ".join(flickr_tags)
    ru_video_file = f"{project_name}_RU.mp4"

    flickr_data = {
        "target_file": ru_video_file,
        "title": flickr_title,
        "description": clean_ru_desc,
        "tags": tags_str,
        "album": rec_flickr_album,
    }
    opt4_body = ""
    opt4_first_comment = ""
    if is_mallorca:
        # Strip commercial-looking hashtags (#procyclehire, etc.) and keep to a tight <=3-line peer rider hook
        clean_lead = summarize_fb_three_line_hook(re.sub(r"#\w+", "", lead_summary).strip(), clean_title, max_chars=210)
        opt4_body = (
            f"{clean_lead}\n"
            f"Anyone else riding around this corner of the island this week — favorite quiet lane or café stop nearby? 🚴‍♂️\n"
            f"(4K ride film in the first comment 👇)"
        )
        opt4_first_comment = f"Full 4K ride & route highlights: {yt_url}"

    vid_match = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", yt_url)
    short_yt_url = f"https://youtu.be/{vid_match.group(1)}" if vid_match else yt_url
    from agvs_core.strava_intel import clean_strava_title_from_video_title

    clean_strava_title = clean_strava_title_from_video_title(clean_title)
    strava_data = {
        "ride_title": clean_strava_title,
        "prepend_line": f"🎬 4K Video: {short_yt_url}",
    }
    share_hold = compute_social_share_hold_window(
        project_name=project_name,
        yt_url=yt_url,
        metadata=meta,
    )

    promo_data: dict[str, Any] = {
        "project_name": project_name,
        "youtube_url": yt_url,
        "social_share_hold": share_hold,
        "strava": strava_data,
        "options": {
            "option_1_direct_card": {
                "name": "Option 1: 3-Line Direct YouTube Link Card (Personal Feed — Default, Zero 'See More')",
                "description": "Strictly <= 3 lines so the 16:9 YouTube thumbnail dominates the viewport without 'See more' truncation.",
                "post_text": opt1_body,
            },
            "option_2_direct_story": {
                "name": "Option 2: Native Hero Photo + 2-Line Hook (Max FB Reactions — Link in First Comment)",
                "description": "Upload 1 hero photo natively (2x FB reach) with 2 teaser lines, and drop the YouTube link in Comment #1.",
                "post_text": opt2_body,
                "first_comment": opt2_first_comment,
            },
            "option_3_bilingual": {
                "name": "Option 3: Compact 3-Line Bilingual Card",
                "description": "3-line bilingual teaser + YouTube link (zero 'See more' collapse).",
                "post_text": opt3_body,
            },
        },
        "flickr": flickr_data,
    }
    if opt4_body:
        promo_data["options"]["option_4_mallorca_cycling_group"] = {
            "name": "Option 4: Mallorca Cycling Facebook Group (3-Line Peer Hook — Zero Hashtags)",
            "description": "Concise 3-line peer rider hook + community question (attach 2–3 ride photos and drop YouTube link in First Comment, max 1–2x/week).",
            "post_text": opt4_body,
            "first_comment": opt4_first_comment,
        }

    fb_swap_tip = (
        "> 💡 **Facebook Multi-Link Tip:** If Facebook's preview card ever shows `STRAVA.COM` instead of "
        "`YOUTUBE.COM` when pasting two links at once, tap the **`⇄`** button in the top-left corner of the "
        "preview image to switch it to the 16:9 YouTube thumbnail card!\n\n"
        if strava_url
        else ""
    )
    md_content = (
        f"# 📱 Social Promotional Copy (≤ 3-Line Visual-First Standard): `{project_name}`\n\n"
        f"> **Target Video:** [{title}]({yt_url})\n\n"
        f"{share_hold['banner_md']}"
        f"{fb_swap_tip}"
        f"## 🚀 Option 1: 3-Line Direct YouTube Link Card (Default — Do Not Attach Photos)\n```text\n{opt1_body}\n```\n\n"
        f"## 🖼️ Option 2: Native Hero Photo + 2-Line Hook (Max FB Reactions)\n```text\n{opt2_body}\n```\n"
        f"**First Comment:**\n```text\n{opt2_first_comment}\n```\n\n"
        f"## 🌍 Option 3: Compact 3-Line Bilingual Card\n```text\n{opt3_body}\n```\n"
    )
    if opt4_body:
        md_content += (
            f"\n## 🚴 Option 4: Mallorca Cycling Facebook Group (Zero Hashtags · Max 1–2x/Week)\n"
            f"```text\n{opt4_body}\n```\n"
            f"**First Comment (if attaching 2–3 ride photos):**\n```text\n{opt4_first_comment}\n```\n"
        )
    md_content += (
        f"\n## 🧡 Strava Ride Title & Top-Line Prepend (Above Riduck / myWindsock)\n"
        f"- **Suggested Ride Title:** `{strava_data['ride_title']}`\n"
        f"- **Paste as Line 1 of Description:**\n```text\n{strava_data['prepend_line']}\n```\n"
        f"\n## 📸 Flickr Video Upload (RU Edition)\n"
        f"- **Target File:** `{ru_video_file}`\n"
        f"- **Flickr Title:** `{flickr_title}`\n"
        f"- **Flickr Description:**\n```text\n{clean_ru_desc}\n```\n"
        f"- **Flickr Tags:** `{tags_str}`\n"
        f"- **Recommended Album:** `{rec_flickr_album}`\n"
    )
    (project_dir / "facebook_promo.md").write_text(md_content, encoding="utf-8")

    json_p = project_dir / "youtube_metadata.json"
    if json_p.exists():
        try:
            curr_json = json.loads(json_p.read_text(encoding="utf-8"))
            curr_json["facebook_promo"] = promo_data
            json_p.write_text(json.dumps(curr_json, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    return promo_data


def compute_social_share_hold_window(
    *,
    project_name: str,
    yt_url: str,
    metadata: dict[str, Any] | None = None,
    now_utc: Any = None,
    hold_hours_after_public: float = 24.0,
) -> dict[str, Any]:
    """
    Compute the `+24h after YouTube public flip` hold window for Facebook / WhatsApp YouTube link sharing
    (preventing logged-out messenger WebView watches from poisoning subsequent logged-in Home-feed CTR,
    while marking Strava and Flickr `_RU` links immediately safe).
    """
    import datetime as dt
    from agvs_core.release_pacing import (
        extract_video_id,
        format_local_human,
        format_utc_iso,
        get_public_release_ledger_path,
        get_release_queue_path,
        parse_utc_iso,
    )

    meta = metadata or {}
    release_tier = _normalize_release_tier_metadata(meta)
    vid_id = extract_video_id(yt_url) or extract_video_id(meta.get("published_video_id")) or extract_video_id(meta.get("youtube_video_id"))
    prim_lang = str(meta.get("default_language") or meta.get("primary_language") or "en").strip().lower() or "en"
    if prim_lang == "uk":
        prim_lang = "ua"

    if release_tier == "lab_exercise":
        return {
            "state": "unlisted_lab_permanent",
            "hold_hours_after_public": hold_hours_after_public,
            "public_flip_utc": None,
            "public_flip_local": None,
            "safe_external_share_utc": None,
            "safe_external_share_local": None,
            "console_headline": "🔒 UNLISTED LAB / STRAVA EDITION — Strava & Flickr links safe now; skip public FB/WhatsApp YT blast.",
            "banner_md": (
                "> 🔒 **UNLISTED LAB / STRAVA EDITION:** 🧡 **Strava** & 📸 **Flickr `_RU`** links work immediately. "
                "Skip public Facebook / WhatsApp YouTube blasts so public-channel Home-feed CTR stays focused on flagship stories.\n\n"
            ),
        }

    # 1. Check active pending or suspended reservation in release_queue.json
    queued_flip_utc: str | None = None
    is_suspended_reserve = False
    q_path = get_release_queue_path()
    if q_path.exists():
        try:
            q_raw = json.loads(q_path.read_text(encoding="utf-8"))
            q_items = q_raw.get("queue", []) if isinstance(q_raw, dict) else q_raw
            for item in q_items:
                if not isinstance(item, dict):
                    continue
                st = str(item.get("status", "pending"))
                if st not in ("pending", "suspended"):
                    continue
                same_vid = bool(vid_id and item.get("video_id") == vid_id)
                same_proj = bool(
                    project_name
                    and item.get("project_name") == project_name
                    and str(item.get("lang", "en")).lower() == prim_lang
                )
                if same_vid or same_proj:
                    if st == "suspended":
                        is_suspended_reserve = True
                        break
                    if item.get("publish_after_utc"):
                        queued_flip_utc = str(item["publish_after_utc"])
                        break
        except Exception:
            pass

    if is_suspended_reserve:
        return {
            "state": "suspended_dry_spell_reserve",
            "hold_hours_after_public": hold_hours_after_public,
            "public_flip_utc": None,
            "public_flip_local": None,
            "safe_external_share_utc": None,
            "safe_external_share_local": None,
            "console_headline": "⏸️ SUSPENDED IN DRY-SPELL RESERVE VAULT — Strava & Flickr `_RU` live now; hold public FB/WhatsApp YT blast until auto-released.",
            "banner_md": (
                "> ⏸️ **SUSPENDED IN DRY-SPELL RESERVE VAULT (`unlisted`):** Parked behind newer active videos and will auto-flip to `public` "
                "once the active queue & newer unpublished projects clear (`>= 84h` spacing).  \n"
                "> **Immediate-Safe Right Now:** 🧡 **Strava** ride link & 📸 **Flickr `_RU`** WhatsApp link.\n\n"
            ),
        }

    if queued_flip_utc:
        flip_dt = parse_utc_iso(queued_flip_utc)
        safe_dt = flip_dt + dt.timedelta(hours=hold_hours_after_public)
        flip_local = format_local_human(flip_dt)
        safe_local = format_local_human(safe_dt)
        return {
            "state": "queued_hold_after_flip",
            "hold_hours_after_public": hold_hours_after_public,
            "public_flip_utc": format_utc_iso(flip_dt),
            "public_flip_local": flip_local,
            "safe_external_share_utc": format_utc_iso(safe_dt),
            "safe_external_share_local": safe_local,
            "console_headline": f"⏳ HOLD FACEBOOK / WHATSAPP YT LINK UNTIL: {safe_local} (+{int(hold_hours_after_public)}h after Public Flip at {flip_local})",
            "banner_md": (
                f"> ⏳ **HOLD FACEBOOK & WHATSAPP YOUTUBE LINK UNTIL `{safe_local}`** "
                f"*(+{int(hold_hours_after_public)}h after YouTube Public Flip scheduled for `{flip_local}`)*  \n"
                f"> **Immediate-Safe Right Now:** 🧡 **Strava** ride link & 📸 **Flickr `_RU`** WhatsApp link. "
                f"Waiting {int(hold_hours_after_public)}h after the `public` flip lets logged-in YouTube subscribers click organically on their Home feed "
                f"instead of watching anonymously in Facebook/WhatsApp's in-app browser and later skipping your YouTube impression.\n\n"
            ),
        }

    # 2. Check already-public release timestamp in metadata or public_release_ledger.json
    went_public_utc: str | None = str(meta["went_public_at_utc"]) if meta.get("went_public_at_utc") else None
    if not went_public_utc:
        l_path = get_public_release_ledger_path()
        if l_path.exists():
            try:
                l_raw = json.loads(l_path.read_text(encoding="utf-8"))
                l_items = l_raw.get("releases", []) if isinstance(l_raw, dict) else l_raw
                for item in reversed(l_items):
                    if not isinstance(item, dict):
                        continue
                    same_vid = bool(vid_id and item.get("video_id") == vid_id)
                    same_proj = bool(
                        project_name
                        and item.get("project_name") == project_name
                        and str(item.get("lang", "en")).lower() == prim_lang
                    )
                    if (same_vid or same_proj) and item.get("went_public_at_utc"):
                        went_public_utc = str(item["went_public_at_utc"])
                        break
            except Exception:
                pass

    if went_public_utc:
        flip_dt = parse_utc_iso(went_public_utc)
        safe_dt = flip_dt + dt.timedelta(hours=hold_hours_after_public)
        now_dt = parse_utc_iso(now_utc) if now_utc is not None else dt.datetime.now(dt.timezone.utc)
        flip_local = format_local_human(flip_dt)
        safe_local = format_local_human(safe_dt)
        if now_dt < safe_dt:
            return {
                "state": "public_cooling_window",
                "hold_hours_after_public": hold_hours_after_public,
                "public_flip_utc": format_utc_iso(flip_dt),
                "public_flip_local": flip_local,
                "safe_external_share_utc": format_utc_iso(safe_dt),
                "safe_external_share_local": safe_local,
                "console_headline": f"⏳ HOLD FACEBOOK / WHATSAPP YT LINK UNTIL: {safe_local} (+{int(hold_hours_after_public)}h after Public Flip at {flip_local})",
                "banner_md": (
                    f"> ⏳ **HOLD FACEBOOK & WHATSAPP YOUTUBE LINK UNTIL `{safe_local}`** "
                    f"*(+{int(hold_hours_after_public)}h after YouTube Public Flip at `{flip_local}`)*  \n"
                    f"> **Immediate-Safe Right Now:** 🧡 **Strava** & 📸 **Flickr `_RU`**. Holding direct YouTube social blasts for {int(hold_hours_after_public)}h protects Day-1 logged-in Home-feed CTR.\n\n"
                ),
            }
        return {
            "state": "safe_to_share_now",
            "hold_hours_after_public": hold_hours_after_public,
            "public_flip_utc": format_utc_iso(flip_dt),
            "public_flip_local": flip_local,
            "safe_external_share_utc": format_utc_iso(safe_dt),
            "safe_external_share_local": safe_local,
            "console_headline": f"✅ SAFE TO SHARE ON FACEBOOK / WHATSAPP NOW (>= {int(hold_hours_after_public)}h past Public Flip at {flip_local})",
            "banner_md": (
                f"> ✅ **SAFE TO SHARE ON FACEBOOK / WHATSAPP NOW** *(≥ {int(hold_hours_after_public)}h elapsed since YouTube Public Flip at `{flip_local}`)*  \n"
                f"> *(Share only standout episodes to groups — max 1–2×/week; Flickr `_RU` is always safe for WhatsApp.)*\n\n"
            ),
        }

    return {
        "state": "unlisted_not_queued",
        "hold_hours_after_public": hold_hours_after_public,
        "public_flip_utc": None,
        "public_flip_local": None,
        "safe_external_share_utc": None,
        "safe_external_share_local": None,
        "console_headline": f"⏳ CURRENTLY UNLISTED — Strava & Flickr safe now; if flipping public, wait +{int(hold_hours_after_public)}h AFTER public flip before FB/WhatsApp YT share.",
        "banner_md": (
            f"> ⏳ **CURRENTLY `UNLISTED` (NOT YET QUEUED FOR PUBLIC FLIP):** 🧡 **Strava** & 📸 **Flickr `_RU`** links work immediately! "
            f"If promoting this film to `public`, wait **+{int(hold_hours_after_public)} hours AFTER its `public` flip** before posting the YouTube link to Facebook or WhatsApp "
            f"(if keeping it permanently `unlisted` as a routine ride log, skip Facebook blasts).\n\n"
        ),
    }


def print_promo_box(promo: dict[str, Any]) -> None:
    opts = promo.get("options", {})
    opt1 = opts.get("option_1_direct_card", {})
    opt2 = opts.get("option_2_direct_story", {})
    opt4 = opts.get("option_4_mallorca_cycling_group", {})
    hold = promo.get("social_share_hold") or {}
    print("\n========================================================")
    print("📱 SUGGESTED FACEBOOK PROMOTIONAL COPY")
    print("========================================================")
    if hold.get("console_headline"):
        print(hold["console_headline"])
        print("--------------------------------------------------------")
    print("--- [OPTION 1: PERSONAL FEED (DIRECT LINK CARD)] ---")
    if "strava.com" in opt1.get("post_text", ""):
        print("💡 Tip: If Facebook's preview shows STRAVA.COM instead of YOUTUBE.COM after pasting both links, tap `⇄` (top-left of the preview image)!")
    print(opt1.get("post_text", "").strip())
    if opt4:
        print("\n--- [OPTION 4: MALLORCA CYCLING GROUP] ---")
        print(opt4.get("post_text", "").strip())
    print("\n--- [OPTION 2: STORY + HIGHLIGHTS] ---")
    print(opt2.get("post_text", "").strip())
    strava_info = promo.get("strava") or {}
    if strava_info.get("prepend_line"):
        print("\n--- [STRAVA RIDE TITLE & LINE-1 PREPEND (ABOVE RIDUCK)] ---")
        print(f"Title: {strava_info.get('ride_title', '')}")
        print(strava_info["prepend_line"])
    print("========================================================\n")


# ---------------------------------------------------------------------------
# Metadata Generation
# ---------------------------------------------------------------------------
MAX_YOUTUBE_MOBILE_TITLE_CHARS = 65

_REGION_RESCUE_TOKENS = (
    "Palm Springs",
    "Mallorca",
    "California",
    "Палм-Спрінгс",
    "Палм-Спрингс",
    "Майорка",
    "Каліфорнія",
    "Калифорния",
)


def compact_mobile_video_title(title: str, max_chars: int = MAX_YOUTUBE_MOBILE_TITLE_CHARS) -> str:
    """
    Compacts over-long YouTube titles to `<= 65` chars so mobile Home/Browse feeds never cut off
    with `...`, preserving any ` | <Region>` search anchor and never slicing mid-word.
    """
    from agvs_core.strava_intel import _trim_at_word_boundary

    t = (title or "").strip()
    if len(t) <= max_chars:
        return t

    t = re.sub(r"^\d{4}-\d{2}-\d{2}\s*[·\-–—]\s*", "", t).strip()
    if len(t) <= max_chars:
        return t

    region_suffix = ""
    if " | " in t:
        head_pipe, tail_pipe = t.rsplit(" | ", 1)
        if len(tail_pipe.strip()) <= 20:
            region_suffix = f" | {tail_pipe.strip()}"
            t = head_pipe.strip()

    if not region_suffix:
        for reg in _REGION_RESCUE_TOKENS:
            if reg.lower() in t.lower():
                for sep in (" — ", " – ", ": "):
                    if sep in t:
                        h0, t0 = t.split(sep, 1)
                        if reg.lower() in t0.lower() and reg.lower() not in h0.lower():
                            region_suffix = f" | {reg}"
                            t = h0.strip()
                        break
                if region_suffix:
                    break

    budget = max(20, max_chars - len(region_suffix))
    if len(t) > budget:
        for sep in (" — ", " – ", ": ", " · "):
            if sep in t:
                cand = t.split(sep, 1)[0].strip().rstrip(" ·-—–,:")
                if 16 <= len(cand) <= budget:
                    t = cand
                    break
    if len(t) > budget:
        t = _trim_at_word_boundary(t, budget)

    combined = f"{t}{region_suffix}".strip()
    return combined if len(combined) <= max_chars else _trim_at_word_boundary(combined, max_chars)


def parse_storyboard_thumbnail_cfg(storyboard_text: str) -> dict[str, str]:
    cfg: dict[str, str] = {}
    m_th = re.search(r"thumbnail:\s*\n((?:\s{2,}.*\n?)+)", storyboard_text)
    if m_th:
        for line in m_th.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                cfg[k.strip()] = v.strip().strip("\"'")
    return cfg


def parse_storyboard_toponym_glossary_ru(
    storyboard_text: str,
    *,
    spec_data: dict[str, Any] | None = None,
    existing_meta: dict[str, Any] | None = None,
) -> list[str]:
    """Parse optional `toponym_glossary_ru: list[str]` from `timeline_spec.json`, `Storyboard.md` Section 5, or existing metadata."""
    items: list[str] = []
    if isinstance(spec_data, dict) and isinstance(spec_data.get("toponym_glossary_ru"), list):
        items = [str(x).strip() for x in spec_data["toponym_glossary_ru"] if str(x).strip()]
    if not items and storyboard_text:
        m_inline = re.search(r"toponym_glossary_ru\s*:\s*\[([^\]]+)\]", storyboard_text)
        if m_inline:
            for raw_tok in m_inline.group(1).split(","):
                tok = raw_tok.strip().strip("\"'")
                if tok:
                    items.append(tok)
        else:
            m_block = re.search(r"toponym_glossary_ru\s*:\s*\n((?:\s*-\s+.*\n?)+)", storyboard_text)
            if m_block:
                for ln in m_block.group(1).splitlines():
                    m_li = re.match(r"^\s*-\s+(.+?)\s*$", ln)
                    if m_li:
                        val = m_li.group(1).strip().strip("\"'")
                        if val:
                            items.append(val)
        if not items:
            m_line = re.search(r"(?m)^(?:[*•-]\s*)?(?:\*\*Toponym Glossary \(RU\):\*\*|📍\s*Места и маршрут:)\s*(.+)$", storyboard_text)
            if m_line:
                items = [x.strip().strip("`") for x in m_line.group(1).split("·") if x.strip()]
    if not items and isinstance(existing_meta, dict) and isinstance(existing_meta.get("toponym_glossary_ru"), list):
        items = [str(x).strip() for x in existing_meta["toponym_glossary_ru"] if str(x).strip()]
    return [redact_private_residence_pii(x) for x in items if x and not find_private_residence_pii_leaks(x)]


def _extract_backdrop_fallback(
    proj_dir: Path,
    mp4_path: Path,
    sb_thumb_cfg: dict[str, str],
    thumb_sec: float,
    out_backdrop_jpg: Path,
    cli_backdrop: Path | None = None,
) -> Path | None:
    """Resolve or extract a real 16:9 scenic backdrop frame from CLI, Storyboard (`backdrop_image` / `backdrop_clip`), export MP4, QA proxy, or raw cuts."""
    from agvs_core.qa_critic import _resolve_project_paths, open_rgb_image_any_format, resolve_project_thumbnail_asset

    if cli_backdrop is not None:
        resolved_cli = resolve_project_thumbnail_asset(proj_dir, cli_backdrop, allow_archival=False)
        if resolved_cli is not None:
            im = open_rgb_image_any_format(resolved_cli, max_dim=1920)
            im.save(out_backdrop_jpg, format="JPEG", quality=94)
            return out_backdrop_jpg

    sb_bg_img = sb_thumb_cfg.get("backdrop_image")
    if sb_bg_img:
        if "@" in sb_bg_img and not Path(sb_bg_img).exists():
            clip_part, sec_part = sb_bg_img.rsplit("@", 1)
            try:
                sb_thumb_cfg = {**sb_thumb_cfg, "backdrop_clip": clip_part.strip(), "backdrop_sec": sec_part.rstrip("sS ").strip()}
            except Exception:
                pass
        else:
            resolved_bg = resolve_project_thumbnail_asset(proj_dir, sb_bg_img, allow_archival=False)
            if resolved_bg is not None:
                im = open_rgb_image_any_format(resolved_bg, max_dim=1920)
                im.save(out_backdrop_jpg, format="JPEG", quality=94)
                return out_backdrop_jpg

    _, raw_dir, _, _ = _resolve_project_paths(proj_dir)
    bg_clip_name = sb_thumb_cfg.get("backdrop_clip")
    if bg_clip_name:
        bg_sec = float(sb_thumb_cfg.get("backdrop_sec") or 0.0)
        cand_clip = raw_dir / bg_clip_name
        if cand_clip.exists() and extract_thumbnail(cand_clip, out_backdrop_jpg, bg_sec):
            return out_backdrop_jpg

    if mp4_path.exists() and extract_thumbnail(mp4_path, out_backdrop_jpg, thumb_sec):
        return out_backdrop_jpg

    qa_proxy = get_cache_dir() / f"{proj_dir.name}_qa_proxy.mp4"
    if qa_proxy.exists() and extract_thumbnail(qa_proxy, out_backdrop_jpg, thumb_sec):
        return out_backdrop_jpg

    spec_p = proj_dir / "timeline_spec.json"
    if spec_p.exists():
        try:
            spec = json.loads(spec_p.read_text(encoding="utf-8"))
            cur_t = 0.0
            for cut in (spec.get("cuts") or []):
                if not isinstance(cut, dict):
                    continue
                dur = float(cut.get("dur", 0.0) or 0.0)
                src = str(cut.get("source") or "")
                if cur_t + dur >= thumb_sec and src and not cut.get("is_still") and not src.lower().startswith(("bookend_", "dualcam_")):
                    raw_clip = raw_dir / src
                    if raw_clip.exists():
                        rel_s = float(cut.get("src_in", 0.0) or 0.0) + max(0.0, min(dur - 0.1, thumb_sec - cur_t))
                        if extract_thumbnail(raw_clip, out_backdrop_jpg, rel_s):
                            return out_backdrop_jpg
                cur_t += dur
        except Exception:
            pass
    return None


def resolve_privacy_safe_worded_street_route(
    proj_dir: Path,
    storyboard_text: str,
    spec_data: dict[str, Any],
) -> str | None:
    """
    Resolve a privacy-safe, human-readable street-by-street corridor summary (`Street A → Trail B → Bridge C`)
    for YouTube viewers and Google Street View followers without exposing private residential start/finish blocks.
    """
    candidate = ""
    if isinstance(spec_data.get("street_route"), str) and spec_data["street_route"].strip():
        candidate = spec_data["street_route"].strip()
    elif isinstance((spec_data.get("bookends") or {}).get("street_route"), str):
        candidate = str(spec_data["bookends"]["street_route"]).strip()
    if not candidate and storyboard_text:
        m_sr = re.search(r"\*\s*\*\*Street Route:\*\*\s*`?([^`\n]+)`?", storyboard_text)
        if m_sr:
            candidate = m_sr.group(1).strip()
    if not candidate and isinstance(spec_data.get("overlays"), list):
        corridor_labels: list[str] = []
        for ov in spec_data["overlays"]:
            if isinstance(ov, dict) and ov.get("kind") == "animated_course_map" and ov.get("scene_label"):
                lbl = str(ov["scene_label"]).strip()
                if lbl and (not corridor_labels or corridor_labels[-1] != lbl):
                    corridor_labels.append(lbl)
        if len(corridor_labels) >= 2:
            candidate = " → ".join(corridor_labels)

    cleaned = redact_private_residence_pii(candidate).strip()
    if not cleaned or find_private_residence_pii_leaks(cleaned):
        return None
    return cleaned


def generate_project_youtube_metadata(
    proj_dir: Path,
    mp4_path: Path,
    thumb_sec: float = 56.5,
    thumb_mode: str = "preserve",
    thumb_text: str | None = None,
    thumb_text_ua: str | None = None,
    thumb_text_ru: str | None = None,
    thumb_text_es: str | None = None,
    thumb_hero: Path | None = None,
    thumb_prop: Path | None = None,
    thumb_backdrop: Path | None = None,
    allow_long_title: bool = False,
    skip_thumbnail_qa: bool = False,
) -> dict[str, Any]:
    proj_dir = Path(proj_dir).expanduser().resolve()
    mp4_path = Path(mp4_path).expanduser().resolve()
    project_name = proj_dir.name

    fcproj_path = proj_dir / f"{project_name}.fcproj"
    storyboard_path = proj_dir / "Storyboard.md"

    raw_cues, chapters, music_files = extract_cues_and_chapters_from_fcproj(fcproj_path)
    music_credits = [format_music_credit(m) for m in music_files]

    storyboard_text = storyboard_path.read_text(encoding="utf-8") if storyboard_path.exists() else ""
    story_body_only = re.split(r"(?m)^(?:##\s*5\.|###\s*Published YouTube URLs)", storyboard_text)[0]
    yt_links = list(dict.fromkeys(re.findall(r"https?://(?:www\.)?(?:youtube\.com/watch\?v=|youtu\.be/)[A-Za-z0-9_-]+", story_body_only)))

    clean_name = project_name.replace("_", " ")
    title_primary = clean_name
    title_alt_1 = f"{clean_name} | Mallorca Cycling & Adventure"
    title_alt_2 = f"{clean_name} — Highlights & Story"
    year_m = re.match(r"(\d{4})", project_name)
    proj_year = year_m.group(1) if year_m else "2026"
    region_hay = f"{project_name}\n{storyboard_text[:2500]}".lower()
    is_palm_springs = any(
        kw in region_hay
        for kw in ("palm springs", "palm desert", "rancho mirage", "coachella", "cv link", "highway 74", "hwy 74", "little tuscany", "sky valley", "indio hills")
    )
    is_bay_area = not is_palm_springs and any(
        kw in region_hay
        for kw in ("san jose", "mt. eden", "mt eden", "mcclellan", "mount hamilton", "stevens creek", "saratoga", "los gatos")
    )
    if is_palm_springs:
        title_alt_1 = f"{clean_name} | Palm Springs & Coachella Valley Cycling"
        playlists = [f"{proj_year} Palm Springs"]
        tags = [
            "Palm Springs cycling", "cycling Palm Springs", "Coachella Valley cycling", "CV Link",
            "California road cycling", "Palm Springs", "Trek Emonda SLR 9", "San Jose Bicycle Club",
            "DJI Osmo Action 5 Pro", "BleeqUP Rover", "Garmin Edge 1040", "Strava cycling",
            "desert road cycling", "tubeless road bike", "Dynaplug Racer", "Dillon Road",
            "Sky Valley California", "Indio Hills",
        ]
        hashtags = "#PalmSprings #CVLink #CoachellaValley #RoadCycling"
        loc_hashtags_ua = "#ПалмСпрінгс #Каліфорнія #Велоспорт #CVLink"
        loc_hashtags_ru = "#ПалмСпрингс #Калифорния #Велоспорт #CVLink"
    elif is_bay_area:
        title_alt_1 = f"{clean_name} | California & Bay Area Cycling"
        playlists = ["California & San Jose Bicycle Club Rides"]
        tags = ["California cycling", "San Jose Bicycle Club", "Bay Area cycling", "Road cycling", "Strava"]
        hashtags = "#CaliforniaCycling #BayAreaCycling #SJBC #RoadCycling"
        loc_hashtags_ua = "#Каліфорнія #Велоспорт #SJBC"
        loc_hashtags_ru = "#Калифорния #Велоспорт #SJBC"
    else:
        playlists = ["Mallorca", f"{proj_year} Mallorca Cycling"]
        tags = ["Mallorca", "Cycling", "Adventure", "Pro Cycle Hire", "Strava", "San Jose Bicycle Club"]
        hashtags = "#MallorcaCycling #ProCycleHire #CyclingMallorca"
        loc_hashtags_ua = "#Майорка #Велоспорт #ProCycleHire"
        loc_hashtags_ru = "#Майорка #Велоспорт #ProCycleHire"
    summary_lines: list[str] = []
    ride_stats: list[str] = []
    chapters_en = list(chapters)
    localizations: dict[str, dict[str, str]] = {}

    m_pri = re.search(r"\*\s*\*\*Primary(?!\s*\(`?(?:RU|UA|ES|TR)\b).*?\*\*:?\s*`?([^`\n]+)`?", storyboard_text)
    m_alt1 = re.search(r"\*\s*\*\*Alt 1.*?\*\*:?\s*`?([^`\n]+)`?", storyboard_text)
    m_arch = re.search(r"\*\s*\*\*Archival.*?\*\*:?\s*`?([^`\n]+)`?", storyboard_text)
    m_title_ua = re.search(
        r"\*\s*\*\*(?:Ukrainian|Title UA|UA|Primary\s*\(`?UA\b[^*]*)\*\*:?\s*`?([^`\n]+)`?",
        storyboard_text,
    )
    m_title_ru = re.search(
        r"\*\s*\*\*(?:Russian|Title RU|RU|Primary\s*\(`?RU\b[^*]*)\*\*:?\s*`?([^`\n]+)`?",
        storyboard_text,
    )
    m_title_es = re.search(
        r"\*\s*\*\*(?:Spanish|Title ES|ES|Primary\s*\(`?ES\b[^*]*)\*\*:?\s*`?([^`\n]+)`?",
        storyboard_text,
    )
    m_title_tr = re.search(
        r"\*\s*\*\*(?:Turkish|Title TR|TR|Primary\s*\(`?TR\b[^*]*)\*\*:?\s*`?([^`\n]+)`?",
        storyboard_text,
    )
    if m_pri:
        title_primary = m_pri.group(1).strip()
    if m_alt1:
        title_alt_1 = m_alt1.group(1).strip()
    if m_arch:
        title_alt_2 = m_arch.group(1).strip()
    title_ua_parsed = m_title_ua.group(1).strip() if m_title_ua else title_primary
    title_ru_parsed = m_title_ru.group(1).strip() if m_title_ru else title_primary
    title_es_parsed = compact_mobile_video_title(m_title_es.group(1).strip()) if m_title_es else compact_mobile_video_title(title_primary)
    title_tr_parsed = compact_mobile_video_title(m_title_tr.group(1).strip()) if m_title_tr else compact_mobile_video_title(title_primary)

    m_sum = re.search(r"###\s*(?:Narrative Summary|Controlling Idea)[^\n]*\n(.*?)(?=\n###|\n##|\Z)", storyboard_text, re.DOTALL)
    if m_sum:
        for p_txt in m_sum.group(1).strip().split("\n\n"):
            p_clean = p_txt.strip()
            if not p_clean or p_clean.startswith(("- **", "```")):
                continue
            p_clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", p_clean)
            p_clean = re.sub(r"`([^`]+)`", r"\1", p_clean)
            p_clean = re.sub(r"\s*\(Cut\s*\d+[^)]*\)", "", p_clean)
            summary_lines.append(p_clean)

    spec_data: dict[str, Any] = {}
    spec_file = proj_dir / "timeline_spec.json"
    if spec_file.exists():
        try:
            from agvs_core.ride_map import format_human_ride_date

            spec_data = json.loads(spec_file.read_text(encoding="utf-8"))
            bk = spec_data.get("bookends") or {}
            dist_mi = bk.get("distance_mi")
            elev_ft = bk.get("elevation_ft")
            human_dt = format_human_ride_date(project_name, lang="en")
            if dist_mi is not None and elev_ft is not None:
                dist_km = round(float(dist_mi) * 1.60934, 1)
                elev_m = int(round(float(elev_ft) * 0.3048))
                dt_suffix = f" · {human_dt}" if human_dt else ""
                ride_stats.append(f"📏 {dist_mi} mi ({dist_km} km) · +{int(round(float(elev_ft))):,} ft ({elev_m} m){dt_suffix}")
            if bk.get("steed_credit"):
                steed_clean = re.sub(r"\s*[·•|-]\s*Cestbon Under-Garmin Mount\b", "", str(bk["steed_credit"]), flags=re.IGNORECASE).strip()
                ride_stats.append(f"🚲 {steed_clean}")
        except Exception:
            spec_data = {}

    for line in storyboard_text.splitlines()[:30]:
        l_strip = line.strip()
        if l_strip.startswith("**Primary Subjects:**"):
            ride_stats.append(f"👥 Companions: {l_strip.replace('**Primary Subjects:**', '').strip()}")

    # Build editorial chapters strictly from `timeline_spec.json -> chapters` or `Storyboard.md` scene headers
    built_chapters = build_editorial_chapters(spec_data=spec_data, storyboard_text=storyboard_text)
    if built_chapters:
        chapters_en = built_chapters

    def parse_vo_parts_and_srt(text: str, header_regex: str) -> tuple[dict[str, str], list[tuple[float, float, str]]]:
        m_sec = re.search(header_regex + r".*?\n(.*?)(?=\n###|\n##|\Z)", text, re.DOTALL)
        if not m_sec:
            return {}, []
        parts: dict[str, str] = {}
        cues: list[tuple[float, float, str]] = []
        pattern = re.compile(r"-\s*\*\*(Part|Cue)\s*(\d+)\s*\(`?([0-9.]+)\s*s?\s*[\u2013\u2014-]\s*([0-9.]+)\s*s?`?\):?\*\*:?\s*(.*)")
        for ln in m_sec.group(1).splitlines():
            m = pattern.match(ln.strip())
            if m:
                kind_lbl = m.group(1).lower()
                p_num = m.group(2)
                st = float(m.group(3))
                et = float(m.group(4))
                raw_txt = m.group(5).strip().strip('*').strip('"').strip('«').strip('»').strip()
                key_name = f"cue{int(p_num):02d}" if kind_lbl == "cue" else f"part{p_num}"
                parts[key_name] = raw_txt
                sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw_txt) if s.strip()]
                if len(sentences) > 1:
                    total_chars = max(sum(len(s) for s in sentences), 1)
                    cur_st = st
                    dur = et - st
                    for s in sentences:
                        s_dur = dur * (len(s) / total_chars)
                        cues.append((round(cur_st, 1), round(cur_st + s_dur, 1), s))
                        cur_st += s_dur
                else:
                    cues.append((round(st, 1), round(et, 1), raw_txt))
        return parts, cues

    en_parts, srt_en = parse_vo_parts_and_srt(storyboard_text, r"###[^\n]*English Master Script")
    ua_parts, srt_ua = parse_vo_parts_and_srt(storyboard_text, r"###[^\n]*Ukrainian Script")
    ru_parts, srt_ru = parse_vo_parts_and_srt(storyboard_text, r"###[^\n]*Russian Script")
    es_parts, srt_es = parse_vo_parts_and_srt(storyboard_text, r"###[^\n]*Spanish Script")
    ns_disk = proj_dir / "narration_scripts.json"
    if ns_disk.exists():
        try:
            existing_ns = json.loads(ns_disk.read_text(encoding="utf-8"))
            if not en_parts and isinstance(existing_ns.get("en"), dict):
                en_parts = existing_ns["en"]
            if not ua_parts and isinstance(existing_ns.get("ua"), dict):
                ua_parts = existing_ns["ua"]
            if not ru_parts and isinstance(existing_ns.get("ru"), dict):
                ru_parts = existing_ns["ru"]
            if not es_parts and isinstance(existing_ns.get("es"), dict):
                es_parts = existing_ns["es"]
            tr_parts = existing_ns["tr"] if isinstance(existing_ns.get("tr"), dict) else {}
        except Exception:
            tr_parts = {}
    else:
        tr_parts = {}
    narration_scripts: dict[str, Any] = {"en": en_parts, "ua": ua_parts, "ru": ru_parts}
    if es_parts:
        narration_scripts["es"] = es_parts
    if tr_parts:
        narration_scripts["tr"] = tr_parts

    if ua_parts:
        localizations["ua"] = {
            "title": title_ua_parsed[:100],
            "description": "\n\n".join(ua_parts.values()) + f"\n\n{loc_hashtags_ua}",
        }
    if ru_parts:
        localizations["ru"] = {
            "title": title_ru_parsed[:100],
            "description": "\n\n".join(ru_parts.values()) + f"\n\n{loc_hashtags_ru}",
        }
    if es_parts:
        localizations["es"] = {
            "title": title_es_parsed[:100],
            "description": "\n\n".join(es_parts.values()) + "\n\n#Mallorca #Alcudia #Zumba",
        }
    if tr_parts:
        localizations["tr"] = {
            "title": title_tr_parsed[:100],
            "description": "\n\n".join(tr_parts.values()) + "\n\n#PalmSprings #Mimari #Tasarim #Modernizm",
        }

    worded_street_route = resolve_privacy_safe_worded_street_route(proj_dir, storyboard_text, spec_data)
    if worded_street_route:
        # Insert right beneath `📏` stats line so `📊 RIDE & GEAR` reads: Stats -> Corridors -> Bike -> Strava
        ins_pos = 1 if (ride_stats and ride_stats[0].startswith("📏")) else len(ride_stats)
        ride_stats.insert(ins_pos, f"🧭 Corridors: {worded_street_route}")

    agvs_map_url: str | None = None
    try:
        from agvs_core.ride_map import (
            DEFAULT_AGVS_RIDE_MAP_BASE_URL,
            build_project_ride_map_url,
            inject_ride_map_into_description,
        )

        map_base = os.environ.get("AGVS_RIDE_MAP_BASE_URL", "").strip() or DEFAULT_AGVS_RIDE_MAP_BASE_URL
        bk_meta = spec_data.get("bookends") or {}
        agvs_map_url = build_project_ride_map_url(
            proj_dir,
            title=title_primary,
            distance_mi=bk_meta.get("distance_mi"),
            elevation_ft=bk_meta.get("elevation_ft"),
            base_url=map_base,
        )
        if agvs_map_url:
            for loc_k, loc_obj in localizations.items():
                if isinstance(loc_obj, dict) and loc_obj.get("description"):
                    loc_obj["description"] = inject_ride_map_into_description(
                        loc_obj["description"], agvs_map_url, lang=loc_k
                    )
    except Exception:
        agvs_map_url = None

    strava_info = None
    try:
        from agvs_core.strava_intel import resolve_project_strava_activity
        strava_info = resolve_project_strava_activity(proj_dir)
    except Exception:
        pass
    if strava_info and strava_info.get("strava_url"):
        ride_stats.append(f"🧡 Strava: {strava_info['strava_url']}")

    top_lines = [f"🗺️ Interactive Map, Street View & Synced Video: {agvs_map_url}", *summary_lines] if agvs_map_url else [*summary_lines]
    desc_parts = [*top_lines]
    if ride_stats:
        desc_parts.extend(["", "───", "📊 RIDE & GEAR", *ride_stats])
    if chapters_en:
        desc_parts.extend(["", "━━━━━━━━━━━━━━━━━━━━", "⏱️ CHAPTERS"])
        for st, label in chapters_en:
            desc_parts.append(f"{fmt_mmss(st)} {label}")
    if yt_links:
        link_labels: dict[str, str] = {}
        for m_lbl in re.finditer(r"\[([^\]]+)\]\((https?://(?:www\.)?(?:youtube\.com/watch\?v=|youtu\.be/)[A-Za-z0-9_-]+)\)", story_body_only):
            link_labels[m_lbl.group(2)] = m_lbl.group(1).strip()
        desc_parts.extend(["", "━━━━━━━━━━━━━━━━━━━━", "🔗 RELATED & COMPANION VIDEOS"])
        for link in yt_links:
            lbl = link_labels.get(link)
            if lbl:
                desc_parts.append(f"• {lbl}: {link}")
            else:
                desc_parts.append(f"• Related video: {link}")
        if localizations.get("ua"):
            ua_rel = "\n".join(f"🎬 {link_labels.get(lk, 'Пов’язане відео')}: {lk}" for lk in yt_links)
            if yt_links[0] not in localizations["ua"]["description"]:
                localizations["ua"]["description"] = localizations["ua"]["description"] + f"\n\n{ua_rel}"
        if localizations.get("ru"):
            ru_rel = "\n".join(f"🎬 {link_labels.get(lk, 'Связанное видео')}: {lk}" for lk in yt_links)
            if yt_links[0] not in localizations["ru"]["description"]:
                localizations["ru"]["description"] = localizations["ru"]["description"] + f"\n\n{ru_rel}"
    if music_credits:
        desc_parts.extend(["", "━━━━━━━━━━━━━━━━━━━━", "🎵 MUSIC"])
        for mc in music_credits:
            desc_parts.append(f"• {mc}")

    json_out = proj_dir / "youtube_metadata.json"
    existing_url, existing_vid, existing_editions, existing_hashes, existing_flickr_url, existing_yt_editions = None, None, {}, {}, None, None
    existing_thumb_qa_hashes: dict[str, str] = {}
    existing_release_tier: str | None = None
    existing_toponym_glossary_ru: list[str] = []
    if json_out.exists():
        try:
            old = json.loads(json_out.read_text(encoding="utf-8"))
            existing_url = old.get("published_youtube_url")
            existing_vid = old.get("published_video_id")
            existing_editions = old.get("edition_urls") or {}
            existing_hashes = old.get("caption_hashes") or {}
            existing_thumb_qa_hashes = dict(old.get("thumbnail_qa_hashes") or {})
            existing_flickr_url = old.get("published_flickr_url")
            existing_yt_editions = old.get("youtube_editions")
            existing_release_tier = old.get("release_tier")
            if isinstance(old.get("toponym_glossary_ru"), list):
                existing_toponym_glossary_ru = [str(x) for x in old["toponym_glossary_ru"] if str(x).strip()]
        except Exception:
            pass

    toponym_glossary_ru = parse_storyboard_toponym_glossary_ru(
        storyboard_text,
        spec_data=spec_data,
        existing_meta={"toponym_glossary_ru": existing_toponym_glossary_ru},
    )
    if toponym_glossary_ru and localizations.get("ru") and isinstance(localizations["ru"].get("description"), str):
        localizations["ru"]["description"] = inject_toponym_glossary_ru(
            localizations["ru"]["description"],
            toponym_glossary_ru,
        )

    m_tier = re.search(r'release_tier:\s*["\']?(main_feature|lab_exercise)["\']?', storyboard_text, re.IGNORECASE)
    release_tier = (
        m_tier.group(1).strip().lower()
        if m_tier
        else ("lab_exercise" if str(existing_release_tier or "").strip().lower() == "lab_exercise" else "main_feature")
    )
    if release_tier == "lab_exercise" and LAB_EXERCISE_PLAYLIST_TITLE not in playlists:
        playlists.append(LAB_EXERCISE_PLAYLIST_TITLE)

    if localizations.get("es") or localizations.get("ua") or localizations.get("ru"):
        if localizations.get("es"):
            desc_parts.extend(["", "━━━━━━━━━━━━━━━━━━━━", "🇪🇸 EN ESPAÑOL"])
            if existing_editions.get("es"):
                es_line = f"🔊 Versión completa en español: {existing_editions['es']}"
                desc_parts.extend([es_line, ""])
                if existing_editions["es"] not in localizations["es"]["description"]:
                    localizations["es"]["description"] = f"{es_line}\n\n" + localizations["es"]["description"]
            desc_parts.extend([localizations["es"]["title"], "", localizations["es"]["description"].split("\n\n⏱️")[0]])
        if localizations.get("ua"):
            desc_parts.extend(["", "━━━━━━━━━━━━━━━━━━━━", "🇺🇦 УКРАЇНСЬКОЮ"])
            if existing_editions.get("ua"):
                ua_line = f"🔊 Повна версія з українською озвучкою: {existing_editions['ua']}"
                desc_parts.extend([ua_line, ""])
                localizations["ua"]["description"] = f"{ua_line}\n\n" + localizations["ua"]["description"]
            desc_parts.extend([localizations["ua"]["title"], "", localizations["ua"]["description"].split("\n\n⏱️")[0]])
        if localizations.get("ru"):
            desc_parts.extend(["", "━━━━━━━━━━━━━━━━━━━━", "🌐 ПО-РУССКИ"])
            ru_alt_url = existing_editions.get("ru") or existing_flickr_url
            if ru_alt_url:
                ru_line = f"🔊 Версия с авторской озвучкой на русском: {ru_alt_url}"
                desc_parts.extend([ru_line, ""])
                if ru_alt_url not in localizations["ru"]["description"]:
                    localizations["ru"]["description"] = f"{ru_line}\n\n" + localizations["ru"]["description"]
            desc_parts.extend([localizations["ru"]["title"], "", localizations["ru"]["description"].split("\n\n⏱️")[0]])

    desc_parts.extend(["", hashtags])
    description_text = strip_inline_cross_locale_hashtags(
        "\n".join(desc_parts),
        primary_lang="en",
    )

    assert_no_private_residence_pii(
        {
            "title": title_primary,
            "title_ua": localizations.get("ua", {}).get("title"),
            "title_ru": localizations.get("ru", {}).get("title"),
            "title_es": localizations.get("es", {}).get("title"),
            "title_alternatives": [title_alt_1, title_alt_2],
            "description": description_text,
            "localizations": localizations,
            "chapters": chapters_en,
            "narration_scripts": narration_scripts,
            "tags": tags,
        },
        context=f"{project_name}/generate_youtube_metadata",
    )
    _assert_youtube_storytelling_and_title_preflight(
        {
            "title": title_primary,
            "title_ua": title_ua_parsed if m_title_ua or ua_parts else None,
            "title_ru": title_ru_parsed if m_title_ru or ru_parts else None,
            "release_tier": release_tier,
            "description": description_text,
            "localizations": localizations,
            "chapters": [{"start_sec": round(st, 1), "timecode": fmt_mmss(st), "title": lbl} for st, lbl in chapters_en],
            "narration_scripts": narration_scripts,
        },
        allow_long_title=allow_long_title,
        context=f"{project_name}/generate_youtube_metadata",
    )

    description_text = sanitize_yt_numeric_hashtags(description_text)
    for loc_val in localizations.values():
        if isinstance(loc_val, dict) and isinstance(loc_val.get("description"), str):
            loc_val["description"] = sanitize_yt_numeric_hashtags(loc_val["description"])

    srt_files: dict[str, str] = {}
    en_cues_to_write = srt_en if srt_en else raw_cues
    if en_cues_to_write and not (proj_dir / "captions.en.srt").exists():
        write_srt(en_cues_to_write, proj_dir / "captions.en.srt")
    if (proj_dir / "captions.en.srt").exists():
        srt_files["en"] = "captions.en.srt"
    if srt_ua and not (proj_dir / "captions.ua.srt").exists():
        write_srt(srt_ua, proj_dir / "captions.ua.srt")
    if (proj_dir / "captions.ua.srt").exists():
        srt_files["ua"] = "captions.ua.srt"
    if srt_ru and not (proj_dir / "captions.ru.srt").exists():
        write_srt(srt_ru, proj_dir / "captions.ru.srt")
    if (proj_dir / "captions.ru.srt").exists():
        srt_files["ru"] = "captions.ru.srt"
    if srt_es and not (proj_dir / "captions.es.srt").exists():
        write_srt(srt_es, proj_dir / "captions.es.srt")
    if (proj_dir / "captions.es.srt").exists():
        srt_files["es"] = "captions.es.srt"
    if (proj_dir / "captions.tr.srt").exists():
        srt_files["tr"] = "captions.tr.srt"

    if any(narration_scripts.values()) and not (proj_dir / "narration_scripts.json").exists():
        (proj_dir / "narration_scripts.json").write_text(json.dumps(narration_scripts, indent=2, ensure_ascii=False), encoding="utf-8")

    from agvs_core.qa_critic import (
        ThumbnailQAViolationError,
        assert_thumbnail_passes_qa,
        audit_thumbnail_authenticity,
        resolve_project_thumbnail_asset,
    )

    sb_thumb_cfg = parse_storyboard_thumbnail_cfg(storyboard_text)
    thumb_headline = resolve_thumbnail_headline(thumb_text, sb_thumb_cfg, key="headline_text", fallback="MALLORCA CYCLING")
    thumb_headline_ua = resolve_thumbnail_headline(thumb_text_ua, sb_thumb_cfg, key="headline_text_ua", fallback="")
    thumb_headline_ru = resolve_thumbnail_headline(thumb_text_ru, sb_thumb_cfg, key="headline_text_ru", fallback="")
    thumb_headline_es = resolve_thumbnail_headline(thumb_text_es, sb_thumb_cfg, key="headline_text_es", fallback="")

    thumb_path = proj_dir / "thumbnail.jpg"
    thumb_ok = False
    regenerated_primary_thumb = False
    resolved_hero_p: Path | None = None
    resolved_prop_p: Path | None = None

    if thumb_mode == "preserve" and thumb_path.exists():
        thumb_ok = True
    elif thumb_mode in ("composite_ai", "preserve"):
        regenerated_primary_thumb = True
        if thumb_hero is not None:
            resolved_hero_p = resolve_project_thumbnail_asset(proj_dir, thumb_hero, allow_archival=False)
            if resolved_hero_p is None:
                raise ThumbnailQAViolationError(
                    f"CLI --thumb-hero '{thumb_hero}' was not found (or is an archival flashback) in {proj_dir.name}."
                )
        elif sb_thumb_cfg.get("hero_image"):
            resolved_hero_p = resolve_project_thumbnail_asset(proj_dir, sb_thumb_cfg["hero_image"], allow_archival=False)
            if resolved_hero_p is None:
                raise ThumbnailQAViolationError(
                    f"Storyboard.md specifies thumbnail.hero_image='{sb_thumb_cfg['hero_image']}', "
                    f"but no matching present-day asset (.jpg/.HEIC) exists in {proj_dir.name} or its raw ride folder! "
                    "Refusing to invoke composite_ai without real rider pixels."
                )
        elif (proj_dir / "thumb_candidates" / "alexander_selfie.jpg").exists():
            resolved_hero_p = proj_dir / "thumb_candidates" / "alexander_selfie.jpg"

        if thumb_prop is not None:
            resolved_prop_p = resolve_project_thumbnail_asset(proj_dir, thumb_prop, allow_archival=True)
        else:
            sb_prop_ref = (
                sb_thumb_cfg.get("prop_image")
                or sb_thumb_cfg.get("secondary_flashback_inset")
                or sb_thumb_cfg.get("inset_image")
            )
            if sb_prop_ref:
                resolved_prop_p = resolve_project_thumbnail_asset(proj_dir, sb_prop_ref, allow_archival=True)

        backdrop_tmp = proj_dir / ".thumb_backdrop_tmp.jpg"
        resolved_bg_p = _extract_backdrop_fallback(
            proj_dir,
            mp4_path,
            sb_thumb_cfg,
            thumb_sec,
            backdrop_tmp,
            cli_backdrop=thumb_backdrop,
        )
        is_cycling_proj = not bool(
            re.search(r'genre:\s*["\']?(?:social|party|event|course|walk|family|anniversary)', storyboard_text, re.IGNORECASE)
        )
        critic_feedback: str | None = None
        try:
            for attempt in range(1, 3):
                thumb_ok = generate_composite_thumbnail(
                    thumb_path,
                    thumb_headline,
                    resolved_hero_p,
                    resolved_prop_p,
                    backdrop_img_path=resolved_bg_p,
                    is_cycling=is_cycling_proj,
                    extra_critic_feedback=critic_feedback,
                )
                if not thumb_ok or skip_thumbnail_qa:
                    break
                qa_defs = audit_thumbnail_authenticity(
                    thumb_path,
                    project_dir=proj_dir,
                    hero_ref_path=resolved_hero_p,
                    prop_ref_path=resolved_prop_p,
                    expected_headline=thumb_headline,
                )
                p0_defs = [d for d in qa_defs if d.severity == "P0"]
                if not p0_defs:
                    existing_thumb_qa_hashes[thumb_path.name] = hashlib.sha256(thumb_path.read_bytes()).hexdigest()
                    break
                critic_feedback = " | ".join(d.description for d in p0_defs)
                if attempt == 2:
                    raise ThumbnailQAViolationError(
                        f"Generated thumbnail.jpg failed P0 Authenticity & Exact-Kit QA Gate after 2 attempts: {critic_feedback}"
                    )
        finally:
            backdrop_tmp.unlink(missing_ok=True)
        if not thumb_ok and not thumb_path.exists():
            thumb_ok = extract_thumbnail(mp4_path, thumb_path, thumb_sec)
    else:
        regenerated_primary_thumb = True
        thumb_ok = extract_thumbnail(mp4_path, thumb_path, thumb_sec)

    # Note: UA video/thumbnail production is retired across AGVS v3.3 (`EN` + `RU` only).
    thumb_ru_path = proj_dir / "thumbnail_ru.jpg"
    thumb_es_path = proj_dir / "thumbnail_es.jpg"
    if thumb_ok and thumb_headline_ru and (regenerated_primary_thumb or not thumb_ru_path.exists()):
        if localize_existing_thumbnail(thumb_path, thumb_ru_path, "Russian", thumb_headline, thumb_headline_ru) and not skip_thumbnail_qa:
            ru_sha = assert_thumbnail_passes_qa(
                thumb_ru_path,
                project_dir=proj_dir,
                hero_ref_path=resolved_hero_p,
                prop_ref_path=resolved_prop_p,
                expected_headline=thumb_headline_ru,
                force_recheck=True,
            )
            existing_thumb_qa_hashes[thumb_ru_path.name] = ru_sha
    if thumb_ok and thumb_headline_es and (regenerated_primary_thumb or not thumb_es_path.exists()):
        if localize_existing_thumbnail(thumb_path, thumb_es_path, "Spanish", thumb_headline, thumb_headline_es) and not skip_thumbnail_qa:
            es_sha = assert_thumbnail_passes_qa(
                thumb_es_path,
                project_dir=proj_dir,
                hero_ref_path=resolved_hero_p,
                prop_ref_path=resolved_prop_p,
                expected_headline=thumb_headline_es,
                force_recheck=True,
            )
            existing_thumb_qa_hashes[thumb_es_path.name] = es_sha

    m_date = re.search(r"(\d{4}-\d{2}-\d{2})", project_name)
    recording_date_iso = f"{m_date.group(1)}T00:00:00.000Z" if m_date else None

    m_sb_lang = re.search(r'primary_audio_language:\s*["\']?([A-Za-z]{2,3})["\']?', storyboard_text, re.IGNORECASE)
    declared_audio_lang = (
        m_sb_lang.group(1).strip().lower()
        if m_sb_lang
        else str(spec_data.get("primary_language") or "en").strip().lower()
    )
    eff_video_filename = mp4_path.name
    eff_thumb_filename = thumb_path.name if thumb_ok else None
    if declared_audio_lang == "ru":
        base_stem_gen = re.sub(r"_(RU|UA|ES)$", "", mp4_path.stem, flags=re.IGNORECASE)
        ru_sib_gen = mp4_path.with_name(f"{base_stem_gen}_RU{mp4_path.suffix}")
        if ru_sib_gen.exists() or not mp4_path.stem.upper().endswith("_RU"):
            eff_video_filename = f"{base_stem_gen}_RU{mp4_path.suffix}"
        if thumb_ru_path.exists():
            eff_thumb_filename = thumb_ru_path.name

    telemetry_truth: dict[str, Any] | None = None
    try:
        from agvs_core.telemetry_gpx import load_project_telemetry

        tel_info = load_project_telemetry(proj_dir, project_name=project_name)
        if float(tel_info.get("max_speed_mph") or 0.0) > 0.0:
            telemetry_truth = {
                "speed_source": tel_info["speed_source"],
                "max_speed_mph": tel_info["max_speed_mph"],
                "max_speed_kmh": tel_info["max_speed_kmh"],
                "garmin_fit_files": [fp.name for fp in (tel_info.get("fit_files") or [])],
                "laps_count": len(tel_info.get("laps") or []),
            }
            if strava_info and strava_info.get("strava_max_speed_mph") is not None:
                s_max = float(strava_info["strava_max_speed_mph"])
                telemetry_truth["strava_max_speed_mph"] = s_max
                delta = round(float(tel_info["max_speed_mph"]) - s_max, 2)
                if delta >= 0.05:
                    telemetry_truth["strava_5s_smoothing_delta_mph"] = delta
    except Exception:
        telemetry_truth = None

    metadata: dict[str, Any] = {
        "project_name": project_name,
        "recording_date": recording_date_iso,
        "video_file": eff_video_filename,
        "thumbnail_file": eff_thumb_filename,
        "default_language": declared_audio_lang,
        "default_audio_language": declared_audio_lang,
        "thumbnail_timestamp_sec": thumb_sec,
        "title": title_primary,
        "title_ua": localizations.get("ua", {}).get("title"),
        "title_ru": localizations.get("ru", {}).get("title"),
        "title_es": localizations.get("es", {}).get("title"),
        "title_alternatives": [title_alt_1, title_alt_2],
        "playlists": playlists,
        "description": description_text,
        "localizations": localizations,
        "srt_files": srt_files,
        "narration_scripts": narration_scripts,
        "tags": tags,
        "category_id": "17",
        "release_tier": release_tier,
        "privacy_status": DEFAULT_YOUTUBE_PRIVACY_STATUS,
        "made_for_kids": False,
        "chapters": [{"start_sec": round(st, 1), "timecode": fmt_mmss(st), "title": lbl} for st, lbl in chapters_en],
        "toponym_glossary_ru": toponym_glossary_ru,
        "music_credits": music_credits,
        "related_youtube_links": yt_links,
        "strava_activity_id": strava_info["activity_id"] if strava_info else None,
        "strava_url": strava_info["strava_url"] if strava_info else None,
    }
    if telemetry_truth is not None:
        metadata["telemetry_truth"] = telemetry_truth
    if existing_yt_editions is not None:
        metadata["youtube_editions"] = existing_yt_editions
    if existing_url:
        metadata["published_youtube_url"] = existing_url
    if existing_vid:
        metadata["published_video_id"] = existing_vid
    if existing_editions:
        metadata["edition_urls"] = existing_editions
    if existing_hashes:
        metadata["caption_hashes"] = existing_hashes
    if existing_thumb_qa_hashes:
        metadata["thumbnail_qa_hashes"] = existing_thumb_qa_hashes
    if existing_flickr_url:
        metadata["published_flickr_url"] = existing_flickr_url
    if release_tier == "lab_exercise":
        metadata["auto_create_playlists"] = True
        metadata["playlist_privacy"] = "public"
    if json_out.exists():
        try:
            prev_meta = json.loads(json_out.read_text(encoding="utf-8"))
            for keep_key in (
                "conversation_ids",
                "strava_previous_title",
                "strava_synced_title",
                "strava_crosslinked_video_id",
                "strava_crosslinked_at",
                "went_public_at_utc",
                "flickr_privacy",
                "audience_restricted",
            ):
                if keep_key in prev_meta and keep_key not in metadata:
                    metadata[keep_key] = prev_meta[keep_key]
        except Exception:
            pass

    json_out.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        from agvs_core.title_sync import sync_project_titles

        sync_project_titles(proj_dir)
    except Exception:
        pass
    promo_out = build_facebook_promo(proj_dir, metadata, live_url=existing_url, edition_urls=existing_editions)
    _assert_youtube_storytelling_and_title_preflight(
        {**metadata, "facebook_promo": promo_out},
        allow_long_title=allow_long_title,
        context=f"{project_name}/youtube_metadata.json",
    )
    return metadata


# ---------------------------------------------------------------------------
# YouTube Data API v3 Upload & Sync
# ---------------------------------------------------------------------------
def load_dotenv_if_needed() -> None:
    env_file = get_studio_root() / ".env"
    if not os.environ.get("GOOGLE_OAUTH_CLIENT_ID") and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def get_youtube_service() -> Any:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    load_dotenv_if_needed()
    client_id = os.environ.get("GOOGLE_OAUTH_CLIENT_ID")
    client_secret = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET")
    refresh_token = os.environ.get("GOOGLE_OAUTH_REFRESH_TOKEN") or os.environ.get("YOUTUBE_OAUTH_REFRESH_TOKEN")
    creds = None

    if refresh_token and client_id and client_secret:
        try:
            creds = Credentials(
                None,
                refresh_token=refresh_token,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=client_id,
                client_secret=client_secret,
                scopes=SCOPES,
            )
            creds.refresh(Request())
        except Exception:
            creds = None

    if not creds and TOKEN_FILE.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
                TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
        except Exception:
            creds = None

    if not creds or not creds.valid:
        project_id = os.environ.get("GOOGLE_CLOUD_PROJECT", "antigravity-video-studio")
        if not client_id or not client_secret:
            raise RuntimeError("GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET not found in environment.")
        client_config = {
            "installed": {
                "client_id": client_id,
                "client_secret": client_secret,
                "project_id": project_id,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                "redirect_uris": ["http://localhost"],
            }
        }
        flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
        creds = flow.run_local_server(port=0)
        OAUTH_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(OAUTH_DIR, 0o700)
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
        os.chmod(TOKEN_FILE, 0o600)

    return build("youtube", "v3", credentials=creds)


def register_in_archive_index(meta: dict[str, Any], youtube_url: str) -> None:
    m = re.search(r"(?:v=|youtu\.be/|video/)([A-Za-z0-9_-]{11})", youtube_url)
    vid_id = m.group(1) if m else youtube_url
    clean_url = f"https://www.youtube.com/watch?v={vid_id}"
    entry = {
        "id": vid_id,
        "url": clean_url,
        "title": meta.get("title", ""),
        "upload_date": datetime.date.today().strftime("%Y%m%d"),
        "description_snippet": meta.get("description", "")[:500],
        "chapters": meta.get("chapters", []),
        "project_name": meta.get("project_name", ""),
    }
    from agvs_core.concurrency import acquire_resource

    with acquire_resource("archive_ledger", project=str(meta.get("project_name") or vid_id), operation="yt-archive-index"):
        yt_idx = get_yt_index_path()
        yt_idx.parent.mkdir(parents=True, exist_ok=True)
        with yt_idx.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def assign_playlists_and_captions(youtube: Any, vid_id: str, meta: dict[str, Any], meta_path: Path | None = None) -> None:
    from googleapiclient.http import MediaFileUpload

    target_playlists = [str(p).strip() for p in (meta.get("playlists") or []) if str(p).strip()]
    if target_playlists:
        try:
            by_lower: dict[str, str] = {}
            pl_req = youtube.playlists().list(part="snippet", mine=True, maxResults=50)
            while pl_req:
                pl_resp = pl_req.execute()
                for item in pl_resp.get("items", []):
                    pl_title = (item.get("snippet", {}).get("title") or "").strip()
                    if pl_title and pl_title.lower() not in by_lower:
                        by_lower[pl_title.lower()] = item["id"]
                pl_req = youtube.playlists().list_next(pl_req, pl_resp)

            disk_meta: dict[str, Any] = {}
            if meta_path and Path(meta_path).exists():
                try:
                    disk_meta = json.loads(Path(meta_path).read_text(encoding="utf-8"))
                except Exception:
                    disk_meta = {}
            allow_custom_create = bool(
                meta.get("auto_create_playlists")
                or meta.get("playlist_privacy")
                or disk_meta.get("auto_create_playlists")
                or disk_meta.get("playlist_privacy")
            )
            pl_privacy = str(meta.get("playlist_privacy") or disk_meta.get("playlist_privacy") or "public").strip().lower()
            if pl_privacy not in ("public", "unlisted", "private"):
                pl_privacy = "public"
            pl_desc = redact_private_residence_pii(str(meta.get("playlist_description") or disk_meta.get("playlist_description") or ""))
            playlist_urls: dict[str, str] = {}

            for desired_title in target_playlists:
                pl_id = by_lower.get(desired_title.lower())
                just_created = False
                is_lab_playlist = desired_title.lower() == LAB_EXERCISE_PLAYLIST_TITLE.lower()
                eff_pl_priv = "public" if is_lab_playlist else pl_privacy
                if not pl_id and (allow_custom_create or is_lab_playlist or re.match(r"^\d{4}\b", desired_title)):
                    created = youtube.playlists().insert(
                        part="snippet,status",
                        body={
                            "snippet": {"title": desired_title, "description": pl_desc},
                            "status": {"privacyStatus": eff_pl_priv},
                        },
                    ).execute()
                    pl_id = created.get("id")
                    if pl_id:
                        by_lower[desired_title.lower()] = pl_id
                        just_created = True
                        import time as _time
                        _time.sleep(2.0)
                if not pl_id:
                    continue
                playlist_urls[desired_title] = f"https://www.youtube.com/playlist?list={pl_id}"

                # Idempotency guard: check if vid_id is already in pl_id
                already_in = False
                if not just_created:
                    it_req = youtube.playlistItems().list(part="snippet", playlistId=pl_id, maxResults=50)
                    while it_req:
                        it_resp = it_req.execute()
                        if any(x.get("snippet", {}).get("resourceId", {}).get("videoId") == vid_id for x in it_resp.get("items", [])):
                            already_in = True
                            break
                        it_req = youtube.playlistItems().list_next(it_req, it_resp)

                if not already_in:
                    youtube.playlistItems().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "playlistId": pl_id,
                                "resourceId": {"kind": "youtube#video", "videoId": vid_id},
                            }
                        },
                    ).execute()
            if playlist_urls and meta_path and Path(meta_path).exists():
                stored_meta = json.loads(Path(meta_path).read_text(encoding="utf-8"))
                stored_meta.setdefault("playlist_urls", {}).update(playlist_urls)
                Path(meta_path).write_text(json.dumps(stored_meta, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    existing_langs: dict[str, list[str]] = {}
    try:
        cap_list = youtube.captions().list(part="snippet", videoId=vid_id).execute()
        for c in cap_list.get("items", []):
            if c["snippet"].get("trackKind") != "ASR":
                existing_langs.setdefault(c["snippet"]["language"], []).append(c["id"])
    except Exception:
        pass

    caption_hashes = meta.setdefault("caption_hashes", {})
    if meta_path and Path(meta_path).exists():
        try:
            disk_meta = json.loads(Path(meta_path).read_text(encoding="utf-8"))
            if "caption_hashes" in disk_meta:
                caption_hashes.update(disk_meta["caption_hashes"])
        except Exception:
            pass

    hashes_changed = False
    for lang, srt_path in meta.get("srt_files", {}).items():
        yt_lang = to_youtube_bcp47_lang(lang)
        srt_file = Path(srt_path)
        if not srt_file.is_absolute() and meta_path:
            srt_file = Path(meta_path).parent / srt_path
        if srt_file.exists():
            current_hash = compute_srt_sha256(srt_file)
            cache_key = f"{vid_id}:{yt_lang}"
            if yt_lang in existing_langs and caption_hashes.get(cache_key) == current_hash:
                continue

            media = MediaFileUpload(str(srt_file), mimetype="application/x-subrip")
            for old_id in existing_langs.get(yt_lang, []):
                try:
                    youtube.captions().delete(id=old_id).execute()
                except Exception:
                    pass
            youtube.captions().insert(
                part="snippet",
                body={
                    "snippet": {
                        "videoId": vid_id,
                        "language": yt_lang,
                        "name": YT_LANG_NAMES.get(lang, lang),
                        "isDraft": False,
                    }
                },
                media_body=media,
            ).execute()
            caption_hashes[cache_key] = current_hash
            hashes_changed = True

    if hashes_changed and meta_path and Path(meta_path).exists():
        try:
            stored_meta = json.loads(Path(meta_path).read_text(encoding="utf-8"))
            stored_meta.setdefault("caption_hashes", {}).update(caption_hashes)
            Path(meta_path).write_text(json.dumps(stored_meta, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def infer_recording_date_iso(meta: dict[str, Any], video_path: Path | None = None) -> str | None:
    raw = meta.get("recording_date") or ""
    if raw:
        m = re.search(r"(\d{4}-\d{2}-\d{2})", str(raw))
        if m:
            return f"{m.group(1)}T00:00:00.000Z"
    for candidate in (meta.get("project_name", ""), meta.get("title", ""), video_path.name if video_path else ""):
        m = re.search(r"(\d{4}-\d{2}-\d{2})", str(candidate))
        if m:
            return f"{m.group(1)}T00:00:00.000Z"
    return None


def sanitize_yt_numeric_hashtags(desc: str) -> str:
    """
    Scrub private residence unit numbers (`#373`, `Casa de Oro №373`, `Unit #373`) completely
    and rewrite harmless standalone numeric pound tokens (`#1`, `Climb #1`, `(#1 & #2)`) into
    `No. 1` so YouTube's description parser never promotes `#\\d+\\b` into clickable video hashtags.
    """
    if not desc:
        return ""
    cleaned = redact_private_residence_pii(str(desc))
    cleaned = re.sub(r"(?<![/\w&])#(\d+)\b", r"No. \1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned


def sanitize_yt_description(desc: str, max_bytes: int = 4850, *, primary_lang: str = "en") -> str:
    cleaned = strip_inline_cross_locale_hashtags(
        sanitize_yt_numeric_hashtags((desc or "").replace("<", "‹").replace(">", "›")),
        primary_lang=primary_lang,
    )
    encoded = cleaned.encode("utf-8")
    if len(encoded) <= max_bytes:
        return cleaned
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    last_nl = truncated.rfind("\n")
    if last_nl > max_bytes // 2:
        truncated = truncated[:last_nl]
    return truncated.rstrip()


_CHAPTER_LINE_AND_TC_RE = re.compile(r"^\s*(\d{1,2}:\d{2}(?::\d{2})?)\s+(.+?)\s*$")


_CHAPTER_LINE_RE = re.compile(r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s+(.+?)\s*$")


def _normalize_release_tier_metadata(meta: dict[str, Any]) -> str:
    """
    Normalize `release_tier` (`main_feature` | `lab_exercise`) and ensure `lab_exercise`
    videos auto-include the public playlist `"AGVS Filmmaking & Gear Lab"`.
    """
    tier = "lab_exercise" if str(meta.get("release_tier") or "main_feature").strip().lower() == "lab_exercise" else "main_feature"
    meta["release_tier"] = tier
    if tier == "lab_exercise":
        pls = [str(p).strip() for p in (meta.get("playlists") or []) if str(p).strip()]
        if not any(p.lower() == LAB_EXERCISE_PLAYLIST_TITLE.lower() for p in pls):
            pls.append(LAB_EXERCISE_PLAYLIST_TITLE)
        meta["playlists"] = pls
        meta["auto_create_playlists"] = True
        meta.setdefault("playlist_privacy", "public")
    return tier


def _assert_youtube_storytelling_and_title_preflight(
    meta: dict[str, Any],
    *,
    allow_long_title: bool = False,
    sync_strava: bool = False,
    check_narration_scripts: bool = True,
    context: str = "youtube_metadata.json",
) -> None:
    """
    Enforce Article XX (Plain-Human Storytelling Law) across YouTube/Flickr titles, 00:00 chapters,
    and narration_scripts VO cues, plus the hard `<= 65`-char YouTube / `<= 52`-char Strava title gate.
    """
    from agvs_core.strava_intel import MAX_STRAVA_MOBILE_TITLE_CHARS, clean_strava_title_from_video_title

    locs = meta.get("localizations") or {}
    title_checks: list[tuple[str, str | None]] = [
        ("title (EN)", meta.get("title")),
        ("title_ua (UA)", meta.get("title_ua") or (locs.get("ua") or {}).get("title")),
        ("title_ru (RU)", meta.get("title_ru") or (locs.get("ru") or {}).get("title")),
    ]
    for label, val in title_checks:
        if isinstance(val, str) and val.strip():
            clean_t = val.strip()
            assert_plain_human_storytelling(clean_t, field_name=f"{context}:{label}")
            if not allow_long_title and len(clean_t) > MAX_YOUTUBE_MOBILE_TITLE_CHARS:
                suggested = compact_mobile_video_title(clean_t)
                raise MobileTitleLengthViolationError(
                    f"Mobile Title Length Law Violation in {context} ({label}): {len(clean_t)} chars exceeds "
                    f"{MAX_YOUTUBE_MOBILE_TITLE_CHARS}-char ceiling: {clean_t!r}. "
                    f"Suggested mobile-safe title ({len(suggested)} chars): {suggested!r} "
                    "(or pass --allow-long-title)."
                )

    for lang_k, loc_obj in locs.items():
        if isinstance(loc_obj, dict):
            lt = loc_obj.get("title")
            if isinstance(lt, str) and lt.strip():
                assert_plain_human_storytelling(lt.strip(), field_name=f"{context}:localizations[{lang_k}].title")
                if str(lang_k).lower() == "ru":
                    assert_clean_ru_toponyms(lt.strip(), field_name=f"{context}:localizations[ru].title")
            ld = loc_obj.get("description")
            if isinstance(ld, str):
                if str(lang_k).lower() == "ru":
                    ru_opening_paras = [
                        p.strip()
                        for p in ld.split("\n\n")
                        if p.strip()
                        and not p.strip().startswith(("🗺️", "🔊", "📍", "#", "🎬", "⏱️", "━"))
                    ]
                    if ru_opening_paras:
                        ru_hook_sents = re.split(r"(?<=[.!?])\s+", ru_opening_paras[0])
                        ru_opening_hook = " ".join(ru_hook_sents[:2]).strip()
                        if ru_opening_hook:
                            assert_clean_ru_toponyms(
                                ru_opening_hook,
                                field_name=f"{context}:localizations[ru].description_opening_hook",
                            )
                for ln in ld.splitlines():
                    m_ch = _CHAPTER_LINE_RE.match(ln)
                    if m_ch:
                        assert_plain_human_storytelling(
                            m_ch.group(1),
                            field_name=f"{context}:localizations[{lang_k}].chapter",
                        )

    flickr_title = (((meta.get("facebook_promo") or {}).get("flickr") or {}).get("title"))
    if isinstance(flickr_title, str) and flickr_title.strip():
        assert_plain_human_storytelling(flickr_title.strip(), field_name=f"{context}:flickr.title")

    eff_tier = str(meta.get("release_tier") or "main_feature").strip().lower()
    for idx, ch in enumerate(meta.get("chapters") or []):
        ch_title = ch.get("title") if isinstance(ch, dict) else (ch[1] if isinstance(ch, (list, tuple)) and len(ch) >= 2 else None)
        if isinstance(ch_title, str) and ch_title.strip():
            assert_plain_human_storytelling(ch_title.strip(), field_name=f"{context}:chapters[{idx}].title")
    assert_clean_editorial_chapters(meta.get("chapters") or [], release_tier=eff_tier, context=f"{context}:chapters")

    desc_str = meta.get("description")
    if isinstance(desc_str, str):
        desc_ch_rows: list[tuple[float | None, str]] = []
        for ln in desc_str.splitlines():
            m_ch = _CHAPTER_LINE_AND_TC_RE.match(ln)
            if m_ch:
                assert_plain_human_storytelling(m_ch.group(2), field_name=f"{context}:description.chapter")
                desc_ch_rows.append((_parse_mmss_to_seconds(m_ch.group(1)), m_ch.group(2)))
        if desc_ch_rows:
            assert_clean_editorial_chapters(desc_ch_rows, release_tier=eff_tier, context=f"{context}:description.chapters")

    if isinstance(meta.get("title_ru"), str) and meta["title_ru"].strip():
        assert_clean_ru_toponyms(meta["title_ru"].strip(), field_name=f"{context}:title_ru")

    ns_map = (meta.get("narration_scripts") or {}) if check_narration_scripts else {}
    if isinstance(ns_map, dict):
        for lang_k, cues in ns_map.items():
            if isinstance(cues, dict):
                for cue_id, cue_txt in cues.items():
                    if isinstance(cue_txt, str) and cue_txt.strip():
                        assert_plain_human_storytelling(
                            cue_txt.strip(),
                            field_name=f"{context}:narration_scripts[{lang_k}][{cue_id}]",
                        )
                        if str(lang_k).lower() == "ru":
                            assert_clean_ru_toponyms(
                                cue_txt.strip(),
                                field_name=f"{context}:narration_scripts[ru][{cue_id}]",
                            )

    is_lab = str(meta.get("release_tier") or "main_feature").strip().lower() == "lab_exercise"
    skip_strava = str(meta.get("strava_publishing", "")).strip().lower() == "skip" or (is_lab and not sync_strava)
    if not skip_strava:
        for st_label, st_val in (
            ("strava.ride_title", (((meta.get("facebook_promo") or {}).get("strava") or {}).get("ride_title"))),
            ("strava_synced_title", meta.get("strava_synced_title")),
        ):
            if isinstance(st_val, str) and st_val.strip():
                clean_st = st_val.strip()
                assert_plain_human_storytelling(clean_st, field_name=f"{context}:{st_label}")
                if not allow_long_title and len(clean_st) > MAX_STRAVA_MOBILE_TITLE_CHARS:
                    sug_st = clean_strava_title_from_video_title(clean_st)
                    raise MobileTitleLengthViolationError(
                        f"Strava Mobile Title Length Law Violation in {context} ({st_label}): {len(clean_st)} chars "
                        f"exceeds {MAX_STRAVA_MOBILE_TITLE_CHARS}-char ceiling: {clean_st!r}. "
                        f"Suggested Strava title ({len(sug_st)} chars): {sug_st!r} (or pass --allow-long-title)."
                    )


def _assert_youtube_metadata_pii_preflight(meta: dict[str, Any], context: str = "youtube_metadata.json") -> None:
    assert_no_private_residence_pii(
        {
            "title": meta.get("title"),
            "title_ua": meta.get("title_ua"),
            "title_ru": meta.get("title_ru"),
            "title_es": meta.get("title_es"),
            "title_alternatives": meta.get("title_alternatives"),
            "description": meta.get("description"),
            "localizations": meta.get("localizations"),
            "chapters": meta.get("chapters"),
            "narration_scripts": meta.get("narration_scripts"),
            "tags": meta.get("tags"),
        },
        context=context,
    )


def _compact_metadata_titles_in_place(meta: dict[str, Any]) -> None:
    from agvs_core.strava_intel import clean_strava_title_from_video_title

    if isinstance(meta.get("title"), str):
        meta["title"] = compact_mobile_video_title(meta["title"])
    for k_t in ("title_ua", "title_ru", "title_es"):
        if isinstance(meta.get(k_t), str) and meta[k_t].strip():
            meta[k_t] = compact_mobile_video_title(meta[k_t])
    for loc_v in (meta.get("localizations") or {}).values():
        if isinstance(loc_v, dict) and isinstance(loc_v.get("title"), str):
            loc_v["title"] = compact_mobile_video_title(loc_v["title"])
    fb_strava = ((meta.get("facebook_promo") or {}).get("strava")) if isinstance(meta.get("facebook_promo"), dict) else None
    if isinstance(fb_strava, dict) and isinstance(fb_strava.get("ride_title"), str) and fb_strava["ride_title"].strip():
        fb_strava["ride_title"] = clean_strava_title_from_video_title(fb_strava["ride_title"])
    if isinstance(meta.get("strava_synced_title"), str) and meta["strava_synced_title"].strip():
        meta["strava_synced_title"] = clean_strava_title_from_video_title(meta["strava_synced_title"])


def set_live_youtube_thumbnail(
    vid_id: str,
    thumb_path: Path,
    *,
    meta_path: Path | None = None,
    youtube: Any | None = None,
    skip_thumbnail_qa: bool = False,
) -> None:
    """Run the P0 Thumbnail Authenticity & Exact-Kit QA Gate on `thumb_path`, upload via `thumbnails().set`, and warm YouTube's CDN."""
    from agvs_core.qa_critic import assert_thumbnail_passes_qa
    from googleapiclient.http import MediaFileUpload

    clean_vid = vid_id.strip().removeprefix("ytid:")
    tp = Path(thumb_path).expanduser().resolve()
    if not skip_thumbnail_qa:
        assert_thumbnail_passes_qa(tp, meta_path=meta_path)

    yt = youtube or get_youtube_service()
    yt.thumbnails().set(
        videoId=clean_vid,
        media_body=MediaFileUpload(str(tp), mimetype="image/jpeg"),
    ).execute()

    import urllib.request as _ureq

    yt_url = f"https://www.youtube.com/watch?v={clean_vid}"
    for _warm_url in (f"https://i.ytimg.com/vi/{clean_vid}/maxresdefault.jpg", yt_url):
        try:
            _r = _ureq.Request(_warm_url, headers={"User-Agent": "facebookexternalhit/1.1"})
            with _ureq.urlopen(_r, timeout=4) as _resp:
                _resp.read(4096)
        except Exception:
            pass


def update_existing_video_via_api(
    meta_path: Path,
    vid_id: str,
    skip_playlists: bool = False,
    skip_captions: bool = False,
    youtube: Any | None = None,
    allow_long_title: bool = False,
    compact_titles: bool = False,
    skip_thumbnail: bool = False,
    skip_thumbnail_qa: bool = False,
) -> None:
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if compact_titles:
        _compact_metadata_titles_in_place(meta)
    ctx = f"{meta_path.parent.name}/youtube_metadata.json"
    _assert_youtube_metadata_pii_preflight(meta, context=ctx)
    _assert_youtube_storytelling_and_title_preflight(
        meta,
        allow_long_title=allow_long_title,
        check_narration_scripts=False,
        context=ctx,
    )
    youtube = youtube or get_youtube_service()
    localizations = copy_locs = {
        k: dict(v) if isinstance(v, dict) else v
        for k, v in (meta.get("localizations", {}) or {}).items()
    }
    if isinstance(copy_locs.get("ru"), dict) and isinstance(meta.get("toponym_glossary_ru"), list) and meta["toponym_glossary_ru"]:
        copy_locs["ru"]["description"] = inject_toponym_glossary_ru(
            str(copy_locs["ru"].get("description") or ""),
            meta["toponym_glossary_ru"],
        )
    rec_date_iso = infer_recording_date_iso(meta)

    wire_default_lang = to_youtube_bcp47_lang(
        meta.get("default_language") or meta.get("primary_language") or "en"
    )
    body: dict[str, Any] = {
        "id": vid_id,
        "snippet": {
            "title": meta["title"][:100],
            "description": sanitize_yt_description(meta["description"], primary_lang=wire_default_lang),
            "tags": meta.get("tags", []),
            "categoryId": str(meta.get("category_id", "17")),
            "defaultLanguage": wire_default_lang,
            "defaultAudioLanguage": wire_default_lang,
        },
    }
    parts = ["snippet"]
    if localizations:
        body["localizations"] = {
            to_youtube_bcp47_lang(lang): {
                "title": loc["title"][:100],
                "description": sanitize_yt_description(loc["description"], primary_lang=lang),
            }
            for lang, loc in localizations.items()
        }
        parts.append("localizations")
    if rec_date_iso:
        body["recordingDetails"] = {"recordingDate": rec_date_iso}
        parts.append("recordingDetails")

    thumb_rel = None if skip_thumbnail else meta.get("thumbnail_file")
    thumb_p: Path | None = None
    if thumb_rel:
        cand_tp = Path(thumb_rel) if Path(thumb_rel).is_absolute() else (meta_path.parent / thumb_rel)
        if cand_tp.exists():
            thumb_p = cand_tp
            if not skip_thumbnail_qa:
                from agvs_core.qa_critic import assert_thumbnail_passes_qa

                assert_thumbnail_passes_qa(thumb_p, meta_path=meta_path)

    youtube.videos().update(part=",".join(parts), body=body).execute()
    if thumb_p is not None:
        try:
            set_live_youtube_thumbnail(
                vid_id,
                thumb_p,
                meta_path=meta_path,
                youtube=youtube,
                skip_thumbnail_qa=True,
            )
        except Exception as th_exc:
            print(f"[warn] thumbnails().set failed for {vid_id}: {th_exc}", file=sys.stderr)
    meta_for_sync = dict(meta)
    if skip_playlists:
        meta_for_sync["playlists"] = []
    if skip_captions:
        meta_for_sync["srt_files"] = {}
    if meta_for_sync.get("playlists") or meta_for_sync.get("srt_files"):
        assign_playlists_and_captions(youtube, vid_id, meta_for_sync, meta_path=meta_path)
    try:
        from agvs_core.title_sync import sync_project_titles

        sync_project_titles(meta_path.parent, sync_strava=True)
    except Exception:
        pass


def upload_raw_video(
    youtube: Any,
    video_path: Path,
    title: str,
    description: str,
    privacy: str = DEFAULT_YOUTUBE_PRIVACY_STATUS,
    default_lang: str = "en",
    tags: list[str] | None = None,
    category_id: str = "17",
    thumbnail_path: Path | None = None,
    playlists: list[str] | None = None,
    srt_files: dict[str, str] | None = None,
    localizations: dict[str, dict[str, str]] | None = None,
    recording_date_iso: str | None = None,
    meta_path: Path | None = None,
    skip_thumbnail_qa: bool = False,
) -> tuple[str, str]:
    from googleapiclient.http import MediaFileUpload

    assert_no_private_residence_pii(
        {"title": title, "description": description, "tags": tags, "localizations": localizations},
        context=f"upload_raw_video:{video_path.name}",
    )
    assert_mp4_audio_matches_declared_language(Path(video_path), default_lang)
    if thumbnail_path and Path(thumbnail_path).exists() and not skip_thumbnail_qa:
        from agvs_core.qa_critic import assert_thumbnail_passes_qa

        assert_thumbnail_passes_qa(Path(thumbnail_path), meta_path=meta_path)
    wire_default_lang = to_youtube_bcp47_lang(default_lang)
    rec_iso = recording_date_iso or infer_recording_date_iso({"title": title}, video_path)
    body: dict[str, Any] = {
        "snippet": {
            "title": title[:100],
            "description": sanitize_yt_description(description, primary_lang=wire_default_lang),
            "tags": tags or [],
            "categoryId": str(category_id),
            "defaultLanguage": wire_default_lang,
            "defaultAudioLanguage": wire_default_lang,
        },
        "status": {
            "privacyStatus": privacy or DEFAULT_YOUTUBE_PRIVACY_STATUS,
            "selfDeclaredMadeForKids": False,
        },
    }
    parts = ["snippet", "status"]
    if localizations:
        body["localizations"] = {
            to_youtube_bcp47_lang(lang): {
                "title": loc["title"][:100],
                "description": sanitize_yt_description(loc["description"], primary_lang=lang),
            }
            for lang, loc in localizations.items()
        }
        parts.append("localizations")
    if rec_iso:
        body["recordingDetails"] = {"recordingDate": rec_iso}
        parts.append("recordingDetails")

    from agvs_core.concurrency import acquire_resource

    with acquire_resource("network_upload", project=video_path.stem, operation="youtube-4k-upload"):
        media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True)
        req = youtube.videos().insert(part=",".join(parts), body=body, media_body=media)
        response = None
        transient_retries = 0
        while response is None:
            try:
                status, response = req.next_chunk(num_retries=5)
                if status:
                    pct = int(status.progress() * 100)
                    if pct % 20 == 0:
                        print(f"  [YouTube Upload] {pct}% ({video_path.name})", flush=True)
                transient_retries = 0
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError) as exc:
                transient_retries += 1
                if transient_retries > 8:
                    raise
                import time as _time
                if hasattr(req, "http") and hasattr(req.http, "connections"):
                    req.http.connections.clear()
                wait_s = min(15.0, 1.5 * transient_retries)
                print(f"  [YouTube Upload] Transient socket reset ({exc}); resuming chunk in {wait_s:.1f}s (attempt {transient_retries}/8)...", flush=True)
                _time.sleep(wait_s)

        vid_id = response["id"]
        yt_url = f"https://www.youtube.com/watch?v={vid_id}"

        if thumbnail_path and thumbnail_path.exists():
            try:
                set_live_youtube_thumbnail(
                    vid_id,
                    thumbnail_path,
                    meta_path=meta_path,
                    youtube=youtube,
                    skip_thumbnail_qa=True,
                )
            except Exception as th_exc:
                print(f"[warn] thumbnails().set failed for {vid_id}: {th_exc}", file=sys.stderr)

        assign_playlists_and_captions(
            youtube,
            vid_id,
            {"playlists": playlists or [], "srt_files": srt_files or {}},
            meta_path=meta_path,
        )
    return vid_id, yt_url


def post_pinned_language_comment(youtube: Any, video_id: str, edition_urls: dict[str, str]) -> None:
    if not edition_urls or not any(k in edition_urls for k in ("es", "ua", "ru")):
        return
    comment_lines = ["🔊 Watch with full localized voice-over:"]
    if "es" in edition_urls:
        comment_lines.append(f"• 🇪🇸 Versión en español (con narración y subtítulos): {edition_urls['es']}")
    if "ua" in edition_urls:
        comment_lines.append(f"• 🇺🇦 Українська версія: {edition_urls['ua']}")
    if "ru" in edition_urls:
        comment_lines.append(f"• 🌐 На русском языке: {edition_urls['ru']}")
    comment_text = "\n".join(comment_lines)
    try:
        existing = youtube.commentThreads().list(part="snippet", videoId=video_id).execute().get("items", [])
        for item in existing:
            txt = item["snippet"]["topLevelComment"]["snippet"].get("textOriginal", "")
            if any(u in txt for u in edition_urls.values()):
                return
        youtube.commentThreads().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": video_id,
                    "topLevelComment": {"snippet": {"textOriginal": comment_text}},
                }
            },
        ).execute()
    except Exception:
        pass


_EXPECTED_ISO639_2_BY_LANG: dict[str, frozenset[str]] = {
    "en": frozenset({"eng", "en"}),
    "ru": frozenset({"rus", "ru"}),
    "ua": frozenset({"ukr", "uk", "ua"}),
    "uk": frozenset({"ukr", "uk", "ua"}),
    "es": frozenset({"spa", "es"}),
}
_EDITION_SUFFIX_BY_LANG: dict[str, str] = {
    "ru": "_RU",
    "ua": "_UA",
    "uk": "_UA",
    "es": "_ES",
}


def probe_mp4_audio_stream_language(video_path: Path) -> str | None:
    """Return lowercase `a:0` container `tags.language` (`'eng'`, `'rus'`, etc.) when present, else None."""
    if not video_path.exists() or video_path.stat().st_size < 1024:
        return None
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream_tags=language",
                "-of",
                "json",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=5.0,
        )
        if res.returncode == 0 and res.stdout.strip():
            parsed = json.loads(res.stdout)
            streams = parsed.get("streams") or []
            if streams:
                lang = str(((streams[0].get("tags") or {}).get("language")) or "").strip().lower()
                if lang and lang not in {"und", "unknown"}:
                    return lang
    except Exception:
        pass
    return None


def probe_mp4_visual_edition_tag(video_path: Path) -> tuple[str | None, str | None]:
    """Return `(visual_edition, export_mode)` stamped in container `format.tags.comment`, else `(None, None)`."""
    if not video_path.exists() or video_path.stat().st_size < 1024:
        return None, None
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format_tags=comment",
                "-of",
                "json",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=5.0,
        )
        if res.returncode == 0 and res.stdout.strip():
            parsed = json.loads(res.stdout)
            comment = str(((parsed.get("format") or {}).get("tags") or {}).get("comment") or "")
            m_vis = re.search(r"agvs_visual_edition=([A-Za-z]{2,3})", comment)
            m_mode = re.search(r"agvs_export_mode=([A-Za-z0-9_-]+)", comment)
            return (
                m_vis.group(1).lower() if m_vis else None,
                m_mode.group(1).lower() if m_mode else None,
            )
    except Exception:
        pass
    return None, None


def assert_mp4_audio_matches_declared_language(
    video_path: Path,
    expected_lang: str,
    *,
    require_localized_visuals: bool = False,
) -> None:
    """
    Hard pre-upload guardrail preventing:
      1. An English-remuxed `<project>.mp4` (`a:0 language=eng`) from ever uploading as `'ru'` (or vice versa), AND
      2. A Frankenstein `visual=en` + `audio=ru` MP4 from uploading when localized `_RU.fcproj` visuals are required.
    """
    norm_exp = (expected_lang or "en").strip().lower().split("-")[0]
    if norm_exp == "uk":
        norm_exp = "ua"
    allowed = _EXPECTED_ISO639_2_BY_LANG.get(norm_exp)
    if not allowed:
        return
    actual = probe_mp4_audio_stream_language(video_path)
    if actual and actual not in allowed:
        raise ValueError(
            f"Audio language mismatch blocked before upload: '{video_path.name}' has stream a:0 "
            f"language='{actual}', which conflicts with declared upload language '{expected_lang}' "
            f"(expected one of {sorted(allowed)}). Use the matching localized edition file!"
        )
    vis_ed, exp_mode = probe_mp4_visual_edition_tag(video_path)
    if vis_ed and norm_exp in ("ru", "es", "en") and vis_ed != norm_exp:
        if require_localized_visuals or exp_mode in ("localized_4k_render", "localized_flickr_1080p") or norm_exp == "en":
            raise ValueError(
                f"Visual edition mismatch blocked before upload: '{video_path.name}' was rendered with "
                f"visual edition '{vis_ed}' (mode='{exp_mode}') instead of expected '{norm_exp}' bookends/cards/HUD!"
            )


def _resolve_video_path(meta_path: Path, video_file: str) -> Path:
    p = Path(video_file)
    if p.is_absolute():
        return p
    cand = meta_path.parent / p
    if cand.exists():
        return cand
    exports_cand = get_exports_dir() / meta_path.parent.parent.name / p.name
    if exports_cand.exists():
        return exports_cand
    return cand


def resolve_edition_matched_video_path(meta_path: Path, meta: dict[str, Any]) -> Path:
    """
    Resolve `meta['video_file']` for single-edition uploads, automatically upgrading `<project>.mp4`
    (which `universal_4k_remux` stamps with English VO) to `<project>_RU.mp4` (`_ES.mp4`, `_UA.mp4`)
    whenever `default_audio_language` / `default_language` / `primary_language` is non-English.
    """
    raw_p = _resolve_video_path(meta_path, str(meta["video_file"]))
    declared = (
        str(meta.get("default_audio_language") or meta.get("default_language") or meta.get("primary_language") or "en")
        .strip()
        .lower()
        .split("-")[0]
    )
    suffix = _EDITION_SUFFIX_BY_LANG.get(declared)
    if suffix and not raw_p.stem.upper().endswith(suffix):
        base_stem = re.sub(r"_(RU|UA|ES)$", "", raw_p.stem, flags=re.IGNORECASE)
        loc_cand = raw_p.with_name(f"{base_stem}{suffix}{raw_p.suffix}")
        if loc_cand.exists():
            print(
                f"  [Audio-Edition Guard] Switched upload source from '{raw_p.name}' to '{loc_cand.name}' "
                f"to match declared audio language '{declared}'.",
                flush=True,
            )
            return loc_cand
    return raw_p


def upload_option_b_multilingual(
    meta_path: Path,
    privacy_primary: str = DEFAULT_YOUTUBE_PRIVACY_STATUS,
    privacy_editions: str = DEFAULT_YOUTUBE_PRIVACY_STATUS,
    reuse_en_id: str | None = None,
    delete_old_editions: list[str] | None = None,
    force_reupload: bool = False,
    sync_strava: bool = False,
    skip_thumbnail_qa: bool = False,
) -> str:
    youtube = get_youtube_service()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    release_tier = _normalize_release_tier_metadata(meta)
    primary_mp4 = _resolve_video_path(meta_path, meta["video_file"])
    thumb_path = Path(meta["thumbnail_file"]) if meta.get("thumbnail_file") else None
    if thumb_path and not thumb_path.is_absolute():
        thumb_path = meta_path.parent / thumb_path

    playlists = meta.get("playlists", [])
    tags = meta.get("tags", [])
    cat_id = meta.get("category_id", "17")
    srt_files = meta.get("srt_files", {})
    locs = meta.get("localizations", {})
    allowed_editions = {str(x).strip().lower() for x in (meta.get("youtube_editions") or ("ru",))}

    base_stem = re.sub(r"_(RU|UA|ES)$", "", primary_mp4.stem, flags=re.IGNORECASE)
    prim_lang = (meta.get("default_language") or meta.get("primary_language") or "en").strip().lower()
    ua_mp4 = primary_mp4.with_name(f"{base_stem}_UA.mp4")
    ru_mp4 = primary_mp4.with_name(f"{base_stem}_RU.mp4")
    es_mp4 = primary_mp4.with_name(f"{base_stem}_ES.mp4")
    proj_dir = meta_path.parent
    ua_thumb = proj_dir / "thumbnail_ua.jpg"
    ru_thumb = proj_dir / "thumbnail_ru.jpg"
    es_thumb = proj_dir / "thumbnail_es.jpg"
    if prim_lang == "ru" and ru_thumb.exists():
        thumb_path = ru_thumb
    elif prim_lang == "es" and es_thumb.exists():
        thumb_path = es_thumb
    rec_date_iso = infer_recording_date_iso(meta, primary_mp4)

    edition_urls: dict[str, str] = dict(meta.get("edition_urls") or {})

    if "es" in allowed_editions and prim_lang != "es" and es_mp4.exists() and not should_skip_video_insert_on_resume(meta, force_reupload=force_reupload, edition_key="es"):
        es_title = locs.get("es", {}).get("title", f"{meta['title']} (Versión en Español)")
        es_base_desc = locs.get("es", {}).get("description", meta["description"])
        es_desc = f"🇪🇸 Versión en español con narración y subtítulos.\n\n{es_base_desc}"
        es_srts = dict(srt_files) if srt_files else {}
        _es_id, es_url = upload_raw_video(
            youtube,
            video_path=es_mp4,
            title=es_title,
            description=es_desc,
            privacy=privacy_editions,
            default_lang="es",
            tags=list(dict.fromkeys(tags + ["Mallorca", "Español"])),
            category_id=cat_id,
            thumbnail_path=es_thumb if es_thumb.exists() else thumb_path,
            playlists=playlists,
            srt_files=es_srts,
            recording_date_iso=rec_date_iso,
            meta_path=meta_path,
        )
        edition_urls["es"] = es_url
        meta["edition_urls"] = edition_urls
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        register_in_archive_index({"title": es_title, "description": es_desc, "chapters": meta.get("chapters", []), "project_name": meta.get("project_name", "")}, es_url)

    if "ua" in allowed_editions and ua_mp4.exists() and not should_skip_video_insert_on_resume(meta, force_reupload=force_reupload, edition_key="ua"):
        ua_title = locs.get("ua", {}).get("title", f"{meta['title']} (Українська озвучка)")
        ua_base_desc = locs.get("ua", {}).get("description", meta["description"])
        ua_desc = f"🇺🇦 Українська версія з авторським закадровим голосом.\n\n{ua_base_desc}"
        ua_srts = {"ua": srt_files["ua"]} if "ua" in srt_files else {}
        _ua_id, ua_url = upload_raw_video(
            youtube,
            video_path=ua_mp4,
            title=ua_title,
            description=ua_desc,
            privacy=privacy_editions,
            default_lang="uk",
            tags=tags + ["Майорка", "Українська озвучка"],
            category_id=cat_id,
            thumbnail_path=ua_thumb if ua_thumb.exists() else thumb_path,
            playlists=playlists,
            srt_files=ua_srts,
            recording_date_iso=rec_date_iso,
            meta_path=meta_path,
        )
        edition_urls["ua"] = ua_url
        meta["edition_urls"] = edition_urls
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        register_in_archive_index({"title": ua_title, "description": ua_desc, "chapters": meta.get("chapters", []), "project_name": meta.get("project_name", "")}, ua_url)

    if "ru" in allowed_editions and prim_lang != "ru" and ru_mp4.exists() and not should_skip_video_insert_on_resume(meta, force_reupload=force_reupload, edition_key="ru"):
        ru_title = locs.get("ru", {}).get("title", f"{meta['title']} (Озвучка на русском)")
        ru_base_desc = locs.get("ru", {}).get("description", meta["description"])
        if isinstance(meta.get("toponym_glossary_ru"), list) and meta["toponym_glossary_ru"]:
            ru_base_desc = inject_toponym_glossary_ru(ru_base_desc, meta["toponym_glossary_ru"])
            if isinstance(locs.get("ru"), dict):
                locs["ru"]["description"] = ru_base_desc
        ru_desc = f"🌐 Версия с авторским закадровым голосом.\n\n{ru_base_desc}"
        ru_srts = dict(srt_files) if srt_files else {}
        ru_extra_tags = ["Майорка", "Русская озвучка"] if any("mallorca" in t.lower() for t in tags) else ["Русская озвучка"]
        _ru_id, ru_url = upload_raw_video(
            youtube,
            video_path=ru_mp4,
            title=ru_title,
            description=ru_desc,
            privacy=privacy_editions,
            default_lang="ru",
            tags=list(dict.fromkeys(tags + ru_extra_tags)),
            category_id=cat_id,
            thumbnail_path=ru_thumb if ru_thumb.exists() else thumb_path,
            playlists=playlists,
            srt_files=ru_srts,
            localizations=locs,
            recording_date_iso=rec_date_iso,
            meta_path=meta_path,
            skip_thumbnail_qa=skip_thumbnail_qa,
        )
        edition_urls["ru"] = ru_url
        meta["edition_urls"] = edition_urls
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        register_in_archive_index({"title": ru_title, "description": ru_desc, "chapters": meta.get("chapters", []), "project_name": meta.get("project_name", "")}, ru_url)
        if privacy_editions == "public":
            record_public_release(
                video_id=_ru_id,
                project_name=str(meta.get("project_name") or proj_dir.name),
                lang="ru",
                release_tier=release_tier,
            )

    primary_desc = meta["description"]
    if "es" in edition_urls and edition_urls["es"] not in primary_desc:
        es_link_line = f"🔊 Versión completa en español: {edition_urls['es']}\n\n"
        if "🇪🇸 EN ESPAÑOL\n" in primary_desc:
            primary_desc = primary_desc.replace("🇪🇸 EN ESPAÑOL\n", f"🇪🇸 EN ESPAÑOL\n{es_link_line}")
        else:
            primary_desc = f"🇪🇸 Versión completa en español: {edition_urls['es']}\n\n{primary_desc}"
        if locs.get("es") and edition_urls["es"] not in locs["es"].get("description", ""):
            locs["es"]["description"] = f"{es_link_line}{locs['es'].get('description', '')}"
    if "ua" in edition_urls and edition_urls["ua"] not in primary_desc:
        ua_link_line = f"🔊 Повна версія з українською озвучкою: {edition_urls['ua']}\n\n"
        if "🇺🇦 УКРАЇНСЬКОЮ" in primary_desc:
            primary_desc = primary_desc.replace("🇺🇦 УКРАЇНСЬКОЮ\n", f"🇺🇦 УКРАЇНСЬКОЮ\n{ua_link_line}")
    if "ru" in edition_urls and edition_urls["ru"] not in primary_desc:
        ru_link_line = f"🔊 Версия с авторской озвучкой на русском (4K): {edition_urls['ru']}\n\n"
        if "🌐 ПО-РУССКИ" in primary_desc:
            primary_desc = primary_desc.replace("🌐 ПО-РУССКИ\n", f"🌐 ПО-РУССКИ\n{ru_link_line}")
        else:
            primary_desc = f"{ru_link_line}{primary_desc}"
        if locs.get("ru") and edition_urls["ru"] not in locs["ru"].get("description", ""):
            locs["ru"]["description"] = f"{ru_link_line}{locs['ru'].get('description', '')}"

    meta["description"] = primary_desc
    meta["localizations"] = locs
    if rec_date_iso:
        meta["recording_date"] = rec_date_iso

    effective_reuse_id = reuse_en_id or (meta.get("published_video_id") if should_skip_video_insert_on_resume(meta, force_reupload=force_reupload) else None)
    if effective_reuse_id:
        en_id = effective_reuse_id
        en_url = f"https://www.youtube.com/watch?v={en_id}"
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        update_existing_video_via_api(
            meta_path,
            en_id,
            skip_playlists=True,
            youtube=youtube,
            skip_thumbnail_qa=skip_thumbnail_qa,
        )
    else:
        en_id, en_url = upload_raw_video(
            youtube,
            video_path=primary_mp4,
            title=meta["title"],
            description=primary_desc,
            privacy=privacy_primary,
            default_lang=prim_lang,
            tags=tags,
            category_id=cat_id,
            thumbnail_path=thumb_path,
            playlists=playlists,
            srt_files=srt_files,
            localizations=locs,
            recording_date_iso=rec_date_iso,
            meta_path=meta_path,
            skip_thumbnail_qa=skip_thumbnail_qa,
        )
        register_in_archive_index(meta, en_url)
        if privacy_primary == "public":
            record_public_release(
                video_id=en_id,
                project_name=str(meta.get("project_name") or proj_dir.name),
                lang=prim_lang,
                release_tier=release_tier,
            )

    if delete_old_editions:
        for old_vid in delete_old_editions:
            if old_vid.strip():
                try:
                    youtube.videos().delete(id=old_vid.strip()).execute()
                except Exception:
                    pass

    post_pinned_language_comment(youtube, en_id, edition_urls)
    meta["published_youtube_url"] = en_url
    meta["published_video_id"] = en_id
    meta["edition_urls"] = edition_urls
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        from agvs_core.ride_map import export_project_ride_map_route_json
        export_project_ride_map_route_json(meta_path.parent, title=str(meta.get("title") or ""))
    except Exception:
        pass
    output_facebook_promo_after_publish(meta_path, en_url, edition_urls, sync_strava=sync_strava)
    try:
        from agvs_core.export_cleanup import cleanup_verified_project_exports
        cleanup_verified_project_exports(meta_path.parent)
    except Exception:
        pass
    return en_url


def output_facebook_promo_after_publish(
    meta_path: Path,
    live_url: str,
    edition_urls: dict[str, str] | None = None,
    *,
    sync_strava: bool = False,
) -> None:
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        release_tier = _normalize_release_tier_metadata(meta)
        # Automatically cross-link the newly published YouTube video as Line 1 of the Strava ride description
        # AND sync the catchy video title onto the Strava activity (skipped for lab_exercise unless --sync-strava)!
        try:
            from agvs_core.strava_intel import (
                clean_strava_title_from_video_title,
                prepend_youtube_link_to_strava,
                resolve_project_strava_activity,
            )
            is_lab_skip = release_tier == "lab_exercise" and not sync_strava
            if is_lab_skip:
                print("  [lab_exercise] Skipping Strava activity title overwrite (pass --sync-strava to force).")
            skip_strava = str(meta.get("strava_publishing", "")).strip().lower() == "skip" or is_lab_skip
            s_aid = None if skip_strava else meta.get("strava_activity_id")
            if not s_aid and not skip_strava:
                s_res = resolve_project_strava_activity(meta_path.parent)
                if s_res:
                    s_aid = s_res["activity_id"]
                    meta["strava_activity_id"] = s_aid
                    meta["strava_url"] = s_res["strava_url"]
            if s_aid and live_url and "YOUR_VIDEO" not in live_url:
                leave_strava_as_is = bool(meta.get("strava_leave_title_as_is"))
                explicit_wry_strava_title = str(meta.get("strava_custom_title") or "").strip()
                if leave_strava_as_is:
                    target_strava_title = None
                elif explicit_wry_strava_title:
                    target_strava_title = explicit_wry_strava_title[:100].strip()
                else:
                    custom_strava_title = ((meta.get("facebook_promo") or {}).get("strava") or {}).get("ride_title")
                    raw_for_strava = (
                        meta.get("title", "")
                        if not custom_strava_title or len(custom_strava_title) >= 60
                        else custom_strava_title
                    )
                    target_strava_title = clean_strava_title_from_video_title(raw_for_strava)
                link_res = prepend_youtube_link_to_strava(
                    video_id_or_url=live_url,
                    activity_id=int(s_aid),
                    project_dir=str(meta_path.parent),
                    new_title=target_strava_title,
                    story_teaser=str(meta.get("strava_story_teaser") or "").strip() or None,
                )
                meta["strava_url"] = link_res["strava_url"]
                if link_res.get("previous_name") and not meta.get("strava_previous_title"):
                    meta["strava_previous_title"] = link_res["previous_name"]
                meta["strava_synced_title"] = link_res["activity_name"]
                meta["strava_crosslinked_video_id"] = link_res["youtube_short_url"].rsplit("/", 1)[-1]
                meta["strava_crosslinked_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
                print(
                    f"✅ Strava Synced ({link_res['status']}): {link_res['strava_url']}\n"
                    f"   Title  -> {link_res['activity_name']}\n"
                    f"   Line 1 -> `{link_res['prepend_line']}` ({link_res['preserved_existing_lines']} existing lines preserved)"
                )
        except Exception as strava_exc:
            print(f"[warn] Strava description/title auto-sync skipped: {strava_exc}", file=sys.stderr)

        promo = build_facebook_promo(meta_path.parent, meta, live_url=live_url, edition_urls=edition_urls)
        print_promo_box(promo)
        try:
            from agvs_core.title_sync import sync_project_titles

            sync_project_titles(meta_path.parent)
        except Exception:
            pass
    except Exception:
        pass


def metadata_cli_main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Generate Imperial YouTube metadata, ua/ru localizations & .srt files")
    p.add_argument("--project-dir", required=True)
    p.add_argument("--mp4", required=True)
    p.add_argument("--thumb-sec", type=float, default=56.5)
    p.add_argument("--thumb-mode", choices=["preserve", "composite_ai", "frame"], default="preserve")
    p.add_argument("--thumb-text", default=None, help="3-4 word ALL-CAPS headline override (defaults to Storyboard Section 5)")
    p.add_argument("--thumb-text-ua", default=None)
    p.add_argument("--thumb-text-ru", default=None)
    p.add_argument("--thumb-text-es", default=None)
    p.add_argument("--thumb-hero", default=None)
    p.add_argument("--thumb-prop", default=None)
    p.add_argument("--thumb-backdrop", default=None, help="Optional real scenic backdrop image or raw frame path")
    p.add_argument("--skip-thumbnail-qa", action="store_true", help="Emergency bypass of P0 Multimodal Thumbnail Authenticity QA Gate")
    p.add_argument("--allow-long-title", action="store_true", help="Explicitly bypass the <= 65-char YouTube / <= 52-char Strava mobile title gate")
    args = p.parse_args(argv)

    generate_project_youtube_metadata(
        proj_dir=Path(args.project_dir),
        mp4_path=Path(args.mp4),
        thumb_sec=args.thumb_sec,
        thumb_mode=args.thumb_mode,
        thumb_text=args.thumb_text,
        thumb_text_ua=args.thumb_text_ua,
        thumb_text_ru=args.thumb_text_ru,
        thumb_text_es=args.thumb_text_es,
        thumb_hero=Path(args.thumb_hero).expanduser() if args.thumb_hero else None,
        thumb_prop=Path(args.thumb_prop).expanduser() if args.thumb_prop else None,
        thumb_backdrop=Path(args.thumb_backdrop).expanduser() if args.thumb_backdrop else None,
        allow_long_title=args.allow_long_title,
        skip_thumbnail_qa=args.skip_thumbnail_qa,
    )
    return 0


def scrub_live_video_via_api(
    vid_id: str,
    *,
    youtube: Any | None = None,
    compact_titles: bool = False,
    allow_long_title: bool = False,
) -> dict[str, Any]:
    """
    Fetch live `snippet,localizations,recordingDetails` for `vid_id`, scrub private residence
    unit numbers (`#373`, `Casa de Oro №373`) and numeric `#\\d+` hashtags, enforce Article XX
    and `<= 65`-char title gates, and push the cleaned metadata back via `videos().update`.
    Works even when a historical upload (e.g. `SnamsoPyXKk`) has no local `youtube_metadata.json`.
    """
    yt = youtube or get_youtube_service()
    items = yt.videos().list(part="snippet,localizations,recordingDetails", id=vid_id).execute().get("items", [])
    if not items:
        raise LookupError(f"YouTube video '{vid_id}' not found on authenticated channel.")
    item = items[0]
    snip = dict(item.get("snippet") or {})
    locs = dict(item.get("localizations") or {})

    clean_title = redact_private_residence_pii(str(snip.get("title") or ""))
    if compact_titles:
        clean_title = compact_mobile_video_title(clean_title)
    clean_desc = sanitize_yt_description(str(snip.get("description") or ""))
    clean_tags = [
        t_clean
        for t in (snip.get("tags") or [])
        if (t_clean := redact_private_residence_pii(str(t)).strip())
    ]

    clean_locs: dict[str, dict[str, str]] = {}
    for lk, lv in locs.items():
        if not isinstance(lv, dict):
            continue
        lt = redact_private_residence_pii(str(lv.get("title") or clean_title))
        if compact_titles:
            lt = compact_mobile_video_title(lt)
        ld = sanitize_yt_description(str(lv.get("description") or ""))
        clean_locs[lk] = {"title": lt[:100], "description": ld}

    validation_meta = {
        "title": clean_title,
        "description": clean_desc,
        "tags": clean_tags,
        "localizations": clean_locs,
        "strava_publishing": "skip",
    }
    ctx = f"live_youtube:{vid_id}"
    _assert_youtube_metadata_pii_preflight(validation_meta, context=ctx)
    _assert_youtube_storytelling_and_title_preflight(
        validation_meta,
        allow_long_title=allow_long_title,
        check_narration_scripts=False,
        context=ctx,
    )

    snip["title"] = clean_title[:100]
    snip["description"] = clean_desc
    snip["tags"] = clean_tags
    body: dict[str, Any] = {"id": vid_id, "snippet": snip}
    parts = ["snippet"]
    if clean_locs:
        body["localizations"] = clean_locs
        parts.append("localizations")
    if item.get("recordingDetails"):
        body["recordingDetails"] = item["recordingDetails"]
        parts.append("recordingDetails")
    yt.videos().update(part=",".join(parts), body=body).execute()

    # Also scrub any non-ASR uploaded `.srt` caption tracks on `vid_id` that leak residence PII / unit numbers.
    # Always use atomic `captions().update` (never `delete` + `insert`) and persist a local `.srt` backup first
    # so YouTube API quota exhaustion never drops a live subtitle track.
    scrubbed_caption_langs: list[str] = []
    try:
        cap_items = yt.captions().list(part="snippet", videoId=vid_id).execute().get("items", [])
    except Exception as cap_list_exc:
        if "quotaExceeded" in str(cap_list_exc):
            print(f"⚠️  YouTube daily quota reached before caption scan on {vid_id}; video snippet/localizations are already scrubbed.")
        cap_items = []
    backup_dir = get_cache_dir() / "caption_scrub_backups"
    for cap in cap_items:
        cap_snip = cap.get("snippet") or {}
        if str(cap_snip.get("trackKind") or "").strip().lower() == "asr":
            continue
        cid = cap.get("id")
        if not cid:
            continue
        try:
            raw_srt = yt.captions().download(id=cid, tfmt="srt").execute()
        except Exception as dl_exc:
            if "quotaExceeded" in str(dl_exc):
                print(f"⚠️  YouTube daily quota reached during caption download on {vid_id}; re-run --scrub-live after midnight PT reset.")
                break
            continue
        srt_text = raw_srt.decode("utf-8", errors="replace") if isinstance(raw_srt, (bytes, bytearray)) else str(raw_srt)
        if not find_private_residence_pii_leaks(srt_text):
            continue
        cleaned_srt = redact_private_residence_pii(srt_text)
        assert_no_private_residence_pii(cleaned_srt, context=f"{ctx}:caption[{cap_snip.get('language')}]")
        lang_code = str(cap_snip.get("language", "en"))
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            (backup_dir / f"{vid_id}.{lang_code}.scrubbed.srt").write_text(cleaned_srt, encoding="utf-8")
        except Exception:
            pass
        from googleapiclient.http import MediaFileUpload

        tmp_fd, tmp_srt = tempfile.mkstemp(prefix=f"scrub_{vid_id}_", suffix=".srt")
        os.close(tmp_fd)
        tmp_path = Path(tmp_srt)
        try:
            tmp_path.write_text(cleaned_srt, encoding="utf-8")
            yt.captions().update(
                part="snippet",
                body={
                    "id": cid,
                    "snippet": {
                        "videoId": vid_id,
                        "language": lang_code,
                        "name": cap_snip.get("name", ""),
                        "isDraft": bool(cap_snip.get("isDraft", False)),
                    },
                },
                media_body=MediaFileUpload(str(tmp_path), mimetype="application/x-subrip"),
            ).execute()
            scrubbed_caption_langs.append(lang_code)
        except Exception as upd_exc:
            if "quotaExceeded" in str(upd_exc):
                print(
                    f"⚠️  YouTube daily quota reached before updating {lang_code} caption on {vid_id} "
                    f"(backup saved at {backup_dir / f'{vid_id}.{lang_code}.scrubbed.srt'}; re-run after midnight PT)."
                )
                break
            raise
        finally:
            tmp_path.unlink(missing_ok=True)

    cap_note = f" + captions {scrubbed_caption_langs}" if scrubbed_caption_langs else ""
    print(f"✅ Scrubbed & updated live YouTube video {vid_id}{cap_note} (https://youtu.be/{vid_id})")
    return body


def upload_cli_main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Upload or update YouTube video via YouTube Data API v3")
    p.add_argument("--metadata", required=False, help="Path to youtube_metadata.json (optional when --update-video-id --scrub-live is used)")
    p.add_argument("--privacy", choices=["unlisted", "private", "public"], help="Override privacy status (default: unlisted)")
    p.add_argument("--privacy-editions", choices=["unlisted", "private", "public"], help="Privacy status for Option B secondary editions (default: unlisted; flip RU to public 18-24h later)")
    p.add_argument("--set-privacy", nargs=2, metavar=("VIDEO_ID", "PRIVACY"), help="Flip an existing video ID's privacy (unlisted/public/private) without overwriting primary metadata")
    p.add_argument("--set-thumbnail", nargs=2, metavar=("VIDEO_ID", "THUMB_PATH"), help="QA-verify and push a specific thumbnail JPG to an existing YouTube video ID without touching snippet/title")
    p.add_argument("--skip-thumbnail-qa", action="store_true", help="Emergency bypass of P0 Multimodal Thumbnail Authenticity QA Gate")
    p.add_argument("--option-b", action="store_true")
    p.add_argument("--reuse-en-id")
    p.add_argument("--delete-old-editions")
    p.add_argument("--update-video-id")
    p.add_argument("--scrub-live", action="store_true", help="Fetch live YouTube snippet/localizations for --update-video-id, scrub PII/#373 hashtags, and update in-place")
    p.add_argument("--compact-titles", action="store_true", help="Auto-compact primary and localized titles to <= 65 chars during --update-video-id")
    p.add_argument("--skip-playlists", action="store_true")
    p.add_argument("--skip-captions", action="store_true", help="Skip caption list/sync during --update-video-id to conserve YouTube API quota")
    p.add_argument("--skip-thumbnail", action="store_true", help="Skip thumbnail re-upload during --update-video-id to conserve YouTube API quota")
    p.add_argument("--register-url")
    p.add_argument("--force-reupload", action="store_true", help="Force videos.insert even if published_video_id already exists")
    p.add_argument("--allow-long-title", action="store_true", help="Explicitly bypass the <= 65-char YouTube / <= 52-char Strava mobile title gate")
    p.add_argument("--force-immediate-public", action="store_true", help="Explicitly bypass ReleaseCadenceChallengeError spacing challenges after human confirmation")
    p.add_argument("--enqueue-fifo", action="store_true", help="Upload/keep as unlisted and atomically reserve the next conflict-free project-wide FIFO public slot")
    p.add_argument("--priority", choices=["high", "normal", "low"], default=None, help="Queue priority lane when --enqueue-fifo or --suspend-reserve is used ('high' jumps ahead of others)")
    p.add_argument("--front", action="store_true", help="With --enqueue-fifo: jump to the very front of the queue")
    p.add_argument("--suspend-reserve", action="store_true", help="Upload as unlisted and park in the Dry-Spell Reserve Vault ('suspended' until no newer unpublished videos remain)")
    p.add_argument("--sync-strava", action="store_true", help="Force Strava activity title/link sync even when release_tier == 'lab_exercise'")
    args = p.parse_args(normalize_cli_leading_hyphen_video_ids(argv))

    if args.set_thumbnail:
        vid_arg, th_arg = args.set_thumbnail[0].strip().removeprefix("ytid:"), Path(args.set_thumbnail[1]).expanduser()
        meta_opt = Path(args.metadata).expanduser().resolve() if args.metadata else None
        if not th_arg.is_absolute() and not th_arg.exists() and meta_opt is not None:
            th_arg = meta_opt.parent / th_arg
        set_live_youtube_thumbnail(
            vid_arg,
            th_arg,
            meta_path=meta_opt,
            skip_thumbnail_qa=args.skip_thumbnail_qa,
        )
        print(f"✅ QA-verified & updated live thumbnail on {vid_arg} -> {th_arg.name} (https://youtu.be/{vid_arg})")
        return 0

    if args.update_video_id and args.scrub_live and not args.metadata:
        scrub_live_video_via_api(
            args.update_video_id.strip(),
            compact_titles=args.compact_titles,
            allow_long_title=args.allow_long_title,
        )
        return 0
    if not args.metadata:
        p.error("the following arguments are required: --metadata (unless --update-video-id <ID> --scrub-live is passed)")

    meta_path = Path(args.metadata).expanduser().resolve()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if args.compact_titles and args.update_video_id:
        _compact_metadata_titles_in_place(meta)
    release_tier = _normalize_release_tier_metadata(meta)
    proj_name = str(meta.get("project_name") or meta_path.parent.name)
    prim_lang = str(meta.get("default_language") or meta.get("primary_language") or "en")

    if not args.set_privacy:
        ctx = f"{meta_path.parent.name}/youtube_metadata.json"
        _assert_youtube_metadata_pii_preflight(meta, context=ctx)
        _assert_youtube_storytelling_and_title_preflight(
            meta,
            allow_long_title=args.allow_long_title,
            sync_strava=args.sync_strava,
            check_narration_scripts=not bool(args.update_video_id),
            context=ctx,
        )

    if args.set_privacy:
        target_vid, target_priv = args.set_privacy[0].strip().removeprefix("ytid:"), args.set_privacy[1].strip().lower()
        if target_priv not in ("public", "unlisted", "private"):
            raise ValueError(f"Invalid privacy status: {target_priv!r}")
        target_lang = prim_lang
        for ed_lang, ed_url in (meta.get("edition_urls") or {}).items():
            if extract_video_id(ed_url) == target_vid:
                target_lang = ed_lang
                break
        if target_priv == "public":
            ledger_entries = hydrate_public_release_ledger(persist=False)
            check_public_release_cadence(
                project_name=proj_name,
                lang=target_lang,
                release_tier=release_tier,
                target_privacy="public",
                video_id=target_vid,
                force_immediate_public=args.force_immediate_public,
                ledger_entries=ledger_entries,
            )
        yt_svc = get_youtube_service()
        cur = yt_svc.videos().list(part="status", id=target_vid).execute().get("items", [])
        status_body = cur[0]["status"] if cur else {}
        status_body["privacyStatus"] = target_priv
        yt_svc.videos().update(part="status", body={"id": target_vid, "status": status_body}).execute()
        if target_priv == "public":
            record_public_release(
                video_id=target_vid,
                project_name=proj_name,
                lang=target_lang,
                release_tier=release_tier,
            )
            rebalance_fifo_release_queue()
        print(f"✅ Flipped {target_vid} -> {target_priv} (https://youtu.be/{target_vid})")
        return 0

    if args.register_url:
        meta["published_youtube_url"] = args.register_url
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        register_in_archive_index(meta, args.register_url)
        output_facebook_promo_after_publish(meta_path, args.register_url, meta.get("edition_urls"), sync_strava=args.sync_strava)
        return 0

    if args.update_video_id:
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        update_existing_video_via_api(
            meta_path,
            args.update_video_id,
            args.skip_playlists,
            skip_captions=args.skip_captions,
            allow_long_title=args.allow_long_title,
            compact_titles=args.compact_titles,
            skip_thumbnail=args.skip_thumbnail,
            skip_thumbnail_qa=args.skip_thumbnail_qa,
        )
        yt_url = f"https://www.youtube.com/watch?v={args.update_video_id}"
        meta["published_youtube_url"] = yt_url
        meta["published_video_id"] = args.update_video_id
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        output_facebook_promo_after_publish(meta_path, yt_url, meta.get("edition_urls"), sync_strava=args.sync_strava)
        return 0

    eff_privacy = (
        "unlisted"
        if args.enqueue_fifo and args.privacy is None
        else (
            args.privacy
            if args.privacy is not None
            else ("unlisted" if release_tier == "lab_exercise" else (meta.get("privacy_status") or DEFAULT_YOUTUBE_PRIVACY_STATUS))
        )
    )
    eff_privacy_editions = (
        "unlisted"
        if args.enqueue_fifo and args.privacy_editions is None
        else (
            args.privacy_editions
            if args.privacy_editions is not None
            else ("unlisted" if release_tier == "lab_exercise" else (meta.get("privacy_editions") or DEFAULT_YOUTUBE_PRIVACY_STATUS))
        )
    )
    if eff_privacy == "public" or (args.option_b and eff_privacy_editions == "public"):
        ledger_entries = hydrate_public_release_ledger(persist=False)
        both_opt_b_public = bool(args.option_b and eff_privacy == "public" and eff_privacy_editions == "public")
        if args.option_b and eff_privacy_editions == "public":
            check_public_release_cadence(
                project_name=proj_name,
                lang="ru",
                release_tier=release_tier,
                target_privacy="public",
                video_id=extract_video_id((meta.get("edition_urls") or {}).get("ru")),
                force_immediate_public=args.force_immediate_public,
                ledger_entries=ledger_entries,
                simultaneous_option_b_public=both_opt_b_public,
            )
        if eff_privacy == "public":
            check_public_release_cadence(
                project_name=proj_name,
                lang=prim_lang,
                release_tier=release_tier,
                target_privacy="public",
                video_id=extract_video_id(meta.get("published_video_id")),
                force_immediate_public=args.force_immediate_public,
                ledger_entries=ledger_entries,
                simultaneous_option_b_public=both_opt_b_public,
            )

    meta["privacy_status"] = eff_privacy
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

    if args.option_b:
        old_eds = [x.strip() for x in args.delete_old_editions.split(",") if x.strip()] if args.delete_old_editions else None
        upload_option_b_multilingual(
            meta_path,
            privacy_primary=eff_privacy,
            privacy_editions=eff_privacy_editions,
            reuse_en_id=args.reuse_en_id,
            delete_old_editions=old_eds,
            force_reupload=args.force_reupload,
            sync_strava=args.sync_strava,
            skip_thumbnail_qa=args.skip_thumbnail_qa,
        )
        if args.enqueue_fifo and release_tier != "lab_exercise":
            if eff_privacy == "public" and eff_privacy_editions != "public":
                q_ru = enqueue_public_release(delay_or_iso="+18h", lang="ru", kind="option_b_ru", metadata_path=meta_path)
                print(f"📅 Queued Option B RU in FIFO #{q_ru.get('fifo_seq')}: {q_ru['publish_after_local']} ({q_ru['publish_after_utc']})")
            elif eff_privacy != "public":
                pair = enqueue_option_b_pair(metadata_path=meta_path)
                print(
                    f"📅 Queued Option B in project-wide FIFO:\n"
                    f"   EN -> {pair['en']['publish_after_local']} ({pair['en']['publish_after_utc']})\n"
                    f"   RU -> {pair['ru']['publish_after_local']} ({pair['ru']['publish_after_utc']})"
                )
        return 0

    if should_skip_video_insert_on_resume(meta, force_reupload=args.force_reupload):
        vid_id = str(meta.get("published_video_id") or meta.get("youtube_video_id"))
        update_existing_video_via_api(
            meta_path,
            vid_id,
            args.skip_playlists,
            allow_long_title=args.allow_long_title,
        )
        yt_url = f"https://www.youtube.com/watch?v={vid_id}"
        if args.enqueue_fifo and release_tier != "lab_exercise" and eff_privacy != "public":
            q_entry = enqueue_public_release(delay_or_iso="auto", video_id=vid_id, lang=prim_lang, metadata_path=meta_path)
            print(f"📅 Queued {vid_id} in project-wide FIFO #{q_entry.get('fifo_seq')}: {q_entry['publish_after_local']} ({q_entry['publish_after_utc']})")
        output_facebook_promo_after_publish(meta_path, yt_url, meta.get("edition_urls"), sync_strava=args.sync_strava)
        return 0

    single_mp4 = resolve_edition_matched_video_path(meta_path, meta)
    single_thumb = Path(meta["thumbnail_file"]) if meta.get("thumbnail_file") else None
    if single_thumb and not single_thumb.is_absolute():
        single_thumb = meta_path.parent / single_thumb
    eff_default_lang = (
        meta.get("default_audio_language")
        or meta.get("default_language")
        or meta.get("primary_language")
        or "en"
    )

    vid_id, yt_url = upload_raw_video(
        get_youtube_service(),
        video_path=single_mp4,
        title=meta["title"],
        description=meta["description"],
        privacy=eff_privacy,
        default_lang=eff_default_lang,
        tags=meta.get("tags", []),
        category_id=meta.get("category_id", "17"),
        thumbnail_path=single_thumb,
        playlists=meta.get("playlists", []),
        srt_files=meta.get("srt_files", {}),
        localizations=meta.get("localizations", {}),
        recording_date_iso=meta.get("recording_date"),
        meta_path=meta_path,
        skip_thumbnail_qa=args.skip_thumbnail_qa,
    )
    if meta_path.exists():
        try:
            refreshed = json.loads(meta_path.read_text(encoding="utf-8"))
            if refreshed.get("playlist_urls"):
                meta["playlist_urls"] = refreshed["playlist_urls"]
        except Exception:
            pass
    meta["published_youtube_url"] = yt_url
    meta["published_video_id"] = vid_id
    if eff_privacy == "public":
        rec = record_public_release(
            video_id=vid_id,
            project_name=proj_name,
            lang=prim_lang,
            release_tier=release_tier,
        )
        meta["went_public_at_utc"] = rec["went_public_at_utc"]
        rebalance_fifo_release_queue()
    elif args.suspend_reserve and release_tier != "lab_exercise":
        from agvs_core.release_pacing import suspend_public_release
        s_entry = suspend_public_release(video_id=vid_id, lang=prim_lang, priority=args.priority, metadata_path=meta_path)
        print(f"⏸️ Parked {vid_id} in Dry-Spell Reserve Vault (priority={s_entry.get('priority')}): auto-flips once newer videos clear.")
    elif args.enqueue_fifo and release_tier != "lab_exercise":
        q_entry = enqueue_public_release(
            delay_or_iso="auto",
            video_id=vid_id,
            lang=prim_lang,
            priority=args.priority,
            move_to_front=bool(args.front),
            metadata_path=meta_path,
        )
        print(f"📅 Queued {vid_id} in project-wide FIFO #{q_entry.get('fifo_seq')} [{q_entry.get('priority')}]: {q_entry['publish_after_local']} ({q_entry['publish_after_utc']})")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        from agvs_core.ride_map import export_project_ride_map_route_json
        export_project_ride_map_route_json(meta_path.parent, title=str(meta.get("title") or ""))
    except Exception:
        pass
    register_in_archive_index(meta, yt_url)
    output_facebook_promo_after_publish(meta_path, yt_url, meta.get("edition_urls"), sync_strava=args.sync_strava)
    try:
        from agvs_core.export_cleanup import cleanup_verified_project_exports
        cleanup_verified_project_exports(meta_path.parent)
    except Exception:
        pass
    return 0
