"""
Unified 4-Surface Title & Navigation Synchronizer (`agvs-sync-titles`).

Eliminates drift between:
  1. Immutable local disk folders (`~/Movies/YEAR/YYYY-MM-DD_<Slug>` & `04_Project_Catalog/YEAR/YYYY-MM-DD_<Slug>` — NEVER renamed on disk)
  2. Live YouTube Video Title (`<= 65` chars, including later CTR/traffic packaging refreshes in YouTube Studio)
  3. Strava Activity Name (`<= 52` chars, synced automatically except `lab_exercise`)
  4. Antigravity Chat Sidebar Title (`YYYY-MM-DD <Tight Short Title>`, `<= 32` subject chars so the sidebar stays compact,
     plus `annotations.tags` storing `folder:<project_name>`, `yt:<video_id>`, `strava:<activity_id>`)
  5. macOS Finder `YT — <Full YouTube Title>.webloc` bookmark + `kMDItemFinderComment` Spotlight tag inside both folders.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

from agvs_core.config import (
    get_cold_media_dir,
    get_hot_media_dir,
    get_project_catalog_root,
)

LEADING_DATE_RE = re.compile(r"^(20\d{2}-\d{2}-\d{2})(?:[\s_·\-–—:]+|$)(.*)$")
CHAT_TITLE_STATE_FILE = Path.home() / ".gemini/config/plugins/user-global-rules/cache/chat_title_state.json"

_DANGLING_TAIL_WORDS = {
    "a", "an", "the", "and", "or", "but", "for", "nor", "on", "at", "to",
    "from", "by", "in", "into", "of", "with", "vs", "vs.", "over", "under",
    "after", "before", "through", "around", "across", "behind", "toward",
    "towards", "about", "between", "during", "until", "per", "without",
    "&", "+", "-", "–", "—", "·", ":", ",",
}

_PRESERVE_ACRONYMS = {
    "AI", "CV", "PR", "PRs", "YT", "RU", "EN", "UA", "US", "UK", "EU",
    "PCH", "SJBC", "HB", "DJI", "GPX", "HUD", "OSM", "MAF", "FTP", "HR",
    "MPH", "KMH", "VW", "X3", "4K", "ABBA", "II", "III", "IV",
}


def _is_running_under_pytest() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or ("pytest" in sys.modules)


def _normalize_shouting_caps(text: str) -> str:
    s = text.strip().strip("\"'“”")
    alpha = [c for c in s if c.isalpha()]
    if len(alpha) >= 6 and (sum(1 for c in alpha if c.isupper()) / float(len(alpha))) >= 0.75:
        words = []
        for w in s.split():
            core = w.strip(".,:;!?()[]\"'")
            if core.upper() in _PRESERVE_ACRONYMS or re.fullmatch(r"\d+[A-Za-z]+", core):
                words.append(w.upper() if core.upper() in _PRESERVE_ACRONYMS else w)
            else:
                words.append(w.capitalize())
        return " ".join(words)
    return s

_SLUG_STOPWORDS = {
    "the", "and", "with", "for", "from", "post", "ride", "video", "movie",
    "storyboard", "timeline", "part", "day", "test", "w",
}


def extract_project_date(project_name: str) -> Optional[str]:
    m = re.match(r"^(20\d{2}-\d{2}-\d{2})", (project_name or "").strip())
    return m.group(1) if m else None


def compact_sidebar_chat_title(
    date_str: str,
    video_title: str,
    *,
    max_subject_chars: int = 36,
) -> str:
    """
    Produces a tight, scannable Antigravity sidebar title: `YYYY-MM-DD <Short Hook>`
    (`<= 36` subject chars / `<= 47` total chars by default) derived directly from the
    live YouTube/Strava title so chats stay compact and immediately recognizable.
    """
    raw = (video_title or "").strip()
    m_lead = LEADING_DATE_RE.match(raw)
    if m_lead:
        raw = m_lead.group(2).strip()

    # Strip bracketed format noise (`[4K]`, `(4K UHD)`) and trailing location pipes (`| Palm Springs`, `· Mallorca`)
    subj = re.sub(r"\s*[\[\(](?:4k|uhd|hd|cc|en|ru|ua)[^\]\)]*[\]\)]", "", raw, flags=re.IGNORECASE).strip()
    for sep in (" | ", " — ", " – ", " · "):
        if sep in subj:
            left = subj.split(sep, 1)[0].strip()
            if len(left.split()) >= 2 and len(left) >= 10:
                subj = left
                break

    subj = _normalize_shouting_caps(subj)
    subj = subj.replace("_", " ").strip("\"'“”")
    subj = re.sub(r"\s+", " ", subj).strip(" -–—·|,;:")
    if not subj:
        return date_str

    full_words = subj.split()
    was_truncated = len(subj) > max_subject_chars
    if was_truncated:
        # Prefer a clean clause separator (including opening ` (` / ` [`) between char 12 and max_subject_chars
        best_clause = ""
        for sep in (", ", " & ", " + ", ": ", " - ", " vs. ", " vs ", " (", " ["):
            idx = subj.rfind(sep, 0, max_subject_chars + 1)
            if idx >= 12:
                cand = subj[:idx].strip(" -–—·|,;:")
                if len(cand) > len(best_clause):
                    best_clause = cand
        if best_clause:
            subj = best_clause
        else:
            cut = subj[: max_subject_chars + 1].rsplit(" ", 1)[0].strip()
            subj = cut if len(cut) >= 10 else subj[:max_subject_chars].strip()
        # Never emit an unclosed `(`, `[`, `«`, `“`, or `"` after truncation
        for op, cl in (("(", ")"), ("[", "]"), ("«", "»"), ("“", "”")):
            lo, lc = subj.rfind(op), subj.rfind(cl)
            if lo > lc:
                subj = (subj[:lo] if lo >= 10 else subj[:lo] + subj[lo + 1 :]).strip(" -–—·|,;:")
        if subj.count('"') % 2 == 1:
            lq = subj.rfind('"')
            subj = (subj[:lq] if (lq >= 10 and lq < len(subj) - 1) else subj[:lq] + subj[lq + 1 :]).strip(" -–—·|,;:")

    tokens = subj.split()
    # If truncation ended on a possessive (`Designer's`, `Springs'`) and the next word is short (`Eyes`, `Secret`), include it cleanly
    if (
        was_truncated
        and tokens
        and tokens[-1].endswith(("'s", "’s", "s'", "s’"))
        and len(full_words) > len(tokens)
        and len(full_words[len(tokens)]) <= 7
    ):
        tokens.append(full_words[len(tokens)])
    # If word-truncation chopped off a unit (`at 28 [MPH]`, `in 8 [Hours]`), drop the orphaned preposition + bare number
    if (
        was_truncated
        and len(tokens) > 3
        and re.fullmatch(r"\d+(?:\.\d+)?", tokens[-1].strip(".,:;"))
        and tokens[-2].lower().strip(".,:;") in _DANGLING_TAIL_WORDS
    ):
        tokens.pop()
    while len(tokens) > 2 and tokens[-1].lower().strip(".,:;!?") in _DANGLING_TAIL_WORDS:
        tokens.pop()
    clean = " ".join(tokens).strip(" -–—·|,;:")
    if clean and clean[0].islower():
        clean = clean[0].upper() + clean[1:]
    return f"{date_str} {clean}" if clean else date_str


def _call_conversation_api(method: str, payload: dict[str, Any]) -> Optional[dict[str, Any]]:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not token:
        return None
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": token,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def list_all_top_level_conversations(max_pages: int = 3) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    page_token: Optional[str] = None
    for _ in range(max_pages):
        body: dict[str, Any] = {"pageSize": 100, "includeArchived": False}
        if page_token:
            body["pageToken"] = page_token
        resp = _call_conversation_api("ListConversations", body)
        if not resp:
            break
        for c in resp.get("conversations", []):
            meta = c.get("metadata") or {}
            if not meta.get("parentConversationId"):
                out.append(c)
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return out


def _update_chat_title_state_cache(cid: str, new_title: str) -> None:
    try:
        CHAT_TITLE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        state: dict[str, str] = {}
        if CHAT_TITLE_STATE_FILE.exists():
            loaded = json.loads(CHAT_TITLE_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        state[cid] = new_title
        tmp = CHAT_TITLE_STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(CHAT_TITLE_STATE_FILE)
    except Exception:
        pass


def resolve_catalog_and_raw_dirs(project_or_catalog_dir: Path | str) -> tuple[Path, Optional[Path]]:
    p = Path(project_or_catalog_dir).expanduser().resolve()
    project_name = p.name
    m_year = re.match(r"^(20\d{2})", project_name)
    year = m_year.group(1) if m_year else "2026"
    cat_root = get_project_catalog_root()
    cat_dir = p if (cat_root in p.parents) else (cat_root / year / project_name)

    raw_dir: Optional[Path] = None
    if p != cat_dir and p.exists():
        raw_dir = p
    else:
        for base in (get_hot_media_dir(), get_cold_media_dir()):
            if base:
                cand = Path(base) / year / project_name
                if cand.exists():
                    raw_dir = cand
                    break
    return cat_dir, raw_dir


def record_project_conversation_id(
    project_or_catalog_dir: Path | str,
    conversation_id: Optional[str] = None,
) -> list[str]:
    """
    Records the active top-level Antigravity `conversation_id` into `project_manifest.json`
    and `youtube_metadata.json` so future title refreshes always find the exact chat.
    """
    if conversation_id is None and _is_running_under_pytest():
        return []
    cid = (conversation_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    cat_dir, _ = resolve_catalog_and_raw_dirs(project_or_catalog_dir)
    proj_date = extract_project_date(cat_dir.name)
    existing_ids: list[str] = []

    for fname in ("project_manifest.json", "youtube_metadata.json"):
        fpath = cat_dir / fname
        if fpath.exists():
            try:
                d = json.loads(fpath.read_text(encoding="utf-8"))
                for item in d.get("conversation_ids") or []:
                    if item and item not in existing_ids:
                        existing_ids.append(str(item))
            except Exception:
                pass

    if cid and cid not in existing_ids:
        # Ensure we don't record a subagent child conversation or hijack another project's chat
        skip_bind = False
        info = _call_conversation_api("GetConversation", {"conversationId": cid})
        if info:
            conv_obj = info.get("conversation") if isinstance(info.get("conversation"), dict) else info
            if (conv_obj.get("metadata") or {}).get("parentConversationId"):
                skip_bind = True
            ann = conv_obj.get("annotations") or {}
            if conversation_id is None:
                for t in ann.get("tags") or []:
                    if str(t).startswith("folder:") and str(t)[7:] != cat_dir.name:
                        skip_bind = True
                m_lead = LEADING_DATE_RE.match(str(ann.get("title") or ""))
                if m_lead and proj_date and m_lead.group(1) != proj_date:
                    skip_bind = True
        if not skip_bind:
            existing_ids.append(cid)

    if existing_ids and cat_dir.exists():
        for fname in ("project_manifest.json", "youtube_metadata.json"):
            fpath = cat_dir / fname
            if fpath.exists():
                try:
                    d = json.loads(fpath.read_text(encoding="utf-8"))
                    if d.get("conversation_ids") != existing_ids:
                        d["conversation_ids"] = existing_ids
                        fpath.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass
    return existing_ids


def parse_primary_title_from_storyboard(storyboard_path: Path) -> Optional[str]:
    if not storyboard_path.exists():
        return None
    txt = storyboard_path.read_text(encoding="utf-8")
    patterns = [
        r"\*\s*\*\*Primary[^*]*\*\*[:\s]+`?([^`\n]+)`?",
        r"-\s*\*\*Primary[^*]*\*\*[:\s]+`?([^`\n]+)`?",
    ]
    for pat in patterns:
        m = re.search(pat, txt, flags=re.IGNORECASE)
        if m:
            cand = m.group(1).strip().strip("\"'`")
            if cand and "TBD" not in cand and len(cand) >= 6:
                return cand
    return None


def resolve_authoritative_project_title(cat_dir: Path) -> tuple[Optional[str], dict[str, Any]]:
    meta_path = cat_dir / "youtube_metadata.json"
    meta: dict[str, Any] = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    project_name = cat_dir.name
    raw_slug_clean = project_name.replace("_", " ").strip().lower()

    yt_title = str(meta.get("title") or "").strip()
    # Prefer English localization for Antigravity sidebar navigation when primary metadata is Cyrillic
    if yt_title and re.search(r"[А-Яа-яЁё]", yt_title):
        en_loc = str(((meta.get("localizations") or {}).get("en") or {}).get("title") or "").strip()
        if en_loc:
            yt_title = en_loc
    if yt_title and yt_title.lower() != raw_slug_clean:
        return yt_title, meta

    sb_title = parse_primary_title_from_storyboard(cat_dir / "Storyboard.md")
    if sb_title and sb_title.lower() != raw_slug_clean:
        return sb_title, meta

    return (yt_title or None), meta


def _safe_webloc_filename(video_title: str) -> str:
    cleaned = re.sub(r"[/:\\]+", "·", (video_title or "").strip())
    cleaned = re.sub(r"[\x00-\x1f]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > 72:
        cleaned = cleaned[:72].rsplit(" ", 1)[0].strip()
    return f"YT — {cleaned}.webloc"


def _set_macos_finder_spotlight_comment(folder: Path, comment: str) -> None:
    if sys.platform != "darwin" or not folder.exists():
        return
    try:
        bplist = plistlib.dumps(comment, fmt=plistlib.FMT_BINARY)
        subprocess.run(
            ["/usr/bin/xattr", "-wx", "com.apple.metadata:kMDItemFinderComment", bplist.hex(), str(folder)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def sync_project_finder_webloc_and_spotlight(
    project_name: str,
    video_title: str,
    youtube_url: str,
    *,
    strava_title: str = "",
    catalog_dir: Optional[Path] = None,
    raw_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> list[Path]:
    """
    Writes/updates `YT — <Full YouTube Title>.webloc` and stamps `kMDItemFinderComment`
    inside `catalog_dir` and `raw_dir` so Finder & Spotlight (`Cmd+Space`) locate the immutable
    `YYYY-MM-DD_<Slug>` folder immediately by any word in its current YouTube title.
    """
    if not video_title or not youtube_url or "YOUR_VIDEO" in youtube_url:
        return []
    webloc_name = _safe_webloc_filename(video_title)
    webloc_bytes = plistlib.dumps({"URL": youtube_url}, fmt=plistlib.FMT_XML)
    comment = f"YouTube: {video_title} | {youtube_url}"
    if strava_title:
        comment += f" | Strava: {strava_title}"
    comment += f" | Folder: {project_name}"

    written: list[Path] = []
    for target_dir in (catalog_dir, raw_dir):
        if not target_dir or not target_dir.exists() or not target_dir.is_dir():
            continue
        out_file = target_dir / webloc_name
        if not dry_run:
            for old in target_dir.glob("YT — *.webloc"):
                if old.name != webloc_name:
                    old.unlink(missing_ok=True)
            out_file.write_bytes(webloc_bytes)
            _set_macos_finder_spotlight_comment(target_dir, comment)
        written.append(out_file)
    return written


def _slug_tokens(project_name: str) -> set[str]:
    m = LEADING_DATE_RE.match(project_name)
    tail = m.group(2) if m else project_name
    toks = {
        t.lower()
        for t in re.split(r"[^A-Za-z0-9]+", tail)
        if len(t) >= 2 and t.lower() not in _SLUG_STOPWORDS
    }
    return toks


def match_conversations_to_projects(
    conversations: list[dict[str, Any]],
    catalog_dirs: list[Path],
) -> dict[str, list[dict[str, Any]]]:
    """
    Deterministically maps top-level Antigravity conversations to `04_Project_Catalog/YEAR/<project>`
    folders via recorded `conversation_ids`, `folder:<name>` tags, exact slug mentions, or
    same-date + slug-token overlap (never touching unrelated non-movie chats).
    """
    by_project: dict[str, list[dict[str, Any]]] = {d.name: [] for d in catalog_dirs}
    claimed_cids: set[str] = set()

    # Load recorded conversation_ids per project
    recorded_map: dict[str, str] = {}
    for d in catalog_dirs:
        for fname in ("youtube_metadata.json", "project_manifest.json"):
            fp = d / fname
            if fp.exists():
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    for cid in data.get("conversation_ids") or []:
                        if cid:
                            recorded_map[str(cid)] = d.name
                except Exception:
                    pass

    # Pass 1: Explicit tag or recorded conversation_id or exact folder string in title/summary
    for conv in conversations:
        cid = str(conv.get("id") or "")
        if not cid:
            continue
        ann = conv.get("annotations") or {}
        tags = [str(t) for t in (ann.get("tags") or [])]
        title = str(ann.get("title") or "")
        summary = str((conv.get("state") or {}).get("summary") or "")
        hay = f"{title}\n{summary}"

        matched_proj: Optional[str] = None
        for t in tags:
            if t.startswith("folder:") and t[7:] in by_project:
                matched_proj = t[7:]
                break
        if not matched_proj and cid in recorded_map and recorded_map[cid] in by_project:
            matched_proj = recorded_map[cid]
        if not matched_proj:
            for d in catalog_dirs:
                if d.name in title:
                    matched_proj = d.name
                    break
        if matched_proj:
            by_project[matched_proj].append(conv)
            claimed_cids.add(cid)

    # Pass 2: Exact leading `YYYY-MM-DD` match + strong folder-slug token overlap
    dirs_by_date: dict[str, list[Path]] = {}
    for d in catalog_dirs:
        dt_str = extract_project_date(d.name)
        if dt_str:
            dirs_by_date.setdefault(dt_str, []).append(d)

    for conv in conversations:
        cid = str(conv.get("id") or "")
        if not cid or cid in claimed_cids:
            continue
        ann = conv.get("annotations") or {}
        title = str(ann.get("title") or "").strip()
        summary = str((conv.get("state") or {}).get("summary") or "").strip()
        m_dt = LEADING_DATE_RE.match(title)
        if not m_dt:
            continue
        c_date = m_dt.group(1)
        cands = dirs_by_date.get(c_date) or []
        if not cands:
            continue

        conv_tokens = {
            t.lower()
            for t in re.split(r"[^A-Za-z0-9]+", f"{m_dt.group(2)} {summary}")
            if len(t) >= 2 and t.lower() not in _SLUG_STOPWORDS
        }
        best_proj: Optional[str] = None
        best_score = 0.0
        for d in cands:
            stoks = _slug_tokens(d.name)
            if not stoks:
                continue
            overlap = len(stoks & conv_tokens)
            ratio = overlap / float(len(stoks))
            if (overlap >= 2 or (len(stoks) == 1 and overlap == 1)) and ratio >= 0.5 and ratio > best_score:
                best_score = ratio
                best_proj = d.name
        if best_proj:
            by_project[best_proj].append(conv)
            claimed_cids.add(cid)

    return by_project


def sync_project_titles(
    project_or_catalog_dir: Path | str,
    *,
    conversations_cache: Optional[list[dict[str, Any]]] = None,
    sync_strava: bool = False,
    dry_run: bool = False,
    max_subject_chars: int = 36,
) -> dict[str, Any]:
    """
    Synchronizes a single project's current movie/YouTube title across:
      - Antigravity Chat Sidebar (`YYYY-MM-DD <Tight Short Title>`) + `annotations.tags`
      - Finder `YT — <Full Title>.webloc` + Spotlight comment
      - Strava ride name (when `sync_strava=True` and not `lab_exercise`)
    """
    if _is_running_under_pytest() and conversations_cache is None and not dry_run:
        return {"project_name": Path(project_or_catalog_dir).name, "status": "skipped_under_pytest"}
    cat_dir, raw_dir = resolve_catalog_and_raw_dirs(project_or_catalog_dir)
    project_name = cat_dir.name
    date_str = extract_project_date(project_name) or time.strftime("%Y-%m-%d")

    if not dry_run:
        record_project_conversation_id(cat_dir)

    live_title, meta = resolve_authoritative_project_title(cat_dir)
    if not live_title:
        return {"project_name": project_name, "status": "skipped_no_title"}

    vid_id = str(meta.get("published_video_id") or meta.get("youtube_video_id") or "").strip()
    yt_url = str(meta.get("published_youtube_url") or (f"https://www.youtube.com/watch?v={vid_id}" if vid_id else "")).strip()
    s_aid = meta.get("strava_activity_id")
    release_tier = str(meta.get("release_tier") or "main_feature").strip().lower()

    sidebar_title = compact_sidebar_chat_title(date_str, live_title, max_subject_chars=max_subject_chars)

    # 1. Optional Strava title sync (e.g. when YouTube title was refreshed later)
    strava_synced_name = str(meta.get("strava_synced_title") or "")
    if sync_strava and vid_id and release_tier != "lab_exercise" and str(meta.get("strava_publishing", "")).lower() != "skip":
        try:
            from agvs_core.strava_intel import (
                clean_strava_title_from_video_title,
                prepend_youtube_link_to_strava,
                resolve_project_strava_activity,
            )
            if not s_aid:
                s_res = resolve_project_strava_activity(cat_dir)
                if s_res:
                    s_aid = s_res["activity_id"]
                    meta["strava_activity_id"] = s_aid
                    meta["strava_url"] = s_res["strava_url"]
            if s_aid and not bool(meta.get("strava_leave_title_as_is")):
                explicit_wry = str(meta.get("strava_custom_title") or "").strip()
                target_strava = explicit_wry[:100].strip() if explicit_wry else clean_strava_title_from_video_title(live_title)
                if target_strava and target_strava != strava_synced_name:
                    if not dry_run:
                        lres = prepend_youtube_link_to_strava(
                            video_id_or_url=yt_url,
                            activity_id=int(s_aid),
                            project_dir=str(cat_dir),
                            new_title=target_strava,
                            story_teaser=str(meta.get("strava_story_teaser") or "").strip() or None,
                        )
                        strava_synced_name = lres.get("activity_name", target_strava)
                        meta["strava_synced_title"] = strava_synced_name
                        (cat_dir / "youtube_metadata.json").write_text(
                            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
                        )
                    else:
                        strava_synced_name = target_strava
        except Exception:
            pass

    # 1b. Optional RideWithGPS title sync when RWGPS Keychain credentials exist
    rwgps_synced_name = str(meta.get("rwgps_synced_title") or "")
    if sync_strava and release_tier != "lab_exercise" and str(meta.get("rwgps_publishing", "")).lower() != "skip":
        try:
            from agvs_core.ridewithgps_intel import (
                clean_rwgps_title_from_video_title,
                has_rwgps_write_credentials,
                prepend_youtube_link_to_rwgps,
                resolve_project_rwgps_trip,
            )

            r_tid = meta.get("rwgps_trip_id")
            if not r_tid:
                r_res = resolve_project_rwgps_trip(cat_dir)
                if r_res:
                    r_tid = r_res["trip_id"]
                    meta["rwgps_trip_id"] = r_tid
                    meta["rwgps_url"] = r_res["rwgps_url"]
            if r_tid and not bool(meta.get("rwgps_leave_title_as_is") or meta.get("strava_leave_title_as_is")):
                explicit_wry = str(meta.get("strava_custom_title") or "").strip()
                target_rwgps = explicit_wry or clean_rwgps_title_from_video_title(live_title)
                if target_rwgps and target_rwgps != rwgps_synced_name:
                    if not dry_run and has_rwgps_write_credentials():
                        r_upd = prepend_youtube_link_to_rwgps(
                            video_id_or_url=yt_url or None,
                            trip_id=int(r_tid),
                            project_dir=cat_dir,
                            new_title=target_rwgps,
                            story_teaser=str(meta.get("strava_story_teaser") or "").strip() or None,
                        )
                        rwgps_synced_name = r_upd.get("trip_name", target_rwgps)
                        meta["rwgps_synced_title"] = rwgps_synced_name
                        (cat_dir / "youtube_metadata.json").write_text(
                            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
                        )
                    elif dry_run:
                        rwgps_synced_name = target_rwgps
        except Exception:
            pass

    # 2. Finder `.webloc` + Spotlight comment
    weblocs = sync_project_finder_webloc_and_spotlight(
        project_name,
        live_title,
        yt_url,
        strava_title=strava_synced_name,
        catalog_dir=cat_dir,
        raw_dir=raw_dir,
        dry_run=dry_run,
    )

    # 3. Antigravity Conversation Sidebar Title + Tags
    convs = conversations_cache if conversations_cache is not None else list_all_top_level_conversations()
    matched = match_conversations_to_projects(convs, [cat_dir]).get(project_name, [])
    renamed_chats: list[dict[str, Any]] = []

    desired_tags = [f"folder:{project_name}"]
    if vid_id:
        desired_tags.append(f"yt:{vid_id}")
    if s_aid:
        desired_tags.append(f"strava:{s_aid}")

    for conv in matched:
        cid = str(conv.get("id") or "")
        ann = conv.get("annotations") or {}
        old_title = str(ann.get("title") or "").strip()
        old_tags = [str(t) for t in (ann.get("tags") or [])]
        preserved_other_tags = [
            t for t in old_tags
            if not (t.startswith("folder:") or t.startswith("yt:") or t.startswith("strava:"))
        ]
        merged_tags = preserved_other_tags + desired_tags

        if old_title != sidebar_title or old_tags != merged_tags:
            if not dry_run:
                _call_conversation_api(
                    "UpdateConversation",
                    {
                        "conversationId": cid,
                        "annotations": {"title": sidebar_title, "tags": merged_tags},
                    },
                )
                _update_chat_title_state_cache(cid, sidebar_title)
                record_project_conversation_id(cat_dir, conversation_id=cid)
            renamed_chats.append({"id": cid[:8], "old_title": old_title, "new_title": sidebar_title, "tags": merged_tags})
        elif not dry_run:
            _update_chat_title_state_cache(cid, sidebar_title)
            record_project_conversation_id(cat_dir, conversation_id=cid)

    return {
        "project_name": project_name,
        "status": "ok",
        "youtube_title": live_title,
        "sidebar_title": sidebar_title,
        "strava_title": strava_synced_name or None,
        "weblocs": [str(p) for p in weblocs],
        "chats_updated": renamed_chats,
    }


def pull_live_youtube_titles_and_sync(
    *,
    year: Optional[str] = None,
    sync_strava: bool = True,
    backfill_all: bool = True,
    dry_run: bool = False,
    max_subject_chars: int = 36,
    youtube_service: Optional[Any] = None,
) -> dict[str, Any]:
    """
    Queries live YouTube Data API v3 in batches of 50 video IDs (1 quota unit) to detect
    any title edits made directly in YouTube Studio on the web, updates `youtube_metadata.json`,
    and synchronizes Antigravity Chat Sidebar Titles, Strava Ride Names, and Finder `.webloc` files.
    """
    cat_root = get_project_catalog_root()
    years = [year] if year else sorted(p.name for p in cat_root.iterdir() if p.is_dir() and re.match(r"^20\d{2}$", p.name))
    all_cat_dirs: list[Path] = []
    for yr in years:
        ydir = cat_root / yr
        if ydir.exists():
            all_cat_dirs.extend(sorted(p for p in ydir.iterdir() if p.is_dir() and extract_project_date(p.name)))

    # Map video_id -> (cat_dir, meta)
    vid_to_proj: dict[str, tuple[Path, dict[str, Any]]] = {}
    for cdir in all_cat_dirs:
        mp = cdir / "youtube_metadata.json"
        if mp.exists():
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
                vid = str(m.get("published_video_id") or m.get("youtube_video_id") or "").strip()
                if vid and len(vid) == 11:
                    vid_to_proj[vid] = (cdir, m)
            except Exception:
                pass

    yt_title_changes: list[dict[str, str]] = []
    changed_projects: set[str] = set()

    if vid_to_proj:
        try:
            if youtube_service is None:
                from agvs_core.youtube_pub import get_youtube_service
                youtube_service = get_youtube_service()
            vids = list(vid_to_proj.keys())
            for i in range(0, len(vids), 50):
                batch_ids = vids[i : i + 50]
                resp = youtube_service.videos().list(part="snippet", id=",".join(batch_ids)).execute()
                for item in resp.get("items", []):
                    vid = item["id"]
                    live_yt_title = str((item.get("snippet") or {}).get("title") or "").strip()
                    if not live_yt_title or vid not in vid_to_proj:
                        continue
                    cdir, m = vid_to_proj[vid]
                    old_local_title = str(m.get("title") or "").strip()
                    if live_yt_title != old_local_title:
                        yt_title_changes.append(
                            {
                                "project_name": cdir.name,
                                "video_id": vid,
                                "old_title": old_local_title,
                                "new_youtube_title": live_yt_title,
                            }
                        )
                        changed_projects.add(cdir.name)
                        if not dry_run:
                            m["title"] = live_yt_title
                            (cdir / "youtube_metadata.json").write_text(
                                json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8"
                            )
                            from agvs_core.youtube_pub import register_in_archive_index
                            register_in_archive_index(m, f"https://www.youtube.com/watch?v={vid}")
        except Exception as exc:
            print(f"[warn] Live YouTube title pull skipped: {exc}", file=sys.stderr)

    convs = list_all_top_level_conversations()
    # Pre-match across all catalog dirs at once so multi-project same-date disambiguation sees every sibling
    matched_map = match_conversations_to_projects(convs, all_cat_dirs)

    results: list[dict[str, Any]] = []
    for cdir in all_cat_dirs:
        if not backfill_all and cdir.name not in changed_projects:
            continue
        proj_convs = matched_map.get(cdir.name, [])
        res = sync_project_titles(
            cdir,
            conversations_cache=proj_convs,
            sync_strava=bool(sync_strava and cdir.name in changed_projects),
            dry_run=dry_run,
            max_subject_chars=max_subject_chars,
        )
        if res.get("chats_updated") or res.get("weblocs") or cdir.name in changed_projects:
            results.append(res)

    return {
        "status": "ok",
        "dry_run": dry_run,
        "youtube_web_title_changes": yt_title_changes,
        "synced_projects": results,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync YouTube titles <-> Antigravity Chat Sidebar ('YYYY-MM-DD Short Title') <-> Strava <-> Finder .webloc"
    )
    parser.add_argument("--project", help="Sync a single project folder or catalog path")
    parser.add_argument("--pull-youtube", action="store_true", help="Pull latest live titles from YouTube API first (catches web edits)")
    parser.add_argument("--backfill", action="store_true", help="Backfill all catalog projects, chat titles/tags, and Finder .weblocs")
    parser.add_argument("--year", help="Optional year filter (e.g. 2026)")
    parser.add_argument("--sync-strava", action="store_true", help="Also sync Strava ride names on changed titles / target project")
    parser.add_argument("--max-chars", type=int, default=36, help="Max subject chars after YYYY-MM-DD for tight sidebar fit (default: 36)")
    parser.add_argument("--dry-run", action="store_true", help="Preview renames without modifying chats, Strava, or disk")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    if args.project:
        out = sync_project_titles(
            args.project,
            sync_strava=args.sync_strava,
            dry_run=args.dry_run,
            max_subject_chars=args.max_chars,
        )
        if args.json:
            print(json.dumps(out, indent=2, ensure_ascii=False))
        else:
            prefix = "[DRY-RUN]" if args.dry_run else "[SYNCED]"
            print(f"{prefix} {out.get('project_name')}: sidebar='{out.get('sidebar_title')}' | chats={len(out.get('chats_updated', []))} | weblocs={len(out.get('weblocs', []))}")
        return 0

    out = pull_live_youtube_titles_and_sync(
        year=args.year,
        sync_strava=args.sync_strava or args.pull_youtube,
        backfill_all=args.backfill or not args.pull_youtube,
        dry_run=args.dry_run,
        max_subject_chars=args.max_chars,
    )
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        prefix = "[DRY-RUN]" if args.dry_run else "[SYNCED]"
        for chg in out["youtube_web_title_changes"]:
            print(f"{prefix} YouTube Web Edit Detected ({chg['video_id']}): {chg['old_title']!r} -> {chg['new_youtube_title']!r}")
        for r in out["synced_projects"]:
            for ch in r.get("chats_updated", []):
                print(f"{prefix} Chat {ch['id']} ({r['project_name']}): {ch['old_title']!r} -> {ch['new_title']!r}")
        print(f"{prefix} Processed {len(out['synced_projects'])} project(s), {len(out['youtube_web_title_changes'])} YouTube web title change(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
