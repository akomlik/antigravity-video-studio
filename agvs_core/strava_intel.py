#!/usr/bin/env python3
"""
agvs_core/strava_intel.py

Personal Strava v3 API + Garmin .FIT Stamina + `ranger-sync` Clip Matcher for
Antigravity Video Studio (AGVS) and Bio-Observability.

Security & Secret Architecture (matches `garmin-personal` / `keychain_helper.py`):
  - Credentials (`STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET`, `STRAVA_REFRESH_TOKEN`)
    follow Alexander's `direnv-manager` convention (`envvar:STRAVA_*` in 1Password
    vault `Private`) and are cached in macOS Login Keychain under service prefix
    `com.akomlik.bio-observability.<KEY>` so MCP calls and background scripts run
    with ZERO Touch ID popups and ZERO plaintext token files on disk.
  - Whenever Strava rotates `refresh_token` during OAuth refresh, the updated
    `STRAVA_REFRESH_TOKEN` and short-lived `STRAVA_ACCESS_TOKEN` are atomically
    persisted to macOS Login Keychain.
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import http.server
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SERVICE_PREFIX = "com.akomlik.bio-observability"
STRAVA_API_BASE = "https://www.strava.com/api/v3"
STRAVA_TOKEN_URL = "https://www.strava.com/oauth/token"
STRAVA_AUTH_URL = "https://www.strava.com/oauth/authorize"

STUDIO_ROOT = Path(__file__).resolve().parents[1]
GDRIVE_ROOT = Path.home() / "Gdrive-gmail"
GARMIN_FIT_CACHE_DIR = GDRIVE_ROOT / "Health_Fitness" / ".agents" / "cache" / "garmin_fit"
CACHE_DB_PATH = Path.home() / ".cache" / "agvs" / "strava_intel.sqlite"

# Alexander's key physiological & racing eras (from `my_digital_brain.md`)
POST_DIAGNOSIS_START_DATE = "2022-03-01"  # March 2022 Stanford diagnosis / post-2022 comeback era
PEAK_RACING_END_DATE = "2015-12-31"       # 2012-2015 SJBC 45+ Masters / 320W FTP peak era
DEFAULT_SSOT_FTP_W = 195.0
MIN_HARD_EFFORT_FTP_RATIO = 0.80          # Never cite Strava segments/PRs unless avg_watts >= 80% of FTP


def resolve_ssot_ftp_w(default_ftp_w: float = DEFAULT_SSOT_FTP_W) -> float:
    """Reads current SSOT cycling FTP from Bio-Observability SQLite if present, falling back to `default_ftp_w`."""
    ledger_candidates = [
        GDRIVE_ROOT / "Health_Fitness" / ".agents" / "cache" / "bio_observability.sqlite",
        GDRIVE_ROOT / "Health_Fitness" / "bio_observability.sqlite",
    ]
    for db_p in ledger_candidates:
        if db_p.exists():
            try:
                with sqlite3.connect(str(db_p)) as conn:
                    row = conn.execute(
                        "SELECT ssot_ftp_w FROM activities_fit WHERE ssot_ftp_w IS NOT NULL ORDER BY start_utc_iso DESC LIMIT 1"
                    ).fetchone()
                    if row and row[0]:
                        return float(row[0])
            except Exception:
                pass
    return float(default_ftp_w)


# ---------------------------------------------------------------------------
# Keychain & 1Password Secret Resolution (Zero-Plaintext, Zero-Popup)
# ---------------------------------------------------------------------------

def get_keychain_secret(key_name: str) -> str:
    if sys.platform != "darwin":
        return ""
    user = getpass.getuser()
    service = f"{SERVICE_PREFIX}.{key_name}"
    res = subprocess.run(
        ["security", "find-generic-password", "-a", user, "-s", service, "-w"],
        capture_output=True,
        text=True,
    )
    return res.stdout.strip() if res.returncode == 0 else ""


def set_keychain_secret(key_name: str, secret_value: str) -> None:
    if sys.platform != "darwin" or not secret_value:
        return
    user = getpass.getuser()
    service = f"{SERVICE_PREFIX}.{key_name}"
    subprocess.run(
        ["security", "add-generic-password", "-U", "-a", user, "-s", service, "-w", str(secret_value)],
        check=True,
        capture_output=True,
        text=True,
    )


def resolve_secret(key_name: str) -> str:
    """
    Prefer macOS Login Keychain first for rotatable tokens (`STRAVA_REFRESH_TOKEN`,
    `STRAVA_ACCESS_TOKEN`) so rotated refresh tokens aren't shadowed by an older
    static shell envvar; fall back to `os.environ`.
    """
    if key_name in ("STRAVA_REFRESH_TOKEN", "STRAVA_ACCESS_TOKEN", "STRAVA_ACCESS_EXPIRES_AT"):
        kc = get_keychain_secret(key_name)
        if kc:
            return kc
        val = os.environ.get(key_name, "").strip()
        if val:
            set_keychain_secret(key_name, val)
            return val
        return ""

    val = os.environ.get(key_name, "").strip()
    if val:
        return val
    return get_keychain_secret(key_name)


def save_to_1password_envvar(var_name: str, secret_value: str, vault: str = "Private") -> bool:
    """
    Optionally mirror `envvar:<VAR_NAME>` into 1Password (`my.1password.com`,
    vault `Private`, category `API_CREDENTIAL`, field `credential[concealed]`)
    per Alexander's `direnv-manager` convention. Fails gracefully if `op` CLI is
    not signed in or user cancels.
    """
    title = f"envvar:{var_name}"
    try:
        chk = subprocess.run(
            ["op", "item", "get", title, "--vault", vault, "--account", "my.1password.com", "--format", "json"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if chk.returncode == 0:
            upd = subprocess.run(
                [
                    "op", "item", "edit", title,
                    "--vault", vault,
                    "--account", "my.1password.com",
                    f"credential[concealed]={secret_value}",
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
            return upd.returncode == 0
        else:
            crt = subprocess.run(
                [
                    "op", "item", "create",
                    "--category", "API Credential",
                    "--title", title,
                    "--vault", vault,
                    "--account", "my.1password.com",
                    f"credential[concealed]={secret_value}",
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
            return crt.returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------------------
# SQLite Cache for Activities & Historical Segment Efforts
# ---------------------------------------------------------------------------

def _get_db() -> sqlite3.Connection:
    CACHE_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(CACHE_DB_PATH))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS activity_cache (
            activity_id INTEGER PRIMARY KEY,
            start_date_local TEXT,
            fetched_at INTEGER,
            payload_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS segment_history_cache (
            segment_id INTEGER PRIMARY KEY,
            fetched_at INTEGER,
            efforts_json TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# OAuth Token Refresh & Authenticated Strava v3 HTTP Client
# ---------------------------------------------------------------------------

class StravaConfigError(RuntimeError):
    pass


def get_valid_access_token(force_refresh: bool = False) -> str:
    client_id = resolve_secret("STRAVA_CLIENT_ID")
    client_secret = resolve_secret("STRAVA_CLIENT_SECRET")
    refresh_token = resolve_secret("STRAVA_REFRESH_TOKEN")

    if not client_id or not client_secret or not refresh_token:
        missing = [
            k for k, v in (
                ("STRAVA_CLIENT_ID", client_id),
                ("STRAVA_CLIENT_SECRET", client_secret),
                ("STRAVA_REFRESH_TOKEN", refresh_token),
            )
            if not v
        ]
        raise StravaConfigError(
            f"Missing Strava credentials ({', '.join(missing)}). "
            "Run `./.venv/bin/python agvs_core/strava_intel.py --setup` to authorize via Strava API."
        )

    if not force_refresh:
        cached_tok = resolve_secret("STRAVA_ACCESS_TOKEN")
        exp_raw = resolve_secret("STRAVA_ACCESS_EXPIRES_AT")
        if cached_tok and exp_raw.isdigit() and int(exp_raw) > int(time.time()) + 120:
            return cached_tok

    form = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        STRAVA_TOKEN_URL,
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "AGVS-StravaIntel/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            tok_data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise StravaConfigError(f"Strava OAuth token refresh failed (HTTP {e.code}): {body}") from e

    access_token = tok_data["access_token"]
    expires_at = str(int(tok_data.get("expires_at", time.time() + 21600)))
    new_refresh = tok_data.get("refresh_token") or refresh_token

    set_keychain_secret("STRAVA_ACCESS_TOKEN", access_token)
    set_keychain_secret("STRAVA_ACCESS_EXPIRES_AT", expires_at)
    if new_refresh and new_refresh != refresh_token:
        set_keychain_secret("STRAVA_REFRESH_TOKEN", new_refresh)

    return access_token


def strava_get(path: str, params: Optional[Dict[str, Any]] = None) -> Any:
    token = get_valid_access_token(force_refresh=False)
    url = f"{STRAVA_API_BASE}{path}"
    if params:
        clean_params = {k: v for k, v in params.items() if v is not None}
        if clean_params:
            url = f"{url}?{urllib.parse.urlencode(clean_params)}"

    for attempt in range(2):
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {token}", "User-Agent": "AGVS-StravaIntel/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0:
                token = get_valid_access_token(force_refresh=True)
                continue
            body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Strava GET {path} failed (HTTP {e.code}): {body}") from e


def strava_put(path: str, payload: Dict[str, Any]) -> Any:
    token = get_valid_access_token(force_refresh=False)
    url = f"{STRAVA_API_BASE}{path}"
    body_bytes = json.dumps(payload).encode("utf-8")

    for attempt in range(2):
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "AGVS-StravaIntel/1.0",
            },
            method="PUT",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0:
                token = get_valid_access_token(force_refresh=True)
                continue
            err_body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Strava PUT {path} failed (HTTP {e.code}): {err_body}") from e


# ---------------------------------------------------------------------------
# Formatting & Telemetry Helpers
# ---------------------------------------------------------------------------

def fmt_mmss(seconds: Optional[float]) -> Optional[str]:
    if seconds is None:
        return None
    s = int(round(float(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h > 0 else f"{m}:{sec:02d}"


def parse_iso_utc(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def compute_vam_mh(elev_low: Optional[float], elev_high: Optional[float], elapsed_s: Optional[float]) -> Optional[int]:
    if elev_low is None or elev_high is None or not elapsed_s or elapsed_s <= 0:
        return None
    gain_m = float(elev_high) - float(elev_low)
    if gain_m <= 5.0:
        return None
    return int(round((gain_m / float(elapsed_s)) * 3600.0))


def get_auth_status() -> Dict[str, Any]:
    cid = bool(resolve_secret("STRAVA_CLIENT_ID"))
    csec = bool(resolve_secret("STRAVA_CLIENT_SECRET"))
    rtok = bool(resolve_secret("STRAVA_REFRESH_TOKEN"))
    if not (cid and csec and rtok):
        return {
            "configured": False,
            "has_client_id": cid,
            "has_client_secret": csec,
            "has_refresh_token": rtok,
            "setup_command": "./.venv/bin/python agvs_core/strava_intel.py --setup",
        }
    try:
        athlete = strava_get("/athlete")
        return {
            "configured": True,
            "athlete_id": athlete.get("id"),
            "username": athlete.get("username"),
            "name": f"{athlete.get('firstname', '')} {athlete.get('lastname', '')}".strip(),
            "city": athlete.get("city"),
            "state": athlete.get("state"),
            "ftp": athlete.get("ftp"),
            "bikes": [
                {"id": b.get("id"), "name": b.get("name"), "distance_km": round(float(b.get("distance", 0)) / 1000.0, 1)}
                for b in (athlete.get("bikes") or [])
            ],
        }
    except Exception as exc:
        return {
            "configured": False,
            "has_client_id": cid,
            "has_client_secret": csec,
            "has_refresh_token": rtok,
            "error": str(exc),
        }


# ---------------------------------------------------------------------------
# Activity Lookup, Segment Highlights & Era History Comparison
# ---------------------------------------------------------------------------

def fetch_detailed_activity(activity_id: int, refresh: bool = False) -> Dict[str, Any]:
    conn = _get_db()
    try:
        if not refresh:
            row = conn.execute(
                "SELECT payload_json FROM activity_cache WHERE activity_id = ?",
                (int(activity_id),),
            ).fetchone()
            if row:
                return json.loads(row[0])

        detail = strava_get(f"/activities/{int(activity_id)}", {"include_all_efforts": "true"})
        conn.execute(
            "INSERT OR REPLACE INTO activity_cache (activity_id, start_date_local, fetched_at, payload_json) VALUES (?, ?, ?, ?)",
            (
                int(activity_id),
                str(detail.get("start_date_local", ""))[:10],
                int(time.time()),
                json.dumps(detail),
            ),
        )
        conn.commit()
        return detail
    finally:
        conn.close()


def find_activity_by_date_or_recent(
    activity_id: Optional[int] = None,
    date: Optional[str] = None,
    days: int = 14,
    refresh: bool = False,
) -> Dict[str, Any]:
    if activity_id is not None:
        return fetch_detailed_activity(int(activity_id), refresh=refresh)

    if date:
        target_day = dt.date.fromisoformat(date[:10])
        after_epoch = int(dt.datetime(target_day.year, target_day.month, target_day.day, tzinfo=dt.timezone.utc).timestamp()) - 43200
        before_epoch = after_epoch + 86400 * 2 + 43200
        acts = strava_get("/athlete/activities", {"after": after_epoch, "before": before_epoch, "per_page": 30})
        ride_matches = [
            a for a in acts
            if str(a.get("start_date_local", ""))[:10] == target_day.isoformat()
            and a.get("sport_type", a.get("type", "")) in ("Ride", "VirtualRide", "GravelRide", "MountainBikeRide", "EBikeRide")
        ]
        if not ride_matches:
            ride_matches = [a for a in acts if str(a.get("start_date_local", ""))[:10] == target_day.isoformat()]
        if not ride_matches:
            raise LookupError(f"No Strava activity found on local date {target_day.isoformat()}")
        # Pick longest ride on that date if multiple
        best = max(ride_matches, key=lambda x: float(x.get("distance", 0.0)))
        return fetch_detailed_activity(int(best["id"]), refresh=refresh)

    after_epoch = int(time.time()) - max(1, int(days)) * 86400
    acts = strava_get("/athlete/activities", {"after": after_epoch, "per_page": 30})
    rides = [
        a for a in acts
        if a.get("sport_type", a.get("type", "")) in ("Ride", "VirtualRide", "GravelRide", "MountainBikeRide")
    ] or acts
    if not rides:
        raise LookupError(f"No Strava activities found in the last {days} days")
    return fetch_detailed_activity(int(rides[0]["id"]), refresh=refresh)


def _summarize_effort_row(e: Dict[str, Any]) -> Dict[str, Any]:
    elapsed = int(e.get("elapsed_time") or 0)
    local_dt = str(e.get("start_date_local") or e.get("start_date") or "")
    return {
        "effort_id": e.get("id"),
        "activity_id": (e.get("activity") or {}).get("id"),
        "date": local_dt[:10],
        "year": int(local_dt[:4]) if len(local_dt) >= 4 and local_dt[:4].isdigit() else None,
        "elapsed_time_s": elapsed,
        "elapsed_mmss": fmt_mmss(elapsed),
        "moving_time_s": e.get("moving_time"),
        "average_watts": round(float(e["average_watts"]), 1) if e.get("average_watts") is not None else None,
        "average_hr_bpm": round(float(e["average_heartrate"]), 1) if e.get("average_heartrate") is not None else None,
        "max_hr_bpm": round(float(e["max_heartrate"]), 1) if e.get("max_heartrate") is not None else None,
        "average_cadence": round(float(e["average_cadence"]), 1) if e.get("average_cadence") is not None else None,
        "pr_rank": e.get("pr_rank"),
    }


def compare_segment_history(
    segment_id: int,
    current_effort_id: Optional[int] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """
    Pulls all of Alexander's historical efforts on `segment_id` and computes:
      - All-Time PR (`all_time_pr`)
      - 2012-2015 Racing Prime Best (`prime_2012_2015_best`)
      - Post-March-2022 Comeback Era Best (`post_2022_era_best` + rank in post-2022 era!)
      - Current Year Season Best (`season_best`)
      - Most Recent Prior Attempt (`most_recent_prior`)
    """
    conn = _get_db()
    raw_efforts: Optional[List[Dict[str, Any]]] = None
    try:
        if not refresh:
            row = conn.execute(
                "SELECT efforts_json, fetched_at FROM segment_history_cache WHERE segment_id = ?",
                (int(segment_id),),
            ).fetchone()
            if row and (int(time.time()) - int(row[1])) < 86400 * 3:
                raw_efforts = json.loads(row[0])

        if raw_efforts is None:
            raw_efforts = []
            start_cursor = "2008-01-01T00:00:00Z"
            end_bound = "2035-12-31T23:59:59Z"
            for page_idx in range(8):  # up to 1,600 lifetime efforts on a single segment!
                params: Dict[str, Any] = {"segment_id": int(segment_id), "per_page": 200}
                if page_idx > 0:
                    params["start_date_local"] = start_cursor
                    params["end_date_local"] = end_bound
                batch = strava_get("/segment_efforts", params)
                if not isinstance(batch, list) or not batch:
                    break
                existing_ids = {x.get("id") for x in raw_efforts}
                new_items = [x for x in batch if x.get("id") not in existing_ids]
                raw_efforts.extend(new_items)
                if len(batch) < 200 or not new_items:
                    break
                # Detect Strava sort direction dynamically (descending newest->oldest vs ascending)
                first_dt = str(batch[0].get("start_date_local") or "")
                last_dt = str(batch[-1].get("start_date_local") or "")
                if first_dt > last_dt:
                    end_bound = last_dt
                else:
                    start_cursor = last_dt

            conn.execute(
                "INSERT OR REPLACE INTO segment_history_cache (segment_id, fetched_at, efforts_json) VALUES (?, ?, ?)",
                (int(segment_id), int(time.time()), json.dumps(raw_efforts)),
            )
            conn.commit()
    finally:
        conn.close()

    seg_detail: Dict[str, Any] = {}
    try:
        seg_detail = strava_get(f"/segments/{int(segment_id)}")
    except Exception:
        pass
    seg_stats = seg_detail.get("athlete_segment_stats") or {}
    seg_meta = seg_detail or ((raw_efforts[0].get("segment") or {}) if raw_efforts else {})
    rows = [_summarize_effort_row(e) for e in raw_efforts if e.get("elapsed_time")]
    rows_by_date = sorted(rows, key=lambda r: (r["date"] or "", r["effort_id"] or 0))
    rows_by_speed = sorted(rows, key=lambda r: (r["elapsed_time_s"], r["date"] or ""))

    all_time_pr = rows_by_speed[0] if rows_by_speed else None
    if seg_stats.get("pr_elapsed_time"):
        stat_pr_s = int(seg_stats["pr_elapsed_time"])
        if not all_time_pr or stat_pr_s < all_time_pr["elapsed_time_s"]:
            all_time_pr = {
                "effort_id": seg_stats.get("pr_activity_id"),
                "activity_id": seg_stats.get("pr_activity_id"),
                "date": str(seg_stats.get("pr_date") or "")[:10],
                "year": int(str(seg_stats["pr_date"])[:4]) if seg_stats.get("pr_date") else None,
                "elapsed_time_s": stat_pr_s,
                "elapsed_mmss": fmt_mmss(stat_pr_s),
                "average_watts": None,
                "pr_rank": 1,
            }
    total_attempts = max(len(rows), int(seg_stats.get("effort_count") or 0))
    prime_efforts = [r for r in rows_by_speed if r["date"] and r["date"] <= PEAK_RACING_END_DATE]
    post_2022_efforts = [r for r in rows_by_speed if r["date"] and r["date"] >= POST_DIAGNOSIS_START_DATE]

    current_row = None
    if current_effort_id is not None:
        current_row = next((r for r in rows if r["effort_id"] == int(current_effort_id)), None)
    elif rows_by_date:
        current_row = rows_by_date[-1]

    prior_rows = [
        r for r in rows_by_date
        if not current_row or (r["date"] <= current_row["date"] and r["effort_id"] != current_row["effort_id"])
    ]
    most_recent_prior = prior_rows[-1] if prior_rows else None

    current_all_time_rank = None
    current_post_2022_rank = None
    if current_row:
        for idx, r in enumerate(rows_by_speed, 1):
            if r["effort_id"] == current_row["effort_id"]:
                current_all_time_rank = idx
                break
        for idx, r in enumerate(post_2022_efforts, 1):
            if r["effort_id"] == current_row["effort_id"]:
                current_post_2022_rank = idx
                break

    dist_m = float(seg_meta.get("distance") or 0.0)
    return {
        "segment_id": int(segment_id),
        "segment_name": seg_meta.get("name"),
        "distance_m": round(dist_m, 1) if dist_m else None,
        "distance_mi": round(dist_m / 1609.344, 2) if dist_m else None,
        "average_grade_pct": seg_meta.get("average_grade"),
        "maximum_grade_pct": seg_meta.get("maximum_grade"),
        "total_attempts": total_attempts,
        "first_attempt_date": rows_by_date[0]["date"] if rows_by_date else None,
        "latest_attempt_date": rows_by_date[-1]["date"] if rows_by_date else None,
        "current_effort": current_row,
        "current_all_time_rank": current_all_time_rank,
        "current_post_2022_rank": current_post_2022_rank,
        "is_post_2022_era_pr": current_post_2022_rank == 1 and len(post_2022_efforts) >= 2,
        "all_time_pr": all_time_pr,
        "prime_2012_2015_best": prime_efforts[0] if prime_efforts else None,
        "post_2022_era_best": post_2022_efforts[0] if post_2022_efforts else None,
        "post_2022_attempts": len(post_2022_efforts),
        "most_recent_prior": most_recent_prior,
        "top_5_all_time": rows_by_speed[:5],
        "top_5_post_2022": post_2022_efforts[:5],
    }


def get_ride_segment_highlights(
    activity_id: Optional[int] = None,
    date: Optional[str] = None,
    days: int = 14,
    include_history_for_highlights: bool = True,
    refresh: bool = False,
) -> Dict[str, Any]:
    detail = find_activity_by_date_or_recent(activity_id=activity_id, date=date, days=days, refresh=refresh)
    efforts = detail.get("segment_efforts") or []

    ssot_ftp_w = resolve_ssot_ftp_w()
    min_hard_effort_w = round(ssot_ftp_w * MIN_HARD_EFFORT_FTP_RATIO, 1)

    parsed_efforts: List[Dict[str, Any]] = []
    for e in efforts:
        seg = e.get("segment") or {}
        seg_id = seg.get("id")
        dist_m = float(e.get("distance") or seg.get("distance") or 0.0)
        elapsed_s = int(e.get("elapsed_time") or 0)
        start_utc = parse_iso_utc(e["start_date"])
        end_utc = start_utc + dt.timedelta(seconds=elapsed_s)
        elev_low = seg.get("elevation_low")
        elev_high = seg.get("elevation_high")
        gain_m = round(float(elev_high) - float(elev_low), 1) if (elev_high is not None and elev_low is not None) else None
        avg_grade = seg.get("average_grade")
        pr_rank = e.get("pr_rank")
        kom_rank = e.get("kom_rank")
        avg_w = round(float(e["average_watts"]), 1) if e.get("average_watts") is not None else None

        avg_hr = round(float(e["average_heartrate"]), 1) if e.get("average_heartrate") is not None else None
        max_hr = round(float(e["max_heartrate"]), 1) if e.get("max_heartrate") is not None else None

        # Genuine Hard-Effort Gate (Article XVII): Never cite Strava numbers or "fake" PRs
        # from casual Zone 1/2 cruising unless segment average power >= 80% of FTP
        # (and not a brief flat Zone 1/low-Zone-2 roll < 125 bpm under 90% FTP).
        is_zone12_cruise = bool(
            avg_hr is not None
            and avg_hr < 125.0
            and (avg_w is None or avg_w < ssot_ftp_w * 0.90)
        )
        meets_hard_effort_gate = bool(
            avg_w is not None
            and avg_w >= min_hard_effort_w
            and not is_zone12_cruise
        )
        ftp_pct = round((avg_w / ssot_ftp_w) * 100.0, 1) if (avg_w is not None and ssot_ftp_w > 0) else None
        suppressed_low_effort_pr = bool(pr_rank in (1, 2, 3) and not meets_hard_effort_gate)

        is_genuine_climb_or_sprint = bool(
            (kom_rank is not None and kom_rank <= 10)
            or (seg.get("climb_category") or 0) >= 1
            or (avg_grade is not None and float(avg_grade) >= 4.0 and elapsed_s >= 120)
            or (avg_w is not None and avg_w >= 260 and elapsed_s >= 25)
            or seg.get("starred")
        )
        is_climb_or_featured = bool(
            meets_hard_effort_gate
            and (pr_rank in (1, 2, 3) or is_genuine_climb_or_sprint)
        )

        item: Dict[str, Any] = {
            "effort_id": e.get("id"),
            "segment_id": seg_id,
            "name": e.get("name") or seg.get("name"),
            "starred": bool(seg.get("starred")),
            "climb_category": seg.get("climb_category"),
            "start_utc": start_utc.isoformat(),
            "end_utc": end_utc.isoformat(),
            "elapsed_time_s": elapsed_s,
            "elapsed_mmss": fmt_mmss(elapsed_s),
            "moving_time_s": e.get("moving_time"),
            "distance_m": round(dist_m, 1),
            "distance_mi": round(dist_m / 1609.344, 2),
            "elevation_gain_m": gain_m,
            "elevation_gain_ft": int(round(gain_m * 3.28084)) if gain_m is not None else None,
            "average_grade_pct": avg_grade,
            "maximum_grade_pct": seg.get("maximum_grade"),
            "average_watts": avg_w,
            "ftp_pct": ftp_pct,
            "meets_hard_effort_gate": meets_hard_effort_gate,
            "suppressed_low_effort_pr": suppressed_low_effort_pr,
            "suppressed_trivial_history_pr": False,
            "is_valid_pr_citation": False,
            "average_hr_bpm": avg_hr,
            "max_hr_bpm": max_hr,
            "vam_m_h": compute_vam_mh(elev_low, elev_high, elapsed_s),
            "pr_rank": pr_rank,
            "kom_rank": kom_rank,
            "achievements": e.get("achievements") or [],
            "is_notable": is_climb_or_featured,
            "_is_genuine_climb_or_sprint": is_genuine_climb_or_sprint,
        }
        parsed_efforts.append(item)

    # Enrich notable segments (prioritizing PR medals, starred segments, and longest climbs)
    if include_history_for_highlights:
        notable_targets = sorted(
            [x for x in parsed_efforts if x["is_notable"] and x["segment_id"]],
            key=lambda x: (
                0 if x["pr_rank"] in (1, 2, 3) else 1,
                0 if x["starred"] else 1,
                -(x["elapsed_time_s"] or 0),
            ),
        )[:25]
        for x in notable_targets:
            try:
                hist = compare_segment_history(int(x["segment_id"]), current_effort_id=x["effort_id"], refresh=False)
                total_att = int(hist.get("total_attempts") or 0)
                p22_att = int(hist.get("post_2022_attempts") or 0)
                x["history_summary"] = {
                    "total_attempts": total_att,
                    "post_2022_attempts": p22_att,
                    "current_all_time_rank": hist["current_all_time_rank"],
                    "current_post_2022_rank": hist["current_post_2022_rank"],
                    "is_post_2022_era_pr": hist["is_post_2022_era_pr"],
                    "all_time_pr": hist["all_time_pr"],
                    "prime_2012_2015_best": hist["prime_2012_2015_best"],
                    "post_2022_era_best": hist["post_2022_era_best"],
                    "most_recent_prior": hist["most_recent_prior"],
                }
                # Never cite a PR / 2nd / 3rd medal unless ridden >= 3 times total
                # (riding an obscure segment once before at a leisurely pace does not count!).
                has_meaningful_benchmark = total_att >= 3
                if x["pr_rank"] in (1, 2, 3) and not has_meaningful_benchmark:
                    x["suppressed_trivial_history_pr"] = True
                    if not x["_is_genuine_climb_or_sprint"]:
                        x["is_notable"] = False
                elif x["meets_hard_effort_gate"] and has_meaningful_benchmark and (
                    x["pr_rank"] in (1, 2, 3)
                    or hist["is_post_2022_era_pr"]
                    or (hist["current_post_2022_rank"] in (1, 2, 3) and p22_att >= 3)
                ):
                    x["is_valid_pr_citation"] = True
                    x["is_notable"] = True
            except Exception as exc:
                x["history_error"] = str(exc)

    for x in parsed_efforts:
        x.pop("_is_genuine_climb_or_sprint", None)

    highlights = [
        x for x in parsed_efforts
        if x["meets_hard_effort_gate"]
        and (x["is_valid_pr_citation"] or x["is_notable"])
    ]

    dist_m = float(detail.get("distance") or 0.0)
    elev_m = float(detail.get("total_elevation_gain") or 0.0)
    verified_weather = parse_windsock_weather(str(detail.get("description") or ""))
    strava_max_mps = float(detail.get("max_speed") or 0.0)
    strava_max_mph = round(strava_max_mps * 2.2369362920544, 2) if strava_max_mps > 0 else 0.0

    fit_max_mph: Optional[float] = None
    fit_files_matched: List[str] = []
    fit_laps_count = 0
    if detail.get("start_date"):
        try:
            r_start_u = parse_iso_utc(str(detail["start_date"]))
            r_el_s = float(detail.get("elapsed_time") or detail.get("moving_time") or 14400.0)
            r_end_u = r_start_u + dt.timedelta(seconds=max(60.0, r_el_s))
            fit_b = _load_matching_garmin_fit_bundle(r_start_u, ride_end_utc=r_end_u)
            if fit_b.get("fit_files"):
                fit_files_matched = [fp.name for fp in fit_b["fit_files"]]
                fit_laps_count = len(fit_b.get("laps") or [])
                if float(fit_b.get("max_speed_mph") or 0.0) > 0:
                    fit_max_mph = float(fit_b["max_speed_mph"])
        except Exception:
            pass

    eff_max_mph = max(fit_max_mph or 0.0, strava_max_mph)
    smoothing_delta_mph = (
        round(fit_max_mph - strava_max_mph, 2)
        if (fit_max_mph is not None and strava_max_mph > 0 and (fit_max_mph - strava_max_mph) >= 0.05)
        else 0.0
    )

    return {
        "activity_id": detail.get("id"),
        "name": detail.get("name"),
        "start_date_local": detail.get("start_date_local"),
        "start_date_utc": detail.get("start_date"),
        "distance_mi": round(dist_m / 1609.344, 2),
        "distance_km": round(dist_m / 1000.0, 2),
        "elevation_gain_ft": int(round(elev_m * 3.28084)),
        "elevation_gain_m": round(elev_m, 1),
        "moving_time_mmss": fmt_mmss(detail.get("moving_time")),
        "max_speed_mph": eff_max_mph,
        "max_speed_source": "garmin_fit" if fit_max_mph and fit_max_mph >= strava_max_mph else "strava_velocity_smooth_5s",
        "garmin_fit_max_speed_mph": fit_max_mph,
        "strava_max_speed_mph": strava_max_mph,
        "strava_5s_smoothing_delta_mph": smoothing_delta_mph,
        "garmin_fit_files": fit_files_matched,
        "garmin_fit_laps_count": fit_laps_count,
        "average_watts": detail.get("average_watts"),
        "weighted_average_watts": detail.get("weighted_average_watts"),
        "max_watts": detail.get("max_watts"),
        "average_hr_bpm": detail.get("average_heartrate"),
        "max_hr_bpm": detail.get("max_heartrate"),
        "pr_count": detail.get("pr_count"),
        "achievement_count": detail.get("achievement_count"),
        "gear_name": (detail.get("gear") or {}).get("name"),
        "verified_weather": verified_weather,
        "total_segments_count": len(parsed_efforts),
        "highlights_count": len(highlights),
        "highlights": highlights,
        "all_segment_efforts": parsed_efforts,
    }


def parse_windsock_weather(description: str) -> Dict[str, Any]:
    """
    Extracts ground-truth meteorological conditions from `-- myWindsock.com Report --`
    in the Strava activity description. NEVER use Garmin head-unit `average_temp` or
    GPX `<atemp>` (direct sun on the black Garmin bezel inflates readings by +4..+6°C).
    """
    desc = description or ""
    out: Dict[str, Any] = {
        "source": "none_in_strava_description",
        "warning": "NEVER use Garmin Edge average_temp or GPX <gpxtpx:atemp> for ambient weather (solar heating inflates by +4..+6°C).",
    }
    m_temp = re.search(r"Temp:\s*([+-]?\d+(?:\.\d+)?)(?:\s*-\s*([+-]?\d+(?:\.\d+)?))?\s*°?\s*([CF])", desc, re.IGNORECASE)
    if m_temp:
        v1 = float(m_temp.group(1))
        v2 = float(m_temp.group(2)) if m_temp.group(2) is not None else v1
        unit = m_temp.group(3).upper()
        if unit == "C":
            c_min, c_max = min(v1, v2), max(v1, v2)
            f_min, f_max = round(c_min * 9.0 / 5.0 + 32.0, 1), round(c_max * 9.0 / 5.0 + 32.0, 1)
        else:
            f_min, f_max = min(v1, v2), max(v1, v2)
            c_min, c_max = round((f_min - 32.0) * 5.0 / 9.0, 1), round((f_max - 32.0) * 5.0 / 9.0, 1)
        out["source"] = "strava_mywindsock_report"
        out["temp_c_min"] = c_min
        out["temp_c_max"] = c_max
        out["temp_f_min"] = f_min
        out["temp_f_max"] = f_max
        out["summary_metric"] = f"{c_min}-{c_max} °C" if c_min != c_max else f"{c_max} °C"
        out["summary_imperial"] = f"{int(round(f_min))}-{int(round(f_max))} °F" if int(round(f_min)) != int(round(f_max)) else f"{int(round(f_max))} °F"
    m_hw = re.search(r"Headwind:\s*([^\n\r]+)", desc, re.IGNORECASE)
    if m_hw:
        out["headwind"] = m_hw.group(1).strip()
    m_pr = re.search(r"Precip:\s*([^\n\r]+)", desc, re.IGNORECASE)
    if m_pr:
        out["precip"] = m_pr.group(1).strip()
    return out


# ---------------------------------------------------------------------------
# Garmin .FIT Stamina & `ranger-sync` Clip Window Fusion
# ---------------------------------------------------------------------------

def _load_matching_garmin_fit_bundle(
    ride_start_utc: dt.datetime,
    *,
    ride_end_utc: Optional[dt.datetime] = None,
    project_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Auto-discovers and merges matching Garmin `.FIT` files across `<project_dir>/*.fit`
    (plus paired raw/catalog folder) AND `Health_Fitness/.agents/cache/garmin_fit/*.fit`
    across the full `[ride_start_utc, ride_end_utc]` ride window (supporting multi-part & combined rides).
    """
    from agvs_core.telemetry_gpx import load_matching_garmin_fit_bundle

    return load_matching_garmin_fit_bundle(
        ride_start_utc,
        ride_end_utc,
        project_dir=project_dir,
        fit_cache_dir=GARMIN_FIT_CACHE_DIR,
        include_cache=True,
    )


def _load_matching_garmin_fit_records(
    ride_start_utc: dt.datetime,
    *,
    ride_end_utc: Optional[dt.datetime] = None,
    project_dir: Optional[Path] = None,
) -> Tuple[Optional[Path], List[Dict[str, Any]]]:
    """
    Backwards-compatible wrapper returning `(primary_fit_path, merged_1hz_records)` across
    local `<project_dir>/*.fit` and `Health_Fitness/.agents/cache/garmin_fit/*.fit`.
    """
    bundle = _load_matching_garmin_fit_bundle(
        ride_start_utc,
        ride_end_utc=ride_end_utc,
        project_dir=project_dir,
    )
    fit_files = bundle.get("fit_files") or []
    return (fit_files[0] if fit_files else None), list(bundle.get("records") or [])


def _summarize_fit_window(records: List[Dict[str, Any]], start_utc: dt.datetime, end_utc: dt.datetime) -> Optional[Dict[str, Any]]:
    if not records:
        return None
    win = [r for r in records if start_utc <= r["utc"] <= end_utc]
    if not win:
        return None
    powers = [r["power"] for r in win if "power" in r]
    spds_mph = [float(r["speed_mph"]) for r in win if r.get("speed_mph") is not None]
    stams = [r["stamina"] for r in win if "stamina" in r]
    pconds = [r["perf_cond"] for r in win if "perf_cond" in r]

    peak_15s_w = None
    if len(powers) >= 15:
        peak_15s_w = int(round(max(sum(powers[i:i + 15]) / 15.0 for i in range(len(powers) - 14))))

    return {
        "max_power_1s_w": max(powers) if powers else None,
        "peak_15s_avg_w": peak_15s_w,
        "max_speed_mph": round(max(spds_mph), 2) if spds_mph else None,
        "stamina_start_pct": stams[0] if stams else None,
        "stamina_end_pct": stams[-1] if stams else None,
        "stamina_min_pct": min(stams) if stams else None,
        "perf_condition_range": [min(pconds), max(pconds)] if pconds else None,
    }


def _resolve_manifest_path(project_dir: str) -> Path:
    p = Path(project_dir).expanduser()
    if not p.is_absolute():
        p = (STUDIO_ROOT / p).resolve()
    if (p / "project_manifest.json").exists():
        return p / "project_manifest.json"
    # Check 04_Project_Catalog/YEAR/<name>/project_manifest.json
    cat_candidate = STUDIO_ROOT / "04_Project_Catalog" / p.parent.name / p.name / "project_manifest.json"
    if cat_candidate.exists():
        return cat_candidate
    raise FileNotFoundError(f"Could not find project_manifest.json for {project_dir}")


def _infer_project_local_ride_date(manifest_dir: Path, manifest: Dict[str, Any]) -> Optional[str]:
    """
    Infers the true local ride date `YYYY-MM-DD` for a project:
      1. Primary GPX/FIT ground-truth ride timestamp converted to local ride timezone
         (handling projects like `2026-12-28_Last_Ride_Z4_Intervals` whose GPX/FIT was ridden on `2026-12-29`),
      2. Fallback to `YYYY-MM-DD` prefix of `project_name` / folder name.
    """
    from zoneinfo import ZoneInfo

    try:
        from agvs_core.telemetry_gpx import _resolve_candidate_project_fit_dirs, select_primary_ride_gpx
        import xml.etree.ElementTree as ET

        for cand_d in _resolve_candidate_project_fit_dirs(manifest_dir):
            primary_gpx, _ = select_primary_ride_gpx(cand_d, project_name=manifest.get("project_name") or manifest_dir.name)
            if primary_gpx and primary_gpx.exists():
                root = ET.parse(primary_gpx).getroot()
                for trkpt in root.iter():
                    if not trkpt.tag.endswith("trkpt"):
                        continue
                    lat = float(trkpt.attrib.get("lat", 0.0))
                    lon = float(trkpt.attrib.get("lon", 0.0))
                    for ch in trkpt.iter():
                        if ch.tag.split("}")[-1] == "time" and ch.text:
                            ts_u = parse_iso_utc(ch.text.strip())
                            tz_n = "Europe/Madrid" if (35.0 <= lat <= 45.0 and -10.0 <= lon <= 15.0) else "America/Los_Angeles"
                            return ts_u.astimezone(ZoneInfo(tz_n)).date().isoformat()
                    break
    except Exception:
        pass

    proj_name = str(manifest.get("project_name") or manifest_dir.name)
    if len(proj_name) >= 10 and proj_name[4] == "-" and proj_name[7] == "-":
        return proj_name[:10]
    return None


def match_segments_to_clips(
    project_dir: str,
    activity_id: Optional[int] = None,
    date: Optional[str] = None,
    include_all_segments: bool = False,
    refresh: bool = False,
) -> Dict[str, Any]:
    """
    Pairs Strava segment efforts for a ride directly against `ranger-sync`-aligned
    `VIDEO_*.MP4` / `IMG_*.MOV` clips in `project_manifest.json`, computing exact
    `[src_in_s, src_out_s]` in-clip timecodes AND fusing Edge 1040 `.FIT` Firstbeat
    Stamina (`start% -> end%`), 1Hz ground-truth speed, & 1s/15s peak power!
    """
    manifest_path = _resolve_manifest_path(project_dir)
    manifest = json.loads(manifest_path.read_text())

    # Infer ride date from primary GPX/FIT ground truth first, falling back to folder `YYYY-MM-DD_*`
    if activity_id is None and not date:
        date = _infer_project_local_ride_date(manifest_path.parent, manifest)

    ride_data = get_ride_segment_highlights(
        activity_id=activity_id,
        date=date,
        include_history_for_highlights=True,
        refresh=refresh,
    )
    ride_start_utc = parse_iso_utc(ride_data["start_date_utc"])
    all_effs = ride_data.get("all_segment_efforts") or []
    ride_end_utc = (
        max(parse_iso_utc(e["end_utc"]) for e in all_effs) + dt.timedelta(minutes=20)
        if all_effs
        else (ride_start_utc + dt.timedelta(hours=5))
    )
    fit_bundle = _load_matching_garmin_fit_bundle(
        ride_start_utc,
        ride_end_utc=ride_end_utc,
        project_dir=manifest_path.parent,
    )
    fit_files = fit_bundle.get("fit_files") or []
    fit_path = fit_files[0] if fit_files else None
    fit_records = list(fit_bundle.get("records") or [])

    # Index all video clips with UTC `[clip_start, clip_end]`
    video_clips: List[Dict[str, Any]] = []
    for item in manifest.get("media_inventory") or []:
        if item.get("media_type") != "video" or item.get("exclude_from_timeline"):
            continue
        dur = float(item.get("duration_s") or 0.0)
        ts_str = (item.get("editorial") or {}).get("matched_gpx_utc") or item.get("creation_time_utc")
        if not ts_str or dur <= 0:
            continue
        c_start = parse_iso_utc(ts_str)
        video_clips.append(
            {
                "filename": item["filename"],
                "source_device": item.get("source_device"),
                "duration_s": round(dur, 2),
                "clip_start_utc": c_start,
                "clip_end_utc": c_start + dt.timedelta(seconds=dur),
                "distance_mi": (item.get("editorial") or {}).get("distance_mi"),
            }
        )

    source_efforts = ride_data["all_segment_efforts"] if include_all_segments else ride_data["highlights"]
    matched_results: List[Dict[str, Any]] = []
    for eff in source_efforts:
        s_start = parse_iso_utc(eff["start_utc"])
        s_end = parse_iso_utc(eff["end_utc"])
        overlapping_clips: List[Dict[str, Any]] = []
        for vc in video_clips:
            ov_start = max(s_start, vc["clip_start_utc"])
            ov_end = min(s_end, vc["clip_end_utc"])
            ov_dur = (ov_end - ov_start).total_seconds()
            if ov_dur > 0.5:
                src_in = round(max(0.0, (ov_start - vc["clip_start_utc"]).total_seconds()), 2)
                src_out = round(min(vc["duration_s"], (ov_end - vc["clip_start_utc"]).total_seconds()), 2)
                overlapping_clips.append(
                    {
                        "filename": vc["filename"],
                        "source_device": vc["source_device"],
                        "clip_duration_s": vc["duration_s"],
                        "segment_src_in_s": src_in,
                        "segment_src_out_s": src_out,
                        "overlap_duration_s": round(ov_dur, 2),
                        "captures_segment_entry": vc["clip_start_utc"] <= s_start <= vc["clip_end_utc"],
                        "captures_segment_finish": vc["clip_start_utc"] <= s_end <= vc["clip_end_utc"],
                    }
                )

        fit_summary = _summarize_fit_window(fit_records, s_start, s_end)

        # Build ready-to-render bilingual badge text (`EN` Imperial + `RU` Metric)
        # Enforce Genuine Hard-Effort Gate (`>= 80% FTP` + `>= 2` career attempts before claiming PRs!)
        hist = eff.get("history_summary") or {}
        has_real_history = int(hist.get("total_attempts") or 0) >= 2
        pr_tag_en = ""
        pr_tag_ru = ""
        if eff.get("meets_hard_effort_gate") and has_real_history:
            if eff.get("pr_rank") == 1:
                pr_tag_en = "ALL-TIME PR"
                pr_tag_ru = "ЛИЧНЫЙ РЕКОРД"
            elif eff.get("pr_rank") == 2:
                pr_tag_en = "2ND ALL-TIME"
                pr_tag_ru = "2-Е ВРЕМЯ ЗА ВСЁ ВРЕМЯ"
            elif eff.get("pr_rank") == 3:
                pr_tag_en = "3RD ALL-TIME"
                pr_tag_ru = "3-Е ВРЕМЯ ЗА ВСЁ ВРЕМЯ"
            elif hist.get("is_post_2022_era_pr"):
                pr_tag_en = "POST-2022 ERA PR"
                pr_tag_ru = "ЛУЧШЕЕ С 2022 ГОДА"
            elif hist.get("all_time_pr"):
                all_pr = hist["all_time_pr"]
                pr_tag_en = f"PR {all_pr['elapsed_mmss']} ({all_pr['year']})"
                pr_tag_ru = f"Рекорд {all_pr['elapsed_mmss']} ({all_pr['year']})"

        sub_parts_en = [f"{eff['elapsed_mmss']}"]
        sub_parts_ru = [f"{eff['elapsed_mmss']}"]
        if eff.get("average_watts"):
            sub_parts_en.append(f"{int(round(eff['average_watts']))}W Avg")
            sub_parts_ru.append(f"{int(round(eff['average_watts']))} Вт ср.")
        if fit_summary and fit_summary.get("stamina_start_pct") is not None and fit_summary.get("stamina_end_pct") is not None:
            sub_parts_en.append(f"Stamina {fit_summary['stamina_start_pct']}%->{fit_summary['stamina_end_pct']}%")
            sub_parts_ru.append(f"Выносл. {fit_summary['stamina_start_pct']}%->{fit_summary['stamina_end_pct']}%")
        if pr_tag_en:
            sub_parts_en.append(pr_tag_en)
            sub_parts_ru.append(pr_tag_ru)

        enriched = dict(eff)
        enriched["garmin_fit_window"] = fit_summary
        enriched["matched_clips"] = overlapping_clips
        enriched["suggested_badge"] = {
            "title": f"STRAVA SEGMENT · {str(eff['name']).upper()}",
            "subtitle": " · ".join(sub_parts_en),
            "title_ru": f"СЕГМЕНТ STRAVA · {str(eff['name']).upper()}",
            "subtitle_ru": " · ".join(sub_parts_ru),
        }
        matched_results.append(enriched)

    strava_max_mph = float(ride_data.get("strava_max_speed_mph") or 0.0)
    fit_max_mph = (
        float(fit_bundle["max_speed_mph"])
        if float(fit_bundle.get("max_speed_mph") or 0.0) > 0
        else ride_data.get("garmin_fit_max_speed_mph")
    )
    eff_max_mph = max(float(fit_max_mph or 0.0), strava_max_mph)
    smoothing_delta_mph = (
        round(float(fit_max_mph) - strava_max_mph, 2)
        if (fit_max_mph is not None and strava_max_mph > 0 and (float(fit_max_mph) - strava_max_mph) >= 0.05)
        else 0.0
    )

    return {
        "project_name": manifest.get("project_name"),
        "manifest_path": str(manifest_path.relative_to(STUDIO_ROOT)) if manifest_path.is_relative_to(STUDIO_ROOT) else str(manifest_path),
        "strava_activity_id": ride_data["activity_id"],
        "strava_activity_name": ride_data["name"],
        "verified_weather": ride_data.get("verified_weather"),
        "garmin_fit_fused": bool(fit_path),
        "garmin_fit_file": fit_path.name if fit_path else None,
        "garmin_fit_files": [fp.name for fp in fit_files],
        "garmin_fit_laps_count": len(fit_bundle.get("laps") or []),
        "max_speed_mph": eff_max_mph,
        "max_speed_source": "garmin_fit" if (fit_max_mph and float(fit_max_mph) >= strava_max_mph) else "strava_velocity_smooth_5s",
        "garmin_fit_max_speed_mph": fit_max_mph,
        "strava_max_speed_mph": strava_max_mph,
        "strava_5s_smoothing_delta_mph": smoothing_delta_mph,
        "matched_segments_count": sum(1 for x in matched_results if x["matched_clips"]),
        "segments": matched_results,
    }


# ---------------------------------------------------------------------------
# One-Click Interactive Local OAuth Bootstrapper (`--setup`)
# ---------------------------------------------------------------------------

def run_interactive_oauth_setup(
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    port: int = 8768,
    save_1p: bool = True,
) -> Dict[str, Any]:
    cid = (client_id or resolve_secret("STRAVA_CLIENT_ID") or input("Enter Strava Client ID (from strava.com/settings/api): ").strip())
    csec = (client_secret or resolve_secret("STRAVA_CLIENT_SECRET") or getpass.getpass("Enter Strava Client Secret: ").strip())
    if not cid or not csec:
        raise ValueError("Both Client ID and Client Secret are required.")

    set_keychain_secret("STRAVA_CLIENT_ID", cid)
    set_keychain_secret("STRAVA_CLIENT_SECRET", csec)

    captured: Dict[str, str] = {}

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if "code" in qs:
                captured["code"] = qs["code"][0]
                captured["scope"] = qs.get("scope", [""])[0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    b"<html><body style='font-family:sans-serif;padding:40px'>"
                    b"<h2>Strava Connected to Antigravity Video Studio!</h2>"
                    b"<p>You can close this tab and return to Antigravity.</p></body></html>"
                )
            else:
                captured["error"] = qs.get("error", ["unknown_error"])[0]
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"Authorization cancelled or failed.")

        def log_message(self, format: str, *args: Any) -> None:
            pass

    redirect_uri = f"http://localhost:{port}/callback"
    auth_params = urllib.parse.urlencode(
        {
            "client_id": cid,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "approval_prompt": "auto",
            "scope": "read,activity:read_all,activity:write,profile:read_all",
        }
    )
    auth_url = f"{STRAVA_AUTH_URL}?{auth_params}"
    server = http.server.HTTPServer(("127.0.0.1", port), _CallbackHandler)
    server.timeout = 180

    print(f"\nOpening Strava authorization in your browser:\n  {auth_url}\n")
    webbrowser.open(auth_url)
    while "code" not in captured and "error" not in captured:
        server.handle_request()
    server.server_close()

    if "error" in captured:
        raise RuntimeError(f"Strava OAuth declined: {captured['error']}")

    form = urllib.parse.urlencode(
        {
            "client_id": cid,
            "client_secret": csec,
            "code": captured["code"],
            "grant_type": "authorization_code",
        }
    ).encode("utf-8")
    req = urllib.request.Request(STRAVA_TOKEN_URL, data=form, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        tok_data = json.loads(resp.read().decode("utf-8"))

    access_token = tok_data["access_token"]
    refresh_token = tok_data["refresh_token"]
    expires_at = str(int(tok_data.get("expires_at", time.time() + 21600)))

    set_keychain_secret("STRAVA_ACCESS_TOKEN", access_token)
    set_keychain_secret("STRAVA_ACCESS_EXPIRES_AT", expires_at)
    set_keychain_secret("STRAVA_REFRESH_TOKEN", refresh_token)

    saved_1p = False
    if save_1p:
        ok1 = save_to_1password_envvar("STRAVA_CLIENT_ID", cid)
        ok2 = save_to_1password_envvar("STRAVA_CLIENT_SECRET", csec)
        ok3 = save_to_1password_envvar("STRAVA_REFRESH_TOKEN", refresh_token)
        saved_1p = ok1 and ok2 and ok3

    athlete = tok_data.get("athlete") or {}
    return {
        "status": "authorized",
        "scope": captured.get("scope"),
        "athlete_id": athlete.get("id"),
        "athlete_name": f"{athlete.get('firstname', '')} {athlete.get('lastname', '')}".strip(),
        "saved_in_macos_keychain": True,
        "saved_in_1password_private_vault": saved_1p,
    }


MAX_STRAVA_MOBILE_TITLE_CHARS = 52

_TRAILING_STOPWORDS_RE = re.compile(
    r"\s+(?:&|and|with|in|on|at|for|to|of|from|the|a|an|и|та|з|із|на|в|у|по)$",
    re.IGNORECASE,
)


_PAIRED_DELIMITERS = (("(", ")"), ("[", "]"), ("«", "»"), ("“", "”"))


def _strip_unclosed_trailing_clause(text: str, min_prefix: int = 12) -> str:
    s = text.strip().rstrip(" ·-—–,:")
    changed = True
    while changed and s:
        changed = False
        for op, cl in _PAIRED_DELIMITERS:
            lo = s.rfind(op)
            lc = s.rfind(cl)
            if lo > lc:
                if lo >= min_prefix:
                    s = s[:lo].strip().rstrip(" ·-—–,:;")
                else:
                    s = (s[:lo] + s[lo + 1 :]).strip().rstrip(" ·-—–,:;")
                changed = True
                break
        if not changed and s.count('"') % 2 == 1:
            lq = s.rfind('"')
            if lq >= min_prefix and lq < len(s) - 1:
                s = s[:lq].strip().rstrip(" ·-—–,:;")
            else:
                s = (s[:lq] + s[lq + 1 :]).strip().rstrip(" ·-—–,:;")
            changed = True
    return s


def _trim_at_word_boundary(text: str, max_chars: int) -> str:
    s = text.strip().rstrip(" ·-—–,:")
    if len(s) <= max_chars:
        return s
    cut = s[: max_chars + 1]
    sp = cut.rfind(" ")
    out = (cut[:sp] if sp >= 8 else s[:max_chars]).strip().rstrip(" ·-—–,:")
    out = _strip_unclosed_trailing_clause(out, min_prefix=8)
    while True:
        cleaned = _TRAILING_STOPWORDS_RE.sub("", out).strip().rstrip(" ·-—–,:")
        if cleaned == out or len(cleaned) < 8:
            break
        out = cleaned
    return _strip_unclosed_trailing_clause(out, min_prefix=8)


_COMPACT_PAREN_SUBS = (
    (re.compile(r"\bwithout\s+going\s+", re.IGNORECASE), lambda m: ("Without " if m.group(0)[0].isupper() else "without ")),
    (re.compile(r"\bwithout\s+having\s+to\s+", re.IGNORECASE), lambda m: ("Without " if m.group(0)[0].isupper() else "without ")),
    (re.compile(r"\bfirst\s+time\s+ever\b", re.IGNORECASE), lambda m: ("First Time" if m.group(0)[0].isupper() else "first time")),
    (re.compile(r"\bmiles\s+per\s+hour\b", re.IGNORECASE), lambda _: "MPH"),
)


def clean_strava_title_from_video_title(
    video_title: str,
    max_chars: int = MAX_STRAVA_MOBILE_TITLE_CHARS,
) -> str:
    """
    Derives a mobile-safe (`<= 52` chars, zero cutoff / zero mid-word or mid-parenthetical slicing)
    Strava activity title directly from the YouTube video title:
      - Strips any leading `YYYY-MM-DD · ` archive date prefix
      - Strips trailing ` | <Region>` SEO suffix and redundant `(10.1 mi)` distance parentheticals
        (Strava already displays city/state above and exact distance below the title!)
      - If a trailing `(...)` or `[...]` clause pushes the title slightly over `max_chars`, compacts
        filler words inside it when possible or drops the whole trailing parenthetical cleanly so an
        unclosed `(` / `[` never escapes.
      - If still over `max_chars`, drops trailing ` in <City/Region>` or secondary ` — ...` / `: ...`
        / `, ...` subtitle clauses cleanly at phrase or whole-word boundaries.
    """
    t = re.sub(r"^\d{4}-\d{2}-\d{2}\s*[·\-–—]\s*", "", (video_title or "").strip())
    t = re.sub(r"\s*\|\s*[^|]+$", "", t).strip()
    t = re.sub(r"\s*\(\d+(?:[.,]\d+)?\s*(?:mi|km|миль|км)[^)]*\)\s*$", "", t, flags=re.IGNORECASE).strip()
    t = t.rstrip(" ·-—–,:")
    if len(t) <= max_chars:
        return t

    m_paren = re.match(r"^(.+?)\s*([\(\[])([^()\[\]]+)([\)\]])$", t)
    if m_paren:
        head = m_paren.group(1).strip().rstrip(" ·-—–,:")
        op, inner, cl = m_paren.group(2), m_paren.group(3).strip(), m_paren.group(4)
        compact_inner = inner
        for pat, repl in _COMPACT_PAREN_SUBS:
            compact_inner = pat.sub(repl, compact_inner)
        compact_cand = f"{head} {op}{compact_inner}{cl}"
        if len(compact_cand) <= max_chars:
            return compact_cand
        if 8 <= len(head) <= max_chars:
            return head

    m_loc = re.match(r"^(.{14,}?)\s+in\s+[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,2}$", t)
    if m_loc and len(m_loc.group(1).strip()) <= max_chars:
        return m_loc.group(1).strip().rstrip(" ·-—–,:")

    for sep in (" — ", " – ", ": ", " · "):
        if sep in t:
            head = t.split(sep, 1)[0].strip().rstrip(" ·-—–,:")
            if 14 <= len(head) <= max_chars:
                return _strip_unclosed_trailing_clause(head, min_prefix=12)
            if len(head) > max_chars:
                t = head
                break

    for sub_sep in (", ", " & "):
        while len(t) > max_chars and sub_sep in t:
            cand = t.rsplit(sub_sep, 1)[0].strip().rstrip(" ·-—–,:")
            cand = _strip_unclosed_trailing_clause(cand, min_prefix=12)
            if len(cand) < 16:
                break
            t = cand

    return _trim_at_word_boundary(t, max_chars)


def extract_youtube_video_id(video_id_or_url: str) -> str:
    s = (video_id_or_url or "").strip()
    if not s or "YOUR_VIDEO" in s.upper():
        raise ValueError(f"Invalid or placeholder YouTube video identifier: {video_id_or_url!r}")
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    raise ValueError(f"Could not extract an 11-character YouTube video ID from {video_id_or_url!r}")


def resolve_project_strava_activity(
    project_dir: str | Path,
    activity_id: Optional[int] = None,
    date: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    For any AGVS cycling/GPX project folder, resolves its corresponding Strava activity
    (`activity_id`, `name`, `strava_url`). Returns `None` for non-GPX social/archival projects.
    """
    try:
        manifest_path = _resolve_manifest_path(str(project_dir))
        manifest = json.loads(manifest_path.read_text())
    except Exception:
        manifest = {}
        manifest_path = Path(project_dir).expanduser().resolve() / "project_manifest.json"

    genre = str(manifest.get("detected_genre") or "").strip().lower()
    has_gpx = bool(manifest.get("gpx_file"))
    if activity_id is None and not has_gpx and genre not in ("cycling_ride", "hike_outdoor", ""):
        return None

    if activity_id is None and not date:
        date = _infer_project_local_ride_date(manifest_path.parent, manifest)

    if activity_id is None and not date:
        return None

    try:
        detail = find_activity_by_date_or_recent(activity_id=activity_id, date=date, refresh=False)
        aid = int(detail["id"])
        s_max_mps = float(detail.get("max_speed") or 0.0)
        return {
            "activity_id": aid,
            "name": detail.get("name"),
            "sport_type": detail.get("sport_type") or detail.get("type"),
            "strava_url": f"https://www.strava.com/activities/{aid}",
            "strava_max_speed_mph": round(s_max_mps * 2.2369362920544, 2) if s_max_mps > 0 else None,
        }
    except Exception:
        return None


def prepend_youtube_link_to_strava(
    video_id_or_url: str,
    activity_id: Optional[int] = None,
    date: Optional[str] = None,
    project_dir: Optional[str] = None,
    new_title: Optional[str] = None,
    story_teaser: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Idempotently prepends `🎬 4K Video: https://youtu.be/<VIDEO_ID>` (plus optional wry
    1–3 line `💬 ...` / `• ...` ride-story curiosity teaser right underneath) at the top
    of the Strava activity description via `PUT /api/v3/activities/{id}`, strictly preserving
    all existing Riduck (`🙂 ...`, `🧀 Fat / 🍞 Carb`, `🕯️ Matches`), myWindsock, and
    personal notes underneath. Requires `activity:write` OAuth scope.
    """
    vid_id = extract_youtube_video_id(video_id_or_url)
    prepend_line = f"🎬 4K Video: https://youtu.be/{vid_id}"

    if story_teaser is None and project_dir:
        try:
            meta_file = Path(project_dir).expanduser().resolve() / "youtube_metadata.json"
            if meta_file.exists():
                m_obj = json.loads(meta_file.read_text(encoding="utf-8"))
                if m_obj.get("strava_story_teaser"):
                    story_teaser = str(m_obj["strava_story_teaser"]).strip()
        except Exception:
            pass

    teaser_lines: List[str] = []
    if story_teaser and story_teaser.strip():
        for raw_ln in story_teaser.strip().splitlines():
            clean_ln = raw_ln.strip()
            if not clean_ln:
                continue
            if not (clean_ln.startswith("💬") or clean_ln.startswith("•") or clean_ln.startswith("-")):
                clean_ln = f"💬 {clean_ln}"
            teaser_lines.append(clean_ln)

    if activity_id is None and project_dir:
        resolved = resolve_project_strava_activity(project_dir, date=date)
        if resolved:
            activity_id = int(resolved["activity_id"])

    if activity_id is None:
        detail = find_activity_by_date_or_recent(activity_id=None, date=date, refresh=True)
        activity_id = int(detail["id"])
    else:
        # Always fetch live from Strava before PUT so we never clobber recent Riduck/myWindsock edits!
        detail = fetch_detailed_activity(int(activity_id), refresh=True)

    existing_desc = str(detail.get("description") or "")
    kept_lines: List[str] = []
    in_prior_agvs_header = True
    for idx, ln in enumerate(existing_desc.splitlines()):
        stripped = ln.strip()
        if in_prior_agvs_header and idx <= 6:
            if (
                stripped.startswith("🎬 4K Video:")
                or stripped.startswith("🎬 Video:")
                or re.fullmatch(r"(?:🎬\s*(?:4K\s*)?Video:\s*)?https?://(?:www\.)?(?:youtu\.be/|youtube\.com/watch\?v=)[A-Za-z0-9_-]{11}", stripped)
                or stripped.startswith("💬 ")
            ):
                continue
            if not stripped and not kept_lines:
                continue
        in_prior_agvs_header = False
        kept_lines.append(ln)

    header_block = "\n".join([prepend_line, *teaser_lines])
    remainder = "\n".join(kept_lines).lstrip("\n")
    updated_desc = f"{header_block}\n{remainder}" if remainder else header_block

    put_payload: Dict[str, Any] = {"description": updated_desc}
    if new_title and new_title.strip():
        put_payload["name"] = new_title.strip()

    already_exact = (existing_desc == updated_desc) and (not new_title or detail.get("name") == new_title.strip())
    if not already_exact:
        updated_detail = strava_put(f"/activities/{int(activity_id)}", put_payload)
        # Update local SQLite cache with fresh response
        conn = _get_db()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO activity_cache (activity_id, start_date_local, fetched_at, payload_json) VALUES (?, ?, ?, ?)",
                (
                    int(activity_id),
                    str(updated_detail.get("start_date_local", ""))[:10],
                    int(time.time()),
                    json.dumps(updated_detail),
                ),
            )
            conn.commit()
        finally:
            conn.close()
    else:
        updated_detail = detail

    return {
        "status": "unchanged_already_linked" if already_exact else "updated",
        "activity_id": int(activity_id),
        "previous_name": detail.get("name"),
        "activity_name": updated_detail.get("name"),
        "strava_url": f"https://www.strava.com/activities/{int(activity_id)}",
        "youtube_short_url": f"https://youtu.be/{vid_id}",
        "prepend_line": prepend_line,
        "preserved_existing_lines": len(kept_lines),
    }


def fetch_and_write_strava_gpx(
    project_dir: Path | str,
    *,
    activity_id: Optional[int] = None,
    date: Optional[str] = None,
) -> Optional[Path]:
    """
    Auto-fetches 1Hz GPS + power + HR + cadence streams from Strava v3 API and writes a standard
    Garmin/Strava-compatible GPX 1.1 file into `project_dir` when no `.gpx` file was manually exported.
    """
    from xml.sax.saxutils import escape as xml_escape

    p_dir = Path(project_dir).expanduser().resolve()
    if not p_dir.is_dir():
        return None

    inferred_date = date
    if not inferred_date and activity_id is None:
        m = re.match(r"^(20\d{2}-\d{2}-\d{2})(?:[_ -]|$)", p_dir.name)
        if not m:
            return None
        inferred_date = m.group(1)

    act = find_activity_by_date_or_recent(activity_id=activity_id, date=inferred_date)
    act_id = int(act["id"])
    start_iso = str(act.get("start_date") or "").strip()
    if not start_iso:
        return None
    start_utc = parse_iso_utc(start_iso)

    streams = strava_get(
        f"/activities/{act_id}/streams",
        {"keys": "time,latlng,altitude,watts,heartrate,cadence,temp", "key_by_type": "true"},
    )
    if not isinstance(streams, dict):
        return None
    latlng_data = (streams.get("latlng") or {}).get("data") or []
    time_data = (streams.get("time") or {}).get("data") or []
    if not latlng_data or not time_data or len(latlng_data) != len(time_data):
        return None

    alt_data = (streams.get("altitude") or {}).get("data") or []
    pwr_data = (streams.get("watts") or {}).get("data") or []
    hr_data = (streams.get("heartrate") or {}).get("data") or []
    cad_data = (streams.get("cadence") or {}).get("data") or []
    tmp_data = (streams.get("temp") or {}).get("data") or []

    raw_name = str(act.get("name") or f"Strava_{act_id}").strip()
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("_") or f"Strava_{act_id}"
    out_gpx = p_dir / f"{safe_stem}.gpx"
    sport = str(act.get("sport_type") or act.get("type") or "Ride").lower()
    gpx_type = "cycling" if "ride" in sport else ("running" if "run" in sport else "hiking")

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            '<gpx creator="AGVS-StravaStreams" version="1.1" '
            'xmlns="http://www.topografix.com/GPX/1/1" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">'
        ),
        " <metadata>",
        f"  <time>{start_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}</time>",
        " </metadata>",
        " <trk>",
        f"  <name>{xml_escape(raw_name)}</name>",
        f"  <type>{xml_escape(gpx_type)}</type>",
        "  <trkseg>",
    ]

    for idx, coords in enumerate(latlng_data):
        if not isinstance(coords, (list, tuple)) or len(coords) < 2:
            continue
        lat, lon = coords[0], coords[1]
        if lat is None or lon is None:
            continue
        t_off = float(time_data[idx] or 0.0)
        pt_utc = start_utc + dt.timedelta(seconds=t_off)
        ele = alt_data[idx] if idx < len(alt_data) and alt_data[idx] is not None else 0.0
        pwr = pwr_data[idx] if idx < len(pwr_data) else None
        hr = hr_data[idx] if idx < len(hr_data) else None
        cad = cad_data[idx] if idx < len(cad_data) else None
        atemp = tmp_data[idx] if idx < len(tmp_data) else None

        lines.append(f'   <trkpt lat="{float(lat):.7f}" lon="{float(lon):.7f}">')
        lines.append(f"    <ele>{float(ele):.1f}</ele>")
        lines.append(f"    <time>{pt_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}</time>")
        if pwr is not None or hr is not None or cad is not None or atemp is not None:
            lines.append("    <extensions>")
            if pwr is not None:
                lines.append(f"     <power>{int(round(float(pwr)))}</power>")
            if hr is not None or cad is not None or atemp is not None:
                lines.append("     <gpxtpx:TrackPointExtension>")
                if atemp is not None:
                    lines.append(f"      <gpxtpx:atemp>{int(round(float(atemp)))}</gpxtpx:atemp>")
                if hr is not None:
                    lines.append(f"      <gpxtpx:hr>{int(round(float(hr)))}</gpxtpx:hr>")
                if cad is not None:
                    lines.append(f"      <gpxtpx:cad>{int(round(float(cad)))}</gpxtpx:cad>")
                lines.append("     </gpxtpx:TrackPointExtension>")
            lines.append("    </extensions>")
        lines.append("   </trkpt>")

    lines.extend(["  </trkseg>", " </trk>", "</gpx>", ""])
    tmp_out = out_gpx.with_suffix(".gpx.tmp")
    tmp_out.write_text("\n".join(lines), encoding="utf-8")
    tmp_out.replace(out_gpx)
    return out_gpx


def main() -> None:
    parser = argparse.ArgumentParser(description="AGVS Strava v3 Intelligence & Clip Matcher")
    parser.add_argument("--setup", action="store_true", help="Run interactive browser OAuth flow and save tokens to Keychain + 1Password.")
    parser.add_argument("--client-id", help="Optional Strava Client ID for --setup")
    parser.add_argument("--client-secret", help="Optional Strava Client Secret for --setup")
    parser.add_argument("--no-1p", action="store_true", help="Skip mirroring credentials to 1Password during --setup")
    parser.add_argument("--status", action="store_true", help="Check Strava OAuth & athlete profile status")
    parser.add_argument("--highlights", action="store_true", help="Fetch segment highlights for a ride")
    parser.add_argument("--date", help="Ride local date YYYY-MM-DD")
    parser.add_argument("--activity-id", type=int, help="Explicit Strava activity ID")
    parser.add_argument("--segment-id", type=int, help="Compare full historical efforts on a Strava segment ID")
    parser.add_argument("--match-project", help="Match Strava segments to video clips for an AGVS project folder")
    parser.add_argument("--link-youtube", help="Prepend `🎬 4K Video: https://youtu.be/<ID>` to the ride's Strava description")
    parser.add_argument("--project-dir", help="Optional AGVS project folder when using --link-youtube")
    parser.add_argument("--new-title", help="Optional updated Strava activity title when using --link-youtube")
    parser.add_argument("--all-segments", action="store_true", help="Include every segment effort in --match-project")
    parser.add_argument("--refresh", action="store_true", help="Bypass SQLite cache and fetch fresh from Strava")
    args = parser.parse_args()

    if args.setup:
        out = run_interactive_oauth_setup(
            client_id=args.client_id,
            client_secret=args.client_secret,
            save_1p=not args.no_1p,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
    elif args.status:
        print(json.dumps(get_auth_status(), indent=2, ensure_ascii=False))
    elif args.link_youtube:
        print(
            json.dumps(
                prepend_youtube_link_to_strava(
                    video_id_or_url=args.link_youtube,
                    activity_id=args.activity_id,
                    date=args.date,
                    project_dir=args.project_dir,
                    new_title=args.new_title,
                ),
                indent=2,
                ensure_ascii=False,
            )
        )
    elif args.segment_id:
        print(json.dumps(compare_segment_history(args.segment_id, refresh=args.refresh), indent=2, ensure_ascii=False))
    elif args.match_project:
        print(
            json.dumps(
                match_segments_to_clips(
                    args.match_project,
                    activity_id=args.activity_id,
                    date=args.date,
                    include_all_segments=args.all_segments,
                    refresh=args.refresh,
                ),
                indent=2,
                ensure_ascii=False,
            )
        )
    elif args.highlights or args.date or args.activity_id:
        print(
            json.dumps(
                get_ride_segment_highlights(activity_id=args.activity_id, date=args.date, refresh=args.refresh),
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
