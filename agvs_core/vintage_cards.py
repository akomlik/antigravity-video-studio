"""Warm Vintage Parchment cards, Cyrillic bold parity, emoji stripping, speech pagination, and HUD/map widgets."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from agvs_core.config import find_binary, get_map_tile_cache_dir
from agvs_core.telemetry_gpx import (
    ACTIVITY_SPEED_THRESHOLDS,
    haversine_m,
    load_gpx_track as load_gpx_stream,
    select_primary_ride_gpx,
    should_show_telemetry_hud,
)

# ---------------------------------------------------------------------------
# Color Palette: Warm Mediterranean Parchment & Postage Ink
# ---------------------------------------------------------------------------
COLOR_PARCHMENT_FILL = (244, 239, 230, 242)   # rgba(244, 239, 230, 0.95) (#F4EFE6)
COLOR_ESPRESSO_INK = (35, 31, 29, 255)        # #231F1D (Primary titles, names, metrics)
COLOR_UMBER_INK = (74, 63, 53, 255)           # #4A3F35 (Roles, subtitles, labels)
COLOR_BORDER_UMBER = (92, 80, 67, 255)        # #5C5043 (Outer 3px border)
COLOR_NEATLINE = (216, 207, 192, 255)         # #D8CFC0 (Inner 1px neatline)
COLOR_CRIMSON = (184, 58, 42, 255)            # #B83A2A (Accent stripe, highlights)
COLOR_FOREST_GREEN = (45, 106, 79, 255)       # #2D6A4F (Start pin, normal metrics)
COLOR_AMBER = (200, 125, 32, 255)             # #C87D20 (Warm amber accent)
DEFAULT_HUD_OPACITY = 0.50                    # ~50% translucent glassmorphic HUD default

DEFAULT_SPEECH_MAX_CHARS_PER_PAGE = 48
DEFAULT_SPLIT_LEFT_LABEL = "HB · LOCKED"
DEFAULT_SPLIT_RIGHT_LABEL = "WIDE · LEAN"


class ForeignSpeechCoverageError(ValueError):
    """Raised when an active non-edition-language A1 speech segment lacks a V3 bilingual card."""

# Comprehensive Unicode emoji / pictograph / variation-selector / ZWJ stripper
# Preserves heavy right-wards arrow \u2794 ('➔') used in route subtitle specs.
_EMOJI_RE = re.compile(
    r"(?!\u2794)[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE00-\uFE0F\u200D\u2300-\u23FF\u2B50\u2B55]+"
)


def strip_unicode_emojis(text: str) -> str:
    """Strip all Unicode emojis, variation selectors, and ZWJ sequences for clean Pillow rendering."""
    if not text:
        return ""
    cleaned = _EMOJI_RE.sub("", str(text))
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


# ---------------------------------------------------------------------------
# Strict macOS Apple Font Loader (Zero Monospace, Zero Emojis, Cyrillic Bold Parity)
# ---------------------------------------------------------------------------
def load_apple_font(role: str, size: int, text: str = "") -> ImageFont.FreeTypeFont:
    """
    Load native macOS .ttc/.ttf fonts with explicit face indices for Pillow rendering.
    Automatically enforces Cyrillic stroke-weight parity (Helvetica Neue Bold / Arial Bold)
    whenever Cyrillic characters are present.
    """
    if text and re.search(r"[\u0400-\u04FF]", text):
        cyrillic_candidates: list[tuple[str, int | None]] = [
            ("/System/Library/Fonts/HelveticaNeue.ttc", 1),            # Bold
            ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", None),
            ("/System/Library/Fonts/Helvetica.ttc", 1),
        ]
        for path, idx in cyrillic_candidates:
            p = Path(path)
            if p.exists():
                try:
                    if idx is not None and path.endswith(".ttc"):
                        return ImageFont.truetype(str(p), size=size, index=idx)
                    return ImageFont.truetype(str(p), size=size)
                except Exception:
                    continue

    candidates: dict[str, list[tuple[str, int | None]]] = {
        "card_title": [
            ("/System/Library/Fonts/Avenir Next.ttc", 8),             # Heavy
            ("/System/Library/Fonts/Avenir Next.ttc", 0),             # Bold
            ("/System/Library/Fonts/Supplemental/Futura.ttc", 4),     # Condensed ExtraBold
        ],
        "card_subtitle": [
            ("/System/Library/Fonts/Avenir Next.ttc", 2),             # Demi Bold
            ("/System/Library/Fonts/HelveticaNeue.ttc", 6),           # Medium
        ],
        "stamp_mono": [
            ("/System/Library/Fonts/Supplemental/AmericanTypewriter.ttc", 2),  # Bold
            ("/System/Library/Fonts/Supplemental/Courier New Bold.ttf", None),
            ("/System/Library/Fonts/SFNSMono.ttf", None),
        ],
        "stamp_typewriter": [
            ("/System/Library/Fonts/Supplemental/AmericanTypewriter.ttc", 2),  # Bold
            ("/System/Library/Fonts/SFNSMono.ttf", None),
        ],
        "postcard_script": [
            ("/System/Library/Fonts/Supplemental/Georgia Italic.ttf", None),
            ("/System/Library/Fonts/Supplemental/SnellRoundhand.ttc", 1),      # Bold
            ("/System/Library/Fonts/Supplemental/Bradley Hand.ttf", None),
        ],
        "hero_title": [
            ("/System/Library/Fonts/Avenir Next.ttc", 8),             # Heavy
            ("/System/Library/Fonts/Supplemental/Futura.ttc", 4),
            ("/System/Library/Fonts/HelveticaNeue.ttc", 8),           # Condensed Black
        ],
        "section_header": [
            ("/System/Library/Fonts/Avenir Next.ttc", 0),             # Bold
            ("/System/Library/Fonts/Supplemental/Futura.ttc", 2),     # Bold
            ("/System/Library/Fonts/HelveticaNeue.ttc", 1),           # Bold
        ],
        "body_bold": [
            ("/System/Library/Fonts/Avenir Next.ttc", 2),             # Demi Bold
            ("/System/Library/Fonts/HelveticaNeue.ttc", 6),           # Medium
        ],
        "body_regular": [
            ("/System/Library/Fonts/HelveticaNeue.ttc", 0),           # Regular
            ("/System/Library/Fonts/Avenir Next.ttc", 7),             # Regular
        ],
    }

    for path, idx in candidates.get(role, candidates["card_subtitle"]):
        p = Path(path)
        if p.exists():
            try:
                if idx is not None and path.endswith(".ttc"):
                    return ImageFont.truetype(str(p), size=size, index=idx)
                return ImageFont.truetype(str(p), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _load_font(size: int, bold: bool = False, text: str = "") -> ImageFont.FreeTypeFont:
    role = "card_title" if bold else "card_subtitle"
    return load_apple_font(role, size, text=text)


# ---------------------------------------------------------------------------
# Continuous-Take Multi-Sentence Speech Pagination
# ---------------------------------------------------------------------------
FOREIGN_SPEECH_SCAN_CACHE_VERSION = "v3.3.1_unbiased_lang_detect"

_MIXED_CYR_DIGRAPHS: tuple[tuple[str, str], ...] = (
    ("shch", "щ"),
    ("sch", "щ"),
    ("ch", "ч"),
    ("sh", "ш"),
    ("zh", "ж"),
    ("kh", "х"),
    ("ts", "ц"),
    ("ya", "я"),
    ("yu", "ю"),
    ("yo", "ё"),
)
_MIXED_CYR_CHARS: dict[str, str] = {
    "a": "а",
    "b": "б",
    "c": "с",
    "d": "д",
    "e": "е",
    "f": "ф",
    "g": "г",
    "h": "х",
    "i": "и",
    "j": "й",
    "k": "к",
    "l": "л",
    "m": "м",
    "n": "н",
    "o": "о",
    "p": "п",
    "q": "к",
    "r": "р",
    "s": "с",
    "t": "т",
    "u": "у",
    "v": "в",
    "w": "в",
    "x": "х",
    "y": "й",
    "z": "з",
}


def _normalize_mixed_latin_cyrillic_token(token: str) -> str:
    """Convert mixed-script Whisper BPE tokens (e.g. `Novое` -> `Новое`) to pure Cyrillic while leaving pure-Latin brands (`Ultra-Wide`) untouched."""
    if not (re.search(r"[A-Za-z]", token) and re.search(r"[\u0400-\u04FF]", token)):
        return token
    out = token
    for lat_di, cyr_di in _MIXED_CYR_DIGRAPHS:
        out = re.sub(
            re.escape(lat_di),
            lambda m, cd=cyr_di: cd.upper() if m.group(0).isupper() else (cd.capitalize() if m.group(0)[0].isupper() else cd),
            out,
            flags=re.IGNORECASE,
        )
    chars: list[str] = []
    for ch in out:
        low = ch.lower()
        if low in _MIXED_CYR_CHARS:
            mapped = _MIXED_CYR_CHARS[low]
            chars.append(mapped.upper() if ch.isupper() else mapped)
        else:
            chars.append(ch)
    return "".join(chars)


def sanitize_whisper_spoken_text(raw_text: str, spoken_lang: str = "") -> str:
    """
    Sanitize raw Whisper / live-speech transcript text before caching or rendering V3 cards:
    - Strips Whisper dialogue turn hyphens (`- `, `- Oh! - "..."`),
    - Unwraps redundant outer / full-turn quotes before `«...»` / `"..."` card quoting,
    - Normalizes mixed Latin-in-Cyrillic BPE tokens (`Novое` -> `Новое`) & Latin interjections (`Oh!` -> `О!`)
      when `spoken_lang == "ru"` (or predominantly Cyrillic).
    """
    if not raw_text:
        return ""
    s = strip_unicode_emojis(str(raw_text)).replace("\u0301", "").strip()
    if not s:
        return ""

    # Strip leading Whisper dialogue turn hyphens (`- `, `– `, `— `)
    s = re.sub(r"^\s*[-–—]+\s*", "", s)
    # Strip mid-line Whisper speaker-turn hyphen + wrapped turn quotes (`Oh! - "Novое место..."` -> `Oh! Novое место...`)
    s = re.sub(r'\s+[-–—]+\s+["«“]([^"»”]+)["»”]\s*$', r" \1", s)
    s = re.sub(r'^\s*["«“]([^"»”]+)["»”]\s+[-–—]+\s+', r"\1 ", s)
    s = re.sub(r"(?<=[.!?])\s+[-–—]+\s+", " ", s)

    # Strip redundant outer quotes wrapping the entire utterance
    while len(s) >= 2 and (
        (s[0] == '"' and s[-1] == '"')
        or (s[0] == "«" and s[-1] == "»")
        or (s[0] == "“" and s[-1] == "”")
        or (s[0] == "'" and s[-1] == "'")
    ):
        s = s[1:-1].strip()
        s = re.sub(r"^\s*[-–—]+\s*", "", s)

    lang_norm = (spoken_lang or "").strip().lower()[:2]
    cyr_cnt = len(re.findall(r"[\u0400-\u04FF]", s))
    lat_cnt = len(re.findall(r"[A-Za-z]", s))
    is_ru_like = lang_norm in ("ru", "ua", "uk") or (cyr_cnt > 0 and cyr_cnt >= lat_cnt)

    if is_ru_like:
        for pat, repl in (
            (r"\bOh\b", "О"),
            (r"\boh\b", "о"),
            (r"\bAh\b", "А"),
            (r"\bah\b", "а"),
            (r"\bEh\b", "Э"),
            (r"\beh\b", "э"),
            (r"\bWow\b", "Вау"),
            (r"\bwow\b", "вау"),
        ):
            s = re.sub(pat, repl, s)
        s = re.sub(r"[A-Za-z\u0400-\u04FF]+", lambda m: _normalize_mixed_latin_cyrillic_token(m.group(0)), s)

    return re.sub(r"\s{2,}", " ", s).strip()


def _split_into_sentences(text: str) -> list[str]:
    """
    Split `text` at real sentence boundaries (`[.!?…]+`), preserving terminal punctuation (`!`, `?`, `.`, `!'`)
    while never splitting on leading `...` ellipses or decimal numbers (`3.5`), and merging tiny
    interjections (`О!`, `Oh!`) into the following clause.
    """
    clean = strip_unicode_emojis(text).strip()
    if not clean:
        return []
    raw_parts: list[str] = []
    last_idx = 0
    for m in re.finditer(r"((?<![.\d])(?:[.!?]+|…)[\"'»”)]*)(\s+)(?=[A-ZА-ЯЁІЇЄ¡¿\"«'“(0-9])", clean):
        seg_end = m.end(1)
        cand_seg = clean[last_idx:seg_end].strip()
        # Do not split right after a leading `...` that has zero letters/digits before it
        if re.search(r"[A-Za-z\u0400-\u04FF0-9]", cand_seg):
            raw_parts.append(cand_seg)
            last_idx = m.end(2)
    tail_seg = clean[last_idx:].strip()
    if tail_seg:
        raw_parts.append(tail_seg)

    if len(raw_parts) <= 1:
        return [clean]
    merged: list[str] = []
    carry = ""
    for part in raw_parts:
        cur = f"{carry} {part}".strip() if carry else part
        # Keep tiny interjections like "О!" / "Oh!" / "Так!" attached to the sentence they introduce
        alpha_len = len(re.findall(r"[A-Za-z\u0400-\u04FF0-9]", cur))
        if alpha_len <= 3:
            carry = cur
        else:
            merged.append(cur)
            carry = ""
    if carry:
        if merged:
            merged[-1] = f"{merged[-1]} {carry}".strip()
        else:
            merged.append(carry)
    return merged


def _split_single_sentence_balanced(sentence: str, n_parts: int, *, prefer_punct: str | None = None) -> list[str]:
    """Split a single long sentence into `n_parts` balanced pieces (preferring `—`/`–`/`, ; :` near midpoint, including unspaced English em-dashes)."""
    s = sentence.strip()
    if n_parts <= 1 or not s:
        return [s] * max(1, n_parts)

    if n_parts == 2:
        mid = len(s) / 2.0
        patterns = (
            [r"[\u2014\u2013]+\s*", r"[,;:]+\s+"]
            if prefer_punct == "dash"
            else ([r"[,;:]+\s+", r"[\u2014\u2013]+\s*"] if prefer_punct == "comma" else [r"(?:[\u2014\u2013]+\s*|[,;:]+\s+)"])
        )
        for pat in patterns:
            best_split: tuple[str, str] | None = None
            best_dist = 1e9
            for m in re.finditer(pat, s):
                lhs = s[: m.end()].strip()
                rhs = s[m.end() :].strip()
                if len(lhs) >= 15 and len(rhs) >= 15:
                    dist = abs(len(lhs) - mid)
                    if dist < best_dist:
                        best_dist = dist
                        best_split = (lhs, rhs)
            if best_split is not None and best_dist <= len(s) * 0.34:
                return [best_split[0], best_split[1]]

    words = s.split()
    if len(words) < n_parts:
        return (words + [words[-1] if words else ""] * (n_parts - len(words)))[:n_parts]
    total_chars = sum(len(w) for w in words) + max(0, len(words) - 1)
    parts: list[str] = []
    w_idx = 0
    for p_i in range(n_parts):
        if p_i == n_parts - 1:
            parts.append(" ".join(words[w_idx:]).strip())
            break
        rem_parts = n_parts - p_i
        rem_words = words[w_idx:]
        rem_chars = sum(len(w) for w in rem_words) + max(0, len(rem_words) - 1)
        target_c = rem_chars / rem_parts
        best_k = 1
        best_c_diff = 1e9
        max_k = max(1, len(rem_words) - (rem_parts - 1))
        acc = 0
        for k in range(1, max_k + 1):
            acc += len(rem_words[k - 1]) + (1 if k > 1 else 0)
            diff = abs(acc - target_c)
            if diff < best_c_diff:
                best_c_diff = diff
                best_k = k
        parts.append(" ".join(rem_words[:best_k]).strip())
        w_idx += best_k
    return [p for p in parts if p] or [s]


def _split_chunk_to_max_chars(chunk: str, max_chars: int) -> list[str]:
    # A single sentence up to ~1.68x max_chars (e.g. <= 81 chars at max_chars=48) wraps cleanly onto
    # 2 balanced lines at full 60pt/76pt without shrinking or creating 1-word orphan flash pages!
    single_sent_cap = max(max_chars + 16, int(round(max_chars * 1.68)))
    if len(chunk) <= single_sent_cap:
        return [chunk]
    n_sub = max(2, math.ceil(len(chunk) / max(1, int(round(max_chars * 1.38)))))
    return _split_single_sentence_balanced(chunk, n_sub)


def _normalize_timed_phrases_for_window(
    timed_phrases: list[dict[str, Any]] | None,
    win_start_s: float,
    total_dur_s: float,
) -> list[dict[str, Any]]:
    """
    Normalize `whisper-cli` segment/word dicts (`start_s`/`start`/`offsets.from`) into timeline-global
    `[{"start_s": float, "end_s": float, "text": str}, ...]` sorted monotonically within `[win_start_s, win_end_s]`.
    Automatically detects `0.0`-relative clip/subclip timestamps vs timeline-global timestamps.
    """
    if not timed_phrases:
        return []
    parsed: list[dict[str, Any]] = []
    for raw in timed_phrases:
        if not isinstance(raw, dict):
            continue
        st_val = raw.get("start_s", raw.get("start", raw.get("from_s", raw.get("t0"))))
        ed_val = raw.get("end_s", raw.get("end", raw.get("to_s", raw.get("t1"))))
        if st_val is None and isinstance(raw.get("offsets"), dict):
            off = raw["offsets"]
            if off.get("from") is not None:
                st_val = float(off["from"]) / 1000.0
            if off.get("to") is not None:
                ed_val = float(off["to"]) / 1000.0
        if st_val is None:
            continue
        try:
            st_f = float(st_val)
            ed_f = float(ed_val) if ed_val is not None else st_f
        except (TypeError, ValueError):
            continue
        parsed.append({
            "start_s": st_f,
            "end_s": max(st_f, ed_f),
            "text": strip_unicode_emojis(str(raw.get("text") or "")),
        })

    if len(parsed) < 2:
        return []

    parsed.sort(key=lambda x: x["start_s"])
    min_st = parsed[0]["start_s"]
    max_st = parsed[-1]["start_s"]
    if win_start_s > 0.5 and min_st < (win_start_s - 0.35) and max_st <= (total_dur_s + 0.5):
        for item in parsed:
            item["start_s"] = win_start_s + item["start_s"]
            item["end_s"] = win_start_s + item["end_s"]

    win_end_s = win_start_s + total_dur_s
    in_bounds = [
        p for p in parsed
        if (win_start_s - 0.6) <= p["start_s"] <= (win_end_s + 0.2)
    ]
    return in_bounds if len(in_bounds) >= 2 else []


def _split_text_into_n_aligned_parts(text: str, n_parts: int) -> list[str]:
    """Split `text` into `n_parts` balanced sentence/clause/word segments aligned to paginated card count."""
    clean = strip_unicode_emojis(text)
    if n_parts <= 1 or not clean:
        return [clean] * max(1, n_parts)

    # 1. Always prefer true sentence boundaries (`[.!?…]+`) BEFORE intra-sentence em-dashes/commas!
    sents = _split_into_sentences(clean)
    if len(sents) == n_parts:
        return sents
    if len(sents) > n_parts:
        tot_len = max(1, sum(len(c) for c in sents))
        out: list[str] = []
        cur: list[str] = []
        cur_len = 0
        for idx_c, cl in enumerate(sents):
            rem_clauses = len(sents) - idx_c
            rem_parts = n_parts - len(out)
            target_part_len = tot_len / n_parts
            if cur and (rem_clauses <= rem_parts - 1 or (cur_len + len(cl) > target_part_len * 1.25 and rem_parts > 1)):
                out.append(" ".join(cur))
                cur = [cl]
                cur_len = len(cl)
            else:
                cur.append(cl)
                cur_len += len(cl)
        if cur:
            if len(out) < n_parts:
                out.append(" ".join(cur))
            else:
                out[-1] = f"{out[-1]} {' '.join(cur)}".strip()
        if len(out) == n_parts:
            return out
    elif 1 < len(sents) < n_parts:
        # Sub-split ONLY the longest sentence(s) so sentence boundaries stay locked across languages!
        pieces = [[s] for s in sents]
        while sum(len(p) for p in pieces) < n_parts:
            longest_idx = max(range(len(pieces)), key=lambda i: max(len(x) for x in pieces[i]))
            cur_list = pieces[longest_idx]
            base_sent = " ".join(cur_list)
            pieces[longest_idx] = _split_single_sentence_balanced(base_sent, len(cur_list) + 1)
        flat = [x for grp in pieces for x in grp if x]
        if len(flat) == n_parts:
            return flat

    return _split_single_sentence_balanced(clean, n_parts)


def paginate_speech_segments(
    text: str,
    start_s: float,
    total_dur_s: float,
    max_chars_per_page: int = DEFAULT_SPEECH_MAX_CHARS_PER_PAGE,
    timed_phrases: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """
    Split continuous multi-sentence on-camera speech (> max_chars_per_page) into
    sequential card pages summing to `total_dur_s`.
    When `timed_phrases` (from `whisper-cli` segment/word timestamps) are provided, snaps
    Card k -> Card k+1 transitions (`start_s`, `dur_s`) to the actual acoustic onset of the
    next phrase—holding the active card steady across natural breathing pauses with zero blank
    visual gap—falling back to word-count proportional timing strictly when timestamps are unavailable.
    """
    clean = strip_unicode_emojis(text)
    win_start = round(float(start_s), 2)
    win_dur = round(float(total_dur_s), 2)
    if not clean or len(clean) <= max_chars_per_page:
        return [{"text": clean, "start_s": win_start, "dur_s": win_dur}]

    raw_sentences = _split_into_sentences(clean)
    atomic_chunks: list[str] = []
    for sent in raw_sentences:
        atomic_chunks.extend(_split_chunk_to_max_chars(sent, max_chars_per_page))

    pages_text: list[str] = []
    cur = ""
    for ch in atomic_chunks:
        cand = f"{cur} {ch}".strip() if cur else ch
        if len(cand) <= max_chars_per_page:
            cur = cand
        else:
            if cur:
                pages_text.append(cur)
            cur = ch
    if cur:
        pages_text.append(cur)

    if len(pages_text) <= 1:
        pages_text = _split_chunk_to_max_chars(clean, max_chars_per_page)

    n_pages = len(pages_text)
    word_counts = [max(1, len(p.split())) for p in pages_text]
    total_words = sum(word_counts)

    norm_phrases = _normalize_timed_phrases_for_window(timed_phrases, float(start_s), float(total_dur_s))
    if n_pages >= 2 and len(norm_phrases) >= n_pages:
        m_phr = len(norm_phrases)
        phr_wcs = [max(1, len(p["text"].split())) if p["text"] else 1 for p in norm_phrases]
        tot_phr_words = sum(phr_wcs)
        phr_cum_frac = [sum(phr_wcs[:j]) / tot_phr_words for j in range(m_phr + 1)]
        phr_first_tok = [
            (re.findall(r"[\w]+", p["text"].lower()) or [""])[0]
            for p in norm_phrases
        ]

        chosen_indices: list[int] = [0]
        prev_j = 0
        for k in range(1, n_pages):
            target_frac = sum(word_counts[:k]) / total_words
            min_j = prev_j + 1
            max_j = m_phr - (n_pages - k)
            if min_j > max_j:
                chosen_indices = []
                break
            if m_phr == n_pages:
                best_j = k
            else:
                page_open_tok = (re.findall(r"[\w]+", pages_text[k].lower()) or [""])[0]
                tok_candidates = [
                    j for j in range(min_j, max_j + 1)
                    if page_open_tok and len(page_open_tok) >= 3 and phr_first_tok[j] == page_open_tok
                ]
                pool = tok_candidates if tok_candidates else list(range(min_j, max_j + 1))
                best_j = min(pool, key=lambda j: abs(phr_cum_frac[j] - target_frac))
            chosen_indices.append(best_j)
            prev_j = best_j

        if len(chosen_indices) == n_pages:
            win_end = round(float(start_s) + float(total_dur_s), 2)
            boundaries: list[float] = [win_start]
            valid_snap = True
            for k in range(1, n_pages):
                onset_s = round(float(norm_phrases[chosen_indices[k]]["start_s"]), 2)
                min_allowed = round(boundaries[-1] + 0.30, 2)
                max_allowed = round(win_end - 0.30 * (n_pages - k), 2)
                if min_allowed > max_allowed:
                    valid_snap = False
                    break
                snapped = min(max_allowed, max(min_allowed, onset_s))
                boundaries.append(snapped)
            boundaries.append(win_end)
            if valid_snap:
                snapped_pages: list[dict[str, Any]] = []
                for idx in range(n_pages):
                    p_st = boundaries[idx]
                    p_dur = round(boundaries[idx + 1] - p_st, 2)
                    snapped_pages.append({
                        "text": pages_text[idx],
                        "start_s": p_st,
                        "dur_s": p_dur,
                    })
                return snapped_pages

    pages: list[dict[str, Any]] = []
    cur_start = win_start
    allocated = 0.0
    for idx, (ptxt, wc) in enumerate(zip(pages_text, word_counts)):
        if idx == n_pages - 1:
            dur = max(0.2, round(float(total_dur_s) - allocated, 2))
        else:
            dur = max(0.4, round(float(total_dur_s) * (wc / total_words), 2))
            allocated = round(allocated + dur, 2)
        pages.append({
            "text": ptxt,
            "start_s": cur_start,
            "dur_s": dur,
        })
        cur_start = round(cur_start + dur, 2)

    return pages


# ---------------------------------------------------------------------------
# Reusable AGVS Vintage Field Card Helper
# ---------------------------------------------------------------------------
def draw_vintage_card(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    accent_side: str = "left",
    radius: int = 18,
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    accent_width: int | None = None,
    bg_alpha: int | None = None,
) -> None:
    """Render the unified Warm Vintage Parchment card with soft drop shadow, neatline, and accent bar."""
    x0, y0, x1, y1 = box
    cw = max(10, x1 - x0)
    ch = max(10, y1 - y0)

    eff_bg_alpha = COLOR_PARCHMENT_FILL[3] if bg_alpha is None else max(40, min(255, int(bg_alpha)))
    is_translucent = eff_bg_alpha < 210
    shadow_alpha = 97 if not is_translucent else max(18, int(round(97 * (eff_bg_alpha / 242.0) * 0.65)))
    fill_col = (COLOR_PARCHMENT_FILL[0], COLOR_PARCHMENT_FILL[1], COLOR_PARCHMENT_FILL[2], eff_bg_alpha)
    border_col = (
        COLOR_BORDER_UMBER
        if not is_translucent
        else (COLOR_BORDER_UMBER[0], COLOR_BORDER_UMBER[1], COLOR_BORDER_UMBER[2], min(255, max(80, int(round(eff_bg_alpha * 1.15)))))
    )
    neatline_col = (
        COLOR_NEATLINE
        if not is_translucent
        else (COLOR_NEATLINE[0], COLOR_NEATLINE[1], COLOR_NEATLINE[2], min(255, max(64, int(round(eff_bg_alpha * 0.90)))))
    )
    eff_accent = (
        accent_color
        if not is_translucent
        else (accent_color[0], accent_color[1], accent_color[2], min(255, max(155, int(round(eff_bg_alpha * 1.55)))))
    )

    sc = min(canvas.width / 3840.0, canvas.height / 2160.0)
    pad = max(12, int(round(48 * sc)))
    blur_r = max(3, int(round(14 * sc)))
    off_x = max(1, int(round(6 * sc)))
    off_y = max(2, int(round(10 * sc)))
    s_img = Image.new("RGBA", (cw + pad * 2, ch + pad * 2), (0, 0, 0, 0))
    s_draw = ImageDraw.Draw(s_img)
    s_draw.rounded_rectangle([pad, pad, pad + cw, pad + ch], radius=radius, fill=(25, 20, 16, shadow_alpha))
    s_blur = s_img.filter(ImageFilter.GaussianBlur(blur_r))
    canvas.alpha_composite(s_blur, (x0 - pad + off_x, y0 - pad + off_y))

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=fill_col, outline=border_col, width=3)
    draw.rounded_rectangle([x0 + 8, y0 + 8, x1 - 8, y1 - 8], radius=max(4, radius - 6), outline=neatline_col, width=1)

    if accent_side == "left":
        aw = accent_width if accent_width is not None else 20
        draw.rounded_rectangle([x0 + 18, y0 + 16, x0 + 18 + aw, y1 - 16], radius=5, fill=eff_accent)
    elif accent_side == "top":
        aw = accent_width if accent_width is not None else 16
        draw.rounded_rectangle([x0 + 24, y0 + 12, x1 - 24, y0 + 12 + aw], radius=5, fill=eff_accent)


# ---------------------------------------------------------------------------
# Shaded Topographic Relief Fallback & Local Tile-Cache Basemap Helpers
# ---------------------------------------------------------------------------
def _mercator_tile_xy(lat: float, lon: float, z: int) -> tuple[int, int]:
    lat_c = max(-85.0511, min(85.0511, float(lat)))
    lat_rad = math.radians(lat_c)
    n = 2.0 ** z
    xtile = int((float(lon) + 180.0) / 360.0 * n)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    max_idx = max(0, int(n) - 1)
    return max(0, min(max_idx, xtile)), max(0, min(max_idx, ytile))


def _mercator_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    lat_c = max(-85.0511, min(85.0511, float(lat)))
    lat_rad = math.radians(lat_c)
    n = 2.0 ** z
    x = (float(lon) + 180.0) / 360.0 * n * 256.0
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n * 256.0
    return x, y


def render_shaded_topo_relief_fallback(
    map_w: int,
    map_h: int,
    *,
    min_lat: float = 33.75,
    max_lat: float = 33.86,
    min_lon: float = -116.56,
    max_lon: float = -116.46,
    elev_samples: list[tuple[float, float, float]] | None = None,
) -> Image.Image:
    """
    Render a warm vintage shaded-relief topographic basemap (315-deg NW cartographic hillshade +
    hypsometric tint + major/minor elevation contour lines) when live/cached Esri tiles are unavailable.
    Never renders flat blank beige!
    """
    gw = max(48, min(84, map_w // 12))
    gh = max(36, min(68, map_h // 12))
    phase_a = (float(min_lat) * 37.3 + float(min_lon) * 19.7) % (2.0 * math.pi)
    phase_b = (float(max_lat) * 23.1 - float(max_lon) * 41.9) % (2.0 * math.pi)

    sampled_anchors: list[tuple[float, float, float]] = []
    if elev_samples:
        step = max(1, len(elev_samples) // 18)
        eles = [float(p[2]) for p in elev_samples[::step]]
        e_min = min(eles) if eles else 0.0
        e_span = max(10.0, (max(eles) - e_min) if eles else 100.0)
        lat_sp = max(1e-5, max_lat - min_lat)
        lon_sp = max(1e-5, max_lon - min_lon)
        for la, lo, el in elev_samples[::step]:
            ux = (float(lo) - min_lon) / lon_sp
            uy = (max_lat - float(la)) / lat_sp
            sampled_anchors.append((ux, uy, (float(el) - e_min) / e_span))

    dem: list[list[float]] = []
    for iy in range(gh):
        v = iy / max(1.0, gh - 1.0)
        row: list[float] = []
        for ix in range(gw):
            u = ix / max(1.0, gw - 1.0)
            # Multi-octave ridge & foothill relief field
            h_val = (
                0.42 * math.sin(3.4 * u + 2.6 * v + phase_a)
                + 0.28 * math.cos(5.8 * u - 4.3 * v + phase_b)
                + 0.17 * math.sin(9.6 * u + 7.4 * v + 0.7 * phase_a)
                + 0.13 * math.cos(13.5 * v - 6.2 * u + 1.3 * phase_b)
            )
            # Smooth foothills slope bias + optional GPX elevation anchor influence
            h_val += 0.35 * (1.0 - 0.65 * u - 0.35 * v)
            if sampled_anchors:
                w_sum = 0.0
                e_acc = 0.0
                for ax, ay, ae in sampled_anchors[:12]:
                    d2 = (u - ax) ** 2 + (v - ay) ** 2 + 0.035
                    wt = 1.0 / d2
                    w_sum += wt
                    e_acc += wt * ae
                h_val = 0.68 * h_val + 0.55 * (e_acc / max(1e-6, w_sum))
            row.append(h_val)
        dem.append(row)

    d_min = min(min(r) for r in dem)
    d_max = max(max(r) for r in dem)
    d_span = max(1e-5, d_max - d_min)
    for iy in range(gh):
        for ix in range(gw):
            dem[iy][ix] = (dem[iy][ix] - d_min) / d_span

    # NW 315-deg azimuth hillshade + warm hypsometric tint
    lx, ly, lz = -0.58, -0.58, 0.57
    low_rgb = Image.new("RGB", (gw, gh))
    pix = low_rgb.load()
    for iy in range(gh):
        ym = max(0, iy - 1)
        yp = min(gh - 1, iy + 1)
        for ix in range(gw):
            xm = max(0, ix - 1)
            xp = min(gw - 1, ix + 1)
            dzdx = (dem[iy][xp] - dem[iy][xm]) * 2.6
            dzdy = (dem[yp][ix] - dem[ym][ix]) * 2.6
            nx, ny, nz = -dzdx, -dzdy, 1.0
            n_len = math.sqrt(nx * nx + ny * ny + nz * nz)
            shade = max(0.0, min(1.0, (nx * lx + ny * ly + nz * lz) / n_len))
            elev = dem[iy][ix]
            # Blend valley sage-parchment -> sunlit warm cream -> shaded sepia ridge
            base_r = 224.0 + 18.0 * elev
            base_g = 221.0 + 11.0 * elev
            base_b = 203.0 + 6.0 * elev
            lit = (shade - 0.54) * 58.0
            r_c = int(max(178, min(250, round(base_r + lit))))
            g_c = int(max(168, min(245, round(base_g + lit * 0.94))))
            b_c = int(max(146, min(230, round(base_b + lit * 0.84))))
            pix[ix, iy] = (r_c, g_c, b_c)

    relief = low_rgb.resize((map_w, map_h), resample=Image.Resampling.BICUBIC).convert("RGBA")
    overlay = Image.new("RGBA", (map_w, map_h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    # Crisp elevation contour isolines across 7 topographic bands
    sx = map_w / max(1.0, gw - 1.0)
    sy = map_h / max(1.0, gh - 1.0)
    levels = [0.16, 0.28, 0.40, 0.52, 0.64, 0.76, 0.88]
    for l_idx, lvl in enumerate(levels):
        is_major = (l_idx % 2 == 1)
        c_col = (146, 128, 104, 145) if is_major else (168, 152, 130, 95)
        c_w = 2 if is_major else 1
        for iy in range(gh - 1):
            for ix in range(gw - 1):
                z00 = dem[iy][ix] - lvl
                z10 = dem[iy][ix + 1] - lvl
                z01 = dem[iy + 1][ix] - lvl
                z11 = dem[iy + 1][ix + 1] - lvl
                pts_cell: list[tuple[float, float]] = []
                if (z00 >= 0) != (z10 >= 0):
                    t = z00 / (z00 - z10)
                    pts_cell.append(((ix + t) * sx, iy * sy))
                if (z10 >= 0) != (z11 >= 0):
                    t = z10 / (z10 - z11)
                    pts_cell.append(((ix + 1) * sx, (iy + t) * sy))
                if (z01 >= 0) != (z11 >= 0):
                    t = z01 / (z01 - z11)
                    pts_cell.append(((ix + t) * sx, (iy + 1) * sy))
                if (z00 >= 0) != (z01 >= 0):
                    t = z00 / (z00 - z01)
                    pts_cell.append((ix * sx, (iy + t) * sy))
                if len(pts_cell) >= 2:
                    od.line([pts_cell[0], pts_cell[1]], fill=c_col, width=c_w)

    # Subtle cartographic graticule
    for frac in (0.25, 0.50, 0.75):
        gx = int(round(map_w * frac))
        gy = int(round(map_h * frac))
        od.line([(gx, 8), (gx, map_h - 8)], fill=(158, 145, 126, 58), width=1)
        od.line([(8, gy), (map_w - 8, gy)], fill=(158, 145, 126, 58), width=1)

    return Image.alpha_composite(relief, overlay)


# ---------------------------------------------------------------------------
# Corner Map Widget (Imperial EN & Metric RU/UA)
# ---------------------------------------------------------------------------
def render_corner_map_widget(
    gpx_points: list[dict],
    target_idx: int,
    scene_label: str,
    out_png: Path,
    canvas_size: tuple[int, int] = (3840, 2160),
    lang: str = "en",
    return_header_text: bool = False,
    *,
    cache_dir: Path | None = None,
    allow_network_fetch: bool = False,
    return_layout_meta: bool = False,
) -> Path | str | dict[str, Any]:
    """Render a 4K transparent overlay PNG with a Warm Vintage Parchment GPX Route Map card + shaded topo relief."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    card_w, card_h = 760, 560
    x0 = w - card_w - 96
    y0 = 96
    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="left", radius=22, accent_color=COLOR_CRIMSON)
    draw = ImageDraw.Draw(img)

    pt = gpx_points[min(max(target_idx, 0), len(gpx_points) - 1)]
    raw_scene = strip_unicode_emojis(scene_label)

    lang_norm = (lang or "en").lower()
    if lang_norm in ("ru", "ua", "uk"):
        dist_km = float(pt.get("dist_km", float(pt.get("dist_mi", 0.0)) * 1.609344))
        last_pt = gpx_points[-1] if gpx_points else {}
        tot_km = float(last_pt.get("dist_km", float(last_pt.get("dist_mi", 0.0)) * 1.609344))
        ele_m = int(pt.get("ele_m", round(float(pt.get("ele", float(pt.get("ele_ft", 0)) * 0.3048)))))
        hdr_text = f"КМ {dist_km:.1f} / {tot_km:.1f} КМ  ·  {ele_m} М"
    else:
        tot_mi = float(gpx_points[-1]["dist_mi"]) if gpx_points else 0.0
        hdr_text = f"MILE {pt['dist_mi']:.1f} / {tot_mi:.1f} MI  ·  {pt['ele_ft']} FT"

    font_hdr = load_apple_font("card_title", 32, text=hdr_text)
    max_sub_w = card_w - 84
    sub_sz = 26
    font_sub = load_apple_font("card_subtitle", sub_sz, text=raw_scene)
    while sub_sz > 21 and (draw.textbbox((0, 0), raw_scene, font=font_sub)[2] - draw.textbbox((0, 0), raw_scene, font=font_sub)[0]) > max_sub_w:
        sub_sz -= 1
        font_sub = load_apple_font("card_subtitle", sub_sz, text=raw_scene)
    clean_scene = raw_scene
    if (draw.textbbox((0, 0), clean_scene, font=font_sub)[2] - draw.textbbox((0, 0), clean_scene, font=font_sub)[0]) > max_sub_w:
        words = clean_scene.split()
        while len(words) > 1:
            words.pop()
            cand = " ".join(words).rstrip("·•-,:") + "…"
            if (draw.textbbox((0, 0), cand, font=font_sub)[2] - draw.textbbox((0, 0), cand, font=font_sub)[0]) <= max_sub_w:
                clean_scene = cand
                break

    draw.text((x0 + 48, y0 + 22), hdr_text, font=font_hdr, fill=COLOR_CRIMSON)
    draw.text((x0 + 48, y0 + 64), clean_scene, font=font_sub, fill=COLOR_UMBER_INK)
    draw.line([(x0 + 42, y0 + 106), (x1 - 32, y0 + 106)], fill=COLOR_NEATLINE, width=2)

    # Inner map viewport box inside the card
    vp_x0, vp_y0 = x0 + 48, y0 + 118
    vp_x1, vp_y1 = x1 - 28, y1 - 24
    vp_w = vp_x1 - vp_x0
    vp_h = vp_y1 - vp_y0
    pin_inset_px = 52  # Guarantees start & target pins + 24px halo never clip near map frame edges!

    lats = [float(p["lat"]) for p in gpx_points]
    lons = [float(p["lon"]) for p in gpx_points]
    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)
    lat_span = max(max_lat - min_lat, 0.008)
    lon_span = max(max_lon - min_lon, 0.008)

    # Generous geographic padding matching pin_inset_px inside vp_w x vp_h
    pad_frac_x = max(0.28, (pin_inset_px + 12) / max(1.0, vp_w - 2.0 * pin_inset_px))
    pad_frac_y = max(0.28, (pin_inset_px + 12) / max(1.0, vp_h - 2.0 * pin_inset_px))
    b_min_lat = min_lat - pad_frac_y * lat_span
    b_max_lat = max_lat + pad_frac_y * lat_span
    b_min_lon = min_lon - pad_frac_x * lon_span
    b_max_lon = max_lon + pad_frac_x * lon_span

    max_span = max(lat_span, lon_span)
    if max_span <= 0.03:
        zoom = 14
    elif max_span <= 0.10:
        zoom = 13
    elif max_span <= 0.28:
        zoom = 12
    elif max_span <= 0.55:
        zoom = 11
    else:
        zoom = 10

    eff_cache = cache_dir if cache_dir is not None else get_map_tile_cache_dir()
    tx0, ty0 = _mercator_tile_xy(b_max_lat, b_min_lon, zoom)
    tx1, ty1 = _mercator_tile_xy(b_min_lat, b_max_lon, zoom)
    tx0, ty0 = max(0, tx0 - 1), max(0, ty0 - 1)
    max_t = (1 << zoom) - 1
    tx1, ty1 = min(max_t, tx1 + 1), min(max_t, ty1 + 1)

    cols = tx1 - tx0 + 1
    rows = ty1 - ty0 + 1
    tile_count = 0
    total_needed = max(1, cols * rows)
    stitched = Image.new("RGBA", (cols * 256, rows * 256), (239, 230, 213, 255))

    if (cols * rows) <= 48:
        for ix, tx in enumerate(range(tx0, tx1 + 1)):
            for iy, ty in enumerate(range(ty0, ty1 + 1)):
                tf = eff_cache / f"esri_topo_{zoom}_{tx}_{ty}.jpg"
                if not tf.exists() and allow_network_fetch:
                    eff_cache.mkdir(parents=True, exist_ok=True)
                    url = f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{zoom}/{ty}/{tx}"
                    req = urllib.request.Request(url, headers={"User-Agent": "AntigravityVideoStudio/3.2"})
                    try:
                        with urllib.request.urlopen(req, timeout=3) as resp:
                            tf.write_bytes(resp.read())
                    except Exception:
                        pass
                if tf.exists():
                    try:
                        with Image.open(tf) as tim:
                            stitched.paste(tim.convert("RGBA"), (ix * 256, iy * 256))
                        tile_count += 1
                    except Exception:
                        pass

    def _to_stitch(la: float, lo: float) -> tuple[float, float]:
        px, py = _mercator_px(la, lo, zoom)
        return px - tx0 * 256.0, py - ty0 * 256.0

    cx0, cy0 = _to_stitch(b_max_lat, b_min_lon)
    cx1, cy1 = _to_stitch(b_min_lat, b_max_lon)
    cw_m = max(1.0, cx1 - cx0)
    ch_m = max(1.0, cy1 - cy0)
    target_aspect = vp_w / max(1.0, float(vp_h))
    cur_aspect = cw_m / ch_m
    if cur_aspect > target_aspect:
        new_ch = cw_m / target_aspect
        diff = new_ch - ch_m
        cy0 -= diff / 2.0
        cy1 += diff / 2.0
    else:
        new_cw = ch_m * target_aspect
        diff = new_cw - cw_m
        cx0 -= diff / 2.0
        cx1 += diff / 2.0
    cw_m = max(1.0, cx1 - cx0)
    ch_m = max(1.0, cy1 - cy0)

    used_cached_tiles = tile_count >= max(1, total_needed // 2) and cx0 >= 0 and cy0 >= 0 and cx1 <= stitched.width and cy1 <= stitched.height
    if used_cached_tiles:
        cropped = stitched.crop((int(cx0), int(cy0), int(cx1), int(cy1))).resize((vp_w, vp_h), resample=Image.Resampling.BICUBIC)
        tint = Image.new("RGB", (vp_w, vp_h), (244, 236, 222))
        basemap_vp = ImageChops.multiply(cropped.convert("RGB"), tint).convert("RGBA")
    else:
        elev_samples = [
            (float(p["lat"]), float(p["lon"]), float(p.get("ele", float(p.get("ele_ft", 0)) * 0.3048)))
            for p in gpx_points
        ]
        basemap_vp = render_shaded_topo_relief_fallback(
            vp_w,
            vp_h,
            min_lat=b_min_lat,
            max_lat=b_max_lat,
            min_lon=b_min_lon,
            max_lon=b_max_lon,
            elev_samples=elev_samples,
        )

    vp_mask = Image.new("L", (vp_w, vp_h), 0)
    ImageDraw.Draw(vp_mask).rounded_rectangle([0, 0, vp_w - 1, vp_h - 1], radius=12, fill=255)
    img.paste(basemap_vp, (vp_x0, vp_y0), vp_mask)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([vp_x0, vp_y0, vp_x1 - 1, vp_y1 - 1], radius=12, outline=(168, 152, 132, 210), width=2)

    def _raw_vp_xy(lat: float, lon: float) -> tuple[float, float]:
        spx, spy = _to_stitch(lat, lon)
        return vp_x0 + (spx - cx0) / cw_m * vp_w, vp_y0 + (spy - cy0) / ch_m * vp_h

    raw_all_xy = [_raw_vp_xy(float(p["lat"]), float(p["lon"])) for p in gpx_points]
    # Enforce hard inset pin padding inside [vp_x0 + pin_inset_px .. vp_x1 - pin_inset_px]
    min_rx = min(p[0] for p in raw_all_xy)
    max_rx = max(p[0] for p in raw_all_xy)
    min_ry = min(p[1] for p in raw_all_xy)
    max_ry = max(p[1] for p in raw_all_xy)
    avail_w = max(40.0, vp_w - 2.0 * pin_inset_px)
    avail_h = max(40.0, vp_h - 2.0 * pin_inset_px)
    span_rx = max(1e-3, max_rx - min_rx)
    span_ry = max(1e-3, max_ry - min_ry)
    fit_k = min(1.0, avail_w / span_rx, avail_h / span_ry)
    mid_rx = 0.5 * (min_rx + max_rx)
    mid_ry = 0.5 * (min_ry + max_ry)
    vp_cx = vp_x0 + vp_w / 2.0
    vp_cy = vp_y0 + vp_h / 2.0

    # Shift center if needed so even fit_k==1.0 stays strictly within [vp_x0 + pin_inset_px, vp_x1 - pin_inset_px]
    new_min_x = (min_rx - mid_rx) * fit_k + ( mid_rx if fit_k == 1.0 else vp_cx )
    new_max_x = (max_rx - mid_rx) * fit_k + ( mid_rx if fit_k == 1.0 else vp_cx )
    new_min_y = (min_ry - mid_ry) * fit_k + ( mid_ry if fit_k == 1.0 else vp_cy )
    new_max_y = (max_ry - mid_ry) * fit_k + ( mid_ry if fit_k == 1.0 else vp_cy )
    dx_shift = 0.0
    dy_shift = 0.0
    if new_min_x < vp_x0 + pin_inset_px:
        dx_shift = (vp_x0 + pin_inset_px) - new_min_x
    elif new_max_x > vp_x1 - pin_inset_px:
        dx_shift = (vp_x1 - pin_inset_px) - new_max_x
    if new_min_y < vp_y0 + pin_inset_px:
        dy_shift = (vp_y0 + pin_inset_px) - new_min_y
    elif new_max_y > vp_y1 - pin_inset_px:
        dy_shift = (vp_y1 - pin_inset_px) - new_max_y
    anchor_x = (mid_rx if fit_k == 1.0 else vp_cx) + dx_shift
    anchor_y = (mid_ry if fit_k == 1.0 else vp_cy) + dy_shift

    def to_xy(lat: float, lon: float) -> tuple[float, float]:
        rx, ry = _raw_vp_xy(lat, lon)
        return (rx - mid_rx) * fit_k + anchor_x, (ry - mid_ry) * fit_k + anchor_y

    stride_full = max(1, min(3, len(gpx_points) // 120 or 1))
    full_xy = [to_xy(float(p["lat"]), float(p["lon"])) for p in gpx_points[::stride_full]]
    if len(full_xy) >= 2:
        draw.line(full_xy, fill=(252, 249, 242, 220), width=10, joint="curve")
        draw.line(full_xy, fill=(138, 124, 108, 195), width=6, joint="curve")

    done_slice = gpx_points[: max(min(target_idx + 1, len(gpx_points)), 2)]
    stride_done = max(1, min(2, len(done_slice) // 120 or 1))
    done_xy = [to_xy(float(p["lat"]), float(p["lon"])) for p in done_slice[::stride_done]]
    if done_xy and len(done_slice) >= 2:
        last_done = to_xy(float(done_slice[-1]["lat"]), float(done_slice[-1]["lon"]))
        if done_xy[-1] != last_done:
            done_xy.append(last_done)
    if len(done_xy) >= 2:
        draw.line(done_xy, fill=(252, 249, 242, 235), width=12, joint="curve")
        draw.line(done_xy, fill=COLOR_CRIMSON, width=8, joint="curve")

    sx, sy = to_xy(float(gpx_points[0]["lat"]), float(gpx_points[0]["lon"]))
    draw.ellipse([sx - 10, sy - 10, sx + 10, sy + 10], fill=COLOR_FOREST_GREEN, outline=(252, 249, 242, 255), width=3)

    cx, cy = to_xy(float(pt["lat"]), float(pt["lon"]))
    draw.ellipse([cx - 24, cy - 24, cx + 24, cy + 24], fill=(184, 58, 42, 82))
    draw.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], fill=COLOR_CRIMSON, outline=(252, 249, 242, 255), width=3)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    if return_layout_meta:
        return {
            "out_png": out_png,
            "header_text": hdr_text,
            "scene_text": clean_scene,
            "card_box": (x0, y0, x1, y1),
            "viewport_box": (vp_x0, vp_y0, vp_x1, vp_y1),
            "start_xy": (sx, sy),
            "target_xy": (cx, cy),
            "pin_inset_px": pin_inset_px,
            "used_cached_tiles": used_cached_tiles,
        }
    if return_header_text:
        return hdr_text
    return out_png


def render_split_screen_labels_png(
    out_png: Path | None,
    left_label: str = DEFAULT_SPLIT_LEFT_LABEL,
    right_label: str = DEFAULT_SPLIT_RIGHT_LABEL,
    *,
    canvas_size: tuple[int, int] = (3840, 2160),
    divider_x: int | None = None,
    y_offset: int = 376,
    accent_left: str = "crimson",
    accent_right: str = "green",
    return_layout_meta: bool = False,
) -> Path | Image.Image | dict[str, Any]:
    """
    Render a deterministic 4K RGBA overlay PNG stamping crisp, high-contrast per-panel corner labels
    (e.g. `HB · LOCKED` vs `WIDE · LEAN`) onto Left and Right split-screen panels.
    Default `y_offset=376` sits cleanly in the upper sky band below `top_left` V2 badges (`y=96..346`)
    and well above centered `V3` speech cards (`y>=1580`).
    """
    w, h = canvas_size
    scale = w / 3840.0
    sy = h / 2160.0
    eff_div_x = int(divider_x if divider_x is not None else (w // 2))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    def _resolve_acc(name: str) -> tuple[int, int, int, int]:
        n = (name or "crimson").strip().lower()
        if "green" in n or "forest" in n:
            return COLOR_FOREST_GREEN
        if "amber" in n or "gold" in n:
            return COLOR_AMBER
        return COLOR_CRIMSON

    clean_left = strip_unicode_emojis(left_label).upper().strip() or DEFAULT_SPLIT_LEFT_LABEL
    clean_right = strip_unicode_emojis(right_label).upper().strip() or DEFAULT_SPLIT_RIGHT_LABEL
    font_sz = max(22, int(round(44 * scale)))

    dummy = ImageDraw.Draw(Image.new("RGBA", (32, 32)))
    boxes: dict[str, tuple[int, int, int, int]] = {}

    panel_specs = [
        ("left", clean_left, int(round(96 * scale)), _resolve_acc(accent_left), max(200, eff_div_x - int(round(140 * scale)))),
        ("right", clean_right, eff_div_x + int(round(76 * scale)), _resolve_acc(accent_right), max(200, w - eff_div_x - int(round(140 * scale)))),
    ]
    eff_y0 = max(int(round(24 * sy)), int(round(y_offset * sy)))

    for side_key, lbl, px0, acc_col, max_pw in panel_specs:
        cur_sz = font_sz
        f_lbl = load_apple_font("card_title", cur_sz, text=lbl)
        tb = dummy.textbbox((0, 0), lbl, font=f_lbl)
        pad_left = int(round(62 * scale))
        pad_right = int(round(36 * scale))
        while cur_sz > 24 and (tb[2] - tb[0] + pad_left + pad_right) > max_pw:
            cur_sz -= 2
            f_lbl = load_apple_font("card_title", cur_sz, text=lbl)
            tb = dummy.textbbox((0, 0), lbl, font=f_lbl)
        tw = tb[2] - tb[0]
        th = tb[3] - tb[1]
        pill_w = tw + pad_left + pad_right
        pill_h = max(int(round(88 * sy)), th + int(round(36 * sy)))
        box = (px0, eff_y0, px0 + pill_w, eff_y0 + pill_h)
        draw_vintage_card(
            img,
            box,
            accent_side="left",
            radius=max(10, int(round(16 * scale))),
            accent_color=acc_col,
            accent_width=max(10, int(round(16 * scale))),
            bg_alpha=240,
        )
        draw = ImageDraw.Draw(img)
        tx = px0 + pad_left
        ty = eff_y0 + (pill_h - th) // 2 - tb[1]
        draw.text((tx, ty), lbl, font=f_lbl, fill=COLOR_ESPRESSO_INK)
        boxes[side_key] = box

    if out_png is not None:
        out_png = Path(out_png)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_png, "PNG", compress_level=1)
    if return_layout_meta:
        return {
            "out_png": out_png,
            "left_label": clean_left,
            "right_label": clean_right,
            "left_box": boxes["left"],
            "right_box": boxes["right"],
            "divider_x": eff_div_x,
        }
    return out_png if out_png is not None else img


# ---------------------------------------------------------------------------
# Telemetry HUD Widget
# ---------------------------------------------------------------------------
_HUD_POS_SUFFIXES: dict[str, str] = {
    "top_left": "",
    "bottom_right": "_br",
    "bottom_left": "_bl",
    "top_right": "_tr",
}


def _hud_box_for_position(
    position: str,
    hud_w: int,
    hud_h: int,
    canvas_size: tuple[int, int] = (3840, 2160),
    margin: int = 88,
) -> tuple[int, int, int, int]:
    w, h = canvas_size
    pos_norm = (position or "top_left").strip().lower()
    if pos_norm == "bottom_right":
        x0, y0 = w - hud_w - margin, h - hud_h - margin
    elif pos_norm == "bottom_left":
        x0, y0 = margin, h - hud_h - margin
    elif pos_norm == "top_right":
        x0, y0 = w - hud_w - margin, margin
    else:
        x0, y0 = margin, margin
    return (x0, y0, x0 + hud_w, y0 + hud_h)


def render_telemetry_hud_widget(
    pt: dict,
    out_png: Path,
    highlight_reason: str = "",
    canvas_size: tuple[int, int] = (3840, 2160),
    units: str = "imperial",
    lang: str = "en",
    position: str = "top_left",
    opacity: float = DEFAULT_HUD_OPACITY,
) -> Path:
    """Render a 4K transparent overlay PNG with a half-transparent Warm Vintage Parchment Telemetry HUD."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    hud_w, hud_h = 1320, 224
    x0, y0, x1, y1 = _hud_box_for_position(position, hud_w, hud_h, canvas_size=canvas_size, margin=88)
    bg_alpha = max(60, min(255, int(round(float(opacity) * 255.0))))

    draw_vintage_card(
        img,
        (x0, y0, x1, y1),
        accent_side="left",
        radius=22,
        accent_color=COLOR_CRIMSON,
        bg_alpha=bg_alpha,
    )
    draw = ImageDraw.Draw(img)

    font_val = load_apple_font("hero_title", 68)

    if units == "metric":
        spd_kmh = pt.get("spd_kmh", pt.get("spd_mph", 0.0) * 1.609344)
        ele_m = pt.get("ele_m", int(round(pt.get("ele_ft", 0) * 0.3048)))
        font_unit = load_apple_font("section_header", 30, text="КМ/Ч ВАТТ УД/МИН М КМ/ГОД УД/ХВ")
        font_lbl = load_apple_font("card_subtitle", 25, text="СКОРОСТЬ МОЩНОСТЬ ПУЛЬС УКЛОН ШВИДКІСТЬ ПОТУЖНІСТЬ УХИЛ")
        if lang in ("ua", "uk"):
            metrics = [
                ("ШВИДКІСТЬ", f"{spd_kmh:.1f}", "КМ/ГОД", COLOR_CRIMSON),
                ("ПОТУЖНІСТЬ", str(pt.get("pwr", 0)), "ВАТТ", COLOR_CRIMSON),
                ("ПУЛЬС", str(pt.get("hr", 0)), "УД/ХВ", COLOR_CRIMSON),
                ("УХИЛ", f"{pt.get('grad_pct', 0.0):+.1f}%", f"{ele_m} М", COLOR_FOREST_GREEN),
            ]
        elif lang == "ru":
            metrics = [
                ("СКОРОСТЬ", f"{spd_kmh:.1f}", "КМ/Ч", COLOR_CRIMSON),
                ("МОЩНОСТЬ", str(pt.get("pwr", 0)), "ВАТТ", COLOR_CRIMSON),
                ("ПУЛЬС", str(pt.get("hr", 0)), "УД/МИН", COLOR_CRIMSON),
                ("УКЛОН", f"{pt.get('grad_pct', 0.0):+.1f}%", f"{ele_m} М", COLOR_FOREST_GREEN),
            ]
        else:
            metrics = [
                ("SPEED", f"{spd_kmh:.1f}", "KM/H", COLOR_CRIMSON),
                ("POWER", str(pt.get("pwr", 0)), "WATTS", COLOR_CRIMSON),
                ("HEART RATE", str(pt.get("hr", 0)), "BPM", COLOR_CRIMSON),
                ("GRADE", f"{pt.get('grad_pct', 0.0):+.1f}%", f"{ele_m} M", COLOR_FOREST_GREEN),
            ]
    else:
        font_unit = load_apple_font("section_header", 30)
        font_lbl = load_apple_font("card_subtitle", 25)
        metrics = [
            ("SPEED", f"{pt.get('spd_mph', 0.0):.1f}", "MPH", COLOR_CRIMSON),
            ("POWER", str(pt.get("pwr", 0)), "WATTS", COLOR_CRIMSON),
            ("HEART RATE", str(pt.get("hr", 0)), "BPM", COLOR_CRIMSON),
            ("GRADE", f"{pt.get('grad_pct', 0.0):+.1f}%", f"{pt.get('ele_ft', 0)} FT", COLOR_FOREST_GREEN),
        ]

    div_col = (COLOR_NEATLINE[0], COLOR_NEATLINE[1], COLOR_NEATLINE[2], min(255, bg_alpha))
    use_halo = bg_alpha < 210
    halo_w = 2 if use_halo else 0
    halo_fill = (250, 246, 238, 175) if use_halo else None

    col_w = (hud_w - 44) // 4
    for idx, (label, val, unit, accent_col) in enumerate(metrics):
        cx = x0 + 44 + idx * col_w + 22
        if idx > 0:
            draw.line([(x0 + 44 + idx * col_w, y0 + 24), (x0 + 44 + idx * col_w, y1 - 24)], fill=div_col, width=2)
        draw.text((cx, y0 + 22), label, font=font_lbl, fill=COLOR_UMBER_INK, stroke_width=halo_w, stroke_fill=halo_fill)
        draw.text((cx, y0 + 60), val, font=font_val, fill=COLOR_ESPRESSO_INK, stroke_width=halo_w, stroke_fill=halo_fill)
        draw.text((cx, y0 + 152), unit, font=font_unit, fill=accent_col, stroke_width=halo_w, stroke_fill=halo_fill)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png


def render_social_post_flashback_card(
    source_image: Path,
    date_event_line: str,
    title_line: str,
    detail_line: str,
    out_png: Path,
    photo_crop: list[int] | tuple[int, int, int, int] | None = None,
    post_crop: list[int] | tuple[int, int, int, int] | None = None,
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """Render a 4K Warm-Parchment Picture-in-Picture archival social-post flashback card (clears V3 y>=1680)."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    clean_date = strip_unicode_emojis(date_event_line).replace("➔", "—").replace("→", "—")
    clean_title = strip_unicode_emojis(title_line).replace("➔", "—").replace("→", "—")
    clean_detail = strip_unicode_emojis(detail_line).replace("➔", "—").replace("→", "—")

    card_w, card_h = 3020, 1536
    x0 = (w - card_w) // 2
    y0 = 72
    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="top", radius=24, accent_color=accent_color, accent_width=18)
    draw = ImageDraw.Draw(img)

    max_hdr_w = card_w - 140
    f_pill = load_apple_font("section_header", 34, text=clean_date)
    pb = draw.textbbox((0, 0), clean_date, font=f_pill)
    pill_w = pb[2] - pb[0] + 44
    px0, py0 = x0 + 68, y0 + 38
    draw.rounded_rectangle([px0, py0, px0 + pill_w, py0 + 48], radius=10, fill=accent_color)
    draw.text((px0 + 22, py0 + 6), clean_date, font=f_pill, fill=(252, 249, 242, 255))

    t_sz = 64
    f_title = load_apple_font("card_title", t_sz, text=clean_title)
    while (draw.textbbox((0, 0), clean_title, font=f_title)[2] - draw.textbbox((0, 0), clean_title, font=f_title)[0]) > max_hdr_w and t_sz > 40:
        t_sz -= 2
        f_title = load_apple_font("card_title", t_sz, text=clean_title)
    draw.text((x0 + 68, y0 + 102), clean_title, font=f_title, fill=COLOR_ESPRESSO_INK)

    d_sz = 42
    f_sub = load_apple_font("card_subtitle", d_sz, text=clean_detail)
    while (draw.textbbox((0, 0), clean_detail, font=f_sub)[2] - draw.textbbox((0, 0), clean_detail, font=f_sub)[0]) > max_hdr_w and d_sz > 28:
        d_sz -= 2
        f_sub = load_apple_font("card_subtitle", d_sz, text=clean_detail)
    draw.text((x0 + 68, y0 + 186), clean_detail, font=f_sub, fill=COLOR_UMBER_INK)

    div_y = y0 + 254
    draw.line([(x0 + 64, div_y), (x1 - 64, div_y)], fill=COLOR_NEATLINE, width=2)

    src_im = Image.open(source_image).convert("RGB")
    sw, sh = src_im.size
    inner_y = div_y + 28
    inner_h = y1 - inner_y - 44

    if photo_crop and post_crop:
        ph_im = src_im.crop(tuple(int(v) for v in photo_crop))
        po_im = src_im.crop(tuple(int(v) for v in post_crop))

        left_x, left_w = x0 + 68, 2000
        right_x, right_w = left_x + left_w + 36, card_w - 68 - 2000 - 36 - 68

        # Left Polaroid frame
        draw.rounded_rectangle([left_x, inner_y, left_x + left_w, inner_y + inner_h], radius=14, fill=(255, 255, 255, 255), outline=COLOR_NEATLINE, width=2)
        pad = 16
        avail_lw, avail_lh = left_w - 2 * pad, inner_h - 2 * pad
        sc_l = min(avail_lw / max(1, ph_im.width), avail_lh / max(1, ph_im.height))
        nw_l, nh_l = int(round(ph_im.width * sc_l)), int(round(ph_im.height * sc_l))
        ph_res = ph_im.resize((nw_l, nh_l), Image.Resampling.LANCZOS).convert("RGBA")
        img.paste(ph_res, (left_x + (left_w - nw_l) // 2, inner_y + (inner_h - nh_l) // 2))

        # Right clean white social-post panel
        draw.rounded_rectangle([right_x, inner_y, right_x + right_w, inner_y + inner_h], radius=14, fill=(255, 255, 255, 255), outline=COLOR_NEATLINE, width=2)
        avail_rw, avail_rh = right_w - 28, inner_h - 28
        sc_r = min(avail_rw / max(1, po_im.width), avail_rh / max(1, po_im.height))
        nw_r, nh_r = int(round(po_im.width * sc_r)), int(round(po_im.height * sc_r))
        po_res = po_im.resize((nw_r, nh_r), Image.Resampling.LANCZOS).convert("RGBA")
        img.paste(po_res, (right_x + (right_w - nw_r) // 2, inner_y + (inner_h - nh_r) // 2))
    else:
        ph_im = src_im.crop(tuple(int(v) for v in photo_crop)) if photo_crop else src_im
        box_x, box_w = x0 + 68, card_w - 136
        draw.rounded_rectangle([box_x, inner_y, box_x + box_w, inner_y + inner_h], radius=14, fill=(255, 255, 255, 255), outline=COLOR_NEATLINE, width=2)
        sc = min((box_w - 32) / max(1, ph_im.width), (inner_h - 32) / max(1, ph_im.height))
        nw, nh = int(round(ph_im.width * sc)), int(round(ph_im.height * sc))
        img.paste(ph_im.resize((nw, nh), Image.Resampling.LANCZOS).convert("RGBA"), (box_x + (box_w - nw) // 2, inner_y + (inner_h - nh) // 2))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png



def render_live_telemetry_hud_series(
    gpx_points: list[dict],
    start_idx: int,
    timeline_start_s: float,
    dur_s: float,
    out_dir: Path,
    step_s: float = 1.0,
    canvas_size: tuple[int, int] = (3840, 2160),
) -> list[tuple[str, float, float]]:
    """Render a 1 Hz series of 4K transparent Telemetry HUD PNGs."""
    out_dir.mkdir(parents=True, exist_ok=True)
    entries: list[tuple[str, float, float]] = []
    t = 0.0
    sec_step = 0
    while t < dur_s - 1e-4:
        cur_dur = min(step_s, round(dur_s - t, 2))
        tl_s = round(timeline_start_s + t, 2)
        idx = min(max(start_idx + sec_step, 0), len(gpx_points) - 1)
        pt = gpx_points[idx]
        fname = f"hud_{int(round(tl_s * 10)):04d}.png"
        out_png = out_dir / fname
        render_telemetry_hud_widget(pt, out_png, canvas_size=canvas_size)
        entries.append((f"{out_dir.name}/{fname}", tl_s, cur_dur))
        t = round(t + cur_dur, 2)
        sec_step += max(1, int(round(step_s)))
    return entries


# ---------------------------------------------------------------------------
# Character Callout & Flashback Badges
# ---------------------------------------------------------------------------
_V2_PAREN_SPEED_WATT_RE = re.compile(
    r"(?i)\s*\(\s*\d+(?:[.,]\d+)?\s*(?:mph|km/h|kph|км/ч|w\b|вт\b|watts?\b)(?:\s*[/·•,|—–\-]\s*[^()]*?)?\s*\)"
)
_V2_INLINE_DECIMAL_SPEED_RE = re.compile(
    r"(?i)\b(\d+)(?:[.,](\d+))?\s*(mph|km/h|kph|км/ч|км/год)(?=\b|\s|$|[.,!?;:)\]])"
)
_V2_TELEMETRY_DUMP_CLAUSE_RE = re.compile(
    r"(?i)(?:"
    r"^\s*\d+(?:[.,]\d+)?\s*(?:mph|km/h|kph|км/ч)\b.*$"
    r"|^\s*(?:пик|peak(?:\s+power)?|avg(?:\s+power)?|max(?:\s+power)?|surge)?\s*\d+(?:[.,]\d+)?\s*(?:w|вт|watts?)(?:\b|/).*$"
    r"|\b\d+(?:[.,]\d+)?\s*(?:w|вт|watts?)\s*(?:avg|surge|peak|max|ср\.?|рывок|пик)\b"
    r"|\b(?:пик|peak(?:\s+power)?)\s+\d+(?:[.,]\d+)?\s*(?:w|вт|watts?)\b"
    r")"
)
_V2_SANITIZED_BADGE_KINDS: frozenset[str] = frozenset(
    {"character_badge", "landmark_badge", "flashback_badge", "context_card", "coaching_card"}
)


def sanitize_v2_badge_text(raw_text: str) -> str:
    """
    Sanitize `V2` narrative badge titles & subtitles (`character_badge`, `landmark_badge`, `flashback_badge`):
    - Strips redundant speed/watt telemetry suffixes (`· 29.2 MPH`, `· 47,0 КМ/Ч`, `· 262 W Avg / 450 W Surge`,
      `· 262 Вт ср. / 450 Вт рывок`, parenthetical `(29.2 MPH)`), since `V4` HUD carries live telemetry.
    - Rounds any remaining inline fractional speed (`29.2 MPH` -> `29 MPH`, `47,0 КМ/Ч` -> `47 КМ/Ч`).
    - NEVER invoked on `V3` spoken speech cards!
    """
    if not raw_text:
        return ""
    s = strip_unicode_emojis(str(raw_text)).strip()
    if not s:
        return ""
    s = _V2_PAREN_SPEED_WATT_RE.sub("", s)

    clauses = [c.strip() for c in re.split(r"\s*[·•|]\s*", s) if c.strip()]
    if len(clauses) >= 2:
        kept: list[str] = []
        for idx_c, cl in enumerate(clauses):
            if idx_c > 0 and _V2_TELEMETRY_DUMP_CLAUSE_RE.search(cl):
                continue
            kept.append(cl)
        s = " · ".join(kept) if kept else clauses[0]

    # Also strip trailing em-dash pure speed/watt telemetry tails (`Title — 29.2 MPH`, `Subtitle — 262 W Avg`)
    s = re.sub(
        r"(?i)\s+[—–]\s*(?:\d+(?:[.,]\d+)?\s*(?:mph|km/h|kph|км/ч|w\b|вт\b|watts?\b).*)$",
        "",
        s,
    )

    def _round_spd(m: re.Match[str]) -> str:
        raw_val = float(f"{m.group(1)}.{m.group(2)}") if m.group(2) is not None else float(m.group(1))
        val = int(5 * round(raw_val / 5.0)) if raw_val >= 10.0 else int(round(raw_val))
        return f"{val} {m.group(3)}"

    s = _V2_INLINE_DECIMAL_SPEED_RE.sub(_round_spd, s)
    return re.sub(r"\s{2,}", " ", s).strip(" ·•|,:;")


_DUAL_ANCHOR_LATIN_CHAR_RE = re.compile(r"[A-Za-z]")
_DUAL_ANCHOR_CYR_CHAR_RE = re.compile(r"[\u0400-\u04FF]")
_DUAL_ANCHOR_PAREN_QUOTED_RE = re.compile(r"^(.*?)\s*\(\s*([«„\"'][^()«»\"']+[»“\"'])\s*\)\s*$")
_DUAL_ANCHOR_CALQUE_LATIN_PAREN_RE = re.compile(
    r"^(.*?[«„\"'][А-ЯЁа-яё0-9\s\-]{2,48}[»“\"'])\s*\(\s*([A-Z][A-Za-z0-9'’&\s\.\-]{2,48})\s*\)\s*$"
)


def resolve_dual_anchor_ru_card_lines(ov: dict[str, Any]) -> tuple[str, str]:
    """
    Enforce v3.4 Strategy A Dual-Anchor 2-line layout on `_RU` `landmark_badge` and `pointer_callout` cards:
      - Line 1 (`title_ru` — Street Sign & Map Anchor): Preserves the recognizable on-screen road/venue sign
        or Google Maps / `agvs-ride-map` anchor (`PALM CANYON · INDIAN CANYONS`, `STEEL GYM · PALM SPRINGS`,
        `FORN CAN RAFEL`).
      - Line 2 (`subtitle_ru` — Idiomatic Russian Meaning & Story Context): Conveys the living Russian meaning
        and scene role (`Пальмовое ущелье в Индейских каньонах`, `«Стальной зал» · 22 года новогодней зумбы`,
        `Деревенская пекарня «У Рафеля»`).
    """
    en_title = sanitize_v2_badge_text(str(ov.get("title") or "").strip())
    en_sub = sanitize_v2_badge_text(str(ov.get("subtitle") or "").strip())
    raw_ru_title = sanitize_v2_badge_text(str(ov.get("title_ru") or "").strip())
    raw_ru_sub = sanitize_v2_badge_text(
        str(
            ov.get("subtitle_ru")
            if ov.get("subtitle_ru") is not None
            else (ov.get("detail_ru") or "")
        ).strip()
    )

    extracted_gloss = ""
    if raw_ru_title:
        m_rev = _DUAL_ANCHOR_CALQUE_LATIN_PAREN_RE.match(raw_ru_title)
        if m_rev:
            extracted_gloss = m_rev.group(1).strip()
            raw_ru_title = en_title if (en_title and _DUAL_ANCHOR_LATIN_CHAR_RE.search(en_title)) else m_rev.group(2).strip().upper()
        else:
            m_fwd = _DUAL_ANCHOR_PAREN_QUOTED_RE.match(raw_ru_title)
            if m_fwd:
                head_anchor = m_fwd.group(1).strip()
                extracted_gloss = m_fwd.group(2).strip()
                raw_ru_title = (
                    head_anchor
                    if _DUAL_ANCHOR_LATIN_CHAR_RE.search(head_anchor)
                    else (en_title or head_anchor)
                )

    en_has_latin = bool(_DUAL_ANCHOR_LATIN_CHAR_RE.search(en_title))
    ru_has_latin = bool(_DUAL_ANCHOR_LATIN_CHAR_RE.search(raw_ru_title))

    if not raw_ru_title:
        line1 = en_title
        line2 = raw_ru_sub or extracted_gloss or en_sub
    elif en_has_latin and not ru_has_latin:
        # `title_ru` replaced the real on-screen Latin sign with pure Cyrillic: keep Latin anchor on Line 1
        # and move the Russian meaning onto Line 2.
        line1 = en_title
        moved = raw_ru_title
        if extracted_gloss and extracted_gloss.lower() not in moved.lower():
            moved = f"{moved} · {extracted_gloss}"
        if not raw_ru_sub or raw_ru_sub == en_sub:
            line2 = moved
        elif moved.lower() not in raw_ru_sub.lower():
            line2 = f"{moved} · {raw_ru_sub}"
        else:
            line2 = raw_ru_sub
    else:
        line1 = raw_ru_title
        if raw_ru_sub:
            line2 = (
                f"{extracted_gloss} · {raw_ru_sub}"
                if (extracted_gloss and extracted_gloss.lower() not in raw_ru_sub.lower())
                else raw_ru_sub
            )
        else:
            line2 = extracted_gloss or en_sub

    return line1, line2


def render_character_callout_badge(
    name_line: str,
    role_line: str,
    out_png: Path,
    position: str = "bottom_left",
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """Render a 4K transparent overlay PNG with a Warm Vintage Parchment Character Card."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    clean_name = sanitize_v2_badge_text(name_line)
    clean_role = sanitize_v2_badge_text(role_line)

    font_name = load_apple_font("card_title", 84, text=clean_name)
    font_role = load_apple_font("card_subtitle", 60, text=clean_role)

    dummy = Image.new("RGBA", (100, 100))
    d_measure = ImageDraw.Draw(dummy)

    nb = d_measure.textbbox((0, 0), clean_name, font=font_name)
    rb = d_measure.textbbox((0, 0), clean_role, font=font_role)
    name_w = nb[2] - nb[0]
    role_w = rb[2] - rb[0]

    max_badge_w = 2180 if (position or "bottom_left").strip().lower() == "bottom_left" else 2900
    name_pt = 84
    while name_pt > 44 and name_w > (max_badge_w - 160):
        name_pt -= 3
        font_name = load_apple_font("card_title", name_pt, text=clean_name)
        nb = d_measure.textbbox((0, 0), clean_name, font=font_name)
        name_w = nb[2] - nb[0]
    role_lines = [clean_role]
    card_w = max(1280, min(max_badge_w, max(name_w, role_w) + 160))
    max_text_w = card_w - 160

    if role_w > max_text_w:
        words = clean_role.split()
        wrapped = []
        cur = ""
        for word in words:
            cand = f"{cur} {word}".strip() if cur else word
            cb = d_measure.textbbox((0, 0), cand, font=font_role)
            if cb[2] - cb[0] <= max_text_w:
                cur = cand
            else:
                if cur:
                    wrapped.append(cur)
                cur = word
        if cur:
            wrapped.append(cur)
        role_lines = wrapped

    is_wrapped = len(role_lines) > 1
    card_h = 320 if is_wrapped else 250

    if position == "bottom_right":
        x0 = w - card_w - 96
        y0 = 1640 if is_wrapped else 1710
    elif position == "top_left":
        x0 = 96
        y0 = 96
    else:
        x0 = 96
        y0 = 1640 if is_wrapped else 1710

    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="left", radius=20, accent_color=accent_color, accent_width=20)
    draw = ImageDraw.Draw(img)

    text_x = x0 + 64
    line1_y = y0 + 36
    if "@akomlik" in clean_name:
        parts = clean_name.split("@akomlik")
        cur_x = text_x
        if parts[0]:
            draw.text((cur_x, line1_y), parts[0], font=font_name, fill=COLOR_ESPRESSO_INK)
            cur_x += d_measure.textbbox((0, 0), parts[0], font=font_name)[2]
        draw.text((cur_x, line1_y), "@akomlik", font=font_name, fill=COLOR_CRIMSON)
        cur_x += d_measure.textbbox((0, 0), "@akomlik", font=font_name)[2]
        if len(parts) > 1 and parts[1]:
            draw.text((cur_x, line1_y), parts[1], font=font_name, fill=COLOR_ESPRESSO_INK)
    else:
        draw.text((text_x, line1_y), clean_name, font=font_name, fill=COLOR_ESPRESSO_INK)

    line2_y = line1_y + 94
    for rl in role_lines:
        draw.text((text_x, line2_y), rl, font=font_role, fill=COLOR_UMBER_INK)
        line2_y += 66

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png




def render_flashback_memory_badge(
    date_event_line: str,
    title_line: str,
    detail_line: str,
    out_png: Path,
    position: str = "top_left",
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """Render a retro/archival memory card on Warm Vintage Parchment."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    clean_date = strip_unicode_emojis(date_event_line)
    clean_title = sanitize_v2_badge_text(title_line)
    clean_detail = sanitize_v2_badge_text(detail_line)

    f_pill = load_apple_font("section_header", 36, text=clean_date)
    f_title = load_apple_font("card_title", 84, text=clean_title)
    f_sub = load_apple_font("card_subtitle", 60, text=clean_detail)

    dummy = Image.new("RGBA", (100, 100))
    d_measure = ImageDraw.Draw(dummy)

    pb = d_measure.textbbox((0, 0), clean_date, font=f_pill)
    tb = d_measure.textbbox((0, 0), clean_title, font=f_title)
    db = d_measure.textbbox((0, 0), clean_detail, font=f_sub)

    pill_w = pb[2] - pb[0] + 44
    content_w = max(pill_w, tb[2] - tb[0], db[2] - db[0])
    max_fb_w = 2180 if (position or "bottom_left").strip().lower() == "bottom_left" else 2900
    card_w = max(1280, min(max_fb_w, content_w + 160))
    card_h = 310

    if position == "bottom_left":
        x0 = 96
        y0 = 1640
    elif position == "top_right":
        x0 = w - card_w - 96
        y0 = 96
    else:
        x0 = 96
        y0 = 96

    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="left", radius=22, accent_color=accent_color, accent_width=20)
    draw = ImageDraw.Draw(img)

    px0 = x0 + 64
    py0 = y0 + 26
    draw.rounded_rectangle([px0, py0, px0 + pill_w, py0 + 48], radius=10, fill=accent_color)
    draw.text((px0 + 22, py0 + 6), clean_date, font=f_pill, fill=(252, 249, 242, 255))

    draw.text((x0 + 64, y0 + 94), clean_title, font=f_title, fill=COLOR_ESPRESSO_INK)
    draw.text((x0 + 64, y0 + 198), clean_detail, font=f_sub, fill=COLOR_UMBER_INK)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png


def composite_vintage_corner_stamp(
    image_or_path: Image.Image | Path,
    label: str = "AGVS ILLUSTRATED RECONSTRUCTION",
    out_path: Path | None = None,
    position: str = "top_right",
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
) -> Image.Image | Path:
    """
    Composite a subtle, honest Warm Mediterranean Parchment archival/editorial corner stamp
    (e.g. `AGVS ILLUSTRATED RECONSTRUCTION` or `ARCHIVE · COLORIZED`) directly onto an image
    without burning long language-specific paragraphs, preserving `universal_4k_remux`.
    """
    if isinstance(image_or_path, Image.Image):
        base_im = image_or_path.convert("RGBA")
    else:
        with Image.open(image_or_path) as opened:
            base_im = opened.convert("RGBA")

    w, h = base_im.size
    clean_label = strip_unicode_emojis(label).upper().strip() or "AGVS ILLUSTRATED RECONSTRUCTION"
    scale = max(0.45, min(1.35, w / 3840.0))
    font_sz = max(16, int(round(28 * scale)))
    font_stamp = load_apple_font("stamp_typewriter", font_sz, text=clean_label)

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    tb = draw.textbbox((0, 0), clean_label, font=font_stamp)
    tw = tb[2] - tb[0]
    th = tb[3] - tb[1]

    pad_x = max(18, int(round(34 * scale)))
    pad_y = max(10, int(round(18 * scale)))
    dot_r = max(4, int(round(7 * scale)))
    dot_gap = max(10, int(round(18 * scale)))
    pill_w = pad_x * 2 + dot_r * 2 + dot_gap + tw
    pill_h = pad_y * 2 + th
    margin_x = max(24, int(round(76 * scale)))
    margin_y = max(24, int(round(72 * scale)))

    pos_norm = (position or "top_right").strip().lower()
    if pos_norm == "bottom_right":
        x0 = max(12, w - pill_w - margin_x)
        y0 = max(12, h - pill_h - margin_y)
    elif pos_norm == "bottom_left":
        x0 = margin_x
        y0 = max(12, h - pill_h - margin_y)
    elif pos_norm == "top_left":
        x0 = margin_x
        y0 = margin_y
    else:
        x0 = max(12, w - pill_w - margin_x)
        y0 = margin_y
    x1, y1 = x0 + pill_w, y0 + pill_h
    radius = max(8, int(round(14 * scale)))

    fill_col = (242, 236, 225, 226)  # #F2ECE1 Warm Mediterranean Parchment
    border_col = (accent_color[0], accent_color[1], accent_color[2], 215)
    neat_col = (216, 207, 192, 195)
    draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=fill_col, outline=border_col, width=max(2, int(round(3 * scale))))
    inset = max(3, int(round(5 * scale)))
    draw.rounded_rectangle([x0 + inset, y0 + inset, x1 - inset, y1 - inset], radius=max(4, radius - 4), outline=neat_col, width=1)

    cy = (y0 + y1) // 2
    dot_cx = x0 + pad_x + dot_r
    draw.ellipse([dot_cx - dot_r, cy - dot_r, dot_cx + dot_r, cy + dot_r], fill=accent_color)
    tx = dot_cx + dot_r + dot_gap
    ty = y0 + (pill_h - th) // 2 - tb[1]
    draw.text((tx, ty), clean_label, font=font_stamp, fill=COLOR_ESPRESSO_INK)

    composited = Image.alpha_composite(base_im, overlay)
    if out_path is not None:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if out_path.suffix.lower() in (".jpg", ".jpeg"):
            composited.convert("RGB").save(out_path, "JPEG", quality=95, subsampling=0)
        elif out_path.suffix.lower() in (".tif", ".tiff"):
            composited.convert("RGB").save(out_path, "TIFF", compression="tiff_lzw")
        else:
            composited.save(out_path, "PNG", compress_level=1)
        return out_path
    return composited


# ---------------------------------------------------------------------------
# Speech Translation Card (2-Line Bilingual Hierarchy & 48-Char Mobile Pagination)
# ---------------------------------------------------------------------------
def _wrap_balanced_card_lines(
    text_str: str,
    font_obj: ImageFont.FreeTypeFont,
    d_measure: ImageDraw.ImageDraw,
    max_w: int,
) -> list[str]:
    """Wrap `text_str` into crisp pixel-bounded lines, balancing 2-line splits to avoid orphan words."""
    words = text_str.split()
    if not words:
        return []
    full_bb = d_measure.textbbox((0, 0), text_str, font=font_obj)
    if (full_bb[2] - full_bb[0]) <= max_w:
        return [text_str]

    lines: list[str] = []
    cur = ""
    for word in words:
        cand = f"{cur} {word}".strip() if cur else word
        cb = d_measure.textbbox((0, 0), cand, font=font_obj)
        if (cb[2] - cb[0]) <= max_w or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)

    if len(lines) == 2 and len(words) >= 3:
        best_pair: list[str] | None = None
        best_diff = 10**9
        for split_idx in range(1, len(words)):
            l1 = " ".join(words[:split_idx])
            l2 = " ".join(words[split_idx:])
            w1 = d_measure.textbbox((0, 0), l1, font=font_obj)[2] - d_measure.textbbox((0, 0), l1, font=font_obj)[0]
            w2 = d_measure.textbbox((0, 0), l2, font=font_obj)[2] - d_measure.textbbox((0, 0), l2, font=font_obj)[0]
            if w1 <= max_w and w2 <= max_w and abs(w1 - w2) < best_diff:
                best_diff = abs(w1 - w2)
                best_pair = [l1, l2]
        if best_pair is not None:
            return best_pair
    return lines


def _quote_speech_tier(raw_text: str, lang_hint: str = "") -> str:
    cleaned = sanitize_whisper_spoken_text(raw_text, spoken_lang=lang_hint)
    if not cleaned:
        return ""
    if cleaned.startswith(("«", '"', "“", "'")) and cleaned.endswith(("»", '"', "”", "'")):
        cleaned = cleaned[1:-1].strip()
    is_cyr = bool(re.search(r"[\u0400-\u04FF]", cleaned))
    has_speaker_quotes = bool(
        re.match(r"^[A-ZА-ЯЁІЇЄ][A-Za-zА-Яа-яЁёІіЇїЄє'&\s\-]{1,32}:\s*[\"«'“]", cleaned)
    )
    if has_speaker_quotes:
        return cleaned
    if lang_hint.lower() in ("ru", "ua", "uk") or is_cyr:
        return f"«{cleaned}»"
    return f'"{cleaned}"'


def render_translation_subtitle_card(
    spoken_text: str = "",
    english_translation: str | None = None,
    out_png: Path | None = None,
    canvas_size: tuple[int, int] = (3840, 2160),
    translation_text: str | None = None,
    card_width: int | None = None,
    card_height: int | None = None,
    single_language: bool | None = None,
    target_lang: str = "ru",
    return_layout_meta: bool = False,
) -> Path | dict[str, Any]:
    """
    Render on-camera speech as a deterministic 4K Warm Vintage Parchment Pillow PNG card:
    - Bilingual mode (`single_language=False`, default whenever foreign `spoken_text` differs from
      `translation_text`):
        * Line 1 (Top):    60pt Crimson (`COLOR_CRIMSON`) spoken original
        * Line 2 (Bottom): 76pt Espresso Bold (`COLOR_ESPRESSO_INK`) target-language translation
    - Same-language clarity mode (`single_language=True`):
        * 76pt Espresso Bold (`COLOR_ESPRESSO_INK`) crisp typography without shrinking.
    """
    w, h = canvas_size
    sx = w / 3840.0
    sy = h / 2160.0
    sf = min(sx, sy)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    raw_trans = translation_text if translation_text is not None else (english_translation or spoken_text or "")
    raw_spoken = spoken_text or ""
    norm_trans_cmp = strip_unicode_emojis(raw_trans).replace("\u0301", "").strip().strip('"\'«»“”').lower()
    norm_spoken_cmp = strip_unicode_emojis(raw_spoken).replace("\u0301", "").strip().strip('"\'«»“”').lower()

    if single_language is None:
        eff_single = not (bool(norm_spoken_cmp) and bool(norm_trans_cmp) and norm_spoken_cmp != norm_trans_cmp)
    else:
        eff_single = bool(single_language)

    clean_trans = _quote_speech_tier(raw_trans, lang_hint=target_lang)

    dummy = Image.new("RGBA", (100, 100))
    d_measure = ImageDraw.Draw(dummy)

    max_card_w = int(round(2200 * sx))
    min_card_w = int(round(1260 * sx))
    max_text_w = max_card_w - int(round(176 * sx))

    translation_font_pt = max(24, int(round(76 * sf)))
    spoken_font_pt = 0
    translation_y = 0
    spoken_y: int | None = None
    spoken_lines: list[str] = []
    trans_lines: list[str] = []

    if eff_single:
        f_trans = load_apple_font("card_title", translation_font_pt, text=clean_trans)
        trans_lines = _wrap_balanced_card_lines(clean_trans, f_trans, d_measure, max_text_w) or [clean_trans]

        longest_trans_w = max(
            (d_measure.textbbox((0, 0), line, font=f_trans)[2] - d_measure.textbbox((0, 0), line, font=f_trans)[0])
            for line in trans_lines
        ) if trans_lines else 0

        calc_w = max(min_card_w, min(max_card_w, longest_trans_w + int(round(220 * sx))))
        card_w = max(calc_w, card_width) if card_width else calc_w

        line_h = int(round(90 * sy))
        pad_top = int(round(46 * sy))
        pad_bot = int(round(38 * sy))
        calc_h = max(int(round(200 * sy)), pad_top + len(trans_lines) * line_h + pad_bot)
        card_h = max(calc_h, card_height) if card_height else calc_h

        x0 = int(round(160 * sx))
        y0 = min(int(round(1750 * sy)), max(int(round(1380 * sy)), h - int(round(108 * sy)) - card_h))
        x1, y1 = x0 + card_w, y0 + card_h

        draw_vintage_card(
            img,
            (x0, y0, x1, y1),
            accent_side="top",
            radius=max(10, int(round(20 * sf))),
            accent_color=COLOR_CRIMSON,
            accent_width=max(8, int(round(16 * sy))),
        )
        draw = ImageDraw.Draw(img)

        if len(trans_lines) > 1:
            start_y = y0 + pad_top
        else:
            first_bbox = d_measure.textbbox((0, 0), trans_lines[0], font=f_trans) if trans_lines else (0, 0, 0, 50)
            text_h = first_bbox[3] - first_bbox[1]
            start_y = y0 + (card_h - text_h) // 2 - int(round(4 * sy))

        translation_y = start_y
        for idx, line in enumerate(trans_lines):
            lb = d_measure.textbbox((0, 0), line, font=f_trans)
            lw = lb[2] - lb[0]
            lx = x0 + (card_w - lw) // 2
            ly = start_y + idx * line_h
            draw.text((lx, ly), line, font=f_trans, fill=COLOR_ESPRESSO_INK)
    else:
        # 2-Line Bilingual Hierarchy (QA #05):
        #   Line 1 (Top):    60pt Crimson spoken original
        #   Line 2 (Bottom): 76pt Espresso Bold target-language translation
        spoken_font_pt = max(20, int(round(60 * sf)))
        clean_spoken = _quote_speech_tier(raw_spoken)

        f_spoken = load_apple_font("card_subtitle", spoken_font_pt, text=clean_spoken)
        f_trans = load_apple_font("card_title", translation_font_pt, text=clean_trans)

        spoken_lines = _wrap_balanced_card_lines(clean_spoken, f_spoken, d_measure, max_text_w) or [clean_spoken]
        trans_lines = _wrap_balanced_card_lines(clean_trans, f_trans, d_measure, max_text_w) or [clean_trans]

        longest_spoken_w = max(
            (d_measure.textbbox((0, 0), line, font=f_spoken)[2] - d_measure.textbbox((0, 0), line, font=f_spoken)[0])
            for line in spoken_lines
        ) if spoken_lines else 0
        longest_trans_w = max(
            (d_measure.textbbox((0, 0), line, font=f_trans)[2] - d_measure.textbbox((0, 0), line, font=f_trans)[0])
            for line in trans_lines
        ) if trans_lines else 0

        content_w = max(longest_spoken_w, longest_trans_w)
        calc_w = max(min_card_w, min(max_card_w, content_w + int(round(200 * sx))))
        card_w = max(calc_w, card_width) if card_width else calc_w

        spoken_lh = int(round(74 * sy))
        trans_lh = int(round(90 * sy))
        pad_top = int(round(44 * sy))
        tier_gap = int(round(16 * sy))
        pad_bot = int(round(36 * sy))
        calc_h = max(
            int(round(264 * sy)),
            pad_top + len(spoken_lines) * spoken_lh + tier_gap + len(trans_lines) * trans_lh + pad_bot,
        )
        card_h = max(calc_h, card_height) if card_height else calc_h

        x0 = int(round(160 * sx))
        y0 = min(int(round(1700 * sy)), max(int(round(1320 * sy)), h - int(round(104 * sy)) - card_h))
        x1, y1 = x0 + card_w, y0 + card_h

        draw_vintage_card(
            img,
            (x0, y0, x1, y1),
            accent_side="top",
            radius=max(10, int(round(20 * sf))),
            accent_color=COLOR_CRIMSON,
            accent_width=max(8, int(round(16 * sy))),
        )
        draw = ImageDraw.Draw(img)

        spoken_y = y0 + pad_top
        cur_y = spoken_y
        for s_line in spoken_lines:
            sb = d_measure.textbbox((0, 0), s_line, font=f_spoken)
            sw_px = sb[2] - sb[0]
            sx_px = x0 + (card_w - sw_px) // 2
            draw.text((sx_px, cur_y), s_line, font=f_spoken, fill=COLOR_CRIMSON)
            cur_y += spoken_lh

        translation_y = cur_y + tier_gap
        cur_trans_y = translation_y
        for t_line in trans_lines:
            lb = d_measure.textbbox((0, 0), t_line, font=f_trans)
            lw = lb[2] - lb[0]
            lx = x0 + (card_w - lw) // 2
            draw.text((lx, cur_trans_y), t_line, font=f_trans, fill=COLOR_ESPRESSO_INK)
            cur_trans_y += trans_lh

    if out_png:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_png, "PNG", compress_level=1)

    if return_layout_meta:
        return {
            "out_png": out_png,
            "card_box": (x0, y0, x1, y1),
            "spoken_y": spoken_y,
            "translation_y": translation_y,
            "spoken_font_pt": spoken_font_pt,
            "translation_font_pt": translation_font_pt,
            "spoken_color": COLOR_CRIMSON if not eff_single else None,
            "translation_color": COLOR_ESPRESSO_INK,
            "spoken_lines": spoken_lines,
            "translation_lines": trans_lines,
            "single_language": eff_single,
        }
    return out_png


def render_strava_comparison_vintage_card(
    out_png: Path,
    header_text: str = "STRAVA LONGITUDINAL COMPARISON · COLL DE FEMENIA",
    subheader_text: str = "Same 195W Climbing Effort · Accelerated Aging Tax on Zero Testosterone (ADT)",
    badge1_text: str = "2024 NORMAL-T:  195 W  @  118 BPM",
    badge2_text: str = "2026 ZERO-T:  191 W  @  141 BPM (+23 BPM TAX)",
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """Render a Strava Longitudinal Comparison Card on Warm Vintage Parchment."""
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    header_text = strip_unicode_emojis(header_text)
    subheader_text = strip_unicode_emojis(subheader_text)
    badge1_text = strip_unicode_emojis(badge1_text)
    badge2_text = strip_unicode_emojis(badge2_text)

    f_hdr = load_apple_font("hero_title", 64, text=header_text)
    f_sub = load_apple_font("card_subtitle", 46, text=subheader_text)
    f_badge = load_apple_font("section_header", 54, text=badge1_text + badge2_text)

    dummy = Image.new("RGBA", (100, 100))
    d_m = ImageDraw.Draw(dummy)

    hb = d_m.textbbox((0, 0), header_text, font=f_hdr)
    hw = hb[2] - hb[0]
    sb = d_m.textbbox((0, 0), subheader_text, font=f_sub)
    sw = sb[2] - sb[0]

    b_1 = d_m.textbbox((0, 0), badge1_text, font=f_badge)
    bw1 = b_1[2] - b_1[0] + 54
    b_2 = d_m.textbbox((0, 0), badge2_text, font=f_badge)
    bw2 = b_2[2] - b_2[0] + 54

    content_w = max(hw, sw, 64 + bw1 + 36 + bw2) + 140
    cw = max(2800, min(3400, content_w))
    ch = 370
    x0, y0 = 96, 96
    x1, y1 = x0 + cw, y0 + ch

    draw_vintage_card(img, (x0, y0, x1, y1), accent_side="left", radius=22, accent_color=COLOR_CRIMSON, accent_width=20)
    draw = ImageDraw.Draw(img)

    draw.text((x0 + 64, y0 + 32), header_text, font=f_hdr, fill=COLOR_ESPRESSO_INK)
    draw.text((x0 + 66, y0 + 112), subheader_text, font=f_sub, fill=COLOR_UMBER_INK)

    by = y0 + 196
    draw.rounded_rectangle([x0 + 64, by, x0 + 64 + bw1, by + 88], radius=14, fill=COLOR_FOREST_GREEN)
    draw.text((x0 + 91, by + 16), badge1_text, font=f_badge, fill=(252, 249, 242, 255))

    bx2 = x0 + 64 + bw1 + 36
    draw.rounded_rectangle([bx2, by, bx2 + bw2, by + 88], radius=14, fill=COLOR_CRIMSON)
    draw.text((bx2 + 27, by + 16), badge2_text, font=f_badge, fill=(252, 249, 242, 255))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png




def render_upper_third_coaching_card(
    pill_text: str,
    title_line: str,
    detail_line: str,
    out_png: Path,
    position: str = "upper_third",
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    canvas_size: tuple[int, int] = (1080, 1920),
    bg_alpha: int = 232,
) -> Path:
    """
    Render a compact, zero-collision Coaching / Band-Correlation Card for vertical (1080x1920)
    or horizontal sequences. Sits cleanly in the upper-third canopy (y=112..330 on 1080x1920)
    or lower band (y=1545..1800 below centered still cards) with zero emoji tofu boxes.
    """
    w, h = canvas_size
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    clean_pill = strip_unicode_emojis(pill_text).replace("➔", "->").replace("→", "->")
    clean_title = strip_unicode_emojis(title_line).replace("➔", "->").replace("→", "->")
    clean_detail = strip_unicode_emojis(detail_line).replace("➔", "->").replace("→", "->")

    scale = min(1.0, w / 1080.0) if w <= 1440 else (w / 2160.0)
    pill_sz = max(19, int(round(22 * scale)))
    title_sz = max(24, int(round(31 * scale)))
    detail_sz = max(21, int(round(25 * scale)))

    f_pill = load_apple_font("section_header", pill_sz, text=clean_pill)
    f_title = load_apple_font("card_title", title_sz, text=clean_title)
    f_detail = load_apple_font("card_subtitle", detail_sz, text=clean_detail)

    dummy = Image.new("RGBA", (100, 100))
    d_m = ImageDraw.Draw(dummy)

    side_margin = max(28, int(round(w * 0.032)))
    card_w = w - 2 * side_margin
    inner_pad_x = max(34, int(round(40 * scale)))
    max_text_w = card_w - inner_pad_x - 42

    def _wrap_text(txt: str, font_obj: Any, max_w: int) -> list[str]:
        if not txt:
            return []
        words = txt.split()
        lines: list[str] = []
        cur = ""
        for wd in words:
            cand = f"{cur} {wd}".strip() if cur else wd
            bb = d_m.textbbox((0, 0), cand, font=font_obj)
            if (bb[2] - bb[0]) <= max_w:
                cur = cand
            else:
                if cur:
                    lines.append(cur)
                cur = wd
        if cur:
            lines.append(cur)
        return lines[:3]

    tb = d_m.textbbox((0, 0), clean_title, font=f_title)
    while (tb[2] - tb[0]) > max_text_w and title_sz > 19:
        title_sz -= 1
        f_title = load_apple_font("card_title", title_sz, text=clean_title)
        tb = d_m.textbbox((0, 0), clean_title, font=f_title)

    title_lines = _wrap_text(clean_title, f_title, max_text_w)
    detail_lines = _wrap_text(clean_detail, f_detail, max_text_w)

    pb = d_m.textbbox((0, 0), clean_pill, font=f_pill) if clean_pill else (0, 0, 0, 0)
    pill_h = (pb[3] - pb[1] + 16) if clean_pill else 0
    title_lh = title_sz + 8
    detail_lh = detail_sz + 7

    content_h = (
        20
        + (pill_h + 10 if clean_pill else 0)
        + len(title_lines) * title_lh
        + (6 + len(detail_lines) * detail_lh if detail_lines else 0)
        + 20
    )
    card_h = max(148, content_h)

    pos_norm = (position or "upper_third").strip().lower()
    x0 = side_margin
    if pos_norm == "lower_band":
        y0 = max(int(h * 0.78), h - card_h - 90)
    elif pos_norm == "top_banner":
        y0 = 64
    else:
        y0 = 112 if h >= w else 84
    x1, y1 = x0 + card_w, y0 + card_h

    draw_vintage_card(
        img,
        (x0, y0, x1, y1),
        accent_side="left",
        radius=18,
        accent_color=accent_color,
        accent_width=12,
        bg_alpha=bg_alpha,
    )
    draw = ImageDraw.Draw(img)

    tx = x0 + inner_pad_x
    cy = y0 + 18
    if clean_pill:
        pill_w = min(max_text_w, (pb[2] - pb[0]) + 28)
        draw.rounded_rectangle([tx, cy, tx + pill_w, cy + pill_h], radius=8, fill=accent_color)
        draw.text((tx + 14, cy + 5), clean_pill, font=f_pill, fill=(252, 249, 242, 255))
        cy += pill_h + 10

    for tl in title_lines:
        draw.text((tx, cy), tl, font=f_title, fill=COLOR_ESPRESSO_INK)
        cy += title_lh

    if detail_lines:
        cy += 4
        for dl in detail_lines:
            draw.text((tx, cy), dl, font=f_detail, fill=COLOR_UMBER_INK)
            cy += detail_lh

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png




def render_x3_split_dashboard_overlay(
    ov: dict[str, Any],
    out_png: Path,
    lang: str = "en",
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """
    Render a 16:9 4K (3840x2160) X3 Split-Screen Telemetry Lab overlay:
    - Opaque dark obsidian-slate architectural mat covering 3840x2160
    - Punched alpha=0 rounded viewport at [110, 56, 1262, 2104] (1152x2048 exact 9:16) with X3-amber bezel
    - Right-hand 4K dashboard [1336..3730] with Header Card, Live 4-Row Workout Progress Table,
      and Bottom Warm-Parchment AI Biomechanics Coach Scorecard (localized EN Imperial / RU Metric).
    """
    w, h = canvas_size
    is_ru = lang.lower().startswith("ru")

    def _clean(val: Any) -> str:
        return strip_unicode_emojis(str(val or "")).replace("➔", "->").replace("→", "->").replace("✓", "+")

    def _pick(key: str, default: str = "") -> str:
        if is_ru and f"{key}_ru" in ov:
            return _clean(ov.get(f"{key}_ru"))
        return _clean(ov.get(key, default))

    img = Image.new("RGBA", (w, h), (14, 19, 27, 255))
    draw = ImageDraw.Draw(img)

    # Subtle vertical architectural slate gradient
    for band_y in range(0, h, 8):
        t = band_y / max(1.0, float(h))
        r_c = int(round(13 + 7 * (1.0 - abs(2.0 * t - 1.0))))
        g_c = int(round(18 + 10 * (1.0 - abs(2.0 * t - 1.0))))
        b_c = int(round(26 + 14 * (1.0 - abs(2.0 * t - 1.0))))
        draw.rectangle([0, band_y, w, min(h, band_y + 8)], fill=(r_c, g_c, b_c, 255))

    # Punch transparent 9:16 left viewport [110, 56, 1262, 2104] (1152 x 2048)
    vp_box = ov.get("viewport_box") or [110, 56, 1262, 2104]
    vx0, vy0, vx1, vy1 = [int(v) for v in vp_box]
    draw.rounded_rectangle([vx0 - 4, vy0 - 4, vx1 + 4, vy1 + 4], radius=38, fill=(240, 114, 34, 235))
    draw.rounded_rectangle([vx0, vy0, vx1, vy1], radius=34, fill=(0, 0, 0, 0))

    rx0, rx1 = 1336, w - 96

    # --- CARD A: TOP STUDIO HEADER (y=56..312) ---
    hy0, hy1 = 56, 312
    draw.rounded_rectangle([rx0, hy0, rx1, hy1], radius=24, fill=(25, 34, 48, 255), outline=(52, 68, 92, 255), width=2)
    draw.rounded_rectangle([rx0, hy0, rx0 + 14, hy1], radius=7, fill=(240, 114, 34, 255))

    eyebrow = _pick("eyebrow", "X3 FORCE 4K TELEMETRY LAB · BONAIRE, MALLORCA")
    step_badge = _pick("step_badge", "EXERCISE 1 / 4")
    headline = _pick("headline", "96-Hour Closed-Loop AI Form Check")
    summary_strip = _pick("summary_strip", "TOTAL FORCE: 46,597 LBS  ·  98 REPS  ·  7m 02s TUT  ·  NOV 20, 2026")

    f_eye = load_apple_font("section_header", 26, text=eyebrow + step_badge)
    f_hdr = load_apple_font("hero_title", 50, text=headline)
    f_sum = load_apple_font("card_subtitle", 31, text=summary_strip)

    eb = draw.textbbox((0, 0), eyebrow, font=f_eye)
    ew = (eb[2] - eb[0]) + 32
    draw.rounded_rectangle([rx0 + 44, hy0 + 24, rx0 + 44 + ew, hy0 + 68], radius=10, fill=(240, 114, 34, 255))
    draw.text((rx0 + 60, hy0 + 31), eyebrow, font=f_eye, fill=(255, 252, 246, 255))

    if step_badge:
        sb = draw.textbbox((0, 0), step_badge, font=f_eye)
        sw = (sb[2] - sb[0]) + 36
        sx0 = rx1 - 36 - sw
        draw.rounded_rectangle([sx0, hy0 + 24, sx0 + sw, hy0 + 68], radius=10, fill=(39, 136, 92, 255))
        draw.text((sx0 + 18, hy0 + 31), step_badge, font=f_eye, fill=(250, 252, 250, 255))

    draw.text((rx0 + 44, hy0 + 88), headline, font=f_hdr, fill=(248, 250, 252, 255))
    draw.text((rx0 + 46, hy0 + 166), summary_strip, font=f_sum, fill=(212, 178, 128, 255))

    # --- CARD B: LIVE 4-EXERCISE PROGRESS TABLE (y=342..1384) ---
    ty0, ty1 = 342, 1384
    draw.rounded_rectangle([rx0, ty0, rx1, ty1], radius=24, fill=(21, 29, 41, 255), outline=(46, 61, 82, 255), width=2)

    col_hdrs = (
        ["УПРАЖНЕНИЕ И ЛЕНТА", "ПОВТ. · ТЕМП", "СРЕД / МАКС ПИК", "СУММА", "К ПОНЕДЕЛЬНИКУ 16.11"]
        if is_ru
        else ["EXERCISE & ACTUAL BAND", "REPS · TEMPO", "AVG / MAX PEAK", "TOTAL FORCE", "VS. MONDAY NOV 16"]
    )
    col_x = [rx0 + 40, rx0 + 610, rx0 + 915, rx0 + 1310, rx0 + 1655]
    f_col = load_apple_font("section_header", 24, text=" ".join(col_hdrs))
    for cx_i, ch_txt in zip(col_x, col_hdrs):
        draw.text((cx_i, ty0 + 24), ch_txt, font=f_col, fill=(148, 163, 184, 255))
    draw.line([(rx0 + 32, ty0 + 68), (rx1 - 32, ty0 + 68)], fill=(48, 63, 84, 255), width=2)

    active_row = int(ov.get("active_row", 0))
    rows = ov.get("rows_ru" if (is_ru and "rows_ru" in ov) else "rows", [])
    row_h = 216
    row_gap = 14
    ry_start = ty0 + 86

    for idx, rdata in enumerate(rows[:4]):
        ry0 = ry_start + idx * (row_h + row_gap)
        ry1 = ry0 + row_h
        ex_name = _clean(rdata.get("name", ""))
        band_txt = _clean(rdata.get("band", ""))
        reps_txt = _clean(rdata.get("reps", ""))
        tempo_txt = _clean(rdata.get("tempo", ""))
        peak_txt = _clean(rdata.get("peak", ""))
        peak_sub = _clean(rdata.get("peak_sub", ""))
        tot_txt = _clean(rdata.get("total", ""))
        delta_txt = _clean(rdata.get("delta", ""))
        delta_tone = str(rdata.get("delta_tone", "green")).lower()

        is_active = active_row == idx
        is_done = (active_row == -1) or (active_row > idx)

        if is_active:
            r_bg = (52, 38, 25, 255)
            r_bd = (240, 114, 34, 255)
            r_bw = 3
        elif is_done:
            r_bg = (23, 39, 34, 255)
            r_bd = (48, 98, 76, 255)
            r_bw = 2
        else:
            r_bg = (18, 25, 36, 255)
            r_bd = (38, 50, 68, 255)
            r_bw = 1

        draw.rounded_rectangle([rx0 + 24, ry0, rx1 - 24, ry1], radius=18, fill=r_bg, outline=r_bd, width=r_bw)
        if is_active:
            draw.rounded_rectangle([rx0 + 24, ry0, rx0 + 38, ry1], radius=7, fill=(240, 114, 34, 255))
        elif is_done:
            draw.rounded_rectangle([rx0 + 24, ry0, rx0 + 34, ry1], radius=5, fill=(46, 158, 102, 255))

        txt_alpha = 255 if (is_active or is_done) else 185
        f_rname = load_apple_font("card_title", 40, text=ex_name)
        f_rsub = load_apple_font("card_subtitle", 26, text=band_txt + tempo_txt + peak_sub)
        f_rval = load_apple_font("hero_title", 39, text=reps_txt + peak_txt + tot_txt)
        f_rdelta = load_apple_font("section_header", 26, text=delta_txt)

        draw.text((col_x[0] + 12, ry0 + 34), ex_name, font=f_rname, fill=(250, 252, 255, txt_alpha))
        draw.text((col_x[0] + 12, ry0 + 96), band_txt, font=f_rsub, fill=(186, 200, 218, txt_alpha))

        draw.text((col_x[1], ry0 + 36), reps_txt, font=f_rval, fill=(245, 247, 250, txt_alpha))
        if tempo_txt:
            draw.text((col_x[1], ry0 + 96), tempo_txt, font=f_rsub, fill=(168, 184, 204, txt_alpha))

        peak_col = (255, 174, 76, txt_alpha) if is_active else (238, 202, 146, txt_alpha)
        draw.text((col_x[2], ry0 + 36), peak_txt, font=f_rval, fill=peak_col)
        if peak_sub:
            draw.text((col_x[2], ry0 + 96), peak_sub, font=f_rsub, fill=(168, 184, 204, txt_alpha))

        draw.text((col_x[3], ry0 + 36), tot_txt, font=f_rval, fill=(248, 250, 252, txt_alpha))

        if delta_txt:
            pill_fill = (35, 128, 84, 255) if delta_tone == "green" else ((196, 98, 28, 255) if delta_tone == "amber" else (52, 82, 126, 255))
            # Wrap delta_txt into at most 2 lines inside max width 650px
            max_dw = (rx1 - 44) - col_x[4]
            d_words = delta_txt.split()
            d_lines: list[str] = []
            cur_d = ""
            for dw in d_words:
                cand = f"{cur_d} {dw}".strip() if cur_d else dw
                bb = draw.textbbox((0, 0), cand, font=f_rdelta)
                if (bb[2] - bb[0]) <= max_dw - 32:
                    cur_d = cand
                else:
                    if cur_d:
                        d_lines.append(cur_d)
                    cur_d = dw
            if cur_d:
                d_lines.append(cur_d)
            d_lines = d_lines[:2]
            ph = 24 + len(d_lines) * 34
            py0 = ry0 + (row_h - ph) // 2
            draw.rounded_rectangle([col_x[4], py0, rx1 - 44, py0 + ph], radius=12, fill=pill_fill)
            for l_i, dl_str in enumerate(d_lines):
                draw.text((col_x[4] + 16, py0 + 11 + l_i * 34), dl_str, font=f_rdelta, fill=(252, 252, 250, 255))

    # --- CARD C: BOTTOM WARM-PARCHMENT AI BIOMECHANICS COACH SCORECARD (y=1414..2104) ---
    cy0, cy1 = 1414, 2104
    coach_accent = COLOR_FOREST_GREEN if active_row == -1 else COLOR_CRIMSON
    draw_vintage_card(
        img,
        (rx0, cy0, rx1, cy1),
        accent_side="left",
        radius=24,
        accent_color=coach_accent,
        accent_width=18,
        bg_alpha=255,
    )
    draw = ImageDraw.Draw(img)

    coach_pill = _pick("coach_pill", "GEMINI AI BIOMECHANICS COACH · LIVE KINEMATIC AUDIT")
    fix_label = _pick("fix_label", "FIXED SINCE MONDAY NOV 16")
    fix_title = _pick("fix_title", "0° Neutral Gaze & Stacked Lockout")
    fix_detail = _pick("fix_detail", "AirPods audio cues eliminated 45° neck peeks and +7.6° lumbar lean-back.")
    cue_label = _pick("cue_label", "NEXT MICRO-CUE TO BANK")
    cue_title = _pick("cue_title", "Retract Lats ('Proud Chest') at Lockout")
    cue_detail = _pick("cue_detail", "Trims ~12° upper-thoracic rounding on heavy 309-333 lb pulls.")

    f_cpill = load_apple_font("section_header", 25, text=coach_pill + fix_label + cue_label)
    f_ctitle = load_apple_font("card_title", 38, text=fix_title + cue_title)
    f_cdet = load_apple_font("card_subtitle", 31, text=fix_detail + cue_detail)

    def _wrap_coach(txt: str, fnt: Any, max_w: int) -> list[str]:
        out_l: list[str] = []
        cur = ""
        for wd in txt.split():
            cand = f"{cur} {wd}".strip() if cur else wd
            bb = draw.textbbox((0, 0), cand, font=fnt)
            if (bb[2] - bb[0]) <= max_w:
                cur = cand
            else:
                if cur:
                    out_l.append(cur)
                cur = wd
        if cur:
            out_l.append(cur)
        return out_l[:2]

    tx = rx0 + 52
    max_cw = (rx1 - 48) - tx

    cpb = draw.textbbox((0, 0), coach_pill, font=f_cpill)
    cpw = (cpb[2] - cpb[0]) + 32
    draw.rounded_rectangle([tx, cy0 + 26, tx + cpw, cy0 + 68], radius=9, fill=COLOR_ESPRESSO_INK)
    draw.text((tx + 16, cy0 + 32), coach_pill, font=f_cpill, fill=(252, 249, 242, 255))

    # Section 1: Fixed Since Monday
    b1_y = cy0 + 92
    flb = draw.textbbox((0, 0), fix_label, font=f_cpill)
    flw = (flb[2] - flb[0]) + 28
    draw.rounded_rectangle([tx, b1_y, tx + flw, b1_y + 40], radius=8, fill=COLOR_FOREST_GREEN)
    draw.text((tx + 14, b1_y + 6), fix_label, font=f_cpill, fill=(252, 252, 250, 255))
    draw.text((tx, b1_y + 50), fix_title, font=f_ctitle, fill=COLOR_ESPRESSO_INK)
    for li, dline in enumerate(_wrap_coach(fix_detail, f_cdet, max_cw)):
        draw.text((tx, b1_y + 102 + li * 40), dline, font=f_cdet, fill=COLOR_UMBER_INK)

    # Divider
    div_y = cy0 + 378
    draw.line([(tx, div_y), (rx1 - 48, div_y)], fill=(205, 194, 176, 255), width=2)

    # Section 2: Next Micro-Cue
    b2_y = div_y + 22
    clb = draw.textbbox((0, 0), cue_label, font=f_cpill)
    clw = (clb[2] - clb[0]) + 28
    draw.rounded_rectangle([tx, b2_y, tx + clw, b2_y + 40], radius=8, fill=COLOR_CRIMSON)
    draw.text((tx + 14, b2_y + 6), cue_label, font=f_cpill, fill=(252, 252, 250, 255))
    draw.text((tx, b2_y + 50), cue_title, font=f_ctitle, fill=COLOR_ESPRESSO_INK)
    for li, dline in enumerate(_wrap_coach(cue_detail, f_cdet, max_cw)):
        draw.text((tx, b2_y + 102 + li * 40), dline, font=f_cdet, fill=COLOR_UMBER_INK)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png


def render_biomechanical_vector_overlay(
    ov: dict[str, Any],
    out_png: Path,
    lang: str = "en",
    canvas_size: tuple[int, int] = (1080, 1920),
) -> Path:
    """
    Render an anti-aliased 2x-supersampled biomechanical posture vector overlay with:
    - Dashed green ideal/target alignment polyline (`target_pts`)
    - Solid amber/crimson actual posture polyline (`actual_pts`)
    - Optional degree arc (`arc`: {"center": [x, y], "radius": r, "start_deg": a0, "end_deg": a1})
    - Compact floating Warm Vintage Parchment callout pill (`label_pos`: [x, y])
    """
    w, h = canvas_size
    ss = 2
    hi = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi)

    green_col = (42, 168, 96, 235)
    amber_col = (224, 78, 46, 240)
    halo_col = (18, 16, 14, 150)

    def _draw_dashed_polyline(pts: list[list[float]], color: tuple[int, int, int, int], width_px: int = 8, dash_px: int = 24, gap_px: int = 16) -> None:
        for i in range(len(pts) - 1):
            x0, y0 = float(pts[i][0]) * ss, float(pts[i][1]) * ss
            x1, y1 = float(pts[i + 1][0]) * ss, float(pts[i + 1][1]) * ss
            seg_len = math.hypot(x1 - x0, y1 - y0)
            if seg_len < 1.0:
                continue
            ux, uy = (x1 - x0) / seg_len, (y1 - y0) / seg_len
            d = 0.0
            while d < seg_len:
                d_end = min(seg_len, d + dash_px)
                p0 = (x0 + ux * d, y0 + uy * d)
                p1 = (x0 + ux * d_end, y0 + uy * d_end)
                hd.line([p0, p1], fill=halo_col, width=width_px + 6)
                hd.line([p0, p1], fill=color, width=width_px)
                d += dash_px + gap_px

    def _draw_solid_polyline(pts: list[list[float]], color: tuple[int, int, int, int], width_px: int = 9) -> None:
        for i in range(len(pts) - 1):
            p0 = (float(pts[i][0]) * ss, float(pts[i][1]) * ss)
            p1 = (float(pts[i + 1][0]) * ss, float(pts[i + 1][1]) * ss)
            hd.line([p0, p1], fill=halo_col, width=width_px + 6)
            hd.line([p0, p1], fill=color, width=width_px)

    target_pts = ov.get("target_pts") or []
    actual_pts = ov.get("actual_pts") or []
    arc_cfg = ov.get("arc")

    if arc_cfg and isinstance(arc_cfg, dict):
        cx, cy = float(arc_cfg["center"][0]) * ss, float(arc_cfg["center"][1]) * ss
        r = float(arc_cfg.get("radius", 140)) * ss
        a0, a1 = float(arc_cfg["start_deg"]), float(arc_cfg["end_deg"])
        hd.arc([cx - r, cy - r, cx + r, cy + r], start=a0, end=a1, fill=halo_col, width=12)
        hd.arc([cx - r, cy - r, cx + r, cy + r], start=a0, end=a1, fill=(255, 204, 64, 240), width=7)

    if len(target_pts) >= 2:
        _draw_dashed_polyline(target_pts, green_col, width_px=8)
    if len(actual_pts) >= 2:
        _draw_solid_polyline(actual_pts, amber_col, width_px=9)

    joint_pts = ov.get("joint_pts") or (actual_pts[:1] if actual_pts else target_pts[:1])
    for jp in joint_pts:
        jx, jy = float(jp[0]) * ss, float(jp[1]) * ss
        jr = 13
        hd.ellipse([jx - jr - 4, jy - jr - 4, jx + jr + 4, jy + jr + 4], fill=halo_col)
        hd.ellipse([jx - jr, jy - jr, jx + jr, jy + jr], fill=(252, 249, 242, 255), outline=amber_col, width=5)

    img = hi.resize((w, h), Image.Resampling.LANCZOS)

    is_ru = (lang or "en").lower() in ("ru", "ua", "uk")
    lbl_top = strip_unicode_emojis((ov.get("label_ru") if is_ru else None) or ov.get("label", "")).replace("➔", "->").replace("→", "->")
    lbl_sub = strip_unicode_emojis((ov.get("sublabel_ru") if is_ru else None) or ov.get("sublabel", "")).replace("➔", "->").replace("→", "->")
    if lbl_top:
        f_top = load_apple_font("section_header", 24, text=lbl_top)
        f_sub = load_apple_font("card_subtitle", 21, text=lbl_sub)
        dm = ImageDraw.Draw(img)
        b1 = dm.textbbox((0, 0), lbl_top, font=f_top)
        b2 = dm.textbbox((0, 0), lbl_sub, font=f_sub) if lbl_sub else (0, 0, 0, 0)
        bw = max(b1[2] - b1[0], b2[2] - b2[0]) + 48
        bh = (86 if lbl_sub else 52)
        lx, ly = ov.get("label_pos", [48, 520])
        bx0 = max(24, min(w - bw - 24, int(lx)))
        by0 = max(340, min(h - bh - 420, int(ly)))
        draw_vintage_card(
            img,
            (bx0, by0, bx0 + bw, by0 + bh),
            accent_side="left",
            radius=14,
            accent_color=COLOR_FOREST_GREEN if not actual_pts else COLOR_CRIMSON,
            accent_width=9,
            bg_alpha=224,
        )
        dm = ImageDraw.Draw(img)
        dm.text((bx0 + 30, by0 + 11), lbl_top, font=f_top, fill=COLOR_ESPRESSO_INK)
        if lbl_sub:
            dm.text((bx0 + 30, by0 + 45), lbl_sub, font=f_sub, fill=COLOR_UMBER_INK)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG", compress_level=1)
    return out_png




def _align_bilingual_sentence_pairs(
    clean_spoken: str,
    clean_primary: str,
    *,
    max_chars: int,
    total_dur_s: float,
) -> list[tuple[str, str]]:
    """
    Align `clean_spoken` and `clean_primary` into `(spoken_page, primary_page)` pairs locked strictly
    to matching sentence boundaries (`[.!?…]+`) first so Line 1 and Line 2 ALWAYS translate the SAME
    clause and never emit a 1.4s mismatched orphan flash page.
    """
    single_sent_cap = max(max_chars + 16, int(round(max_chars * 1.68)))
    if len(clean_primary) <= single_sent_cap and len(clean_spoken) <= single_sent_cap:
        sp_sents = _split_into_sentences(clean_spoken)
        tr_sents = _split_into_sentences(clean_primary)
        # Keep single-sentence <= ~81-char cards intact (2 crisp wrapped lines), while still paginating
        # 2-sentence utterances totaling > max_chars (like Cut 35's 50+39 chars) into 2 sentence-aligned pages!
        if len(sp_sents) <= 1 or len(tr_sents) <= 1 or (len(clean_primary) <= max_chars and len(clean_spoken) <= max_chars):
            return [(clean_spoken, clean_primary)]

    sp_sents = _split_into_sentences(clean_spoken)
    tr_sents = _split_into_sentences(clean_primary)

    raw_pairs: list[tuple[str, str]] = []
    if len(sp_sents) == len(tr_sents) and len(sp_sents) >= 1:
        raw_pairs = list(zip(sp_sents, tr_sents))
    elif len(sp_sents) >= 2 and len(tr_sents) >= 2:
        m = min(len(sp_sents), len(tr_sents))
        sp_grouped = _split_text_into_n_aligned_parts(clean_spoken, m)
        tr_grouped = _split_text_into_n_aligned_parts(clean_primary, m)
        raw_pairs = list(zip(sp_grouped, tr_grouped))
    else:
        raw_pairs = [(clean_spoken, clean_primary)]

    # Sub-split any individual sentence pair whose tier exceeds single_sent_cap (~81 chars for max_chars=48)
    split_pairs: list[tuple[str, str]] = []
    for sp_u, tr_u in raw_pairs:
        max_len = max(len(sp_u), len(tr_u))
        if max_len <= single_sent_cap:
            split_pairs.append((sp_u, tr_u))
        else:
            k = max(2, math.ceil(max_len / max(1, int(round(max_chars * 1.42)))))
            pref_p: str | None = None
            if k == 2:
                both_comma = ("," in sp_u and "," in tr_u)
                both_dash = bool(re.search(r"[\u2014\u2013]", sp_u) and re.search(r"[\u2014\u2013]", tr_u))
                if both_comma and both_dash:
                    # Pick whichever punctuation sits closer to the 50% midpoint across BOTH languages
                    sp_c = min(abs(m.end() - len(sp_u) / 2.0) for m in re.finditer(r",\s+", sp_u)) if re.search(r",\s+", sp_u) else 1e9
                    tr_c = min(abs(m.end() - len(tr_u) / 2.0) for m in re.finditer(r",\s+", tr_u)) if re.search(r",\s+", tr_u) else 1e9
                    sp_d = min(abs(m.end() - len(sp_u) / 2.0) for m in re.finditer(r"[\u2014\u2013]+\s*", sp_u))
                    tr_d = min(abs(m.end() - len(tr_u) / 2.0) for m in re.finditer(r"[\u2014\u2013]+\s*", tr_u))
                    pref_p = "comma" if (sp_c + tr_c) <= (sp_d + tr_d) else "dash"
                elif both_dash:
                    pref_p = "dash"
                elif both_comma:
                    pref_p = "comma"
            sp_sub = _split_single_sentence_balanced(sp_u, k, prefer_punct=pref_p)
            tr_sub = _split_single_sentence_balanced(tr_u, len(sp_sub), prefer_punct=pref_p)
            if len(tr_sub) != len(sp_sub):
                k_eff = min(len(sp_sub), len(tr_sub))
                sp_sub = _split_single_sentence_balanced(sp_u, k_eff)
                tr_sub = _split_single_sentence_balanced(tr_u, k_eff)
            split_pairs.extend(zip(sp_sub, tr_sub))

    if len(split_pairs) <= 1:
        return split_pairs

    # Merge adjacent short sentence pairs that fit comfortably <= max_chars OR prevent < 1.8s flash pages
    tot_words = max(1, sum(max(1, len(tr.split())) for _sp, tr in split_pairs))
    merged_pairs: list[tuple[str, str]] = []
    for sp_u, tr_u in split_pairs:
        if not merged_pairs:
            merged_pairs.append((sp_u, tr_u))
            continue
        prev_sp, prev_tr = merged_pairs[-1]
        cand_sp = f"{prev_sp} {sp_u}".strip()
        cand_tr = f"{prev_tr} {tr_u}".strip()
        est_prev_dur = total_dur_s * (max(1, len(prev_tr.split())) / tot_words)
        est_cur_dur = total_dur_s * (max(1, len(tr_u.split())) / tot_words)
        both_compact = len(cand_sp) <= max_chars and len(cand_tr) <= max_chars
        flash_guard = (
            total_dur_s >= 3.6
            and min(est_prev_dur, est_cur_dur) < 1.8
            and max(len(cand_sp), len(cand_tr)) <= int(round(max_chars * 1.85))
        )
        if both_compact or flash_guard:
            merged_pairs[-1] = (cand_sp, cand_tr)
        else:
            merged_pairs.append((sp_u, tr_u))
    return merged_pairs


def _expand_auto_paginated_sub_items(ov: dict) -> list[dict]:
    """Expand single-item translation_subtitle overlays exceeding max_chars_per_page into sentence-aligned pages."""
    if "pages" in ov:
        return list(ov["pages"])

    max_chars = int(ov.get("max_chars_per_page", DEFAULT_SPEECH_MAX_CHARS_PER_PAGE))
    raw_spoken = str(ov.get("spoken") or "")
    spoken_is_cyr = bool(re.search(r"[\u0400-\u04FF]", raw_spoken))
    spoken_lang = str(ov.get("spoken_lang") or ("ru" if spoken_is_cyr else "en"))
    clean_spoken = sanitize_whisper_spoken_text(raw_spoken, spoken_lang=spoken_lang)

    ov_base = dict(ov)
    if raw_spoken:
        ov_base["spoken"] = clean_spoken

    primary_text = (
        (ov_base.get("russian") or ov_base.get("translation", ""))
        if spoken_lang == "en"
        else (ov_base.get("english") or ov_base.get("translation", ""))
    )
    clean_primary = strip_unicode_emojis(primary_text).strip()
    if len(clean_primary) <= max_chars and len(clean_spoken) <= max(max_chars + 10, int(round(max_chars * 1.25))):
        return [ov_base]

    start_s = float(ov_base["start_s"])
    total_dur_s = float(ov_base["dur_s"])
    timed_phrases = ov_base.get("timed_phrases")
    base_stem = Path(ov_base.get("file", "sub.png")).stem

    if clean_spoken and clean_primary:
        aligned_pairs = _align_bilingual_sentence_pairs(
            clean_spoken,
            clean_primary,
            max_chars=max_chars,
            total_dur_s=total_dur_s,
        )
        if len(aligned_pairs) <= 1:
            return [ov_base]
        n_pages = len(aligned_pairs)
        spoken_parts = [p[0] for p in aligned_pairs]
        primary_parts = [p[1] for p in aligned_pairs]

        # Compute word-proportional or timed_phrases-snapped page timings for `primary_parts`
        word_counts = [max(1, len(p.split()) + len(s.split())) for s, p in aligned_pairs]
        tot_w = max(1, sum(word_counts))
        pages = []
        norm_phrases = _normalize_timed_phrases_for_window(timed_phrases, start_s, total_dur_s)
        if len(norm_phrases) >= n_pages:
            # Reuse paginate_speech_segments phrase-snapping when phrase timestamps are explicitly supplied
            probe_pages = paginate_speech_segments(
                " ".join(primary_parts),
                start_s=start_s,
                total_dur_s=total_dur_s,
                max_chars_per_page=max(12, max(len(x) for x in primary_parts)),
                timed_phrases=timed_phrases,
            )
            if len(probe_pages) == n_pages:
                pages = [
                    {"text": primary_parts[i], "start_s": probe_pages[i]["start_s"], "dur_s": probe_pages[i]["dur_s"]}
                    for i in range(n_pages)
                ]
        if not pages:
            cur_st = round(start_s, 2)
            alloc = 0.0
            for i, wc in enumerate(word_counts):
                if i == n_pages - 1:
                    d_i = max(0.4, round(total_dur_s - alloc, 2))
                else:
                    d_i = max(0.8, round(total_dur_s * (wc / tot_w), 2))
                    alloc = round(alloc + d_i, 2)
                pages.append({"text": primary_parts[i], "start_s": cur_st, "dur_s": d_i})
                cur_st = round(cur_st + d_i, 2)
    else:
        driver_text = clean_primary if clean_primary else clean_spoken
        pages = paginate_speech_segments(
            driver_text,
            start_s=start_s,
            total_dur_s=total_dur_s,
            max_chars_per_page=max_chars,
            timed_phrases=timed_phrases,
        )
        if len(pages) <= 1:
            return [ov_base]
        n_pages = len(pages)
        spoken_parts = ([pg["text"] for pg in pages] if not clean_primary else [""] * n_pages)
        primary_parts = ([pg["text"] for pg in pages] if clean_primary else [""] * n_pages)

    # If secondary language also exists (e.g. spoken_lang == "es"), paginate or slice proportionally
    secondary_ru = ov_base.get("russian") or ov_base.get("translation_ru") or ""
    ru_parts = (
        _split_text_into_n_aligned_parts(secondary_ru, n_pages)
        if secondary_ru and spoken_lang not in ("en", "ru")
        else []
    )

    expanded: list[dict] = []
    for idx, pg in enumerate(pages):
        item = dict(ov_base)
        item["file"] = f"{base_stem}_p{idx + 1:02d}.png"
        item["start_s"] = pg["start_s"]
        item["dur_s"] = pg["dur_s"]
        if clean_spoken:
            item["spoken"] = spoken_parts[idx]
        p_txt = primary_parts[idx]
        if spoken_lang == "en":
            item["russian"] = p_txt
            item["translation"] = p_txt
        elif spoken_lang == "ru":
            item["english"] = p_txt
            item["translation"] = p_txt
        else:
            item["english"] = p_txt
            item["translation"] = p_txt
            if ru_parts:
                item["russian"] = ru_parts[min(idx, len(ru_parts) - 1)]
        expanded.append(item)
    return expanded


def _load_still_image_rgb(source_image: Path) -> Image.Image:
    """Open any still (`.jpg`, `.png`, `.heic`, etc.) with EXIF orientation applied (using `sips` fallback for `.HEIC`)."""
    try:
        with Image.open(source_image) as im:
            transposed = ImageOps.exif_transpose(im)
            return transposed.convert("RGB")
    except Exception:
        sips_bin = find_binary("sips", required=False)
        if sips_bin and source_image.exists():
            with tempfile.TemporaryDirectory(prefix="agvs_polaroid_heic_") as td:
                tmp_jpg = Path(td) / "conv.jpg"
                subprocess.run(
                    [sips_bin, "-s", "format", "jpeg", str(source_image), "--out", str(tmp_jpg)],
                    capture_output=True,
                    check=True,
                )
                with Image.open(tmp_jpg) as im2:
                    return ImageOps.exif_transpose(im2).convert("RGB")
        raise


INSET_CARD_STYLES: tuple[str, ...] = (
    "floating_glass",
    "film_strip",
    "editorial_print",
    "polaroid",
)


def render_polaroid_popin_card(
    source_image: Path | str,
    out_png: Path | str,
    *,
    caption: str = "",
    position: str = "top_right",
    angle_deg: float | None = None,
    width_ratio: float = 0.30,
    canvas_size: tuple[int, int] = (3840, 2160),
    auto_polish: bool = True,
    card_style: str = "polaroid",
) -> Path:
    """Render a varied-style inset snapshot card on a full-frame RGBA canvas (`V2`).

    Supports 4 distinct non-repetitive presentation styles (`card_style`):
      - `"floating_glass"`: Upright (`0°`) smoked-obsidian glass bezel with thin warm-gold rim & sans-serif caption.
      - `"film_strip"`: Matte charcoal 35mm cinema sprocket frame (`±1.5°`) with amber `35MM · AGVS ARCHIVE` edge code.
      - `"editorial_print"`: Upright (`0°`) gallery fine-art linen matte with crimson/espresso double hairline rule.
      - `"polaroid"`: Classic slanted (`±3.2°`) cream instant snapshot with script caption chin.
    """
    src_p = Path(source_image).expanduser().resolve()
    out_p = Path(out_png).expanduser().resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    style_norm = str(card_style or "polaroid").strip().lower()
    if style_norm not in INSET_CARD_STYLES:
        style_norm = "polaroid"

    if auto_polish and src_p.exists() and src_p.suffix.lower() != ".png":
        from agvs_core.still_choreography import ensure_polished_movie_still

        src_p = ensure_polished_movie_still(src_p, out_p.parent, crop_to_16x9=True)

    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    scale_k = cw / 3840.0
    photo_rgb = _load_still_image_rgb(src_p)
    pw_raw, ph_raw = photo_rgb.size
    aspect = max(0.62, min(1.78, pw_raw / max(1.0, float(ph_raw))))

    card_w = max(int(480 * scale_k), int(round(cw * max(0.18, min(0.42, float(width_ratio))))))
    clean_cap = sanitize_v2_badge_text(strip_unicode_emojis(caption or "")).strip()

    if style_norm == "floating_glass":
        pad_side = max(10, int(round(18 * scale_k)))
        top_pad = pad_side
        chin_h = max(24, int(round((78 if clean_cap else 20) * scale_k)))
        corner_r = max(10, int(round(22 * scale_k)))
    elif style_norm == "film_strip":
        pad_side = max(12, int(round(24 * scale_k)))
        top_pad = max(22, int(round(46 * scale_k)))
        chin_h = max(38, int(round((88 if clean_cap else 50) * scale_k)))
        corner_r = max(4, int(round(8 * scale_k)))
    elif style_norm == "editorial_print":
        pad_side = max(14, int(round(26 * scale_k)))
        top_pad = pad_side
        chin_h = max(32, int(round((86 if clean_cap else 32) * scale_k)))
        corner_r = max(2, int(round(4 * scale_k)))
    else:
        pad_side = max(14, int(round(28 * scale_k)))
        top_pad = pad_side
        chin_h = max(44, int(round((112 if clean_cap else 64) * scale_k)))
        corner_r = max(4, int(round(8 * scale_k)))

    inner_w = max(120, card_w - 2 * pad_side)
    inner_h = max(120, int(round(inner_w / aspect)))
    max_inner_h = int(round(ch * 0.56))
    if inner_h > max_inner_h:
        inner_h = max_inner_h
        inner_w = max(120, int(round(inner_h * aspect)))
        card_w = inner_w + 2 * pad_side
    card_h = top_pad + inner_h + chin_h

    fitted = ImageOps.fit(photo_rgb, (inner_w, inner_h), method=Image.Resampling.LANCZOS)

    margin_pad = max(48, int(round(96 * scale_k)))
    local_w = card_w + 2 * margin_pad
    local_h = card_h + 2 * margin_pad

    shadow_layer = Image.new("RGBA", (local_w, local_h), (0, 0, 0, 0))
    s_draw = ImageDraw.Draw(shadow_layer)
    sh_dx = max(5, int(round(12 * scale_k)))
    sh_dy = max(8, int(round(18 * scale_k)))
    s_draw.rounded_rectangle(
        (margin_pad + sh_dx, margin_pad + sh_dy, margin_pad + card_w + sh_dx, margin_pad + card_h + sh_dy),
        radius=corner_r,
        fill=(10, 8, 7, 155 if style_norm in ("floating_glass", "film_strip") else 138),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(6, int(round(22 * scale_k)))))

    card_layer = Image.new("RGBA", (local_w, local_h), (0, 0, 0, 0))
    c_draw = ImageDraw.Draw(card_layer)
    img_x = margin_pad + pad_side
    img_y = margin_pad + top_pad

    if style_norm == "floating_glass":
        c_draw.rounded_rectangle(
            (margin_pad, margin_pad, margin_pad + card_w, margin_pad + card_h),
            radius=corner_r,
            fill=(20, 18, 17, 232),
            outline=(236, 184, 96, 220),
            width=max(1, int(round(3 * scale_k))),
        )
        card_layer.paste(fitted.convert("RGBA"), (img_x, img_y))
        c_draw.rectangle(
            (img_x - 1, img_y - 1, img_x + inner_w, img_y + inner_h),
            outline=(255, 248, 232, 90),
            width=max(1, int(round(1.5 * scale_k))),
        )
    elif style_norm == "film_strip":
        c_draw.rounded_rectangle(
            (margin_pad, margin_pad, margin_pad + card_w, margin_pad + card_h),
            radius=corner_r,
            fill=(20, 18, 17, 248),
            outline=(92, 76, 56, 230),
            width=max(1, int(round(2 * scale_k))),
        )
        card_layer.paste(fitted.convert("RGBA"), (img_x, img_y))
        c_draw.rectangle(
            (img_x - 1, img_y - 1, img_x + inner_w, img_y + inner_h),
            outline=(226, 168, 78, 165),
            width=max(1, int(round(2 * scale_k))),
        )
        # Draw 35mm sprocket perforations along top & bottom film rails
        sp_w = max(8, int(round(20 * scale_k)))
        sp_h = max(5, int(round(13 * scale_k)))
        sp_step = max(20, int(round(46 * scale_k)))
        sp_y_top = margin_pad + max(4, (top_pad - sp_h) // 2)
        sp_y_bot = img_y + inner_h + max(5, int(round(10 * scale_k)))
        for sx in range(img_x + int(round(8 * scale_k)), img_x + inner_w - sp_w, sp_step):
            c_draw.rounded_rectangle((sx, sp_y_top, sx + sp_w, sp_y_top + sp_h), radius=max(2, sp_h // 4), fill=(242, 236, 225, 215))
            if not clean_cap:
                c_draw.rounded_rectangle((sx, sp_y_bot, sx + sp_w, sp_y_bot + sp_h), radius=max(2, sp_h // 4), fill=(242, 236, 225, 215))
    elif style_norm == "editorial_print":
        c_draw.rounded_rectangle(
            (margin_pad, margin_pad, margin_pad + card_w, margin_pad + card_h),
            radius=corner_r,
            fill=(245, 240, 230, 252),
            outline=COLOR_CRIMSON,
            width=max(1, int(round(3 * scale_k))),
        )
        inset_r = max(3, int(round(8 * scale_k)))
        c_draw.rectangle(
            (margin_pad + inset_r, margin_pad + inset_r, margin_pad + card_w - inset_r, margin_pad + card_h - inset_r),
            outline=(186, 174, 156, 220),
            width=max(1, int(round(1.5 * scale_k))),
        )
        card_layer.paste(fitted.convert("RGBA"), (img_x, img_y))
        c_draw.rectangle(
            (img_x - 1, img_y - 1, img_x + inner_w, img_y + inner_h),
            outline=(68, 52, 44, 190),
            width=max(1, int(round(2 * scale_k))),
        )
    else:
        c_draw.rounded_rectangle(
            (margin_pad, margin_pad, margin_pad + card_w, margin_pad + card_h),
            radius=corner_r,
            fill=(250, 247, 240, 255),
            outline=COLOR_NEATLINE,
            width=max(1, int(round(2 * scale_k))),
        )
        card_layer.paste(fitted.convert("RGBA"), (img_x, img_y))
        c_draw.rectangle(
            (img_x - 1, img_y - 1, img_x + inner_w, img_y + inner_h),
            outline=(198, 189, 174, 255),
            width=max(1, int(round(2 * scale_k))),
        )

    if clean_cap:
        use_sans = style_norm in ("floating_glass", "film_strip", "editorial_print")
        font_role = "badge_title" if use_sans else "postcard_script"
        base_pt = 32 if use_sans else 40
        font_sz = max(14, int(round(base_pt * scale_k)))
        font = load_apple_font(font_role, font_sz, text=clean_cap)
        max_txt_w = inner_w - int(round(14 * scale_k))
        bbox = c_draw.textbbox((0, 0), clean_cap, font=font)
        while (bbox[2] - bbox[0]) > max_txt_w and font_sz > max(11, int(round(20 * scale_k))):
            font_sz -= 2
            font = load_apple_font(font_role, font_sz, text=clean_cap)
            bbox = c_draw.textbbox((0, 0), clean_cap, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = margin_pad + (card_w - tw) // 2
        ty = img_y + inner_h + max(4, (chin_h - th) // 2) - bbox[1]
        txt_fill = (250, 244, 228, 255) if style_norm in ("floating_glass", "film_strip") else COLOR_ESPRESSO_INK
        c_draw.text((tx, ty), clean_cap, font=font, fill=txt_fill)

    combined = Image.alpha_composite(shadow_layer, card_layer)
    pos_norm = (position or "top_right").strip().lower()
    if angle_deg is not None:
        eff_angle = float(angle_deg)
    elif style_norm in ("floating_glass", "editorial_print"):
        eff_angle = 0.0
    elif style_norm == "film_strip":
        eff_angle = -1.5 if "right" in pos_norm else 1.5
    else:
        eff_angle = -3.2 if "right" in pos_norm else 3.2
    rotated = combined.rotate(eff_angle, resample=Image.Resampling.BICUBIC, expand=True)

    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    rw, rh = rotated.size
    safe_x = int(round(cw * 0.045))
    safe_y = int(round(ch * 0.055))
    if "left" in pos_norm:
        px = safe_x - margin_pad // 2
    else:
        px = cw - rw - safe_x + margin_pad // 2
    if "bottom" in pos_norm:
        py = ch - rh - safe_y + margin_pad // 2
    else:
        py = safe_y - margin_pad // 2

    px = max(0, min(cw - rw, px))
    py = max(0, min(ch - rh, py))
    canvas.alpha_composite(rotated, (px, py))
    canvas.save(out_p, "PNG")
    return out_p


def render_pointer_callout_badge(
    title: str,
    subtitle: str,
    out_png: Path,
    *,
    target_xy: tuple[float, float] | list[float] = (0.55, 0.45),
    position: str = "top_left",
    accent_color: tuple[int, int, int, int] = COLOR_CRIMSON,
    target_ring: bool = True,
    target_radius_px: int = 56,
    kicker: str = "",
    canvas_size: tuple[int, int] = (3840, 2160),
) -> Path:
    """
    Render a 4K transparent Warm Vintage Parchment callout card connected by a high-contrast
    double-stroked vector pointer arrow (and optional target ring) to normalized `target_xy` (`0..1`).
    Solves "riding past an unremarkable-looking landmark/sign/wildlife without viewers knowing where to look".
    """
    out_p = Path(out_png)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    cw, ch = int(canvas_size[0]), int(canvas_size[1])
    sc = cw / 3840.0

    clean_kicker = strip_unicode_emojis(kicker)
    clean_title = sanitize_v2_badge_text(strip_unicode_emojis(title))
    clean_sub = sanitize_v2_badge_text(strip_unicode_emojis(subtitle))

    title_pt = max(22, int(round(48 * sc)))
    sub_pt = max(18, int(round(38 * sc)))
    f_kick = load_apple_font("section_header", max(18, int(round(34 * sc))), text=clean_kicker) if clean_kicker else None
    f_title = _load_font(title_pt, bold=True, text=clean_title)
    f_sub = _load_font(sub_pt, bold=False, text=clean_sub) if clean_sub else None

    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)

    margin_x = int(round(108 * sc))
    margin_y = int(round(96 * sc))
    pad_x = int(round(44 * sc))
    stripe_w = max(8, int(round(16 * sc)))
    max_bw = max(int(round(920 * sc)), min(int(round(2360 * sc)), cw - 2 * margin_x))
    max_text_w = max(240, max_bw - (pad_x * 2 + stripe_w + int(round(18 * sc))))

    while title_pt > max(18, int(round(32 * sc))) and d.textlength(clean_title, font=f_title) > max_text_w:
        title_pt -= 2
        f_title = _load_font(title_pt, bold=True, text=clean_title)

    sub_lines: list[str] = []
    if f_sub and clean_sub:
        while sub_pt > max(16, int(round(30 * sc))) and d.textlength(clean_sub, font=f_sub) > max_text_w * 1.45:
            sub_pt -= 2
            f_sub = _load_font(sub_pt, bold=False, text=clean_sub)
        sub_lines = _wrap_balanced_card_lines(clean_sub, f_sub, d, max_text_w) or [clean_sub]

    widths = [d.textlength(clean_title, font=f_title)]
    if f_kick and clean_kicker:
        widths.append(d.textlength(clean_kicker, font=f_kick))
    if f_sub and sub_lines:
        widths.extend(d.textlength(ln, font=f_sub) for ln in sub_lines)

    bw = min(max_bw, int(round(max(widths) + pad_x * 2 + stripe_w + 18 * sc)))
    base_bh = 224 if (f_kick and sub_lines) else (176 if (f_kick or sub_lines) else 126)
    extra_sub_h = max(0, len(sub_lines) - 1) * 46
    bh = int(round((base_bh + extra_sub_h) * sc))

    pos_norm = (position or "top_left").strip().lower()
    bx = (cw - bw - margin_x) if "right" in pos_norm else margin_x
    by = (ch - bh - int(round(260 * sc))) if "bottom" in pos_norm else margin_y

    tx = max(int(round(40 * sc)), min(cw - int(round(40 * sc)), int(round(float(target_xy[0]) * cw))))
    ty = max(int(round(40 * sc)), min(ch - int(round(40 * sc)), int(round(float(target_xy[1]) * ch))))

    # Anchor arrow start on nearest edge of callout box toward target `(tx, ty)`
    cx_box, cy_box = bx + bw * 0.5, by + bh * 0.5
    dx, dy = tx - cx_box, ty - cy_box
    if abs(dy) * bw >= abs(dx) * bh:
        ax0 = int(round(max(bx + 36 * sc, min(bx + bw - 36 * sc, cx_box + dx * 0.35))))
        ay0 = (by + bh + int(round(6 * sc))) if dy >= 0 else (by - int(round(6 * sc)))
    else:
        ax0 = (bx + bw + int(round(6 * sc))) if dx >= 0 else (bx - int(round(6 * sc)))
        ay0 = int(round(max(by + 28 * sc, min(by + bh - 28 * sc, cy_box + dy * 0.35))))

    ring_r = int(round(target_radius_px * sc)) if target_ring else 0
    dist = math.hypot(tx - ax0, ty - ay0)
    if dist > max(24.0 * sc, ring_r + 16.0 * sc):
        ux, uy = (tx - ax0) / dist, (ty - ay0) / dist
        stop_off = (ring_r + 10.0 * sc) if target_ring else (6.0 * sc)
        ax1 = tx - ux * stop_off
        ay1 = ty - uy * stop_off

        # Parchment halo under-stroke + accent arrow shaft
        d.line([(ax0, ay0), (ax1, ay1)], fill=(244, 239, 230, 235), width=max(6, int(round(14 * sc))))
        d.line([(ax0, ay0), (ax1, ay1)], fill=accent_color, width=max(4, int(round(8 * sc))))

        # Filled arrowhead triangle
        head_len = 34.0 * sc
        head_half_w = 18.0 * sc
        px_n, py_n = -uy, ux
        bx_h = ax1 - ux * head_len
        by_h = ay1 - uy * head_len
        tri_outer = [
            (ax1 + ux * 4 * sc, ay1 + uy * 4 * sc),
            (bx_h + px_n * (head_half_w + 4 * sc), by_h + py_n * (head_half_w + 4 * sc)),
            (bx_h - px_n * (head_half_w + 4 * sc), by_h - py_n * (head_half_w + 4 * sc)),
        ]
        tri_inner = [
            (ax1, ay1),
            (bx_h + px_n * head_half_w, by_h + py_n * head_half_w),
            (bx_h - px_n * head_half_w, by_h - py_n * head_half_w),
        ]
        d.polygon(tri_outer, fill=(244, 239, 230, 235))
        d.polygon(tri_inner, fill=accent_color)

    if target_ring and ring_r >= 12:
        d.ellipse([tx - ring_r - 3, ty - ring_r - 3, tx + ring_r + 3, ty + ring_r + 3], outline=(244, 239, 230, 230), width=max(3, int(round(10 * sc))))
        d.ellipse([tx - ring_r, ty - ring_r, tx + ring_r, ty + ring_r], outline=accent_color, width=max(2, int(round(6 * sc))))

    # Drop shadow + Warm Vintage Parchment card
    rad = max(10, int(round(22 * sc)))
    sh_off = max(4, int(round(9 * sc)))
    d.rounded_rectangle([bx + sh_off, by + sh_off, bx + bw + sh_off, by + bh + sh_off], radius=rad, fill=(28, 22, 18, 112))
    d.rounded_rectangle([bx, by, bx + bw, by + bh], radius=rad, fill=COLOR_PARCHMENT_FILL, outline=accent_color, width=max(2, int(round(4 * sc))))
    d.rounded_rectangle([bx, by, bx + stripe_w, by + bh], radius=max(6, rad // 2), fill=accent_color)

    tx_text = bx + stripe_w + pad_x - int(round(6 * sc))
    cy_text = by + int(round(24 * sc))
    if f_kick and clean_kicker:
        d.text((tx_text, cy_text), clean_kicker, font=f_kick, fill=accent_color)
        cy_text += int(round(52 * sc))
    d.text((tx_text, cy_text), clean_title, font=f_title, fill=COLOR_ESPRESSO_INK)
    cy_text += int(round(64 * sc))
    if f_sub and sub_lines:
        for s_ln in sub_lines:
            d.text((tx_text, cy_text), s_ln, font=f_sub, fill=COLOR_UMBER_INK)
            cy_text += int(round(46 * sc))

    canvas.save(out_p, "PNG")
    return out_p


def render_declarative_overlays(
    overlays_spec: list[dict],
    overlays_dir: Path,
    raw_dir: Path | None = None,
    skip_render: bool = False,
    edition: str | None = None,
    cuts_spec: list[dict] | None = None,
    hud_mode: str = "auto",
    hud_position: str = "bottom_right",
    hud_opacity: float = DEFAULT_HUD_OPACITY,
    canvas_size: tuple[int, int] = (3840, 2160),
    overlay_render_mode: str = "vector_graphics",
    hud_theme: str = "edge1040",
    hud_layout: str = "landscape",
) -> dict[str, list[dict]] | list[dict]:
    """Render declarative overlays (FilmCraft v0.21.1+ vector graphics on V2/V3 by default, or RGBA PNGs) and expand edition-specific timeline item lists."""
    overlays_dir.mkdir(parents=True, exist_ok=True)
    live_hud_dir = overlays_dir / "live_hud"
    live_hud_dir.mkdir(parents=True, exist_ok=True)
    live_hud_ru_dir = overlays_dir / "live_hud_ru"
    live_hud_ru_dir.mkdir(parents=True, exist_ok=True)

    ffprobe_bin = find_binary("ffprobe") or "ffprobe"
    gpx_cache: dict[str, list[dict]] = {}
    popin_style_cycle_idx = 0

    def get_gpx(gpx_name: str) -> list[dict]:
        if not raw_dir or not gpx_name:
            return []
        if gpx_name not in gpx_cache:
            gp = raw_dir / gpx_name
            gpx_cache[gpx_name] = load_gpx_stream(gp) if gp.exists() else []
        return gpx_cache[gpx_name]

    auto_gpx_pts: list[dict] = []
    any_cut_hud_override = any(c.get("hud") is True for c in (cuts_spec or []))
    manifest_utc_by_name: dict[str, dt.datetime] = {}
    if raw_dir and (raw_dir / "project_manifest.json").exists():
        try:
            m_data = json.loads((raw_dir / "project_manifest.json").read_text(encoding="utf-8"))
            for m_it in (m_data.get("media_inventory") or []):
                fn_low = str(m_it.get("filename") or "").strip().lower()
                ct_u = str(m_it.get("creation_time_utc") or "").strip()
                if fn_low and ct_u:
                    manifest_utc_by_name[fn_low] = dt.datetime.fromisoformat(ct_u.replace("Z", "+00:00"))
        except Exception:
            pass

    if raw_dir and raw_dir.exists() and cuts_spec and ((hud_mode or "auto").lower() != "off" or any_cut_hud_override):
        primary_gpx, _ = select_primary_ride_gpx(raw_dir)
        if primary_gpx:
            from agvs_core.athlete_zones import annotate_gpx_with_xert_mpa
            auto_gpx_pts = get_gpx(primary_gpx.name)
            annotate_gpx_with_xert_mpa(auto_gpx_pts)

    expanded_items_en: list[dict] = []
    expanded_items_ru: list[dict] = []
    expanded_items_es: list[dict] = []

    occupied_by_corner: dict[str, list[tuple[float, float]]] = {
        "top_left": [],
        "bottom_right": [],
        "bottom_left": [],
        "top_right": [],
    }
    subtitle_windows = [
        (float(ov["start_s"]), float(ov["start_s"]) + float(ov["dur_s"]))
        for ov in (overlays_spec or [])
        if ov.get("kind") == "translation_subtitle"
    ]
    for ov in (overlays_spec or []):
        ov_kind = ov.get("kind", "character_badge")
        if ov_kind in ("live_telemetry_hud", "telemetry_hud", "translation_subtitle"):
            continue
        t0, t1 = float(ov["start_s"]), float(ov["start_s"]) + float(ov["dur_s"])
        ov_pos = (
            ov.get("position")
            or ("top_right" if ov_kind in ("corner_map", "animated_course_map", "polaroid_popin") else "bottom_left")
        ).strip().lower()
        if ov_pos in ("bottom_left", "bottom_right") and any(t0 < s_end and t1 > s_start for s_start, s_end in subtitle_windows):
            ov_pos = "top_left"
        if ov_pos in occupied_by_corner:
            occupied_by_corner[ov_pos].append((t0, t1))

    explicit_hud_windows = [
        (float(ov["start_s"]), float(ov["start_s"]) + float(ov["dur_s"]))
        for ov in (overlays_spec or [])
        if ov.get("kind") in ("live_telemetry_hud", "telemetry_hud") or ov.get("replaces_hud")
    ]

    def _resolve_free_hud_corner(pref_pos: str, t0: float, t1: float) -> str | None:
        norm_pref = (pref_pos or "top_left").strip().lower()
        candidates = [norm_pref] + [c for c in ("bottom_right", "top_left", "bottom_left", "top_right") if c != norm_pref]
        for cand in candidates:
            if not any(t0 < w_end and t1 > w_start for w_start, w_end in occupied_by_corner.get(cand, ())):
                return cand
        return None

    if auto_gpx_pts and cuts_spec:
        tl_cursor = 0.0
        for cut in cuts_spec:
            dur_s = float(cut["dur"])
            cut_start_s = round(tl_cursor, 2)
            tl_cursor = round(tl_cursor + dur_s, 2)

            raw_src = str(cut.get("source", ""))
            src = str(cut.get("gpx_ref_source") or raw_src)
            eff_hud_mode = "auto" if cut.get("hud") is True else hud_mode
            if (
                cut.get("is_still")
                or cut.get("hud") is False
                or raw_src.startswith(("bookend_", "ai_", "pollentia_spotlight", "foguero_palace_spotlight"))
                or not should_show_telemetry_hud(src, rolling_speed_mph=99.0, mode=eff_hud_mode)
            ):
                continue

            cp = raw_dir / src if raw_dir else None
            if not cp or not cp.exists():
                continue

            ct = manifest_utc_by_name.get(src.lower())
            if ct is None:
                try:
                    cmd = [
                        ffprobe_bin, "-v", "error",
                        "-show_entries", "format_tags=com.apple.quicktime.creationdate,creation_time",
                        "-of", "default=noprint_wrappers=1:nokey=1",
                        str(cp),
                    ]
                    lines_ct = [ln.strip() for ln in subprocess.check_output(cmd).decode().splitlines() if ln.strip()]
                    if lines_ct:
                        ct = dt.datetime.fromisoformat(lines_ct[0].replace("Z", "+00:00")).astimezone(dt.timezone.utc)
                except Exception:
                    pass
            if ct is None:
                continue

            is_edge1040_theme = str(cut.get("hud_theme") or hud_theme or "edge1040").strip().lower() == "edge1040"
            cut_hud_layout = str(cut.get("hud_layout") or hud_layout or "landscape").strip().lower()
            cut_hud_pos = str(cut.get("hud_position") or hud_position or "bottom_right")
            cut_hud_op = float(cut.get("hud_opacity", hud_opacity))
            src_in = float(cut.get("gpx_ref_src_in", cut.get("src_in", 0.0)))
            t = 0.0
            step_s = 1.0
            while t < dur_s - 1e-4:
                cur_dur = min(step_s, round(dur_s - t, 2))
                step_tl_s = round(cut_start_s + t, 2)
                sec_ts = ct + dt.timedelta(seconds=src_in + t)
                t = round(t + cur_dur, 2)

                if any(
                    step_tl_s < w_end and (step_tl_s + cur_dur) > w_start
                    for w_start, w_end in explicit_hud_windows
                ):
                    continue

                eff_pos = _resolve_free_hud_corner(cut_hud_pos, step_tl_s, step_tl_s + cur_dur)
                if eff_pos is None:
                    continue

                best_pt = None
                best_diff = 999999.0
                for p in auto_gpx_pts:
                    diff = abs((p["time"] - sec_ts).total_seconds())
                    if diff < best_diff:
                        best_diff = diff
                        best_pt = p

                if best_pt is None or best_diff > 3.0:
                    continue
                if not should_show_telemetry_hud(
                    src,
                    rolling_speed_mph=best_pt["spd_mph"],
                    rolling_power_w=best_pt.get("pwr", 0.0),
                    grade_pct=best_pt.get("grad_pct", 0.0),
                    mode=eff_hud_mode,
                    speed_threshold_mph=None if str(eff_hud_mode or "auto").strip().lower() == "auto" else (2.0 if is_edge1040_theme else None),
                ):
                    continue

                pt = dict(best_pt)
                pos_sfx = _HUD_POS_SUFFIXES.get(eff_pos, "")
                lay_sfx = "_p" if (is_edge1040_theme and cut_hud_layout == "portrait") else ""
                rel_fname_en = f"live_hud/hud_{int(round(step_tl_s * 10)):04d}{pos_sfx}{lay_sfx}.png"
                out_png_en = overlays_dir / rel_fname_en
                if not skip_render:
                    if is_edge1040_theme:
                        from agvs_core.athlete_zones import render_edge1040_flat_hud_image
                        hud_cv = (1920, 1080) if canvas_size[0] >= 1920 else canvas_size
                        im_en = render_edge1040_flat_hud_image(
                            pt, canvas_size=hud_cv, units="imperial", lang="en",
                            position=eff_pos, layout=cut_hud_layout, ss=2 if hud_cv[0] <= 1920 else 1,
                        )
                        out_png_en.parent.mkdir(parents=True, exist_ok=True)
                        im_en.save(out_png_en, "PNG", compress_level=1)
                    else:
                        render_telemetry_hud_widget(
                            pt, out_png_en, canvas_size=canvas_size, units="imperial", lang="en", position=eff_pos, opacity=cut_hud_op
                        )
                expanded_items_en.append({
                    "file": rel_fname_en,
                    "start_s": step_tl_s,
                    "dur_s": cur_dur,
                    "track": "V4",
                    "hud_position": eff_pos,
                    "fade_in_s": 0.0,
                    "fade_out_s": 0.0,
                    "desc": f"Live Telemetry HUD @ {step_tl_s:.1f}s ({src}, {eff_pos}, {cut_hud_layout})",
                })

                rel_fname_ru = f"live_hud_ru/hud_{int(round(step_tl_s * 10)):04d}{pos_sfx}{lay_sfx}.png"
                out_png_ru = overlays_dir / rel_fname_ru
                if not skip_render:
                    if is_edge1040_theme:
                        from agvs_core.athlete_zones import render_edge1040_flat_hud_image
                        hud_cv = (1920, 1080) if canvas_size[0] >= 1920 else canvas_size
                        im_ru = render_edge1040_flat_hud_image(
                            pt, canvas_size=hud_cv, units="metric", lang="ru",
                            position=eff_pos, layout=cut_hud_layout, ss=2 if hud_cv[0] <= 1920 else 1,
                        )
                        out_png_ru.parent.mkdir(parents=True, exist_ok=True)
                        im_ru.save(out_png_ru, "PNG", compress_level=1)
                    else:
                        render_telemetry_hud_widget(
                            pt, out_png_ru, canvas_size=canvas_size, units="metric", lang="ru", position=eff_pos, opacity=cut_hud_op
                        )
                expanded_items_ru.append({
                    "file": rel_fname_ru,
                    "start_s": step_tl_s,
                    "dur_s": cur_dur,
                    "track": "V4",
                    "hud_position": eff_pos,
                    "fade_in_s": 0.0,
                    "fade_out_s": 0.0,
                    "desc": f"Live Telemetry HUD @ {step_tl_s:.1f}s (Metric, {src}, {eff_pos})",
                })

    for ov in overlays_spec:
        kind = ov.get("kind", "character_badge")
        accent_name = (ov.get("accent") or "crimson").lower()
        accent_col = COLOR_FOREST_GREEN if "green" in accent_name else COLOR_CRIMSON
        pos = ov.get("position", "bottom_left")
        if (
            not ov.get("replaces_hud")
            and kind in ("character_badge", "context_card", "stat_callout", "animated_climb_profile", "animated_stat_gauge", "animated_lower_third", "animated_power_trace", "animated_climb_scroll")
            and pos in ("bottom_left", "bottom_right")
        ):
            ov_t0, ov_t1 = float(ov["start_s"]), float(ov["start_s"]) + float(ov["dur_s"])
            if any(ov_t0 < s_end and ov_t1 > s_start for s_start, s_end in subtitle_windows):
                pos = "top_left"

        if kind == "static_png" and Path(ov.get("file", "")).name.lower().startswith("hud_"):
            continue

        if kind in ("live_telemetry_hud", "telemetry_hud"):
            start_s = float(ov["start_s"])
            dur_s = float(ov["dur_s"])
            step_s = float(ov.get("step_s", 1.0))
            pts = get_gpx(ov.get("gpx_file", ""))
            gpx_start_idx = ov.get("gpx_start_idx")
            if gpx_start_idx is None:
                clip_file = ov.get("clip_file") or ov.get("clip")
                if clip_file and raw_dir and pts:
                    cp = raw_dir / clip_file
                    if cp.exists():
                        try:
                            cmd = [
                                ffprobe_bin, "-v", "error",
                                "-show_entries", "format_tags=creation_time",
                                "-of", "default=noprint_wrappers=1:nokey=1",
                                str(cp),
                            ]
                            out_ct = subprocess.check_output(cmd).decode().strip()
                            if out_ct:
                                ct = dt.datetime.fromisoformat(out_ct.replace("Z", "+00:00"))
                                clip_start_time = ct + dt.timedelta(seconds=float(ov.get("src_in", 0.0)))
                                best_idx = 0
                                best_diff = 999999.0
                                for i, p in enumerate(pts):
                                    diff = abs((p["time"] - clip_start_time).total_seconds())
                                    if diff < best_diff:
                                        best_diff = diff
                                        best_idx = i
                                gpx_start_idx = best_idx
                        except Exception:
                            pass
            if gpx_start_idx is None:
                gpx_start_idx = len(pts) // 4 if pts else 0
            else:
                gpx_start_idx = int(gpx_start_idx)
            prof = ov.get("metrics_profile") or {}

            steps = []
            t = 0.0
            sec_idx = 0
            while t < dur_s - 1e-4:
                cur_dur = min(step_s, round(dur_s - t, 2))
                tl_s = round(start_s + t, 2)
                steps.append((sec_idx, tl_s, cur_dur))
                t = round(t + cur_dur, 2)
                sec_idx += 1

            n_steps = len(steps)
            for s_idx, tl_s, cur_dur in steps:
                if pts:
                    pt = dict(pts[min(max(gpx_start_idx + s_idx, 0), len(pts) - 1)])
                else:
                    pt = {
                        "spd_mph": float(ov.get("spd_mph", 15.5)),
                        "pwr": int(ov.get("pwr", 185)),
                        "hr": int(ov.get("hr", 138)),
                        "grad_pct": float(ov.get("grad_pct", 5.2)),
                        "ele_ft": int(ov.get("ele_ft", 850)),
                    }
                    if not prof:
                        jitter_w = (-4, 3, 7, -2, 5, -6, 2, 4)[s_idx % 8]
                        jitter_spd = (-0.2, 0.1, 0.3, 0.0, -0.1, 0.2, -0.2, 0.1)[s_idx % 8]
                        jitter_hr = (0, 0, 1, 1, 0, -1, 0, 1)[s_idx % 8]
                        pt["pwr"] = max(0, int(pt["pwr"] + jitter_w))
                        pt["spd_mph"] = max(0.0, round(pt["spd_mph"] + jitter_spd, 1))
                        pt["hr"] = max(60, int(pt["hr"] + jitter_hr))

                for key in ("spd_mph", "pwr", "hr", "grad_pct", "ele_ft"):
                    if key in prof and isinstance(prof[key], list) and prof[key]:
                        val = prof[key][min(s_idx, len(prof[key]) - 1)]
                        pt[key] = int(val) if key in ("pwr", "hr", "ele_ft") else float(val)

                ov_hud_pos = str(ov.get("position") or hud_position or "top_left").strip().lower()
                ov_hud_op = float(ov.get("opacity", hud_opacity))
                pos_sfx = _HUD_POS_SUFFIXES.get(ov_hud_pos, "")
                rel_fname_en = f"live_hud/hud_{int(round(tl_s * 10)):04d}{pos_sfx}.png"
                out_png_en = overlays_dir / rel_fname_en
                if not skip_render:
                    render_telemetry_hud_widget(
                        pt, out_png_en, canvas_size=canvas_size, units="imperial", lang="en", position=ov_hud_pos, opacity=ov_hud_op
                    )

                expanded_items_en.append({
                    "file": rel_fname_en,
                    "start_s": tl_s,
                    "dur_s": cur_dur,
                    "track": ov.get("track", "V4"),
                    "hud_position": ov_hud_pos,
                    "fade_in_s": 0.25 if s_idx == 0 else 0.0,
                    "fade_out_s": 0.30 if s_idx == n_steps - 1 else 0.0,
                    "desc": ov.get("desc", f"Live Telemetry HUD @ {tl_s:.1f}s ({ov_hud_pos})"),
                })

                rel_fname_ru = f"live_hud_ru/hud_{int(round(tl_s * 10)):04d}{pos_sfx}.png"
                out_png_ru = overlays_dir / rel_fname_ru
                if not skip_render:
                    render_telemetry_hud_widget(
                        pt, out_png_ru, canvas_size=canvas_size, units="metric", lang="ru", position=ov_hud_pos, opacity=ov_hud_op
                    )

                expanded_items_ru.append({
                    "file": rel_fname_ru,
                    "start_s": tl_s,
                    "dur_s": cur_dur,
                    "track": ov.get("track", "V4"),
                    "hud_position": ov_hud_pos,
                    "fade_in_s": 0.25 if s_idx == 0 else 0.0,
                    "fade_out_s": 0.30 if s_idx == n_steps - 1 else 0.0,
                    "desc": ov.get("desc", f"Live Telemetry HUD @ {tl_s:.1f}s (Metric, {ov_hud_pos})"),
                })
            continue

        eff_ov_mode = str(ov.get("render_mode") or overlay_render_mode or "vector_graphics").strip().lower()
        is_v3_track = str(ov.get("track", "V2")).strip().upper() == "V3"
        # QA #05: Strictly force ALL V3 / translation_subtitle cards back to deterministic 4K Pillow PNG
        # rendering (`use_vector_gfx = False` regardless of `overlay_render_mode`) so FilmCraft vector boxes
        # NEVER shrink live speech / bilingual cards into tiny single lines!
        use_vector_gfx = (eff_ov_mode != "png") and (not is_v3_track) and (kind != "translation_subtitle")

        if kind == "translation_subtitle":
            orig_stem = Path(ov.get("file", "sub.png")).stem
            sub_items = _expand_auto_paginated_sub_items(ov)
            n_sub = len(sub_items)
            if not skip_render and overlays_dir.exists():
                for stale_p in overlays_dir.glob(f"{orig_stem}_p[0-9][0-9]*.png"):
                    m_pg = re.match(rf"^{re.escape(orig_stem)}_p(\d+)", stale_p.stem)
                    if m_pg and (n_sub <= 1 or int(m_pg.group(1)) > n_sub):
                        stale_p.unlink(missing_ok=True)
            for p_idx, s_item in enumerate(sub_items):
                base_name = Path(s_item.get("file", ov.get("file", f"sub_{p_idx+1:02d}.png"))).stem
                start_s = float(s_item["start_s"])
                dur_s = float(s_item["dur_s"])
                spoken = s_item.get("spoken", "")
                spoken_is_cyr = bool(re.search(r"[\u0400-\u04FF]", spoken))
                spoken_lang = s_item.get("spoken_lang", "ru" if spoken_is_cyr else "en")
                fade_in = float(s_item.get("fade_in_s", 0.25 if p_idx == 0 else 0.0))
                fade_out = float(s_item.get("fade_out_s", 0.30 if p_idx == n_sub - 1 else 0.0))
                same_lang_clarity = bool(s_item.get("same_language_clarity", ov.get("same_language_clarity", False)))

                if spoken_lang == "en":
                    trans_ru = s_item.get("russian") or s_item.get("translation", "")
                    fname_ru = f"{base_name}_ru.png" if not base_name.endswith("_ru") else f"{base_name}.png"
                    if not skip_render:
                        render_translation_subtitle_card(
                            spoken_text=spoken,
                            translation_text=trans_ru,
                            out_png=overlays_dir / fname_ru,
                            canvas_size=canvas_size,
                            single_language=None,
                            target_lang="ru",
                        )
                    sub_ru_entry = {
                        "file": fname_ru,
                        "start_s": start_s,
                        "dur_s": dur_s,
                        "track": s_item.get("track", ov.get("track", "V3")),
                        "fade_in_s": fade_in,
                        "fade_out_s": fade_out,
                        "desc": s_item.get("desc", f"RU Bilingual Speech Card: {trans_ru[:30]}"),
                    }
                    expanded_items_ru.append(sub_ru_entry)

                    if same_lang_clarity and spoken:
                        fname_en_same = f"{base_name}_en.png" if not base_name.endswith("_en") else f"{base_name}.png"
                        if not skip_render:
                            render_translation_subtitle_card(
                                translation_text=spoken,
                                out_png=overlays_dir / fname_en_same,
                                canvas_size=canvas_size,
                                single_language=True,
                                target_lang="en",
                            )
                        expanded_items_en.append({
                            "file": fname_en_same,
                            "start_s": start_s,
                            "dur_s": dur_s,
                            "track": s_item.get("track", ov.get("track", "V3")),
                            "fade_in_s": fade_in,
                            "fade_out_s": fade_out,
                            "desc": s_item.get("desc", f"EN Clarity Speech Card: {spoken[:30]}"),
                        })
                elif spoken_lang == "ru":
                    trans_en = s_item.get("english") or s_item.get("translation", "")
                    fname_en = f"{base_name}_en.png" if not base_name.endswith("_en") else f"{base_name}.png"
                    if not skip_render:
                        render_translation_subtitle_card(
                            spoken_text=spoken,
                            translation_text=trans_en,
                            out_png=overlays_dir / fname_en,
                            canvas_size=canvas_size,
                            single_language=None,
                            target_lang="en",
                        )
                    sub_en_entry = {
                        "file": fname_en,
                        "start_s": start_s,
                        "dur_s": dur_s,
                        "track": s_item.get("track", ov.get("track", "V3")),
                        "fade_in_s": fade_in,
                        "fade_out_s": fade_out,
                        "desc": s_item.get("desc", f"EN Bilingual Speech Card: {trans_en[:30]}"),
                    }
                    expanded_items_en.append(sub_en_entry)

                    if same_lang_clarity and spoken:
                        fname_ru_same = f"{base_name}_ru.png" if not base_name.endswith("_ru") else f"{base_name}.png"
                        if not skip_render:
                            render_translation_subtitle_card(
                                translation_text=spoken,
                                out_png=overlays_dir / fname_ru_same,
                                canvas_size=canvas_size,
                                single_language=True,
                                target_lang="ru",
                            )
                        expanded_items_ru.append({
                            "file": fname_ru_same,
                            "start_s": start_s,
                            "dur_s": dur_s,
                            "track": s_item.get("track", ov.get("track", "V3")),
                            "fade_in_s": fade_in,
                            "fade_out_s": fade_out,
                            "desc": s_item.get("desc", f"RU Clarity Speech Card: {spoken[:30]}"),
                        })
                else:
                    trans_en = s_item.get("english") or s_item.get("translation", "")
                    trans_ru = s_item.get("russian") or s_item.get("translation_ru") or trans_en
                    if trans_en:
                        fname_en = f"{base_name}_en.png" if not base_name.endswith("_en") else f"{base_name}.png"
                        if not skip_render:
                            render_translation_subtitle_card(
                                spoken_text=spoken,
                                translation_text=trans_en,
                                out_png=overlays_dir / fname_en,
                                canvas_size=canvas_size,
                                single_language=None,
                                target_lang="en",
                            )
                        sub_en_entry = {
                            "file": fname_en,
                            "start_s": start_s,
                            "dur_s": dur_s,
                            "track": s_item.get("track", ov.get("track", "V3")),
                            "fade_in_s": fade_in,
                            "fade_out_s": fade_out,
                            "desc": s_item.get("desc", f"EN Bilingual Speech Card: {trans_en[:30]}"),
                        }
                        expanded_items_en.append(sub_en_entry)
                    if trans_ru:
                        fname_ru = f"{base_name}_ru.png" if not base_name.endswith("_ru") else f"{base_name}.png"
                        if not skip_render:
                            render_translation_subtitle_card(
                                spoken_text=spoken,
                                translation_text=trans_ru,
                                out_png=overlays_dir / fname_ru,
                                canvas_size=canvas_size,
                                single_language=None,
                                target_lang="ru",
                            )
                        sub_ru_entry = {
                            "file": fname_ru,
                            "start_s": start_s,
                            "dur_s": dur_s,
                            "track": s_item.get("track", ov.get("track", "V3")),
                            "fade_in_s": fade_in,
                            "fade_out_s": fade_out,
                            "desc": s_item.get("desc", f"RU Bilingual Speech Card: {trans_ru[:30]}"),
                        }
                        expanded_items_ru.append(sub_ru_entry)

                if spoken_lang != "es":
                    trans_es = s_item.get("spanish") or ov.get("spanish") or ""
                    if trans_es and p_idx == 0:
                        es_max_chars = int(ov.get("max_chars_per_page", DEFAULT_SPEECH_MAX_CHARS_PER_PAGE))
                        es_pages = paginate_speech_segments(
                            trans_es,
                            start_s=float(ov["start_s"]),
                            total_dur_s=float(ov["dur_s"]),
                            max_chars_per_page=es_max_chars,
                            timed_phrases=ov.get("timed_phrases"),
                        )
                        es_spoken_parts = _split_text_into_n_aligned_parts(ov.get("spoken", ""), len(es_pages))
                        ov_base = Path(ov.get("file", base_name)).stem
                        for es_idx, es_pg in enumerate(es_pages):
                            fname_es = f"{ov_base}_es_p{es_idx + 1:02d}.png" if len(es_pages) > 1 else f"{ov_base}_es.png"
                            if not skip_render:
                                render_translation_subtitle_card(
                                    spoken_text=es_spoken_parts[es_idx],
                                    translation_text=es_pg["text"],
                                    out_png=overlays_dir / fname_es,
                                    canvas_size=canvas_size,
                                    single_language=None,
                                    target_lang="es",
                                )
                            sub_es_entry = {
                                "file": fname_es,
                                "start_s": float(es_pg["start_s"]),
                                "dur_s": float(es_pg["dur_s"]),
                                "track": ov.get("track", "V3"),
                                "fade_in_s": 0.25 if es_idx == 0 else 0.0,
                                "fade_out_s": 0.30 if es_idx == len(es_pages) - 1 else 0.0,
                                "desc": f"ES Bilingual Speech Card: {es_pg['text'][:30]}",
                            }
                            expanded_items_es.append(sub_es_entry)
            continue

        is_animated_mov = kind in ("animated_climb_profile", "animated_stat_gauge", "animated_lower_third", "animated_power_trace", "animated_climb_scroll", "animated_course_map") or (kind == "corner_map" and ov.get("end_idx") is not None)
        file_en = ov["file"]
        stem = Path(file_en).stem
        ext = ".mov" if is_animated_mov else (Path(file_en).suffix or ".png")
        if is_animated_mov and not file_en.lower().endswith(".mov"):
            file_en = f"{stem}.mov"
        file_ru = f"{stem}_ru{ext}"
        file_es = f"{stem}_es{ext}"
        out_png_en = overlays_dir / file_en
        out_png_ru = overlays_dir / file_ru
        out_png_es = overlays_dir / file_es

        has_ru_text = (
            any(k.endswith("_ru") for k in ov.keys())
            or kind in ("corner_map", "lap_summary_card", "landmark_badge", "pointer_callout")
            or (kind == "polaroid_popin" and bool(ov.get("caption_ru")))
            or is_animated_mov
        )
        has_es_text = any(k.endswith("_es") for k in ov.keys())

        if kind in _V2_SANITIZED_BADGE_KINDS and not is_v3_track:
            ov = dict(ov)
            for b_key in (
                "title",
                "title_ru",
                "title_es",
                "subtitle",
                "subtitle_ru",
                "subtitle_es",
                "detail",
                "detail_ru",
                "detail_es",
            ):
                if ov.get(b_key):
                    ov[b_key] = sanitize_v2_badge_text(str(ov[b_key]))

        is_vector_badge = (not is_v3_track) and use_vector_gfx and kind in (
            "character_badge",
            "landmark_badge",
            "context_card",
            "stat_callout",
            "flashback_badge",
            "coaching_card",
        )

        if not skip_render and not is_vector_badge:
            if kind == "coaching_card":
                bg_alpha = int(ov.get("bg_alpha", 232))
                render_upper_third_coaching_card(
                    ov.get("pill", ""),
                    ov["title"],
                    ov.get("subtitle", ""),
                    out_png_en,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                    bg_alpha=bg_alpha,
                )
                pill_ru = ov.get("pill_ru") if "pill_ru" in ov else ov.get("pill", "")
                title_ru = ov.get("title_ru") or ov["title"]
                sub_ru = ov.get("subtitle_ru") if "subtitle_ru" in ov else ov.get("subtitle", "")
                render_upper_third_coaching_card(
                    pill_ru,
                    title_ru,
                    sub_ru,
                    out_png_ru,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                    bg_alpha=bg_alpha,
                )
            elif kind == "biomechanical_vector":
                render_biomechanical_vector_overlay(ov, out_png_en, lang="en", canvas_size=canvas_size)
                render_biomechanical_vector_overlay(ov, out_png_ru, lang="ru", canvas_size=canvas_size)
            elif kind == "x3_split_dashboard":
                render_x3_split_dashboard_overlay(ov, out_png_en, lang="en", canvas_size=canvas_size)
                render_x3_split_dashboard_overlay(ov, out_png_ru, lang="ru", canvas_size=canvas_size)
            elif kind == "pointer_callout":
                txy = ov.get("target_xy") or (0.55, 0.45)
                t_ring = bool(ov.get("target_ring", True))
                t_rad = int(ov.get("target_radius_px", 56))
                render_pointer_callout_badge(
                    ov["title"],
                    ov.get("subtitle", ""),
                    out_png_en,
                    target_xy=txy,
                    position=pos,
                    accent_color=accent_col,
                    target_ring=t_ring,
                    target_radius_px=t_rad,
                    kicker=str(ov.get("kicker") or ""),
                    canvas_size=canvas_size,
                )
                ptr_title_ru, ptr_sub_ru = resolve_dual_anchor_ru_card_lines(ov)
                render_pointer_callout_badge(
                    ptr_title_ru,
                    ptr_sub_ru,
                    out_png_ru,
                    target_xy=txy,
                    position=pos,
                    accent_color=accent_col,
                    target_ring=t_ring,
                    target_radius_px=t_rad,
                    kicker=str(ov.get("kicker_ru") if "kicker_ru" in ov else (ov.get("kicker") or "")),
                    canvas_size=canvas_size,
                )
                if has_es_text:
                    render_pointer_callout_badge(
                        ov.get("title_es") or ov["title"],
                        ov.get("subtitle_es") if "subtitle_es" in ov else ov.get("subtitle", ""),
                        out_png_es,
                        target_xy=txy,
                        position=pos,
                        accent_color=accent_col,
                        target_ring=t_ring,
                        target_radius_px=t_rad,
                        kicker=str(ov.get("kicker_es") if "kicker_es" in ov else (ov.get("kicker") or "")),
                        canvas_size=canvas_size,
                    )
            elif kind in ("character_badge", "landmark_badge", "context_card", "stat_callout"):
                render_character_callout_badge(
                    ov["title"],
                    ov["subtitle"],
                    out_png_en,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                )
                if kind == "landmark_badge":
                    title_ru, sub_ru = resolve_dual_anchor_ru_card_lines(ov)
                else:
                    title_ru = ov.get("title_ru") or ov["title"]
                    sub_ru = ov.get("subtitle_ru") or ov["subtitle"]
                render_character_callout_badge(
                    title_ru,
                    sub_ru,
                    out_png_ru,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                )
                if has_es_text:
                    render_character_callout_badge(
                        ov.get("title_es") or ov["title"],
                        ov.get("subtitle_es") or ov["subtitle"],
                        out_png_es,
                        position=pos,
                        accent_color=accent_col,
                        canvas_size=canvas_size,
                    )
            elif kind == "flashback_badge":
                render_flashback_memory_badge(
                    ov["date_event"],
                    ov["title"],
                    ov["detail"],
                    out_png_en,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                )
                date_ru = ov.get("date_event_ru") or ov["date_event"]
                title_ru = ov.get("title_ru") or ov["title"]
                detail_ru = ov.get("detail_ru") or ov["detail"]
                render_flashback_memory_badge(
                    date_ru,
                    title_ru,
                    detail_ru,
                    out_png_ru,
                    position=pos,
                    accent_color=accent_col,
                    canvas_size=canvas_size,
                )
                if has_es_text:
                    render_flashback_memory_badge(
                        ov.get("date_event_es") or ov["date_event"],
                        ov.get("title_es") or ov["title"],
                        ov.get("detail_es") or ov["detail"],
                        out_png_es,
                        position=pos,
                        accent_color=accent_col,
                        canvas_size=canvas_size,
                    )
            elif kind == "polaroid_popin":
                src_rel = str(ov.get("source_image") or ov.get("photo") or "")
                cand_paths = []
                if raw_dir:
                    cand_paths.extend([raw_dir / src_rel, raw_dir / "archival" / src_rel])
                cand_paths.extend([overlays_dir.parent / src_rel, overlays_dir / src_rel, Path(src_rel).expanduser()])
                src_img_p = next((p for p in cand_paths if src_rel and p.exists()), None)
                if src_img_p is None and src_rel and raw_dir and Path(src_rel).suffix.lower() in (".jpg", ".jpeg", ".heic"):
                    stem = Path(src_rel).stem
                    heic_cand = next(
                        (
                            entry
                            for d in (raw_dir, raw_dir / "archival")
                            if d.is_dir()
                            for entry in d.iterdir()
                            if entry.is_file() and entry.name.lower() == f"{stem.lower()}.heic"
                        ),
                        None,
                    )
                    if heic_cand is not None:
                        overlays_dir.mkdir(parents=True, exist_ok=True)
                        conv_jpg = overlays_dir / f"{stem}.jpg"
                        if not conv_jpg.exists() or conv_jpg.stat().st_size == 0:
                            subprocess.run(
                                ["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "95", str(heic_cand), "--out", str(conv_jpg)],
                                check=True,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                        src_img_p = conv_jpg
                if src_img_p is not None:
                    pop_pos = str(ov.get("position") or "top_right").strip().lower()
                    pop_ang = float(ov["angle_deg"]) if ov.get("angle_deg") is not None else None
                    pop_w = float(ov.get("width_ratio", 0.30))
                    raw_cstyle = str(ov.get("card_style") or "").strip().lower()
                    if raw_cstyle in INSET_CARD_STYLES:
                        chosen_cstyle = raw_cstyle
                    elif src_img_p.suffix.lower() == ".png":
                        chosen_cstyle = "floating_glass"
                    else:
                        chosen_cstyle = INSET_CARD_STYLES[popin_style_cycle_idx % len(INSET_CARD_STYLES)]
                    popin_style_cycle_idx += 1
                    cap_en = str(ov.get("caption") or ov.get("title") or "")
                    cap_ru = str(ov.get("caption_ru") or ov.get("title_ru") or cap_en)
                    render_polaroid_popin_card(
                        src_img_p,
                        out_png_en,
                        caption=cap_en,
                        position=pop_pos,
                        angle_deg=pop_ang,
                        width_ratio=pop_w,
                        canvas_size=canvas_size,
                        card_style=chosen_cstyle,
                    )
                    if has_ru_text:
                        render_polaroid_popin_card(
                            src_img_p,
                            out_png_ru,
                            caption=cap_ru,
                            position=pop_pos,
                            angle_deg=pop_ang,
                            width_ratio=pop_w,
                            canvas_size=canvas_size,
                            card_style=chosen_cstyle,
                        )
                    if has_es_text:
                        cap_es = str(ov.get("caption_es") or ov.get("title_es") or cap_en)
                        render_polaroid_popin_card(
                            src_img_p,
                            out_png_es,
                            caption=cap_es,
                            position=pop_pos,
                            angle_deg=pop_ang,
                            width_ratio=pop_w,
                            canvas_size=canvas_size,
                            card_style=chosen_cstyle,
                        )
            elif kind == "social_post_flashback":
                src_rel = str(ov["source_image"])
                src_img_p = (raw_dir / src_rel) if (raw_dir and (raw_dir / src_rel).exists()) else (overlays_dir.parent / src_rel)
                if src_img_p.exists():
                    render_social_post_flashback_card(
                        source_image=src_img_p,
                        date_event_line=ov["date_event"],
                        title_line=ov["title"],
                        detail_line=ov["detail"],
                        out_png=out_png_en,
                        photo_crop=ov.get("photo_crop"),
                        post_crop=ov.get("post_crop"),
                        accent_color=accent_col,
                        canvas_size=canvas_size,
                    )
                    render_social_post_flashback_card(
                        source_image=src_img_p,
                        date_event_line=ov.get("date_event_ru") or ov["date_event"],
                        title_line=ov.get("title_ru") or ov["title"],
                        detail_line=ov.get("detail_ru") or ov["detail"],
                        out_png=out_png_ru,
                        photo_crop=ov.get("photo_crop"),
                        post_crop=ov.get("post_crop"),
                        accent_color=accent_col,
                        canvas_size=canvas_size,
                    )
            elif kind == "strava_comparison":
                hdr_en = ov.get("header", "STRAVA LONGITUDINAL COMPARISON · COLL DE FEMENIA")
                sub_en = ov.get("subheader", "Same 195W Climbing Effort · Accelerated Aging Tax on Zero Testosterone (ADT)")
                b1_en = ov.get("badge1", "2024 NORMAL-T:  195 W  @  118 BPM")
                b2_en = ov.get("badge2", "2026 ZERO-T:  191 W  @  141 BPM (+23 BPM TAX)")
                render_strava_comparison_vintage_card(
                    out_png_en,
                    header_text=hdr_en,
                    subheader_text=sub_en,
                    badge1_text=b1_en,
                    badge2_text=b2_en,
                )
                hdr_ru = ov.get("header_ru") or hdr_en
                sub_ru = ov.get("subheader_ru") or sub_en
                b1_ru = ov.get("badge1_ru") or b1_en
                b2_ru = ov.get("badge2_ru") or b2_en
                render_strava_comparison_vintage_card(
                    out_png_ru,
                    header_text=hdr_ru,
                    subheader_text=sub_ru,
                    badge1_text=b1_ru,
                    badge2_text=b2_ru,
                )
            elif kind == "corner_map" and not is_animated_mov:
                pts = get_gpx(ov.get("gpx_file", "")) or auto_gpx_pts
                if pts:
                    t_idx = int(ov.get("target_idx", len(pts) // 3))
                    if str(hud_theme or "edge1040").strip().lower() == "edge1040":
                        from agvs_core.athlete_zones import render_edge1040_course_map_frame
                        map_cv = (1920, 1080) if canvas_size[0] >= 1920 else canvas_size
                        im_m_en = render_edge1040_course_map_frame(
                            canvas_size=map_cv, gpx_points=pts, cur_idx_float=float(t_idx),
                            scene_label=ov.get("scene_label", "Route Progress"), is_metric=False, ss=2,
                        )
                        im_m_ru = render_edge1040_course_map_frame(
                            canvas_size=map_cv, gpx_points=pts, cur_idx_float=float(t_idx),
                            scene_label=ov.get("scene_label_ru", "Маршрут"), is_metric=True, ss=2,
                        )
                        out_png_en.parent.mkdir(parents=True, exist_ok=True)
                        im_m_en.save(out_png_en, "PNG", compress_level=1)
                        im_m_ru.save(out_png_ru, "PNG", compress_level=1)
                    else:
                        render_corner_map_widget(pts, t_idx, ov.get("scene_label", "Route Progress"), out_png_en, lang="en")
                        render_corner_map_widget(pts, t_idx, ov.get("scene_label_ru", "Маршрут"), out_png_ru, lang="ru")
            elif kind == "lap_summary_card":
                from agvs_core.athlete_zones import (
                    annotate_gpx_with_xert_mpa,
                    compute_segment_summary_stats,
                    render_lap_summary_card_image,
                )

                pts = get_gpx(ov.get("gpx_file", "")) or auto_gpx_pts
                if pts and "xert_mpa_w" not in pts[0]:
                    annotate_gpx_with_xert_mpa(pts)
                s_idx_lap = int(ov.get("start_idx", 0))
                e_idx_lap = int(ov.get("end_idx", max(1, len(pts or []) - 1)))
                fit_lap_ov: dict[str, Any] = {}
                if pts and raw_dir and 0 <= s_idx_lap < len(pts) and 0 <= e_idx_lap < len(pts):
                    try:
                        from agvs_core.telemetry_gpx import load_project_telemetry

                        t0_pt, t1_pt = pts[s_idx_lap].get("time"), pts[e_idx_lap].get("time")
                        if hasattr(t0_pt, "timestamp") and hasattr(t1_pt, "timestamp"):
                            proj_tel = load_project_telemetry(raw_dir)
                            for cand_lp in proj_tel.get("laps") or []:
                                if (
                                    abs((cand_lp["start_time_utc"] - t0_pt).total_seconds()) <= 5.0
                                    and abs((cand_lp["end_time_utc"] - t1_pt).total_seconds()) <= 5.0
                                ):
                                    fit_lap_ov = {
                                        "duration_s": float(cand_lp["timer_time_s"]),
                                        "dist_mi": float(cand_lp["distance_mi"]),
                                        "avg_spd_mph": float(cand_lp["avg_speed_mph"]),
                                        "max_spd_mph": float(cand_lp["max_speed_mph"]),
                                        "avg_pwr_w": float(cand_lp["avg_power_w"]) if cand_lp.get("avg_power_w") is not None else None,
                                        "max_pwr_w": float(cand_lp["max_power_w"]) if cand_lp.get("max_power_w") is not None else None,
                                        "avg_hr_bpm": float(cand_lp["avg_hr_bpm"]) if cand_lp.get("avg_hr_bpm") is not None else None,
                                        "max_hr_bpm": float(cand_lp["max_hr_bpm"]) if cand_lp.get("max_hr_bpm") is not None else None,
                                    }
                                    break
                    except Exception:
                        fit_lap_ov = {}
                merged_lap_ov = {
                    **{k: v for k, v in fit_lap_ov.items() if v is not None},
                    **(ov.get("stats_override") if isinstance(ov.get("stats_override"), dict) else {}),
                }
                st_stats = compute_segment_summary_stats(
                    pts or [],
                    s_idx_lap,
                    e_idx_lap,
                    overrides=merged_lap_ov or None,
                )
                sum_cv = (3840, 2160) if canvas_size[0] >= 1920 else canvas_size
                im_s_en = render_lap_summary_card_image(
                    title=str(ov.get("title", "SEGMENT SUMMARY")),
                    subtitle=str(ov.get("subtitle", "")),
                    lap_badge=str(ov.get("lap_badge", "LAP SUMMARY")),
                    stats=st_stats,
                    canvas_size=sum_cv,
                    is_metric=False,
                    ftp_w=float(ov["ftp_w"]) if ov.get("ftp_w") else None,
                )
                im_s_ru = render_lap_summary_card_image(
                    title=str(ov.get("title_ru") or ov.get("title", "ИТОГИ СЕГМЕНТА")),
                    subtitle=str(ov.get("subtitle_ru") or ov.get("subtitle", "")),
                    lap_badge=str(ov.get("lap_badge_ru") or ov.get("lap_badge", "ИТОГИ СЕГМЕНТА")),
                    stats=st_stats,
                    canvas_size=sum_cv,
                    is_metric=True,
                    ftp_w=float(ov["ftp_w"]) if ov.get("ftp_w") else None,
                )
                out_png_en.parent.mkdir(parents=True, exist_ok=True)
                im_s_en.save(out_png_en, "PNG", compress_level=1)
                im_s_ru.save(out_png_ru, "PNG", compress_level=1)
            elif kind in ("animated_climb_profile", "animated_stat_gauge", "animated_lower_third", "animated_power_trace", "animated_climb_scroll", "animated_course_map") or (kind == "corner_map" and is_animated_mov):
                from agvs_core.motion_graphics import (
                    render_animated_climb_profile_mov,
                    render_animated_climb_scroll_mov,
                    render_animated_course_map_mov,
                    render_animated_lower_third_mov,
                    render_animated_power_trace_mov,
                    render_animated_stat_gauge_mov,
                )

                ov_eff = {**ov, "position": pos}
                mov_canvas = tuple(ov.get("render_size") or (1920, 1080))
                mov_fps = int(ov.get("fps", 30))
                if kind == "animated_climb_profile":
                    pts = get_gpx(ov.get("gpx_file", "")) or auto_gpx_pts
                    render_animated_climb_profile_mov(ov_eff, out_png_en, gpx_points=pts, lang="en", canvas_size=mov_canvas, fps=mov_fps)
                    render_animated_climb_profile_mov(ov_eff, out_png_ru, gpx_points=pts, lang="ru", canvas_size=mov_canvas, fps=mov_fps)
                elif kind == "animated_climb_scroll":
                    pts = get_gpx(ov.get("gpx_file", "")) or auto_gpx_pts
                    render_animated_climb_scroll_mov(ov_eff, out_png_en, gpx_points=pts, lang="en", canvas_size=mov_canvas, fps=mov_fps)
                    render_animated_climb_scroll_mov(ov_eff, out_png_ru, gpx_points=pts, lang="ru", canvas_size=mov_canvas, fps=mov_fps)
                elif kind in ("animated_course_map", "corner_map"):
                    pts = get_gpx(ov.get("gpx_file", "")) or auto_gpx_pts
                    ov_map = {**ov_eff, "position": ov.get("position") or "top_right"}
                    render_animated_course_map_mov(ov_map, out_png_en, gpx_points=pts, lang="en", canvas_size=mov_canvas, fps=mov_fps)
                    render_animated_course_map_mov(ov_map, out_png_ru, gpx_points=pts, lang="ru", canvas_size=mov_canvas, fps=mov_fps)
                elif kind == "animated_power_trace":
                    pts = get_gpx(ov.get("gpx_file", "")) or auto_gpx_pts
                    render_animated_power_trace_mov(ov_eff, out_png_en, gpx_points=pts, lang="en", canvas_size=mov_canvas, fps=mov_fps)
                    render_animated_power_trace_mov(ov_eff, out_png_ru, gpx_points=pts, lang="ru", canvas_size=mov_canvas, fps=mov_fps)
                elif kind == "animated_stat_gauge":
                    render_animated_stat_gauge_mov(ov_eff, out_png_en, lang="en", canvas_size=mov_canvas, fps=mov_fps)
                    render_animated_stat_gauge_mov(ov_eff, out_png_ru, lang="ru", canvas_size=mov_canvas, fps=mov_fps)
                else:
                    render_animated_lower_third_mov(ov_eff, out_png_en, lang="en", canvas_size=mov_canvas, fps=mov_fps)
                    render_animated_lower_third_mov(ov_eff, out_png_ru, lang="ru", canvas_size=mov_canvas, fps=mov_fps)

        default_fi = 0.0 if is_animated_mov else 0.25
        default_fo = 0.0 if is_animated_mov else 0.30
        item_en = {
            "file": file_en,
            "start_s": float(ov["start_s"]),
            "dur_s": float(ov["dur_s"]),
            "track": ov.get("track", "V2"),
            "fade_in_s": float(ov.get("fade_in_s", default_fi)),
            "fade_out_s": float(ov.get("fade_out_s", default_fo)),
            "desc": ov.get("desc", file_en),
        }
        item_ru = {
            "file": file_ru if (has_ru_text or is_vector_badge or (overlays_dir / file_ru).exists()) else file_en,
            "start_s": float(ov["start_s"]),
            "dur_s": float(ov["dur_s"]),
            "track": ov.get("track", "V2"),
            "fade_in_s": float(ov.get("fade_in_s", default_fi)),
            "fade_out_s": float(ov.get("fade_out_s", default_fo)),
            "desc": ov.get("desc_ru") or ov.get("desc", file_ru),
        }
        item_es = {
            "file": file_es if (has_es_text or is_vector_badge or (overlays_dir / file_es).exists()) else file_en,
            "start_s": float(ov["start_s"]),
            "dur_s": float(ov["dur_s"]),
            "track": ov.get("track", "V2"),
            "fade_in_s": float(ov.get("fade_in_s", default_fi)),
            "fade_out_s": float(ov.get("fade_out_s", default_fo)),
            "desc": ov.get("desc_es") or ov.get("desc", file_es),
        }
        if is_vector_badge:
            bg_op = round(int(ov.get("bg_alpha", 240)) / 255.0 * 100.0, 1)
            pill_en = ov.get("date_event", "") if kind == "flashback_badge" else ov.get("pill", "")
            sub_en = (ov.get("detail") or ov.get("subtitle") or "") if kind == "flashback_badge" else ov.get("subtitle", "")
            pill_ru = (
                (ov.get("date_event_ru") or pill_en)
                if kind == "flashback_badge"
                else (ov.get("pill_ru") if "pill_ru" in ov else pill_en)
            )
            sub_ru = (
                (ov.get("detail_ru") or ov.get("subtitle_ru") or sub_en)
                if kind == "flashback_badge"
                else (ov.get("subtitle_ru") if "subtitle_ru" in ov else sub_en)
            )
            pill_es = (
                (ov.get("date_event_es") or pill_en)
                if kind == "flashback_badge"
                else (ov.get("pill_es") if "pill_es" in ov else pill_en)
            )
            sub_es = (
                (ov.get("detail_es") or ov.get("subtitle_es") or sub_en)
                if kind == "flashback_badge"
                else (ov.get("subtitle_es") if "subtitle_es" in ov else sub_en)
            )
            if kind == "landmark_badge":
                vg_title_ru, vg_sub_ru = resolve_dual_anchor_ru_card_lines(ov)
            else:
                vg_title_ru = ov.get("title_ru") or ov.get("title", "")
                vg_sub_ru = sub_ru
            item_en["vector_graphic"] = {
                "kind": "badge",
                "badge_kind": kind,
                "title": ov.get("title", ""),
                "subtitle": sub_en,
                "pill_text": pill_en,
                "position": pos,
                "accent": accent_name,
                "bg_opacity": bg_op,
            }
            item_ru["vector_graphic"] = {
                "kind": "badge",
                "badge_kind": kind,
                "title": vg_title_ru,
                "subtitle": vg_sub_ru,
                "pill_text": pill_ru,
                "position": pos,
                "accent": accent_name,
                "bg_opacity": bg_op,
            }
            item_es["vector_graphic"] = {
                "kind": "badge",
                "badge_kind": kind,
                "title": ov.get("title_es") or ov.get("title", ""),
                "subtitle": sub_es,
                "pill_text": pill_es,
                "position": pos,
                "accent": accent_name,
                "bg_opacity": bg_op,
            }
        expanded_items_en.append(item_en)
        expanded_items_ru.append(item_ru)
        expanded_items_es.append(item_es)

    for item_list in (expanded_items_en, expanded_items_ru, expanded_items_es):
        v3_subs = [it for it in item_list if it.get("track") == "V3"]
        v3_subs.sort(key=lambda x: x["start_s"])
        for idx in range(len(v3_subs) - 1):
            c1, c2 = v3_subs[idx], v3_subs[idx + 1]
            c1_end = c1["start_s"] + c1["dur_s"]
            if c1_end > c2["start_s"]:
                c1["dur_s"] = round(c2["start_s"] - c1["start_s"], 2)
                c1_end = c1["start_s"] + c1["dur_s"]
            if abs(c1_end - c2["start_s"]) <= 0.08:
                c1["fade_out_s"] = 0.0
                c2["fade_in_s"] = 0.0

        v4_huds = [it for it in item_list if it.get("track") == "V4"]
        v4_huds.sort(key=lambda x: x["start_s"])
        for idx, h_item in enumerate(v4_huds):
            if idx == 0:
                h_item["fade_in_s"] = 0.25
            if idx == len(v4_huds) - 1:
                h_item["fade_out_s"] = 0.30
        for idx in range(len(v4_huds) - 1):
            c1, c2 = v4_huds[idx], v4_huds[idx + 1]
            c1_end = c1["start_s"] + c1["dur_s"]
            if c1_end > c2["start_s"]:
                c1["dur_s"] = round(c2["start_s"] - c1["start_s"], 2)
                c1_end = c1["start_s"] + c1["dur_s"]
            if abs(c1_end - c2["start_s"]) <= 0.15:
                if c1.get("hud_position", "top_left") == c2.get("hud_position", "top_left"):
                    c1["fade_out_s"] = 0.0
                    c2["fade_in_s"] = 0.0
                else:
                    c1["fade_out_s"] = 0.18
                    c2["fade_in_s"] = 0.18
            else:
                c1["fade_out_s"] = 0.30
                c2["fade_in_s"] = 0.25

        item_list.sort(key=lambda x: float(x.get("start_s", 0.0)))

    if edition == "en":
        return expanded_items_en
    elif edition == "ru":
        return expanded_items_ru
    elif edition == "es":
        return expanded_items_es
    return {"en": expanded_items_en, "ru": expanded_items_ru, "es": expanded_items_es}


# ---------------------------------------------------------------------------
# QA #05: Foreign A1 Speech V3 Bilingual Card Detector, Expander & Validator
# ---------------------------------------------------------------------------
_WHISPER_HALLUCINATION_SUBSTRINGS = (
    "dimatorzok",
    "субтитры",
    "продолжение следует",
    "подписывайтесь",
    "дякую за перегляд",
    "thanks for watching",
    "thank you for watching",
    "[blank_audio]",
    "[music]",
    "[музыка]",
    "[музика]",
    "(wind",
    "а.семкин",
    "а.егорова",
    "майорка-болталка",
    "гулялка-болта",
    "гулалка-болта",
    "кольории",
    "кольори",
    "[аплодисменты]",
    "[взрыв]",
    "[смех]",
)

_OFFLINE_PHRASE_TRANSLATIONS: list[tuple[str, str, str]] = [
    ("новое место", "A new spot—just like in Mallorca!", "ru"),
    ("как на майорке", "Just like in Mallorca, a new spot!", "ru"),
    ("как в ново-йорке", "Just like in Mallorca, a new spot!", "ru"),
    ("наблюдательное место", "An observation post!", "ru"),
    ("не сильно хорошо видно", "Though you can't see very well from there.", "ru"),
    ("плохо, хуже видно", "Yes, the view isn't as clear from there.", "ru"),
    ("проездка болталка", "And by analogy I'm doing my 'Ride-and-Ramble'—20 miles, easy as pie!", "ru"),
    ("проездку-болталку", "And by analogy I'm doing my 'Ride-and-Ramble'—20 miles, easy as pie!", "ru"),
    ("как с куста", "Twenty miles, easy as pie!", "ru"),
]


def _normalize_lang_code(lang: str | None) -> str:
    code = str(lang or "").strip().lower()
    if code == "uk":
        return "ua"
    return code


def _infer_segment_spoken_lang(text: str, declared_lang: str | None = None) -> str:
    clean = strip_unicode_emojis(text or "").strip()
    cyr_chars = re.findall(r"[\u0400-\u04FF]", clean)
    lat_chars = re.findall(r"[A-Za-z]", clean)
    decl = _normalize_lang_code(declared_lang)

    if len(cyr_chars) >= 3 and len(cyr_chars) >= len(lat_chars) * 0.4:
        if re.search(r"[іїєґІЇЄҐ]", clean) or decl == "ua":
            return "ua"
        return "ru"
    if decl in ("ru", "ua", "es", "de", "fr", "it", "en"):
        if decl == "ru" and len(cyr_chars) == 0 and len(lat_chars) >= 4:
            return "en"
        return decl
    if len(lat_chars) >= 2:
        return "en"
    return decl or ""


def _is_whisper_hallucination(text: str) -> bool:
    t = strip_unicode_emojis(text or "").strip()
    if not t:
        return True
    low = t.lower()
    if low in {
        "thank you.",
        "thank you",
        "спасибо.",
        "спасибо",
        "хорошо.",
        "ладно.",
        "взрыв.",
        "взрыв",
        "аплодисменты.",
        "аплодисменты",
        "смех.",
        "смех",
        "музыка.",
        "музыка",
    }:
        return True
    if any(sub in low for sub in _WHISPER_HALLUCINATION_SUBSTRINGS):
        return True
    alpha = re.findall(r"[A-Za-z\u0400-\u04FF]", t)
    return len(alpha) < 2


def _wav_int16_rms(wav_path: Path) -> float:
    import array
    import wave

    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
        if not frames:
            return 0.0
        pcm = array.array("h", frames)
        if not pcm:
            return 0.0
        step = max(1, len(pcm) // 8000)
        vals = pcm[::step]
        return math.sqrt(sum(float(v) * float(v) for v in vals) / max(1, len(vals)))
    except Exception:
        return 0.0


def _translate_foreign_speech_text(
    spoken_text: str,
    spoken_lang: str,
    target_lang: str,
    *,
    cache_dict: dict[str, Any] | None = None,
    translator_fn: Callable[[str, str, str], str] | None = None,
) -> str:
    clean = strip_unicode_emojis(spoken_text or "").strip()
    if not clean:
        return ""
    s_lang = _normalize_lang_code(spoken_lang) or "ru"
    t_lang = _normalize_lang_code(target_lang) or "en"
    if s_lang == t_lang:
        return clean
    if translator_fn is not None:
        return strip_unicode_emojis(translator_fn(clean, s_lang, t_lang)).strip()

    cache_key = f"tr:{s_lang}->{t_lang}:{clean}"
    if isinstance(cache_dict, dict) and isinstance(cache_dict.get(cache_key), str) and cache_dict[cache_key].strip():
        return str(cache_dict[cache_key]).strip()

    # Check deterministic built-in phrase translations first for instant offline accuracy
    low_clean = clean.lower()
    if s_lang in ("ru", "ua") and t_lang == "en":
        if "новое место" in low_clean and ("майорк" in low_clean or "ново-йорк" in low_clean):
            res = "A new spot—just like in Mallorca, a new spot!"
            if isinstance(cache_dict, dict):
                cache_dict[cache_key] = res
            return res
        if "наблюдательное место" in low_clean and "видно" in low_clean:
            res = "An observation post—though it's not very visible from there!"
            if isinstance(cache_dict, dict):
                cache_dict[cache_key] = res
            return res
        for needle, tr_en, src_l in _OFFLINE_PHRASE_TRANSLATIONS:
            if src_l == s_lang and needle in low_clean:
                if isinstance(cache_dict, dict):
                    cache_dict[cache_key] = tr_en
                return tr_en

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            from google import genai

            client = genai.Client(api_key=api_key)
            unit_rule = "Use Imperial units (miles, mph, ft)." if t_lang == "en" else "Use Metric units (км, км/ч, м)."
            lang_name = {"en": "English", "ru": "Russian", "ua": "Ukrainian", "es": "Spanish"}.get(t_lang, t_lang)
            prompt = (
                f"Translate this spoken cycling video line from {s_lang} into concise, natural conversational {lang_name}. "
                f"{unit_rule} Output ONLY the translated text with no quotes or commentary:\n{clean}"
            )
            from agvs_core.config import get_fast_helper_model_id

            resp = client.models.generate_content(model=get_fast_helper_model_id(), contents=prompt)
            out_txt = strip_unicode_emojis(getattr(resp, "text", "") or "").strip().strip('"\'«»')
            if out_txt:
                if isinstance(cache_dict, dict):
                    cache_dict[cache_key] = out_txt
                return out_txt
        except Exception:
            pass

    # Local Ollama offline fallback
    try:
        payload = json.dumps(
            {
                "model": "gemma3:12b",
                "prompt": f"Translate from {s_lang} to {t_lang} concisely (output translation only): {clean}",
                "stream": False,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        out_txt = strip_unicode_emojis(str(body.get("response") or "")).strip().strip('"\'«»')
        if out_txt:
            if isinstance(cache_dict, dict):
                cache_dict[cache_key] = out_txt
            return out_txt
    except Exception:
        pass

    return clean


def _load_sanitized_foreign_speech_cache(cache_file: Path | None) -> dict[str, Any]:
    """Load `.foreign_speech_scan_cache.json`, automatically invalidating pre-v3.2.2 unsanitized Whisper entries."""
    if not cache_file or not cache_file.exists():
        return {"_cache_version": FOREIGN_SPEECH_SCAN_CACHE_VERSION}
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {"_cache_version": FOREIGN_SPEECH_SCAN_CACHE_VERSION}
    except Exception:
        return {"_cache_version": FOREIGN_SPEECH_SCAN_CACHE_VERSION}

    if raw.get("_cache_version") != FOREIGN_SPEECH_SCAN_CACHE_VERSION:
        # Purge legacy `wh:...` keys and sanitize any cached `wh2:...` segments so stale `- Oh! - "Novое..."` entries vanish!
        cleaned: dict[str, Any] = {"_cache_version": FOREIGN_SPEECH_SCAN_CACHE_VERSION}
        for k, v in raw.items():
            if k.startswith("wh:"):
                continue
            if k.startswith("tr:") and isinstance(v, str):
                cleaned[k] = v
        return cleaned
    return raw


def _scan_subwindow_whisper_auto(
    video_path: Path,
    ss_s: float,
    dur_s: float,
    *,
    prompt_hint: str = "",
    cache_dict: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run local `whisper-cli -l auto` on a `[ss_s, ss_s + dur_s]` sub-window to detect mixed-language code-switches."""
    if dur_s < 0.8 or not video_path.exists():
        return []
    clean_hint = strip_unicode_emojis(prompt_hint or "").strip()
    use_cyr_prompt = bool(re.search(r"[\u0400-\u04FF]", clean_hint))
    cache_key = f"wh3:{video_path.name}:{ss_s:.2f}:{dur_s:.2f}:{int(use_cyr_prompt)}"
    if isinstance(cache_dict, dict) and cache_key in cache_dict:
        cached = cache_dict[cache_key]
        if isinstance(cached, list):
            out_cached: list[dict[str, Any]] = []
            for entry in cached:
                if isinstance(entry, dict):
                    e_copy = dict(entry)
                    e_copy["text"] = sanitize_whisper_spoken_text(
                        str(e_copy.get("text") or ""), str(e_copy.get("language") or "")
                    )
                    if e_copy["text"] and not _is_whisper_hallucination(e_copy["text"]):
                        out_cached.append(e_copy)
            return out_cached

    whisper_bin = shutil.which("whisper-cli") or find_binary("whisper-cli", required=False)
    ffmpeg_bin = find_binary("ffmpeg", required=False) or "ffmpeg"
    model_path = Path.home() / ".cache" / "whisper" / "ggml-large-v3-turbo.bin"
    if not whisper_bin or not model_path.exists():
        return []

    found: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="agvs_v3_lang_") as tmp_s:
        tmp = Path(tmp_s)
        wav_p = tmp / "slice.wav"
        out_prefix = tmp / "tr"
        proc_ff = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-ss",
                f"{max(0.0, ss_s):.3f}",
                "-t",
                f"{dur_s:.3f}",
                "-i",
                str(video_path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(wav_p),
            ],
            capture_output=True,
            text=True,
        )
        if proc_ff.returncode != 0 or not wav_p.exists() or wav_p.stat().st_size < 2048:
            if isinstance(cache_dict, dict):
                cache_dict[cache_key] = []
            return []
        if _wav_int16_rms(wav_p) < 115.0:
            if isinstance(cache_dict, dict):
                cache_dict[cache_key] = []
            return []

        # Never inject a hardcoded Cyrillic vocabulary prompt into `-l auto`: priming Whisper's decoder
        # with Cyrillic tokens causes false Russian prompt-echo hallucinations on wind/breath and phonetic
        # Cyrillic transliteration of English numbers (e.g. "45 miles, 1,700 calories" -> "45 миль, 1,700 кольории").
        cmd = [
            whisper_bin,
            "-m",
            str(model_path),
            "-f",
            str(wav_p),
            "-l",
            "auto",
            "-oj",
            "-of",
            str(out_prefix),
            "-np",
        ]
        if use_cyr_prompt:
            cmd.extend(["--prompt", clean_hint[:220]])
        subprocess.run(cmd, capture_output=True, text=True)
        json_p = Path(f"{out_prefix}.json")
        if json_p.exists():
            try:
                raw = json.loads(json_p.read_text(encoding="utf-8", errors="replace"))
                res_lang = _normalize_lang_code(raw.get("result", {}).get("language"))
                for item in raw.get("transcription", []):
                    txt = str(item.get("text") or "").strip()
                    if _is_whisper_hallucination(txt):
                        continue
                    # Contextual proper-noun repair when distant mic mishears "на Майорке" as "в Ново-Йорке"
                    if "ново-йорк" in txt.lower() and ("mallorca" in prompt_hint.lower() or "майорк" in prompt_hint.lower()):
                        txt = re.sub(r"(?i)в\s+ново-йорке", "на Майорке", txt)
                    seg_lang = _infer_segment_spoken_lang(txt, res_lang)
                    if not seg_lang:
                        continue
                    clean_seg_txt = sanitize_whisper_spoken_text(txt, spoken_lang=seg_lang)
                    if not clean_seg_txt or _is_whisper_hallucination(clean_seg_txt):
                        continue
                    off = item.get("offsets") or {}
                    rel_st = float(off.get("from", 0.0)) / 1000.0
                    rel_ed = max(rel_st + 0.4, float(off.get("to", dur_s * 1000.0)) / 1000.0)
                    found.append(
                        {
                            "start_s": round(ss_s + rel_st, 2),
                            "end_s": round(min(ss_s + dur_s, ss_s + rel_ed), 2),
                            "language": seg_lang,
                            "text": clean_seg_txt,
                        }
                    )
            except Exception:
                pass

    if isinstance(cache_dict, dict):
        cache_dict[cache_key] = found
    return found


def detect_foreign_a1_speech_segments(
    cuts_spec: list[dict[str, Any]],
    *,
    edition: str = "en",
    overlays_spec: list[dict[str, Any]] | None = None,
    raw_dir: Path | None = None,
    proj_dir: Path | None = None,
    overlays_dir: Path | None = None,
    boosted_dialogs: list[dict[str, Any]] | None = None,
    live_subtitles: list[dict[str, Any]] | None = None,
    manifest: dict[str, Any] | None = None,
    offline_transcripts: dict[str, Any] | None = None,
    run_whisper: bool = True,
) -> list[dict[str, Any]]:
    """
    Detect all non-edition-language `whisper-cli` / live speech segments on `A1` across `cuts_spec`
    (including mixed-language cuts such as Cut 35 @ 332s & Cut 36 Nina @ 362s where clip-wide
    `offline_transcripts.json` locked to English!).
    """
    ed = _normalize_lang_code(edition) or "en"
    bd_by_cut: dict[int, dict[str, Any]] = {}
    for bd in boosted_dialogs or []:
        if "cut_num" in bd:
            bd_by_cut[int(bd["cut_num"])] = bd

    if manifest is None and proj_dir is not None and (Path(proj_dir) / "project_manifest.json").exists():
        try:
            manifest = json.loads((Path(proj_dir) / "project_manifest.json").read_text(encoding="utf-8"))
        except Exception:
            manifest = None

    if offline_transcripts is None and raw_dir is not None:
        ot_path = Path(raw_dir) / ".proxies" / "offline_transcripts.json"
        if ot_path.exists():
            try:
                offline_transcripts = json.loads(ot_path.read_text(encoding="utf-8"))
            except Exception:
                offline_transcripts = None

    manifest_by_file: dict[str, dict[str, Any]] = {}
    for inv in (manifest or {}).get("media_inventory", []) or []:
        if isinstance(inv, dict) and inv.get("filename"):
            manifest_by_file[str(inv["filename"])] = inv

    cache_dir = Path(overlays_dir) if overlays_dir is not None else (Path(proj_dir) if proj_dir is not None else None)
    cache_file = (cache_dir / ".foreign_speech_scan_cache.json") if cache_dir and cache_dir.exists() else None
    raw_cache_on_disk = cache_file.read_text(encoding="utf-8") if (cache_file and cache_file.exists()) else ""
    scan_cache = _load_sanitized_foreign_speech_cache(cache_file)
    cache_before = raw_cache_on_disk

    cut_windows: list[dict[str, Any]] = []
    tl_cursor = 0.0
    for idx_c, cut in enumerate(cuts_spec or []):
        dur = float(cut.get("dur", 0.0))
        c_st = round(tl_cursor, 2)
        c_ed = round(tl_cursor + dur, 2)
        tl_cursor = c_ed
        cnum = int(cut.get("cut_num", idx_c + 1))
        src = str(cut.get("source", ""))
        is_still = bool(cut.get("is_still", False))
        a1_gain = float(cut.get("a1_gain", -14.0) if cut.get("a1_gain") is not None else -14.0)
        is_a1_active = (
            not is_still
            and not bool(cut.get("silent_camera_audio", False))
            and not src.startswith("bookend_")
            and (cnum in bd_by_cut or a1_gain > -35.0)
        )
        cut_windows.append(
            {
                "cut": cut,
                "cut_num": cnum,
                "source": src,
                "src_in": float(cut.get("src_in", 0.0)),
                "dur": dur,
                "tl_start": c_st,
                "tl_end": c_ed,
                "is_a1_active": is_a1_active,
                "is_boosted": (cnum in bd_by_cut) or (a1_gain > -22.0),
            }
        )

    boosted_cut_nums = [cw["cut_num"] for cw in cut_windows if cw["is_a1_active"] and cw["is_boosted"]]
    closing_boosted_set = set(boosted_cut_nums[-2:]) if boosted_cut_nums else set()

    declared_native_spans: list[tuple[float, float]] = []
    for ls in live_subtitles or []:
        if isinstance(ls, dict) and (_normalize_lang_code(ls.get("spoken_lang")) == ed):
            ls0 = float(ls.get("start_s", 0.0))
            ls1 = float(ls.get("end_s", ls0 + float(ls.get("dur_s", 0.0))))
            if ls1 > ls0 and (ed == "ru" or (ls1 - ls0) <= 17.0):
                declared_native_spans.append((ls0, ls1))

    raw_foreign: list[dict[str, Any]] = []

    def _add_candidate(
        *,
        cut_num: int,
        source: str,
        tl_st: float,
        tl_ed: float,
        src_in_s: float,
        src_out_s: float,
        spoken_lang: str,
        spoken_text: str,
        tr_en: str = "",
        tr_ru: str = "",
    ) -> None:
        s_lang = _normalize_lang_code(spoken_lang)
        if not s_lang or s_lang == ed:
            return
        if (tl_ed - tl_st) < 0.55:
            return
        # Never override human-verified native-language `live_subtitles` spans (`spoken_lang == ed`)
        # with Whisper `-l auto` third-language hallucinations ("Ja. Ja.", "Gracias.") or Latin gibberish over RU speech.
        if not (tr_en or tr_ru) and (s_lang not in ("en", "ru") or ed == "ru"):
            span_len = max(0.01, float(tl_ed) - float(tl_st))
            for ns0, ns1 in declared_native_spans:
                if (min(float(tl_ed), ns1) - max(float(tl_st), ns0)) >= 0.4 * span_len:
                    return
        clean_sp = sanitize_whisper_spoken_text(spoken_text, spoken_lang=s_lang)
        if not clean_sp:
            return
        raw_foreign.append(
            {
                "cut_num": int(cut_num),
                "source": str(source),
                "timeline_start_s": round(float(tl_st), 2),
                "timeline_end_s": round(float(tl_ed), 2),
                "dur_s": round(max(0.55, float(tl_ed) - float(tl_st)), 2),
                "src_in_s": round(float(src_in_s), 2),
                "src_out_s": round(float(src_out_s), 2),
                "spoken_lang": s_lang,
                "spoken_text": clean_sp,
                "translation_en": strip_unicode_emojis(tr_en).strip(),
                "translation_ru": strip_unicode_emojis(tr_ru).strip(),
            }
        )

    # 1. Inspect per-cut / manifest / offline_transcripts + mixed-cut sub-window whisper-cli scans
    for cw in cut_windows:
        if not cw["is_a1_active"]:
            continue
        cut = cw["cut"]
        cnum = cw["cut_num"]
        src = cw["source"]
        c_in = cw["src_in"]
        c_out = c_in + cw["dur"]
        tl_st0 = cw["tl_start"]

        explicit_segs: list[dict[str, Any]] = []
        for src_list in (
            cut.get("whisper_segments"),
            cut.get("speech_segments"),
            manifest_by_file.get(src, {}).get("whisper_segments"),
            manifest_by_file.get(src, {}).get("speech_segments"),
        ):
            if isinstance(src_list, list) and src_list:
                explicit_segs.extend(s for s in src_list if isinstance(s, dict))

        ot_entry = (offline_transcripts or {}).get(src) if isinstance(offline_transcripts, dict) else None
        ot_lang = _normalize_lang_code((ot_entry or {}).get("language")) if isinstance(ot_entry, dict) else ""
        ot_segs = [
            s for s in ((ot_entry or {}).get("segments") or [])
            if isinstance(s, dict)
        ]

        all_clip_segs = explicit_segs if explicit_segs else ot_segs
        overlapping_ot: list[tuple[float, float, str, str]] = []
        for seg in all_clip_segs:
            st_raw = seg.get("start_s", seg.get("start", seg.get("src_in_s")))
            ed_raw = seg.get("end_s", seg.get("end", seg.get("src_out_s")))
            if st_raw is None and isinstance(seg.get("offsets"), dict):
                st_raw = float(seg["offsets"].get("from", 0.0)) / 1000.0
                ed_raw = float(seg["offsets"].get("to", 0.0)) / 1000.0
            if st_raw is None:
                continue
            s0 = float(st_raw)
            s1 = float(ed_raw) if ed_raw is not None else (s0 + 1.5)
            ov0 = max(c_in, s0)
            ov1 = min(c_out, s1)
            if ov1 - ov0 < 0.55:
                continue
            txt = str(seg.get("text") or seg.get("spoken") or "").strip()
            if _is_whisper_hallucination(txt):
                continue
            seg_lang = _infer_segment_spoken_lang(txt, seg.get("language") or seg.get("spoken_lang") or ot_lang)
            overlapping_ot.append((ov0, ov1, seg_lang, txt))
            if seg_lang and seg_lang != ed:
                _add_candidate(
                    cut_num=cnum,
                    source=src,
                    tl_st=tl_st0 + (ov0 - c_in),
                    tl_ed=tl_st0 + (ov1 - c_in),
                    src_in_s=ov0,
                    src_out_s=ov1,
                    spoken_lang=seg_lang,
                    spoken_text=txt,
                    tr_en=str(seg.get("english") or seg.get("translation_en") or ""),
                    tr_ru=str(seg.get("russian") or seg.get("translation_ru") or ""),
                )

        # Sub-window mixed-language scan when clip-wide transcript may have locked to edition language
        if (
            run_whisper
            and cw["is_boosted"]
            and not cut.get("skip_foreign_scan")
            and raw_dir is not None
            and (Path(raw_dir) / src).exists()
            and not explicit_segs
        ):
            video_p = Path(raw_dir) / src
            desc_str = str(cut.get("desc") or "")
            has_mixed_hint = (
                cnum in closing_boosted_set
                or bool(re.search(r"[\u0400-\u04FF]", desc_str))
                or any(k in desc_str.lower() for k in ("boltalka", "proyezdka", "gulyalka", "nina", "mallorca", "russian", "window"))
            )
            sub_windows: list[tuple[float, float]] = []
            if not overlapping_ot:
                # No offline transcript entry for this boosted speech cut -> scan in ~8s windows
                cur_w = c_in
                while cur_w < c_out - 0.8:
                    w_end = min(c_out, cur_w + 8.5)
                    sub_windows.append((cur_w, w_end))
                    cur_w = w_end
            else:
                overlapping_ot.sort(key=lambda x: x[0])
                # (a) Un-transcribed gaps >= 2.4s inside the active dialogue cut (e.g. Nina speaking Russian!)
                cursor = c_in
                for ov0, ov1, _sl, _tx in overlapping_ot:
                    if ov0 - cursor >= 2.4:
                        sub_windows.append((cursor, ov0))
                    cursor = max(cursor, ov1)
                if c_out - cursor >= 1.2 and (has_mixed_hint or c_out - cursor >= 2.4):
                    # Extend slightly (+0.8s) to detect trailing foreign phrases near cut tail
                    sub_windows.append((max(c_in, cursor - 0.3), c_out + 0.6))

                # (b) Long merged segments (>= 16s, or >= 10s with mixed-language hints) where speaker code-switches mid-take
                for ov0, ov1, sl, tx in overlapping_ot:
                    span = ov1 - ov0
                    if sl == ed and (span >= 18.0 or (has_mixed_hint and span >= 10.0) or "gulaka" in tx.lower() or "balta" in tx.lower()):
                        cur_w = ov0
                        while cur_w < ov1 - 0.8:
                            w_end = min(ov1, cur_w + 8.0)
                            sub_windows.append((cur_w, w_end))
                            cur_w = w_end

            for w0, w1 in sub_windows:
                w_res = _scan_subwindow_whisper_auto(
                    video_p,
                    w0,
                    max(1.0, w1 - w0),
                    prompt_hint=desc_str,
                    cache_dict=scan_cache,
                )
                for ws in w_res:
                    ws_lang = _normalize_lang_code(ws.get("language"))
                    if ws_lang and ws_lang != ed:
                        clip_s0 = max(c_in, float(ws["start_s"]))
                        clip_s1 = min(c_out, float(ws["end_s"]))
                        if clip_s1 - clip_s0 >= 0.55:
                            _add_candidate(
                                cut_num=cnum,
                                source=src,
                                tl_st=tl_st0 + (clip_s0 - c_in),
                                tl_ed=tl_st0 + (clip_s1 - c_in),
                                src_in_s=clip_s0,
                                src_out_s=clip_s1,
                                spoken_lang=ws_lang,
                                spoken_text=str(ws.get("text") or ""),
                            )

    # 2. Cross-check declared `live_subtitles` & `overlays_spec` for foreign spoken_lang entries
    def _find_cut_for_tl(t_mid: float) -> dict[str, Any] | None:
        for cw in cut_windows:
            if cw["tl_start"] - 0.2 <= t_mid <= cw["tl_end"] + 0.2:
                return cw
        return cut_windows[-1] if cut_windows else None

    for ls in live_subtitles or []:
        if not isinstance(ls, dict):
            continue
        ls_lang = _normalize_lang_code(ls.get("spoken_lang"))
        if not ls_lang or ls_lang == ed:
            continue
        st = float(ls.get("start_s", 0.0))
        et = float(ls.get("end_s", st + float(ls.get("dur_s", 0.0))))
        txt_map = ls.get("text") if isinstance(ls.get("text"), dict) else {}
        cw = _find_cut_for_tl(0.5 * (st + et))
        cnum = cw["cut_num"] if cw else 0
        src = cw["source"] if cw else ""
        c_in = (cw["src_in"] + max(0.0, st - cw["tl_start"])) if cw else 0.0
        _add_candidate(
            cut_num=cnum,
            source=src,
            tl_st=st,
            tl_ed=et,
            src_in_s=c_in,
            src_out_s=c_in + max(0.0, et - st),
            spoken_lang=ls_lang,
            spoken_text=str(txt_map.get(ls_lang) or ls.get("spoken") or txt_map.get("ru") or txt_map.get("en") or ""),
            tr_en=str(txt_map.get("en") or ""),
            tr_ru=str(txt_map.get("ru") or ""),
        )

    for ov in overlays_spec or []:
        if not isinstance(ov, dict) or ov.get("kind") != "translation_subtitle":
            continue
        sp_txt = str(ov.get("spoken") or "")
        ov_lang = _infer_segment_spoken_lang(sp_txt, ov.get("spoken_lang"))
        if not ov_lang or ov_lang == ed:
            continue
        st = float(ov.get("start_s", 0.0))
        et = st + float(ov.get("dur_s", 0.0))
        cw = _find_cut_for_tl(0.5 * (st + et))
        cnum = cw["cut_num"] if cw else 0
        src = cw["source"] if cw else ""
        c_in = (cw["src_in"] + max(0.0, st - cw["tl_start"])) if cw else 0.0
        _add_candidate(
            cut_num=cnum,
            source=src,
            tl_st=st,
            tl_ed=et,
            src_in_s=c_in,
            src_out_s=c_in + max(0.0, et - st),
            spoken_lang=ov_lang,
            spoken_text=sp_txt,
            tr_en=str(ov.get("english") or (ov.get("translation") if ed == "en" else "") or ""),
            tr_ru=str(ov.get("russian") or (ov.get("translation") if ed == "ru" else "") or ""),
        )

    serialized_scan_cache = json.dumps(scan_cache, ensure_ascii=False, indent=2)
    if cache_file and serialized_scan_cache != cache_before:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(serialized_scan_cache, encoding="utf-8")
        except Exception:
            pass

    if not raw_foreign:
        return []

    # Sort and merge overlapping / adjacent (< 1.1s gap) same-language foreign segments within the same cut
    raw_foreign.sort(key=lambda x: (x["timeline_start_s"], x["timeline_end_s"]))
    merged: list[dict[str, Any]] = []
    for seg in raw_foreign:
        if merged:
            prev = merged[-1]
            same_lang = prev["spoken_lang"] == seg["spoken_lang"]
            same_cut = prev["cut_num"] == seg["cut_num"] or abs(seg["timeline_start_s"] - prev["timeline_end_s"]) < 0.25
            overlaps = seg["timeline_start_s"] <= prev["timeline_end_s"] + 1.1
            if same_lang and same_cut and overlaps:
                # Prefer richer explicit/declared overlay text when overlapping a whisper detection
                if seg["translation_en"] and not prev["translation_en"]:
                    prev["translation_en"] = seg["translation_en"]
                if seg["translation_ru"] and not prev["translation_ru"]:
                    prev["translation_ru"] = seg["translation_ru"]
                if seg["timeline_start_s"] < prev["timeline_end_s"] - 0.35:
                    # Overlapping duplicate detection of the same utterance -> keep more complete text
                    if len(seg["spoken_text"]) > len(prev["spoken_text"]) and (seg["translation_en"] or seg["translation_ru"] or not (prev["translation_en"] or prev["translation_ru"])):
                        prev["spoken_text"] = seg["spoken_text"]
                else:
                    if seg["spoken_text"] and seg["spoken_text"].lower() not in prev["spoken_text"].lower():
                        prev["spoken_text"] = f"{prev['spoken_text']} {seg['spoken_text']}".strip()
                prev["timeline_start_s"] = round(min(prev["timeline_start_s"], seg["timeline_start_s"]), 2)
                prev["timeline_end_s"] = round(max(prev["timeline_end_s"], seg["timeline_end_s"]), 2)
                prev["dur_s"] = round(prev["timeline_end_s"] - prev["timeline_start_s"], 2)
                prev["src_in_s"] = round(min(prev["src_in_s"], seg["src_in_s"]), 2)
                prev["src_out_s"] = round(max(prev["src_out_s"], seg["src_out_s"]), 2)
                continue
        merged.append(dict(seg))

    return merged


def _v3_overlay_renders_in_edition(ov: dict[str, Any], edition: str) -> bool:
    if not isinstance(ov, dict) or ov.get("kind") != "translation_subtitle":
        return False
    ed = _normalize_lang_code(edition) or "en"
    sp_txt = str(ov.get("spoken") or "")
    ov_lang = _infer_segment_spoken_lang(sp_txt, ov.get("spoken_lang")) or _normalize_lang_code(ov.get("spoken_lang")) or "en"
    if ov_lang != ed:
        return True
    return bool(ov.get("same_language_clarity", False))


def ensure_foreign_speech_v3_cards(
    overlays_spec: list[dict[str, Any]],
    cuts_spec: list[dict[str, Any]],
    *,
    edition: str = "en",
    raw_dir: Path | None = None,
    proj_dir: Path | None = None,
    overlays_dir: Path | None = None,
    boosted_dialogs: list[dict[str, Any]] | None = None,
    live_subtitles: list[dict[str, Any]] | None = None,
    manifest: dict[str, Any] | None = None,
    offline_transcripts: dict[str, Any] | None = None,
    run_whisper: bool = True,
    translator_fn: Callable[[str, str, str], str] | None = None,
) -> list[dict[str, Any]]:
    """
    Ensure EVERY non-edition-language `whisper-cli` speech segment on `A1` has an explicit,
    non-overlapping `V3` bilingual `translation_subtitle` overlay in `overlays_spec`.
    Automatically splits blanket same-language overlays (like Cut 36 where mixed EN+RU speech occurred)
    so foreign utterances (e.g. Nina's Russian window greeting @ 362s) always render a 2-line bilingual V3 card!
    """
    ed = _normalize_lang_code(edition) or "en"
    declared_native_spans_top: list[tuple[float, float]] = []
    for ls in live_subtitles or []:
        if isinstance(ls, dict) and (_normalize_lang_code(ls.get("spoken_lang")) == ed):
            ls0 = float(ls.get("start_s", 0.0))
            ls1 = float(ls.get("end_s", ls0 + float(ls.get("dur_s", 0.0))))
            if ls1 > ls0:
                declared_native_spans_top.append((ls0, ls1))

    updated_overlays: list[dict[str, Any]] = []
    for ov in overlays_spec or []:
        ov_copy = dict(ov)
        if ov_copy.get("kind") == "translation_subtitle" and ov_copy.get("spoken"):
            sp_raw = str(ov_copy.get("spoken") or "")
            ov_fn = str(ov_copy.get("file") or "")
            is_auto_card = ov_fn.startswith(("sub_auto_", "sub_qa_bilingual_"))
            if is_auto_card:
                ov_s0 = float(ov_copy.get("start_s", 0.0))
                ov_dur = max(0.01, float(ov_copy.get("dur_s", 0.0)))
                ov_s1 = ov_s0 + ov_dur
                if any((min(ov_s1, ns1) - max(ov_s0, ns0)) >= 0.4 * ov_dur for ns0, ns1 in declared_native_spans_top):
                    continue
            if is_auto_card and _is_whisper_hallucination(sp_raw):
                continue
            sp_lang_hint = str(
                ov_copy.get("spoken_lang") or ("ru" if re.search(r"[\u0400-\u04FF]", sp_raw) else "en")
            )
            ov_copy["spoken"] = sanitize_whisper_spoken_text(sp_raw, spoken_lang=sp_lang_hint)
            if is_auto_card and _is_whisper_hallucination(ov_copy["spoken"]):
                continue
        updated_overlays.append(ov_copy)

    foreign_segs = detect_foreign_a1_speech_segments(
        cuts_spec,
        edition=ed,
        overlays_spec=updated_overlays,
        raw_dir=raw_dir,
        proj_dir=proj_dir,
        overlays_dir=overlays_dir,
        boosted_dialogs=boosted_dialogs,
        live_subtitles=live_subtitles,
        manifest=manifest,
        offline_transcripts=offline_transcripts,
        run_whisper=run_whisper,
    )
    if not foreign_segs:
        return updated_overlays

    cache_dir = Path(overlays_dir) if overlays_dir is not None else (Path(proj_dir) if proj_dir is not None else None)
    cache_file = (cache_dir / ".foreign_speech_scan_cache.json") if cache_dir and cache_dir.exists() else None
    tr_cache = _load_sanitized_foreign_speech_cache(cache_file)
    cache_before = json.dumps(tr_cache, sort_keys=True)

    for seg in foreign_segs:
        f_st = float(seg["timeline_start_s"])
        f_ed = float(seg["timeline_end_s"])
        f_dur = max(0.8, round(f_ed - f_st, 2))
        s_lang = seg["spoken_lang"]

        # Check if already covered by a V3 translation_subtitle that renders in `ed`
        already_covered = False
        for ov in updated_overlays:
            if not _v3_overlay_renders_in_edition(ov, ed):
                continue
            ov_st = float(ov.get("start_s", 0.0))
            ov_ed = ov_st + float(ov.get("dur_s", 0.0))
            inter = min(f_ed, ov_ed) - max(f_st, ov_st)
            if inter >= min(0.6, 0.45 * (f_ed - f_st)):
                # Ensure `spoken` and target translation are populated for 2-line bilingual rendering
                if not ov.get("spoken") and seg.get("spoken_text"):
                    ov["spoken"] = seg["spoken_text"]
                if ed == "en" and not (ov.get("english") or ov.get("translation")):
                    ov["english"] = seg.get("translation_en") or _translate_foreign_speech_text(
                        str(ov.get("spoken") or seg["spoken_text"]),
                        s_lang,
                        "en",
                        cache_dict=tr_cache,
                        translator_fn=translator_fn,
                    )
                elif ed == "ru" and not (ov.get("russian") or ov.get("translation")):
                    ov["russian"] = seg.get("translation_ru") or _translate_foreign_speech_text(
                        str(ov.get("spoken") or seg["spoken_text"]),
                        s_lang,
                        "ru",
                        cache_dict=tr_cache,
                        translator_fn=translator_fn,
                    )
                already_covered = True
                break
        if already_covered:
            continue

        # Trim/split any overlapping same-edition-language V3 translation_subtitle so V3 never overlaps
        carved_overlays: list[dict[str, Any]] = []
        pad = 0.08
        for ov in updated_overlays:
            if ov.get("kind") == "translation_subtitle" and not _v3_overlay_renders_in_edition(ov, ed):
                ov_st = float(ov.get("start_s", 0.0))
                ov_ed = ov_st + float(ov.get("dur_s", 0.0))
                if ov_st < (f_ed + pad) and ov_ed > (f_st - pad):
                    stem = Path(str(ov.get("file", "sub.png"))).stem
                    left_dur = round((f_st - pad) - ov_st, 2)
                    right_st = round(f_ed + pad, 2)
                    right_dur = round(ov_ed - right_st, 2)
                    if left_dur >= 0.85 and right_dur >= 0.85:
                        sp_parts = _split_text_into_n_aligned_parts(str(ov.get("spoken") or ""), 2)
                        ru_parts = _split_text_into_n_aligned_parts(str(ov.get("russian") or ov.get("translation") or ""), 2)
                        en_parts = _split_text_into_n_aligned_parts(str(ov.get("english") or ""), 2)
                        left_ov = dict(ov)
                        left_ov["file"] = f"{stem}_a.png"
                        left_ov["start_s"] = round(ov_st, 2)
                        left_ov["dur_s"] = left_dur
                        if ov.get("spoken"):
                            left_ov["spoken"] = sp_parts[0]
                        if ov.get("russian"):
                            left_ov["russian"] = ru_parts[0]
                        if ov.get("english"):
                            left_ov["english"] = en_parts[0]
                        carved_overlays.append(left_ov)

                        right_ov = dict(ov)
                        right_ov["file"] = f"{stem}_b.png"
                        right_ov["start_s"] = right_st
                        right_ov["dur_s"] = right_dur
                        if ov.get("spoken"):
                            right_ov["spoken"] = sp_parts[1]
                        if ov.get("russian"):
                            right_ov["russian"] = ru_parts[1]
                        if ov.get("english"):
                            right_ov["english"] = en_parts[1]
                        carved_overlays.append(right_ov)
                    elif left_dur >= 0.85:
                        left_ov = dict(ov)
                        left_ov["dur_s"] = left_dur
                        carved_overlays.append(left_ov)
                    elif right_dur >= 0.85:
                        right_ov = dict(ov)
                        right_ov["start_s"] = right_st
                        right_ov["dur_s"] = right_dur
                        carved_overlays.append(right_ov)
                    continue
            carved_overlays.append(ov)
        updated_overlays = carved_overlays

        spoken_txt = seg["spoken_text"]
        new_ov: dict[str, Any] = {
            "kind": "translation_subtitle",
            "file": f"sub_auto_cut{int(seg['cut_num']):02d}_{int(round(f_st * 10)):04d}_{s_lang}.png",
            "start_s": round(f_st, 2),
            "dur_s": f_dur,
            "spoken_lang": s_lang,
            "track": "V3",
            "spoken": spoken_txt,
            "max_chars_per_page": DEFAULT_SPEECH_MAX_CHARS_PER_PAGE,
        }
        if s_lang != "en":
            tr_en = seg.get("translation_en") or _translate_foreign_speech_text(
                spoken_txt, s_lang, "en", cache_dict=tr_cache, translator_fn=translator_fn
            )
            new_ov["english"] = tr_en
            if ed == "en":
                new_ov["translation"] = tr_en
        if s_lang != "ru":
            tr_ru = seg.get("translation_ru") or _translate_foreign_speech_text(
                spoken_txt, s_lang, "ru", cache_dict=tr_cache, translator_fn=translator_fn
            )
            new_ov["russian"] = tr_ru
            if ed == "ru":
                new_ov["translation"] = tr_ru
        updated_overlays.append(new_ov)

    if cache_file and json.dumps(tr_cache, sort_keys=True) != cache_before:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(tr_cache, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    updated_overlays.sort(key=lambda o: float(o.get("start_s", 0.0)))
    return updated_overlays


def assert_foreign_speech_v3_coverage(
    overlays_spec: list[dict[str, Any]],
    cuts_spec: list[dict[str, Any]],
    *,
    edition: str = "en",
    expanded_overlays: list[dict[str, Any]] | None = None,
    raw_dir: Path | None = None,
    proj_dir: Path | None = None,
    overlays_dir: Path | None = None,
    boosted_dialogs: list[dict[str, Any]] | None = None,
    live_subtitles: list[dict[str, Any]] | None = None,
    manifest: dict[str, Any] | None = None,
    offline_transcripts: dict[str, Any] | None = None,
    run_whisper: bool = False,
) -> list[dict[str, Any]]:
    """
    Assert that EVERY non-edition-language `whisper-cli` speech segment on `A1` is covered by a
    `V3` bilingual `translation_subtitle` card (and, when `expanded_overlays` is passed, that zero
    `V3` cards use shrinking vector graphics!). Raises `ForeignSpeechCoverageError` on any violation.
    """
    ed = _normalize_lang_code(edition) or "en"

    if expanded_overlays is not None:
        for it in expanded_overlays:
            if str(it.get("track", "")).upper() == "V3" and isinstance(it.get("vector_graphic"), dict):
                raise ForeignSpeechCoverageError(
                    f"[V3-VECTOR-BAN] V3 speech card {it.get('file')!r} @ {it.get('start_s')}s must render "
                    f"as a deterministic 4K Pillow PNG (`use_vector_gfx=False`), never a vector graphic!"
                )

    foreign_segs = detect_foreign_a1_speech_segments(
        cuts_spec,
        edition=ed,
        overlays_spec=overlays_spec,
        raw_dir=raw_dir,
        proj_dir=proj_dir,
        overlays_dir=overlays_dir,
        boosted_dialogs=boosted_dialogs,
        live_subtitles=live_subtitles,
        manifest=manifest,
        offline_transcripts=offline_transcripts,
        run_whisper=run_whisper,
    )

    active_v3_windows: list[tuple[float, float]] = []
    if expanded_overlays is not None:
        for it in expanded_overlays:
            if str(it.get("track", "")).upper() == "V3":
                st = float(it.get("start_s", 0.0))
                active_v3_windows.append((st, st + float(it.get("dur_s", 0.0))))
    else:
        for ov in overlays_spec or []:
            if _v3_overlay_renders_in_edition(ov, ed):
                st = float(ov.get("start_s", 0.0))
                active_v3_windows.append((st, st + float(ov.get("dur_s", 0.0))))

    uncovered: list[str] = []
    for seg in foreign_segs:
        f_st = float(seg["timeline_start_s"])
        f_ed = float(seg["timeline_end_s"])
        covered_s = 0.0
        for w0, w1 in active_v3_windows:
            inter = min(f_ed, w1) - max(f_st, w0)
            if inter > 0:
                covered_s += inter
        min_req = min(0.6, 0.45 * max(0.6, f_ed - f_st))
        if covered_s < min_req:
            uncovered.append(
                f"Cut {seg['cut_num']} ({seg['source']}) [{f_st:.2f}s–{f_ed:.2f}s] "
                f"lang={seg['spoken_lang']!r}: {seg['spoken_text']!r}"
            )

    if uncovered:
        raise ForeignSpeechCoverageError(
            f"[FOREIGN-SPEECH-V3-COVERAGE] Missing V3 bilingual card(s) in {ed.upper()} edition for "
            f"{len(uncovered)} foreign A1 speech segment(s): " + "; ".join(uncovered)
        )
    return foreign_segs
