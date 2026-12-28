#!/usr/bin/env python3
"""
agvs_core/ridewithgps_intel.py

Personal Ride with GPS (`ridewithgps.com`) Trip Matcher, Title Synchronizer, and
Zero-Login Route Cross-Linker for Antigravity Video Studio (AGVS).

Why RideWithGPS alongside Strava:
  - Strava forces unauthenticated YouTube viewers onto a login/register wall in Incognito.
  - Google Maps `/dir/` & Garmin built-in routing graphs lack newly opened bikeways like
    Coachella Valley's `CV Link`, zig-zagging onto city streets.
  - Public RideWithGPS trips (`https://ridewithgps.com/trips/<id>`) render the exact 1Hz GPS
    track, CV Link path, elevation, speed, watts, and heart rate with ZERO login wall while
    enforcing Alexander's Privacy Zones (West San Jose home + Palm Springs stay).

Security & Secret Architecture (matches `strava_intel.py`):
  - Public trip matching (`resolve_project_rwgps_trip`) works with ZERO credentials via
    `https://ridewithgps.com/users/5921/trips.json` cached in `~/.cache/agvs/ridewithgps_intel.sqlite`.
  - Authenticated trip title & description updates (`PUT /api/v1/trips/{id}.json`) store
    `RWGPS_CLIENT_ID` (`RWGPS_API_KEY`), `RWGPS_CLIENT_SECRET`, `RWGPS_ACCESS_TOKEN` (OAuth Bearer),
    and/or `RWGPS_AUTH_TOKEN` (Basic Auth) in macOS Login Keychain under service prefix
    `com.akomlik.bio-observability.<KEY>` — zero plaintext token files on disk and zero Touch ID popups.
"""

from __future__ import annotations

import argparse
import datetime as dt
import http.server
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

from agvs_core.config import redact_private_residence_pii, resolve_project_raw_media_dir
from agvs_core.strava_intel import (
    clean_strava_title_from_video_title,
    extract_youtube_video_id,
    get_keychain_secret,
    save_to_1password_envvar,
    set_keychain_secret,
)
from agvs_core.telemetry_gpx import haversine_m as gpx_haversine_m, select_primary_ride_gpx

RWGPS_WEB_BASE = "https://ridewithgps.com"
RWGPS_API_V1_BASE = "https://ridewithgps.com/api/v1"
RWGPS_OAUTH_AUTHORIZE_URL = "https://ridewithgps.com/oauth/authorize"
RWGPS_OAUTH_TOKEN_URL = "https://ridewithgps.com/oauth/token.json"
DEFAULT_RWGPS_USER_ID = 5921
DEFAULT_RWGPS_REDIRECT_URI = "http://127.0.0.1:8769/callback"
MAX_RWGPS_TITLE_CHARS = 100
CACHE_DB_PATH = Path.home() / ".cache" / "agvs" / "ridewithgps_intel.sqlite"

_GENERIC_RWGPS_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^.{1,48}\b(?:Road\s+|Gravel\s+|Mountain\s+|Indoor\s+)?(?:Cycling|e-Biking|Biking)$", re.IGNORECASE),
    re.compile(r"^(?:Morning|Lunch|Afternoon|Evening|Night)\s+(?:Ride|Cycling|Activity)$", re.IGNORECASE),
    re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}$"),
    re.compile(r"^20\d{2}-\d{2}-\d{2}$"),
    re.compile(r"^(?:Untitled|Cycling|Ride)$", re.IGNORECASE),
)


def _resolve_rwgps_secret(key_name: str) -> str:
    kc = get_keychain_secret(key_name)
    if kc:
        return kc
    val = os.environ.get(key_name, "").strip()
    if val:
        set_keychain_secret(key_name, val)
        return val
    return ""


def get_rwgps_auth_headers() -> dict[str, str]:
    """
    Build authenticated headers for RideWithGPS API v1 (`Authorization: Bearer <token>` for OAuth,
    or `x-rwgps-api-key` + `x-rwgps-auth-token` for Basic token authentication).
    Returns `{}` when no write credentials are configured yet.
    """
    access_token = _resolve_rwgps_secret("RWGPS_ACCESS_TOKEN")
    if access_token:
        return {"Authorization": f"Bearer {access_token}"}

    api_key = _resolve_rwgps_secret("RWGPS_API_KEY") or _resolve_rwgps_secret("RWGPS_CLIENT_ID")
    auth_token = _resolve_rwgps_secret("RWGPS_AUTH_TOKEN")
    if api_key and auth_token:
        return {
            "x-rwgps-api-key": api_key,
            "x-rwgps-auth-token": auth_token,
        }
    return {}


def has_rwgps_write_credentials() -> bool:
    return bool(get_rwgps_auth_headers())


def is_generic_rwgps_trip_name(name: str) -> bool:
    """Returns True for default Garmin/RideWithGPS placeholder names like `'Palm Springs Cycling'` or `'09/16/25'`."""
    s = (name or "").strip()
    if not s:
        return True
    return any(p.match(s) for p in _GENERIC_RWGPS_NAME_PATTERNS)


def clean_rwgps_title_from_video_title(video_title: str, max_chars: int = MAX_RWGPS_TITLE_CHARS) -> str:
    """
    Produces a clean, privacy-safe RideWithGPS trip name (`<= 72` chars) from a YouTube/Strava title,
    stripping archive date prefixes, SEO location pipes (`| Palm Springs`), and redundant `(18.8 mi)` suffixes.
    """
    from agvs_core.title_sync import _normalize_shouting_caps

    norm = _normalize_shouting_caps((video_title or "").strip())
    cleaned = clean_strava_title_from_video_title(norm, max_chars=max_chars)
    return redact_private_residence_pii(cleaned).strip()


def _get_db() -> sqlite3.Connection:
    CACHE_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(CACHE_DB_PATH))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rwgps_trips (
            trip_id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            departed_at TEXT,
            departed_date TEXT,
            name TEXT,
            distance_m REAL,
            elevation_gain_m REAL,
            visibility TEXT,
            locality TEXT,
            fetched_at INTEGER NOT NULL,
            payload_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rwgps_sync_meta (
            meta_key TEXT PRIMARY KEY,
            meta_val TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rwgps_departed_date ON rwgps_trips(departed_date)")
    return conn


def _upsert_trips_in_db(conn: sqlite3.Connection, trips: list[dict[str, Any]], user_id: int) -> None:
    now_ts = int(time.time())
    rows = []
    for t in trips:
        tid = t.get("id")
        if not tid:
            continue
        dep = str(t.get("departed_at") or "")
        rows.append(
            (
                int(tid),
                int(t.get("user_id") or user_id),
                dep,
                dep[:10] if len(dep) >= 10 else "",
                str(t.get("name") or ""),
                float(t.get("distance") or 0.0),
                float(t.get("elevation_gain") or 0.0),
                str(t.get("visibility") if t.get("visibility") is not None else ""),
                str(t.get("locality") or ""),
                now_ts,
                json.dumps(t, ensure_ascii=False),
            )
        )
    if rows:
        conn.executemany(
            """
            INSERT OR REPLACE INTO rwgps_trips (
                trip_id, user_id, departed_at, departed_date, name,
                distance_m, elevation_gain_m, visibility, locality, fetched_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    conn.execute(
        "INSERT OR REPLACE INTO rwgps_sync_meta (meta_key, meta_val) VALUES (?, ?)",
        (f"last_fetch_{user_id}", str(now_ts)),
    )
    conn.commit()


def fetch_user_trips(
    user_id: int = DEFAULT_RWGPS_USER_ID,
    *,
    refresh: bool = False,
    ttl_s: int = 600,
) -> list[dict[str, Any]]:
    """
    Returns cached or freshly fetched RideWithGPS trips for `user_id`.
    Uses authenticated `/api/v1/trips.json?page=1&page_size=100` for fast incremental sync when
    Keychain credentials are present and cache is already populated, or public zero-auth
    `/users/{user_id}/trips.json` otherwise.
    """
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT meta_val FROM rwgps_sync_meta WHERE meta_key = ?",
            (f"last_fetch_{user_id}",),
        ).fetchone()
        last_fetch = int(row[0]) if row and str(row[0]).isdigit() else 0
        count_row = conn.execute("SELECT COUNT(*) FROM rwgps_trips WHERE user_id = ?", (user_id,)).fetchone()
        cached_count = int(count_row[0]) if count_row else 0

        now_ts = int(time.time())
        if not refresh and cached_count > 0 and (now_ts - last_fetch) < ttl_s:
            cur = conn.execute(
                "SELECT payload_json FROM rwgps_trips WHERE user_id = ? ORDER BY departed_at ASC",
                (user_id,),
            )
            return [json.loads(r[0]) for r in cur.fetchall()]

        auth_headers = get_rwgps_auth_headers()
        fetched_trips: list[dict[str, Any]] = []
        if auth_headers and cached_count > 0:
            req = urllib.request.Request(
                f"{RWGPS_API_V1_BASE}/trips.json?page=1&page_size=100",
                headers={**auth_headers, "Accept": "application/json", "User-Agent": "AGVS/3.3"},
            )
            try:
                with urllib.request.urlopen(req, timeout=12) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                    if isinstance(body.get("trips"), list):
                        fetched_trips = body["trips"]
            except Exception:
                fetched_trips = []

        if not fetched_trips:
            pub_url = f"{RWGPS_WEB_BASE}/users/{int(user_id)}/trips.json"
            req = urllib.request.Request(
                pub_url,
                headers={"Accept": "application/json", "User-Agent": "AGVS/3.3"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            fetched_trips = raw if isinstance(raw, list) else list(raw.get("results") or raw.get("trips") or [])

        if fetched_trips:
            _upsert_trips_in_db(conn, fetched_trips, user_id=user_id)

        cur = conn.execute(
            "SELECT payload_json FROM rwgps_trips WHERE user_id = ? ORDER BY departed_at ASC",
            (user_id,),
        )
        return [json.loads(r[0]) for r in cur.fetchall()]
    finally:
        conn.close()


def _probe_gpx_start_utc_and_distance_m(gpx_path: Path) -> tuple[Optional[dt.datetime], float]:
    """Fast stream probe of `<trkpt>` start UTC timestamp and cumulative haversine distance in meters."""
    if not gpx_path or not gpx_path.exists():
        return None, 0.0
    try:
        root = ET.parse(gpx_path).getroot()
    except Exception:
        return None, 0.0

    start_utc: Optional[dt.datetime] = None
    prev_ll: Optional[tuple[float, float]] = None
    dist_m = 0.0
    for trkpt in root.iter():
        if not trkpt.tag.endswith("trkpt"):
            continue
        try:
            lat = float(trkpt.attrib["lat"])
            lon = float(trkpt.attrib["lon"])
        except (KeyError, ValueError):
            continue
        if prev_ll is not None:
            dist_m += gpx_haversine_m(prev_ll[0], prev_ll[1], lat, lon)
        prev_ll = (lat, lon)
        if start_utc is None:
            for child in trkpt:
                if child.tag.split("}")[-1] == "time" and child.text:
                    try:
                        ts = dt.datetime.fromisoformat(child.text.strip().replace("Z", "+00:00"))
                        if ts.tzinfo is None:
                            ts = ts.replace(tzinfo=dt.timezone.utc)
                        start_utc = ts.astimezone(dt.timezone.utc)
                    except ValueError:
                        pass
                    break
    return start_utc, dist_m


def _parse_rwgps_departed_utc(dep_str: str) -> Optional[dt.datetime]:
    s = (dep_str or "").strip()
    if not s:
        return None
    try:
        ts = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=dt.timezone.utc)
        return ts.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def _is_public_visibility(vis: Any) -> bool:
    """RideWithGPS represents public visibility as integer `0` on `/users/<id>/trips.json` and `'public'` on v1 API."""
    if vis is None:
        return True
    if isinstance(vis, int):
        return vis == 0
    return str(vis).strip().lower() in ("0", "public")


def resolve_project_rwgps_trip(
    project_dir: str | Path,
    *,
    trip_id: Optional[int] = None,
    date: Optional[str] = None,
    user_id: int = DEFAULT_RWGPS_USER_ID,
    refresh: bool = False,
) -> Optional[dict[str, Any]]:
    """
    Resolves an AGVS cycling/GPX project folder to its exact RideWithGPS trip (`trip_id`, `name`,
    `rwgps_url`, `is_generic_name`). Strictly returns `None` for non-GPX social/Zumba/dinner/X3 projects
    so non-ride movies on the same calendar date never collide with that day's bike ride.
    """
    from agvs_core.title_sync import extract_project_date, resolve_catalog_and_raw_dirs

    cat_dir, raw_dir = resolve_catalog_and_raw_dirs(project_dir)
    if raw_dir is None:
        cand_raw = resolve_project_raw_media_dir(cat_dir)
        if cand_raw and cand_raw.exists():
            raw_dir = cand_raw

    meta: dict[str, Any] = {}
    meta_path = cat_dir / "youtube_metadata.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    manifest: dict[str, Any] = {}
    manifest_path = cat_dir / "project_manifest.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    if trip_id is None and meta.get("rwgps_trip_id"):
        try:
            trip_id = int(meta["rwgps_trip_id"])
        except (TypeError, ValueError):
            trip_id = None

    gpx_path: Optional[Path] = None
    if raw_dir and raw_dir.exists():
        pick = select_primary_ride_gpx(raw_dir, project_name=cat_dir.name)
        gpx_path = pick[0] if isinstance(pick, tuple) else pick

    genre = str(manifest.get("detected_genre") or "").strip().lower()
    if trip_id is None and genre in ("party_event", "social_event", "indoor_workout", "archival_slideshow"):
        return None
    if trip_id is None and re.search(r"(?:_zumba|_dinner|_circus|_x3_bar)", cat_dir.name, flags=re.IGNORECASE):
        return None

    has_gpx = bool(gpx_path and gpx_path.exists()) or bool(manifest.get("gpx_file"))
    if trip_id is None and not has_gpx:
        return None

    try:
        trips = fetch_user_trips(user_id=user_id, refresh=refresh)
    except Exception:
        return None

    chosen: Optional[dict[str, Any]] = None
    if trip_id is not None:
        for t in trips:
            if int(t.get("id") or 0) == int(trip_id):
                chosen = t
                break
        if chosen is None:
            return {
                "trip_id": int(trip_id),
                "name": str(meta.get("rwgps_synced_title") or ""),
                "departed_at": "",
                "distance_m": 0.0,
                "distance_mi": 0.0,
                "visibility": "public",
                "is_public": True,
                "is_generic_name": False,
                "rwgps_url": f"{RWGPS_WEB_BASE}/trips/{int(trip_id)}",
            }
    else:
        gpx_start_utc, gpx_dist_m = _probe_gpx_start_utc_and_distance_m(gpx_path) if gpx_path else (None, 0.0)
        if gpx_start_utc is not None:
            best_score = float("inf")
            for t in trips:
                t_utc = _parse_rwgps_departed_utc(str(t.get("departed_at") or ""))
                if t_utc is None:
                    continue
                dt_s = abs((t_utc - gpx_start_utc).total_seconds())
                if dt_s > 1800.0:
                    continue
                t_dist = float(t.get("distance") or 0.0)
                if gpx_dist_m > 500.0 and t_dist > 0:
                    dist_err = abs(t_dist - gpx_dist_m)
                    if dist_err > max(2000.0, gpx_dist_m * 0.25):
                        continue
                else:
                    dist_err = 0.0
                score = dt_s + (dist_err * 0.05)
                if score < best_score:
                    best_score = score
                    chosen = t

        if chosen is None:
            target_date = date or extract_project_date(cat_dir.name)
            if target_date:
                same_day = [
                    t for t in trips
                    if str(t.get("departed_at") or "")[:10] == target_date
                    and "swimming" not in str(t.get("name") or "").lower()
                ]
                if len(same_day) == 1:
                    chosen = same_day[0]
                elif len(same_day) > 1 and gpx_dist_m > 500.0:
                    chosen = min(same_day, key=lambda x: abs(float(x.get("distance") or 0.0) - gpx_dist_m))
                elif same_day:
                    chosen = max(same_day, key=lambda x: float(x.get("distance") or 0.0))

    if chosen is None:
        return None

    tid = int(chosen["id"])
    tname = str(chosen.get("name") or "")
    vis = chosen.get("visibility")
    dist_m = float(chosen.get("distance") or 0.0)
    return {
        "trip_id": tid,
        "name": tname,
        "departed_at": str(chosen.get("departed_at") or ""),
        "distance_m": dist_m,
        "distance_mi": round(dist_m / 1609.344, 2),
        "visibility": vis,
        "is_public": _is_public_visibility(vis),
        "is_generic_name": is_generic_rwgps_trip_name(tname),
        "rwgps_url": f"{RWGPS_WEB_BASE}/trips/{tid}",
    }


def rwgps_api_request(method: str, path: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    headers = get_rwgps_auth_headers()
    if not headers:
        raise RuntimeError(
            "RideWithGPS API write credentials not configured in Keychain. "
            "Run `./.venv/bin/python -m agvs_core.ridewithgps_intel --auth` once to authorize."
        )
    url = f"{RWGPS_API_V1_BASE}/{path.lstrip('/')}"
    data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req_headers = {
        **headers,
        "Accept": "application/json",
        "User-Agent": "AGVS/3.3",
    }
    if data_bytes is not None:
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method.upper())
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def prepend_youtube_link_to_rwgps(
    video_id_or_url: Optional[str] = None,
    *,
    trip_id: Optional[int] = None,
    project_dir: Optional[str | Path] = None,
    new_title: Optional[str] = None,
    story_teaser: Optional[str] = None,
    only_rename_if_generic: bool = False,
) -> dict[str, Any]:
    """
    Idempotently updates a RideWithGPS trip via `PUT /api/v1/trips/{id}.json`:
      - Renames `trip.name` to `new_title` (privacy-redacted; optionally gated to generic names only)
      - When `video_id_or_url` is provided, prepends `🎬 4K Video: https://youtu.be/<VIDEO_ID>`
        (plus optional `💬 <story_teaser>`) at Line 1 of `trip.description`, preserving existing notes.
    """
    if trip_id is None and project_dir is not None:
        resolved = resolve_project_rwgps_trip(project_dir)
        if resolved:
            trip_id = int(resolved["trip_id"])
    if trip_id is None:
        raise ValueError("Could not resolve a RideWithGPS trip_id for project.")

    live_resp = rwgps_api_request("GET", f"/trips/{int(trip_id)}.json")
    trip_obj = live_resp.get("trip") if isinstance(live_resp.get("trip"), dict) else live_resp
    existing_name = str(trip_obj.get("name") or "")
    existing_desc = str(trip_obj.get("description") or "")

    vid_id: Optional[str] = None
    if video_id_or_url and "YOUR_VIDEO" not in str(video_id_or_url).upper():
        vid_id = extract_youtube_video_id(str(video_id_or_url))

    if story_teaser is None and project_dir:
        meta_file = Path(project_dir).expanduser().resolve() / "youtube_metadata.json"
        if meta_file.exists():
            try:
                m_obj = json.loads(meta_file.read_text(encoding="utf-8"))
                if m_obj.get("strava_story_teaser"):
                    story_teaser = str(m_obj["strava_story_teaser"]).strip()
            except Exception:
                pass

    updated_desc = existing_desc
    prepend_line = ""
    kept_lines: list[str] = existing_desc.splitlines()
    if vid_id:
        prepend_line = f"🎬 4K Video: https://youtu.be/{vid_id}"
        teaser_lines: list[str] = []
        if story_teaser and story_teaser.strip():
            for raw_ln in story_teaser.strip().splitlines():
                clean_ln = redact_private_residence_pii(raw_ln.strip()).strip()
                if not clean_ln:
                    continue
                if not (clean_ln.startswith("💬") or clean_ln.startswith("•") or clean_ln.startswith("-")):
                    clean_ln = f"💬 {clean_ln}"
                teaser_lines.append(clean_ln)

        kept_lines = []
        in_prior_header = True
        for idx, ln in enumerate(existing_desc.splitlines()):
            stripped = ln.strip()
            if in_prior_header and idx <= 6:
                if (
                    stripped.startswith("🎬 4K Video:")
                    or stripped.startswith("🎬 Video:")
                    or re.fullmatch(
                        r"(?:🎬\s*(?:4K\s*)?Video:\s*)?https?://(?:www\.)?(?:youtu\.be/|youtube\.com/watch\?v=)[A-Za-z0-9_-]{11}",
                        stripped,
                    )
                    or stripped.startswith("💬 ")
                ):
                    continue
                if not stripped and not kept_lines:
                    continue
            in_prior_header = False
            kept_lines.append(ln)

        header_block = "\n".join([prepend_line, *teaser_lines])
        remainder = "\n".join(kept_lines).lstrip("\n")
        updated_desc = f"{header_block}\n{remainder}" if remainder else header_block

    target_name: Optional[str] = None
    if new_title and new_title.strip():
        cand_name = redact_private_residence_pii(new_title.strip()).strip()
        if not only_rename_if_generic or is_generic_rwgps_trip_name(existing_name):
            target_name = cand_name

    trip_patch: dict[str, Any] = {}
    if updated_desc != existing_desc:
        trip_patch["description"] = updated_desc
    if target_name and target_name != existing_name:
        trip_patch["name"] = target_name

    if trip_patch:
        put_resp = rwgps_api_request("PUT", f"/trips/{int(trip_id)}.json", {"trip": trip_patch})
        updated_trip = put_resp.get("trip") if isinstance(put_resp.get("trip"), dict) else put_resp
        conn = _get_db()
        try:
            _upsert_trips_in_db(conn, [updated_trip], user_id=int(updated_trip.get("user_id") or DEFAULT_RWGPS_USER_ID))
        finally:
            conn.close()
        final_name = str(updated_trip.get("name") or target_name or existing_name)
        status = "updated"
    else:
        final_name = existing_name
        status = "unchanged"

    return {
        "status": status,
        "trip_id": int(trip_id),
        "previous_name": existing_name,
        "trip_name": final_name,
        "rwgps_url": f"{RWGPS_WEB_BASE}/trips/{int(trip_id)}",
        "youtube_short_url": f"https://youtu.be/{vid_id}" if vid_id else None,
        "prepend_line": prepend_line or None,
        "preserved_existing_lines": len(kept_lines),
    }


def run_interactive_oauth(
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    redirect_uri: str = DEFAULT_RWGPS_REDIRECT_URI,
    save_1p: bool = False,
) -> dict[str, Any]:
    """Runs one-time local loopback OAuth (`127.0.0.1:8769/callback`) and saves Bearer token to macOS Keychain."""
    cid = (client_id or _resolve_rwgps_secret("RWGPS_CLIENT_ID") or _resolve_rwgps_secret("RWGPS_API_KEY")).strip()
    csec = (client_secret or _resolve_rwgps_secret("RWGPS_CLIENT_SECRET")).strip()
    if not cid or not csec:
        raise RuntimeError(
            "Provide --client-id and --client-secret from https://ridewithgps.com/api/api_clients "
            "(with Redirect URI set to http://127.0.0.1:8769/callback)."
        )

    set_keychain_secret("RWGPS_CLIENT_ID", cid)
    set_keychain_secret("RWGPS_API_KEY", cid)
    set_keychain_secret("RWGPS_CLIENT_SECRET", csec)

    captured: dict[str, str] = {}

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if "code" in qs:
                captured["code"] = qs["code"][0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    b"<h2>AGVS RideWithGPS Authorization Complete</h2>"
                    b"<p>Token saved to macOS Keychain. You may close this tab.</p>"
                )
            else:
                captured["error"] = qs.get("error", ["unknown"])[0]
                self.send_response(400)
                self.end_headers()

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    parsed_redir = urllib.parse.urlparse(redirect_uri)
    port = parsed_redir.port or 8769
    auth_url = (
        f"{RWGPS_OAUTH_AUTHORIZE_URL}?"
        + urllib.parse.urlencode(
            {
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "response_type": "code",
            }
        )
    )
    with http.server.HTTPServer(("127.0.0.1", port), _CallbackHandler) as httpd:
        print(f"Opening RideWithGPS OAuth consent in browser:\n  {auth_url}")
        webbrowser.open(auth_url)
        httpd.timeout = 180
        httpd.handle_request()

    if "code" not in captured:
        raise RuntimeError(f"OAuth callback did not receive authorization code ({captured.get('error', 'timeout')}).")

    tok_payload = json.dumps(
        {
            "grant_type": "authorization_code",
            "code": captured["code"],
            "client_id": cid,
            "client_secret": csec,
            "redirect_uri": redirect_uri,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        RWGPS_OAUTH_TOKEN_URL,
        data=tok_payload,
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "AGVS/3.3"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        tok_data = json.loads(resp.read().decode("utf-8"))

    access_token = str(tok_data.get("access_token") or "").strip()
    if not access_token:
        raise RuntimeError(f"RideWithGPS token response missing access_token: {tok_data}")

    set_keychain_secret("RWGPS_ACCESS_TOKEN", access_token)
    if save_1p:
        save_to_1password_envvar("RWGPS_CLIENT_ID", cid)
        save_to_1password_envvar("RWGPS_CLIENT_SECRET", csec)
        save_to_1password_envvar("RWGPS_ACCESS_TOKEN", access_token)

    return {"status": "authorized", "user_id": tok_data.get("user_id"), "scope": tok_data.get("scope")}


def backfill_catalog_rwgps_titles(
    *,
    year: Optional[str] = "2026",
    only_generic: bool = True,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """
    Scans `04_Project_Catalog/<year>/` for cycling projects (`main_feature`, skipping `lab_exercise`),
    matches each to its exact GPX RideWithGPS trip, and renames generic `'Palm Springs Cycling'` /
    `'Alcúdia Cycling'` / `'San Jose Cycling'` trips + prepends published YouTube links.
    """
    from agvs_core.config import get_project_catalog_root
    from agvs_core.title_sync import extract_project_date, resolve_authoritative_project_title

    cat_root = get_project_catalog_root()
    years = [year] if year else sorted(
        p.name for p in cat_root.iterdir() if p.is_dir() and re.match(r"^20\d{2}$", p.name)
    )
    results: list[dict[str, Any]] = []
    claimed_trips: set[int] = set()

    for yr in years:
        ydir = cat_root / yr
        if not ydir.exists():
            continue
        proj_dirs = sorted(p for p in ydir.iterdir() if p.is_dir() and extract_project_date(p.name))
        # Sort main_feature ahead of lab_exercise so main ride films always claim the day's trip first
        def _tier_rank(p: Path) -> int:
            mp = p / "youtube_metadata.json"
            if mp.exists():
                try:
                    m = json.loads(mp.read_text(encoding="utf-8"))
                    if str(m.get("release_tier") or "").lower() == "lab_exercise":
                        return 1
                except Exception:
                    pass
            return 0

        for cdir in sorted(proj_dirs, key=lambda p: (_tier_rank(p), p.name)):
            live_title, meta = resolve_authoritative_project_title(cdir)
            if not live_title:
                continue
            if str(meta.get("release_tier") or "main_feature").lower() == "lab_exercise":
                continue
            if bool(meta.get("strava_leave_title_as_is")) or bool(meta.get("rwgps_leave_title_as_is")):
                continue

            matched = resolve_project_rwgps_trip(cdir)
            if not matched:
                continue
            tid = int(matched["trip_id"])
            if tid in claimed_trips:
                continue
            claimed_trips.add(tid)

            explicit_title = str(meta.get("strava_custom_title") or "").strip()
            target_title = (
                redact_private_residence_pii(explicit_title).strip()
                if explicit_title
                else clean_rwgps_title_from_video_title(live_title)
            )
            vid_id = str(meta.get("published_video_id") or meta.get("youtube_video_id") or "").strip()
            yt_url = f"https://youtu.be/{vid_id}" if len(vid_id) == 11 else None

            cur_name = matched["name"]
            will_rename = bool(target_title and target_title != cur_name and (not only_generic or matched["is_generic_name"]))
            if not will_rename and not yt_url:
                continue

            entry: dict[str, Any] = {
                "project_name": cdir.name,
                "trip_id": tid,
                "rwgps_url": matched["rwgps_url"],
                "old_name": cur_name,
                "new_name": target_title if will_rename else cur_name,
                "youtube_url": yt_url,
                "dry_run": dry_run,
            }
            if not dry_run:
                upd = prepend_youtube_link_to_rwgps(
                    video_id_or_url=yt_url,
                    trip_id=tid,
                    project_dir=cdir,
                    new_title=target_title if will_rename else None,
                    only_rename_if_generic=only_generic,
                )
                entry["status"] = upd["status"]
                meta_path = cdir / "youtube_metadata.json"
                if meta_path.exists():
                    meta["rwgps_trip_id"] = tid
                    meta["rwgps_url"] = matched["rwgps_url"]
                    meta["rwgps_synced_title"] = upd["trip_name"]
                    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
            else:
                entry["status"] = "would_update"
            results.append(entry)
    return results


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="AGVS RideWithGPS Trip Matcher & Title/YouTube Synchronizer")
    p.add_argument("--auth", action="store_true", help="Run one-time local OAuth flow and store Bearer token in macOS Keychain")
    p.add_argument("--client-id", help="RideWithGPS API Client ID / API Key")
    p.add_argument("--client-secret", help="RideWithGPS OAuth Client Secret")
    p.add_argument("--save-credentials", action="store_true", help="Store API key + Auth/Access token directly in macOS Keychain")
    p.add_argument("--api-key", help="RideWithGPS API Key (x-rwgps-api-key)")
    p.add_argument("--auth-token", help="RideWithGPS Basic Auth Token (x-rwgps-auth-token)")
    p.add_argument("--access-token", help="RideWithGPS OAuth Bearer Access Token")
    p.add_argument("--match-project", help="Resolve and print matching RideWithGPS trip for a project folder")
    p.add_argument("--sync-project", help="Rename RideWithGPS trip & prepend YouTube link for a single project folder")
    p.add_argument("--backfill-catalog", action="store_true", help="Backfill RideWithGPS titles & YouTube links across catalog")
    p.add_argument("--year", default="2026", help="Catalog year filter for --backfill-catalog (default: 2026, pass 'all' for all years)")
    p.add_argument("--overwrite-custom", action="store_true", help="Overwrite non-generic RideWithGPS titles too during backfill")
    p.add_argument("--dry-run", action="store_true", help="Preview RideWithGPS matches & renames without calling PUT")
    args = p.parse_args(argv)

    if args.save_credentials:
        if args.api_key:
            set_keychain_secret("RWGPS_API_KEY", args.api_key.strip())
            set_keychain_secret("RWGPS_CLIENT_ID", args.api_key.strip())
        if args.client_secret:
            set_keychain_secret("RWGPS_CLIENT_SECRET", args.client_secret.strip())
        if args.auth_token:
            set_keychain_secret("RWGPS_AUTH_TOKEN", args.auth_token.strip())
        if args.access_token:
            set_keychain_secret("RWGPS_ACCESS_TOKEN", args.access_token.strip())
        print(json.dumps({"status": "saved_to_keychain", "has_write_credentials": has_rwgps_write_credentials()}))
        return 0

    if args.auth:
        res = run_interactive_oauth(client_id=args.client_id, client_secret=args.client_secret)
        print(json.dumps(res, indent=2))
        return 0

    if args.match_project:
        res = resolve_project_rwgps_trip(args.match_project, refresh=True)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.sync_project:
        from agvs_core.title_sync import resolve_authoritative_project_title, resolve_catalog_and_raw_dirs

        cdir, _ = resolve_catalog_and_raw_dirs(args.sync_project)
        title, meta = resolve_authoritative_project_title(cdir)
        if not title:
            raise SystemExit(f"No authoritative title found in {cdir}")
        target = str(meta.get("strava_custom_title") or "").strip() or clean_rwgps_title_from_video_title(title)
        vid = str(meta.get("published_video_id") or meta.get("youtube_video_id") or "").strip()
        if args.dry_run:
            matched = resolve_project_rwgps_trip(cdir)
            print(json.dumps({"project": cdir.name, "matched": matched, "target_title": target, "video_id": vid or None}, indent=2, ensure_ascii=False))
            return 0
        upd = prepend_youtube_link_to_rwgps(
            video_id_or_url=f"https://youtu.be/{vid}" if len(vid) == 11 else None,
            project_dir=cdir,
            new_title=target,
        )
        print(json.dumps(upd, indent=2, ensure_ascii=False))
        return 0

    if args.backfill_catalog:
        yr = None if (args.year or "").lower() == "all" else args.year
        rows = backfill_catalog_rwgps_titles(
            year=yr,
            only_generic=not args.overwrite_custom,
            dry_run=args.dry_run,
        )
        for r in rows:
            tag = "[DRY-RUN]" if args.dry_run else f"[{r.get('status', 'ok').upper()}]"
            print(f"{tag} {r['project_name']} ({r['rwgps_url']}): {r['old_name']!r} -> {r['new_name']!r}")
        print(f"Total matched RideWithGPS trips: {len(rows)}")
        return 0

    p.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
