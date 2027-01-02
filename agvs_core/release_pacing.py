"""
agvs_core/release_pacing.py
Project-Wide Multi-Chat Release Air-Traffic Controller, Dual-Lane FIFO Slot Allocator,
Collision Guard & Singleton `launchd` Dispatcher (`agvs-release-queue`).

Coordinates all isolated Antigravity chat threads, git worktrees, and CLI sessions through
one `fcntl.flock`-serialized state in `~/.config/antigravity_studio/`:
  - `public_release_ledger.json` (historical public flips hydrated from catalog + live YouTube)
  - `release_queue.json` (project-wide FIFO queue of `unlisted -> public` flips)
  - `release_gate.lock` (POSIX exclusive file lock preventing cross-chat race conditions)
  - `~/Library/LaunchAgents/com.akomlik.agvs.release-queue.plist` (singleton 15-min + wake dispatcher)

Enforces the 4 AGVS cadence rules + Priority-FIFO lane ordering across both past releases AND pending reservations:
  (a) Same-Language Collision (< 84h / 3.5 days, ~2 videos/week) between `main_feature` releases (`EN` vs `EN`, `RU` vs `RU`)
  (b) Same-Project `Option B` Sibling Collision (< 12h hard floor; >= 18h recommended FIFO stagger)
  (c) Daily Cap Exceeded (> 1 `EN` or > 1 `RU` or > 2 total public flips within any 24h window)
  (d) Lab Leak (`release_tier == "lab_exercise"` requested as `public`)
  (e) Priority Lanes (`high` > `normal` > `low`, plus `--front` / `prioritize`) & Suspended Dry-Spell Reserve Vault (`status == "suspended"`)
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import plistlib
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from agvs_core.config import get_hot_media_dir, get_project_catalog_root, get_studio_root

LAB_EXERCISE_PLAYLIST_TITLE = "AGVS Filmmaking & Gear Lab"
SAME_LANGUAGE_MIN_SPACING_HOURS = 84.0
GLOBAL_CROSS_MOVIE_MIN_SPACING_HOURS = 24.0
OPTION_B_SIBLING_MIN_SPACING_HOURS = 12.0
OPTION_B_RECOMMENDED_STAGGER_HOURS = 18.0
DAILY_CAP_WINDOW_HOURS = 24.0
LIVE_UPLOADS_HYDRATE_MAX_RESULTS = 12

_LOCK_TLS = threading.local()

RELEASE_PRIORITY_RANKS: dict[str, int] = {
    "high": 0,
    "normal": 1,
    "low": 2,
}


def normalize_release_priority(priority: str | int | None) -> str:
    """Normalize queue priority to `'high'`, `'normal'` (default), or `'low'`."""
    if priority is None:
        return "normal"
    s = str(priority).strip().lower()
    if s in ("high", "urgent", "front", "p0", "0"):
        return "high"
    if s in ("low", "backlog", "reserve", "p2", "2"):
        return "low"
    return "normal"


def release_priority_rank(priority: str | int | None) -> int:
    return RELEASE_PRIORITY_RANKS[normalize_release_priority(priority)]

# Local daytime publishing window (07:30–20:00 local system time; overnight slots snap to 07:30 local)
DAYTIME_WINDOW_START_HM: tuple[int, int] = (7, 30)
DAYTIME_WINDOW_END_HM: tuple[int, int] = (20, 0)

CANONICAL_LAUNCHD_LABEL = "com.akomlik.agvs.release-queue"
LAUNCHD_INTERVAL_SECONDS = 900  # 15 minutes (+ RunAtLoad=True on login/wake)


class ReleaseCadenceChallengeError(RuntimeError):
    """Raised when a requested `public` upload or `unlisted -> public` flip violates AGVS release pacing or FIFO rules."""

    def __init__(
        self,
        message: str,
        *,
        reasons: list[str] | None = None,
        recommended_offset: str = "auto",
        next_fifo_slot_utc: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reasons: list[str] = list(reasons or [])
        self.recommended_offset = recommended_offset
        self.next_fifo_slot_utc = next_fifo_slot_utc


def _norm_lang(lang: str | None) -> str:
    clean = str(lang or "en").strip().lower()
    if clean == "uk":
        return "ua"
    return clean or "en"


def _norm_tier(tier: str | None) -> str:
    return "lab_exercise" if str(tier or "main_feature").strip().lower() == "lab_exercise" else "main_feature"


def _normalize_project_slug(project_name: str | None) -> str:
    raw = str(project_name or "").strip().lower()
    if not raw or raw.startswith("__probe_"):
        return ""
    norm = re.sub(r"[\s\-]+", "_", raw)
    norm = re.sub(r"_(?:ru|en|ua|uk|es)$", "", norm)
    return norm


def is_same_project_sibling(proj_a: str | None, proj_b: str | None) -> bool:
    """Return True iff `proj_a` and `proj_b` refer to editions of the exact same project (`Option B` siblings)."""
    sa = _normalize_project_slug(proj_a)
    sb = _normalize_project_slug(proj_b)
    return bool(sa and sb and sa == sb)


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _local_tz() -> dt.tzinfo:
    return dt.datetime.now().astimezone().tzinfo or dt.timezone.utc


def format_utc_iso(ts: dt.datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_local_human(ts: str | dt.datetime, *, local_tz: dt.tzinfo | None = None) -> str:
    parsed = parse_utc_iso(ts)
    tz = local_tz or _local_tz()
    return parsed.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")


def parse_utc_iso(value: str | dt.datetime) -> dt.datetime:
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.timezone.utc) if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    s = str(value or "").strip()
    if not s:
        raise ValueError("Empty UTC timestamp string")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(s)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def parse_delay_or_iso_utc(spec: str, *, now_utc: dt.datetime | None = None) -> dt.datetime:
    """Parse `'auto'`/`'fifo'`/`'now'`, `'+18h'`, `'+48h'`, `'+90m'`, `'+2d'`, or an explicit ISO-8601 UTC timestamp."""
    base = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    raw = str(spec or "").strip()
    if not raw or raw.lower() in ("auto", "fifo", "next", "now", "+0h", "+0m"):
        return base
    m = re.fullmatch(r"\+?\s*(\d+(?:\.\d+)?)\s*([hmdHMD])", raw)
    if m:
        qty = float(m.group(1))
        unit = m.group(2).lower()
        if unit == "h":
            return base + dt.timedelta(hours=qty)
        if unit == "m":
            return base + dt.timedelta(minutes=qty)
        if unit == "d":
            return base + dt.timedelta(days=qty)
    return parse_utc_iso(raw)


def snap_to_local_daytime_window(
    cand_utc: dt.datetime,
    *,
    local_tz: dt.tzinfo | None = None,
    window_start_hm: tuple[int, int] = DAYTIME_WINDOW_START_HM,
    window_end_hm: tuple[int, int] = DAYTIME_WINDOW_END_HM,
) -> dt.datetime:
    """
    Snap overnight timestamps outside `[07:30, 20:00]` local time forward to `07:30` local time:
      - Before `07:30` local -> `07:30` same morning
      - After `20:00` local  -> `07:30` next morning
      - Inside `[07:30, 20:00]` -> unchanged.
    """
    utc_dt = parse_utc_iso(cand_utc)
    tz = local_tz or _local_tz()
    loc = utc_dt.astimezone(tz)
    sh, sm = window_start_hm
    eh, em = window_end_hm
    start_today = loc.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end_today = loc.replace(hour=eh, minute=em, second=0, microsecond=0)
    if loc < start_today:
        return start_today.astimezone(dt.timezone.utc)
    if loc > end_today:
        next_day = (loc + dt.timedelta(days=1)).replace(hour=sh, minute=sm, second=0, microsecond=0)
        return next_day.astimezone(dt.timezone.utc)
    return utc_dt


def extract_video_id(video_id_or_url: str | None) -> str | None:
    s = str(video_id_or_url or "").strip()
    if not s or "YOUR_VIDEO" in s.upper():
        return None
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    return None


def get_public_release_ledger_path(ledger_path: Path | None = None) -> Path:
    if ledger_path is not None:
        return Path(ledger_path).expanduser().resolve()
    env_override = os.environ.get("AGVS_PUBLIC_RELEASE_LEDGER")
    if env_override:
        return Path(env_override).expanduser().resolve()
    return (Path.home() / ".config" / "antigravity_studio" / "public_release_ledger.json").resolve()


def get_release_queue_path(queue_path: Path | None = None) -> Path:
    if queue_path is not None:
        return Path(queue_path).expanduser().resolve()
    env_override = os.environ.get("AGVS_RELEASE_QUEUE_FILE")
    if env_override:
        return Path(env_override).expanduser().resolve()
    ledger_env = os.environ.get("AGVS_PUBLIC_RELEASE_LEDGER")
    if ledger_env:
        return (Path(ledger_env).expanduser().resolve().parent / "release_queue.json").resolve()
    return (Path.home() / ".config" / "antigravity_studio" / "release_queue.json").resolve()


def get_release_gate_lock_path(queue_path: Path | None = None, ledger_path: Path | None = None) -> Path:
    env_override = os.environ.get("AGVS_RELEASE_GATE_LOCK")
    if env_override:
        return Path(env_override).expanduser().resolve()
    anchor = get_release_queue_path(queue_path) if queue_path is not None else get_public_release_ledger_path(ledger_path)
    return (anchor.parent / "release_gate.lock").resolve()


@contextlib.contextmanager
def release_gate_lock(
    *,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
) -> Iterator[Path]:
    """
    Acquire an exclusive POSIX `fcntl.flock` across all Antigravity chat threads, CLI processes,
    and the background `launchd` daemon before mutating or allocating FIFO release slots.
    Re-entrant within the same thread so nested `hydrate_public_release_ledger` calls never self-deadlock.
    """
    lp = get_release_gate_lock_path(queue_path=queue_path, ledger_path=ledger_path)
    lp_key = str(lp)
    held: dict[str, int] = getattr(_LOCK_TLS, "held_counts", None) or {}
    _LOCK_TLS.held_counts = held
    if held.get(lp_key, 0) > 0:
        held[lp_key] += 1
        try:
            yield lp
        finally:
            held[lp_key] -= 1
        return

    lp.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        held[lp_key] = 1
        yield lp
    finally:
        held.pop(lp_key, None)
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def load_public_release_ledger(ledger_path: Path | None = None) -> list[dict[str, Any]]:
    p = get_public_release_ledger_path(ledger_path)
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        rows = raw.get("releases") if isinstance(raw, dict) else raw
        if not isinstance(rows, list) and isinstance(raw, dict):
            rows = raw.get("entries")
        if isinstance(rows, list):
            return [dict(r) for r in rows if isinstance(r, dict) and r.get("video_id") and r.get("went_public_at_utc")]
    except Exception:
        pass
    return []


def save_public_release_ledger(entries: list[dict[str, Any]], ledger_path: Path | None = None) -> Path:
    p = get_public_release_ledger_path(ledger_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    dedup: dict[str, dict[str, Any]] = {}
    for row in entries:
        vid = str(row.get("video_id") or "").strip()
        ts = str(row.get("went_public_at_utc") or "").strip()
        if not vid or not ts:
            continue
        dedup[vid] = {
            "video_id": vid,
            "project_name": str(row.get("project_name") or ""),
            "lang": _norm_lang(row.get("lang")),
            "release_tier": _norm_tier(row.get("release_tier")),
            "went_public_at_utc": format_utc_iso(parse_utc_iso(ts)),
        }
    ordered = sorted(dedup.values(), key=lambda x: x["went_public_at_utc"])
    payload = {
        "updated_at_utc": format_utc_iso(_utc_now()),
        "releases": ordered,
    }
    tmp_p = p.with_suffix(".json.tmp")
    tmp_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_p.replace(p)
    return p


def record_public_release(
    *,
    video_id: str,
    project_name: str,
    lang: str = "en",
    release_tier: str = "main_feature",
    went_public_at_utc: str | dt.datetime | None = None,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    with release_gate_lock(ledger_path=ledger_path):
        entries = load_public_release_ledger(ledger_path)
        ts_iso = format_utc_iso(parse_utc_iso(went_public_at_utc) if went_public_at_utc is not None else _utc_now())
        norm_tier = _norm_tier(release_tier)
        new_row = {
            "video_id": str(video_id).strip(),
            "project_name": str(project_name).strip(),
            "lang": _norm_lang(lang),
            "release_tier": norm_tier,
            "went_public_at_utc": ts_iso,
        }
        replaced = False
        for idx, row in enumerate(entries):
            if row.get("video_id") == new_row["video_id"]:
                entries[idx] = new_row
                replaced = True
                break
        if not replaced:
            entries.append(new_row)
        save_public_release_ledger(entries, ledger_path=ledger_path)
    return new_row


def _build_non_interactive_youtube_service_for_hydration() -> Any | None:
    """
    Build a read-only YouTube Data API client from cached token/env WITHOUT ever opening an interactive
    OAuth browser window, and strictly disabled during `pytest` or `AGVS_OFFLINE_MODE=1`.
    """
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("AGVS_OFFLINE_MODE") == "1":
        return None
    try:
        from agvs_core.youtube_pub import SCOPES, TOKEN_FILE, load_dotenv_if_needed
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        load_dotenv_if_needed()
        client_id = os.environ.get("GOOGLE_OAUTH_CLIENT_ID")
        client_secret = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET")
        refresh_token = os.environ.get("GOOGLE_OAUTH_REFRESH_TOKEN") or os.environ.get("YOUTUBE_OAUTH_REFRESH_TOKEN")
        creds = None
        if refresh_token and client_id and client_secret:
            creds = Credentials(
                None,
                refresh_token=refresh_token,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=client_id,
                client_secret=client_secret,
                scopes=SCOPES,
            )
            creds.refresh(Request())
        elif TOKEN_FILE.exists():
            creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
        if not creds or not creds.valid:
            return None
        return build("youtube", "v3", credentials=creds, cache_discovery=False)
    except Exception:
        return None


def hydrate_public_release_ledger(
    *,
    catalog_root: Path | None = None,
    youtube: Any | None = None,
    ledger_path: Path | None = None,
    persist: bool = True,
    max_results: int = LIVE_UPLOADS_HYDRATE_MAX_RESULTS,
    auto_live_youtube: bool = True,
) -> list[dict[str, Any]]:
    """
    Under `fcntl.flock`, hydrate `public_release_ledger.json` from disk ledger,
    `04_Project_Catalog/*/*/youtube_metadata.json`, and the live YouTube Data API uploads playlist
    (`maxResults=12`) whenever network & OAuth credentials are reachable so manual Studio flips
    and parallel chats are never missed.
    """
    with release_gate_lock(ledger_path=ledger_path):
        by_vid: dict[str, dict[str, Any]] = {
            str(r["video_id"]): dict(r) for r in load_public_release_ledger(ledger_path)
        }
        catalog_vid_index: dict[str, tuple[str, str, str]] = {}

        cat_dir = Path(catalog_root).expanduser().resolve() if catalog_root is not None else get_project_catalog_root()
        if cat_dir.exists():
            for meta_p in sorted(cat_dir.glob("*/*/youtube_metadata.json")):
                try:
                    meta = json.loads(meta_p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                proj_name = str(meta.get("project_name") or meta_p.parent.name)
                tier = _norm_tier(meta.get("release_tier"))
                prim_lang = _norm_lang(meta.get("default_language") or meta.get("primary_language") or "en")
                priv = str(meta.get("privacy_status") or "unlisted").strip().lower()
                vid = extract_video_id(meta.get("published_video_id") or meta.get("published_youtube_url"))
                if vid:
                    catalog_vid_index[vid] = (proj_name, prim_lang, tier)
                ts_hint = (
                    meta.get("went_public_at_utc")
                    or meta.get("en_flipped_public_at")
                    or meta.get("published_at_utc")
                    or meta.get("strava_crosslinked_at")
                )
                if not ts_hint:
                    ts_hint = format_utc_iso(dt.datetime.fromtimestamp(meta_p.stat().st_mtime, tz=dt.timezone.utc))
                if vid and priv == "public" and vid not in by_vid:
                    by_vid[vid] = {
                        "video_id": vid,
                        "project_name": proj_name,
                        "lang": prim_lang,
                        "release_tier": tier,
                        "went_public_at_utc": format_utc_iso(parse_utc_iso(ts_hint)),
                    }
                ed_priv = str(meta.get("privacy_editions") or "").strip().lower()
                for ed_lang, ed_url in (meta.get("edition_urls") or {}).items():
                    ed_vid = extract_video_id(ed_url)
                    if ed_vid:
                        catalog_vid_index[ed_vid] = (proj_name, _norm_lang(ed_lang), tier)
                    if ed_vid and ed_priv == "public" and ed_vid not in by_vid:
                        by_vid[ed_vid] = {
                            "video_id": ed_vid,
                            "project_name": proj_name,
                            "lang": _norm_lang(ed_lang),
                            "release_tier": tier,
                            "went_public_at_utc": format_utc_iso(parse_utc_iso(ts_hint)),
                        }

        yt_client = youtube
        if yt_client is None and auto_live_youtube and (ledger_path is None or youtube is not None):
            yt_client = _build_non_interactive_youtube_service_for_hydration()

        if yt_client is not None:
            try:
                ch_resp = yt_client.channels().list(part="contentDetails", mine=True).execute()
                uploads_pl = (
                    ((ch_resp.get("items") or [{}])[0].get("contentDetails") or {})
                    .get("relatedPlaylists", {})
                    .get("uploads")
                )
                if uploads_pl:
                    pl_items = (
                        yt_client.playlistItems()
                        .list(part="contentDetails", playlistId=uploads_pl, maxResults=int(max_results))
                        .execute()
                        .get("items", [])
                    )
                    vids = [
                        it.get("contentDetails", {}).get("videoId")
                        for it in pl_items
                        if it.get("contentDetails", {}).get("videoId")
                    ]
                    if vids:
                        v_resp = yt_client.videos().list(part="snippet,status", id=",".join(vids)).execute()
                        for v_it in v_resp.get("items", []):
                            vid = str(v_it.get("id") or "")
                            status = v_it.get("status") or {}
                            snippet = v_it.get("snippet") or {}
                            if vid and status.get("privacyStatus") == "public":
                                cat_match = catalog_vid_index.get(vid)
                                raw_lang = snippet.get("defaultAudioLanguage") or snippet.get("defaultLanguage") or "en"
                                resolved_proj = cat_match[0] if cat_match else str(snippet.get("title") or vid)[:65]
                                resolved_lang = cat_match[1] if cat_match else _norm_lang(str(raw_lang).split("-")[0])
                                resolved_tier = cat_match[2] if cat_match else "main_feature"
                                if vid not in by_vid:
                                    pub_at = snippet.get("publishedAt")
                                    if pub_at:
                                        by_vid[vid] = {
                                            "video_id": vid,
                                            "project_name": resolved_proj,
                                            "lang": resolved_lang,
                                            "release_tier": resolved_tier,
                                            "went_public_at_utc": format_utc_iso(parse_utc_iso(pub_at)),
                                        }
                                elif cat_match and by_vid[vid].get("project_name") != resolved_proj:
                                    by_vid[vid]["project_name"] = resolved_proj
                                    by_vid[vid]["lang"] = resolved_lang
                                    by_vid[vid]["release_tier"] = resolved_tier
            except Exception:
                pass

        merged = sorted(by_vid.values(), key=lambda x: x["went_public_at_utc"])
        if persist and (merged or get_public_release_ledger_path(ledger_path).exists()):
            save_public_release_ledger(merged, ledger_path=ledger_path)
        return merged


# ---------------------------------------------------------------------------
# Drip & Dual-Lane FIFO Queue (`~/.config/antigravity_studio/release_queue.json`)
# ---------------------------------------------------------------------------
def load_release_queue(queue_path: Path | None = None) -> list[dict[str, Any]]:
    p = get_release_queue_path(queue_path)
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        items = raw.get("queue") if isinstance(raw, dict) else raw
        if isinstance(items, list):
            return [dict(it) for it in items if isinstance(it, dict) and it.get("video_id")]
    except Exception:
        pass
    return []


def save_release_queue(items: list[dict[str, Any]], queue_path: Path | None = None) -> Path:
    p = get_release_queue_path(queue_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at_utc": format_utc_iso(_utc_now()),
        "queue": items,
    }
    tmp_p = p.with_suffix(".json.tmp")
    tmp_p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_p.replace(p)
    return p


def _pending_queue_as_virtual_ledger(pending_items: list[dict[str, Any]], *, exclude_video_id: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in pending_items:
        if it.get("status") != "pending":
            continue
        vid = str(it.get("video_id") or "").strip()
        if not vid or (exclude_video_id and vid == exclude_video_id):
            continue
        due = it.get("publish_after_utc")
        if not due:
            continue
        out.append(
            {
                "video_id": vid,
                "project_name": str(it.get("project_name") or ""),
                "lang": _norm_lang(it.get("lang")),
                "release_tier": _norm_tier(it.get("release_tier")),
                "went_public_at_utc": format_utc_iso(parse_utc_iso(due)),
                "_is_pending_queue": True,
            }
        )
    return out


def compute_next_fifo_slot_utc(
    *,
    project_name: str,
    lang: str = "en",
    release_tier: str = "main_feature",
    video_id: str | None = None,
    not_before_utc: dt.datetime | str | None = None,
    now_utc: dt.datetime | str | None = None,
    ledger_entries: list[dict[str, Any]] | None = None,
    pending_queue_entries: list[dict[str, Any]] | None = None,
    ledger_path: Path | None = None,
    queue_path: Path | None = None,
    snap_daytime: bool = True,
    local_tz: dt.tzinfo | None = None,
    sibling_stagger_hours: float = OPTION_B_RECOMMENDED_STAGGER_HOURS,
) -> dt.datetime:
    """
    Deterministic Dual-Lane (`EN` / `RU`) FIFO Slot Allocator shared across all chats:
      1. Never schedules earlier than `max(now_utc, not_before_utc)`.
      2. Preserves strict FIFO order within the same language lane (`EN` after last pending `EN` + 36h;
         `RU` after last pending `RU` + 36h).
      3. Enforces >= 36h same-language spacing, >= `sibling_stagger_hours` (18h default, >= 12h hard floor)
         between Option B siblings of `project_name`, and <= 1 EN + 1 RU (<= 2 total) per rolling 24h window
         against BOTH historical `ledger_entries` AND `pending_queue_entries` from other chat threads.
      4. Snaps overnight slots into the `[07:30, 20:00]` local daytime window when `snap_daytime=True`.
    """
    base_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    floor_dt = parse_utc_iso(not_before_utc) if not_before_utc is not None else base_now
    cand = max(base_now, floor_dt)

    norm_lang = _norm_lang(lang)
    norm_tier = _norm_tier(release_tier)
    if norm_tier == "lab_exercise":
        raise ReleaseCadenceChallengeError(
            f"[Lab Leak] Cannot allocate public FIFO slot for lab_exercise '{project_name}'; keep it 'unlisted' in '{LAB_EXERCISE_PLAYLIST_TITLE}'.",
            reasons=["[Lab Leak] release_tier='lab_exercise'"],
        )

    eff_vid = str(video_id or "").strip() or None
    hist = ledger_entries if ledger_entries is not None else load_public_release_ledger(ledger_path)
    eff_q_path = queue_path if queue_path is not None else (Path(ledger_path).expanduser().resolve().parent / "release_queue.json" if ledger_path is not None and not os.environ.get("AGVS_RELEASE_QUEUE_FILE") else None)
    pend_raw = pending_queue_entries if pending_queue_entries is not None else load_release_queue(eff_q_path)
    virt_pending = _pending_queue_as_virtual_ledger(pend_raw, exclude_video_id=eff_vid)

    # Strict FIFO lane ordering: never leapfrog an already-queued item in the same language lane,
    # enforce >= 18h between same-project Option B siblings, and >= 24h global cross-movie cooldown across unrelated films!
    eff_sibling_h = max(OPTION_B_SIBLING_MIN_SPACING_HOURS, float(sibling_stagger_hours))
    pad = dt.timedelta(minutes=1)
    for vp in virt_pending:
        vp_ts = parse_utc_iso(vp["went_public_at_utc"])
        same_proj = is_same_project_sibling(project_name, vp.get("project_name"))
        if vp["release_tier"] == "main_feature" and vp["lang"] == norm_lang:
            cand = max(cand, vp_ts + dt.timedelta(hours=SAME_LANGUAGE_MIN_SPACING_HOURS) + pad)
        elif same_proj and vp["lang"] != norm_lang:
            cand = max(cand, vp_ts + dt.timedelta(hours=eff_sibling_h) + pad)

    combined: list[dict[str, Any]] = [
        r for r in (list(hist) + virt_pending) if not (eff_vid and str(r.get("video_id") or "").strip() == eff_vid)
    ]
    combined.sort(key=lambda r: str(r.get("went_public_at_utc") or ""))

    for _ in range(32):
        prev = cand
        if snap_daytime:
            cand = snap_to_local_daytime_window(cand, local_tz=local_tz)

        for row in combined:
            try:
                r_ts = parse_utc_iso(row["went_public_at_utc"])
            except Exception:
                continue
            r_lang = _norm_lang(row.get("lang"))
            r_proj = str(row.get("project_name") or "")
            r_tier = _norm_tier(row.get("release_tier"))
            same_proj = is_same_project_sibling(project_name, r_proj)

            # (a) Same-language 84h rule (both backward and forward against pinned reservations)
            if norm_tier == "main_feature" and r_tier == "main_feature" and r_lang == norm_lang:
                gap_s = abs((cand - r_ts).total_seconds())
                if gap_s < SAME_LANGUAGE_MIN_SPACING_HOURS * 3600.0:
                    cand = max(cand, r_ts + dt.timedelta(hours=SAME_LANGUAGE_MIN_SPACING_HOURS) + pad)

            # (b) Same-project Option B sibling stagger (`12-24h`, `+18h` default) vs Global `>= 24h` Cross-Movie Floor
            if same_proj and r_lang != norm_lang:
                req_h = eff_sibling_h if row.get("_is_pending_queue") else max(OPTION_B_SIBLING_MIN_SPACING_HOURS, eff_sibling_h)
                if not row.get("_is_pending_queue"):
                    req_h = eff_sibling_h
                if abs((cand - r_ts).total_seconds()) < req_h * 3600.0:
                    cand = max(cand, r_ts + dt.timedelta(hours=req_h) + pad)
            elif norm_tier == "main_feature" and r_tier == "main_feature" and not same_proj:
                if abs((cand - r_ts).total_seconds()) < GLOBAL_CROSS_MOVIE_MIN_SPACING_HOURS * 3600.0:
                    cand = max(cand, r_ts + dt.timedelta(hours=GLOBAL_CROSS_MOVIE_MIN_SPACING_HOURS) + pad)

        # (c) Rolling 24h cap: at most 1 EN, 1 RU, and 2 total releases in (cand - 24h, cand + 24h)
        win_rows: list[tuple[dt.datetime, str]] = []
        for row in combined:
            try:
                r_ts = parse_utc_iso(row["went_public_at_utc"])
            except Exception:
                continue
            if abs((cand - r_ts).total_seconds()) < DAILY_CAP_WINDOW_HOURS * 3600.0:
                win_rows.append((r_ts, _norm_lang(row.get("lang"))))
        same_lang_24h = [ts for ts, lg in win_rows if lg == norm_lang]
        if same_lang_24h:
            cand = max(cand, max(same_lang_24h) + dt.timedelta(hours=DAILY_CAP_WINDOW_HOURS) + pad)
        elif len(win_rows) >= 2:
            win_rows.sort(key=lambda x: x[0])
            # Advance past the second-most-recent event so <= 1 event remains in trailing 24h
            pivot_ts = win_rows[-2][0]
            cand = max(cand, pivot_ts + dt.timedelta(hours=DAILY_CAP_WINDOW_HOURS) + pad)

        if snap_daytime:
            cand = snap_to_local_daytime_window(cand, local_tz=local_tz)
        if cand == prev:
            break

    return cand


def check_public_release_cadence(
    *,
    project_name: str,
    lang: str = "en",
    release_tier: str = "main_feature",
    target_privacy: str = "unlisted",
    video_id: str | None = None,
    priority: str | int | None = "normal",
    now_utc: dt.datetime | str | None = None,
    force_immediate_public: bool = False,
    ledger_entries: list[dict[str, Any]] | None = None,
    ledger_path: Path | None = None,
    pending_queue_entries: list[dict[str, Any]] | None = None,
    queue_path: Path | None = None,
    include_pending_queue: bool = True,
    simultaneous_option_b_public: bool = False,
) -> None:
    """
    Validate a requested `public` upload or `unlisted -> public` flip against the 4 AGVS cadence rules
    AND any pending cross-chat FIFO reservations in `release_queue.json`.
    Raises `ReleaseCadenceChallengeError` unless `force_immediate_public=True`.
    """
    if str(target_privacy or "unlisted").strip().lower() != "public":
        return
    if force_immediate_public:
        return

    eval_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    norm_lang = _norm_lang(lang)
    norm_tier = _norm_tier(release_tier)
    entries = ledger_entries if ledger_entries is not None else load_public_release_ledger(ledger_path)

    pend_items: list[dict[str, Any]] = []
    if include_pending_queue:
        if pending_queue_entries is not None:
            pend_items = list(pending_queue_entries)
        elif ledger_entries is None or queue_path is not None:
            eff_q_path = (
                queue_path
                if queue_path is not None
                else (
                    Path(ledger_path).expanduser().resolve().parent / "release_queue.json"
                    if ledger_path is not None and not os.environ.get("AGVS_RELEASE_QUEUE_FILE")
                    else None
                )
            )
            pend_items = load_release_queue(eff_q_path)

    reasons: list[str] = []
    recommended_offset = "+24h"

    # (d) Lab Leak
    if norm_tier == "lab_exercise":
        reasons.append(
            f"[Lab Leak] Project '{project_name}' has release_tier='lab_exercise' and must remain 'unlisted' "
            f"(organized in public playlist '{LAB_EXERCISE_PLAYLIST_TITLE}') rather than going 'public'."
        )

    # Simultaneous Option B dual-public check
    if simultaneous_option_b_public:
        reasons.append(
            f"[Same-Project Option B Sibling Collision (< {OPTION_B_SIBLING_MIN_SPACING_HOURS:.0f}h)] "
            f"Both EN and RU editions of '{project_name}' were requested as 'public' simultaneously (0.0h gap). "
            "Upload RU as 'unlisted' first and enqueue both via `agvs-release-queue --enqueue-option-b`."
        )
        recommended_offset = "+18h"

    lang_counts_24h: dict[str, int] = {}
    total_24h = 0

    for row in entries:
        r_vid = str(row.get("video_id") or "").strip()
        if video_id and r_vid and r_vid == str(video_id).strip():
            continue
        try:
            r_ts = parse_utc_iso(row["went_public_at_utc"])
        except Exception:
            continue
        gap_h = abs((eval_now - r_ts).total_seconds()) / 3600.0
        r_lang = _norm_lang(row.get("lang"))
        r_proj = str(row.get("project_name") or "")
        r_tier = _norm_tier(row.get("release_tier"))
        same_proj = is_same_project_sibling(project_name, r_proj)

        # (a) Same-Language Collision (< 84h) between main_feature releases
        if norm_tier == "main_feature" and r_tier == "main_feature" and r_lang == norm_lang and gap_h < SAME_LANGUAGE_MIN_SPACING_HOURS:
            reasons.append(
                f"[Same-Language Collision (< {SAME_LANGUAGE_MIN_SPACING_HOURS:.0f}h)] "
                f"Another {norm_lang.upper()} main_feature ('{r_proj}', video_id={r_vid or '?'}) went public "
                f"{gap_h:.1f}h ago at {format_utc_iso(r_ts)} ({format_local_human(r_ts)})."
            )
            recommended_offset = f"+{int(SAME_LANGUAGE_MIN_SPACING_HOURS)}h"

        # (b) Same-Project Option B Sibling Collision (< 12h) vs Global Cross-Movie Cooldown (< 24h across ANY language lanes!)
        if same_proj and r_lang != norm_lang and gap_h < OPTION_B_SIBLING_MIN_SPACING_HOURS:
            reasons.append(
                f"[Same-Project Option B Sibling Collision (< {OPTION_B_SIBLING_MIN_SPACING_HOURS:.0f}h)] "
                f"Counterpart {r_lang.upper()} edition (video_id={r_vid or '?'}) of '{project_name}' went public "
                f"{gap_h:.1f}h ago at {format_utc_iso(r_ts)} (minimum 12h stagger; +18h..+24h recommended)."
            )
            if not recommended_offset.startswith("+84"):
                recommended_offset = "+18h"
        elif (
            norm_tier == "main_feature"
            and r_tier == "main_feature"
            and not same_proj
            and gap_h < GLOBAL_CROSS_MOVIE_MIN_SPACING_HOURS
        ):
            reasons.append(
                f"[Global Cross-Movie Cooldown (< {GLOBAL_CROSS_MOVIE_MIN_SPACING_HOURS:.0f}h)] "
                f"Unrelated {r_lang.upper()} main_feature ('{r_proj}', video_id={r_vid or '?'}) went public "
                f"{gap_h:.1f}h ago at {format_utc_iso(r_ts)} ({format_local_human(r_ts)}). "
                "The 12-24h stagger window is reserved strictly for same-project Option B EN/RU siblings."
            )
            if not recommended_offset.startswith("+84"):
                recommended_offset = "+24h"

        if gap_h < DAILY_CAP_WINDOW_HOURS:
            lang_counts_24h[r_lang] = lang_counts_24h.get(r_lang, 0) + 1
            total_24h += 1

    # (c) Daily Cap Exceeded (> 1 EN and 1 RU public flip in the same 24h window)
    projected_en = lang_counts_24h.get("en", 0) + (1 if norm_lang == "en" else 0)
    projected_ru = lang_counts_24h.get("ru", 0) + (1 if norm_lang == "ru" else 0)
    projected_this = lang_counts_24h.get(norm_lang, 0) + 1
    if projected_en > 1 or projected_ru > 1 or projected_this > 1 or (total_24h + 1) > 2:
        reasons.append(
            f"[Daily Cap Exceeded] Flipping '{project_name}' ({norm_lang.upper()}) to public at {format_utc_iso(eval_now)} "
            f"would exceed the 24-hour cap of at most 1 EN and 1 RU public flip "
            f"(24h window already has: EN={lang_counts_24h.get('en', 0)}, RU={lang_counts_24h.get('ru', 0)}, total={total_24h})."
        )

    # (e) Cross-Chat Pending FIFO Queue Line-Jump / Collision Check (higher priority may overtake lower priority)
    eval_rank = release_priority_rank(priority)
    active_pending = [
        p
        for p in pend_items
        if p.get("status") == "pending" and str(p.get("video_id") or "").strip() != str(video_id or "").strip()
    ]
    for idx_q, pq in enumerate(active_pending, 1):
        pq_vid = str(pq.get("video_id") or "?")
        pq_proj = str(pq.get("project_name") or "?")
        pq_lang = _norm_lang(pq.get("lang"))
        pq_tier = _norm_tier(pq.get("release_tier"))
        pq_rank = release_priority_rank(pq.get("priority"))
        try:
            pq_due = parse_utc_iso(pq["publish_after_utc"])
        except Exception:
            continue
        gap_pq_h = abs((pq_due - eval_now).total_seconds()) / 3600.0
        same_pq_proj = is_same_project_sibling(project_name, pq_proj)
        if norm_tier == "main_feature" and pq_tier == "main_feature" and pq_lang == norm_lang and pq_rank <= eval_rank:
            reasons.append(
                f"[Cross-Chat FIFO Queue Ahead] Another chat already queued {pq_lang.upper()} main_feature "
                f"'{pq_proj}' (video_id={pq_vid}, priority={normalize_release_priority(pq.get('priority'))}, FIFO #{idx_q}) "
                f"for {format_utc_iso(pq_due)} ({format_local_human(pq_due)}). "
                "Do not jump the FIFO lane (use `--priority high` if this video should go ahead) or create custom launchd jobs."
            )
            recommended_offset = f"+{int(SAME_LANGUAGE_MIN_SPACING_HOURS)}h"
        elif same_pq_proj and pq_lang != norm_lang and gap_pq_h < OPTION_B_SIBLING_MIN_SPACING_HOURS:
            reasons.append(
                f"[Cross-Chat FIFO Sibling Collision] Counterpart {pq_lang.upper()} edition of '{project_name}' "
                f"(video_id={pq_vid}) is already scheduled within {gap_pq_h:.1f}h at {format_utc_iso(pq_due)}."
            )
        elif (
            norm_tier == "main_feature"
            and pq_tier == "main_feature"
            and not same_pq_proj
            and pq_lang != norm_lang
            and pq_rank <= eval_rank
            and gap_pq_h < GLOBAL_CROSS_MOVIE_MIN_SPACING_HOURS
        ):
            reasons.append(
                f"[Global Cross-Movie Cooldown (< {GLOBAL_CROSS_MOVIE_MIN_SPACING_HOURS:.0f}h)] "
                f"Unrelated {pq_lang.upper()} main_feature '{pq_proj}' (video_id={pq_vid}) is already scheduled within "
                f"{gap_pq_h:.1f}h at {format_utc_iso(pq_due)}."
            )

    if reasons:
        next_slot_str = None
        if norm_tier != "lab_exercise":
            try:
                nxt_dt = compute_next_fifo_slot_utc(
                    project_name=project_name,
                    lang=norm_lang,
                    release_tier=norm_tier,
                    video_id=video_id,
                    now_utc=eval_now,
                    ledger_entries=entries,
                    pending_queue_entries=active_pending,
                )
                next_slot_str = f"{format_utc_iso(nxt_dt)} ({format_local_human(nxt_dt)})"
            except Exception:
                next_slot_str = None
        joined = "\n  • ".join(reasons)
        slot_hint = f" Next open {norm_lang.upper()} FIFO slot: {next_slot_str}." if next_slot_str else ""
        msg = (
            f"AGVS Release Air-Traffic Control Challenge for '{project_name}' [{norm_lang.upper()}]:\n"
            f"  • {joined}\n"
            f"Recommended action: Keep this video `unlisted` right now (cross-links and pinned comments work immediately!) "
            f"and enqueue it into the project-wide FIFO gate via `agvs-release-queue enqueue --metadata <youtube_metadata.json>` "
            f"(or `--queue-public {recommended_offset}`).{slot_hint} "
            "NEVER create custom launchd plists; pass `--force-immediate-public` ONLY after explicit operator confirmation."
        )
        raise ReleaseCadenceChallengeError(
            msg,
            reasons=reasons,
            recommended_offset=recommended_offset,
            next_fifo_slot_utc=next_slot_str,
        )


def _resolve_meta_context(
    *,
    metadata_path: Path | None = None,
    project_dir: Path | None = None,
) -> tuple[dict[str, Any], Path | None]:
    mp: Path | None = None
    if metadata_path is not None:
        mp = Path(metadata_path).expanduser().resolve()
    elif project_dir is not None:
        cand = Path(project_dir).expanduser().resolve()
        mp = cand if cand.is_file() else (cand / "youtube_metadata.json")
    if mp and mp.exists():
        try:
            return json.loads(mp.read_text(encoding="utf-8")), mp
        except Exception:
            return {}, mp
    return {}, mp


def _rebalance_pending_items_unlocked(
    items: list[dict[str, Any]],
    *,
    ledger_entries: list[dict[str, Any]],
    now_utc: dt.datetime,
    snap_daytime: bool = True,
    local_tz: dt.tzinfo | None = None,
) -> list[dict[str, Any]]:
    """Recompute `publish_after_utc` for all `pending` items ordered by `(priority_rank, fifo_seq, queued_at_utc)`."""
    pending = [it for it in items if it.get("status") == "pending"]
    non_pending = [it for it in items if it.get("status") != "pending"]
    for it in pending:
        it["priority"] = normalize_release_priority(it.get("priority"))
    pending.sort(
        key=lambda it: (
            release_priority_rank(it.get("priority")),
            int(it.get("fifo_seq") or 10**9),
            str(it.get("queued_at_utc") or ""),
            str(it.get("publish_after_utc") or ""),
        )
    )
    scheduled_so_far: list[dict[str, Any]] = []
    for idx, it in enumerate(pending, 1):
        it["fifo_seq"] = idx
        floor_str = it.get("not_before_utc") or it.get("publish_after_utc")
        floor_dt = parse_utc_iso(floor_str) if floor_str else now_utc
        # Keep Option B RU secondary staggered >= +18h AFTER its EN primary even if a high-priority video pushed EN back!
        if it.get("kind") == "option_b_ru" and it.get("project_name"):
            sib_en = next(
                (
                    s
                    for s in scheduled_so_far
                    if s.get("project_name") == it.get("project_name") and _norm_lang(s.get("lang")) != "ru"
                ),
                None,
            )
            if sib_en and sib_en.get("publish_after_utc"):
                floor_dt = max(
                    floor_dt,
                    parse_utc_iso(sib_en["publish_after_utc"]) + dt.timedelta(hours=OPTION_B_RECOMMENDED_STAGGER_HOURS),
                )
        slot_dt = compute_next_fifo_slot_utc(
            project_name=str(it.get("project_name") or ""),
            lang=str(it.get("lang") or "en"),
            release_tier=str(it.get("release_tier") or "main_feature"),
            video_id=str(it.get("video_id") or ""),
            not_before_utc=floor_dt,
            now_utc=now_utc,
            ledger_entries=ledger_entries,
            pending_queue_entries=scheduled_so_far,
            snap_daytime=bool(it.get("snap_daytime", snap_daytime)),
            local_tz=local_tz,
        )
        it["publish_after_utc"] = format_utc_iso(slot_dt)
        it["publish_after_local"] = format_local_human(slot_dt, local_tz=local_tz)
        scheduled_so_far.append(it)
    scheduled_so_far.sort(key=lambda x: (str(x.get("publish_after_utc") or ""), int(x.get("fifo_seq") or 0)))
    return non_pending + scheduled_so_far


def rebalance_fifo_release_queue(
    *,
    now_utc: dt.datetime | None = None,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    snap_daytime: bool = True,
    local_tz: dt.tzinfo | None = None,
) -> list[dict[str, Any]]:
    base_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    with release_gate_lock(queue_path=queue_path, ledger_path=ledger_path):
        items = load_release_queue(queue_path)
        if ledger_path is None and not os.environ.get("AGVS_PUBLIC_RELEASE_LEDGER"):
            ledger = hydrate_public_release_ledger(persist=True, auto_live_youtube=True)
        else:
            ledger = load_public_release_ledger(ledger_path)
        updated = _rebalance_pending_items_unlocked(
            items,
            ledger_entries=ledger,
            now_utc=base_now,
            snap_daytime=snap_daytime,
            local_tz=local_tz,
        )
        save_release_queue(updated, queue_path=queue_path)
    return [it for it in updated if it.get("status") == "pending"]


def enqueue_public_release(
    *,
    delay_or_iso: str = "auto",
    video_id: str | None = None,
    project_name: str | None = None,
    lang: str = "en",
    kind: str = "public_flip",
    priority: str | int | None = None,
    move_to_front: bool = False,
    metadata_path: Path | None = None,
    project_dir: Path | None = None,
    now_utc: dt.datetime | None = None,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    snap_daytime: bool = True,
    local_tz: dt.tzinfo | None = None,
) -> dict[str, Any]:
    """
    Atomically reserve the next conflict-free Priority-FIFO slot in `release_queue.json` under `fcntl.flock`.
    `priority` (`'high'` > `'normal'` > `'low'`) and `move_to_front=True` allow urgent videos to jump ahead
    of lower-priority queued videos while pushing displaced items cleanly forward by `+84h`.
    """
    meta, mp = _resolve_meta_context(metadata_path=metadata_path, project_dir=project_dir)
    norm_lang = _norm_lang(lang)
    eff_proj = project_name or meta.get("project_name") or (mp.parent.name if mp else "unknown_project")
    eff_tier = _norm_tier(meta.get("release_tier"))
    if eff_tier == "lab_exercise":
        raise ReleaseCadenceChallengeError(
            f"[Lab Leak] Cannot queue 'public' flip for lab_exercise '{eff_proj}'; keep it 'unlisted' in '{LAB_EXERCISE_PLAYLIST_TITLE}'.",
            reasons=["[Lab Leak] release_tier='lab_exercise'"],
        )

    eff_vid = extract_video_id(video_id)
    if not eff_vid and meta:
        if kind == "option_b_ru" or norm_lang == "ru":
            eff_vid = extract_video_id((meta.get("edition_urls") or {}).get("ru"))
        if not eff_vid:
            eff_vid = extract_video_id(meta.get("published_video_id") or meta.get("published_youtube_url"))
    if not eff_vid:
        raise ValueError(
            "Could not resolve YouTube video_id to queue. Pass --video-id <ID> or --metadata <youtube_metadata.json> with published_video_id / edition_urls['ru']."
        )

    base_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    floor_utc = parse_delay_or_iso_utc(delay_or_iso, now_utc=base_now)

    with release_gate_lock(queue_path=queue_path, ledger_path=ledger_path):
        items = load_release_queue(queue_path)
        if ledger_path is None and not os.environ.get("AGVS_PUBLIC_RELEASE_LEDGER"):
            ledger = hydrate_public_release_ledger(persist=True, auto_live_youtube=True)
        else:
            ledger = load_public_release_ledger(ledger_path)

        existing_pending = [it for it in items if it.get("status") == "pending" and it.get("video_id") != eff_vid]
        max_seq = max((int(it.get("fifo_seq") or idx) for idx, it in enumerate(existing_pending, 1)), default=0)
        existing_match = next(
            (it for it in items if it.get("video_id") == eff_vid and it.get("status") in ("pending", "suspended")),
            None,
        )
        eff_prio = normalize_release_priority(
            priority if priority is not None else (("high" if move_to_front else None) or (existing_match or {}).get("priority"))
        )
        if move_to_front:
            assigned_seq = -1
        elif existing_match and existing_match.get("status") == "pending":
            assigned_seq = int(existing_match.get("fifo_seq") or (max_seq + 1))
        else:
            assigned_seq = max_seq + 1

        entry = {
            "fifo_seq": assigned_seq,
            "priority": eff_prio,
            "video_id": eff_vid,
            "project_name": str(eff_proj),
            "lang": norm_lang,
            "release_tier": eff_tier,
            "kind": kind,
            "queued_at_utc": (
                existing_match["queued_at_utc"]
                if existing_match and existing_match.get("queued_at_utc") and not move_to_front
                else ("0000-01-01T00:00:00Z" if move_to_front else format_utc_iso(base_now))
            ),
            "not_before_utc": format_utc_iso(floor_utc),
            "publish_after_utc": format_utc_iso(floor_utc),
            "publish_after_local": format_local_human(floor_utc, local_tz=local_tz),
            "snap_daytime": snap_daytime,
            "metadata_path": str(mp) if mp else (existing_match.get("metadata_path") if existing_match else None),
            "status": "pending",
        }
        if move_to_front:
            # Preserve real queued_at_utc for audit while fifo_seq=-1 guarantees front-of-tier placement during rebalance
            entry["queued_at_utc"] = format_utc_iso(base_now)
        if existing_match is not None:
            for idx, it in enumerate(items):
                if it.get("video_id") == eff_vid and it.get("status") in ("pending", "suspended"):
                    items[idx] = entry
                    break
        else:
            items.append(entry)

        items = _rebalance_pending_items_unlocked(
            items,
            ledger_entries=ledger,
            now_utc=base_now,
            snap_daytime=snap_daytime,
            local_tz=local_tz,
        )
        save_release_queue(items, queue_path=queue_path)
        final_entry = next((it for it in items if it.get("video_id") == eff_vid and it.get("status") == "pending"), entry)
    return final_entry


def enqueue_option_b_pair(
    *,
    metadata_path: Path | None = None,
    project_dir: Path | None = None,
    en_video_id: str | None = None,
    ru_video_id: str | None = None,
    priority: str | int | None = None,
    move_to_front: bool = False,
    now_utc: dt.datetime | None = None,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    snap_daytime: bool = True,
    local_tz: dt.tzinfo | None = None,
) -> dict[str, dict[str, Any]]:
    """Atomically enqueue an Option B project's primary (`EN`) and secondary (`RU`, >= +18h staggered) editions into the FIFO gate."""
    en_entry = enqueue_public_release(
        delay_or_iso="auto",
        video_id=en_video_id,
        lang="en",
        kind="public_flip",
        priority=priority,
        move_to_front=move_to_front,
        metadata_path=metadata_path,
        project_dir=project_dir,
        now_utc=now_utc,
        queue_path=queue_path,
        ledger_path=ledger_path,
        snap_daytime=snap_daytime,
        local_tz=local_tz,
    )
    en_due = parse_utc_iso(en_entry["publish_after_utc"])
    ru_floor = format_utc_iso(en_due + dt.timedelta(hours=OPTION_B_RECOMMENDED_STAGGER_HOURS))
    ru_entry = enqueue_public_release(
        delay_or_iso=ru_floor,
        video_id=ru_video_id,
        lang="ru",
        kind="option_b_ru",
        priority=priority,
        move_to_front=move_to_front,
        metadata_path=metadata_path,
        project_dir=project_dir,
        now_utc=now_utc,
        queue_path=queue_path,
        ledger_path=ledger_path,
        snap_daytime=snap_daytime,
        local_tz=local_tz,
    )
    return {"en": en_entry, "ru": ru_entry}


def set_queued_release_priority(
    video_id: str,
    priority: str | int = "high",
    *,
    move_to_front: bool = False,
    resume_if_suspended: bool = True,
    now_utc: dt.datetime | None = None,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    local_tz: dt.tzinfo | None = None,
) -> dict[str, Any]:
    """Update an already-queued (`pending` or `suspended`) video's priority and rebalance the FIFO schedule."""
    eff_vid = extract_video_id(video_id) or str(video_id).strip()
    norm_prio = normalize_release_priority(priority)
    base_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    with release_gate_lock(queue_path=queue_path, ledger_path=ledger_path):
        items = load_release_queue(queue_path)
        ledger = load_public_release_ledger(ledger_path)
        target_it = next(
            (it for it in items if it.get("video_id") == eff_vid and it.get("status") in ("pending", "suspended")),
            None,
        )
        if target_it is None:
            raise KeyError(f"Video '{eff_vid}' not found among pending or suspended entries in release_queue.json")
        target_it["priority"] = norm_prio
        if target_it.get("status") == "suspended" and resume_if_suspended:
            target_it["status"] = "pending"
            target_it["not_before_utc"] = format_utc_iso(base_now)
            target_it.pop("suspended_at_utc", None)
            target_it.pop("dry_spell_hold_reason", None)
        if move_to_front:
            target_it["fifo_seq"] = -1
        if target_it.get("status") == "pending":
            items = _rebalance_pending_items_unlocked(items, ledger_entries=ledger, now_utc=base_now, local_tz=local_tz)
        save_release_queue(items, queue_path=queue_path)
        updated = next(
            (it for it in items if it.get("video_id") == eff_vid and it.get("status") in ("pending", "suspended")),
            target_it,
        )
    return dict(updated)


def suspend_public_release(
    *,
    video_id: str | None = None,
    project_name: str | None = None,
    lang: str = "en",
    kind: str = "public_flip",
    priority: str | int | None = None,
    reason: str = "until_no_new_videos",
    metadata_path: Path | None = None,
    project_dir: Path | None = None,
    now_utc: dt.datetime | None = None,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    local_tz: dt.tzinfo | None = None,
) -> dict[str, Any]:
    """
    Park an `unlisted` video in the Dry-Spell Reserve Vault (`status == 'suspended'`).
    Suspended items do NOT block or advance active `pending` FIFO items; they auto-release ONLY during
    a genuine dry spell (`0` pending items in that language lane, `0` newer unpublished projects on disk,
    inside `07:30-20:00` local daytime, and `>= 84h` elapsed since the last public release).
    """
    meta, mp = _resolve_meta_context(metadata_path=metadata_path, project_dir=project_dir)
    norm_lang = _norm_lang(lang)
    eff_proj = project_name or meta.get("project_name") or (mp.parent.name if mp else None)
    eff_tier = _norm_tier(meta.get("release_tier"))
    if eff_tier == "lab_exercise":
        raise ReleaseCadenceChallengeError(
            f"[Lab Leak] Cannot suspend lab_exercise '{eff_proj}' for public dry-spell release; keep it 'unlisted'.",
            reasons=["[Lab Leak] release_tier='lab_exercise'"],
        )

    eff_vid = extract_video_id(video_id)
    if not eff_vid and meta:
        if kind == "option_b_ru" or norm_lang == "ru":
            eff_vid = extract_video_id((meta.get("edition_urls") or {}).get("ru"))
        if not eff_vid:
            eff_vid = extract_video_id(meta.get("published_video_id") or meta.get("published_youtube_url"))

    base_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    with release_gate_lock(queue_path=queue_path, ledger_path=ledger_path):
        items = load_release_queue(queue_path)
        ledger = load_public_release_ledger(ledger_path)
        existing = None
        if eff_vid:
            existing = next((it for it in items if it.get("video_id") == eff_vid and it.get("status") in ("pending", "suspended")), None)
        elif eff_proj:
            existing = next(
                (
                    it
                    for it in items
                    if it.get("project_name") == eff_proj
                    and _norm_lang(it.get("lang")) == norm_lang
                    and it.get("status") in ("pending", "suspended")
                ),
                None,
            )
            if existing:
                eff_vid = str(existing.get("video_id") or "")

        if not eff_vid:
            raise ValueError("Could not resolve YouTube video_id to suspend. Pass --video-id <ID> or --metadata <youtube_metadata.json>.")

        eff_prio = normalize_release_priority(priority if priority is not None else (existing or {}).get("priority") or "normal")
        susp_entry = {
            "fifo_seq": 0,
            "priority": eff_prio,
            "video_id": eff_vid,
            "project_name": str(eff_proj or (existing or {}).get("project_name") or "unknown_project"),
            "lang": norm_lang if not existing else _norm_lang(existing.get("lang")),
            "release_tier": eff_tier if meta else _norm_tier((existing or {}).get("release_tier")),
            "kind": str((existing or {}).get("kind") or kind),
            "queued_at_utc": str((existing or {}).get("queued_at_utc") or format_utc_iso(base_now)),
            "suspended_at_utc": format_utc_iso(base_now),
            "suspend_policy": reason,
            "publish_after_utc": None,
            "publish_after_local": None,
            "snap_daytime": True,
            "metadata_path": str(mp) if mp else (existing.get("metadata_path") if existing else None),
            "status": "suspended",
        }
        if existing is not None:
            for idx, it in enumerate(items):
                if it is existing:
                    items[idx] = susp_entry
                    break
        else:
            items.append(susp_entry)

        items = _rebalance_pending_items_unlocked(items, ledger_entries=ledger, now_utc=base_now, local_tz=local_tz)
        save_release_queue(items, queue_path=queue_path)
    return susp_entry


def resume_suspended_release(
    video_id: str,
    *,
    priority: str | int | None = None,
    move_to_front: bool = False,
    delay_or_iso: str = "auto",
    now_utc: dt.datetime | None = None,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    local_tz: dt.tzinfo | None = None,
) -> dict[str, Any]:
    """Promote a `suspended` reserve video back into active `pending` FIFO scheduling."""
    eff_vid = extract_video_id(video_id) or str(video_id).strip()
    items = load_release_queue(queue_path)
    match = next((it for it in items if it.get("video_id") == eff_vid and it.get("status") == "suspended"), None)
    if match is None:
        raise KeyError(f"Suspended video '{eff_vid}' not found in release_queue.json")
    mp = Path(match["metadata_path"]) if match.get("metadata_path") else None
    return enqueue_public_release(
        delay_or_iso=delay_or_iso,
        video_id=eff_vid,
        project_name=str(match.get("project_name") or ""),
        lang=str(match.get("lang") or "en"),
        kind=str(match.get("kind") or "public_flip"),
        priority=priority if priority is not None else match.get("priority"),
        move_to_front=move_to_front,
        metadata_path=mp if (mp and mp.exists()) else None,
        now_utc=now_utc,
        queue_path=queue_path,
        ledger_path=ledger_path,
        local_tz=local_tz,
    )


_LAB_FOLDER_SUFFIX_RE = re.compile(r"_(?:Exercise|Lab|Benchmark|Mount_Test|Remote_Test)$", re.IGNORECASE)
_PROJECT_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:_|\s|$)")


def detect_unpublished_newer_projects(
    project_name: str,
    *,
    catalog_root: Path | None = None,
    hot_media_root: Path | None = None,
    ledger_entries: list[dict[str, Any]] | None = None,
    queue_entries: list[dict[str, Any]] | None = None,
) -> list[str]:
    """
    Return sorted `YYYY-MM-DD_*` project names strictly newer than `project_name` across
    `04_Project_Catalog/` and `~/Movies/` that have not yet gone `public` on YouTube
    (excluding `lab_exercise`, private/restricted family-only films, and other `suspended` items).
    """
    m_base = _PROJECT_DATE_RE.match(str(project_name or "").strip())
    if not m_base:
        return []
    base_date = m_base.group(1)

    ledger = ledger_entries if ledger_entries is not None else load_public_release_ledger()
    queue = queue_entries if queue_entries is not None else load_release_queue()
    public_projs = {str(r.get("project_name") or "").strip() for r in ledger if r.get("project_name")}
    suspended_projs = {
        str(q.get("project_name") or "").strip()
        for q in queue
        if q.get("status") == "suspended" and q.get("project_name")
    }

    cat_dir = Path(catalog_root).expanduser().resolve() if catalog_root is not None else get_project_catalog_root()
    hot_dir = Path(hot_media_root).expanduser().resolve() if hot_media_root is not None else get_hot_media_dir()

    candidates: dict[str, Path | None] = {}
    if cat_dir.exists():
        for d in sorted(cat_dir.glob("20*/*")):
            if d.is_dir():
                m_c = _PROJECT_DATE_RE.match(d.name)
                if m_c and m_c.group(1) > base_date and d.name != project_name:
                    candidates[d.name] = d
    if hot_dir.exists():
        for d in sorted(hot_dir.glob("20*/*")):
            if d.is_dir():
                m_h = _PROJECT_DATE_RE.match(d.name)
                if m_h and m_h.group(1) > base_date and d.name != project_name and d.name not in candidates:
                    # Only count raw hot_media folders that actually contain media files
                    has_media = any(
                        f.is_file() and f.suffix.lower() in (".mp4", ".mov", ".mxf", ".heic", ".jpg")
                        for f in d.iterdir()
                    )
                    if has_media:
                        candidates[d.name] = None

    blocking: list[str] = []
    for cand_name, cat_proj_dir in sorted(candidates.items()):
        if cand_name in public_projs or cand_name in suspended_projs:
            continue
        if _LAB_FOLDER_SUFFIX_RE.search(cand_name):
            continue
        if cat_proj_dir is not None:
            meta_p = cat_proj_dir / "youtube_metadata.json"
            if meta_p.exists():
                try:
                    m_obj = json.loads(meta_p.read_text(encoding="utf-8"))
                    priv = str(m_obj.get("privacy_status") or "unlisted").strip().lower()
                    if priv in ("public", "private"):
                        continue
                    if _norm_tier(m_obj.get("release_tier")) == "lab_exercise":
                        continue
                    if m_obj.get("audience_restricted"):
                        continue
                    pls = " ".join(str(x).lower() for x in (m_obj.get("playlists") or []))
                    if "family" in pls or "friends" in pls:
                        continue
                except Exception:
                    pass
            sb_p = cat_proj_dir / "Storyboard.md"
            if sb_p.exists():
                try:
                    sb_txt = sb_p.read_text(encoding="utf-8", errors="ignore")
                    if re.search(r"release_tier:\s*[\"']?lab_exercise", sb_txt):
                        continue
                    if re.search(r"default_privacy:\s*[\"']?private", sb_txt) or re.search(r"flickr_privacy:\s*[\"']?(?:friends_family|family|private)", sb_txt):
                        continue
                except Exception:
                    pass
        blocking.append(cand_name)
    return blocking


def remove_queued_release(
    video_id: str,
    *,
    now_utc: dt.datetime | None = None,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    rebalance: bool = True,
) -> bool:
    eff_vid = extract_video_id(video_id) or str(video_id).strip()
    base_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    with release_gate_lock(queue_path=queue_path, ledger_path=ledger_path):
        items = load_release_queue(queue_path)
        kept = [it for it in items if not (it.get("video_id") == eff_vid and it.get("status") in ("pending", "suspended"))]
        removed = len(kept) != len(items)
        if removed:
            if rebalance:
                ledger = load_public_release_ledger(ledger_path)
                kept = _rebalance_pending_items_unlocked(kept, ledger_entries=ledger, now_utc=base_now)
            save_release_queue(kept, queue_path=queue_path)
    return removed


def _default_flip_video_public(video_id: str) -> None:
    from agvs_core.youtube_pub import get_youtube_service

    yt = get_youtube_service()
    cur = yt.videos().list(part="status", id=video_id).execute().get("items", [])
    status_body = cur[0]["status"] if cur else {}
    status_body["privacyStatus"] = "public"
    # Clear publishAt if previously set on a private video
    status_body.pop("publishAt", None)
    yt.videos().update(part="status", body={"id": video_id, "status": status_body}).execute()


def run_due_release_queue(
    *,
    now_utc: dt.datetime | None = None,
    dry_run: bool = False,
    force_immediate_public: bool = False,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    flip_fn: Optional[Callable[[str], None]] = None,
    check_unreleased_folders: bool = True,
    catalog_root: Path | None = None,
    hot_media_root: Path | None = None,
    local_tz: dt.tzinfo | None = None,
) -> dict[str, Any]:
    eval_now = parse_utc_iso(now_utc) if now_utc is not None else _utc_now()
    exec_flip = flip_fn or _default_flip_video_public

    flipped: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    pending_not_due: list[dict[str, Any]] = []
    suspended_held: list[dict[str, Any]] = []

    def _apply_flip_to_state(it: dict[str, Any], cur_ledger: list[dict[str, Any]], *, from_suspended: bool = False) -> list[dict[str, Any]]:
        if not dry_run:
            exec_flip(str(it["video_id"]))
            it["status"] = "completed"
            it["completed_at_utc"] = format_utc_iso(eval_now)
            if from_suspended:
                it["auto_released_from_suspended"] = True
                it.pop("dry_spell_hold_reason", None)
            it.pop("last_challenge", None)
            new_rec = {
                "video_id": str(it["video_id"]).strip(),
                "project_name": str(it.get("project_name") or "").strip(),
                "lang": _norm_lang(it.get("lang")),
                "release_tier": _norm_tier(it.get("release_tier")),
                "went_public_at_utc": format_utc_iso(eval_now),
            }
            replaced = False
            for idx_l, row_l in enumerate(cur_ledger):
                if row_l.get("video_id") == new_rec["video_id"]:
                    cur_ledger[idx_l] = new_rec
                    replaced = True
                    break
            if not replaced:
                cur_ledger.append(new_rec)
            save_public_release_ledger(cur_ledger, ledger_path=ledger_path)

            mp_str = it.get("metadata_path")
            if mp_str and Path(mp_str).exists():
                try:
                    m_obj = json.loads(Path(mp_str).read_text(encoding="utf-8"))
                    if m_obj.get("published_video_id") == it["video_id"]:
                        m_obj["privacy_status"] = "public"
                        m_obj["went_public_at_utc"] = format_utc_iso(eval_now)
                    elif _norm_lang(it.get("lang")) == "ru":
                        m_obj["privacy_editions"] = "public"
                    Path(mp_str).write_text(json.dumps(m_obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                except Exception:
                    pass
            return cur_ledger
        return list(cur_ledger) + [
            {
                "video_id": str(it["video_id"]).strip(),
                "project_name": str(it.get("project_name") or "").strip(),
                "lang": _norm_lang(it.get("lang")),
                "release_tier": _norm_tier(it.get("release_tier")),
                "went_public_at_utc": format_utc_iso(eval_now),
            }
        ]

    with release_gate_lock(queue_path=queue_path, ledger_path=ledger_path):
        items = load_release_queue(queue_path)
        if ledger_path is None and not os.environ.get("AGVS_PUBLIC_RELEASE_LEDGER"):
            ledger = hydrate_public_release_ledger(
                catalog_root=catalog_root,
                persist=not dry_run,
                auto_live_youtube=not dry_run,
            )
        else:
            ledger = load_public_release_ledger(ledger_path)
        still_pending_ahead: list[dict[str, Any]] = []

        # 1. Evaluate active pending items in Priority + FIFO / scheduled order
        pending_ordered = sorted(
            [it for it in items if it.get("status") == "pending"],
            key=lambda x: (
                release_priority_rank(x.get("priority")),
                str(x.get("publish_after_utc") or ""),
                int(x.get("fifo_seq") or 0),
            ),
        )
        suspended_ordered = sorted(
            [it for it in items if it.get("status") == "suspended"],
            key=lambda x: (
                release_priority_rank(x.get("priority")),
                str(x.get("suspended_at_utc") or ""),
                str(x.get("queued_at_utc") or ""),
            ),
        )
        completed_other = [it for it in items if it.get("status") not in ("pending", "suspended")]

        for it in pending_ordered:
            due_dt = parse_utc_iso(it["publish_after_utc"])
            if due_dt > eval_now:
                pending_not_due.append(it)
                still_pending_ahead.append(it)
                continue
            try:
                check_public_release_cadence(
                    project_name=str(it.get("project_name") or ""),
                    lang=str(it.get("lang") or "en"),
                    release_tier=str(it.get("release_tier") or "main_feature"),
                    target_privacy="public",
                    video_id=str(it["video_id"]),
                    priority=it.get("priority"),
                    now_utc=eval_now,
                    force_immediate_public=force_immediate_public,
                    ledger_entries=ledger,
                    pending_queue_entries=still_pending_ahead,
                )
            except ReleaseCadenceChallengeError as exc:
                it["last_challenge"] = str(exc)
                still_pending_ahead.append(it)
                deferred.append({"video_id": it["video_id"], "project_name": it.get("project_name"), "reasons": exc.reasons})
                continue

            ledger = _apply_flip_to_state(it, ledger, from_suspended=False)
            flipped.append(dict(it))

        # 2. Dry-Spell Reserve Auto-Release (`status == 'suspended'`)
        # Fires ONLY when: (a) local daytime window [07:30, 20:00], (b) 0 remaining pending items in that language lane,
        # (c) 0 newer unpublished projects on disk, and (d) >= 84h cadence elapsed since last public release!
        is_daytime = snap_to_local_daytime_window(eval_now, local_tz=local_tz) == eval_now
        suspended_state_dirty = False
        active_langs_remaining = {_norm_lang(p.get("lang")) for p in still_pending_ahead}
        langs_flipped_this_pass = {_norm_lang(f.get("lang")) for f in flipped}

        for s_it in suspended_ordered:
            s_lang = _norm_lang(s_it.get("lang"))
            if s_lang in active_langs_remaining or s_lang in langs_flipped_this_pass:
                reason = "Active pending FIFO queue ahead in same language lane"
                if s_it.get("dry_spell_hold_reason") != reason:
                    s_it["dry_spell_hold_reason"] = reason
                    suspended_state_dirty = True
                suspended_held.append({"video_id": s_it["video_id"], "project_name": s_it.get("project_name"), "reason": reason})
                continue
            if not is_daytime and not force_immediate_public:
                reason = "Waiting for local daytime window (07:30-20:00)"
                suspended_held.append({"video_id": s_it["video_id"], "project_name": s_it.get("project_name"), "reason": reason})
                continue
            if check_unreleased_folders:
                newer_projs = detect_unpublished_newer_projects(
                    str(s_it.get("project_name") or ""),
                    catalog_root=catalog_root,
                    hot_media_root=hot_media_root,
                    ledger_entries=ledger,
                    queue_entries=items,
                )
                if newer_projs:
                    reason = f"Waiting on {len(newer_projs)} newer unpublished project(s): {', '.join(newer_projs[:4])}"
                    if s_it.get("dry_spell_hold_reason") != reason:
                        s_it["dry_spell_hold_reason"] = reason
                        suspended_state_dirty = True
                    suspended_held.append({"video_id": s_it["video_id"], "project_name": s_it.get("project_name"), "reason": reason})
                    continue
            try:
                check_public_release_cadence(
                    project_name=str(s_it.get("project_name") or ""),
                    lang=s_lang,
                    release_tier=str(s_it.get("release_tier") or "main_feature"),
                    target_privacy="public",
                    video_id=str(s_it["video_id"]),
                    priority=s_it.get("priority"),
                    now_utc=eval_now,
                    force_immediate_public=force_immediate_public,
                    ledger_entries=ledger,
                    pending_queue_entries=still_pending_ahead,
                )
            except ReleaseCadenceChallengeError as exc:
                reason = exc.reasons[0] if exc.reasons else str(exc)
                if s_it.get("dry_spell_hold_reason") != reason:
                    s_it["dry_spell_hold_reason"] = reason
                    suspended_state_dirty = True
                suspended_held.append({"video_id": s_it["video_id"], "project_name": s_it.get("project_name"), "reason": reason})
                continue

            ledger = _apply_flip_to_state(s_it, ledger, from_suspended=True)
            langs_flipped_this_pass.add(s_lang)
            flipped.append({**dict(s_it), "auto_released_from_suspended": True})

        all_items = completed_other + suspended_ordered + pending_ordered
        if not dry_run:
            if flipped or deferred:
                all_items = _rebalance_pending_items_unlocked(all_items, ledger_entries=ledger, now_utc=eval_now, local_tz=local_tz)
                pending_not_due = [it for it in all_items if it.get("status") == "pending" and parse_utc_iso(it["publish_after_utc"]) > eval_now]
            if flipped or deferred or suspended_state_dirty:
                save_release_queue(all_items, queue_path=queue_path)

    return {
        "evaluated_at_utc": format_utc_iso(eval_now),
        "dry_run": dry_run,
        "flipped": flipped,
        "deferred": deferred,
        "suspended_held": suspended_held,
        "pending_not_due_count": len(pending_not_due),
    }


# ---------------------------------------------------------------------------
# Singleton `launchd` Daemon & Rogue Per-Chat Scheduler Detector / Purger
# ---------------------------------------------------------------------------
def get_canonical_launchd_plist_path(launch_agents_dir: Path | None = None) -> Path:
    base = Path(launch_agents_dir).expanduser().resolve() if launch_agents_dir else (Path.home() / "Library" / "LaunchAgents")
    return base / f"{CANONICAL_LAUNCHD_LABEL}.plist"


def detect_rogue_release_schedulers(
    *,
    launch_agents_dir: Path | None = None,
    legacy_scripts_dir: Path | None = None,
) -> dict[str, list[str]]:
    """
    Detect ad-hoc per-chat `launchd` plists (e.g. `com.akomlik.agvs.flip-dec12-en-public.plist`)
    and custom flip scripts (`~/.local/share/agvs_scheduled/flip_*.py`) that bypass the singleton FIFO gate.
    """
    la_dir = Path(launch_agents_dir).expanduser().resolve() if launch_agents_dir else (Path.home() / "Library" / "LaunchAgents")
    sc_dir = Path(legacy_scripts_dir).expanduser().resolve() if legacy_scripts_dir else (Path.home() / ".local" / "share" / "agvs_scheduled")
    rogue_plists: list[str] = []
    if la_dir.exists():
        for p in sorted(la_dir.glob("*.plist")):
            if p.name == f"{CANONICAL_LAUNCHD_LABEL}.plist":
                continue
            low = p.name.lower()
            is_suspect_name = ("agvs" in low and ("flip" in low or "publish" in low or "youtube" in low or "release" in low))
            is_suspect_body = False
            if not is_suspect_name and ("agvs" in low or "youtube" in low or "flip" in low):
                try:
                    txt = p.read_text(encoding="utf-8", errors="ignore")
                    is_suspect_body = "upload_youtube_api.py" in txt and "--set-privacy" in txt
                except Exception:
                    is_suspect_body = False
            if is_suspect_name or is_suspect_body:
                rogue_plists.append(str(p))

    rogue_scripts: list[str] = []
    if sc_dir.exists():
        for sp in sorted(sc_dir.iterdir()):
            if sp.is_file() and sp.suffix in (".py", ".sh"):
                rogue_scripts.append(str(sp))
    return {"rogue_plists": rogue_plists, "rogue_scripts": rogue_scripts}


def build_singleton_launchd_plist_dict(*, studio_root: Path | None = None, log_path: Path | None = None) -> dict[str, Any]:
    root = Path(studio_root).expanduser().resolve() if studio_root else get_studio_root()
    rq_bin = root / ".venv" / "bin" / "agvs-release-queue"
    py_bin = root / ".venv" / "bin" / "python"
    prog_args = [str(rq_bin), "run"] if rq_bin.exists() else [str(py_bin), "-m", "agvs_core.release_pacing", "run"]
    eff_log = (
        Path(log_path).expanduser().resolve()
        if log_path
        else (Path.home() / ".config" / "antigravity_studio" / "release_queue_daemon.log")
    )
    return {
        "Label": CANONICAL_LAUNCHD_LABEL,
        "ProgramArguments": prog_args,
        "WorkingDirectory": str(root),
        "StartInterval": LAUNCHD_INTERVAL_SECONDS,
        "RunAtLoad": True,
        "StandardOutPath": str(eff_log),
        "StandardErrorPath": str(eff_log),
        "ProcessType": "Background",
    }


def install_singleton_launchd_daemon(
    *,
    purge_rogue: bool = False,
    launch_agents_dir: Path | None = None,
    legacy_scripts_dir: Path | None = None,
    studio_root: Path | None = None,
    run_launchctl: bool = True,
) -> dict[str, Any]:
    """
    Install and load the ONE canonical AGVS `launchd` heartbeat (`com.akomlik.agvs.release-queue.plist`)
    and optionally unload & remove any ad-hoc per-chat `com.akomlik.agvs.flip*` plists/scripts.
    """
    plist_path = get_canonical_launchd_plist_path(launch_agents_dir)
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_dict = build_singleton_launchd_plist_dict(studio_root=studio_root)
    Path(plist_dict["StandardOutPath"]).parent.mkdir(parents=True, exist_ok=True)

    purged_plists: list[str] = []
    purged_scripts: list[str] = []
    if purge_rogue:
        rogues = detect_rogue_release_schedulers(launch_agents_dir=launch_agents_dir, legacy_scripts_dir=legacy_scripts_dir)
        uid = os.getuid()
        for rp_str in rogues["rogue_plists"]:
            rp_p = Path(rp_str)
            label = rp_p.stem
            if run_launchctl and sys.platform == "darwin":
                subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label}"], capture_output=True, check=False)
                subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(rp_p)], capture_output=True, check=False)
            rp_p.unlink(missing_ok=True)
            purged_plists.append(rp_str)
        for rs_str in rogues["rogue_scripts"]:
            Path(rs_str).unlink(missing_ok=True)
            purged_scripts.append(rs_str)

    plist_path.write_bytes(plistlib.dumps(plist_dict))
    loaded = False
    if run_launchctl and sys.platform == "darwin":
        uid = os.getuid()
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{CANONICAL_LAUNCHD_LABEL}"], capture_output=True, check=False)
        boot = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)], capture_output=True, text=True, check=False)
        loaded = boot.returncode == 0
        if not loaded:
            fallback = subprocess.run(["launchctl", "load", "-w", str(plist_path)], capture_output=True, text=True, check=False)
            loaded = fallback.returncode == 0

    return {
        "label": CANONICAL_LAUNCHD_LABEL,
        "plist_path": str(plist_path),
        "interval_seconds": LAUNCHD_INTERVAL_SECONDS,
        "loaded": loaded,
        "purged_rogue_plists": purged_plists,
        "purged_rogue_scripts": purged_scripts,
    }


def get_release_gate_doctor_report(
    *,
    queue_path: Path | None = None,
    ledger_path: Path | None = None,
    launch_agents_dir: Path | None = None,
    legacy_scripts_dir: Path | None = None,
    check_launchctl: bool = True,
) -> dict[str, Any]:
    plist_path = get_canonical_launchd_plist_path(launch_agents_dir)
    daemon_loaded = False
    if check_launchctl and sys.platform == "darwin" and plist_path.exists():
        res = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{CANONICAL_LAUNCHD_LABEL}"], capture_output=True, text=True, check=False)
        daemon_loaded = res.returncode == 0
    rogues = detect_rogue_release_schedulers(launch_agents_dir=launch_agents_dir, legacy_scripts_dir=legacy_scripts_dir)
    now = _utc_now()
    ledger = load_public_release_ledger(ledger_path)
    queue = [it for it in load_release_queue(queue_path) if it.get("status") == "pending"]
    next_en = compute_next_fifo_slot_utc(
        project_name="__probe_next_en__",
        lang="en",
        now_utc=now,
        ledger_entries=ledger,
        pending_queue_entries=queue,
    )
    next_ru = compute_next_fifo_slot_utc(
        project_name="__probe_next_ru__",
        lang="ru",
        now_utc=now,
        ledger_entries=ledger,
        pending_queue_entries=queue,
    )
    return {
        "healthy": bool(plist_path.exists() and (daemon_loaded or not check_launchctl) and not rogues["rogue_plists"]),
        "daemon_label": CANONICAL_LAUNCHD_LABEL,
        "daemon_plist_exists": plist_path.exists(),
        "daemon_loaded": daemon_loaded,
        "rogue_plists": rogues["rogue_plists"],
        "rogue_scripts": rogues["rogue_scripts"],
        "pending_fifo_count": len(queue),
        "next_open_slots": {
            "en_utc": format_utc_iso(next_en),
            "en_local": format_local_human(next_en),
            "ru_utc": format_utc_iso(next_ru),
            "ru_local": format_local_human(next_ru),
        },
    }


_LEADING_HYPHEN_VID_VALUE_FLAGS = frozenset(
    {"--update-video-id", "--reuse-en-id", "--delete-old-editions", "--video-id", "--register-url", "--remove", "--suspend", "--resume"}
)


def normalize_cli_leading_hyphen_video_ids(argv: list[str] | None) -> list[str]:
    """
    Prevent Python `argparse` from misinterpreting 11-char Base64url YouTube video IDs that begin
    with a hyphen (e.g. `-5YtlUmyhbg`) as unknown CLI option flags across single-arg flags and
    `--set-privacy <VIDEO_ID> <PRIVACY>`.
    """
    raw = list(sys.argv[1:] if argv is None else argv)
    out: list[str] = []
    i = 0
    while i < len(raw):
        tok = raw[i]
        if tok in _LEADING_HYPHEN_VID_VALUE_FLAGS and (i + 1) < len(raw):
            nxt = raw[i + 1]
            if nxt.startswith("-") and not nxt.startswith("--") and nxt != "-h":
                out.append(f"{tok}={nxt}")
                i += 2
                continue
        elif tok == "--set-privacy" and (i + 2) < len(raw):
            nxt = raw[i + 1]
            if nxt.startswith("-") and not nxt.startswith("--") and nxt != "-h":
                out.extend([tok, f"ytid:{nxt}", raw[i + 2]])
                i += 3
                continue
        out.append(tok)
        i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="agvs-release-queue",
        description="Project-wide AGVS YouTube release air-traffic controller, dual-lane FIFO slot allocator & singleton launchd gate",
    )
    ap.add_argument(
        "action",
        nargs="?",
        choices=["status", "run", "enqueue", "prioritize", "suspend", "resume", "rebalance", "remove", "install-daemon", "doctor"],
        help="Action: 'status' (default), 'enqueue', 'prioritize', 'suspend', 'resume', 'run', 'rebalance', 'remove', 'install-daemon', or 'doctor'",
    )
    ap.add_argument("--enqueue", dest="flag_enqueue", action="store_true", help="Enqueue into next conflict-free Priority-FIFO slot")
    ap.add_argument("--enqueue-option-b", action="store_true", help="Atomically enqueue both EN and RU (+18h staggered) Option B editions in FIFO")
    ap.add_argument("--queue-public", nargs="?", const="auto", metavar="OFFSET_OR_AUTO", help="Queue unlisted -> public flip (default 'auto' FIFO, or floor '+84h')")
    ap.add_argument("--queue-option-b-ru", nargs="?", const="+18h", metavar="OFFSET_OR_AUTO", help="Queue Option B Russian 4K edition public flip (default '+18h' floor in FIFO)")
    ap.add_argument("--priority", choices=["high", "normal", "low"], default=None, help="Queue priority lane ('high' jumps ahead of 'normal'/'low'; default 'normal')")
    ap.add_argument("--front", action="store_true", help="Place this video at the very front of its priority lane (implies --priority high unless --priority is specified)")
    ap.add_argument("--suspend", nargs="?", const="__from_ctx__", metavar="VIDEO_ID", help="Park video as 'suspended' in the Dry-Spell Reserve Vault until no newer videos remain")
    ap.add_argument("--resume", metavar="VIDEO_ID", help="Resume a 'suspended' reserve video back into active FIFO scheduling")
    ap.add_argument("--remove", metavar="VIDEO_ID", help="Remove a pending or suspended video_id from the queue and rebalance")
    ap.add_argument("--purge-rogue", action="store_true", help="With install-daemon: unload & delete ad-hoc per-chat flip plists/scripts")
    ap.add_argument("--no-daytime-snap", action="store_true", help="Disable snapping overnight slots into 07:30-20:00 local time")
    ap.add_argument("--video-id", help="11-char YouTube video ID or URL")
    ap.add_argument("--metadata", help="Path to youtube_metadata.json")
    ap.add_argument("--project-dir", help="Path to 04_Project_Catalog/YEAR/<project>")
    ap.add_argument("--project-name", help="Project identifier override")
    ap.add_argument("--lang", default=None, help="Edition audio language ('en', 'ru', 'ua')")
    ap.add_argument("--dry-run", action="store_true", help="Preview due queue executions without calling YouTube API")
    ap.add_argument("--force-immediate-public", action="store_true", help="Explicitly override cadence spacing challenges during 'run'")
    ap.add_argument("--queue-file", help="Override path to release_queue.json")
    ap.add_argument("--ledger-file", help="Override path to public_release_ledger.json")
    args = ap.parse_args(normalize_cli_leading_hyphen_video_ids(argv))

    q_path = Path(args.queue_file).expanduser().resolve() if args.queue_file else None
    l_path = Path(args.ledger_file).expanduser().resolve() if args.ledger_file else None
    m_path = Path(args.metadata).expanduser().resolve() if args.metadata else None
    p_dir = Path(args.project_dir).expanduser().resolve() if args.project_dir else None
    snap_dt = not bool(args.no_daytime_snap)

    if args.action == "install-daemon":
        res = install_singleton_launchd_daemon(purge_rogue=args.purge_rogue)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.action == "doctor":
        rep = get_release_gate_doctor_report(queue_path=q_path, ledger_path=l_path)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0

    if args.remove or args.action == "remove":
        target = args.remove or args.video_id
        if not target:
            ap.error("--remove <VIDEO_ID> or `remove --video-id <VIDEO_ID>` is required")
        ok = remove_queued_release(target, queue_path=q_path, ledger_path=l_path)
        print(json.dumps({"removed": ok, "video_id": extract_video_id(target) or target}, indent=2, ensure_ascii=False))
        return 0

    if args.suspend or args.action == "suspend":
        vid_arg = None if args.suspend == "__from_ctx__" else (args.suspend or args.video_id)
        entry_s = suspend_public_release(
            video_id=vid_arg,
            project_name=args.project_name,
            lang=args.lang or "en",
            priority=args.priority,
            metadata_path=m_path,
            project_dir=p_dir,
            queue_path=q_path,
            ledger_path=l_path,
        )
        print(json.dumps({"suspended": entry_s}, indent=2, ensure_ascii=False))
        return 0

    if args.resume or args.action == "resume":
        target_r = args.resume or args.video_id
        if not target_r and (m_path or p_dir):
            meta_ctx, _ = _resolve_meta_context(metadata_path=m_path, project_dir=p_dir)
            target_r = meta_ctx.get("published_video_id")
        if not target_r:
            ap.error("--resume <VIDEO_ID> or `resume --video-id <VIDEO_ID>` (or --metadata) is required")
        entry_r = resume_suspended_release(
            target_r,
            priority=args.priority,
            move_to_front=bool(args.front),
            queue_path=q_path,
            ledger_path=l_path,
        )
        print(json.dumps({"resumed": entry_r}, indent=2, ensure_ascii=False))
        return 0

    if args.action == "prioritize":
        target_p = args.video_id
        if not target_p and (m_path or p_dir):
            meta_ctx, _ = _resolve_meta_context(metadata_path=m_path, project_dir=p_dir)
            target_p = meta_ctx.get("published_video_id")
        if not target_p:
            ap.error("`prioritize` requires --video-id <VIDEO_ID> or --metadata <youtube_metadata.json>")
        eff_p = args.priority or "high"
        updated_p = set_queued_release_priority(
            target_p,
            priority=eff_p,
            move_to_front=bool(args.front or eff_p == "high"),
            queue_path=q_path,
            ledger_path=l_path,
        )
        print(json.dumps({"prioritized": updated_p}, indent=2, ensure_ascii=False))
        return 0

    if args.action == "rebalance":
        rebalanced = rebalance_fifo_release_queue(queue_path=q_path, ledger_path=l_path, snap_daytime=snap_dt)
        print(json.dumps({"rebalanced_pending": rebalanced}, indent=2, ensure_ascii=False))
        return 0

    if args.enqueue_option_b:
        pair = enqueue_option_b_pair(
            metadata_path=m_path,
            project_dir=p_dir,
            priority=args.priority,
            move_to_front=bool(args.front),
            queue_path=q_path,
            ledger_path=l_path,
            snap_daytime=snap_dt,
        )
        print(json.dumps({"queued_option_b": pair}, indent=2, ensure_ascii=False))
        return 0

    if args.action == "enqueue" or args.flag_enqueue or args.queue_public or args.queue_option_b_ru:
        is_opt_b_ru = bool(args.queue_option_b_ru)
        delay_spec = args.queue_option_b_ru if is_opt_b_ru else (args.queue_public or "auto")
        entry = enqueue_public_release(
            delay_or_iso=str(delay_spec),
            video_id=args.video_id,
            project_name=args.project_name,
            lang=args.lang or ("ru" if is_opt_b_ru else "en"),
            kind="option_b_ru" if is_opt_b_ru else "public_flip",
            priority=args.priority,
            move_to_front=bool(args.front),
            metadata_path=m_path,
            project_dir=p_dir,
            queue_path=q_path,
            ledger_path=l_path,
            snap_daytime=snap_dt,
        )
        print(json.dumps({"queued": entry}, indent=2, ensure_ascii=False))
        return 0

    action = args.action or "status"
    if action == "run":
        res = run_due_release_queue(
            dry_run=args.dry_run,
            force_immediate_public=args.force_immediate_public,
            queue_path=q_path,
            ledger_path=l_path,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    now = _utc_now()
    queue_items = load_release_queue(q_path)
    if l_path is None and not os.environ.get("AGVS_PUBLIC_RELEASE_LEDGER"):
        ledger_items = hydrate_public_release_ledger(persist=True, auto_live_youtube=True)
    else:
        ledger_items = load_public_release_ledger(l_path)
    pending_items = [it for it in queue_items if it.get("status") == "pending"]
    suspended_items = [it for it in queue_items if it.get("status") == "suspended"]
    enriched: list[dict[str, Any]] = []
    for pos, it in enumerate(pending_items, 1):
        row = dict(it)
        row["priority"] = normalize_release_priority(row.get("priority"))
        row["fifo_position"] = pos
        if row.get("publish_after_utc"):
            rem_h = (parse_utc_iso(row["publish_after_utc"]) - now).total_seconds() / 3600.0
            row["hours_until_due"] = round(rem_h, 2)
            row["publish_after_local"] = format_local_human(row["publish_after_utc"])
        enriched.append(row)

    suspended_enriched: list[dict[str, Any]] = []
    for s_pos, s_it in enumerate(suspended_items, 1):
        s_row = dict(s_it)
        s_row["priority"] = normalize_release_priority(s_row.get("priority"))
        s_row["reserve_position"] = s_pos
        s_row["blocking_newer_projects"] = detect_unpublished_newer_projects(
            str(s_row.get("project_name") or ""),
            ledger_entries=ledger_items,
            queue_entries=queue_items,
        )
        suspended_enriched.append(s_row)

    recent_enriched: list[dict[str, Any]] = []
    for lr in ledger_items[-6:]:
        r_copy = dict(lr)
        r_copy["went_public_local"] = format_local_human(lr["went_public_at_utc"])
        recent_enriched.append(r_copy)

    next_en = compute_next_fifo_slot_utc(
        project_name="__probe_next_en__",
        lang="en",
        now_utc=now,
        ledger_entries=ledger_items,
        pending_queue_entries=pending_items,
    )
    next_ru = compute_next_fifo_slot_utc(
        project_name="__probe_next_ru__",
        lang="ru",
        now_utc=now,
        ledger_entries=ledger_items,
        pending_queue_entries=pending_items,
    )
    rogues = detect_rogue_release_schedulers()
    plist_exists = get_canonical_launchd_plist_path().exists()

    print(
        json.dumps(
            {
                "now_utc": format_utc_iso(now),
                "now_local": format_local_human(now),
                "singleton_daemon": {
                    "label": CANONICAL_LAUNCHD_LABEL,
                    "plist_installed": plist_exists,
                    "rogue_plists_detected": rogues["rogue_plists"],
                },
                "queue_file": str(get_release_queue_path(q_path)),
                "ledger_file": str(get_public_release_ledger_path(l_path)),
                "cadence_policy": {
                    "same_language_min_spacing_hours": SAME_LANGUAGE_MIN_SPACING_HOURS,
                    "global_cross_movie_min_spacing_hours": GLOBAL_CROSS_MOVIE_MIN_SPACING_HOURS,
                    "option_b_sibling_stagger_hours": OPTION_B_RECOMMENDED_STAGGER_HOURS,
                    "daily_cap_window_hours": DAILY_CAP_WINDOW_HOURS,
                },
                "next_open_fifo_slots": {
                    "en_utc": format_utc_iso(next_en),
                    "en_local": format_local_human(next_en),
                    "ru_utc": format_utc_iso(next_ru),
                    "ru_local": format_local_human(next_ru),
                },
                "recent_public_releases": recent_enriched,
                "queue": enriched,
                "suspended_reserve": suspended_enriched,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
